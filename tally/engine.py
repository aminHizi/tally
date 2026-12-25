"""Question in, checked answer out."""
from __future__ import annotations

import math
import re
import threading
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal

import duckdb

from . import explain, llm, schema, shop
from .compiler import compile_detail, compile_query, describe_route
from .model import Filter, GroupBy, NeedsChoice, PathChoice, Query, SemanticModel, TallyError
from .modeler import Proposal, plural, propose
from .planner import Plan, Stop
from .planner import plan as rules_plan
from .proof import naive_sql, prove, prove_records, same
from .spelling import Unsure, settle
from .wren import Result, Wren

MAX_ROWS = 2000
SECONDS = 60


def plain(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, float) and not math.isfinite(v):
        return None  # "not a number" has no place in JSON or on a page
    if isinstance(v, (bytes, bytearray)):
        return "(binary)"
    if isinstance(v, (list, dict, tuple)):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()[:10]
    return v


def _within(part: list, whole: list) -> bool:
    return any(whole[i:i + len(part)] == part for i in range(len(whole) - len(part) + 1))


class Workspace:
    def __init__(self, con, name: str, planner: str = "auto", demo: bool = False, parts: dict | None = None,
                 wrong: list[str] = ()):
        self.con, self.name, self.demo = con, name, demo
        try:
            con.execute("SET memory_limit = '2GB'")
        except duckdb.Error:
            pass  # a database that manages its own memory
        self.wrong, self.parts = set(wrong), dict(parts or {})
        self.proposal: Proposal = propose(con, name, self.wrong)
        if demo:
            self.share([f"{t.name}.{c.name}" for t in self.model.tables for c in t.columns])
        self.shop = shop.detect(self.model, self.parts, self.con.cursor())
        self.planner = llm.choose(demo) if planner == "auto" else planner
        self.provider = None
        self._wren: Wren | None = None

    @property
    def model(self) -> SemanticModel:
        return self.proposal.model

    @contextmanager
    def _cursor(self):
        """A cursor that is stopped after a minute, so one heavy question can't freeze the app."""
        con = self.con.cursor()
        timer = threading.Timer(SECONDS, con.interrupt)
        timer.start()
        try:
            yield con
        except duckdb.InterruptException:
            raise TallyError(f"That took longer than {SECONDS} seconds, so I stopped it. Try a shorter period.") from None
        finally:
            timer.cancel()

    # -- what a person decides -----------------------------------------------------
    def share(self, columns: list[str]) -> None:
        """Lets the AI see the values of these columns, and no others."""
        for t in self.model.tables:
            for c in t.columns:
                c.shared = bool(c.values) and f"{t.name}.{c.name}" in columns
        self._wren = None

    def shared(self) -> list[str]:
        return [f"{t.name}.{c.name}" for t in self.model.tables for c in t.columns if c.shared]

    def use(self, part: str, column: str) -> None:
        if part not in (*shop.PARTS, "date"):
            raise TallyError("That isn't one of the choices.")
        self.parts[part] = column
        self.shop = shop.detect(self.model, self.parts, self.con.cursor())

    def look_again(self) -> None:
        self.shop = shop.detect(self.model, self.parts, self.con.cursor())

    def unlink(self, link: str, restore: bool = False) -> None:
        """Forgets a link Tally found, or takes that back."""
        self.wrong = self.wrong - {link} if restore else self.wrong | {link}
        paths, shared = [p for p in self.model.paths if p.confirmed], self.shared()
        self.proposal, self._wren = propose(self.con, self.name, self.wrong), None
        for old in paths:
            for p in self.model.paths:
                if (p.table, p.to_table) == (old.table, old.to_table) and old.route in [
                        [r.id for r in x] for x in self.model.routes(p.table, p.to_table)]:
                    p.route, p.confirmed = old.route, True
        self.share(shared)
        self.shop = shop.detect(self.model, self.parts, self.con.cursor())

    def sent(self) -> str:
        """Exactly what an AI service is told about this data, apart from the question."""
        return llm.describe(self.model)

    # -- the review step ----------------------------------------------------------
    def overview(self) -> dict:
        m = self.model
        return dict(
            name=self.name,
            planner=self.planner,
            tables=[dict(name=t.name, noun=t.noun, kind=t.kind, rows=t.rows, key=t.key) for t in m.tables],
            relationships=[dict(id=r.id, text=(
                f"Each {m.table(r.table).noun} belongs to one {r.role + ' ' if r.role else ''}{m.table(r.to_table).noun}."),
                evidence=r.evidence, match_rate=r.match_rate, table=r.table, to_table=r.to_table)
                for r in m.relationships],
            rejected=[vars(x) for x in self.proposal.rejected],
            findings=self.proposal.findings,
            questions=self.questions(),
            examples=self.examples(),
            parts=shop.choices(self.model, self.shop),
            unlinked=sorted(self.wrong),
            categories=[dict(column=f"{t.name}.{c.name}", values=c.values[:8], count=len(c.values), shared=c.shared)
                        for t in m.tables for c in t.columns if c.values],
            basis=shop.basis(self.shop) if self.shop and self.shop.has("sales") else "",
            sales=self.shop.table if self.shop else None, demo=self.demo,
            can=[k for k in ("sales", "quantity", "orders", "basket", "margin", "tax", "customers", "item", "category", "customer", "staff",
                             "payment", "place", "currency", "hour") if self.shop and self.shop.table and self.shop.has(k)],
        )

    def questions(self) -> list[dict]:
        """Only the real forks. "Transactions by branch" follows from "accounts by branch"."""
        return [self._question(p) for p in self.model.paths if self._root(p) is p]

    def _root(self, p: PathChoice) -> PathChoice:
        """The shortest question whose answer also settles this one."""
        mine = [[r.id for r in x] for x in self.model.routes(p.table, p.to_table)]
        best = p
        for q in self.model.paths:
            theirs = [[r.id for r in x] for x in self.model.routes(q.table, q.to_table)]
            if len(q.route) < len(best.route) and all(any(_within(t, m) for t in theirs) for m in mine):
                best = q
        return best

    def _question(self, p: PathChoice) -> dict:
        m, table, to_table = self.model, p.table, p.to_table
        a, b = m.table(table).noun, m.table(to_table).noun
        return dict(
            table=table, to_table=to_table, confirmed=p.confirmed,
            text=f"When you ask about {plural(a)} by {b}, which {b} do you mean?",
            choices=[dict(route=[x.id for x in r], text=describe_route(m, r).capitalize(),
                          suggested=[x.id for x in r] == p.route) for r in m.routes(table, to_table)])

    def choose_path(self, table: str, to_table: str, route: list[str]) -> None:
        valid = [[x.id for x in r] for r in self.model.routes(table, to_table)]
        if route not in valid:
            raise TallyError("That route doesn't exist in this model.")
        chosen = next(p for p in self.model.paths if (p.table, p.to_table) == (table, to_table))
        for p in self.model.paths:
            if p is chosen:
                p.route, p.confirmed = route, True
            elif self._root(p) is chosen:
                fits = [[x.id for x in r] for r in self.model.routes(p.table, p.to_table)
                        if _within(route, [x.id for x in r])]
                if len(fits) == 1:
                    p.route, p.confirmed = fits[0], True

    def schema(self, fact: str | None = None, shape: str = "star") -> dict:
        return schema.overview(self.con.cursor(), self.model, fact, shape, self.questions())

    def examples(self) -> list[str]:
        m, out = self.model, []
        if self.shop:
            s = self.shop
            asks = [("sales", "Sales this month against last month"), ("item", "Best selling products"),
                    ("customer", "Who hasn't ordered in 3 months"), ("staff", "Sales by staff"), ("weekday", "Busiest day of the week"),
                    ("sales", "Sales by month")] if s.table and s.has("sales") else []
            out = [q for need, q in asks if s.has(need)][:5] + (["Unpaid invoices"] if s.invoices else [])
            if out:
                return out
        facts = sorted((t for t in m.tables if t.kind == "fact"), key=lambda t: -t.rows)
        for t in facts[:2]:
            measure = next((x for x in m.measures if x.table == t.name and x.agg == "sum"), None)
            what = measure.label if measure else f"Number of {plural(t.noun)}"
            cat = next((d for d in m.dimensions if d.table == t.name and m.table(t.name).column(d.column).values), None)
            if cat:
                out.append(f"{what} by {cat.label.lower()}")
            if t.date:
                out.append(f"{what} by month")
        out.insert(2, f"Examples of {plural(facts[0].noun)}") if facts else None
        out = [q for q in out if rules_plan(m, q).status == "answer"]
        return out[:4]

    # -- asking -------------------------------------------------------------------
    def ask(self, question: str, today: date | None = None, previous: Query | None = None) -> dict:
        a = self._ask(question, today, previous)
        if a["status"] == "refuse" and self.shop and self.shop.missed and a["message"].startswith("I don't know what"):
            self._nearest(a, question, today or date.today())
        return a

    def _nearest(self, a: dict, question: str, today: date) -> None:
        """Offers the question without the words Tally doesn't know, when what is left still means something."""
        missed = list(self.shop.missed)
        said = " " + re.sub(r"[?!,;:]", " ", question) + " "
        for w in missed:
            said = re.sub(rf"(?i)\s(?:(?:for|on|in|from|of|with|to|the|by|at|my|our)\s)*{re.escape(w)}(?=\s)", " ", said)
        said = " ".join(said.split())
        words_ = " or ".join(repr(w) for w in missed[:3])
        try:
            r = shop.read(self.model, self.shop, self.con.cursor(), said, today) if len(said) > 5 and len(missed) == 1 else None
            near = self.report(r, said, today) if r else None
        except (Stop, TallyError, duckdb.Error):
            near = None
        if near and near["status"] == "answer":
            a["options"] = [said, *a["options"]][:4]
            a["message"] = (f"I don't know what {words_} means here, so I won't guess. "
                            f"Leaving it out changes the question to: {near['reading']}.")
        else:
            a["message"] = f"I don't know what {words_} means here, so I won't guess. These are questions I can answer:"

    def _ask(self, question: str, today: date | None = None, previous: Query | None = None) -> dict:
        if self.shop:
            self.shop.missed = []
            try:
                r = shop.read(self.model, self.shop, self.con.cursor(), question, today or date.today())
                if r:
                    return self.report(r, question, today)
            except Stop as s:
                return dict(question=question, status=s.plan.status, message=s.plan.message, options=s.plan.options,
                            planner=self.planner, follow_up=False)
            except TallyError as e:
                return dict(question=question, status="refuse", message=str(e), options=self.examples()[:3],
                            planner=self.planner, follow_up=False)
            except (duckdb.BinderException, duckdb.ParserException, duckdb.ConversionException, duckdb.InvalidInputException):
                # A question Tally put together wrongly. Nothing is the matter with the data, and nobody can fix it by reloading.
                return dict(question=question, status="refuse", options=self.examples()[:3], planner=self.planner, follow_up=False,
                            message="I understood that, but couldn't work it out with your data. That is a fault in Tally, "
                                    "not in your file. Try asking for less at once.")
        try:
            if self.planner == "rules":
                p = rules_plan(self.model, question, today)
            else:
                self.provider = self.provider or llm.PROVIDERS[self.planner]()
                p = llm.plan(self.model, question, today, self.provider, previous)
        except llm.Unavailable as e:
            p = rules_plan(self.model, question, today)
            if p.status != "answer":
                return dict(question=question, status="unavailable", message=str(e), options=[], planner=self.planner)
            p.assumptions = [*p.assumptions, f"Read without AI. {e}"]
        except TallyError as e:
            p = Plan("refuse", message=str(e))
        if p.status == "beyond":
            try:
                return self.beyond(question, today)
            except llm.Unavailable as e:
                return dict(question=question, status="unavailable", message=str(e), options=[], planner=self.planner)
            except TallyError as e:
                p = Plan("refuse", message=str(e))
        if p.status == "answer" and p.query and p.query.measures and re.search(r"\bhow much\b", question.lower()) and all(
                self.model.measure(m).agg in ("count", "count_distinct") for m in p.query.measures):
            p = Plan("refuse", message="You asked how much, and all I found was a number of records. "
                                       "That isn't an amount, so I won't pass it off as one.")
        if p.status == "answer":
            self._sales_are_money(question, p)
            try:
                self._same_sales(p)
            except TallyError as e:
                p = Plan("refuse", message=str(e))
        if p.status == "answer":
            try:
                p.query, notes = settle(self.con.cursor(), self.model, p.query)
                p.assumptions = [*p.assumptions, *notes]
            except Unsure as e:
                p = self._did_you_mean(question, e)
        options = p.options or (self.examples()[:3] if p.status == "refuse" else [])
        if p.status == "refuse" and not (self.shop and self.shop.table) and shop.choices(self.model, None) and re.search(
                r"\b(sales?|sell|sold|sellers?|takings?|earn|customers?|revenue|money|make|made|owes?|best|january|february|march|april|may|june|july|august|"
                r"september|october|november|december)\b", question.lower()):
            p.message, options = "I couldn't tell which columns hold your sales, so I can't answer that yet. Choose them under Your data: "\
                                 "the sales figure and the day are enough to start.", []
        if p.status == "refuse" and self.shop and self.shop.table and self.shop.missed and p.message.startswith("I couldn't find anything"):
            p.message = (f"I don't know what {' or '.join(repr(w) for w in self.shop.missed[:4])} means here, so I won't guess. "
                         "Try it without, or ask for sales, units, customers or refunds in a period.")
        base = dict(question=question, status=p.status, message=p.message, options=options, planner=p.planner,
                    follow_up=p.follow_up)
        choices = getattr(p, "choices", None)
        if choices:
            fork = next(x for x in self.model.paths
                        if (x.table, x.to_table) == (choices[0].table, choices[0].to_table))
            base["route_question"] = self._question(self._root(fork))
        return base if p.status != "answer" else base | self.answer(p.query, p.assumptions)

    def report(self, r: shop.Report, question: str | None = None, today: date | None = None) -> dict:
        """One of the built-in reports."""
        with self._cursor() as con:
            a = shop.run(con, self.model, self.shop or shop.Shop("", ""), r, today or date.today())
        base = dict(question=question or a.reading, message="", options=[], planner=self.planner, follow_up=False, query=None,
                    reading=a.reading, checks=a.checks, report=r.model_dump(mode="json"), kind="report")
        if not all(c["passed"] for c in a.checks):
            return base | dict(status="withheld", message="Two ways of working this out disagree, so I'm not showing a number.")
        return base | dict(status="answer", sql=a.sql, lines=[dict(text=x, kind="") for x in a.sql.split("\n")],
                           columns=a.columns, rows=[[plain(v) for v in x] for x in a.rows], assumptions=a.notes,
                           total=a.total, truncated=a.total > len(a.rows) and not r.limit)

    def home(self, today: date | None = None) -> list[dict]:
        """The cards on the first page. One that can't be worked out is left out, not the whole page."""
        today, out = today or date.today(), []
        if not self.shop:
            return out
        with self._cursor() as con:
            cards = shop.overview(con, self.model, self.shop, today)
        for size, title, r in cards:
            try:
                out.append(dict(size=size, title=title, answer=self.report(r, title, today)))
            except TallyError:
                continue
        return out

    def _sales_are_money(self, question: str, p: Plan) -> None:
        """In a table called 'sales', "sales by region" means money, not the number of rows."""
        s = self.shop
        if not (s and s.table and s.parts.get("money") and s.parts["money"].table == s.table and p.query):
            return
        money, count = f"{s.table}.{s.parts['money'].column}.sum", f"{s.table}.count"
        if p.query.records == s.table and p.planner == "rules" and not p.query.sort and not p.query.limit and re.search(
                r"\b(sales|revenue|takings|turnover)\b", question.lower()) and not re.search(
                r"\b(list|show|which|examples?|records?|rows?|entries|details|display)\b", question.lower()):
            p.query = p.query.model_copy(update=dict(records=None, measures=[count]))
        if p.query.measures == [count] and p.planner == "rules" and re.search(r"\b(sales|revenue|takings|turnover)\b", question.lower()) and (
                not re.search(r"\b(how many|number of|count)\b", question.lower())):
            p.query.measures = [money]
            for x in ([p.query.sort] if p.query.sort else []):
                x.by = money if x.by == count else x.by
            p.assumptions = [*p.assumptions, f"'Sales' means the total of {s.parts['money'].column.replace('_', ' ')}."]

    def _same_sales(self, p: Plan) -> None:
        """A cancelled order is no sale in Tally's reports, so it can't be one here either."""
        s, q = self.shop, p.query
        if not (s and s.table and q) or q.records or not any(self.model.measure(m).table == s.table for m in q.measures):
            return
        used = {self.model.measure(m).column for m in q.measures}
        money = s.parts.get("money")
        if money and money.column in used and (s.per_order or s.back_positive or "refund" in s.parts or s.currencies):
            raise TallyError("I can't work that out in one step from this data without counting something wrongly. "
                             "Try one thing at a time, such as sales by month, or by product.")
        for column, pattern, minus in shop._dropped(s):
            c = self.model.table(s.table).column(column)
            d = next((d for d in self.model.dimensions if (d.table, d.column) == (s.table, column)), None)
            if any(f.dimension == (d and d.name) for f in q.filters):
                continue  # "how many cancelled orders" is about them
            every = self.con.cursor().execute(f'SELECT DISTINCT "{column}" FROM "{s.table}" WHERE "{column}" IS NOT NULL LIMIT 1000').fetchall()
            found = [v for v, in every if re.fullmatch(pattern, str(v).strip().lower())]
            if not found:
                continue
            if minus or not d or c.kind.value not in ("text", "boolean"):
                raise TallyError("I can't work that out without counting lines that aren't sales. Try one thing at a time, such as sales by month.")
            q.filters = [*q.filters, Filter(dimension=d.name, op="not_in", values=found)]
            p.assumptions = [*p.assumptions, "Lines that aren't a finished sale are left out: " + ", ".join(f"'{v}'" for v in found[:6]) + "."]

    def beyond(self, question: str, today: date | None = None) -> dict:
        """A question Tally's own format can't hold: the AI writes SQL, Wren and the join check vet it."""
        if self._wren is None or self._wren.model is not self.model:
            self._wren = Wren(self.model)
        r = self._wren.answer(self.con, question, self.provider, today, MAX_ROWS)
        base = dict(question=question, status=r.status, message=r.message, planner=self.planner, follow_up=False,
                    options=r.options or (self.examples()[:3] if r.status == "refuse" else []))
        return base if r.status != "answer" else base | explain.written(r, self._wren_checks(r), MAX_ROWS, plain)

    @staticmethod
    def _wren_checks(r: Result) -> list[dict]:
        joins = ("It uses no joins, so nothing can be repeated." if not r.joins else
                 f"Tally followed {'the join' if r.joins == 1 else f'all {r.joins} joins'} "
                 "and found no record that is added up more than once.")
        return [dict(name="Only reads, and only this data", passed=True, detail=(
                    "Wren matched every table and column to your model, and accepts nothing that could change data.")),
                dict(name="No double counting found", passed=True, detail=joins)]

    @staticmethod
    def _did_you_mean(question: str, e: Unsure) -> Plan:
        at = question.casefold().find(e.value.casefold())
        near = [question[:at] + x + question[at + len(e.value):] for x in e.near] if at >= 0 else []
        text = f"There is no {e.label} called '{e.value}' in this data."
        if not near:
            return Plan("refuse", message=text)
        return Plan("clarify", message=text + " Did you mean one of these?", options=near)

    def change(self, q: Query) -> dict:
        """The same question with one part changed on the page."""
        said = explain.reading(explain.pieces(self.model, q))[:-1]
        base = dict(question=said, message="", options=[], planner=self.planner)
        try:
            return base | self.answer(q)
        except NeedsChoice as e:
            fork = next(x for x in self.model.paths
                        if (x.table, x.to_table) == (e.choices[0].table, e.choices[0].to_table))
            return base | dict(status="clarify", message=str(e), route_question=self._question(self._root(fork)))

    def _regroup(self, q: Query) -> list[dict]:
        """Every other way to split these figures that can't double count."""
        if q.records or len(q.group_by) > 1:
            return []
        ways = [(GroupBy(dimension="date", grain=g), g) for g in ("month", "quarter", "year")]
        ways += [(GroupBy(dimension=d.name), d.label.lower()) for d in self.model.dimensions
                 if self.model.table(d.table).column(d.column).kind.value in ("text", "boolean")]
        out = []
        for g, label in ways:
            try:
                compile_query(self.model, q.plain(group_by=[g]))
            except TallyError:
                continue
            out.append(dict(label=label, group=g.model_dump()))
        return out

    def answer(self, q: Query, assumptions: list[str] = ()) -> dict:
        with self._cursor() as con:
            return self._answer(con, q, assumptions)

    def _answer(self, con, q: Query, assumptions: list[str] = ()) -> dict:
        c = compile_query(self.model, q)
        matched = None
        if q.records:
            checks, matched = prove_records(con, self.model, q)
        else:
            checks = prove(con, self.model, q)
        parts = explain.pieces(self.model, q)
        out = dict(query=q.model_dump(), sql=c.sql, pieces=parts, steps=explain.steps(self.model, q, c),
                   lines=explain.lines(c, bool(q.having)), matched=matched,
                   regroup=self._regroup(q), checks=[x.dict() for x in checks],
                   reading=explain.reading(parts), assumptions=[*assumptions, *c.assumptions],
                   sources=[dict(table=t, target=g, via=[r.evidence for r in route])
                            for t in c.tables[:1] for g, route in c.routes])
        if not all(x.passed for x in checks):
            return out | dict(status="withheld", message=(
                "Two ways of calculating this disagree, so I'm not showing a number. "
                "The data has probably changed since the model was built. Reconnect to rebuild it."))
        rows = con.execute(c.sql).fetchmany(MAX_ROWS + 1)
        out.update(
            status="answer", columns=[vars(x) for x in c.columns],
            rows=[[plain(v) for v in r] for r in rows[:MAX_ROWS]], truncated=len(rows) > MAX_ROWS,
            unknown=self._unknown(c, rows), trap=None if q.records else self._trap(con, q))
        if q.records and q.sort and q.limit and len(rows) == q.limit < matched:
            out["assumptions"] += self._tied(con, q, c)
        return out

    def _tied(self, con, q: Query, c) -> list[str]:
        """ "The highest fee" may belong to several records. Say so when some of them were cut off."""
        at = next((i for i, x in enumerate(c.columns) if x.label.lower() == c.sorted_by[0]), None)
        if at is None:
            return []
        more = compile_query(self.model, q.model_copy(update=dict(limit=min(10000, q.limit + 1000))))
        values = [r[at] for r in con.execute(more.sql).fetchall()]
        last = values[q.limit - 1]
        if last is None or len(values) == q.limit or values[q.limit] != last:
            return []
        many = f"{values.count(last):,}" + ("+" if values[-1] == last and len(values) < self._count(con, q) else "")
        shown = "This is one of them" if q.limit == 1 else "Not all of them are shown"
        return [f"{many} {plural(self.model.table(q.records).noun)} share the {c.sorted_by[0]} {plain(last)}. {shown}."]

    def _count(self, con, q: Query) -> int:
        return prove_records(con, self.model, q)[1]

    def _unknown(self, c, rows) -> str | None:
        first = next((i for i, x in enumerate(c.columns) if x.role == "group"), None)
        if first is None or not any(r[first] is None for r in rows):
            return None
        return f"'Unknown' holds records with no {c.columns[first].label.lower()} in the data."

    def _trap(self, con, q: Query) -> dict | None:
        """What a plain join would have claimed, when that differs."""
        whole = q.plain(group_by=[])
        sql = naive_sql(self.model, whole)
        if not sql:
            return None
        right = con.execute(compile_query(self.model, whole).sql).fetchone()
        wrong = con.execute(sql).fetchone()
        items = [dict(label=self.model.measure(n).label, right=plain(a), wrong=plain(b))
                 for n, a, b in zip(q.measures, right, wrong) if not same(a, b)]
        return dict(items=items, sql=sql) if items else None

    def rows_behind(self, q: Query, measure: str, group: list | None) -> dict:
        con = self.con.cursor()
        cur = con.execute(compile_detail(self.model, q, measure, group))
        names = [d[0] for d in cur.description]
        return dict(table=self.model.measure(measure).table, columns=names,
                    rows=[[plain(v) for v in r] for r in cur.fetchall()], limit=100)
