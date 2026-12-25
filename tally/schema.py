"""Turns the semantic model into a star or snowflake design: one event table and what describes it.

A star links every description straight to the event and folds small lookups into their parent.
A snowflake keeps the lookups apart, the way the data is stored. Both come with SQL views, and
`check` runs those views against the data to show that no row was lost or repeated.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .compiler import describe_route
from .model import Column, Kind, Relationship, SemanticModel, Table, TallyError
from .modeler import NOT_EVENTS, RATE_WORDS, human, plural, words
from .proof import same

# Dates that start something lasting. An account is opened once, then kept.
LASTING = {"opened", "open", "start", "started", "begin", "joined", "hired", "registered", "since", "from"}


@dataclass
class Field:
    name: str
    what: str  # "key", "link", "measure" (adds up), "rate" (only averages), "date" or "attribute"
    sql: str
    source: str  # "branches.city"


@dataclass
class Node:
    id: str
    title: str
    kind: str  # "fact", "event" (another event this one belongs to), "dimension" or "calendar"
    view: str
    rows: int | None
    source: str  # FROM and JOIN clauses
    fields: list[Field] = field(default_factory=list)
    folded: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def select(self) -> str:
        head = "SELECT DISTINCT" if self.kind == "calendar" else "SELECT"
        return f"{head}\n  " + ",\n  ".join(f"{f.sql} AS {_q(f.name)}" for f in self.fields) + f"\n{self.source}"


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def adds_up(c: Column) -> bool:
    return c.role == "measure" and not RATE_WORDS & set(words(c.name))


def title(t: Table) -> str:
    """A noun without a warehouse prefix: DimCustomer is a customer."""
    ws = t.noun.split()
    return " ".join(ws[1:] if len(ws) > 1 and ws[0] in ("dim", "fact", "fct") else ws)


def a_(noun: str) -> str:
    return f"{'an' if noun[:1] in 'aeio' else 'a'} {noun}"


def facts(m: SemanticModel) -> list[Table]:
    return sorted((t for t in m.tables if t.kind == "fact"), key=lambda t: -t.rows)


def reach(m: SemanticModel, start: str) -> list[str]:
    """Every table that describes one row of `start`, nearest first."""
    out = [start]
    for name in out:
        out += dict.fromkeys(r.to_table for r in m.relationships if r.table == name and r.to_table not in out)
    return out[1:]


# -- What only a person knows ----------------------------------------------------------
def event_dates(t: Table) -> list[str]:
    return [c.name for c in t.columns if c.kind is Kind.date and not NOT_EVENTS & set(words(c.name))]


def questions(m: SemanticModel) -> list[dict]:
    out = []
    events = {t.name for t in m.tables if t.kind == "fact"}
    for t in m.tables:
        used = [r.table for r in m.relationships if r.to_table == t.name and r.table in events]
        many = plural(title(t))
        sums = [human(c.name) for c in t.columns if adds_up(c)]
        lasting = used and t.date and LASTING & set(words(t.date)) and sums
        if lasting or "kind" in t.decided:
            also = _and([plural(title(m.table(x))) for x in dict.fromkeys(used)]) if used else ""
            out.append(dict(
                about="kind", table=t.name, confirmed="kind" in t.decided,
                text=(f"Do you also want to analyse {many} on their own, or do they only describe {also}?" if used
                      else f"Do you want to analyse {many} on their own?"),
                choices=[
                    dict(value="fact", suggested=t.kind == "fact", text="On their own too" if used else "Yes",
                         effect=f"{many.capitalize()} get their own diagram"
                                f"{f', with {_and(sums)} to add up' if sums else ''}."),
                    dict(value="dimension", suggested=t.kind == "dimension",
                         text=f"Only to describe {also}" if used else "No",
                         effect=f"No separate diagram for {many}.")]))
        dates = event_dates(t)
        if t.kind == "fact" and len(dates) > 1:
            out.append(dict(
                about="date", table=t.name, confirmed="date" in t.decided,
                text=f"Which date says when a {title(t)} happened?",
                choices=[dict(value=d, suggested=d == t.date, text=human(d).capitalize(), effect="") for d in dates]))
    return out


def decide(m: SemanticModel, about: str, table: str, value: str) -> None:
    t = m.table(table)
    if about == "kind" and value in ("fact", "dimension"):
        t.kind = value
    elif about == "date" and value in event_dates(t):
        t.date = value
    else:
        raise TallyError("That isn't one of the choices.")
    if about not in t.decided:
        t.decided.append(about)


# -- The design -------------------------------------------------------------------------
def design(m: SemanticModel, fact: str, shape: str = "star") -> dict:
    f = m.table(fact)
    if f.kind != "fact":
        raise TallyError(f"'{fact}' only describes other records, so it has no diagram of its own.")
    near = reach(m, fact)
    direct = {r.to_table for r in m.relationships if r.table == fact}
    # An event further up isn't a snowflake branch: the row belongs to it.
    stored = "snowflake" if any(n not in direct for n in near) else "star"
    if stored == "star":
        shape = "star"
    build = _Builder(m, f, near)
    nodes, links = build.star(direct) if shape == "star" else build.snowflake()
    return dict(fact=fact, shape=shape, stored=stored, nodes=nodes, links=links,
                why=_why(m, f, near, direct), notes=build.notes)


def _why(m: SemanticModel, f: Table, near: list[str], direct: set[str]) -> str:
    far = [n for n in near if n not in direct]
    if not near:
        return f"Nothing in the data describes {a_(title(f))}, so there is only one table."
    if not far:
        return f"Your data is already a star: everything that describes {a_(title(f))} is one step away."
    route = _route(m, f.name, far[0])
    return (f"Your data is stored as a snowflake: {a_(title(f))} reaches its {title(m.table(far[0]))} "
            f"through its {title(m.table(route[-2].to_table))}.")


def _route(m: SemanticModel, start: str, goal: str) -> list[Relationship]:
    routes = m.routes(start, goal)
    chosen = next((p.route for p in m.paths if (p.table, p.to_table) == (start, goal)), None)
    return next((r for r in routes if [x.id for x in r] == chosen), routes[0])


class _Joins:
    """FROM one table plus the many-to-one lookups its columns need."""

    def __init__(self, m: SemanticModel, table: str):
        self.m, self.table = m, table
        self.alias: dict[tuple[str, ...], str] = {(): "t"}
        self.lines = [f"FROM {_q(table)} AS t"]

    def at(self, route: list[Relationship]) -> str:
        ids: tuple[str, ...] = ()
        for r in route:
            before, ids = self.alias[ids], (*ids, r.id)
            if ids not in self.alias:
                a = self.alias[ids] = f"j{len(self.alias)}"
                self.lines += [f"LEFT JOIN {_q(r.to_table)} AS {a}", f"  ON {before}.{_q(r.column)} = {a}.{_q(r.to_column)}"]
        return self.alias[ids]

    @property
    def sql(self) -> str:
        return "\n".join(self.lines)


class _Builder:
    def __init__(self, m: SemanticModel, f: Table, near: list[str]):
        self.m, self.f, self.near = m, f, near
        self.notes: list[str] = []
        self.taken = {t.name.lower() for t in m.tables}

    def _view(self, prefix: str, t: str) -> str:
        name = f"{prefix}_{'_'.join(words(t))}"
        while name in self.taken:
            name += "_view"
        self.taken.add(name)
        return name

    def star(self, direct: set[str]):
        arms = [n for n in self.near if n in direct or not self._small(n)]
        nodes, links = [], []
        fact, joins = self._table(self.f, "fact")
        for n, (route, every) in [(arm, way) for arm in arms for way in self._roles(arm)]:
            t = self.m.table(n)
            node, nj = self._table(t, "event" if t.kind == "fact" else "dimension", route[-1].role)
            if every:  # origin airport and destination airport: one table, two descriptions
                node.id, node.title = route[0].id, f"{route[0].role} {title(t)}".strip()
            self._fold(node, nj, t, [], arms)
            node.source = nj.sql
            key = self._free(fact, f"{'_'.join(words(node.title))}_key")
            fact.fields.append(Field(key, "link", f"{joins.at(route)}.{_q(t.key)}", route[-1].id))
            nodes.append(node)
            others = [] if every else [r for r in self.m.routes(self.f.name, n) if r != route]
            links.append(dict(source=self.f.name, target=node.id, column=key, evidence=[r.evidence for r in route],
                              text=f"Each {title(self.f)} has one {node.title}" + (
                                  f": {describe_route(self.m, route)}." if len(route) > 1 or others else ".")))
            if others:
                self.notes.append(f"{node.title.capitalize()} means {describe_route(self.m, route)}. "
                                  f"{_and([describe_route(self.m, r) for r in others]).capitalize()} "
                                  f"{'is' if len(others) == 1 else 'are'} left out.")
        return self._finish(fact, joins, nodes, links)

    def _roles(self, n: str) -> list[tuple[list[Relationship], bool]]:
        """How the event links to `n`, and whether that is one of several direct links that all count."""
        direct = [[r] for r in self.m.relationships if r.table == self.f.name and r.to_table == n]
        return [(r, True) for r in direct] if len(direct) > 1 else [(_route(self.m, self.f.name, n), False)]

    def snowflake(self):
        nodes, links = [], []
        fact, joins = self._table(self.f, "fact")
        made = {self.f.name: (fact, joins)}
        for n in self.near:
            t = self.m.table(n)
            made[n] = self._table(t, "event" if t.kind == "fact" else "dimension")
            nodes.append(made[n][0])
        for r in self.m.relationships:
            if r.table in made and r.to_table in made and r.to_table != self.f.name:
                node, nj = made[r.table]
                key = self._free(node, f"{'_'.join(words(f'{r.role} {title(self.m.table(r.to_table))}'))}_key")
                node.fields.append(Field(key, "link", f"{nj.at([r])}.{_q(r.to_column)}", r.id))
                goal = title(self.m.table(r.to_table))
                links.append(dict(source=r.table, target=r.to_table, column=key, evidence=[r.evidence],
                                  text=f"Each {title(self.m.table(r.table))} has one {f'{r.role} {goal}'.strip()}."))
        for node, nj in made.values():
            node.source = nj.sql
        return self._finish(fact, joins, nodes, links)

    def _table(self, t: Table, kind: str, role: str = "") -> tuple[Node, _Joins]:
        linked = {r.column for r in self.m.relationships if r.table == t.name}
        name = f"{role} {title(t)}".strip()
        node = Node(t.name, name, kind, self._view("fact" if kind == "fact" else "dim", name), t.rows, "")
        left = []
        for c in t.columns:
            if c.name in linked:
                continue
            if kind != "fact" and adds_up(c):
                left.append(human(c.name))
                continue
            what = c.role if c.role in ("key", "date") else "attribute"
            if c.role == "measure" and kind == "fact":
                what = "measure" if adds_up(c) else "rate"
            node.fields.append(Field(c.name, what, self._value("t", c), f"{t.name}.{c.name}"))
        if left:
            verb = "is" if len(left) == 1 else "are"
            node.notes.append(f"{_and(left).capitalize()} {verb} left out: one {title(t)} can have "
                              f"several {plural(title(self.f))}, so adding {'it' if len(left) == 1 else 'them'} up "
                              "here would count some more than once.")
        return node, _Joins(self.m, t.name)

    @staticmethod
    def _value(alias: str, c: Column) -> str:
        return f"UPPER(TRIM({alias}.{_q(c.name)}))" if c.normalize else f"{alias}.{_q(c.name)}"

    @staticmethod
    def _free(node: Node, name: str) -> str:
        used = {f.name.lower() for f in node.fields}
        while name.lower() in used:
            name += "_2"
        return name

    def _small(self, name: str, seen: tuple[str, ...] = ()) -> bool:
        """A lookup that only gives a code its name, such as a region or an account type."""
        t = self.m.table(name)
        out = [r for r in self.m.relationships if r.table == name]
        extra = [c for c in t.columns if c.role != "key" and c.name not in {r.column for r in out}]
        return (t.kind == "dimension" and len(extra) <= 1 and name not in seen
                and all(self._small(r.to_table, (*seen, name)) for r in out))

    def _fold(self, node: Node, joins: _Joins, t: Table, route: list[Relationship], arms: list[str]) -> None:
        for r in self.m.relationships:
            if r.table != t.name or r.to_table in arms or r.to_table == self.f.name or r in route:
                continue
            inner, path = self.m.table(r.to_table), [*route, r]
            links = {x.column for x in self.m.relationships if x.table == inner.name}
            for c in inner.columns:
                if c.role == "key" or c.name in links:
                    continue
                noun = words(f"{r.role} {title(inner)}")
                name = c.name if set(noun) <= set(words(c.name)) else "_".join([*noun, *words(c.name)])
                node.fields.append(Field(self._free(node, name), "attribute", self._value(joins.at(path), c),
                                         f"{inner.name}.{c.name}"))
            node.folded.append(inner.name)
            self._fold(node, joins, inner, path, arms)

    def _finish(self, fact: Node, joins: _Joins, nodes: list[Node], links: list[dict]):
        calendar = _Joins(self.m, self.f.name)
        when = self._when(joins, calendar)
        if when:
            sql, at, column, note = when
            key = self._free(fact, "date_key")
            fact.fields.append(Field(key, "link", f"CAST({sql} AS DATE)", column))
            view = self._view("dim", f"{title(self.f)} date")
            cal = Node("(calendar)", "date", "calendar", view, None,
                       f"{calendar.sql}\nWHERE {at} IS NOT NULL")
            cal.fields = [Field("date_key", "key", f"CAST({at} AS DATE)", column)] + [
                Field(part, "attribute", f"EXTRACT({part.upper()} FROM {at})", column)
                for part in ("year", "quarter", "month", "day")]
            cal.notes.append(f"Not a table in your data. Made from {column}, to split results by month or year.")
            nodes.insert(0, cal)
            links.insert(0, dict(source=self.f.name, target=cal.id, column=key, evidence=[], text=note))
        fact.source = joins.sql
        order = {"key": 0, "link": 1, "measure": 2, "rate": 3, "date": 4, "attribute": 5}
        for n in (fact, *nodes):
            n.fields.sort(key=lambda x: order[x.what])
        return [fact, *nodes], links

    def _when(self, joins: _Joins, calendar: _Joins) -> tuple[str, str, str, str] | None:
        """The event's own date, or the date of the event it belongs to (an order line has its order's)."""
        if self.f.date:
            day = f"t.{_q(self.f.date)}"
            return day, day, f"{self.f.name}.{self.f.date}", f"Each {title(self.f)} happened on one date."
        for n in self.near:
            t = self.m.table(n)
            # When an account was opened says nothing about when its card was issued.
            if t.kind == "fact" and t.date and not LASTING & set(words(t.date)):
                route = _route(self.m, self.f.name, n)
                return (*(f"{j.at(route)}.{_q(t.date)}" for j in (joins, calendar)), f"{n}.{t.date}",
                        f"{a_(title(self.f)).capitalize()} has no date of its own, so it takes the date of its {title(t)}.")
        return None


def _and(items: list[str]) -> str:
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)


# -- SQL and proof ------------------------------------------------------------------------
def views(nodes: list[Node]) -> str:
    return "\n\n".join(f"CREATE OR REPLACE VIEW {_q(n.view)} AS\n{n.select};" for n in [*nodes[1:], nodes[0]])


def check(con, d: dict) -> list[dict]:
    """Runs the views as plain queries: nothing is created in the database."""
    fact, *others = d["nodes"]
    sums = [f for f in fact.fields if f.what == "measure"]
    table = _q(fact.id)
    adds = "".join(f", SUM({_q(f.name)})" for f in sums)  # measures keep their column names
    was = con.execute(f"SELECT COUNT(*){adds} FROM {table}").fetchone()
    now = con.execute(f"SELECT COUNT(*){adds} FROM ({fact.select}) AS x").fetchone()
    out = [dict(passed=was[0] == now[0], title="No row lost or repeated",
                text=f"{was[0]:,} rows in {fact.id}, {now[0]:,} in the design.")]
    if sums:
        ok = all(same(a, b) for a, b in zip(was[1:], now[1:]))
        out.append(dict(passed=ok, title="Totals unchanged", text=f"{_and([human(f.name) for f in sums]).capitalize()}: "
                        + ("same before and after." if ok else "different before and after.")))
    bad = []
    for n in others:
        key = next(f.name for f in n.fields if f.what == "key")
        rows, different = con.execute(f"SELECT COUNT(*), COUNT(DISTINCT {_q(key)}) FROM ({n.select}) AS x").fetchone()
        if rows != different:
            bad.append(n.title)
    if others:
        out.append(dict(passed=not bad, title="Every link finds one row at most",
                        text=f"{_and(bad).capitalize()} would repeat rows." if bad else
                        f"Checked the key of {_and([n.title for n in others])}."))
    return out


def overview(con, m: SemanticModel, fact: str | None, shape: str, routes: list[dict]) -> dict:
    """Everything the schema page shows. `routes` are the open questions about which link is meant."""
    events = facts(m)
    covered = {n for f in events for n in (f.name, *reach(m, f.name))}
    out = dict(
        facts=[dict(name=t.name, title=plural(title(t)).capitalize(), rows=t.rows) for t in events],
        questions=questions(m),
        left_out=[dict(name=t.name, title=plural(title(t))) for t in m.tables if t.name not in covered], design=None)
    if not events:
        return out
    if fact not in {t.name for t in events}:
        fact = events[0].name
    d = design(m, fact, shape)
    inside = {fact, *reach(m, fact)}
    ask = [q for q in routes if q["table"] in inside and q["to_table"] in inside
           and not (q["table"] == fact and all(len(c["route"]) == 1 for c in q["choices"]))]  # both are drawn
    out["routes"] = ask
    out["questions"] = [q for q in out["questions"] if q["table"] in inside]
    out["design"] = dict(
        fact=fact, shape=d["shape"], stored=d["stored"], why=d["why"], notes=d["notes"], links=d["links"],
        grain=f"One row is one {title(m.table(fact))}.", sql=views(d["nodes"]), checks=check(con, d),
        draft=any(not q["confirmed"] for q in [*ask, *out["questions"]]),
        nodes=[dict(id=n.id, title=n.title, kind=n.kind, view=n.view, rows=n.rows, folded=n.folded, notes=n.notes,
                    fields=[dict(name=f.name, what=f.what, source=f.source) for f in n.fields])
               for n in d["nodes"]])
    return out
