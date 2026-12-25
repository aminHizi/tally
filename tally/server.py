"""Local web app. Binds to this computer only."""
from __future__ import annotations

import argparse
import logging
import re
import secrets
import socket
import sys
import threading
import traceback
import urllib.request
import webbrowser
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, Literal

import duckdb
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, llm, schema, store
from .engine import Workspace
from .files import load
from .model import Query, TallyError
from .shop import Report
from .sources import open_duckdb, open_postgres

WEB = Path(__file__).resolve().parent / "web"
app = FastAPI(title="Tally", docs_url=None, redoc_url=None, openapi_url=None)
spaces: dict[str, Workspace] = {}
opening = threading.RLock()
log = logging.getLogger("tally")
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; "
          "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


@app.middleware("http")
async def only_our_own_page(request: Request, call_next):
    """Another website open in the same browser must not be able to read or change anything here."""
    origin = request.headers.get("origin")
    foreign = origin and origin != f"{request.url.scheme}://{request.headers.get('host')}"
    if foreign or request.headers.get("sec-fetch-site") in ("cross-site", "same-site") and request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Only Tally's own page can do that."}, 403)
    if request.method not in ("GET", "HEAD") and request.headers.get("x-tally") != "1":
        return JSONResponse({"detail": "Only Tally's own page can do that."}, 403)
    response = await call_next(request)
    response.headers.update({"Content-Security-Policy": POLICY, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                             "Cache-Control": "no-store" if request.url.path.startswith("/api/") else "no-cache"})
    return response


# Refuses other hostnames, so a web page elsewhere can't reach this server by DNS tricks.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])


class Connect(BaseModel):
    kind: Literal["demo", "shop", "duckdb", "postgres"]
    location: str = ""
    schema_name: str = "public"


class Ask(BaseModel):
    question: str = Field(max_length=500)
    previous: Query | None = None  # what the last answer was, so "only in 2025" makes sense


class Route(BaseModel):
    table: str
    to_table: str
    route: list[str]


class Decision(BaseModel):
    about: Literal["kind", "date"]
    table: str
    value: str


class Rows(BaseModel):
    query: Query
    measure: str
    group: list[str | int | float | bool | None] | None = None


class Use(BaseModel):
    part: str
    column: str


class Link(BaseModel):
    link: str
    restore: bool = False


class Share(BaseModel):
    columns: list[str]


class Order(BaseModel):
    day_first: bool | None = None
    decimal_comma: bool | None = None


class Keep(BaseModel):
    title: str = Field(max_length=300)
    question: str = Field(max_length=500)
    query: Query | None = None
    report: Report | None = None
    days: Literal["fixed", "rolling"] = "fixed"


class Settings(BaseModel):
    planner: Literal["rules", "gemini", "claude"]
    key: str | None = Field(default=None, max_length=400)


Files = Annotated[list[UploadFile], File()]


# -- opening and remembering ---------------------------------------------------------------------
def space(sid: str) -> Workspace:
    """Data opened before is opened again by itself, so a restart or an old tab never loses anyone's place."""
    with opening:
        if sid not in spaces:
            if sid in ("demo", "shop"):
                spaces[sid] = _demo(sid)
            else:
                try:
                    _open(store.Book(sid))
                except TallyError:
                    raise HTTPException(404, "This data is closed. Go to the start page to open it again.") from None
        spaces[sid] = spaces.pop(sid)  # the ones used last are kept
        while len(spaces) > 6:
            spaces.pop(next(iter(spaces)))
        return spaces[sid]


def _demo(which: str) -> Workspace:
    from .demo import build_bank, shop_files
    if which == "shop":
        return Workspace(load(shop_files(date.today()))[0], "Example shop", demo=True)
    con = duckdb.connect()
    build_bank(con)
    return Workspace(con, "Demo bank", demo=True)


def _open(book: store.Book) -> dict:
    d = book.meta["decisions"]
    w = Workspace(book.open(), book.meta["name"], parts=d.get("parts"), wrong=d.get("wrong", ()))
    book.recall(w.model)
    w.share(d.get("shared", []))
    spaces.pop(book.id, None)
    spaces[book.id] = w
    return _overview(book.id)


def _overview(sid: str) -> dict:
    w = space(sid)
    out = {"session": sid, **w.overview()}
    try:
        book = store.Book(sid)
    except TallyError:
        return out | dict(book=None)
    m = book.meta
    return out | dict(book=book.summary() | dict(notes=m["notes"], ambiguous=m["ambiguous"], options=m["options"],
                                                 saved=m["saved"]))


def _remember(sid: str) -> None:
    try:
        book = store.Book(sid)
    except TallyError:
        return  # the demo and live databases aren't saved
    w = space(sid)
    book.remember(w.model, parts=w.parts, wrong=sorted(w.wrong), shared=w.shared())


async def _read(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    out, size = [], 0
    for f in files:
        data = await f.read(store.MAX_BYTES + 1)
        size += len(data)
        if size > store.MAX_BYTES:
            raise TallyError(f"Together these files are over {store.MAX_BYTES // 1024 // 1024} MB. "
                             "For data that large, connect Tally to the database it came from.")
        out.append((re.split(r"[\\/]", f.filename or "data.csv")[-1][:200], data))
    return out


@app.exception_handler(TallyError)
def explain(_: Request, e: TallyError):
    return JSONResponse({"detail": str(e)}, status_code=422)


@app.exception_handler(duckdb.Error)
def database_problem(request: Request, e: duckdb.Error):
    _log(request, e)
    return JSONResponse({"detail": "The database could not run that. It may have changed or gone offline."}, 502)


@app.exception_handler(Exception)
def anything_else(request: Request, e: Exception):
    _log(request, e)
    return JSONResponse({"detail": "Something went wrong inside Tally. Your data is safe. Try again, and if it keeps "
                                   f"happening, send the file {store.home() / 'tally.log'} to whoever set Tally up for you."}, 500)


def _log(request: Request, e: Exception) -> None:
    """Where it went wrong, but not the message: that can quote a customer's details."""
    where = " < ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(traceback.extract_tb(e.__traceback__)[-6:]))
    path = re.sub(r"/api/[^/]+", "/api/…", request.url.path, count=1)
    log.error("%s %s: %s at %s", request.method, path, type(e).__name__, where)


# -- the start page ------------------------------------------------------------------------------
@app.get("/api/start")
def start():
    return dict(books=[b.summary() for b in store.books()], settings=_settings(), folder=str(store.home()))


@app.post("/api/connect")
def connect(body: Connect):
    if body.kind in ("demo", "shop"):
        return _overview(body.kind)
    if body.kind == "postgres":
        con, name = open_postgres(body.location.strip(), body.schema_name), "Postgres"
    else:
        path = body.location.strip().strip('"')  # Windows' "Copy as path" adds quotes
        con, name = open_duckdb(path), Path(path).name
    sid = secrets.token_urlsafe(16)
    with opening:
        spaces[sid] = Workspace(con, name)
    return _overview(sid)


@app.post("/api/books")
async def new_book(files: Files, name: Annotated[str, Form()] = ""):
    uploads = await _read(files)
    from fastapi.concurrency import run_in_threadpool

    def work():
        book = store.Book.create(name or Path(uploads[0][0]).stem.replace("_", " "), uploads)
        with opening:
            return _open(book)
    return await run_in_threadpool(work)


@app.get("/api/books/{sid}")
def open_book(sid: str):
    return _overview(sid)


@app.post("/api/books/{sid}/files")
async def add_files(sid: str, files: Files):
    uploads = await _read(files)
    from fastapi.concurrency import run_in_threadpool
    return await run_in_threadpool(_change, sid, lambda book: book.add(uploads))


@app.post("/api/books/{sid}/remove")
def remove_file(sid: str, name: Annotated[str, Form()]):
    return _change(sid, lambda book: book.add([], remove=[name]))


@app.post("/api/books/{sid}/name")
def rename(sid: str, name: Annotated[str, Form(max_length=60)]):
    space(sid).name = store.Book(sid).rename(name)
    return _overview(sid)


@app.post("/api/books/{sid}/order")
def read_again(sid: str, body: Order):
    return _change(sid, lambda book: book.read_again(**body.model_dump(exclude_none=True)))


def _change(sid: str, change) -> dict:
    book = store.Book(sid)
    change(book)  # can take a while, and has a lock of its own
    with opening:
        return _open(book)


@app.post("/api/books/{sid}/delete")
def delete_book(sid: str):
    with opening:
        old = spaces.pop(sid, None)
        if old:
            old.con.close()
        store.Book(sid).delete()
    return start()


# -- settings --------------------------------------------------------------------------------------
def _settings() -> dict:
    return dict(planner=llm.choose(False), forced=llm.forced(), keys={k: llm.has_key(k) for k in ("gemini", "claude")}, version=__version__)


@app.post("/api/settings")
def change_settings(body: Settings):
    if body.key is not None and body.planner != "rules":
        store.save_key(body.planner, body.key.strip())
    if body.planner != "rules" and not llm.has_key(body.planner):
        raise TallyError("That needs a key first.")
    store.set_planner(body.planner)
    for w in spaces.values():
        w.planner, w.provider = llm.choose(w.demo), None
    return _settings()


# -- one open set of data ---------------------------------------------------------------------------
@app.get("/api/{sid}/model")
def model(sid: str):
    return _overview(sid)


@app.get("/api/{sid}/model.yaml", response_class=PlainTextResponse)
def model_yaml(sid: str):
    return space(sid).model.to_yaml()


@app.get("/api/{sid}/sent", response_class=PlainTextResponse)
def what_is_sent(sid: str):
    return space(sid).sent()


@app.post("/api/{sid}/share")
def share(sid: str, body: Share):
    space(sid).share(body.columns)
    _remember(sid)
    return _overview(sid)


@app.post("/api/{sid}/use")
def use(sid: str, body: Use):
    space(sid).use(body.part, body.column)
    _remember(sid)
    return _overview(sid)


@app.post("/api/{sid}/unlink")
def unlink(sid: str, body: Link):
    space(sid).unlink(body.link, body.restore)
    _remember(sid)
    return _overview(sid)


@app.post("/api/{sid}/route")
def route(sid: str, body: Route):
    space(sid).choose_path(body.table, body.to_table, body.route)
    _remember(sid)
    return _overview(sid)


@app.get("/api/{sid}/schema")
def star_or_snowflake(sid: str, fact: str | None = None, shape: Literal["star", "snowflake"] = "star"):
    return space(sid).schema(fact, shape)


@app.post("/api/{sid}/decide")
def decide(sid: str, body: Decision):
    w = space(sid)
    schema.decide(w.model, body.about, body.table, body.value)
    w.use("money", w.parts["money"]) if "money" in w.parts else w.look_again()
    _remember(sid)
    return _overview(sid)


@app.post("/api/{sid}/ask")
def ask(sid: str, body: Ask):
    return space(sid).ask(body.question, previous=body.previous)


@app.post("/api/{sid}/query")
def query(sid: str, body: Query):
    return space(sid).change(body)


@app.post("/api/{sid}/report")
def report(sid: str, body: Report):
    return space(sid).report(body)


@app.post("/api/{sid}/rows")
def rows(sid: str, body: Rows):
    return space(sid).rows_behind(body.query, body.measure, body.group)


@app.get("/api/{sid}/home")
def home(sid: str):
    w = space(sid)
    saved = []
    try:
        kept = store.Book(sid).meta["saved"]
    except TallyError:
        kept = []
    for x in kept:
        try:
            # Asked again rather than replayed when it has moving dates, so "this month" stays this month.
            a = (w.ask(x["question"]) if x.get("days") == "rolling" else
                 w.report(Report(**x["report"])) if x.get("report") else w.change(Query(**x["query"])))
        except (TallyError, ValueError):
            a = dict(status="refuse", message="This no longer fits your data.")
        # The figures are new each time, so the dates in the title must be too.
        title = a.get("reading") or x["title"] if x.get("report") and x.get("days") != "rolling" else x["title"]
        saved.append(dict(id=x["id"], title=title, question=x["question"], answer=a))
    return dict(cards=w.home(), saved=saved)


@app.post("/api/{sid}/saved")
def keep(sid: str, body: Keep):
    if not (body.query or body.report):
        raise TallyError("Only answers worked out by Tally itself can be saved.")
    store.Book(sid).keep(body.title, body.question, query=body.query and body.query.model_dump(mode="json"),
                         report=body.report and body.report.model_dump(mode="json"), days=body.days)
    return _overview(sid)


@app.post("/api/{sid}/saved/{item}/delete")
def drop(sid: str, item: str):
    store.Book(sid).drop(item)
    return _overview(sid)


@app.get("/api/running")
def running():
    return dict(app="tally", version=__version__)


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


def _tally_at(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/running", timeout=1) as r:
            return b'"tally"' in r.read(200)
    except OSError:
        return False


def _free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def main():
    ap = argparse.ArgumentParser(prog="tally", description="Ask your data in plain English.")
    ap.add_argument("--port", type=int, default=8321)
    ap.add_argument("--no-browser", action="store_true", help="don't open the page")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args()
    if sys.stdout is None:  # started without a window
        sys.stdout = sys.stderr = open(store.home() / "output.log", "w", encoding="utf8")  # noqa: SIM115
    handler = RotatingFileHandler(store.home() / "tally.log", maxBytes=500_000, backupCount=1, encoding="utf8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(handler)
    port = a.port
    if _tally_at(port):
        print(f"Tally is already running at http://localhost:{port}", flush=True)
        return a.no_browser or webbrowser.open(f"http://localhost:{port}")
    port = next((p for p in range(port, port + 20) if _free(p)), port)
    url = f"http://localhost:{port}"
    print(f"Tally is running at {url}\nClose this window to stop it.", flush=True)
    if not a.no_browser:
        threading.Timer(1.2, webbrowser.open, [url]).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
