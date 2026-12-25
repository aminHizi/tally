"""English to Query without any AI model.

The rule that keeps it honest: every meaningful word must be accounted for. If the
question says "profit" and nothing in the model means profit, the answer is "I don't
know what profit is", not a guess that quietly ignores the word.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from .compiler import compile_query
from .model import (
    Filter,
    GroupBy,
    Having,
    Link,
    Misshapen,
    NeedsChoice,
    Query,
    SemanticModel,
    Sort,
    TallyError,
    UnknownName,
)
from .modeler import human, plural, singular, words
from .spelling import closest


@dataclass
class Plan:
    status: Literal["answer", "clarify", "refuse", "beyond"]  # beyond: needs SQL this format can't express
    query: Query | None = None
    message: str = ""
    options: list[str] = field(default_factory=list)  # rephrasings the user can click
    assumptions: list[str] = field(default_factory=list)
    planner: str = "rules"
    again: bool = False  # refused for its form, so another try may work
    follow_up: bool = False


class Stop(Exception):
    def __init__(self, status, message, options=()):
        super().__init__(message)
        self.plan = Plan(status, message=message, options=list(options))


AGG = {
    "sum": ["total", "sum", "how much", "overall", "combined"],
    "avg": ["average", "mean", "avg", "typical"],
    "max": ["largest", "highest", "biggest", "maximum", "max"],
    "min": ["smallest", "lowest", "minimum", "min"],
    "count": ["how many", "number of", "count of", "count"],
}
SYNONYMS = {  # everyday words for common column and table words
    "client": "customer", "customer": "client", "charge": "fee", "value": "amount",
    "volume": "amount", "town": "city", "category": "type", "kind": "type", "area": "region",
    "purchase": "order", "payment": "transaction",
}
FILLER = set("""a an the of in on at for to from by per each every and or with is are was were be been do does did
 we our us i you me my give show list what which who whom how much many there have has had that this these those
 their its it as all any please tell find get make made split break down breakdown broken compare between during
 within across over having time than using collected collect total number display see want know would like can could
 according versus vs through being only just also hey hi hello thanks thank pls kindly made only """.split())
BLOCKED = [
    (r"\b(why|explain|reason .* (dropped|fell|rose|increased|decreased)|cause|because)\b",
     "I can show what happened, but not why. Try asking for the figure by month or by category."),
    (r"^\W*(?:please |can you |could you |i want (?:you )?to |go and )*"
     r"(delete|update|insert|drop|remove|change|modify|set|create|erase|truncate|alter)\b(?! ?-?(?:in|off)\b)"
     r"|\b(delete|truncate|erase|drop table|alter table|insert into)\b",
     "I can only read data, never change it."),
    (r"\b(predict|forecast|projection|will|tomorrow|next (year|month|week|quarter)|expected)\b",
     "I report what is in the data. I don't predict the future."),
]
ASKING = set("""month months monthly year years yearly quarter quarters quarterly week weekly daily today trend growth
 percent percentage proportion share example
 examples sample samples record records rows latest newest oldest recent earliest largest
 biggest highest lowest smallest first second third fourth last previous above below under between since after before until
 least most without
 except excluding never more less than bottom common frequent different distinct unique separate""".split())
SUBJECTIVE = {"best", "worst", "good", "bad", "important", "valuable", "loyal", "performing", "popular", "risky"}
MONTHS = {m: i + 1 for i, m in enumerate(
    "january february march april may june july august september october november december".split())}
MONTHS |= {k[:3]: v for k, v in list(MONTHS.items())}
NUMBER = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "twenty": 20}
ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "last": 4}


@dataclass
class Mention:
    start: int
    end: int
    kind: str  # "table", "column", "value"
    refs: list  # candidates
    other: dict = field(default_factory=dict)  # what else the same words could mean


class Reader:
    def __init__(self, model: SemanticModel, question: str, today: date):
        self.m, self.today = model, today
        self.text = " " + re.sub(r"[^\w\s.\-/%']", " ", question.lower()).strip() + " "
        self.text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", self.text)
        self.tokens = self.text.split()
        self.used = [False] * len(self.tokens)
        self.assumptions: list[str] = []
        self.filters: list[Filter] = []
        self.dated_at = -1  # where in the question the period was named

    # -- small matching helpers -------------------------------------------------
    def take(self, pattern: str) -> re.Match | None:
        """Match a regex on unused tokens and mark what it covered as understood."""
        joined, starts, pos = "", [], 0
        for i, t in enumerate(self.tokens):
            t = t if not self.used[i] else "\0"
            starts.append(pos)
            joined += t + " "
            pos += len(t) + 1
        hit = re.search(r"(?<!\S)(?:" + pattern + r")(?!\S)", joined)
        if hit:
            for i, s in enumerate(starts):
                if hit.start() <= s < hit.end():
                    self.used[i] = True
            self.at = next(i for i, s in enumerate(starts) if s >= hit.start())
        return hit

    @staticmethod
    def forms(phrase: str) -> set[tuple[str, ...]]:
        ws = [singular(w) for w in words(phrase)]
        out = {tuple(ws)}
        for i, w in enumerate(ws):
            if w in SYNONYMS:
                out.add(tuple(ws[:i] + [SYNONYMS[w]] + ws[i + 1:]))
        return out

    def lexicon(self) -> dict[tuple[str, ...], dict[str, list]]:
        lexicon: dict[tuple[str, ...], dict[str, list]] = {}

        def add(phrase, kind, ref):
            for f in self.forms(phrase):
                slot = lexicon.setdefault(f, {}).setdefault(kind, [])
                if f and ref not in slot:
                    slot.append(ref)

        for t in self.m.tables:
            for p in (t.noun, *t.synonyms):
                add(p, "table", t.name)
            for c in t.columns:
                if c.role == "key":
                    continue
                ref = (t.name, c.name)
                what = human(c.name)
                if c.role == "reference":
                    continue
                add(what, "column", ref)
                ws = [w for w in words(what)]
                generic = {"name", "label", "title", "on", "at"}
                core = [w for w in ws if w not in generic]
                if core and core != ws:
                    add(" ".join(core), "column", ref)
                if len(core) > 1 and c.role in ("measure", "attribute"):
                    add(core[-1], "column", ref)
                add(f"{t.noun} {what}", "column", ref)
                for v in c.values:
                    add(v, "value", (*ref, v))
        for d in [*self.m.dimensions]:
            for p in d.synonyms:
                add(p, "column", (d.table, d.column))
        return lexicon

    def mentions(self) -> list[Mention]:
        lexicon = self.lexicon()
        longest = max(map(len, lexicon))
        toks = [tuple(singular(w) for w in words(t)) or (t,) for t in self.tokens]
        out, i = [], 0
        while i < len(toks):
            for n in range(min(longest, len(toks) - i), 0, -1):
                if any(self.used[i:i + n]):
                    continue
                hit = lexicon.get(tuple(w for t in toks[i:i + n] for w in t))
                if hit:
                    kind = next(k for k in ("value", "table", "column") if k in hit)
                    # "status open": a value; "loan purpose": a column; "loan": a table.
                    if len(hit) > 1 and "column" in hit and n > 1:
                        kind = "column"
                    m = Mention(i, i + n, kind, hit[kind], {k: v for k, v in hit.items() if k != kind})
                    out.append(m)
                    for j in range(i, i + n):
                        self.used[j] = True
                    i += n
                    break
            else:
                i += 1
        return out

    # -- dates ------------------------------------------------------------------
    def dates(self) -> str | None:
        """Consume time words. Returns a grain if the answer should be split over time."""
        grain = None
        units = {"daily": "day", "weekly": "week", "monthly": "month", "quarterly": "quarter",
                 "yearly": "year", "annual": "year", "annually": "year"}
        if h := self.take("|".join(units)):
            grain = units[h.group(0)]
        elif h := self.take(r"(day|week|month|quarter|year) (?:by|over) \1"):
            grain = h.group(1)
        elif h := self.take(r"(?:by|per|each|every|for each) (day|week|month|quarter|year)"):
            grain = h.group(1)
        elif self.take(r"over time|trend|evolution"):
            grain = "month"
            self.assumptions.append("'Over time' is shown by month.")
        names = "|".join(sorted(MONTHS, key=len, reverse=True))
        year = r"((?:19|20)\d\d)"
        lead = r"(?:(?:in|for|during|of) )?(?:the )?"

        def span(a: date, b: date):
            self.dated_at = self.at
            self.filters += [Filter(dimension="date", op="gte", values=[a.isoformat()]),
                             Filter(dimension="date", op="lt", values=[b.isoformat()])]

        def quarter(y, n):
            a = date(y, 3 * n - 2, 1)
            span(a, date(y + (n == 4), (3 * n) % 12 + 1, 1))

        iso = r"(\d{4}-\d\d-\d\d)"
        try:
            if h := self.take(rf"(?:between|from) {iso} (?:and|to|until) {iso}"):
                span(date.fromisoformat(h[1]), date.fromisoformat(h[2]) + timedelta(days=1))
            elif h := self.take(rf"(?:between|from) {year} (?:and|to|until) {year}"):
                span(date(int(h[1]), 1, 1), date(int(h[2]) + 1, 1, 1))
            elif h := self.take(rf"(since|from|after|before|until) {iso}"):
                self._edge(h[1], date.fromisoformat(h[2]), date.fromisoformat(h[2]) + timedelta(days=1))
            elif h := self.take(rf"{lead}q([1-4]) (?:of )?{year}"):
                quarter(int(h[2]), int(h[1]))
            elif h := self.take(rf"{lead}({'|'.join(ORDINAL)}) quarter (?:of |in )?{year}"):
                quarter(int(h[2]), ORDINAL[h[1]])
            elif h := self.take(rf"{lead}({names}) (?:of )?{year}"):
                y, mo = int(h[2]), MONTHS[h[1]]
                span(date(y, mo, 1), date(y + (mo == 12), mo % 12 + 1, 1))
            elif h := self.take(rf"(since|after|before|until) {year}"):
                self._edge(h[1], date(int(h[2]), 1, 1), date(int(h[2]) + 1, 1, 1))
            elif h := self.take(rf"{lead}(?:year )?{year}"):
                span(date(int(h[1]), 1, 1), date(int(h[1]) + 1, 1, 1))
            elif h := self.take(rf"{lead}(last|this|previous) (month|quarter|year)"):
                a, b = self._relative(h[1], h[2])
                span(a, b)
                self.assumptions.append(f"'{h[1]} {h[2]}' means {a:%d %b %Y} to {b - timedelta(days=1):%d %b %Y}.")
        except ValueError:
            raise Stop("clarify", "One of those dates doesn't exist. Which period do you mean?") from None
        return grain

    def _edge(self, word, first, after):
        op, d = {"since": ("gte", first), "from": ("gte", first), "after": ("gte", after),
                 "before": ("lt", first), "until": ("lt", after)}[word]
        self.dated_at = self.at
        self.filters.append(Filter(dimension="date", op=op, values=[d.isoformat()]))

    def _relative(self, which, unit):
        t = self.today
        size = {"month": 1, "quarter": 3, "year": 12}[unit]
        index = (t.year * 12 + t.month - 1) // size * size - (0 if which == "this" else size)
        end = index + size
        return date(index // 12, index % 12 + 1, 1), date(end // 12, end % 12 + 1, 1)


def plan(model: SemanticModel, question: str, today: date | None = None) -> Plan:
    try:
        return _plan(model, question, today or date.today())
    except Stop as s:
        return s.plan


EVERYDAY = {"sale", "sales", "order", "orders", "money", "cash", "card", "taxes", "total", "totals", "invoice", "invoices", "refund", "refunds",
            "price", "prices", "stock", "staff"}


def _respell(r: Reader) -> list[str]:
    """Puts right a word that is one or two slips from a word this data uses. Says so every time."""
    data = {w for phrase in r.lexicon() for w in phrase if w.isalpha()}
    counting = {w for ps in AGG.values() for p in ps for w in p.split()}
    known = data | {plural(w) for w in data} | FILLER | SUBJECTIVE | set(MONTHS) | ASKING | counting | EVERYDAY
    notes = []
    for i, t in enumerate(r.tokens):
        if len(t) < 4 or not t.isalpha() or t in known or singular(t) in known:
            continue
        if any(re.search(p, t) for p, _ in BLOCKED):
            continue
        # Four letters are too few to tell a slip from another word, except in "totl" or "cout".
        near = [w for w in closest(t, sorted(known if len(t) > 4 else counting)) if w[0] == t[0]]
        if len({singular(w) for w in near}) == 1:
            notes.append(f"'{t}' was read as '{near[0]}'.")
            r.tokens[i] = near[0]
    r.text = f" {' '.join(r.tokens)} "
    return notes


def _records(model, r: Reader, mentions, wanted, order, count, compare, negatives, links, by=None):
    """ "Examples of transactions", "latest 10 orders", "list customers with no loan"."""
    linked = {x.table for x in links}
    tables = [m for m in mentions if m.kind == "table" and m.refs[0] not in linked]
    if len(tables) != 1:
        return None
    t = model.table(tables[0].refs[0])
    columns = [m for m in mentions if m.kind == "column"]
    shown = []
    for m in columns:
        own = [x for x in m.refs if x[0] == t.name]
        if not own:
            return None
        shown.append(own[0])
    if not wanted and columns and not compare and not by:
        return None
    filters = list(r.filters)
    for at, op, number in compare:
        numeric = [m for m, x in zip(columns, shown) if t.column(x[1]).kind.value == "number"]
        near = _beside(numeric, at)
        money = [x for m, x in zip(columns, shown) if m is near]
        money = money or [(t.name, c.name) for c in t.columns if c.role == "measure"]
        if len(money) != 1:
            raise Stop("clarify", f"What should be compared with {number:g}?",
                       [f"{plural(t.noun).capitalize()} with {human(c)} over {number:g}" for _, c in money][:4])
        filters.append(Filter(dimension=".".join(money[0]), op=op, values=[number]))
    filters += _value_filters(model, [m for m in mentions if m.kind == "value"], negatives, [t.name], {t.name})
    shown = [x for x in shown if ".".join(x) not in {f.dimension for f in filters}]
    sort = by
    if by:
        pass
    elif order in ("latest", "oldest"):
        if not t.date:
            raise Stop("refuse", f"A {t.noun} has no date, so I can't tell which is {order}.")
        sort = Sort(by="date", descending=order == "latest")
    elif order:
        size = next((c.name for c in t.columns if c.role == "measure"), None)
        if not size:
            raise Stop("refuse", f"A {t.noun} has no amount, so I can't tell which is {order}.")
        sort = Sort(by=f"{t.name}.{size}", descending=order == "largest")
        r.assumptions.append(f"'{order.capitalize()}' means by {human(size)}.")
    few = 10 if wanted == "example" or (sort and wanted != "sorted") else None
    if few and _one(r, tables[0]):
        few = 1  # "the latest loan", "an example of a loan"
    names = [".".join(x) for x in shown]
    if names and t.label:
        names.insert(0, f"{t.name}.{t.label}")
    return Query(records=t.name, columns=list(dict.fromkeys(names)), filters=filters, links=links, sort=sort,
                 limit=count or few)


def _one(r: Reader, m: Mention) -> bool:
    """ "The loan", not "the loans"."""
    word = r.tokens[m.end - 1]
    return singular(word) == word


def _beside(columns, at: int):
    """The column a limit is about: "fee over 3 and amount below 100" is fee, then amount."""
    before = [m for m in columns if m.start < at]
    after = [m for m in columns if at < m.start < at + 4]
    return before[-1] if before else after[0] if after else None


def _extreme(model, r: Reader, mentions, at: int):
    """What "highest" is about: (table, column) for "the transaction with the highest fee".

    None when it asks for the figure itself, as in "the highest transaction fee"."""
    tabs = [m for m in mentions if m.kind == "table"]
    cols = [m for m in mentions if _is_measure(model, m)]
    if len(cols) > 1 or len(tabs) != 1:
        return None
    t = tabs[0]
    if not cols:
        return (t, None) if t.start in (at + 1, at + 2) or t.end <= at else None
    c = cols[0]
    if t.end <= at and t.end != c.start or t.start == c.end:
        return t, c
    return None


def _links(model, r: Reader, mentions, negatives, compare) -> tuple[list[Link], list]:
    """ "Customers without a loan", "accounts that have a card"."""
    tabs = [m for m in mentions if m.kind == "table"]
    if len(tabs) != 2:
        return [], []
    who, what = sorted(tabs, key=lambda m: m.start)
    gap = r.tokens[who.end:what.start]
    a, b = who.refs[0], what.refs[0]
    absent = any(who.end <= n < what.start for n in negatives)
    if any(who.start < at < what.start for at, _, _ in compare):
        return [], []  # "with more than 3 accounts" is a limit, not a yes or no
    if "and" in gap or not (absent or set(gap) & {"have", "has", "had", "having", "with", "own", "made"}):
        return [], []
    if model.routes(a, b):
        return [], []  # each account has one customer, so nothing is being tested
    if not model.routes(b, a):
        raise Stop("refuse", f"Nothing in the data links each {_noun(model, b)} to one {_noun(model, a)}.")
    if absent:
        negatives[:] = [n for n in negatives if not who.end <= n < what.start]
    # "accounts with no transactions in December": the month is about the transactions.
    dates = r.filters if r.dated_at > what.start else []
    if dates:
        r.filters = []
    return [Link(owner=a, table=b, present=not absent, filters=dates)], [what]


def _plan(model: SemanticModel, question: str, today: date) -> Plan:
    if not question.strip():
        raise Stop("clarify", "What would you like to know?")
    r = Reader(model, question, today)
    r.assumptions += _respell(r)
    for pattern, message in BLOCKED:
        if re.search(pattern, r.text):
            raise Stop("refuse", message)
    vague = [t for t in r.tokens if t in SUBJECTIVE]
    grown = r.take(r"(?:(?:percent|percentage) )?growth(?: rate)?")
    grain = r.dates()
    if grown and not grain:
        grain = "month"
        r.assumptions.append("Growth is shown from month to month.")

    peak = r.take(r"(?:which|what) (day|week|month|quarter|year)(?= (?:had|has|have|saw|with|was|is|got|did)\b)")
    if peak and not grain:
        grain = peak[1]
    limit, descending = None, True
    sorting = r.take(r"(?:sorted|ordered|ranked|arranged|sort|order) by")
    sorted_at = r.at if sorting else -1
    if h := r.take(r"(?:from )?(?:the )?(highest|largest|biggest|lowest|smallest) first|descending|ascending"):
        descending = h[0] != "ascending" and h[1] not in ("lowest", "smallest")
    n = r"(\d+|" + "|".join(NUMBER) + ")"
    in_percent = r.take(r"(?:in|as)(?: a)? (?:percent|percentage|%)")
    whole = r.take(r"(?:what )?(?:percent|percentage|proportion|share|%)(?: of)?(?: the| our)?")
    whole = whole or (in_percent and not grown)
    order, count = None, None
    ages = dict.fromkeys(("latest", "newest", "most recent", "recent", "last"), "latest")
    ages |= {"oldest": "oldest", "earliest": "oldest"}
    if h := r.take(rf"(?:the )?(?:{n} )?({'|'.join(ages)})(?: {n})?"):
        order = ages[h[2]]
        count = _int(h[1] or h[3])
    wanted = None
    if h := r.take(rf"(?:an? )?(?:few )?(?:{n} )?(?:examples?|samples?)(?: of)?(?: {n})?"):
        wanted, count = "example", count or _int(h[1] or h[2])
    elif r.take(r"(?:the )?(?:raw )?(?:records?|rows?|entries|details)(?: of)?"):
        wanted = "list"
    elif re.match(r" (?:please )?(?:list|show|display|see) ", r.text):
        wanted = "list"
        r.take("names?")  # a list always starts with it
    if h := r.take(rf"(?:the )?(top|bottom|first|largest|highest|lowest|smallest|biggest) {n}"):
        limit = int(h[2]) if h[2].isdigit() else NUMBER[h[2]]
        descending = h[1] not in ("bottom", "lowest", "smallest")
    ranking = limit is not None

    compare = []
    ops = {"over": "gt", "above": "gt", "more than": "gt", "greater than": "gt", "bigger than": "gt",
           "larger than": "gt", "higher than": "gt", "exceeding": "gt", "smaller than": "lt", "lower than": "lt",
           "under": "lt", "below": "lt", "less than": "lt", "at least": "gte", "at most": "lte"}
    if h := r.take(r"between (-?\d[\d.]*) and (-?\d[\d.]*)"):
        compare += [(r.at, "gte", float(h[1])), (r.at, "lte", float(h[2]))]
    while h := r.take(rf"({'|'.join(ops)}) (-?\d[\d.]*)"):
        compare.append((r.at, ops[h[1]], float(h[2])))
    if not order and (h := r.take(rf"(?:the )?{n} (largest|biggest|highest|smallest|lowest)")):
        ranking, limit, descending = True, _int(h[1]), h[2] not in ("smallest", "lowest")
    asked_how_many = bool(re.search(r"\b(how many|how much|number of|count|total|average)\b", r.text))
    lead_n = r.take(rf"(which|what|the|who are the) {n}")
    if lead_n:
        limit = int(lead_n[2]) if lead_n[2].isdigit() else NUMBER[lead_n[2]]
        ranking = True

    aggs: list[tuple[int, str]] = []
    for agg, phrases in AGG.items():
        for p in phrases:
            while r.take(p):
                aggs.append((r.at, agg))
    aggs.sort()
    superlative = {i for i, t in enumerate(r.tokens) if t in ("highest", "largest", "biggest", "lowest", "smallest")}
    r.take("different|distinct|unique|separate")  # counts here never repeat a record anyway
    most = r.take(r"(?:the )?most common|(?:the )?most frequent|(?:the )?most")
    least = None if most else r.take(r"(?:the )?least common|(?:the )?least|(?:the )?fewest")
    most_at = r.at if most or least else -1
    if most or least:
        ranking, limit, descending = True, limit or 1, bool(most)
    negatives = []
    while r.take(r"not|no|never|don't|doesn't|didn't|except|excluding|without|other than|apart from"):
        negatives.append(r.at)

    mentions = r.mentions()
    for i, t in enumerate(r.tokens):
        # "5 transactions with the highest fee", "one frozen account"
        after = next((m for m in mentions if m.start >= i), None)
        if not r.used[i] and (t.isdigit() or t in NUMBER) and after and after.start == i + 1 and (
                after.kind != "column") and count is None:
            count, r.used[i] = _int(t), True
    left = [t for i, t in enumerate(r.tokens)
            if not r.used[i] and t not in FILLER and singular(t) not in FILLER and t not in SUBJECTIVE]
    if left:
        about = next((model.table(m.refs[0]) for m in mentions if m.kind == "table"), None)
        raise Stop("refuse", f"I couldn't find anything in this data that means "
                             f"{' or '.join(repr(w) for w in left)}, so I won't guess.",
                   [f"Number of {plural(about.noun)}", f"Examples of {plural(about.noun)}"] if about else [])

    # Which words introduce a grouping? "by", "per", "each", "which X", "top 5 X"
    def grouped(m: Mention) -> bool:
        before = " ".join(r.tokens[max(0, m.start - 3):m.start])
        return bool(re.search(r"(?:^| )(by|per|each|every|across)(?: the| each| every)?$", before))

    for m in mentions:
        # "by branch" means the branches, even if one channel is also called "Branch".
        if m.kind == "value" and grouped(m) and (m.other.get("table") or m.other.get("column")):
            m.kind = "table" if m.other.get("table") else "column"
            m.refs = m.other[m.kind]

    for m in mentions:
        # "branches with at least 22 accounts": the branches, even if one channel is called "Branch".
        owning = {"with", "having", "that", "have", "has"}
        if m.kind == "value" and m.other.get("table") and any(
                m.end < at and set(r.tokens[m.end:at]) <= owning | {"the", "had", "is"}
                for at in [*(x[0] for x in compare), *(x[0] for x in aggs), most_at]):
            m.kind, m.refs = "table", m.other["table"]

    # "branch with the most accounts" ranks by accounts; it doesn't ask which branches have one.
    limits = [*compare, *((at, "", 0) for at, _ in aggs), (most_at, "", 0)]
    links, spent = _links(model, r, mentions, negatives, limits)
    by = None
    subjects = [m for m in mentions if not _is_measure(model, m) and m.kind != "value"]
    if len(aggs) == 2 and aggs[0][1] in ("max", "min") and aggs[1][1] not in ("max", "min") and not ranking and (
            aggs[1][0] - aggs[0][0] <= 2 and subjects and subjects[0].start < aggs[0][0] and not grouped(subjects[0])):
        # "Which channel has the highest average fee": rank the channels by their average.
        ranking, descending = True, aggs[0][1] == "max"
        limit, count = count or (1 if _one(r, subjects[0]) else 10), None
        aggs = aggs[1:]
    _one_question(r, mentions, aggs)
    extremes = [a for a in aggs if a[1] in ("max", "min")]
    if len(extremes) == 1 and len(aggs) == 1 and not order and not grain and not whole and not ranking:
        found = _extreme(model, r, mentions, extremes[0][0])
        if found and not grouped(found[0]):
            t, c = found
            table, down = model.table(t.refs[0]), extremes[0][1] == "max"
            own = [x for x in c.refs if x[0] == table.name] if c else []
            if own:
                by, aggs = Sort(by=".".join(own[0]), descending=down), []
                mentions = [m for m in mentions if m is not c]
            elif c is None and table.kind == "fact":
                order, aggs = "largest" if down else "smallest", []
            elif c and any(model.routes(x[0], table.name) for x in c.refs):
                ranking, descending, limit = True, down, count or (1 if _one(r, t) else 10)
                count = None
    elif peak and extremes and not ranking:
        # "Which month had the highest fees": the total of each month, best one first.
        ranking, limit, descending = True, 1, extremes[0][1] == "max"
        aggs = [a for a in aggs if a not in extremes]
        r.assumptions.append("Compared by the total for each period.")
    if (sorting or ranking or wanted == "list") and not by and not aggs and not grain:
        # "Loans sorted by interest rate", "top 5 transactions by fee"
        tabs = [m for m in mentions if m.kind == "table"]
        cols = [m for m in mentions if _is_measure(model, m) and (sorting or grouped(m)) and m.start > sorted_at]
        own = [x for m in cols[:1] for x in m.refs if tabs and x[0] == tabs[0].refs[0]]
        if len(tabs) == 1 and own and not grouped(tabs[0]):
            by = Sort(by=".".join(own[0]), descending=descending)
            mentions = [m for m in mentions if m is not cols[0]]
            count, ranking, limit = limit or count, False, None
            if sorting or wanted == "list":
                wanted = "sorted"
                r.assumptions.append(f"{'Highest' if descending else 'Lowest'} first.")
    if sorting and not by:
        raise Stop("refuse", "I couldn't tell what to sort by. Name an amount, for example 'sorted by balance'.")
    listing = wanted or order or by or count or not (asked_how_many or most or least)
    if not (aggs or grain or grown or whole or vague or lead_n) and listing and not any(grouped(m) for m in mentions):
        if ranking and not order and not any(m.kind == "column" for m in mentions):
            only = [m for m in mentions if m.kind == "table"]
            if len(only) == 1 and model.table(only[0].refs[0]).kind == "fact":
                order, count, ranking = "largest" if descending else "smallest", limit, False
        limited = _having(r, [m for m in mentions if m.kind == "table"], [], compare)
        q = None if ranking or limited else _records(
            model, r, mentions, wanted, order, count, compare, negatives, links, by)
        if q:
            return check(model, Plan("answer", q, assumptions=r.assumptions))
    if by or (count and not order):
        raise Stop("refuse", "I couldn't fit every part of that into one list, so I won't show part of an answer.")
    if order:
        raise Stop("clarify", f"Which records should I sort by date to find the {order}?")
    mentions = [m for m in mentions if m not in spent]

    tables = [m for m in mentions if m.kind == "table"]
    columns = [m for m in mentions if m.kind == "column"]
    values = [m for m in mentions if m.kind == "value"]
    named = {t for m in tables for t in m.refs}

    groups: list[Mention] = [m for m in mentions if m.kind != "value" and grouped(m)]
    # "by channel and city" / "by customer segment"
    for a, b in zip(mentions, mentions[1:]):
        gap = r.tokens[a.end:b.start]
        if a in groups and b not in groups and b.kind != "value" and gap == ["and"] and b.start > a.start:
            if not _is_measure(model, b):
                groups.append(b)
        if a in groups and a.kind == "table" and b.kind == "column" and not gap:
            narrowed = [x for x in b.refs if x[0] in a.refs]
            if narrowed:
                b.refs = narrowed
                groups[groups.index(a)] = b
                mentions = [x for x in mentions if x is not a]

    # What follows "by" is sometimes the figure: "top 5 customers by transaction amount".
    groups = [g for g in groups if not _is_measure(model, g)]
    rest = [m for m in mentions if m not in groups and m.kind != "value"]
    if ranking and not groups and not peak:
        # The thing being ranked: "top 3 cities by balance", "which reason has the most disputes"
        subject = next((m for m in rest if not _is_measure(model, m)), None)
        if subject:
            groups.append(subject)
            rest.remove(subject)

    if vague:
        subject = next((model.table(m.refs[0]).noun for m in mentions if m.kind == "table"), "row")
        opts = [f"Top 5 {plural(subject)} by {_say(model, x)}" for x in _nearby_measures(model, subject)][:3]
        raise Stop("clarify", f"'{vague[0].capitalize()}' can be judged in several ways. By which figure?", opts)

    if ranking and groups:
        # "customers with the highest transaction amount" ranks totals, not single records.
        if any(at in superlative for at, _ in aggs):
            descending = descending and not any(r.tokens[at] in ("lowest", "smallest") for at, _ in aggs)
            aggs = [a for a in aggs if a[0] not in superlative]
            r.assumptions.append("Ranked by the total for each one, not by the largest single record.")
    having = _having(r, tables, columns, compare)
    if having:
        # "customers with more than 3 accounts": count the accounts, split by customer.
        who, what, limit_at = having
        compare.remove(limit_at)
        measures = [f"{what.refs[0]}.count"]
        groups, rest = [who], [m for m in rest if m not in (who, what)]
        having = [Having(measure=measures[0], op=limit_at[1], value=limit_at[2])]
    elif found := _having_total(model, r, tables, columns, compare, aggs, groups):
        # "customers with a balance over 50000": each customer's total, not single accounts.
        who, column, measure = found
        measures, groups = [measure], [who]
        having = [Having(measure=measure, op=op, value=number) for _, op, number in compare]
        rest, compare, columns = [], [], [m for m in columns if m is not column]
        r.assumptions.append("The limit is on the total for each one.")
    else:
        measures = _measures(model, r, rest, aggs, compare, named, groups, values, bool(ranking))
    facts = [model.measure(x).table for x in measures]
    _nothing_ignored(model, r, rest, measures, values, question)

    group_by, divide_by = [], None
    for g in groups:
        if g.kind == "table" and not model.table(g.refs[0]).label and "per" in r.tokens[max(0, g.start - 1):g.start]:
            divide_by = f"{g.refs[0]}.count"  # transactions have no name to split by, so it is an average
            continue
        ref = _pick_dimension(model, g, facts, named, question)
        if ref not in [x.dimension for x in group_by]:
            group_by.append(GroupBy(dimension=ref))
    if grain:
        group_by.insert(0, GroupBy(dimension="date", grain=grain))
    if peak and not ranking:
        raise Stop("clarify", f"Which {peak[1]} by what? For example 'which {peak[1]} had the highest total'.")
    if limit and not group_by:
        raise Stop("clarify", "Top of what? Tell me what to rank, for example customers or cities.")

    filters = list(r.filters)
    filters += _value_filters(model, values, negatives, facts, named)
    for at, op, number in compare:
        money = [m for m in columns if _is_measure(model, m)]
        near = [x for x in (_beside(money, at) or (money[-1] if money else None),) if x]
        if not near:
            raise Stop("clarify", f"What should be compared with {number:g}?")
        refs = _prefer(near[-1].refs, facts, named)
        filters.append(Filter(dimension=".".join(refs[0]), op=op, values=[number]))

    sort = Sort(by=measures[0], descending=descending) if ranking and group_by else None
    part = []
    if whole:
        dates = len(r.filters)
        filters, part = filters[:dates], filters[dates:]  # the condition picks the part, not the whole
        if not part and not group_by:
            raise Stop("clarify", "A percentage of what? Tell me which part, or what to split by.")
    q = Query(measures=measures, group_by=group_by, filters=filters, sort=sort, limit=limit if group_by else None,
              links=links, having=having or [], part=part, share=bool(whole and not part), change=bool(grown),
              divide_by=divide_by)
    return check(model, Plan("answer", q, assumptions=r.assumptions))


def check(model: SemanticModel, p: Plan) -> Plan:
    """A plan only counts once the compiler accepts it."""
    try:
        compile_query(model, p.query)
        return p
    except NeedsChoice as e:
        plan = Plan("clarify", message=str(e), planner=p.planner)
        plan.choices = e.choices
        plan.query = p.query
        return plan
    except TallyError as e:
        return Plan("refuse", message=str(e), planner=p.planner, again=isinstance(e, (UnknownName, Misshapen)))


def _is_measure(model, m: Mention) -> bool:
    return m.kind == "column" and any(model.table(t).column(c).role == "measure" for t, c in m.refs)


def _prefer(refs, facts, named):
    """Several tables have an 'amount' or a 'status'. Prefer one the question talks about."""
    for pool in (set(facts), set(named)):
        hit = [x for x in refs if x[0] in pool]
        if hit:
            return hit
    return refs


def _measures(model, r, rest, aggs, compare, named, groups, values, ranking) -> list[str]:
    out: list[str] = []
    compare_at = {at for at, _, _ in compare}
    cols = [m for m in rest if _is_measure(model, m)]
    # In "with an amount over 1000" the amount is a condition, not the figure asked for.
    if any(a == "count" for _, a in aggs):
        cols = [m for m in cols if not any(0 <= at - m.end <= 1 for at in compare_at)]
    tabs = [m for m in rest if m.kind == "table"]
    unused = list(aggs)

    def agg_before(m):
        prior = [a for a in unused if a[0] < m.start]
        if prior:
            unused.remove(prior[-1])
            return prior[-1][1]
        # "transaction fee largest by channel"
        after = [a for a in unused if m.end <= a[0] < m.end + 3 and a[1] in ("avg", "max", "min")]
        if after:
            unused.remove(after[0])
            return after[0][1]
        return None

    for m in sorted(cols + tabs, key=lambda x: x.start):
        if m in cols:
            refs = [x for x in m.refs if model.table(x[0]).column(x[1]).role == "measure"]
            near = {t for x in tabs for t in x.refs if abs(x.start - m.start) <= 4}
            narrowed = _prefer(refs, [], near) if near else _prefer(refs, [], named)
            if len(narrowed) > 1:
                opts = [f"Total {_noun(model, t)} {human(c)}" for t, c in narrowed]
                what = human(min((c for _, c in narrowed), key=len))
                raise Stop("clarify", f"Several things have {'an' if what[0] in 'aeiou' else 'a'} {what}. Which one?", opts)
            t, c = narrowed[0]
            agg = agg_before(m)
            if agg in (None, "count"):
                default = f"{t}.{c}.sum"
                agg = "sum" if any(x.name == default for x in model.measures) else "avg"
            name = f"{t}.{c}.{agg}"
            if not any(x.name == name for x in model.measures):
                raise Stop("refuse", f"Adding up {human(c)} figures doesn't give a meaningful total. "
                                     f"Try the average {human(c)}.")
        else:
            t = m.refs[0]
            # "transaction amount": the table word only describes the column beside it.
            describes = any(any(x[0] == t for x in c.refs) and 0 <= c.start - m.end <= 4 or
                            any(x[0] == t for x in c.refs) and 0 <= m.start - c.end <= 3
                            for c in cols)
            prior = [a for a in unused if a[0] < m.start and a[1] == "count" and m.start - a[0] <= 4]
            if describes and not prior:
                continue
            if cols and not prior:
                continue
            if prior:
                unused.remove(prior[-1])
            name = f"{t}.count"
        if name not in out:
            out.append(name)
    if len(cols) == 1 and len(out) == 1 and len(unused) == 1 and "and" in r.tokens[unused[0][0]:cols[0].start]:
        # "highest and lowest fee"
        other = f"{out[0].rsplit('.', 1)[0]}.{unused[0][1]}"
        if any(x.name == other for x in model.measures):
            out.insert(0, other)
            unused = []
    lost = [r.tokens[at] for at, a in unused if a in ("avg", "max", "min")]
    if out and lost:
        # Leaving the word out would answer a different question.
        raise Stop("clarify", f"I couldn't tell what '{lost[0]}' is about, so I won't leave it out. "
                              "Try naming the thing first, for example 'the loan with the highest amount'.")
    if not out:
        tables = {t for m in values for (t, *_ ) in m.refs} | {
            t for g in groups for t in ([x[0] for x in g.refs] if g.kind == "column" else [])}
        if len(tables) == 1 and (aggs or ranking):
            return [f"{tables.pop()}.count"]
        opts = [f"Number of {plural(_noun(model, t))}" for t in sorted(tables)][:4]
        raise Stop("clarify", "What should I count or add up?", opts)
    return out


def _one_question(r, mentions, aggs):
    """Stops for wordings that would otherwise be read as two separate figures."""
    extreme = [at for at, a in aggs if a in ("max", "min")]
    tables = [m for m in mentions if m.kind == "table"]
    joining = {"with", "has", "have", "had", "having"}
    tied = [at for at in extreme for t in tables if t.end < at and joining & set(r.tokens[t.end:at])]
    if tied and len(aggs) > 1:
        raise Stop("refuse", "That combines two conditions I can't check together, so I won't answer only part of it. "
                             "Try one at a time.")
    for at in extreme:
        after = next((m for m in mentions if m.start > at), None)
        if after and after.kind == "table" and after.start - at <= 2 and any(
                m.kind == "column" and m.end < at for m in mentions):
            raise Stop("clarify", f"The {r.tokens[at]} {' '.join(r.tokens[after.start:after.end])} by which figure?")


def _having_total(model, r, tables, columns, compare, aggs, groups):
    if len(tables) != 1 or len(columns) != 1 or not compare or aggs or groups:
        return None
    who, column = tables[0], columns[0]
    near = [x for x in column.refs if model.table(x[0]).column(x[1]).role == "measure" and x[0] != who.refs[0]
            and model.routes(x[0], who.refs[0])]
    if who.start > column.start or len(near) != 1 or any(x[0] == who.refs[0] for x in column.refs):
        return None
    measure = ".".join([*near[0], "sum"])
    return (who, column, measure) if any(m.name == measure for m in model.measures) else None


def _having(r, tables, columns, compare):
    """ "Customers with more than 3 accounts": a limit on a count, not on a column."""
    if len(tables) != 2 or columns:
        return None
    who, what = sorted(tables, key=lambda m: m.start)
    for x in compare:
        if who.start < x[0] < what.start and what.start - x[0] <= 3:
            return who, what, x
    return None


def _int(text: str | None) -> int | None:
    return None if text is None else int(text) if text.isdigit() else NUMBER[text]


def _nothing_ignored(model, r, rest, measures, values, question):
    """A word that was recognised but changed nothing would make the answer misleading."""
    used = [model.measure(x) for x in measures]
    facts = {m.table for m in used}
    filtered = {(t, c) for v in values for t, c, _ in v.refs}
    for m in rest:
        said = " ".join(r.tokens[m.start:m.end])
        if m.kind == "table":
            # "balance of customers" is fine: every balance belongs to one.
            if any(t in facts or any(model.routes(f, t) for f in facts) for t in m.refs):
                continue
            nouns = " and ".join(sorted({_noun(model, f) for f in facts}))
            raise Stop("refuse", f"I can't limit {nouns} figures to '{said}', "
                                 "because the data doesn't tie each one to it.")
        if any((t, c) in filtered or any(u.table == t and u.column == c for u in used) for t, c in m.refs):
            continue
        if any(f.dimension in {".".join(x) for x in m.refs} for f in r.filters) or _is_measure(model, m):
            continue
        raise Stop("clarify", f"How should I use '{said}'?",
                   [f"{model.measure(measures[0]).label} by {_noun(model, t)} {human(c)}" for t, c in m.refs][:4])


def _noun(model, table):
    return model.table(table).noun


def _say(model, measure):
    return model.measure(measure).label.lower()


def _nearby_measures(model, noun):
    target = next((t.name for t in model.tables if t.noun == noun), None)
    return [m.name for m in model.measures if m.agg == "sum" and target and model.routes(m.table, target)]


def _pick_dimension(model, g: Mention, facts, named, question) -> str:
    if g.kind == "table":
        t = model.table(g.refs[0])
        if not t.label:
            raise Stop("clarify", f"{plural(t.noun).capitalize()} have no names to split by. What should I split by?",
                       [f"{question.rstrip('?')} {human(c.name)}" for c in t.columns if c.role == "attribute"][:4])
        return f"{t.name}.{t.label}"
    refs = [x for x in g.refs if model.table(x[0]).column(x[1]).role != "measure"] or g.refs
    own = _prefer(refs, facts, [])
    if len(own) == 1:
        return ".".join(own[0])
    reach = [x for x in refs if all(x[0] == f or model.routes(f, x[0]) for f in facts)]
    pool = _prefer(reach or refs, facts, named)
    if len(pool) > 1:
        raise Stop("clarify", f"Several things have a {human(pool[0][1])}. Which one?",
                   [f"{question.rstrip('?')} by {_noun(model, t)} {human(c)}" for t, c in pool])
    return ".".join(pool[0])


def _value_filters(model, values, negatives, facts, named) -> list[Filter]:
    found: dict[tuple[str, bool], list] = {}
    pending = list(negatives)
    for m in values:
        refs = m.refs
        reach = [x for x in refs if any(x[0] == f or model.routes(f, x[0]) for f in facts)]
        # Nothing reachable: keep the value anyway, so the compiler can explain the problem.
        pool = _prefer(reach or refs[:1], facts, named)
        if len(pool) > 1:
            raise Stop("clarify", f"'{pool[0][2]}' appears in several places. Which one do you mean?",
                       [f"{_noun(model, t)} {human(c)} is {v}" for t, c, v in pool])
        t, c, v = pool[0]
        # "not late", "not at the ATM", "except late or repaid"
        near = [n for n in negatives if 0 < m.start - n <= 3 or n < m.start and any(
            v.start > n and m.start - v.end <= 1 and v.other.get("negative") for v in values)]
        negative = bool(near)
        m.other["negative"] = negative
        pending = [n for n in pending if n not in near]
        found.setdefault((f"{t}.{c}", negative), []).append(v)
    if pending:
        raise Stop("refuse", "I couldn't tell what the 'not' is about, so I won't leave it out. Try putting it right "
                             "before the word it belongs to, for example 'not late'.")
    return [Filter(dimension=d, op="not_in" if neg else "in", values=vs) for (d, neg), vs in found.items()]
