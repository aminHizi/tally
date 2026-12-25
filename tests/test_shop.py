"""The owner's reports, against the same figures worked out in plain Python."""
import random
from collections import defaultdict
from datetime import date, timedelta

import pytest

from tally import shop
from tally.demo import shop_files
from tally.engine import Workspace
from tally.files import load
from tally.shop import Period, Report

TODAY = date(2026, 12, 24)


def make(seed):
    """A flat till export: blanks, spellings, cancelled lines and a total at the bottom."""
    rng = random.Random(seed)
    people = ["Ann Lee", "Bob Ray", "Cy Fox", "Di Poe", ""]
    items = {"Tea": 3, "Blue Mug": 9.5, "Oak Board": 39}
    lines = []
    for r in range(rng.randint(30, 80)):
        day = TODAY - timedelta(days=rng.randint(0, 500))
        who, state = rng.choice(people), rng.choice(["Done"] * 8 + ["Cancelled"])
        for _ in range(rng.randint(1, 3)):
            item, n = rng.choice(list(items)), rng.randint(1, 4)
            lines.append(dict(receipt=f"R{r}", day=day, who=who, item=item, n=n, total=round(items[item] * n, 2), state=state))
    text = "Receipt No;Sale Date;Customer;Item;Qty;Line Total;Status\n"
    for x in lines:
        shown = rng.choice([x["who"], x["who"].upper(), f"{x['who']} "]) if x["who"] else ""
        text += f"{x['receipt']};{x['day']:%d/%m/%Y};{shown};{x['item']};{x['n']};£{x['total']:,.2f};{x['state']}\n"
    text += f"TOTAL;;;;{sum(x['n'] for x in lines)};£{sum(x['total'] for x in lines):,.2f};\n"
    con, _ = load([("till.csv", text.encode()), ("notes.csv", b"topic,words\na,b\nc,d\n")])
    return Workspace(con, "till", "rules"), [x for x in lines if x["state"] == "Done"]


@pytest.fixture(scope="module", params=range(6))
def till(request):
    return make(request.param)


def close(a, b):
    return a == pytest.approx(b, abs=0.006)


PERIODS = [None, Period(start=date(2026, 1, 1), end=date(2027, 1, 1)), Period(start=date(2026, 11, 1), end=date(2026, 12, 1))]


def inside(lines, p):
    return [x for x in lines if p is None or p.start <= x["day"] < p.end]


@pytest.mark.parametrize("p", PERIODS)
def test_single_figures(till, p):
    w, lines = till
    mine = inside(lines, p)
    receipts = {x["receipt"] for x in mine}
    want = dict(sales=sum(x["total"] for x in mine), quantity=sum(x["n"] for x in mine), orders=len(receipts),
                basket=sum(x["total"] for x in mine) / len(receipts) if receipts else None,
                customers=len({x["who"] for x in mine if x["who"]}))
    for m, v in want.items():
        a = w.report(Report(measure=m, period=p), today=TODAY)
        assert a["status"] == "answer", a["message"]
        assert a["rows"][0][0] is None if v is None else close(a["rows"][0][0], v), m


@pytest.mark.parametrize("p", PERIODS)
@pytest.mark.parametrize("by,key", [("item", lambda x: x["item"]), ("customer", lambda x: x["who"] or None),
                                    ("weekday", lambda x: shop.WEEKDAYS[x["day"].weekday()]), ("month", lambda x: x["day"].replace(day=1).isoformat())])
def test_splits(till, p, by, key):
    w, lines = till
    want = defaultdict(float)
    for x in inside(lines, p):
        want[key(x)] += x["total"]
    a = w.report(Report(kind="split", by=by, period=p), today=TODAY)
    got = {(r[0].strip().title() if by == "customer" and r[0] else r[0]): r[1] for r in a["rows"] if r[1] or r[0] in want}
    assert got == {k: pytest.approx(v, abs=0.006) for k, v in want.items()}


def test_quiet_customers(till):
    w, lines = till
    last = {}
    for x in lines:
        if x["who"]:
            last[x["who"]] = max(x["day"], last.get(x["who"], x["day"]))
    newest = max(x["day"] for x in lines)
    for days in (10, 60):
        a = w.report(Report(kind="quiet", days=days), today=TODAY)
        since = min(TODAY, newest) - timedelta(days=days)
        assert {r[0].strip().title() for r in a["rows"]} == {k for k, v in last.items() if v < since}


def test_two_periods(till):
    w, lines = till
    a, b = Period(start=date(2026, 6, 1), end=date(2027, 1, 1)), Period(start=date(2025, 6, 1), end=date(2026, 6, 1))
    for m in ("sales", "basket"):
        r = w.report(Report(measure=m, period=a, against=b), today=TODAY)
        for row, p in zip(r["rows"], (a, b)):
            assert close(row[1] or 0, w.report(Report(measure=m, period=p), today=TODAY)["rows"][0][0] or 0)


@pytest.fixture(scope="module")
def example():
    con, _ = load(shop_files(TODAY))
    return Workspace(con, "shop", "rules")


P = Period
NOV, DEC = P(start=date(2026, 11, 1), end=date(2026, 12, 1)), P(start=date(2026, 12, 1), end=date(2027, 1, 1))
Y26 = P(start=date(2026, 1, 1), end=date(2027, 1, 1))
READINGS = [
    ("what are my total sales", Report()),
    ("how much did we take last month?", Report(period=NOV)),
    ("sales in november", Report(period=NOV)),
    ("average basket this month", Report(measure="basket", period=DEC)),
    ("how many sales this year", Report(measure="orders", period=Y26)),
    ("best selling products last month", Report(kind="split", by="item", limit=10, period=NOV)),
    ("top 5 customers this year", Report(kind="split", by="customer", limit=5, period=Y26)),
    ("worst sellers", Report(kind="split", by="item", limit=10, lowest=True)),
    ("most popular product", Report(kind="split", measure="quantity", by="item", limit=10)),
    ("busiest day of the week", Report(kind="split", by="weekday", limit=7)),
    ("sales by day of the week in 2026", Report(kind="split", by="weekday", period=Y26)),
    ("sales by month in 2026", Report(kind="split", by="month", period=Y26)),
    ("sales by staff", Report(kind="split", by="staff")),
    ("who sold the most last month", Report(kind="split", by="staff", period=NOV)),
    ("how much was paid by card last month", Report(period=NOV, where={"payment": "Card"})),
    ("gift card set sales this year", Report(period=Y26, where={"item": "Gift Card Set"})),
    ("how many mugs did we sell", Report(measure="quantity", where={"item": "Ceramic Mug"})),
    ("what did Alice Morgan buy", Report(kind="split", by="item", where={"customer": "Alice Morgan"})),
    ("who hasn't ordered in 60 days", Report(kind="quiet", days=60)),
    ("sales in october vs november", Report(period=NOV, against=P(start=date(2026, 10, 1), end=NOV.start))),
    ("sales this month vs last month", Report(period=P(start=DEC.start, end=date(2026, 12, 25)), against=P(start=NOV.start, end=date(2026, 11, 25)))),
    ("unpaid invoices", Report(kind="unpaid")),
    ("how much does Ben Carter owe me", Report(kind="unpaid", where={"customer": "Ben Carter"})),
    ("overdue invoices", Report(kind="unpaid", overdue=True)),
    ("largest sale", Report(kind="largest", limit=10)),
    ("best sellers on saturdays", Report(kind="split", by="item", limit=10, where={"weekday": "Saturday"})),
    ("cash or card - which is more", Report(kind="split", by="payment", where={"payment": "Cash\x1fCard"})),
    ("sales by month and product", Report(kind="split", by="month", then="item")),
    ("sales by product and customer", Report(kind="split", by="item", then="customer")),
    ("monthly sales by category", Report(kind="split", by="month", then="category")),
    ("sales by product per month this year", Report(kind="split", by="month", then="item", period=Y26)),
    ("how many different products do we sell", Report(measure="products")),
    ("mug vs notebook sales by month", Report(kind="split", by="month", then="item", where={"item": "Notebook\x1fCeramic Mug"})),
    ("sales excluding cash", Report(without={"payment": "Cash"})),
    ("sales excluding cash and card", Report(without={"payment": "Cash\x1fCard"})),
    ("mug sales excluding cash this december", Report(period=DEC, where={"item": "Ceramic Mug"}, without={"payment": "Cash"})),
    ("new customers this month", Report(kind="new", measure="customers", period=DEC)),
    ("this december vs last december", Report(period=DEC, against=P(start=date(2025, 12, 1), end=date(2026, 1, 1)))),
    ("how much am i owed", Report(kind="unpaid")),
    ("sales in 2026 and 2025", Report(period=P(start=date(2025, 1, 1), end=date(2027, 1, 1)))),
    ("margin by product", Report(kind="split", measure="margin", by="item")),
]


@pytest.mark.parametrize("q,want", READINGS, ids=[q for q, _ in READINGS])
def test_questions_are_read_exactly(example, q, want):
    assert shop.read(example.model, example.shop, example.con.cursor(), q, TODAY) == want


@pytest.mark.parametrize("q", [
    "sales by month and colour", "sales of mugs and wagons", "sales in Leeds",
    "sales excluding cash and wages", "sales excluding wages", "sales over 100", "will sales go up", "new wholesale customers this month", "products nobody buys", "sales per square metre"])
def test_a_word_it_does_not_know_is_never_dropped(example, q):
    assert shop.read(example.model, example.shop, example.con.cursor(), q, TODAY) is None


def test_sales_means_money_in_the_general_reader_too(example):
    a = example.ask("growth in sales by month", TODAY)
    assert a["query"]["measures"] == ["sales.line_total.sum"]


def test_every_example_works_and_every_card_passes_its_checks(example):
    for q in example.examples():
        assert example.ask(q, TODAY)["status"] == "answer", q
    cards = example.home(TODAY)
    assert len(cards) >= 9 and all(c["answer"]["status"] == "answer" for c in cards)


def test_a_failed_check_withholds_the_figure(example, monkeypatch):
    monkeypatch.setattr(shop, "_kept", lambda *_: dict(name="x", passed=False, detail=""))
    a = example.report(Report(), today=TODAY)
    assert a["status"] == "withheld" and "rows" not in a


def test_a_lookup_that_repeats_lines_is_caught(example):
    s = example.shop
    doubled = f"SELECT * FROM ({shop.lines(example.model, s)}) UNION ALL SELECT * FROM ({shop.lines(example.model, s)})"
    n = example.con.execute("SELECT count(*) FROM sales").fetchone()[0]
    assert not shop._kept(example.con, example.model, s, doubled, n)["passed"]


def test_a_person_can_say_which_column_is_which(example):
    before = example.report(Report(), today=TODAY)["rows"]
    example.use("money", "sales.qty")
    assert example.report(Report(), today=TODAY)["rows"] == example.report(Report(measure="sales"), today=TODAY)["rows"] != before
    example.use("money", "sales.line_total")
    assert example.report(Report(), today=TODAY)["rows"] == before


def test_a_bank_is_not_a_shop():
    import duckdb

    from bench.datasets import build_bank
    con = duckdb.connect()
    build_bank(con)
    assert Workspace(con, "bank", "rules").shop is None
