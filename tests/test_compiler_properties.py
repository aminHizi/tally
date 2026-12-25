"""Random data and random queries, compared with a plain-Python evaluator.

The evaluator below follows one row at a time with dictionary lookups. It contains no
SQL and imports nothing from the compiler, so a shared mistake is unlikely.
"""
import os
from collections import defaultdict
from decimal import Decimal

import duckdb
from hypothesis import HealthCheck, Phase, assume, given, settings
from hypothesis import strategies as st

from tally.compiler import compile_query
from tally.model import Filter, GroupBy, Having, Link, Query, SemanticModel, TallyError
from tally.proof import prove, prove_records

C = lambda n, k, **kw: dict(name=n, kind=k, **kw)
MODEL = SemanticModel.model_validate(dict(
    tables=[
        dict(name="city", noun="city", key="id", label="title", columns=[C("id", "number"), C("title", "text")]),
        dict(name="acct", noun="account", key="id", columns=[
            C("id", "number"), C("city_id", "number"), C("tier", "text", normalize=True), C("bal", "number")]),
        dict(name="tx", noun="transaction", key="id", columns=[
            C("id", "number"), C("acct_id", "number"), C("amt", "number"), C("ch", "text")]),
        dict(name="disp", noun="dispute", key="id", columns=[
            C("id", "number"), C("tx_id", "number"), C("claim", "number")]),
    ],
    relationships=[
        dict(table="acct", column="city_id", to_table="city", to_column="id"),
        dict(table="tx", column="acct_id", to_table="acct", to_column="id"),
        dict(table="disp", column="tx_id", to_table="tx", to_column="id"),
    ],
    measures=[
        dict(name=f"{t}.{a}", table=t, agg=a, column=None if a == "count" else c, label=f"{t} {a}")
        for t, c in (("acct", "bal"), ("tx", "amt"), ("disp", "claim"))
        for a in ("count", "sum", "avg", "min", "max", "count_distinct")
    ],
    dimensions=[
        dict(name="city", table="city", column="title", label="City", entity=True),
        dict(name="title", table="city", column="title", label="Title"),
        dict(name="tier", table="acct", column="tier", label="Tier"),
        dict(name="bal", table="acct", column="bal", label="Balance"),
    ],
))
COLS = {t.name: [c.name for c in t.columns] for t in MODEL.tables}
PARENT = {"disp": ("tx_id", "tx"), "tx": ("acct_id", "acct"), "acct": ("city_id", "city")}

ref = st.one_of(st.none(), st.integers(1, 7))  # some references point at nothing
# Few distinct amounts, so comparisons often land exactly on the boundary.
money = st.one_of(st.none(), st.sampled_from([Decimal(n) / 4 for n in range(-8, 9)]))


@st.composite
def database(draw):
    def rows(lo, hi, *cols):
        n = draw(st.integers(lo, hi))
        return [(i + 1, *(draw(c) for c in cols)) for i in range(n)]
    return {
        "city": rows(0, 4, st.sampled_from(["Lyon", "Nice", None])),  # names repeat on purpose
        "acct": rows(0, 6, ref, st.sampled_from(["gold", "GOLD ", " Basic", None]), money),
        "tx": rows(0, 12, ref, money, st.sampled_from(["a", "b"])),
        "disp": rows(0, 10, ref, money),
    }


filters = st.lists(st.one_of(
    st.builds(Filter, dimension=st.just("tier"), op=st.sampled_from(["in", "not_in"]),
              values=st.lists(st.sampled_from(["gold", "basic", "none"]), min_size=1, max_size=2)),
    st.builds(Filter, dimension=st.just("title"), op=st.sampled_from(["in", "not_in"]),
              values=st.just(["Lyon"])),
    st.builds(Filter, dimension=st.just("bal"), op=st.sampled_from(["gt", "gte", "lt", "lte"]),
              values=st.integers(-3, 3).map(lambda n: [n])),
), max_size=2)
queries = st.builds(
    Query,
    measures=st.lists(st.sampled_from([m.name for m in MODEL.measures]), min_size=1, max_size=4, unique=True),
    group_by=st.lists(st.sampled_from(["city", "title", "tier"]), max_size=2, unique=True).map(
        lambda ds: [GroupBy(dimension=d) for d in ds]),
    filters=filters,
)

links = st.lists(st.builds(
    lambda pair, present, fs: Link(owner=pair[0], table=pair[1], present=present, filters=fs),
    st.sampled_from([("city", "acct"), ("city", "tx"), ("acct", "tx"), ("acct", "disp"), ("tx", "disp")]), st.booleans(), filters,
), min_size=1, max_size=2)


@st.composite
def wider(draw):
    q = draw(queries)
    extra = draw(st.sampled_from(["none", "part", "share", "divide"]))
    more = dict(links=draw(links) if draw(st.booleans()) else [])
    if extra == "part":
        more["part"] = draw(filters) or [Filter(dimension="title", op="in", values=["Lyon"])]
    elif extra == "share":
        more["share"] = True
    elif extra == "divide":
        more["divide_by"] = draw(st.sampled_from([m.name for m in MODEL.measures]))
    if q.group_by and draw(st.booleans()):
        more["having"] = [Having(measure=q.measures[0], op=draw(st.sampled_from(["gt", "gte", "lt", "lte"])), value=draw(st.integers(-2, 3)))]
    return Query.model_validate(q.model_dump() | {k: [x.model_dump() for x in v] if isinstance(v, list) else v for k, v in more.items()})


def evaluate(db, q):
    data = {t: [dict(zip(COLS[t], r)) for r in rows] for t, rows in db.items()}
    index = {t: {r["id"]: r for r in rows} for t, rows in data.items()}
    dims = {d.name: d for d in MODEL.dimensions}

    def lookup(table, row, target):
        while row is not None and table != target:
            fk, parent = PARENT[table]
            row, table = index[parent].get(row[fk]), parent
        return row

    def value(table, row, dim):
        d = dims[dim]
        hit = lookup(table, row, d.table)
        v = None if hit is None else hit[d.column]
        return v.strip().upper() if v is not None and dim == "tier" else v

    def keep(table, row, q=q):
        for f in q.filters:
            v = value(table, row, f.dimension)
            wanted = [x.upper() if f.dimension == "tier" else x for x in f.values]
            if f.op == "in":
                ok = v in wanted
            elif f.op == "not_in":
                ok = v not in wanted
            else:
                x = wanted[0]
                ok = v is not None and {"gt": v > x, "gte": v >= x, "lt": v < x, "lte": v <= x}[f.op]
            if not ok:
                return False
        for x in q.links:
            inner = Query(filters=x.filters)
            owners = [lookup(x.table, r, x.owner) for r in data[x.table] if keep(x.table, r, inner)]
            mine = lookup(table, row, x.owner)
            if (mine is not None and mine["id"] in {o["id"] for o in owners if o}) != x.present:
                return False
        return True

    out = defaultdict(lambda: [None] * len(q.measures))
    for i, name in enumerate(q.measures):
        table, agg = name.split(".")
        column = MODEL.measure(name).column
        buckets = defaultdict(list)
        if not q.group_by:
            buckets[()]
        for row in data[table]:
            if keep(table, row):
                key = []
                for g in q.group_by:
                    if g.dimension == "city":
                        hit = lookup(table, row, "city")
                        key.append(hit["id"] if hit else None)
                    key.append(value(table, row, g.dimension))
                buckets[tuple(key)].append(row)
        for key, rows in buckets.items():
            vals = [r[column] for r in rows if r[column] is not None] if column else []
            out[key][i] = {
                "count": lambda: len(rows), "count_distinct": lambda: len(set(vals)),
                "sum": lambda: sum(vals) if vals else None,
                "avg": lambda: float(sum(vals)) / len(vals) if vals else None,
                "min": lambda: min(vals, default=None), "max": lambda: max(vals, default=None),
            }[agg]()
    for row in out.values():
        for i, name in enumerate(q.measures):
            if row[i] is None and "count" in name:
                row[i] = 0
    return out


CON = duckdb.connect()
CON.execute("""
    create table city(id int, title varchar);
    create table acct(id int, city_id int, tier varchar, bal decimal(9,2));
    create table tx(id int, acct_id int, amt decimal(9,2), ch varchar);
    create table disp(id int, tx_id int, claim decimal(9,2));
""")


def connect(db):
    for t, rows in db.items():
        CON.execute(f"delete from {t}")
        if rows:
            marks = ",".join(["(" + ",".join("?" * len(rows[0])) + ")"] * len(rows))
            CON.execute(f"insert into {t} values {marks}", [v for r in rows for v in r])
    return CON


def close(a, b):
    if a is None or b is None:
        return a is b
    return abs(float(a) - float(b)) < 1e-9


# TALLY_EXAMPLES=2000 for a long run.
@settings(max_examples=int(os.environ.get("TALLY_EXAMPLES", 120)), deadline=None,
          phases=[p for p in Phase if p is not Phase.shrink or not os.environ.get("TALLY_NO_SHRINK")],
          suppress_health_check=[HealthCheck.too_slow])
@given(database(), queries)
def test_sql_matches_plain_python(db, q):
    con = connect(db)
    compiled = compile_query(MODEL, q)
    n = sum(c.role != "measure" for c in compiled.columns)
    got = {r[:n]: r[n:] for r in con.execute(compiled.sql).fetchall()}
    want = evaluate(db, q)
    assert set(got) == set(want)
    for key, row in want.items():
        assert all(close(a, b) for a, b in zip(got[key], row)), (key, got[key], row)
    assert all(c.passed for c in prove(con, MODEL, q)), prove(con, MODEL, q)


@settings(max_examples=int(os.environ.get("TALLY_EXAMPLES", 120)), deadline=None,
          phases=[p for p in Phase if p is not Phase.shrink or not os.environ.get("TALLY_NO_SHRINK")],
          suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
@given(database(), wider())
def test_links_limits_and_percentages_match_plain_python(db, q):
    con = connect(db)
    try:
        compiled = compile_query(MODEL, q)
    except TallyError:
        assume(False)
    n = sum(c.role in ("group", "key") for c in compiled.columns)
    k = len(q.measures)
    got = {r[:n]: r[n:] for r in con.execute(compiled.sql).fetchall()}
    want = evaluate(db, q.plain())
    parts = evaluate(db, q.plain(filters=[*q.filters, *q.part], measures=q.measures[:1])) if q.part else {}
    whole = sum(v[0] or 0 for v in want.values())
    for x in q.having:
        ok = {"gt": lambda v: v > x.value, "gte": lambda v: v >= x.value, "lt": lambda v: v < x.value, "lte": lambda v: v <= x.value}[x.op]
        want = {key: v for key, v in want.items() if v[q.measures.index(x.measure)] is not None and ok(float(v[q.measures.index(x.measure)]))}
    assert set(got) == set(want)

    def over(a, b, times):
        return None if a is None or not b else times * float(a) / float(b)
    for key, row in want.items():
        assert all(close(a, b) for a, b in zip(got[key], row)), (key, got[key], row)
        more = got[key][k:]
        if q.divide_by:
            assert close(more[0], over(row[0], row[q.measures.index(q.divide_by)], 1))
        elif q.share:
            assert close(more[0], over(row[0], whole, 100))
        elif q.part:
            part = parts.get(key, [None])[0]
            assert close(more[0] or 0, part or 0) and close(more[1] or 0, over(part, row[0], 100) or 0)
    assert all(c.passed for c in prove(con, MODEL, q)), prove(con, MODEL, q)


@settings(max_examples=int(os.environ.get("TALLY_EXAMPLES", 120)) // 2, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(database(), st.sampled_from(["acct", "tx", "disp"]), filters, links)
def test_a_list_holds_every_matching_record_once(db, table, fs, ls):
    con = connect(db)
    q = Query(records=table, filters=fs, links=ls)
    try:
        compiled = compile_query(MODEL, q)
    except TallyError:
        assume(False)
    got = sorted(r[0] for r in con.execute(compiled.sql).fetchall())
    count = evaluate(db, Query(measures=[f"{table}.count"], filters=fs, links=ls))[()][0]
    checks, matched = prove_records(con, MODEL, q)
    assert len(got) == len(set(got)) == count == matched and all(c.passed for c in checks)
