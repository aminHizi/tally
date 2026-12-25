"""The star and snowflake designs: built for real in a scratch database, then compared with Tally's own answers."""
from datetime import date

import duckdb
import pytest

from bench.datasets import build_bank, build_shop
from tally.engine import Workspace
from tally.model import Query, TallyError
from tally.schema import decide, design, facts, questions, views


def work(build):
    con = duckdb.connect()
    if callable(build):
        build(con)
    else:
        con.execute(build)
    return Workspace(con, "test", "rules")


@pytest.fixture(scope="module")
def bank():
    w = work(build_bank)
    for q in w.questions():
        w.choose_path(q["table"], q["to_table"], next(c["route"] for c in q["choices"] if c["suggested"]))
    return w


AIRPORTS = """
CREATE TABLE airports AS SELECT i AS airport_id, 'Airport ' || i AS airport_name, 1 + i % 3 AS country_id FROM range(1, 13) t(i);
CREATE TABLE countries AS SELECT i AS country_id, 'Country ' || i AS country_name FROM range(1, 4) t(i);
CREATE TABLE flights AS SELECT i AS flight_id, 1 + i % 12 AS origin_airport_id, 1 + (i * 5 + 3) % 12 AS destination_airport_id,
  DATE '2025-01-01' + CAST(i % 300 AS INT) AS departed_on, DATE '2025-01-02' + CAST(i % 300 AS INT) AS arrived_on,
  CAST(50 + i % 90 AS DECIMAL(10,2)) AS fare FROM range(1, 401) t(i);
"""


@pytest.mark.parametrize("build", [build_bank, build_shop, AIRPORTS])
@pytest.mark.parametrize("shape", ["star", "snowflake"])
def test_every_design_builds_and_keeps_every_row(build, shape):
    w = work(build)
    assert facts(w.model)
    for f in facts(w.model):
        s = w.schema(f.name, shape)["design"]
        assert all(c["passed"] for c in s["checks"]), (f.name, s["checks"])
        db = w.con.cursor()
        db.execute("BEGIN")
        db.execute(s["sql"])  # the SQL on the page really runs
        fact = s["nodes"][0]
        rows = db.execute(f'SELECT COUNT(*) FROM "{fact["view"]}"').fetchone()[0]
        assert rows == f.rows
        by = {n["id"]: n for n in s["nodes"]}
        for link in s["links"]:  # every link in the picture is a join that finds one row at most
            a, b = by[link["source"]], by[link["target"]]
            key = next(x["name"] for x in b["fields"] if x["what"] == "key")
            n = db.execute(f'SELECT COUNT(*) FROM "{a["view"]}" x LEFT JOIN "{b["view"]}" y ON x."{link["column"]}" = y."{key}"')
            assert n.fetchone()[0] == db.execute(f'SELECT COUNT(*) FROM "{a["view"]}"').fetchone()[0]
        db.execute("ROLLBACK")


def test_the_star_gives_the_same_answer_as_tally(bank):
    db = bank.con.cursor()
    db.execute("BEGIN")
    db.execute(bank.schema("transactions", "star")["design"]["sql"])
    star = db.execute("""SELECT region_name, SUM(amount) FROM fact_transaction LEFT JOIN dim_branch ON branch_key = id
                         GROUP BY 1 ORDER BY 1""").fetchall()
    db.execute("ROLLBACK")
    a = bank.answer(Query(measures=["transactions.amount.sum"], group_by=[{"dimension": "regions.region_name"}]))
    assert {r[0]: float(r[1]) for r in star} == pytest.approx({r[-2]: r[-1] for r in a["rows"]})


def test_star_folds_small_lookups_and_snowflake_keeps_them(bank):
    star = {n.id: n for n in design(bank.model, "transactions")["nodes"]}
    assert set(star) == {"transactions", "(calendar)", "accounts", "customers", "branches"}
    assert star["branches"].folded == ["regions"] and star["accounts"].folded == ["account_types"]
    flake = design(bank.model, "transactions", "snowflake")
    assert {"regions", "account_types"} <= {n.id for n in flake["nodes"]}
    assert ("branches", "regions") in {(x["source"], x["target"]) for x in flake["links"]}
    assert bank.schema("transactions")["left_out"] == [dict(name="cards", title="cards")]


def test_money_from_a_repeated_table_is_left_out_and_rates_are_not_summed(bank):
    nodes = {n.id: n for n in design(bank.model, "transactions")["nodes"]}
    assert "balance" not in [f.name for f in nodes["accounts"].fields] and "Balance is left out" in nodes["accounts"].notes[0]
    loan = {f.name: f.what for f in design(bank.model, "loans")["nodes"][0].fields}
    assert loan["principal"] == "measure" and loan["interest_rate"] == "rate"


def test_the_chosen_route_changes_the_star():
    w = work(build_bank)
    assert w.schema("accounts")["design"]["draft"]
    before = w.schema("accounts")["design"]["sql"]
    q = next(q for q in w.questions() if q["table"] == "accounts")
    w.choose_path("accounts", "branches", next(c["route"] for c in q["choices"] if not c["suggested"]))
    s = w.schema("accounts")["design"]
    assert s["sql"] != before and any("customer's home branch" in n for n in s["notes"])


def test_only_unclear_tables_are_asked_about():
    w = work(build_bank)
    assert {(q["about"], q["table"]) for q in questions(w.model)} == {("kind", "accounts"), ("kind", "loans")}
    decide(w.model, "kind", "accounts", "dimension")
    assert "accounts" not in [f.name for f in facts(w.model)]
    assert next(q for q in questions(w.model) if q["table"] == "accounts")["confirmed"]
    with pytest.raises(TallyError):
        design(w.model, "accounts")
    assert questions(work(build_shop).model) == []


def test_two_airports_and_two_dates():
    w = work(AIRPORTS)
    q = next(q for q in questions(w.model) if q["about"] == "date")
    assert [c["value"] for c in q["choices"]] == ["departed_on", "arrived_on"]
    decide(w.model, "date", "flights", "arrived_on")
    s = w.schema("flights")
    assert s["routes"] == []  # both airports are drawn, so there is nothing to choose
    assert {n["title"] for n in s["design"]["nodes"]} == {"flight", "date", "origin airport", "destination airport"}
    assert "country_name" in s["design"]["sql"] and 'CAST(t."arrived_on" AS DATE) AS "date_key"' in s["design"]["sql"]
    assert not s["design"]["draft"]
    with pytest.raises(TallyError):
        decide(w.model, "date", "flights", "flight_id")


def test_only_lists_and_no_events():
    w = work("CREATE TABLE colours AS SELECT i AS colour_id, 'Colour ' || i AS colour_name FROM range(1, 9) t(i)")
    s = w.schema()
    assert s["design"] is None and s["left_out"][0]["name"] == "colours"
    decide(w.model, "kind", "colours", "fact")
    d = w.schema()["design"]
    assert [n["id"] for n in d["nodes"]] == ["colours"] and all(c["passed"] for c in d["checks"])


def test_a_date_is_borrowed_only_when_it_fits(bank):
    line = work(build_shop).schema("order_item")["design"]
    assert "takes the date of its order" in line["links"][0]["text"]
    w = work(build_bank)
    decide(w.model, "kind", "cards", "fact")
    assert "(calendar)" not in [n.id for n in design(w.model, "cards")["nodes"]]  # not the account's opening date


def test_view_names_never_hide_a_real_table():
    con = duckdb.connect()
    con.execute(f"""CREATE TABLE dim_shop AS SELECT i AS shop_id, 'Shop ' || i AS shop_name FROM range(1, 5) t(i);
        CREATE TABLE fact_sale AS SELECT i AS sale_id, 1 + i % 4 AS shop_id, DATE '{date(2025, 1, 1)}' AS sold_on,
          CAST(i AS DECIMAL(9,2)) AS amount FROM range(1, 50) t(i)""")
    w = Workspace(con, "warehouse", "rules")
    nodes = design(w.model, "fact_sale")["nodes"]
    names = {n.view for n in nodes}
    assert not names & {"dim_shop", "fact_sale"} and [n.title for n in nodes] == ["sale", "date", "shop"]
    con.execute(views(nodes))
    assert con.execute("SELECT SUM(amount) FROM fact_sale_view").fetchone() == con.execute("SELECT SUM(amount) FROM fact_sale").fetchone()
