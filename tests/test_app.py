"""The app end to end over HTTP, and the AI planners against stand-ins."""
import copy
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from google import genai

from tally import llm
from tally.model import GroupBy, Query
from tally.server import app, spaces

web = TestClient(app, headers={"X-Tally": "1"})


@pytest.fixture(scope="module")
def demo():
    """Building the bank is the slow part, so the tests share one and each starts from the same model."""
    with pytest.MonkeyPatch.context() as m:
        m.setenv("TALLY_PLANNER", "rules")
        sid = web.post("/api/connect", json={"kind": "demo"}).json()["session"]
    return sid, copy.deepcopy(spaces[sid].proposal)


@pytest.fixture()
def sid(demo):
    sid, fresh = demo
    space = spaces[sid]
    space.proposal, space.planner, space.provider = copy.deepcopy(fresh), "rules", None
    return sid


def ask(sid, q):
    return web.post(f"/api/{sid}/ask", json={"question": q}).json()


def confirm(sid):
    for q in web.get(f"/api/{sid}/model").json()["questions"]:
        r = next(c for c in q["choices"] if c["suggested"])["route"]
        web.post(f"/api/{sid}/route", json=dict(table=q["table"], to_table=q["to_table"], route=r))


def test_only_real_forks_are_asked_and_answers_carry_over(sid):
    qs = web.get(f"/api/{sid}/model").json()["questions"]
    assert {(q["table"], q["to_table"]) for q in qs} == {("accounts", "branches"), ("loans", "branches")}
    first = ask(sid, "total transaction amount by region")
    assert first["status"] == "clarify" and first["route_question"]["table"] == "accounts"
    confirm(sid)
    assert all(p.confirmed for p in spaces[sid].model.paths)
    assert ask(sid, "total transaction amount by region")["status"] == "answer"


def test_the_other_route_gives_another_answer(sid):
    confirm(sid)
    a = ask(sid, "total balance by city")
    q = web.get(f"/api/{sid}/model").json()["questions"][0]
    other = next(c for c in q["choices"] if not c["suggested"])["route"]
    web.post(f"/api/{sid}/route", json=dict(table=q["table"], to_table=q["to_table"], route=other))
    b = ask(sid, "total balance by city")
    assert a["rows"] != b["rows"] and any("home branch" in x for x in b["assumptions"])


def test_records_behind_a_figure_add_up_to_it(sid):
    confirm(sid)
    a = ask(sid, "total balance by city")
    for row in a["rows"]:
        r = web.post(f"/api/{sid}/rows", json=dict(query=a["query"], measure=a["query"]["measures"][0], group=row[:1])).json()
        at = r["columns"].index("balance")
        assert sum(x[at] for x in r["rows"]) == pytest.approx(row[1])


def test_trap_is_reported(sid):
    a = ask(sid, "total transaction amount and number of disputes")
    assert a["trap"]["items"][0]["wrong"] > a["trap"]["items"][0]["right"]


def test_changed_data_withholds_the_number(sid):
    confirm(sid)
    spaces[sid].con.execute("insert into branches values (1, 'Copy', 'Paris', 1)")
    try:
        a = ask(sid, "total balance by city")
    finally:
        spaces[sid].con.execute("delete from branches where branch_name = 'Copy'")
    assert a["status"] == "withheld" and "rows" not in a
    assert ask(sid, "total balance by city")["status"] == "answer"


def test_changing_one_part_asks_again(sid):
    confirm(sid)
    a = ask(sid, "total loan principal by region for car loans")
    assert [p["kind"] for p in a["pieces"]] == ["measure", "group", "filter"]
    whole = web.post(f"/api/{sid}/query", json=a["query"] | {"filters": []}).json()
    assert whole["status"] == "answer" and sum(r[-1] for r in whole["rows"]) > sum(r[-1] for r in a["rows"])
    labels = [r["label"] for r in a["regroup"]]
    assert "customer segment" in labels and "transaction channel" not in labels  # would double count
    for r in a["regroup"]:
        b = web.post(f"/api/{sid}/query", json=a["query"] | {"group_by": [r["group"]]}).json()
        assert b["status"] == "answer", r
    assert web.post(f"/api/{sid}/query", json=a["query"] | {"measures": ["nope"]}).status_code == 422


def test_the_sql_on_screen_is_the_sql_that_ran(sid):
    confirm(sid)
    for q in ("total balance by branch", "top 3 customers by total balance", "how many customers have a loan",
              "total transaction amount and number of disputes by channel in 2025"):
        a = ask(sid, q)
        assert "\n".join(x["text"] for x in a["lines"]) == a["sql"]
        assert [tuple(r) for r in spaces[sid].con.execute(a["sql"]).fetchall()] and "m0" not in a["sql"]
        shown = {x["kind"] for x in a["lines"]} - {""}
        assert shown == {s["kind"] for s in a["steps"]}, q
    for q, clue in (("total loan principal by month", "DATE_TRUNC"), ("total balance by branch", "branch.branch_name"),
                    ("total transaction amount and number of disputes by channel", "TRIM")):
        assert {x["kind"] for x in ask(sid, q)["lines"] if clue in x["text"]} == {"group"}, q


def test_schema_page(sid):
    s = web.get(f"/api/{sid}/schema").json()
    assert s["design"]["fact"] == "transactions" and s["design"]["shape"] == "star" and s["design"]["draft"]
    assert [q["table"] for q in s["routes"]] == ["accounts"] and [q["table"] for q in s["questions"]] == ["accounts"]
    confirm(sid)
    body = dict(about="kind", table="accounts", value="dimension")
    assert web.post(f"/api/{sid}/decide", json=body).status_code == 200
    s = web.get(f"/api/{sid}/schema", params=dict(shape="snowflake")).json()
    assert s["design"]["shape"] == "snowflake" and not s["design"]["draft"]
    assert "Accounts" not in [f["title"] for f in s["facts"]]
    assert ask(sid, "total balance by branch")["status"] == "answer"  # balances can still be asked about
    assert web.post(f"/api/{sid}/decide", json=body | {"value": "nonsense"}).status_code == 422
    assert web.get(f"/api/{sid}/schema", params=dict(shape="round")).status_code == 422


def test_errors_are_readable(sid):
    assert web.post("/api/connect", json={"kind": "csv", "location": "/nope"}).status_code == 422
    assert web.post("/api/gone/ask", json={"question": "x"}).status_code == 404
    assert web.get("/", headers={"host": "evil.example"}).status_code == 400


class FakeClaude:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self.parse))

    def parse(self, **kw):
        self.calls.append(kw)
        r = self.replies.pop(0)
        return SimpleNamespace(stop_reason="refusal" if r is None else "end_turn", parsed_output=r)


def test_claude_plans_go_through_the_same_compiler(sid):
    m = spaces[sid].model
    bad = llm.Reply(status="answer", query=Query(measures=["transactions.amount.sum"], group_by=[GroupBy(dimension="disputes.reason")]))
    p = llm.plan(m, "amount by dispute reason", provider=llm.Claude(FakeClaude(bad)))
    assert p.status == "refuse" and "more than once" in p.message


def test_claude_gets_one_retry_for_an_invented_name(sid):
    m = spaces[sid].model
    wrong = llm.Reply(status="answer", query=Query(measures=["profit"]))
    right = llm.Reply(status="answer", query=Query(measures=["transactions.count"]))
    c = FakeClaude(wrong, right)
    assert llm.plan(m, "x", provider=llm.Claude(c)).status == "answer" and "profit" in c.calls[1]["messages"][0]["content"]
    # When it can't be put in Tally's format after that, it goes to the Wren layer.
    assert llm.plan(m, "x", provider=llm.Claude(FakeClaude(None, None))).status == "beyond"


@pytest.fixture()
def google():
    """A local stand-in for Google's server, so the real SDK builds and parses real HTTP."""
    seen, answers = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            code, body = answers.pop(0)
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    client = genai.Client(api_key="test", http_options={"base_url": f"http://127.0.0.1:{server.server_port}"})
    yield llm.Gemini(client), seen, answers
    server.shutdown()


def said(reply):
    return 200, {"candidates": [{"content": {"role": "model", "parts": [{"text": reply}]}, "finishReason": "STOP"}]}


def test_gemini_over_real_http(sid, google):
    provider, seen, answers = google
    m = spaces[sid].model
    answers += [said('{"status":"answer","query":{"measures":["profit"]}}'),
                said('{"status":"answer","query":{"measures":["transactions.count"]}}')]
    p = llm.plan(m, "how many transactions", provider=provider)
    assert p.status == "answer" and p.planner == "gemini" and len(seen) == 2
    sent = json.dumps(seen)
    assert "Sara Haddad" not in sent and "'profit'" in sent
    config = seen[0]["generationConfig"]
    assert config["responseMimeType"] == "application/json" and '"default"' not in json.dumps(config)


@pytest.mark.parametrize("code,words", [(429, "free limit"), (403, "rejected the key"), (500, "error (500)"),
                                        (503, "overloaded"), (504, "overloaded")])
def test_gemini_problems_are_not_reported_as_unanswerable(sid, google, code, words):
    provider, _, answers = google
    answers += [(code, {"error": {"code": code, "message": "x", "status": "X"}})] * 12
    space = spaces[sid]
    space.planner, space.provider = "gemini", provider
    a = ask(sid, "how much money moved")
    assert a["status"] == "unavailable" and words in a["message"]
    # A question the offline reader fully understands doesn't have to wait.
    a = ask(sid, "how many transactions")
    assert a["status"] == "answer" and "Read without AI" in a["assumptions"][0] and words in a["assumptions"][0]


def test_an_unusable_reply_is_not_called_an_outage(sid, google):
    provider, _, answers = google
    answers += [said("not json"), said("")] + [said("")] * 3
    space = spaces[sid]
    space.planner, space.provider = "gemini", provider
    assert ask(sid, "how much money moved")["status"] == "refuse"
    answers += [said("not json"), said("")]
    assert ask(sid, "how many transactions")["planner"] == "rules"


def test_the_benchmark_waits_for_limits_and_never_pays_twice(tmp_path):
    from bench.run import Patient, SqlReply

    class Limited:
        name, calls, models = "gemini", 0, ["test"]

        def reply(self, *_):
            self.calls += 1
            if self.calls == 1:
                raise llm.Busy("wait")
            return SqlReply(status="refuse")

    inner = Limited()
    waits = []
    for _ in range(2):
        r = Patient(inner, pace=0, folder=tmp_path, sleep=waits.append).reply("s", "q", SqlReply)
    assert r.status == "refuse" and inner.calls == 2 and 20 in waits


def test_a_gemini_key_alone_never_covers_real_data(monkeypatch):
    for k in ("TALLY_PLANNER", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    assert llm.choose(demo=True) == "gemini" and llm.choose(demo=False) == "rules"
    monkeypatch.setenv("TALLY_PLANNER", "gemini")
    assert llm.choose(demo=False) == "gemini"


def test_people_are_not_sent_to_the_model(sid):
    assert "Sara Haddad" not in llm.describe(spaces[sid].model)
