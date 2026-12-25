"""Turns a Query into SQL that cannot double count.

Three rules make that true:
  1. Each measure is aggregated from its own table, never from a joined one.
  2. Joins only follow many-to-one relationships, so they never multiply rows.
  3. Measures from different tables are aggregated apart, then lined up by group.
A question that would break a rule is refused with an explanation.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache

import duckdb
from sqlglot import exp

from .model import (
    Dimension,
    Filter,
    Kind,
    Link,
    Measure,
    Misshapen,
    NeedsChoice,
    PathChoice,
    Query,
    Relationship,
    SemanticModel,
    TallyError,
    WouldDoubleCount,
)

DIALECT = "duckdb"
COMPARE = {"gt": exp.GT, "gte": exp.GTE, "lt": exp.LT, "lte": exp.LTE}


@dataclass
class OutputColumn:
    name: str
    label: str
    role: str  # "group", "key" (hidden identity of an entity), "measure", "derived" or "field" (of a record)
    kind: str = "text"
    grain: str | None = None
    asked: bool = True  # False for a figure that is only there to explain another one


@dataclass
class Compiled:
    sql: str
    columns: list[OutputColumn]
    tables: list[str]
    assumptions: list[str] = field(default_factory=list)
    routes: list[tuple[str, list[Relationship]]] = field(default_factory=list)
    sorted_by: tuple[str, bool] = ("", True)  # column name, descending


def col(alias: str, name: str) -> exp.Column:
    return exp.column(name, table=alias, quoted=True)


def literal(value, kind: Kind) -> exp.Expression:
    if kind is Kind.number:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise TallyError(f"'{value}' is not a number.") from None
        return exp.Literal.number(value)
    if kind is Kind.date:
        try:
            iso = date.fromisoformat(str(value)).isoformat()
        except ValueError:
            raise TallyError(f"'{value}' is not a date (expected YYYY-MM-DD).") from None
        return exp.cast(exp.Literal.string(iso), "DATE")
    if kind is Kind.boolean:
        return exp.true() if str(value).lower() in ("true", "1", "yes") else exp.false()
    return exp.Literal.string(str(value))


class Scan:
    """One table being aggregated, plus the lookups joined onto it."""

    def __init__(self, model: SemanticModel, table: str):
        self.model, self.table = model, table
        self.aliases: OrderedDict[tuple[str, ...], tuple[str, Relationship]] = OrderedDict()
        self.assumptions: list[str] = []
        self.routes: list[tuple[str, list[Relationship]]] = []

    def route(self, target: str) -> list[Relationship]:
        m, routes = self.model, self.model.routes(self.table, target)
        noun, goal = m.table(self.table).noun, m.table(target).noun
        if not routes:
            if m.routes(target, self.table):
                raise WouldDoubleCount(
                    f"One {noun} can have several {goal} records, so splitting or filtering "
                    f"{noun} figures by {goal} would count some of them more than once."
                )
            raise Misshapen(f"Nothing in the data links each {noun} to one {goal}.")
        if len(routes) > 1:
            for choice in m.paths:
                if choice.table == self.table and choice.to_table == target and choice.confirmed:
                    for r in routes:
                        if [x.id for x in r] == choice.route:
                            self.assumptions.append(
                                f"For each {noun}, '{goal}' means {describe_route(m, r)}.")
                            return r
            raise NeedsChoice(
                f"{'An' if noun[0] in 'aeiou' else 'A'} {noun} can be linked to a {goal} in {len(routes)} ways. "
                "Which do you mean?",
                [PathChoice(table=self.table, to_table=target, route=[x.id for x in r]) for r in routes],
            )
        return routes[0]

    def alias_for(self, target: str) -> str:
        route = self.route(target)
        if route and (target, route) not in self.routes:
            self.routes.append((target, route))
        alias, ids = "f", ()
        for rel in route:
            ids = (*ids, rel.id)
            if ids not in self.aliases:
                self.aliases[ids] = (f"d{len(self.aliases) + 1}", rel)
            alias = self.aliases[ids][0]
        return alias

    def value(self, table: str, column: str) -> exp.Expression:
        c = self.model.table(table).column(column)
        ref = col(self.alias_for(table), column)
        return exp.func("UPPER", exp.func("TRIM", ref)) if c.normalize else ref

    def resolve(self, name: str) -> tuple[Dimension | None, str, str]:
        """(dimension, table, column); "date" means this table's own event date."""
        if name == "date":
            t = self.model.table(self.table)
            if not t.date:
                raise TallyError(f"A {t.noun} has no date, so it can't be placed in time.")
            return None, t.name, t.date
        d = self.model.dimension(name)
        return d, d.table, d.column

    def condition(self, f: Filter) -> exp.Expression:
        _, table, column = self.resolve(f.dimension)
        c = self.model.table(table).column(column)
        left = self.value(table, column)
        if not f.values:
            raise TallyError("A filter needs at least one value.")
        vals = [v.strip().upper() if c.normalize and isinstance(v, str) else v for v in f.values]
        lits = [literal(v, c.kind) for v in vals]
        if f.op == "in":
            return left.isin(*lits)
        if f.op == "not_in":
            # Rows with no value are "not X" too; plain SQL would silently drop them.
            return exp.or_(left.is_(exp.null()), exp.not_(left.isin(*lits)))
        if c.kind not in (Kind.number, Kind.date):
            raise TallyError(f"'{column}' is text, so it can't be compared as more or less.")
        return COMPARE[f.op](this=left, expression=lits[0])

    def link(self, x: Link) -> exp.Expression:
        """Whether this row's owner appears in another table. A set lookup, so no row is repeated."""
        m = self.model
        owner = m.table(x.owner)
        if not owner.key:
            raise TallyError(f"A {owner.noun} has no unique id, so I can't look for it elsewhere.")
        there = Scan(m, x.table)
        if not m.routes(x.table, x.owner) or x.table == x.owner:
            raise Misshapen(f"Nothing in the data links each {m.table(x.table).noun} to one {owner.noun}.")
        key = col(there.alias_for(x.owner), owner.key)
        where = [exp.not_(key.copy().is_(exp.null())), *(there.condition(f) for f in x.filters)]
        inner = there.source(exp.select(key), where)
        _name_tables(inner, there)
        self.assumptions += there.assumptions
        found = exp.In(this=col(self.alias_for(x.owner), owner.key), query=inner.subquery())
        return found if x.present else exp.not_(exp.func("COALESCE", found, exp.false()))

    def where(self, q: Query) -> list[exp.Expression]:
        return [*(self.condition(f) for f in q.filters), *(self.link(x) for x in q.links)]

    def source(self, select: exp.Select, where: list[exp.Expression]) -> exp.Select:
        select = select.from_(exp.alias_(exp.table_(self.table, quoted=True), "f", table=True))
        for ids, (alias, rel) in self.aliases.items():
            parent = self.aliases[ids[:-1]][0] if len(ids) > 1 else "f"
            select = select.join(
                exp.alias_(exp.table_(rel.to_table, quoted=True), alias, table=True),
                on=col(parent, rel.column).eq(col(alias, rel.to_column)), join_type="left",
            )
        return select.where(*where) if where else select


def describe_route(model: SemanticModel, route: list[Relationship]) -> str:
    # "the account's branch" next to "the customer's home branch"
    words = [model.table(route[0].table).noun] if len(route) == 1 else []
    for rel in route:
        noun = model.table(rel.to_table).noun
        words.append(f"{rel.role} {noun}" if rel.role else noun)
    return "the " + "'s ".join(words)


def aggregate(scan: Scan, m: Measure, only: exp.Expression | None = None) -> exp.Expression:
    if only is not None:  # just the rows that pass
        what = exp.Literal.number(1) if m.agg == "count" else col("f", m.column)
        case = exp.Case(ifs=[exp.If(this=only, true=what)])
        return exp.Count(this=case) if m.agg == "count" else exp.func("SUM", case)
    if m.agg == "count":
        return exp.Count(this=exp.Star())
    ref = col("f", m.column)
    if m.agg == "count_distinct":
        return exp.Count(this=exp.Distinct(expressions=[ref]))
    return exp.func(m.agg.upper(), ref)


def compile_query(model: SemanticModel, q: Query) -> Compiled:
    if q.records:
        return compile_records(model, q)
    if not q.measures:
        raise TallyError("Tell me what to measure, for example a total or a count.")
    if len(set(q.measures)) != len(q.measures):
        raise TallyError("The same measure was asked for twice.")
    measures = [model.measure(n) for n in q.measures]
    by_table: OrderedDict[str, list[Measure]] = OrderedDict()
    for m in measures:
        by_table.setdefault(m.table, []).append(m)

    _check_extras(model, q, measures)
    columns: list[OutputColumn] = []
    parts, scans = [], []
    for table in by_table:
        scan = Scan(model, table)
        groups: list[tuple[str, exp.Expression]] = []
        columns = []
        for i, g in enumerate(q.group_by):
            dim, t, c = scan.resolve(g.dimension)
            kind = model.table(t).column(c).kind
            expr = scan.value(t, c)
            if g.grain:
                if kind is not Kind.date:
                    raise TallyError(f"'{c}' is not a date, so it can't be grouped by {g.grain}.")
                expr = exp.cast(exp.func("DATE_TRUNC", exp.Literal.string(g.grain), expr), "DATE")
            if dim and dim.entity:
                groups.append((f"k{i}", scan.value(t, model.table(t).key)))
                columns.append(OutputColumn(f"k{i}", "id", "key"))
            groups.append((f"g{i}", expr))
            label = dim.label if dim else "Date"
            columns.append(OutputColumn(f"g{i}", label, "group", kind.value, g.grain))
        where = scan.where(q)
        select = exp.select(*[exp.alias_(e, n, quoted=True) for n, e in groups])
        for i, m in enumerate(measures):
            value = aggregate(scan, m) if m.table == table else exp.null()
            select = select.select(exp.alias_(value, f"m{i}", quoted=True))
        if q.part:
            only = exp.and_(*(scan.condition(f) for f in q.part)) if measures[0].table == table else None
            value = exp.null() if only is None else aggregate(scan, measures[0], only)
            select = select.select(exp.alias_(value, "p0", quoted=True))
        select = scan.source(select, where)
        if groups:
            select = select.group_by(*[exp.Literal.number(n + 1) for n in range(len(groups))])
        _name_tables(select, scan)
        parts.append(select)
        scans.append(scan)

    n_groups = len(columns)
    if len(parts) == 1:
        final = parts[0]
    else:
        # Each part has at most one row per group, so MAX only picks the non-null value.
        union = parts[0]
        for p in parts[1:]:
            union = exp.union(union, p, distinct=False)
        names = [c.name for c in columns]
        picked = [exp.column(n, quoted=True) for n in names]
        for i, m in enumerate(measures):
            v = exp.func("MAX", exp.column(f"m{i}", quoted=True))
            if m.agg in ("count", "count_distinct"):
                v = exp.func("COALESCE", v, exp.Literal.number(0))
            picked.append(exp.alias_(v, f"m{i}", quoted=True))
        if q.part:
            picked.append(exp.alias_(exp.func("MAX", exp.column("p0", quoted=True)), "p0", quoted=True))
        final = exp.select(*picked).from_(union.subquery("parts"))
        if names:
            final = final.group_by(*[exp.Literal.number(n + 1) for n in range(n_groups)])

    assumptions = list(dict.fromkeys(a for s in scans for a in s.assumptions))
    final, extra = _derive(final, model, q, columns, measures)
    final, notes, sorted_by = _order(final, model, q, columns)
    columns = columns + [OutputColumn(f"m{i}", m.label, "measure", "number", asked=not extra)
                         for i, m in enumerate(measures)] + extra
    names = _name_columns(final, columns)
    return Compiled(
        sql=final.sql(dialect=DIALECT, pretty=True), columns=columns, tables=list(by_table),
        assumptions=assumptions + notes, routes=[r for s in scans for r in s.routes],
        sorted_by=(names.get(sorted_by[0], ""), sorted_by[1]),
    )


def _check_extras(model: SemanticModel, q: Query, measures: list[Measure]) -> None:
    first = measures[0]
    adds_up = first.agg in ("sum", "count")
    if q.having:
        if not q.group_by:
            raise Misshapen("Tell me what to split by, so there is something to compare with that limit.")
        for x in q.having:
            model.measure(x.measure)
            if x.measure not in q.measures:
                raise Misshapen("A limit can only be set on a figure that is in the answer.")
    if (q.share or q.part) and not adds_up:
        raise Misshapen(f"{first.label} can't be split into percentages, because its parts don't add up to a whole.")
    if q.share and not q.group_by:
        raise Misshapen("A share needs parts. Tell me what to split by, for example by type.")
    split = {g.dimension for g in q.group_by if not g.grain}
    if q.share and any(f.op == "in" and f.dimension in split for f in q.filters):
        # Late and repaid loans would come out as 55% and 45% of each other, not as parts of all loans.
        raise Misshapen("Those percentages would be of the chosen groups only, not of the whole. "
                        "Remove that filter to see every group's share.")
    if sum(map(bool, (q.share, q.part, q.change, q.divide_by))) > 1:
        raise Misshapen("Ask for one percentage, ratio or change at a time.")
    if q.change and not any(g.grain for g in q.group_by):
        raise Misshapen("Growth needs a time step, for example by month or by year.")
    if q.divide_by == q.measures[0]:
        raise Misshapen("A figure divided by itself is always 1.")


def _derive(select, model: SemanticModel, q: Query, columns: list[OutputColumn], measures: list[Measure]):
    """Percentages, ratios and growth, worked out from the finished totals and never from joined rows."""
    def c(name):
        return exp.column(name, quoted=True)

    hundred = exp.Literal.number("100.0")
    first, new, extra = measures[0], [], []
    if q.divide_by:
        by = c(f"m{q.measures.index(q.divide_by)}")
        new.append(("ratio", exp.Div(this=exp.Mul(this=exp.Literal.number("1.0"), expression=c("m0")),
                                     expression=exp.func("NULLIF", by, exp.Literal.number(0)))))
        other = model.measure(q.divide_by)
        per = model.table(other.table).noun if other.agg == "count" else other.label.lower()
        extra.append(OutputColumn("ratio", f"{first.label} per {per}", "derived", "ratio"))
    if q.part:
        extra.append(OutputColumn("p0", "Of which match", "derived", "number", asked=False))
        new.append(("share", exp.Div(this=exp.Mul(this=hundred, expression=c("p0")),
                                     expression=exp.func("NULLIF", c("m0"), exp.Literal.number(0)))))
        extra.append(OutputColumn("share", "Percentage", "derived", "percent"))
    if q.share:
        whole = exp.Window(this=exp.func("SUM", c("m0")))
        new.append(("share", exp.Div(this=exp.Mul(this=hundred.copy(), expression=c("m0")),
                                     expression=exp.func("NULLIF", whole, exp.Literal.number(0)))))
        extra.append(OutputColumn("share", f"Share of {first.label.lower()}", "derived", "percent"))
    if q.change:
        at = next(i for i, g in enumerate(q.group_by) if g.grain)
        grain = q.group_by[at].grain
        others = [c(x.name) for x in columns if x.name not in (f"g{at}", f"k{at}")]

        def before(name):
            return exp.Window(this=exp.func("LAG", c(name)), partition_by=[o.copy() for o in others],
                              order=exp.Order(expressions=[exp.Ordered(this=c(f"g{at}"), desc=False, nulls_first=False)]))

        step = {"day": "1 DAY", "week": "7 DAY", "month": "1 MONTH", "quarter": "3 MONTH", "year": "1 YEAR"}[grain]
        # A missing month must not make March look like growth since January.
        adjacent = before(f"g{at}").eq(exp.cast(exp.Sub(this=c(f"g{at}"), expression=exp.Interval(
            this=exp.Literal.string(step.split()[0]), unit=exp.var(step.split()[1]))), "DATE"))
        gain = exp.paren(exp.Sub(this=c("m0"), expression=before("m0")))
        grown = exp.Div(this=exp.Mul(this=hundred.copy(), expression=gain),
                        expression=exp.func("NULLIF", exp.func("ABS", before("m0")), exp.Literal.number(0)))
        new.append(("change", exp.Case(ifs=[exp.If(this=adjacent, true=grown)])))
        extra.append(OutputColumn("change", f"Change since the {grain} before", "derived", "percent"))
    if not new:
        return select, []
    out = exp.select("*").from_(select.subquery("totals"))
    return out.select(*[exp.alias_(e, n, quoted=True) for n, e in new]), extra


def record_columns(model: SemanticModel, q: Query) -> list[tuple[str, str]]:
    """(table, column) to show for each record: its own columns, and names in place of bare references."""
    if q.columns:
        picked = [(d.table, d.column) for d in (model.dimension(x) for x in q.columns)]
        key = model.table(q.records).key
        return list(dict.fromkeys(([(q.records, key)] if key else []) + picked))
    t, out = model.table(q.records), []
    for c in t.columns:
        out.append((t.name, c.name))
        rel = next((r for r in model.relationships if r.table == t.name and r.column == c.name), None)
        # Only where the route is beyond doubt: a branch may be the account's or the customer's.
        if rel and model.table(rel.to_table).label and len(model.routes(t.name, rel.to_table)) == 1:
            out.append((rel.to_table, model.table(rel.to_table).label))
    return out


def compile_records(model: SemanticModel, q: Query) -> Compiled:
    if q.measures or q.group_by or q.having or q.part or q.share or q.change or q.divide_by:
        raise Misshapen("A list of records can't also hold figures. Leave one of the two out.")
    scan = Scan(model, q.records)
    t = model.table(q.records)
    select, columns = exp.select(), []
    for i, (table, column) in enumerate(record_columns(model, q)):
        c = model.table(table).column(column)
        # Records are shown exactly as stored, spelling included.
        select = select.select(exp.alias_(col(scan.alias_for(table), column), f"c{i}", quoted=True))
        label = column.replace("_", " ")
        own = table == t.name
        label = label if own or model.table(table).noun in label else f"{model.table(table).noun} {label}"
        columns.append(OutputColumn(f"c{i}", label[0].upper() + label[1:], "field",
                                    "id" if c.role in ("key", "reference") else c.kind.value))
    order, by = [], ("", False)
    if q.sort:
        _, table, column = scan.resolve(q.sort.by)
        order.append(exp.Ordered(this=col(scan.alias_for(table), column), desc=q.sort.descending, nulls_first=False))
        by = (column.replace("_", " "), q.sort.descending)
    if t.key:
        order.append(exp.Ordered(this=col("f", t.key), desc=False, nulls_first=False))
    where = scan.where(q)
    select = scan.source(select, where)
    if order:
        select = select.order_by(*order)
    if q.limit:
        select = select.limit(q.limit)
    _name_tables(select, scan)
    _name_columns(select, columns)
    return Compiled(sql=select.sql(dialect=DIALECT, pretty=True), columns=columns, tables=[t.name],
                    assumptions=list(dict.fromkeys(scan.assumptions)), routes=scan.routes, sorted_by=by)


@lru_cache(1)
def _reserved() -> frozenset[str]:
    rows = duckdb.connect().execute("SELECT keyword_name FROM duckdb_keywords() WHERE keyword_category <> 'unreserved'")
    return frozenset(r[0].lower() for r in rows.fetchall())


def _unique(label: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "value"
    name, n = base, 2
    while name in used:
        name, n = f"{base}_{n}", n + 1
    used.add(name)
    return name


def _name_tables(select: exp.Select, scan: Scan) -> None:
    """f and d1 become "transaction" and "branch", so people can read the SQL that runs."""
    used: set[str] = set()
    names = {"f": _unique(scan.model.table(scan.table).noun, used)}
    for alias, rel in scan.aliases.values():
        names[alias] = _unique(f"{rel.role} {scan.model.table(rel.to_table).noun}", used)
    for node in list(select.find_all(exp.Column, exp.TableAlias)):
        if node.find_ancestor(exp.Select) is not select:
            continue  # inside a lookup that already has its own names
        part = node.args.get("table" if isinstance(node, exp.Column) else "this")
        if part is not None:
            part.set("this", names[part.name])


def _name_columns(final: exp.Expression, columns: list[OutputColumn]) -> dict[str, str]:
    """k0, g0 and m0 become "branch_id", "branch" and "total_balance"."""
    used: set[str] = set()
    names = {}
    for i, c in enumerate(columns):
        label = f"{columns[i + 1].label} id" if c.role == "key" else c.grain or c.label
        names[c.name] = _unique(label, used)
    for node in list(final.find_all(exp.Column, exp.Alias)):
        if isinstance(node, exp.Column):
            if not node.table and node.name in names:
                node.this.set("this", names[node.name])
        elif node.alias in names:
            node.args["alias"].set("this", names[node.alias])
    for c in columns:
        c.name = names[c.name]
    for word in final.find_all(exp.Identifier):
        if re.fullmatch(r"[a-z_][a-z0-9_]*", word.name) and word.name not in _reserved():
            word.set("quoted", False)
    return names


def _order(select, model, q: Query, columns):
    notes: list[str] = []
    if not q.group_by:
        return select, notes, ("", True)
    inner = select.subquery("answer")
    out = exp.select("*").from_(inner)
    if q.sort and q.sort.by in ("share", "change", "ratio"):
        if not {"share": q.share or q.part, "change": q.change, "ratio": q.divide_by}[q.sort.by]:
            raise TallyError(f"Can't sort by {q.sort.by} because it isn't in the answer.")
        key, desc = q.sort.by, q.sort.descending
    elif q.sort and q.sort.by in q.measures:
        key, desc = f"m{q.measures.index(q.sort.by)}", q.sort.descending
    elif q.sort:
        names = [g.dimension for g in q.group_by]
        if q.sort.by not in names:
            raise TallyError(f"Can't sort by '{q.sort.by}' because it isn't in the answer.")
        key, desc = f"g{names.index(q.sort.by)}", q.sort.descending
    else:
        timed = next((c for c in columns if c.kind == "date"), None)
        main = "ratio" if q.divide_by else "share" if q.part else "m0"
        key, desc = (timed.name, False) if timed else (main, True)
    for x in q.having:
        figure = exp.column(f"m{q.measures.index(x.measure)}", quoted=True)
        bound = int(x.value) if x.value == int(x.value) else x.value
        out = out.where(COMPARE[x.op](this=figure, expression=exp.Literal.number(bound)))
    names = [g.dimension for g in q.group_by]
    if q.limit and q.sort and q.sort.by not in names:
        # "Top 5 customers" should not rank the pile of rows with no known customer.
        for c in columns:
            if c.role == "group":
                out = out.where(exp.not_(exp.column(c.name, quoted=True).is_(exp.null())))
        notes.append("Rows with no known group are left out of a ranking.")
    order = [exp.Ordered(this=exp.column(key, quoted=True), desc=desc, nulls_first=False)]
    order += [exp.Ordered(this=exp.column(c.name, quoted=True), desc=False, nulls_first=False)
              for c in columns if c.name != key]
    out = out.order_by(*order)
    return (out.limit(q.limit) if q.limit else out), notes, (key, desc)


def compile_detail(model: SemanticModel, q: Query, measure: str, group: list | None, limit: int = 100) -> str:
    """The original rows behind one figure. `group` holds that row's key and group values."""
    m = model.measure(measure)
    scan = Scan(model, m.table)
    where = scan.where(q)
    values = list(group or [])
    if group:
        for g in q.group_by:
            dim, t, c = scan.resolve(g.dimension)
            column = model.table(t).column(c)
            pairs = [(scan.value(t, c), column.kind)]
            if g.grain:
                trunc = exp.func("DATE_TRUNC", exp.Literal.string(g.grain), pairs[0][0])
                pairs = [(exp.cast(trunc, "DATE"), Kind.date)]
            if dim and dim.entity:
                key = model.table(t).key
                pairs.insert(0, (scan.value(t, key), model.table(t).column(key).kind))
            for expr, kind in pairs:
                if not values:
                    raise TallyError("That row no longer matches the question.")
                v = values.pop(0)
                where.append(expr.is_(exp.null()) if v is None else expr.eq(literal(v, kind)))
    select = scan.source(exp.select(exp.Column(this=exp.Star(), table=exp.to_identifier("f"))), where)
    key = model.table(m.table).key
    if key:
        select = select.order_by(col("f", key))
    return select.limit(limit).sql(dialect=DIALECT, pretty=True)
