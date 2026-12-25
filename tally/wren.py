"""Questions beyond Tally's own query format, answered through WrenAI (https://github.com/Canner/WrenAI).

Tally's format covers totals, lists, percentages, ratios and growth, and every such answer is calculated
twice. A median, a running total or "the first transaction of each customer" doesn't fit it. For those the
AI writes SQL against the same semantic model, translated into Wren's modelling language:

1. Wren accepts only a read of this model's tables, and turns the model's rules into real SQL.
2. `repeats` below follows the joins, and rejects SQL that would add up the same record more than once.
3. The result runs in a read-only transaction with a time limit.

What nobody can promise is that the AI understood the question, so these answers say so on the page.
"""
from __future__ import annotations

import base64
import json
import re
import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

import duckdb
import sqlglot
from pydantic import BaseModel
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from .model import Kind, SemanticModel, TallyError
from .modeler import plural

SECONDS = 30
TYPES = {Kind.text: "VARCHAR", Kind.number: "DOUBLE", Kind.date: "DATE", Kind.boolean: "BOOLEAN"}
# Functions sqlglot has no class for. Anything else unknown is refused: DuckDB has functions that read
# settings and files, and a list of the harmless ones is safer than a list of the harmful ones.
HARMLESS = set("""arg_max arg_min ceil ceiling century corr cume_dist date_add date_diff date_part date_sub date_trunc
 datediff datepart day dayname dayofmonth dayofweek dayofyear epoch first floor format greatest isodow kurtosis last
 last_day least list_aggregate mad make_date max_by median min_by mode month monthname nth_value ntile percent_rank
 percentile_cont percentile_disc printf quantile quantile_cont quantile_disc quarter regr_slope round skewness
 stddev stddev_pop stddev_samp strftime time_bucket trunc var_pop var_samp variance week weekday year yearweek""".split())

SYSTEM = """You answer a business question by writing one DuckDB SELECT statement over the tables below.
status "answer": put the SQL in `sql`, and in `reading` one plain sentence saying exactly what it calculates,
  for someone who has never seen a database. Record each choice you made in `assumptions`, one short sentence each.
status "clarify": the question has several reasonable readings that give different numbers. Ask in `message`,
  and give up to 4 complete rephrasings in `options`.
status "refuse": the tables have nothing for part of the question, or it asks for a forecast, a cause or a change
  to the data. Say which part in `message`.

Rules:
- Some columns list their values. For the others you haven't been shown any, so write the value the way the question
  does, compare text with lower(), and say so in `assumptions`.
- Use only these tables and columns, without a schema name. Never use a stand-in for something that is missing.
- Join only on the links listed. Joining a table to one that has many rows for it repeats its rows, so total each
  table in its own subquery first, then join the totals.
- Some links point at records that don't exist. Use LEFT JOIN when leaving them out would change a figure.
- People can share a name, so group people by their key as well as their name.
- Show names rather than ids where there are names, and give every column a short readable alias in snake_case.
- Return only the columns that answer the question.
- When the question asks for a percentage, give a number from 0 to 100 and end its alias in _percent. When it asks
  to divide one figure by another, give the plain result and don't multiply it by 100.
- Order the rows in the way that reads best, and use LIMIT only if the question implies one."""


class Written(BaseModel):
    status: Literal["answer", "clarify", "refuse"]
    sql: str = ""
    reading: str = ""
    message: str = ""
    options: list[str] = []
    assumptions: list[str] = []


@dataclass
class Result:
    status: str
    message: str = ""
    options: list[str] = field(default_factory=list)
    written: str = ""  # what the AI wrote
    sql: str = ""  # what ran, with Wren's definitions filled in
    reading: str = ""
    assumptions: list[str] = field(default_factory=list)
    columns: list[tuple[str, str]] = field(default_factory=list)  # name and kind
    rows: list[tuple] = field(default_factory=list)
    joins: int = 0
    notes: list[str] = field(default_factory=list)


class Rejected(Exception):
    """The SQL can't be used. The message goes back to the AI for another try."""


def manifest(model: SemanticModel) -> dict:
    """The semantic model in Wren's modelling language (MDL)."""
    tables = []
    for t in model.tables:
        entry = dict(name=t.name, columns=[dict(name=c.name, type=TYPES[c.kind]) for c in t.columns])
        if any(c.normalize for c in t.columns):  # 'ATM', 'atm' and ' ATM ' are one channel; the AI never has to know
            cols = (f"upper(trim({_q(c.name)})) AS {_q(c.name)}" if c.normalize else _q(c.name) for c in t.columns)
            entry["refSql"] = f"SELECT {', '.join(cols)} FROM main.{_q(t.name)}"
        else:
            entry["tableReference"] = dict(schema="main", table=t.name)
        tables.append(entry | (dict(primaryKey=t.key) if t.key else {}))
    links = [dict(name=f"{r.table}_{r.column}", models=[r.table, r.to_table], joinType="MANY_TO_ONE",
                  condition=f"{_q(r.table)}.{_q(r.column)} = {_q(r.to_table)}.{_q(r.to_column)}")
             for r in model.relationships]
    return dict(catalog="tally", schema="public", models=tables, relationships=links)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def describe(model: SemanticModel) -> str:
    out = []
    for t in model.tables:
        cols = []
        for c in t.columns:
            named = c.values and c.shared and c.name != t.label
            values = [v.strip().upper() if c.normalize else v for v in c.values] if named else []
            listed = ", ".join(map(repr, dict.fromkeys(values)))
            cols.append(f"{c.name} {TYPES[c.kind]}" + (" key" if c.name == t.key else "")
                        + (f" (values: {listed})" if listed else ""))
        out.append(f"{t.name}, one row per {t.noun}" + (f", dated by {t.date}" if t.date else "") + f": {'; '.join(cols)}")
    out.append("Links, each from many rows to one:")
    out += [f"{r.table}.{r.column} = {r.to_table}.{r.to_column}" + (f" ({r.role})" if r.role else "")
            + (f", {r.unmatched_rows} rows point at nothing" if r.unmatched_rows else "") for r in model.relationships]
    chosen = [p for p in model.paths if p.confirmed]
    out += [f"For {p.table} by {p.to_table}, the person chose this route: {', '.join(p.route)}" for p in chosen]
    return "\n".join(out)


class Wren:
    def __init__(self, model: SemanticModel):
        try:
            from wren import DataSource, WrenEngine, WrenError  # slow to load, so only when first needed
            from wren.config import WrenConfig
        except ImportError:
            raise TallyError("That needs a calculation Tally can't do on its own. Installing WrenAI adds it: "
                             "pip install wrenai") from None
        self.model, self.error = model, WrenError
        text = base64.b64encode(json.dumps(manifest(model)).encode()).decode()
        self.engine = WrenEngine(text, DataSource.duckdb, {}, fallback=False,
                                 config=WrenConfig(strict_mode=True, deny_data_readers=True))

    def plan(self, sql: str) -> tuple[str, int, list[str]]:
        """The SQL to run, once Wren and the join check both accept it."""
        try:
            tree = sqlglot.parse_one(sql, read="duckdb")
        except sqlglot.errors.SqlglotError as e:
            raise Rejected(f"it is not valid SQL: {str(e)[:200]}") from None
        if not isinstance(tree, exp.Query):
            raise Rejected("only a single SELECT is allowed")
        for f in tree.find_all(exp.Anonymous):
            if f.name.lower() not in HARMLESS:
                raise Rejected(f"the function {f.name} is not allowed")
        if any(w.args.get("recursive") for w in tree.find_all(exp.With)):
            raise Rejected("recursive queries are not allowed")
        try:
            planned = self.engine.dry_plan(sql)
        except self.error as e:
            raise Rejected(re.sub(r"\s*phase=\w+", "", str(e))[:300]) from None
        return planned, *repeats(self.model, tree)

    def run(self, con, sql: str, limit: int) -> tuple[list, list]:
        cur = con.cursor()
        timer = threading.Timer(SECONDS, cur.interrupt)
        timer.start()
        try:
            cur.execute("BEGIN TRANSACTION READ ONLY")
            cur.execute(sql)
            columns = [(d[0], _kind(str(d[1]))) for d in cur.description]
            return columns, cur.fetchmany(limit + 1)
        except duckdb.InterruptException:
            raise TallyError(f"That took longer than {SECONDS} seconds, so I stopped it. Try a shorter period.") from None
        except (duckdb.BinderException, duckdb.CatalogException, duckdb.ParserException) as e:
            raise Rejected(f"the database refused it: {str(e)[:300]}") from None
        except duckdb.Error as e:  # these can quote a value from the data, and the reason goes back to the AI
            raise Rejected(f"it failed while running ({type(e).__name__})") from None
        finally:
            timer.cancel()
            cur.close()  # ends the transaction too

    def answer(self, con, question: str, provider, today: date | None = None, limit: int = 2000) -> Result:
        from .llm import Unusable
        system = f"{SYSTEM}\n\n{describe(self.model)}"
        asked = f"Today is {(today or date.today()).isoformat()}.\nQuestion: {question}"
        problem = ""
        for _ in range(3):
            retry = f"\nYour previous SQL was:\n{problem}\nWrite it again without that problem." if problem else ""
            try:
                w = provider.reply(system, asked + retry, Written)
            except Unusable as e:
                problem = str(e)
                continue
            if w.status != "answer":
                return Result(w.status, message=w.message, options=w.options[:4])
            try:
                sql, joins, notes = self.plan(w.sql)
                columns, rows = self.run(con, sql, limit)
            except Rejected as e:
                problem = f"{w.sql}\nIt was rejected because {e}."
                continue
            return Result("answer", written=pretty(w.sql), sql=sql, reading=w.reading, assumptions=w.assumptions,
                          columns=columns, rows=rows, joins=joins, notes=notes)
        raise TallyError("I couldn't get a calculation for that which passes the safety checks, so I'm not showing one. "
                         "Try asking for one thing at a time.")


def pretty(sql: str) -> str:
    return sqlglot.parse_one(sql, read="duckdb").sql(dialect="duckdb", pretty=True)


def _kind(kind: str) -> str:
    kind = kind.upper()
    if kind.startswith(("DECIMAL", "DOUBLE", "FLOAT", "REAL", "NUMBER")) or "INT" in kind and "INTERVAL" not in kind:
        return "number"
    return "date" if kind.startswith(("DATE", "TIMESTAMP")) else "text"


# -- would any record be added up more than once? ---------------------------------------------------
# Every column is followed back to the record it came from. What can't be followed is refused, so a new way of
# writing SQL can only make this check too strict, never too trusting.
STEADY = (exp.Min, exp.Max, exp.AnyValue, exp.ArgMax, exp.ArgMin, exp.First, exp.Last)  # repeating a row changes nothing
NEIGHBOUR = (exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue)
UNKNOWN_AGGREGATES = {"kurtosis", "skewness", "mad", "corr", "regr_slope", "quantile", "quantile_disc", "percentile_disc",
                      "percentile_cont", "mode", "median", "stddev", "variance", "list_aggregate"}


def repeats(model: SemanticModel, tree: exp.Expression) -> tuple[int, list[str]]:
    """Raises if a total is taken over rows that something has repeated or merged.
    Returns how many joins were followed, and what a bare COUNT(*) over a join really counts."""
    schema = {t.name: {c.name: TYPES[c.kind] for c in t.columns} for t in model.tables}
    try:
        tree = qualify(tree.copy(), schema=schema, dialect="duckdb", quote_identifiers=False)
    except sqlglot.errors.SqlglotError as e:
        raise Rejected(f"its columns can't be traced: {str(e)[:200]}") from None
    for kind, what in ((exp.Unnest, "UNNEST"), (exp.Explode, "UNNEST"), (exp.Lateral, "LATERAL"), (exp.Pivot, "PIVOT"),
                       (exp.Rollup, "ROLLUP"), (exp.Cube, "CUBE"), (exp.GroupingSets, "GROUPING SETS"),
                       (exp.GenerateSeries, "generate_series"), (exp.Repeat, "repeat"), (exp.Pad, "lpad")):
        if tree.find(kind):
            raise Rejected(f"{what} is not allowed here")
    for x in tree.find_all(exp.Not):
        if isinstance(x.this, exp.In) and x.this.args.get("query"):
            raise Rejected("NOT IN with a subquery finds nothing as soon as one value is empty. Use NOT EXISTS instead")
    joins, notes = 0, []
    for scope in traverse_scope(tree):
        if not isinstance(scope.expression, exp.Select) or not scope.selected_sources:
            continue
        joins += len(scope.selected_sources) - 1
        again = _repeated(model, scope)
        carried = {n: _carried(model, s) for n, (_, s) in scope.selected_sources.items()}
        for agg in _aggregates(scope):
            if agg.find(exp.Subquery, exp.Select):
                raise Rejected("an aggregate contains a subquery. Work the subquery out in a CTE first, then join it")
            if isinstance(agg.this, exp.Distinct):
                if not isinstance(agg, exp.Count):
                    raise Rejected("adding up DISTINCT values merges records that happen to have the same amount")
                continue
            if isinstance(agg, STEADY):
                continue
            columns = [c for c in agg.find_all(exp.Column) if c.table in scope.selected_sources]
            # COUNT(*) counts the most detailed rows, which is wrong only when nothing is left unrepeated.
            bad = _added(model, scope, columns, again, carried) if columns else (
                again if again == set(scope.selected_sources) else set())
            if bad:
                raise Rejected(f"{agg.sql(dialect='duckdb')} counts rows of {', '.join(sorted(bad))} several times, because "
                               "a join, union or grouping repeats them. Total that table in its own subquery before joining")
            if not columns and len(scope.selected_sources) > 1:
                rows = [s.name for n, (_, s) in scope.selected_sources.items() if n not in again and isinstance(s, exp.Table)]
                nouns = [t.noun for t in model.tables if t.name in rows]
                if nouns:
                    notes.append(f"The count is of {' and '.join(dict.fromkeys(plural(n) for n in nouns))}.")
    return joins, list(dict.fromkeys(notes))


def _aggregates(scope: Scope):
    yield from (a for a in scope.find_all(exp.AggFunc) if not isinstance(a, NEIGHBOUR))
    yield from (a for a in scope.find_all(exp.Anonymous) if a.name.lower() in UNKNOWN_AGGREGATES)


def _windowed(agg) -> bool:
    above = agg.parent
    while isinstance(above, (exp.Filter, exp.IgnoreNulls, exp.RespectNulls, exp.WithinGroup)):
        above = above.parent
    return isinstance(above, exp.Window)


def _collapses(scope: Scope) -> bool:
    """Whether the SELECT turns many rows into one without a GROUP BY."""
    return any(not _windowed(a) for a in _aggregates(scope))


def _together(scope: Scope):
    """Conditions that always hold for a row. One inside an OR or a NOT promises nothing."""
    select = scope.expression
    places = [j.args.get("on") for j in select.args.get("joins") or []]
    where = select.args.get("where")
    todo = [x for x in (*places, where and where.this) if x is not None]
    while todo:
        x = todo.pop()
        if isinstance(x, exp.Paren):
            todo.append(x.this)
        elif isinstance(x, exp.And):
            todo += [x.this, x.expression]
        else:
            yield x


def _reach(model, scope: Scope) -> dict[str, set[str]]:
    """For each source, the sources that have at most one matching row for each of its rows."""
    edges: dict[tuple[str, str], set[str]] = {}
    for eq in _together(scope):
        if not isinstance(eq, exp.EQ):
            continue
        a, b = eq.this, eq.expression
        if isinstance(a, exp.Column) and isinstance(b, exp.Column) and a.table != b.table:
            edges.setdefault((a.table, b.table), set()).add(b.name.lower())
            edges.setdefault((b.table, a.table), set()).add(a.name.lower())
    unique = {n: _unique(model, source) for n, (_, source) in scope.selected_sources.items()}
    single = {n for n, u in unique.items() if frozenset() in u}  # one row, such as a grand total
    out = {}
    for start in unique:
        reached, todo = {start} | single, [start]
        while todo:
            here = todo.pop()
            for n in unique:
                on = edges.get((here, n))
                if n not in reached and on and any(u <= on for u in unique[n]):
                    reached.add(n)
                    todo.append(n)
        out[start] = reached
    return out


def _repeated(model, scope: Scope) -> set[str]:
    """The sources whose rows can appear more than once after this SELECT's joins."""
    return {n for n, near in _reach(model, scope).items() if near != set(scope.selected_sources)}


RATES = {"price", "cost", "rate", "percent", "pct", "percentage", "share", "ratio", "factor", "weight", "unit", "discount", "margin", "commission"}


def _added(model, scope: Scope, columns, again: set[str], carried: dict[str, set[str]]) -> set[str]:
    """The sources whose repeated rows change the total of an expression over these columns.

    "Days from the transaction to the dispute" has one value per dispute even when a transaction repeats, and a
    channel that only decides which rows count adds nothing. Quantity times the product's price is one value per
    order line. An amount from a repeated row, added by itself, does change the total."""
    def repeated(c):
        return c.table in again or c.name.lower() in carried.get(c.table, ())

    def scaled(c):
        x = c
        while x.parent is not None and not isinstance(x.parent, (exp.AggFunc, exp.Select)):
            x, inside = x.parent, x
            if isinstance(x, (exp.Mul, exp.Div)):
                other = x.expression if x.this is inside else x.this
                # A price goes with a quantity. An order's total times its lines' quantity is no figure at all.
                if not set(re.split(r"\W|_", c.name.lower())) & RATES:
                    return False
                if any(not repeated(o) for o in other.find_all(exp.Column) if o.table in scope.selected_sources):
                    return True
        return False

    def is_amount(c):
        above = c.find_ancestor(exp.Predicate, exp.AggFunc, exp.Select)
        if isinstance(above, exp.Predicate) or scaled(c):
            return False
        source = scope.selected_sources[c.table][1]
        t = next((t for t in model.tables if isinstance(source, exp.Table) and t.name.lower() == source.name.lower()), None)
        kind = next((x.kind for x in t.columns if x.name.lower() == c.name.lower()), None) if t else Kind.number
        return kind in (Kind.number, None)

    hit = [c for c in columns if repeated(c)]
    if len(hit) < len(columns):
        hit = [c for c in hit if is_amount(c)]
    return {c.table for c in hit}


def _tables(source) -> set[str]:
    if isinstance(source, exp.Table):
        return {source.name.lower()}
    if not isinstance(source, Scope):
        return set()
    # Through CTEs too: two that read the same table hold the same records under two names.
    inner = {n.lower(): s for n, s in source.sources.items() if isinstance(s, Scope)}
    return set().union(*({t.name.lower()} if t.name.lower() not in inner else _tables(inner[t.name.lower()])
                         for t in source.expression.find_all(exp.Table)), *(_tables(s) for s in inner.values()))


def _carried(model, source) -> set[str]:
    """Columns of a subquery whose values are already repeated or merged, so adding them up outside is wrong too."""
    if not isinstance(source, Scope):
        return set()
    select = source.expression
    if isinstance(select, exp.SetOperation):
        names = [n.lower() for n in select.named_selects]
        parts = source.set_operation_scopes
        base = [_tables(p) for p in parts]
        if len(parts) != 2 or not isinstance(select, exp.Union) or select.args.get("distinct") is not False or base[0] & base[1]:
            return set(names)  # rows merged, or possibly the same records twice
        out = set()
        for p in parts:
            theirs, bad = [n.lower() for n in p.expression.named_selects], _carried(model, p)
            out |= {names[i] for i, n in enumerate(theirs) if n in bad}
        return out
    if not isinstance(select, exp.Select):
        return {n.lower() for n in select.named_selects} if isinstance(select, exp.Query) else set()
    again = _repeated(model, source)
    near = _reach(model, source)
    inner = {n: _carried(model, s) for n, (_, s) in source.selected_sources.items()}
    group, distinct = select.args.get("group"), select.args.get("distinct")
    keys = list(group.expressions) if group else [e.unalias() for e in select.selects] if distinct else None
    out = set()
    for e in select.selects:
        name, value = e.alias_or_name.lower(), e.unalias()
        columns = [c for c in value.find_all(exp.Column) if c.table in source.selected_sources]
        if value.find(exp.Subquery, exp.Select):
            out.add(name)
        elif any(_windowed(a) for a in value.find_all(exp.AggFunc) if not isinstance(a, NEIGHBOUR)):
            out.add(name)  # a total written on every row
        elif keys is None:
            if not value.find(exp.AggFunc) and _added(model, source, columns, again, inner):
                out.add(name)
        else:
            adds = [a for a in value.find_all(exp.AggFunc) if not isinstance(a, STEADY)]
            for c in columns:
                if any(c.find_ancestor(exp.AggFunc) is a for a in adds):
                    continue  # checked where it is added up
                if c.name.lower() in inner[c.table]:
                    out.add(name)
                    break
                # Its record has to fall in one group only, or its value turns up once in each of them.
                spread = any(k.table not in near[c.table] for g in keys for k in g.find_all(exp.Column))
                plain = {g.name.lower() for g in keys if isinstance(g, exp.Column) and g.table == c.table}
                own = any(u <= plain for u in _unique(model, source.selected_sources[c.table][1]))
                if spread or not (own or c.find_ancestor(exp.AggFunc)):
                    out.add(name)  # without the record's own key, two records with the same amount become one
                    break
    return out


def _unique(model, source) -> list[frozenset]:
    """Sets of columns that pick out at most one row. An empty set means there is only one row."""
    if isinstance(source, exp.Table):
        t = next((t for t in model.tables if t.name.lower() == source.name.lower()), None)
        return [frozenset([t.key.lower()])] if t and t.key else []
    select = source.expression if isinstance(source, Scope) else None
    if not isinstance(select, exp.Select):
        return []
    shown = {e.this.sql() if isinstance(e, exp.Alias) else e.sql(): e.alias_or_name.lower() for e in select.selects}
    group = select.args.get("group")
    if group:
        by = [g.sql() for g in group.expressions]
        return [frozenset(shown[g] for g in by)] if by and all(g in shown for g in by) else []
    if _collapses(source):
        return [frozenset()]
    limit = select.args.get("limit")
    if limit and limit.expression and limit.expression.sql() == "1":
        return [frozenset()]
    out = [frozenset(shown.values())] if select.args.get("distinct") else []
    again = _repeated(model, source) if len(source.selected_sources) > 1 else set()
    for n, (_, inner) in source.selected_sources.items():
        if n in again:
            continue
        for u in _unique(model, inner):
            names = [next((alias for text, alias in shown.items() if text.lower() == f"{n}.{c}".lower()), None) for c in u]
            if all(names):
                out.append(frozenset(names))
    return out
