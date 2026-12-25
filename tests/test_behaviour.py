"""The promises Tally makes, one test each, on the messy bank."""
from datetime import date

import duckdb
import pytest

from bench.datasets import BANK_TRUTH, SHOP_TRUTH, build_bank, build_shop
from tally.compiler import compile_query
from tally.model import Filter, GroupBy, NeedsChoice, Query, SemanticModel, Sort, TallyError, WouldDoubleCount
from tally.modeler import propose
from tally.planner import plan
from tally.proof import naive_sql, prove
from tally.sources import open_csv_folder, open_duckdb

TODAY = date(2026, 1, 15)


@pytest.fixture(scope="module")
def bank():
    con = duckdb.connect()
    build_bank(con)
    proposal = propose(con)
    for p in proposal.model.paths:
        p.confirmed = True
    return con, proposal


def run(bank, **kw):
    con, p = bank
    return con.execute(compile_query(p.model, Query(**kw)).sql).fetchall()


def test_refuses_a_split_that_would_double_count(bank):
    with pytest.raises(WouldDoubleCount, match="One transaction can have several dispute"):
        run(bank, measures=["transactions.amount.sum"], group_by=[GroupBy(dimension="disputes.reason")])


def test_two_tables_side_by_side_are_not_inflated(bank):
    con, p = bank
    q = Query(measures=["transactions.amount.sum", "disputes.count"])
    truth = con.execute("select (select sum(amount) from transactions), (select count(*) from disputes)").fetchone()
    assert con.execute(compile_query(p.model, q).sql).fetchone() == truth
    assert con.execute(naive_sql(p.model, q)).fetchone()[0] > truth[0]  # the mistake is real


def test_customers_with_the_same_name_stay_separate(bank):
    rows = run(bank, measures=["customers.count"], group_by=[GroupBy(dimension="customers.full_name")])
    assert [r[2] for r in rows if r[1] == "Sara Haddad"] == [1, 1]


def test_rows_pointing_nowhere_are_kept_as_unknown(bank):
    rows = run(bank, measures=["accounts.count"], group_by=[GroupBy(dimension="customers.segment")])
    assert dict(rows)[None] == 3 and sum(n for _, n in rows) == 130


def test_ranking_leaves_out_unknown(bank):
    rows = run(bank, measures=["accounts.count"], group_by=[GroupBy(dimension="customers.segment")],
               sort=Sort(by="accounts.count"), limit=10)
    assert None not in dict(rows)


@pytest.mark.parametrize("op,want", [("gt", 1), ("gte", 2), ("lt", 1), ("lte", 2)])
def test_comparisons_at_the_exact_boundary(op, want):
    con = duckdb.connect()
    con.execute("create table sale(sale_id int, amount int); insert into sale values (1,10),(2,20),(3,30)")
    m = propose(con).model
    q = Query(measures=["sale.count"], filters=[Filter(dimension="sale.amount", op=op, values=[20])])
    assert con.execute(compile_query(m, q).sql).fetchone()[0] == want


def test_ambiguous_route_is_asked_until_confirmed(bank):
    con, p = bank
    m = p.model.model_copy(deep=True)
    for c in m.paths:
        c.confirmed = False
    q = Query(measures=["accounts.balance.sum"], group_by=[GroupBy(dimension="branches.city")])
    with pytest.raises(NeedsChoice) as e:
        compile_query(m, q)
    assert len(e.value.choices) == 2


def test_proof_catches_a_lookup_key_that_repeats(bank):
    con = duckdb.connect()
    build_bank(con)
    m = bank[1].model
    con.execute("insert into branches values (1, 'Copy', 'Paris', 1)")  # data changed after modelling
    q = Query(measures=["accounts.balance.sum"], group_by=[GroupBy(dimension="branches.city")])
    assert not all(c.passed for c in prove(con, m, q))


def test_hostile_values_stay_values(bank):
    evil = "x'); DROP TABLE accounts; --"
    rows = run(bank, measures=["accounts.count"],
               filters=[Filter(dimension="accounts.status", op="in", values=[evil])])
    assert rows == [(0,)]
    with pytest.raises(TallyError):
        run(bank, measures=["accounts.count"],
            filters=[Filter(dimension="accounts.balance", op="gt", values=["0 OR 1=1"])])


def test_awkward_table_and_column_names():
    con = duckdb.connect()
    con.execute('create table "Order Items"("Line ID" int, "select" varchar, "Net Amount" decimal(9,2))')
    con.execute("""insert into "Order Items" values (1,'a',5),(2,'a',6),(3,'b',7),(4,'b',1)""")
    m = propose(con).model
    p = plan(m, "total net amount by select", TODAY)
    assert p.status == "answer", p.message
    assert [str(r[-1]) for r in con.execute(compile_query(m, p.query).sql).fetchall()] == ["11.00", "8.00"]


@pytest.mark.parametrize("build,truth", [(build_bank, BANK_TRUTH), (build_shop, SHOP_TRUTH)])
def test_modeller_recovers_undeclared_relationships(build, truth):
    con = duckdb.connect()
    build(con)
    got = {(r.table, r.column, r.to_table, r.to_column) for r in propose(con).model.relationships}
    assert got == truth


def test_overlapping_ids_alone_are_not_a_relationship(bank):
    r = [x for x in bank[1].rejected if (x.table, x.column, x.to_table) == ("accounts", "branch_id", "cards")]
    assert r and r[0].match_rate == 1.0 and "by chance" in r[0].reason


def test_being_referenced_does_not_stop_a_table_being_a_fact(bank):
    assert bank[1].model.table("transactions").kind == "fact"


def test_unknown_words_are_never_ignored(bank):
    p = plan(bank[1].model, "total transaction amount by zodiac sign", TODAY)
    assert p.status == "refuse" and "zodiac" in p.message


@pytest.mark.parametrize("q,first,after", [
    ("total fees last quarter", "2025-10-01", "2026-01-01"),
    ("total fees last month", "2025-12-01", "2026-01-01"),
    ("total fees in december 2024", "2024-12-01", "2025-01-01"),
    ("total fees in q4 2024", "2024-10-01", "2025-01-01"),
    ("total fees between 2025-01-05 and 2025-01-09", "2025-01-05", "2025-01-10"),
])
def test_dates(bank, q, first, after):
    f = plan(bank[1].model, q, TODAY).query.filters
    assert [x.values[0] for x in f] == [first, after]


def test_model_survives_a_round_trip_through_yaml(bank):
    m = bank[1].model
    assert SemanticModel.from_yaml(m.to_yaml()) == m


def test_csv_and_duckdb_sources(tmp_path):
    (tmp_path / "My Sales.csv").write_text("sale_id,shop,amount\n1,A,2.5\n2,B,4\n3,A,1\n4,B,1\n")
    con = open_csv_folder(str(tmp_path))
    assert con.execute("select sum(amount) from my_sales").fetchone()[0] == 8.5
    f = tmp_path / "x.duckdb"
    with duckdb.connect(str(f)) as c:
        c.execute("create table t(id int)")
    con = open_duckdb(str(f))
    with pytest.raises(duckdb.Error):
        con.execute("insert into src.main.t values (1)")


@pytest.mark.parametrize("q", [
    "total fees for loans", "number of transactions reason", "transactions segment count",
])
def test_recognised_words_are_not_silently_dropped(bank, q):
    assert plan(bank[1].model, q, TODAY).status != "answer"


def test_counting_owners_counts_each_once(bank):
    con, p = bank
    q = plan(p.model, "how many customers have a loan?", TODAY).query
    want = con.execute("select count(distinct customer_id) from loans").fetchone()
    assert con.execute(compile_query(p.model, q).sql).fetchone() == want


def test_a_word_that_is_both_a_table_and_a_value(bank):
    m = bank[1].model
    assert plan(m, "total balance by branch", TODAY).query.group_by[0].dimension == "branches.branch_name"
    assert plan(m, "number of branch transactions", TODAY).query.filters[0].values == ["BRANCH"]
