"""Files in, answers out, and still there tomorrow. All over HTTP."""
import pytest
from fastapi.testclient import TestClient

from tally import server, store
from tally.server import app

web = TestClient(app, headers={"X-Tally": "1"})
JAN = b"Sale Date,Customer,Item,Qty,Total\n13/01/2026,Ann,Tea,1,3.50\n14/01/2026,Bob,Mug,2,19.00\n15/01/2026,Ann,Tea,2,7.00\n"
FEB = JAN.replace(b"/01/", b"/02/")


def add(name, data, to=None):
    return web.post(f"/api/books/{to}/files" if to else "/api/books", files=[("files", (name, data))])


@pytest.fixture()
def sid():
    s = add("sales jan.csv", JAN).json()["session"]
    yield s
    web.post(f"/api/books/{s}/delete")


def total(sid):
    return web.post(f"/api/{sid}/ask", json=dict(question="total sales")).json()["rows"][0][0]


def restart():
    server.spaces.clear()


def test_everything_survives_a_restart(sid):
    web.post(f"/api/{sid}/use", json=dict(part="customer", column=""))
    web.post(f"/api/{sid}/share", json=dict(columns=["sales.item"]))
    a = web.post(f"/api/{sid}/ask", json=dict(question="sales by month")).json()
    web.post(f"/api/{sid}/saved", json=dict(title="Mine", question="sales by month", report=a["report"]))
    restart()
    m = web.get(f"/api/{sid}/model").json()
    assert next(p for p in m["parts"] if p["part"] == "customer")["value"] == ""
    assert "Tea" in web.get(f"/api/{sid}/sent").text and "Ann" not in web.get(f"/api/{sid}/sent").text
    assert web.get(f"/api/{sid}/home").json()["saved"][0]["answer"]["rows"] == a["rows"]
    assert sid in [b["id"] for b in web.get("/api/start").json()["books"]]


def test_next_month_is_added_and_a_newer_file_replaces(sid):
    assert total(sid) == 29.5
    add("sales feb.csv", FEB, sid)
    assert total(sid) == 59.0
    add("sales feb.csv", FEB.replace(b"19.00", b"20.00"), sid)
    assert total(sid) == 60.0
    web.post(f"/api/books/{sid}/remove", data=dict(name="sales feb.csv"))
    assert total(sid) == 29.5
    restart()
    assert total(sid) == 29.5


def test_a_bad_file_changes_nothing(sid):
    r = add("broken.xlsx", b"nonsense", sid)
    assert r.status_code == 422 and "broken.xlsx" in r.json()["detail"]
    assert total(sid) == 29.5 and web.get(f"/api/{sid}/model").json()["book"]["files"] == ["sales jan.csv"]


def test_a_damaged_copy_is_rebuilt_from_the_files(sid):
    book = store.Book(sid)
    restart()
    (book.dir / f"data-{book.meta['data']}.duckdb").write_bytes(b"rubbish")
    assert total(sid) == 29.5


def test_deleting_leaves_nothing_behind(sid):
    folder = store.Book(sid).dir
    web.post(f"/api/books/{sid}/delete")
    assert not (folder / "book.json").exists() and web.get(f"/api/{sid}/model").status_code == 404


def test_the_order_of_the_day_can_be_settled():
    s = add("s.csv", b"Date,Item,Total\n03/04/2026,Tea,3\n05/06/2026,Mug,4\n").json()
    assert s["book"]["ambiguous"]["dates"]
    m = web.post(f"/api/books/{s['session']}/order", json=dict(day_first=False)).json()
    assert m["book"]["options"] == {"day_first": False}
    a = web.post(f"/api/{s['session']}/ask", json=dict(question="sales by month")).json()
    assert a["rows"][0][0] == "2026-03-01"


@pytest.mark.parametrize("bad", ["../../etc", "..%5C..", "0" * 15, "Z" * 16])
def test_only_its_own_folders(bad):
    assert web.get(f"/api/books/{bad}").status_code == 404


@pytest.mark.parametrize("headers", [{"X-Tally": ""}, {"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Host": "evil.example"}])
def test_other_websites_are_refused(sid, headers):
    assert web.post(f"/api/{sid}/ask", json=dict(question="total sales"), headers=headers).status_code in (400, 403)
    assert web.post(f"/api/books/{sid}/delete", headers=headers).status_code in (400, 403)


def test_the_page_allows_only_its_own_scripts():
    r = web.get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"] and "<script>" not in r.text
    assert web.get("/api/docs").status_code == 404


def test_nothing_from_the_data_is_sent_unless_ticked(sid):
    sent = web.get(f"/api/{sid}/sent").text
    assert "Total sale total" in sent and not any(x in sent for x in ("Ann", "Bob", "Tea", "Mug", "19"))


def test_a_key_alone_does_not_send_real_data_to_an_ai(monkeypatch, sid):
    monkeypatch.delenv("TALLY_PLANNER", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    restart()
    assert web.get(f"/api/{sid}/model").json()["planner"] == "rules"


def test_an_unexpected_failure_is_logged_without_the_data(sid, monkeypatch, caplog):
    def broken(*_, **__):
        raise RuntimeError("Ann owes 19.00")
    monkeypatch.setattr(server.Workspace, "ask", broken)
    r = TestClient(app, headers={"X-Tally": "1"}, raise_server_exceptions=False).post(f"/api/{sid}/ask", json=dict(question="x"))
    assert r.status_code == 500 and "Ann" not in r.text
    assert "RuntimeError" in caplog.text and "19.00" not in caplog.text and sid not in caplog.text


def test_values_json_cannot_hold():
    from tally.engine import plain
    assert plain(float("nan")) is None and plain(float("inf")) is None and plain(b"\x00") == "(binary)" and plain([1]) == "[1]"


def test_a_question_saved_while_files_are_being_added_loses_neither(sid, monkeypatch):
    import threading
    first, second = store.Book(sid), store.Book(sid)  # two windows, or two copies of Tally
    real, inside, go = store.importer.load, threading.Event(), threading.Event()

    def slow(*a, **k):
        inside.set()
        go.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(store.importer, "load", slow)
    adding = threading.Thread(target=first.add, args=([("sales feb.csv", FEB)],))
    adding.start()
    inside.wait(5)
    saving = threading.Thread(target=second.keep, args=("t", "q"))
    saving.start()
    go.set()
    adding.join()
    saving.join()
    m = store.Book(sid).meta
    assert len(m["files"]) == 2 and len(m["saved"]) == 1
    second.add([("sales mar.csv", FEB.replace(b"/02/", b"/03/"))])
    assert len(store.Book(sid).meta["files"]) == 3


def test_a_delete_that_fails_says_so(sid, monkeypatch):
    from pathlib import Path

    def busy(self, *_, **__):
        raise PermissionError
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", busy)
        r = web.post(f"/api/books/{sid}/delete")
    assert r.status_code == 422 and store.Book(sid).meta["files"]
