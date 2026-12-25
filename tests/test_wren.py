"""The Wren layer: SQL written by an AI, and everything that stands between it and the page."""
import duckdb
import pytest

from bench.datasets import build_bank
from tally import llm
from tally.engine import Workspace
from tally.model import Query, Sort
from tally.wren import Rejected, Written

pytest.importorskip("wren", reason="WrenAI is optional")


@pytest.fixture(scope="module")
def w():
    con = duckdb.connect()
    build_bank(con)
    space = Workspace(con, "bank", "rules")
    for p in space.model.paths:
        p.confirmed = True
    space.planner = "claude"
    return space


class Script:
    """Replies in order, and remembers what it was asked."""
    name = "claude"

    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def reply(self, system, question, shape):
        self.asked.append(question)
        return self.replies.pop(0)


BEYOND = llm.Reply(status="beyond")


def ask(w, *replies, q="median fee by channel"):
    w.provider = Script(BEYOND, *replies)
    return w.ask(q)


def sql(text):
    return Written(status="answer", sql=text, reading="What it does.")


def test_an_answer_beyond_the_format_goes_through_wren(w):
    a = ask(w, sql("select channel, median(fee) as median_fee from transactions group by channel"))
    want = w.con.execute("select upper(trim(channel)), median(fee) from transactions group by 1").fetchall()
    assert a["status"] == "answer" and a["kind"] == "sql" and a["query"] is None
    assert sorted(map(tuple, a["rows"])) == sorted((c, float(m)) for c, m in want)  # 'atm' and ' ATM' are one channel
    assert a["columns"][1]["label"] == "Median fee"


@pytest.mark.parametrize("bad", [
    "delete from accounts", "select 1; drop table accounts", "copy accounts to 'x.csv'", "attach 'x.db'",
    "select * from read_csv('C:/x.csv')", "select read_text('C:/x') from accounts", "select * from 'C:/x.csv'",
    "select getenv('PATH')", "select current_setting('home_directory')", "select * from duckdb_settings()",
    "select * from information_schema.tables", "select * from main.accounts", "select secret from accounts",
    "with recursive x as (select 1 a union all select a+1 from x) select * from x", "not sql at all",
])
def test_only_reads_of_this_data_are_accepted(w, bad):
    before = w.con.execute("select count(*) from accounts").fetchone()
    a = ask(w, sql(bad), sql(bad), sql(bad))
    assert a["status"] == "refuse" and "sql" not in a
    assert w.con.execute("select count(*) from accounts").fetchone() == before


REPEATS = [
    "select l.purpose, sum(p.amount)/sum(l.principal) from loans l join loan_payments p on p.loan_id=l.loan_id group by 1",
    "select count(c.customer_id) from customers c join accounts a on a.cust_id=c.customer_id",
    "select sum(a.balance) from accounts a, branches b",
    "select sum(b) from (select a.balance b from accounts a join transactions t on t.account_id=a.account_id)",
    "with x as (select a.balance*2 b from accounts a join cards k on k.account_id=a.account_id), y as (select b from x) select avg(b) from y",
    "select sum(t.amount) from transactions t join accounts a on t.account_id=a.account_id join cards k on k.account_id=a.account_id",
    "select median(l.principal) from loans l join accounts a on a.cust_id=l.customer_id",
    "select count(*) from cards k join transactions t on t.account_id=k.account_id",
    "select sum(l.principal - p.amount) from loans l join loan_payments p on p.loan_id=l.loan_id",
    "select sum(case when l.status='late' then 1 end) from loans l join loan_payments p on p.loan_id=l.loan_id",
    "select max(l.start_date), avg(x) from (select l.loan_id i, l.principal - p.amount x from loans l join loan_payments p on p.loan_id=l.loan_id) q join loans l on l.loan_id=q.i",
    # Found by a second model that was asked to break the check.
    "with a as (select amount x from transactions), b as (select amount x from transactions) select sum(x) from (select * from a union all select * from b) u",
    "select sum(l.principal * p.payment_id) from loans l join loan_payments p on p.loan_id=l.loan_id",
    "select sum(x) from (select l.principal x from loans l join loan_payments p using (loan_id) union all select principal from loans where false) u",
    "select sum(l.principal) from loans l join customers c on c.customer_id=l.customer_id or 1=1",
    "select sum(l.principal) from loans l join customers c on not (c.customer_id=l.customer_id)",
    "select sum(l.principal) from loans l cross join customers c where c.customer_id=l.customer_id or c.segment='Retail'",
    "select sum(l.principal) from loans l join loan_payments p on p.loan_id=l.loan_id or p.payment_id=l.loan_id",
    "select sum(a) from (select distinct p.payment_id, l.principal a from loans l join loan_payments p on p.loan_id=l.loan_id) q",
    "select sum(a) from (select max(l.principal) a from loans l join loan_payments p on p.loan_id=l.loan_id group by p.payment_id) q",
    "select sum(a) from (select l.principal a from loans l join loan_payments p on p.loan_id=l.loan_id group by l.principal, p.payment_id) q",
    "select sum(a) from (select distinct amount a from transactions) q",
    "select sum(a) from (select principal a from loans union all select principal from loans) q",
    "select sum(a) from (select principal a from loans union select amount from loan_payments) q",
    "select sum(x) from (select sum(amount) over (partition by account_id) x from transactions) q",
    "select sum(x) from (select (select l.principal from loans l where l.loan_id=p.loan_id) x from loan_payments p) q",
    "select kurtosis(l.principal) from loans l join loan_payments p on p.loan_id=l.loan_id",
]
UNSOUND = [
    "select sum((select l.principal from loans l where l.loan_id=p.loan_id)) from loan_payments p",
    "select sum(l.principal) from loans l, (select max(loan_id) m, unnest([1,2,3]) n from loans) t",
    "select sum(distinct amount) from transactions",
    "select sum(l.principal) from loans l, lateral (select * from loan_payments p where p.loan_id=l.loan_id) x",
    "select account_id, sum(amount) from transactions group by rollup(account_id)",
    "select count(*) from transactions, generate_series(1, 1000000000)", "select repeat('x', 1000000000) from accounts",
]
FINE = [
    "select c.full_name, sum(a.balance) from customers c join accounts a on a.cust_id=c.customer_id group by c.customer_id, c.full_name",
    "with p as (select loan_id, sum(amount) s from loan_payments group by 1) select l.purpose, sum(p.s)/sum(l.principal) from loans l left join p on p.loan_id=l.loan_id group by 1",
    "select count(distinct c.customer_id) from customers c join accounts a on a.cust_id=c.customer_id",
    "select avg(d.opened_on - t.tx_date) from disputes d join transactions t on t.tx_id=d.tx_id",
    "with x as (select date_diff('day', t.tx_date, d.opened_on) n from disputes d join transactions t on t.tx_id=d.tx_id) select median(n) from x",
    "select sum(case when b.city='Lyon' then a.balance end) from accounts a join branches b on b.id=a.branch_id",
    "select max(a.balance) from accounts a join transactions t on t.account_id=a.account_id",
    "with s as (select sum(balance) t from accounts) select a.status, sum(a.balance)/max(s.t) from accounts a cross join s group by 1",
    "select count(*) from accounts where balance > (select avg(balance) from accounts)",
    "select b.city, sum(t.fee) from transactions t join accounts a on a.account_id=t.account_id join branches b on b.id=a.branch_id group by 1",
    "select date_trunc('month', tx_date) m, sum(sum(fee)) over (order by date_trunc('month', tx_date)) r from transactions group by 1",
    "select sum(p.amount * l.interest_rate) from loan_payments p join loans l on l.loan_id=p.loan_id",
    "select sum(x) from (select max(l.principal) x from loans l join loan_payments p on p.loan_id=l.loan_id group by l.loan_id) q",
    "select sum(x) from (select distinct l.loan_id, l.principal x from loans l join loan_payments p on p.loan_id=l.loan_id) q",
    "select sum(x) from (select principal x from loans union all select amount from loan_payments) q",
    "select avg(g) from (select tx_date - lag(tx_date) over (partition by account_id order by tx_date, tx_id) g from transactions) q",
]


@pytest.mark.parametrize("text", REPEATS)
def test_totals_over_repeated_rows_are_refused(w, text):
    ask(w, sql("select 1 as one"))
    with pytest.raises(Rejected, match="several times"):
        w._wren.plan(text)


@pytest.mark.parametrize("text", UNSOUND)
def test_what_cannot_be_traced_is_refused(w, text):
    ask(w, sql("select 1 as one"))
    with pytest.raises(Rejected):
        w._wren.plan(text)


def test_a_count_over_a_join_says_what_it_counts(w):
    a = ask(w, sql("select count(*) as loans_with_payments from loans l join loan_payments p on p.loan_id=l.loan_id"))
    assert "The count is of loan payments." in a["assumptions"]


@pytest.mark.parametrize("text", FINE)
def test_sound_sql_is_accepted_and_gives_the_same_figures(w, text):
    ask(w, sql("select 1 as one"))
    planned, *_ = w._wren.plan(text)
    _, rows = w._wren.run(w.con, planned, 5000)
    assert sorted(map(repr, rows)) == sorted(map(repr, w.con.execute(text).fetchall()))


def test_the_ai_is_told_why_and_can_put_it_right(w):
    a = ask(w, sql(REPEATS[1]), sql("select count(*) as customers from customers"), q="customers with accounts")
    assert a["status"] == "answer" and "several times" in w.provider.asked[2]


def test_it_may_still_decline(w):
    a = ask(w, Written(status="refuse", message="There are no salaries here."), q="median salary")
    assert a["status"] == "refuse" and a["message"] == "There are no salaries here."


def test_a_shared_highest_value_is_mentioned(w):
    w.planner = "rules"
    try:
        a = w.ask("give me an example of a transaction that fee is the highest")
    finally:
        w.planner = "claude"
    top, n = w.con.execute("select max(fee), count(*) filter (where fee=(select max(fee) from transactions)) from transactions").fetchone()
    assert [r[-1] for r in a["rows"]] == [float(top)]
    assert n == 1 or any(f"{n:,} transactions share" in t for t in a["assumptions"])


def test_gemini_moves_on_to_a_model_that_still_has_allowance():
    g = llm.Gemini(client=object(), models=["a", "b"])
    tried = []

    def reply(model, *_):
        tried.append(model)
        if model == "a":
            raise llm.Busy("used up")
        return "ok"
    g._reply = reply
    assert g.reply("s", "q", None) == g.reply("s", "q", None) == "ok"
    assert tried == ["a", "b", "b"]  # the one that ran out rests


@pytest.mark.parametrize("library", ["httpx", "httpx2"])
@pytest.mark.parametrize("error,kind", [("ReadTimeout", llm.Busy), ("ConnectError", llm.Unavailable), ("RemoteProtocolError", llm.Unavailable)])
def test_a_slow_or_missing_gemini_never_crashes_the_page(library, error, kind):
    lib = pytest.importorskip(library)

    class Models:
        def generate_content(self, **_):
            raise getattr(lib, error)("no")
    client = type("C", (), {"models": Models()})()
    with pytest.raises(kind) as e:
        llm.Gemini(client=client, models=["a", "b"]).reply("s", "q", Written)
    assert "Gemini" in str(e.value)


def test_a_forgotten_split_is_sent_back_once(w):
    flat = llm.Reply(status="answer", query=dict(measures=["loans.count"]))
    split = llm.Reply(status="answer", query=dict(measures=["loans.count"], group_by=[dict(dimension="loans.purpose")]))
    s = Script(flat, split)
    assert len(llm.plan(w.model, "number of loans for each purpose", provider=s).query.group_by) == 1 and len(s.asked) == 2
    assert llm.plan(w.model, "number of loans by our bank", provider=Script(flat, flat)).status == "answer"
    # The offline reader understands this one, so it steps in; where it can't, the question goes on to Wren.
    assert llm.plan(w.model, "number of loans for each purpose", provider=Script(flat, flat)).query.group_by
    assert llm.plan(w.model, "loans handed out for each purpose", provider=Script(flat, flat)).status == "beyond"


def test_a_follow_up_is_told_which_way_the_last_answer_was_sorted(w):
    before = Query(records="transactions", sort=Sort(by="transactions.fee"), limit=1)
    s = Script(llm.Reply(status="answer", query=before, follow_up=True))
    p = llm.plan(w.model, "only the ones at the ATM", provider=s, previous=before)
    assert '"descending": true' in s.asked[0] and p.follow_up and p.query.limit == 1
