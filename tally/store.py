"""What Tally remembers between sessions, kept on this computer in one folder (~/.tally, or TALLY_HOME).

    books/<id>/book.json     name, decisions and saved questions
    books/<id>/files/        the files as they were added, so a wrong guess can be read again
    books/<id>/data-N.duckdb the cleaned tables; a new one is finished before the old one is replaced
    settings.json            which reader to use. Keys are never here: they go to the system's credential store
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import duckdb

from . import files as importer
from .model import SemanticModel, TallyError
from .schema import decide

SERVICE = "Tally"
LOCK = threading.RLock()
MAX_BYTES = 300 * 1024 * 1024


def home() -> Path:
    path = Path(os.environ.get("TALLY_HOME") or Path.home() / ".tally")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write(path: Path, value: dict) -> None:
    """Whole or not at all: a power cut must not leave half a file."""
    part = path.with_suffix(".part")
    part.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf8")
    os.replace(part, path)


def _read(path: Path, otherwise: dict) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return otherwise


@contextmanager
def _alone(path: Path):
    """One change at a time, also when Tally was started twice. The system frees the lock if Tally crashes."""
    with LOCK, open(path, "a+b") as f:
        end = time.monotonic() + 120
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > end:
                    raise TallyError("Tally is still busy with this data in another window. Try again in a minute.") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Book:
    """One business's data: the files it came from, what a person decided, and the questions worth keeping."""

    def __init__(self, id: str):
        if not re.fullmatch(r"[0-9a-f]{16}", id):
            raise TallyError("That data isn't here any more.")
        self.id, self.dir = id, home() / "books" / id
        self.refresh()

    def refresh(self) -> None:
        self.meta = _read(self.dir / "book.json", {})
        if not self.meta:
            raise TallyError("That data isn't here any more.")

    @contextmanager
    def changing(self):
        """Reads the newest state, lets one change happen, and writes it. Nothing saved meanwhile gets lost."""
        locks = home() / "locks"
        locks.mkdir(exist_ok=True)
        with _alone(locks / self.id):
            self.refresh()
            yield self.meta
            if self.meta:
                self.save()

    @classmethod
    def create(cls, name: str, uploads: list[tuple[str, bytes]]) -> Book:
        id = secrets.token_hex(8)
        folder = home() / "books" / id
        (folder / "files").mkdir(parents=True)
        _write(folder / "book.json", dict(name=name.strip()[:60] or "My data", created=_now(), updated=_now(), files=[],
                                          options={}, decisions={}, saved=[], notes=[], data=0))
        book = cls(id)
        try:
            book.add(uploads)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return book

    def save(self) -> None:
        _write(self.dir / "book.json", self.meta)

    # -- the data ------------------------------------------------------------------
    def add(self, uploads: list[tuple[str, bytes]], remove: list[str] = ()) -> None:
        """Adds files. One with a name that is already here replaces it: that is how next week's export arrives."""
        with self.changing():
            kept = [f for f in self.meta["files"] if f["name"] not in {n for n, _ in uploads} | set(remove)]
            everything = [(f["name"], (self.dir / "files" / f["stored"]).read_bytes()) for f in kept] + uploads
            if not everything:
                raise TallyError("Tally needs at least one file. To remove this data completely, delete it instead.")
            if sum(len(d) for _, d in everything) > MAX_BYTES:
                raise TallyError(f"Together these files are over {MAX_BYTES // 1024 // 1024} MB. "
                                 "For data that large, connect Tally to the database it came from.")
            fresh = []
            for name, data in uploads:
                stored = secrets.token_hex(6) + Path(name).suffix.lower()
                (self.dir / "files" / stored).write_bytes(data)
                fresh.append(dict(name=name, stored=stored, added=_now(), size=len(data)))
            before = dict(self.meta)  # changing() writes nothing when this raises
            self.meta["files"] = kept + fresh
            try:
                self._build(everything)
            except BaseException:
                self.meta = before
                for f in fresh:
                    (self.dir / "files" / f["stored"]).unlink(missing_ok=True)
                raise
            self._sweep()

    def read_again(self, **options) -> None:
        """The same files, with a date or decimal order the person has now settled."""
        with self.changing():
            self.meta["options"] = self.meta["options"] | options
            self._build([(f["name"], (self.dir / "files" / f["stored"]).read_bytes()) for f in self.meta["files"]])
            self._sweep()

    def _build(self, everything) -> None:
        n = self.meta["data"] + 1
        path = self.dir / f"data-{n}.duckdb"
        path.unlink(missing_ok=True)
        try:
            con, done = importer.load(everything, importer.Options(**self.meta["options"]), into=str(path))
            con.close()
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        self.meta |= dict(data=n, updated=_now(), notes=done.notes, ambiguous=dict(
            dates=done.ambiguous_dates, numbers=done.ambiguous_numbers))
        self.save()

    def _sweep(self) -> None:
        """Clears files nothing points at any more. One still open is left for the next time."""
        wanted = {f["stored"] for f in self.meta["files"]} | {f"data-{self.meta['data']}.duckdb"}
        for f in [*(self.dir / "files").iterdir(), *self.dir.glob("data-*")]:
            if f.name not in wanted:
                try:
                    f.unlink()
                except OSError:
                    pass

    def open(self) -> duckdb.DuckDBPyConnection:
        """Read-only, and unable to reach any other file or the network."""
        self.refresh()
        path = self.dir / f"data-{self.meta['data']}.duckdb"
        try:
            con = duckdb.connect(str(path), read_only=True)
        except duckdb.Error:
            self.read_again()  # the cleaned copy is damaged or missing; the original files are not
            con = duckdb.connect(str(self.dir / f"data-{self.meta['data']}.duckdb"), read_only=True)
        con.execute("SET enable_external_access = false")
        return con

    def delete(self) -> None:
        with self.changing():
            for f in [*(self.dir / "files").glob("*"), *self.dir.glob("data-*")]:
                try:
                    f.unlink()
                except OSError:
                    raise TallyError("Not everything could be deleted, because another program is using a file. "
                                     "Close other Tally windows and try again.") from None
            self.meta = {}
            shutil.rmtree(self.dir, ignore_errors=True)
        (home() / "locks" / self.id).unlink(missing_ok=True)

    def rename(self, name: str) -> str:
        with self.changing() as m:
            m["name"] = name.strip()[:60] or m["name"]
            return m["name"]

    # -- decisions -----------------------------------------------------------------
    def remember(self, model: SemanticModel, **more) -> None:
        with self.changing() as m:
            m["decisions"] = dict(
                paths=[dict(table=p.table, to_table=p.to_table, route=p.route) for p in model.paths if p.confirmed],
                tables={t.name: {a: getattr(t, a) for a in t.decided} for t in model.tables if t.decided}, **more)

    def recall(self, model: SemanticModel) -> None:
        """Puts decisions back after a restart or new data. One that no longer fits is asked again."""
        for d in self.meta["decisions"].get("paths", []):
            for p in model.paths:
                if (p.table, p.to_table) == (d["table"], d["to_table"]) and d["route"] in [
                        [r.id for r in x] for x in model.routes(p.table, p.to_table)]:
                    p.route, p.confirmed = d["route"], True
        for name, said in self.meta["decisions"].get("tables", {}).items():
            for about, value in said.items():
                try:
                    decide(model, about, name, value)
                except TallyError:
                    pass

    # -- saved questions -----------------------------------------------------------
    def keep(self, title: str, question: str, **answer) -> dict:
        item = dict(id=secrets.token_hex(6), title=title.strip()[:120] or question[:120], question=question, added=_now(), **answer)
        with self.changing() as m:
            if len(m["saved"]) >= 60:
                raise TallyError("There are 60 saved questions already. Remove one first.")
            m["saved"] = [*m["saved"], item]
        return item

    def drop(self, id: str) -> None:
        with self.changing() as m:
            m["saved"] = [x for x in m["saved"] if x["id"] != id]

    def summary(self) -> dict:
        m = self.meta
        return dict(id=self.id, name=m["name"], updated=m["updated"], files=[f["name"] for f in m["files"]], saved=len(m["saved"]))


def books() -> list[Book]:
    out = []
    folder = home() / "books"
    for d in folder.iterdir() if folder.is_dir() else ():
        try:
            out.append(Book(d.name))
        except TallyError:
            continue
    return sorted(out, key=lambda b: b.meta["updated"], reverse=True)


# -- settings ------------------------------------------------------------------------------------
def settings() -> dict:
    return _read(home() / "settings.json", {})


def set_planner(planner: str) -> None:
    _write(home() / "settings.json", settings() | dict(planner=planner))


def key(service: str) -> str | None:
    """A key saved in Windows Credential Manager, macOS Keychain or the Linux secret service."""
    try:
        import keyring
        return keyring.get_password(SERVICE, service)
    except Exception:  # no store on this computer: the environment variables still work
        return None


def save_key(service: str, value: str) -> None:
    try:
        import keyring
        if value:
            keyring.set_password(SERVICE, service, value)
        elif keyring.get_password(SERVICE, service):
            keyring.delete_password(SERVICE, service)
    except Exception:
        raise TallyError("This computer has no safe place to keep a key, so it wasn't saved. "
                         "Set it as an environment variable instead.") from None
