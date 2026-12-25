"""Shows how a question became SQL: the reading, the steps in plain English, and which lines do what.

Every piece carries the same `kind`, so the page can light up a phrase, its step and its SQL together.
Kinds: measure, lookup, filter, group, combine, order.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .compiler import Compiled, describe_route
from .model import Query, SemanticModel
from .modeler import plural

OPS = {"in": "is", "not_in": "is not", "gt": "is more than", "gte": "is at least",
       "lt": "is less than", "lte": "is at most"}


def pieces(model: SemanticModel, q: Query) -> list[dict]:
    """The question as understood, cut into parts a person can point at. `at` holds the
    positions in the query, so the page can take one part out and ask again."""
    if q.records:
        many = plural(model.table(q.records).noun)
        out = [dict(kind="measure", at=[], text=many[0].upper() + many[1:])]
        if q.columns:
            shown = ", ".join(model.dimension(x).label.lower() for x in q.columns)
            out.append(dict(kind="measure", at=[], text=f"showing {shown}"))
        return out + _conditions(model, q) + _order(model, q)
    names = [model.measure(x).label for x in q.measures]
    out = _derived(model, q) or [dict(kind="measure", at=[i], text=x if i == 0 else x.lower()) for i, x in enumerate(names)]
    for i, g in enumerate(q.group_by):
        name = g.grain if g.dimension == "date" else model.dimension(g.dimension).label.lower()
        out.append(dict(kind="group", at=[i], field="group_by", text=f"by {name}"))
    return out + _conditions(model, q) + _order(model, q)


def _derived(model: SemanticModel, q: Query) -> list[dict]:
    """A percentage, ratio or growth is the thing asked for, so it leads."""
    if not (q.part or q.share or q.change or q.divide_by):
        return []
    m = model.measure(q.measures[0])
    first = m.label
    of = plural(model.table(m.table).noun) if m.agg == "count" else first.lower()
    if q.divide_by:
        other = model.measure(q.divide_by)
        text = f"{first} per {model.table(other.table).noun if other.agg == 'count' else other.label.lower()}"
    elif q.part:
        text = f"Percentage of {of} {' and '.join(_filters(model, q.part))}"
    elif q.share:
        text = f"Share of {of}"
    else:
        text = f"Growth of {first.lower()}"
    return [dict(kind="measure", at=[], text=text)]


def _order(model: SemanticModel, q: Query) -> list[dict]:
    if q.records:
        if not q.sort:
            return [dict(kind="order", at=[], text=f"first {q.limit}")] if q.limit else []
        d = None if q.sort.by == "date" else model.dimension(q.sort.by)
        by = d.label.lower() if d else "date"
        dated = d is None or model.table(d.table).column(d.column).kind.value == "date"
        how = ("newest" if q.sort.descending else "oldest") if dated else ("highest" if q.sort.descending else "lowest")
        return [dict(kind="order", at=[], text=f"{how} {q.limit or ''} by {by}".replace("  ", " "))]
    if not q.limit:
        return []
    return [dict(kind="order", at=[], text=f"{'top' if q.sort is None or q.sort.descending else 'bottom'} {q.limit}")]


def _filters(model: SemanticModel, filters) -> list[str]:
    return [p["text"] for p in _conditions(model, Query(filters=filters))]


def _conditions(model: SemanticModel, q: Query) -> list[dict]:
    out = []
    lo = hi = None
    for i, f in enumerate(q.filters):
        if f.dimension == "date" and f.op == "gte":
            lo = (i, date.fromisoformat(f.values[0]))
            continue
        if f.dimension == "date" and f.op == "lt":
            hi = (i, date.fromisoformat(f.values[0]) - timedelta(days=1))
            continue
        label = "date" if f.dimension == "date" else model.dimension(f.dimension).label.lower()
        vals = " or ".join(f"{v:g}" if isinstance(v, float) else str(v) for v in f.values)
        out.append(dict(kind="filter", at=[i], field="filters", text=f"where {label} {OPS[f.op]} {vals}"))
    if lo or hi:
        text = (f"from {lo[1]:%d %b %Y} to {hi[1]:%d %b %Y}" if lo and hi
                else f"from {lo[1]:%d %b %Y}" if lo else f"up to {hi[1]:%d %b %Y}")
        out.append(dict(kind="filter", at=[x[0] for x in (lo, hi) if x], field="filters", text=text))
    for i, x in enumerate(q.links):
        noun, extra = model.table(x.table).noun, _filters(model, x.filters)
        own = (q.records, *(model.measure(m).table for m in q.measures))
        whose = "" if x.owner in own else f"{model.table(x.owner).noun} "
        out.append(dict(kind="filter", at=[i], field="links", text=" ".join(
            [f"{whose}with {'a' if x.present else 'no'} {noun}", *extra])))
    for i, x in enumerate(q.having):
        out.append(dict(kind="filter", at=[i], field="having",
                        text=f"where {model.measure(x.measure).label.lower()} {OPS[x.op]} {x.value:,.12g}"))
    return out


def reading(parts: list[dict]) -> str:
    text = " and ".join(p["text"] for p in parts if p["kind"] == "measure").replace(" and showing ", ", showing ")
    return ", ".join([text, *(p["text"] for p in parts if p["kind"] != "measure")]) + "."


def steps(model: SemanticModel, q: Query, c: Compiled) -> list[dict]:
    out = []

    def add(kind, title, text):
        out.append(dict(kind=kind, title=title, text=text))

    if q.records:
        add("measure", f"Take the {plural(model.table(q.records).noun)}", "One line for each, exactly as stored.")
    for name in q.measures:
        m = model.measure(name)
        many = plural(model.table(m.table).noun)
        what = f"'{m.column}'" if m.column else ""
        add("measure", m.label, {
            "count": f"Count the {many}, one row each.",
            "count_distinct": f"Go through the {many} and count each different {what} once.",
            "sum": f"Add up {what} over the {many}.",
            "avg": f"Average {what} over the {many}.",
            "min": f"Take the lowest {what} among the {many}.",
            "max": f"Take the highest {what} among the {many}."}[m.agg])
    seen = set()
    for _, route in c.routes:
        for rel in route:
            if rel.id not in seen:
                seen.add(rel.id)
                noun = model.table(rel.table).noun
                add("lookup", f"Look up {describe_route(model, [rel])}",
                    f"Each {noun} has at most one, so no row is repeated."
                    + (f" {rel.unmatched_rows} without a match are kept." if rel.unmatched_rows else ""))
    for p in pieces(model, q):
        if p["kind"] == "filter":
            add("filter", p["text"][0].upper() + p["text"][1:], "Every other row is left out.")
    for text in _filters(model, q.part):
        verb = "Count" if model.measure(q.measures[0]).agg == "count" else "Add up"
        add("measure", f"{verb} the part {text}", "Then divide it by the whole.")
    for g in q.group_by:
        dim = None if g.dimension == "date" else model.dimension(g.dimension)
        name = g.grain if dim is None else dim.label.lower()
        text = "One line in the answer for each."
        if dim and dim.entity:
            text += " Two with the same name stay separate."
        elif dim and model.table(dim.table).column(dim.column).normalize:
            text += " Different spellings of one value are merged."
        add("group", f"Split by {name}", text)
    if len(c.tables) > 1:
        add("combine", "Line the results up",
            "Each table is totalled on its own first. Joining them directly could count rows twice.")
    if q.share:
        add("measure", "Turn each into a share", "Its figure divided by the total of all of them.")
    if q.change:
        grain = next(g.grain for g in q.group_by if g.grain)
        add("measure", "Compare with the period before",
            f"The change since the previous {grain}, in percent. Blank when that {grain} has no data.")
    if q.divide_by:
        add("measure", "Divide the two totals", "After each was worked out on its own.")
    if q.records and (order := _order(model, q)):
        add("order", f"Keep the {order[0]['text']}" if q.limit else f"Sort by {c.sorted_by[0]}",
            "" if q.sort else "In order of their id.")
    if q.group_by:
        by = next((x.label.lower() for x in c.columns if x.name == c.sorted_by[0]), "")
        dated = any(x.name == c.sorted_by[0] and x.kind == "date" for x in c.columns)
        how = ("newest first" if c.sorted_by[1] else "oldest first") if dated else (
            "highest first" if c.sorted_by[1] else "lowest first")
        add("order", f"Keep the {pieces(model, q)[-1]['text']}" if q.limit else "Sort",
            f"By {by}, {how}.")
    return out


def lines(c: Compiled, having: bool = False) -> list[dict]:
    """The SQL line by line, each with the kind of step it belongs to ("" for scaffolding)."""
    kinds = {x.name.lower(): "group" if x.role in ("group", "key") else "measure" for x in c.columns}
    out, clause, waiting, wrapped, depth = [], "", [], False, 0
    inside = 0  # how deep the brackets were when this WHERE began
    for text in c.sql.split("\n"):
        s = text.strip()
        kind = ""
        if clause == "filter" and depth > inside or clause == "filter" and s == ")":
            kind = "filter"  # a lookup inside the condition
        elif s.startswith("SELECT"):
            clause, waiting = "select", []
        elif s.startswith("UNION"):
            clause, kind = "", "combine"
        elif s.startswith("FROM"):
            clause = "from"
        elif s.startswith("LEFT JOIN"):
            clause = kind = "lookup"
        elif s.startswith("WHERE"):
            clause = kind = "order" if wrapped and not having else "filter"
            inside = depth
        elif s.startswith("GROUP BY"):
            clause = kind = "group"
        elif s.startswith(("ORDER BY", "LIMIT")):
            clause = kind = "order"
        elif s.startswith(") AS "):
            clause, wrapped = "from", True
            kind = "combine" if s.startswith(") AS parts") else ""
        elif clause == "select" and s in ("*", "*,"):
            pass
        elif clause == "select":
            named = re.match(r'.*\bAS "?([^"]+?)"?,?$', s) or re.match(r'"?([^"]+?)"?,?$', s)
            kind = kinds.get(named.group(1).lower(), "") if named else ""
            if not kind:
                waiting.append(len(out))  # an expression over several lines is named on its last one
            else:
                for i in waiting:
                    out[i]["kind"] = kind
                waiting = []
        elif clause in ("lookup", "filter", "group", "order"):
            kind = clause
        depth += text.count("(") - text.count(")")
        out.append(dict(text=text, kind=kind))
    return out


def written(r, checks: list[dict], most: int, plain) -> dict:
    """An answer whose SQL an AI wrote and Wren planned, in the shape the page expects."""
    columns = []
    for name, kind in r.columns:
        label = name.replace("_", " ").strip()
        if kind == "number" and {"percent", "percentage", "pct"} & set(name.lower().split("_")):
            kind = "percent"
        columns.append(dict(name=name, label=label[:1].upper() + label[1:], kind=kind, role="field", grain=None))
    rows = [[plain(v) for v in row] for row in r.rows[:most]]
    for i, c in enumerate(columns):
        days = [row[i][5:] for row in rows if row[i] is not None] if c["kind"] == "date" else []
        if days:
            c["grain"] = "year" if set(days) == {"01-01"} and len(days) > 1 else (
                "month" if all(d.endswith("-01") for d in days) else "day")
    return dict(kind="sql", query=None, reading=r.reading, sql=r.written, planned=r.sql,
                lines=[dict(text=x, kind="") for x in r.written.split("\n")], columns=columns, rows=rows,
                truncated=len(r.rows) > most, checks=checks, assumptions=[*r.assumptions, *r.notes])
