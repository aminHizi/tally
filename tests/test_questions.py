"""Questions that are not a plain total: records, percentages, ratios, change, "with" and "without"."""
import duckdb
import pytest

from bench.datasets import build_bank
from tally.compiler import compile_query
from tally.engine import Workspace
from tally.model import Filter, GroupBy, Misshapen, Query, TallyError
from tally.spelling import closest

F = lambda d, op, *v: dict(dimension=d, op=op, values=list(v))


@pytest.fixture(scope="module")
def w():
    con = duckdb.connect()
    build_bank(con)
    w = Workspace(con, "bank", "rules")
    for p in w.model.paths:
        p.confirmed = True
    return w


def one(w, sql):
    return w.con.execute(sql).fetchall()


def ask(w, q):
    a = w.ask(q)
    assert a["status"] == "answer", (q, a["message"])
    assert a["checks"] and all(c["passed"] for c in a["checks"])
    return a


@pytest.mark.parametrize("q,count,matched", [
    ("give me an example of the transactions", 10, 4000), ("3 examples of loans", 3, 90),
    ("latest 5 loans", 5, 90), ("last 3 transactions", 3, 4000), ("which accounts are frozen?", 8, 8), ("list customers without a loan", 26, 26),
])
def test_asking_for_records(w, q, count, matched):
    a = ask(w, q)
    assert (len(a["rows"]), a["matched"]) == (count, matched) and a["query"]["records"]


def test_biggest_and_latest_are_really_first(w):
    assert [r[0] for r in ask(w, "show me the 5 biggest transactions")["rows"]] == [
        r[0] for r in one(w, "select tx_id from transactions order by amount desc, tx_id limit 5")]
    assert ask(w, "latest loan")["rows"][0][6] == str(one(w, "select max(start_date) from loans")[0][0])


@pytest.mark.parametrize("q,sql", [
    ("how many customers have no loan", "select count(*) from customers where customer_id not in (select customer_id from loans)"),
    ("how many customers made a transaction", """select count(*) from customers where customer_id in
        (select cust_id from accounts join transactions using (account_id))"""),
    ("how many customers have an account", "select count(*) from customers where customer_id in (select cust_id from accounts)"),
    # The month is about the transactions, not about when the account was opened.
    ("how many accounts had no transactions in December 2025", """select count(*) from accounts where account_id not in
        (select account_id from transactions where year(tx_date)=2025 and month(tx_date)=12)"""),
    ("what percentage of accounts are frozen", "select 100.0*avg((status='frozen')::int) from accounts"),
])
def test_figures_that_need_more_than_a_total(w, q, sql):
    assert float(ask(w, q)["rows"][0][-1]) == pytest.approx(float(one(w, sql)[0][0]))


def test_per_a_thing_without_a_name_is_a_division(w):
    rows = ask(w, "number of disputes per transaction for each channel")["rows"]
    assert all(r[-1] == pytest.approx(r[1] / r[2]) for r in rows) and len(rows) == 4


def test_a_limit_on_a_count_is_not_a_limit_on_a_column(w):
    want = one(w, "select count(*) from (select cust_id from accounts join customers on cust_id=customer_id group by 1 having count(*)>3)")
    assert len(ask(w, "customers with more than 3 accounts")["rows"]) == want[0][0]
    assert len(ask(w, "branches having at least 22 accounts")["rows"]) == 3  # "Branch" is also a channel


def test_change_skips_over_a_missing_month():
    con = duckdb.connect()
    con.execute("""create table sales(id int, day date, amount decimal(9,2));
        insert into sales values (1,'2025-01-05',100),(2,'2025-02-05',150),(3,'2025-04-05',300),(4,'2025-05-05',150)""")
    a = ask(Workspace(con, "s", "rules"), "growth of sales amount by month")
    assert [r[-1] for r in a["rows"]] == [None, 50.0, None, -50.0]  # April isn't compared with February


@pytest.mark.parametrize("bad", [
    dict(measures=["accounts.count"], share=True), dict(measures=["accounts.balance.avg"], part=[F("accounts.status", "in", "open")]),
    dict(measures=["accounts.count"], change=True, group_by=[dict(dimension="accounts.status")]),
    dict(records="accounts", measures=["accounts.count"]), dict(measures=["accounts.count"], divide_by="accounts.count"),
    dict(measures=["loans.count"], links=[dict(owner="cards", table="loans")]),
    dict(measures=["accounts.count"], having=[dict(measure="loans.count", op="gt", value=1)], group_by=[dict(dimension="accounts.status")]),
])
def test_parts_that_do_not_fit_are_refused(w, bad):
    with pytest.raises(TallyError):
        compile_query(w.model, Query.model_validate(bad))


def test_a_slip_is_put_right_out_loud_and_an_unknown_word_never_is(w):
    a = ask(w, "totl transacton amount by chanel")
    assert a["rows"] == ask(w, "total transaction amount by channel")["rows"] and len(a["assumptions"]) == 3
    for q in ("total proffit", "number of employes", "total cost"):
        assert w.ask(q)["status"] == "refuse", q
    assert closest("Lyonn", ["Lyon", "Nice"]) == ["Lyon"] and not closest("Paris", ["Lyon", "Nice"])


def test_values_from_the_ai_are_matched_to_the_data(w):
    def people(name):
        q = Query(records="customers", filters=[F("customers.full_name", "in", name)])
        w.planner, w.provider = "claude", type("P", (), dict(name="claude", reply=lambda *_: _reply(q)))()
        try:
            return w.ask(f"show me {name}")
        finally:
            w.planner = "rules"
    assert len(people("sara haddad")["rows"]) == 2
    slip = people("Sarah Haddad")  # never pick a person for someone
    assert slip["status"] == "clarify" and slip["options"] == ["show me Sara Haddad"]
    assert people("Zoe Zimmer")["status"] == "refuse"


def _reply(q):
    from tally.llm import Reply
    return Reply(status="answer", query=q)


def test_the_question_before_is_only_sent_as_a_query(w):
    from tally import llm
    seen = []

    class P:
        name = "claude"

        def reply(self, system, question, shape):
            seen.append(question)
            return shape(status="answer", follow_up=True, query=Query(measures=["transactions.count"]))
    before = Query(measures=["transactions.fee.sum"])
    assert llm.plan(w.model, "and how many?", provider=P(), previous=before).follow_up
    assert not llm.plan(w.model, "how many transactions?", provider=P()).follow_up
    assert "transactions.fee.sum" in seen[0] and "before" not in seen[1]


def test_a_refusal_offers_questions_that_work(w):
    a = w.ask("give me the profit")
    assert a["status"] == "refuse" and a["options"]
    assert all(w.ask(q)["status"] == "answer" for q in a["options"])


def test_the_ai_is_not_offered_counts_of_things_that_may_not_exist(w):
    from tally import llm
    offered = llm.describe(w.model)
    assert "accounts.cust_id.count_distinct" not in offered  # 3 accounts point at customers who don't exist
    assert "transactions.account_id.count_distinct" in offered


def test_a_grouped_figure_wins_over_a_list(w):
    from tally import llm
    q = Query(records="customers", measures=["accounts.count"], group_by=[dict(dimension="customers.full_name")],
              having=[dict(measure="accounts.count", op="gt", value=3)])
    p = llm.plan(w.model, "x", provider=type("P", (), dict(name="claude", reply=lambda *_: _reply(q)))())
    assert p.status == "answer" and not p.query.records


@pytest.mark.parametrize("asked,limit", [("pull up the loans that are late", None), ("a few loans", 10), ("3 loans", 10)])
def test_a_list_is_only_cut_short_on_request(w, asked, limit):
    from tally import llm
    q = Query(records="loans", limit=10)
    p = llm.plan(w.model, asked, provider=type("P", (), dict(name="claude", reply=lambda *_: _reply(q)))())
    assert p.query.limit == limit


SAME_AS = [  # wordings that were once misread, each against SQL written by hand
    ("give me an example of a transaction that fee is the highest", "select max(fee) from transactions", -1),
    ("the loan with the biggest principal", "select max(principal) from loans", None),
    ("account with the lowest balance", "select min(balance) from accounts", None),
    ("which channel has the highest average fee", "select max(f) from (select avg(fee) f from transactions group by upper(trim(channel)))", -1),
    ("which city has the highest total balance", "select max(s) from (select sum(balance) s from accounts a join branches b on b.id=a.branch_id group by city)", -1),
    ("branch with the most accounts", "select max(n) from (select count(*) n from accounts group by branch_id)", -1),
    ("which month had the most transactions", "select max(n) from (select count(*) n from transactions group by date_trunc('month', tx_date))", -1),
]


@pytest.mark.parametrize("q,sql,at", SAME_AS)
def test_highest_and_most_mean_what_they_say(w, q, sql, at):
    a = ask(w, q)
    want = float(w.con.execute(sql).fetchone()[0])
    assert a["status"] == "answer" and len(a["rows"]) == 1
    row = a["rows"][0]
    assert (row[at] == pytest.approx(want)) if at else any(isinstance(v, float) and v == pytest.approx(want) for v in row)


@pytest.mark.parametrize("q,where", [
    ("transactions with fee over 3 and amount below 100", "fee>3 and amount<100"),
    ("transactions with amount between 100 and 200", "amount between 100 and 200"),
    ("how many transactions not at the ATM", "upper(trim(channel))<>'ATM'"),
    ("number of transactions except at the ATM or online", "upper(trim(channel)) not in ('ATM','ONLINE')"),
])
def test_every_condition_lands_on_the_right_column(w, q, where):
    a = ask(w, q)
    want = w.con.execute(f"select count(*) from transactions where {where}").fetchone()[0]
    assert (a["matched"] if a["query"]["records"] else a["rows"][0][0]) == want


def test_a_limit_on_customers_is_on_their_total(w):
    want = w.con.execute("select count(*) from (select cust_id from accounts join customers on customer_id=cust_id group by 1 having sum(balance)>50000)").fetchone()[0]
    rows = [r for r in ask(w, "customers with a balance over 50000")["rows"] if r[1] is not None]
    assert len(rows) == want


@pytest.mark.parametrize("q", [
    "total fee highest", "average fee of the highest transactions", "fee of the highest transaction", "transactions without a fee",
    "loan with the highest interest rate and lowest principal", "how many transactions have the highest fee",
    "number of customers with the highest balance", "average balance of the biggest branch",
])
def test_what_it_cannot_fit_it_does_not_half_answer(w, q):
    assert w.ask(q)["status"] in ("clarify", "refuse")


def test_a_share_is_never_of_the_chosen_groups_only(w):
    q = Query(measures=["loans.count"], group_by=[GroupBy(dimension="loans.status")], share=True,
              filters=[Filter(dimension="loans.status", op="in", values=["late", "repaid"])])
    with pytest.raises(Misshapen, match="chosen groups only"):
        compile_query(w.model, q)
