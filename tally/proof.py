"""Checks an answer by a second route before anyone sees it."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlglot import exp

from .compiler import DIALECT, Scan, aggregate, col, compile_query, record_columns
from .model import Filter, Link, Measure, Query, SemanticModel


@dataclass
class Check:
    name: str
    passed: bool
    detail: str

    def dict(self):
        return asdict(self)


def same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, float) or isinstance(b, float):
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(a)), abs(float(b)))
    return Decimal(a) == Decimal(b)


def _nested(model: SemanticModel, start: str, f: Filter) -> exp.Expression:
    """A filter on `start` written as nested IN (...) lookups instead of joins."""
    probe = Scan(model, start)
    _, table, column = probe.resolve(f.dimension)
    route = probe.route(table)
    if not route:
        return probe.condition(f)
    # Build the innermost test on the far table, then walk back to the measured one.
    negate = f.op == "not_in"
    cond = Scan(model, table).condition(f.model_copy(update={"op": "in"}) if negate else f)
    cond = _walk_back(route, cond)
    return exp.not_(exp.func("COALESCE", cond, exp.false())) if negate else cond


def _walk_back(route, cond: exp.Expression) -> exp.Expression:
    for rel in reversed(route):
        cond = exp.In(this=col("f", rel.column), query=_pick(rel.to_table, rel.to_column, [cond]).subquery())
    return cond


def _pick(table: str, column: str, where: list[exp.Expression]) -> exp.Select:
    select = exp.select(col("f", column)).from_(exp.alias_(exp.table_(table, quoted=True), "f", table=True))
    return select.where(*where) if where else select


def _nested_link(model: SemanticModel, start: str, x: Link) -> exp.Expression:
    """Follows the ids forward from the searched table to the owner, one set at a time."""
    key = model.table(x.owner).key
    where = [_nested(model, x.table, f) for f in x.filters]
    here = x.table
    route = Scan(model, x.table).route(x.owner)
    for rel in route:
        ids = _pick(here, rel.column, [*where, exp.not_(col("f", rel.column).is_(exp.null()))])
        where, here = [exp.In(this=col("f", rel.to_column), query=ids.subquery())], rel.to_table
    owners = _pick(x.owner, key, where)
    cond = _walk_back(Scan(model, start).route(x.owner), exp.In(this=col("f", key), query=owners.subquery()))
    return cond if x.present else exp.not_(exp.func("COALESCE", cond, exp.false()))


def direct_total(model: SemanticModel, m: Measure, q: Query, also: list[Filter] = ()) -> str:
    """The ungrouped figure computed without any joins.

    Filters become nested IN (...) lookups, so this shares neither the joins nor the
    grouping of the main query and disagrees if either of those is wrong.
    """
    select = exp.select(exp.alias_(aggregate(Scan(model, m.table), m), "v")).from_(
        exp.alias_(exp.table_(m.table, quoted=True), "f", table=True))
    for f in (*q.filters, *also):
        select = select.where(_nested(model, m.table, f))
    for x in q.links:
        select = select.where(_nested_link(model, m.table, x))
    return select.sql(dialect=DIALECT)


def _repeats(con, model: SemanticModel, table: str, scan: Scan) -> list[Check]:
    if not scan.aliases:
        return []
    noun = model.table(table).noun
    after = con.execute(scan.source(exp.select(exp.Count(this=exp.Star())), []).sql(dialect=DIALECT)).fetchone()[0]
    before = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    return [Check("Nothing counted twice", before == after,
                  f"{before:,} {noun} rows before looking anything up, {after:,} after.")]


def prove_records(con, model: SemanticModel, q: Query) -> tuple[list[Check], int]:
    """The list must hold every matching record once, before any cut."""
    whole = compile_query(model, q.model_copy(update={"limit": None}))
    listed = con.execute(f"SELECT COUNT(*) FROM ({whole.sql}) AS listed").fetchone()[0]
    noun = model.table(q.records).noun
    count = Measure(name="n", table=q.records, agg="count", label="Number")
    direct = con.execute(direct_total(model, count, q)).fetchone()[0]
    scan = Scan(model, q.records)
    for table, _ in record_columns(model, q):
        scan.alias_for(table)
    for f in q.filters:
        scan.alias_for(scan.resolve(f.dimension)[1])
    for x in q.links:
        scan.alias_for(x.owner)
    return [*_repeats(con, model, q.records, scan), Check(
        "Nothing missing", listed == direct,
        f"{listed:,} {noun} records match; counted separately there are {direct:,}.")], listed


def prove(con, model: SemanticModel, q: Query) -> list[Check]:
    checks: list[Check] = []
    full = q.plain()
    compiled = compile_query(model, full)
    first = len(compiled.columns) - len(q.measures)
    rows = con.execute(compiled.sql).fetchall()

    for table in compiled.tables:
        scan = Scan(model, table)
        for g in q.group_by:
            scan.alias_for(scan.resolve(g.dimension)[1])
        for f in q.filters:
            scan.alias_for(scan.resolve(f.dimension)[1])
        for x in q.links:
            scan.alias_for(x.owner)
        checks += _repeats(con, model, table, scan)

    for i, name in enumerate(q.measures):
        m = model.measure(name)
        direct = con.execute(direct_total(model, m, q)).fetchone()[0]
        got = [r[first + i] for r in rows]
        present = [v for v in got if v is not None]
        if m.agg in ("sum", "count"):
            total = sum(present) if present else (0 if m.agg == "count" else None)
            if m.agg == "count" and direct is None:
                direct = 0
            checks.append(Check(
                "Total agrees with a second calculation", same(total, direct),
                f"{m.label}: the parts add up to {fmt(total)}; computed separately it is {fmt(direct)}."))
        elif m.agg in ("min", "max"):
            pick = (min if m.agg == "min" else max)(present) if present else None
            checks.append(Check(
                "Agrees with a second calculation", same(pick, direct),
                f"{m.label}: {fmt(pick)}, and {fmt(direct)} computed separately."))
        elif not q.group_by:
            checks.append(Check(
                "Agrees with a second calculation", same(got[0] if got else None, direct),
                f"{m.label}: {fmt(got[0] if got else None)}, and {fmt(direct)} computed separately."))
        else:
            # Averages and distinct counts of parts do not add up to the whole.
            checks.append(Check(
                "Group figures can't be added up", True,
                f"{m.label} across everything is {fmt(direct)}. It is not the sum of the rows."))
    if q.part or q.share or q.change or q.divide_by:
        checks.append(_percentages(con, model, q))
    return checks


def _percentages(con, model: SemanticModel, q: Query) -> Check:
    """Works the percentages and ratios out again in Python, from the plain totals."""
    c = compile_query(model, q.model_copy(update={"limit": None, "sort": None, "having": []}))
    at = {x.name: i for i, x in enumerate(c.columns)}
    rows = con.execute(c.sql).fetchall()
    derived = [x for x in c.columns if x.role == "derived"]
    n = len(c.columns) - len(derived) - len(q.measures)  # group columns
    if q.part:
        m = model.measure(q.measures[0])
        got = sum(r[n + len(q.measures) + bool(q.divide_by)] or 0 for r in rows)
        want = con.execute(direct_total(model, m, q, q.part)).fetchone()[0] or 0
        shares = [(r[at[derived[-1 - q.change].name]], r[n + len(q.measures) + bool(q.divide_by)], r[n]) for r in rows]
        ok = same(got, want) and all(_quotient(s, p, w, 100) for s, p, w in shares)
        return Check("Percentage agrees with a second calculation", ok,
                     f"{fmt(got)} match across the whole answer; counted separately, {fmt(want)}.")
    if q.divide_by:
        k = n + q.measures.index(q.divide_by)
        first = n + len(q.measures)
        return Check("Division checked again", all(_quotient(r[first], r[n], r[k], 1) for r in rows),
                     "Both figures were totalled on their own first, then divided.")
    if q.share:
        whole = sum(r[n] or 0 for r in rows)
        i = n + len(q.measures)
        return Check("Shares add up", all(_quotient(r[i], r[n], whole, 100) for r in rows),
                     f"Every share is out of {fmt(whole)}, and together they make 100%.")
    i, when = n + len(q.measures), next(j for j, x in enumerate(c.columns) if x.role == "group" and x.grain)
    grain = c.columns[when].grain
    past = {(tuple(v for j, v in enumerate(r[:n]) if j != when), r[when]): r[n] for r in rows}
    ok = True
    for r in rows:
        key = tuple(v for j, v in enumerate(r[:n]) if j != when)
        old = past.get((key, _before(r[when], grain))) if r[when] else None
        change = None if old is None or r[n] is None else r[n] - old
        ok &= _quotient(r[i], change, None if old is None else abs(old), 100)
    return Check("Change worked out twice", ok, f"Each {grain} was compared again with the {grain} right before it.")


def _quotient(got, top, bottom, times) -> bool:
    if top is None or not bottom:
        return got is None
    return got is not None and abs(float(got) - times * float(top) / float(bottom)) <= 1e-6 * max(1.0, abs(float(got)))


def _before(day: date, grain: str) -> date:
    if grain in ("day", "week"):
        return day - timedelta(days=7 if grain == "week" else 1)
    n = day.year * 12 + day.month - 1 - {"month": 1, "quarter": 3, "year": 12}[grain]
    return date(n // 12, n % 12 + 1, 1)


def fmt(v) -> str:
    if v is None:
        return "nothing"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, (float, Decimal)):
        return f"{v:,.2f}"
    return str(v)


def naive_sql(model: SemanticModel, q: Query) -> str | None:
    """What a plain 'join everything, then aggregate' query would do.

    Shown next to the real answer when it differs, and used as a benchmark baseline.
    """
    measures = [model.measure(n) for n in q.measures]
    tables = list(dict.fromkeys(m.table for m in measures))
    if len(tables) < 2 or q.links:
        return None
    root, joined = tables[0], {tables[0]}
    select = exp.select().from_(exp.table_(root, quoted=True))
    needed = set(tables)
    for g in q.group_by:
        if g.dimension == "date":
            return None
        needed.add(model.dimension(g.dimension).table)
    for f in q.filters:
        if f.dimension == "date":
            return None
        needed.add(model.dimension(f.dimension).table)

    def hop(goal: str):
        frontier, back = [t for t in joined], {t: None for t in joined}
        while frontier:
            here = frontier.pop(0)
            if here == goal:
                steps = []
                while back[here]:
                    prev, rel = back[here]
                    steps.append((here, rel))
                    here = prev
                return steps[::-1]
            for r in model.relationships:
                for a, b in ((r.table, r.to_table), (r.to_table, r.table)):
                    if a == here and b not in back:
                        back[b] = (here, r)
                        frontier.append(b)
        return None

    for goal in sorted(needed - {root}, key=lambda t: t not in tables):
        for table, r in hop(goal) or []:
            if table not in joined:
                select = select.join(
                    exp.table_(table, quoted=True), join_type="left",
                    on=col(r.table, r.column).eq(col(r.to_table, r.to_column)))
                joined.add(table)
        if goal not in joined:
            return None

    def value(table, column):
        c = model.table(table).column(column)
        ref = col(table, column)
        return exp.func("UPPER", exp.func("TRIM", ref)) if c.normalize else ref

    for i, g in enumerate(q.group_by):
        d = model.dimension(g.dimension)
        select = select.select(exp.alias_(value(d.table, d.column), f"g{i}", quoted=True))
    for i, m in enumerate(measures):
        ref = col(m.table, m.column or model.table(m.table).key or "")
        node = exp.Count(this=ref) if m.agg == "count" else (
            exp.Count(this=exp.Distinct(expressions=[ref])) if m.agg == "count_distinct"
            else exp.func(m.agg.upper(), ref))
        select = select.select(exp.alias_(node, f"m{i}", quoted=True))
    for f in q.filters:
        d = model.dimension(f.dimension)
        cond = Scan(model, d.table).condition(f)
        for c in cond.find_all(exp.Column):
            c.set("table", exp.to_identifier(d.table, quoted=True))
        select = select.where(cond)
    if q.group_by:
        select = select.group_by(*[exp.Literal.number(i + 1) for i in range(len(q.group_by))])
    return select.sql(dialect=DIALECT, pretty=True)
