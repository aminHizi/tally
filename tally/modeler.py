"""Works out what an undocumented database means, and says how sure it is.

Overlapping values are weak evidence: every small integer id "matches" every other one.
A relationship is accepted only when the values fit *and* the names agree, and what was
rejected is kept with its reason so a person can overrule it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import (
    Column,
    Dimension,
    Kind,
    Measure,
    PathChoice,
    Relationship,
    SemanticModel,
    Table,
)

ID_WORDS = {"id", "code", "key", "no", "num", "number", "ref", "uuid"}
RATE_WORDS = {"rate", "pct", "percent", "percentage", "ratio", "score", "age", "price", "limit"}
NOT_EVENTS = {"birth", "born", "created", "updated", "modified", "signup"}
LABEL_WORDS = ["name", "title", "label", "company", "email", "description"]
MIN_MATCH = 0.90
MIN_NAME = 0.60


@dataclass
class Rejected:
    table: str
    column: str
    to_table: str
    to_column: str
    match_rate: float
    reason: str


@dataclass
class Proposal:
    model: SemanticModel
    rejected: list[Rejected] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)


@dataclass
class Stats:
    table: str
    name: str
    kind: Kind
    rows: int
    distinct: int
    nulls: int
    whole: bool

    @property
    def unique(self) -> bool:
        return self.rows > 0 and self.distinct == self.rows and self.nulls == 0


def words(name: str) -> list[str]:
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]


def singular(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and re.search(r"(ch|sh|x|ss|z)es$", w):
        return w[:-2]
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w


def noun_of(table: str) -> str:
    ws = words(table)
    return " ".join([*ws[:-1], singular(ws[-1])]) if ws else table


def akin(a: str, b: str) -> float:
    """1 for the same word, less for an abbreviation such as cust / customer."""
    a, b = singular(a), singular(b)
    if a == b:
        return 1.0
    short, long = sorted((a, b), key=len)
    if len(short) >= 3 and long.startswith(short):
        return 0.9
    if len(short) >= 2 and short[0] == long[0] and _subsequence(short, long) and len(short) <= 4:
        return 0.7  # tx / transaction
    return 0.0


def _subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(ch in it for ch in short)


def name_score(column: str, table: str, key: str) -> tuple[float, str]:
    """How well `column` reads as a pointer to `table`, and any leftover role word."""
    stem = [w for w in words(column) if w not in ID_WORDS]
    target = [singular(w) for w in words(table)]
    if not stem:
        return (0.0, "")
    if column == key:  # disputes.tx_id and transactions.tx_id: a shared, specific name
        return (1.0, "")
    hits = {s: max(akin(s, t) for t in target) for s in stem}
    if not hits[stem[-1]]:
        return (0.0, "")
    covered = sum(max(akin(s, t) for s in stem) for t in target) / len(target)
    score = 0.75 * hits[stem[-1]] + 0.25 * covered
    return (score, " ".join(s for s in stem if not hits[s]))


def _q(n: str) -> str:
    return '"' + n.replace('"', '""') + '"'


def profile(con) -> dict[str, list[Stats]]:
    out: dict[str, list[Stats]] = {}
    tables = [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='main' AND "
        "table_catalog=current_database() ORDER BY 1").fetchall()]
    for t in tables:
        info = con.execute(f"DESCRIBE {_q(t)}").fetchall()
        kinds = [(r[0], _kind(r[1]), r[1]) for r in info]
        kinds = [(n, k, ty) for n, k, ty in kinds if k]
        if not kinds:
            continue
        cols = ", ".join(f"COUNT(DISTINCT {_q(n)}), COUNT({_q(n)})" for n, _, _ in kinds)
        row = con.execute(f"SELECT COUNT(*), {cols} FROM {_q(t)}").fetchone()
        out[t] = [
            Stats(t, n, k, row[0], row[1 + 2 * i], row[0] - row[2 + 2 * i],
                  "INT" in ty.upper() or ty.upper().endswith(",0)"))
            for i, (n, k, ty) in enumerate(kinds)]
    return out


def _kind(sql_type: str) -> Kind | None:
    t = sql_type.upper()
    if t.startswith(("DATE", "TIMESTAMP")):
        return Kind.date
    if t == "BOOLEAN":
        return Kind.boolean
    if re.match(r"(TINY|SMALL|BIG|HUGE|U)*INT|INTEGER|DECIMAL|NUMERIC|DOUBLE|FLOAT|REAL", t):
        return Kind.number
    if t.startswith(("VARCHAR", "TEXT", "UUID", "ENUM", "CHAR")) and not t.endswith("]"):
        return Kind.text
    return None


def find_key(table: str, stats: list[Stats]) -> str | None:
    best, best_score = None, 0.0
    for pos, s in enumerate(stats):
        if not s.unique or s.kind not in (Kind.number, Kind.text) or (s.kind is Kind.number and not s.whole):
            continue
        ws = words(s.name)
        score = 1.0 if pos == 0 else 0.3
        score += 2.0 if ws[-1] in ID_WORDS else 0.0
        score += max((akin(w, t) for w in ws for t in words(table)), default=0)
        if score > best_score:
            best, best_score = s.name, score
    return best if best_score >= 2.0 else None


def _nearly_key(con, table: str, stats: list[Stats]) -> dict | None:
    """'customer_id' with one number used twice: a slip in the data that stops every lookup, so name it."""
    s = stats[0]
    spare = s.rows - s.nulls - s.distinct
    if words(s.name)[-1:] and words(s.name)[-1] in ID_WORDS and 0 < spare <= max(2, s.rows * 0.02) and s.rows > 3:
        twice = [str(r[0]) for r in con.execute(f"SELECT {_q(s.name)} FROM {_q(table)} GROUP BY 1 HAVING COUNT(*) > 1 "
                                                f"AND {_q(s.name)} IS NOT NULL ORDER BY 1 LIMIT 3").fetchall()]
        return dict(kind="repeated_key", table=table, text=(
            f"In '{table}', {s.name} {' and '.join(twice)} {'is' if len(twice) == 1 else 'are'} used more than once. Until that is put "
            "right in your file, Tally can't look anything up in it, because it couldn't tell which row is meant."))
    return None


def propose(con, name: str = "model", wrong: set[str] = frozenset()) -> Proposal:
    """`wrong`: ids of links a person has said aren't real."""
    stats = profile(con)
    keys = {t: find_key(t, cs) for t, cs in stats.items()}
    rels, rejected = _relationships(con, stats, keys)
    for r in [r for r in rels if r.id in wrong]:
        rels.remove(r)
        rejected.append(Rejected(r.table, r.column, r.to_table, r.to_column, r.match_rate, "you said they aren't linked"))
    findings: list[dict] = []
    references = {(r.table, r.column) for r in rels}
    children = {t: [r for r in rels if r.to_table == t] for t in stats}
    tables = []
    for t, cs in stats.items():
        columns = []
        for s in cs:
            c = Column(name=s.name, kind=s.kind)
            ws = words(s.name)
            if s.name == keys[t]:
                c.role = "key"
            elif (t, s.name) in references or (ws[-1] in ID_WORDS and s.distinct > 1):
                c.role = "reference"
            elif s.kind is Kind.date:
                c.role = "date"
            elif s.kind is Kind.number:
                c.role = "measure"
            elif s.kind is Kind.text and s.distinct <= 60 and s.distinct < max(2, s.rows * 0.5) or (
                    s.kind is Kind.text and s.distinct <= 60 and s.rows <= 60):
                c.values, c.normalize = _values(con, t, s, findings)
            columns.append(c)
        table = Table(name=t, noun=noun_of(t), key=keys[t], rows=cs[0].rows, columns=columns)
        table.label = _label(table)
        table.date = _event_date(table)
        table.kind = _fact_or_dimension(table, [r for r in rels if r.table == t], children[t])
        if not table.key and (nearly := _nearly_key(con, t, cs)):
            findings.append(nearly)
        elif not table.key and table.kind != "fact" and len(stats) > 1:
            findings.append(dict(kind="no_key", table=t, text=(
                f"No column in '{t}' identifies a single row, so nothing can safely look rows up in it.")))
        tables.append(table)
    for r in rels:
        if r.unmatched_rows:
            findings.append(dict(kind="unmatched", table=r.table, text=(
                f"{r.unmatched_rows} {noun_of(r.table)} row(s) have a {r.column} that does not exist in "
                f"'{r.to_table}'. Tally keeps them and shows them as unknown.")))
    model = SemanticModel(name=name, tables=tables, relationships=rels)
    model.measures, model.dimensions = vocabulary(model)
    model.paths = _path_choices(model)
    _hidden_lookups(con, model, stats, findings)
    return Proposal(model, rejected, findings)


def _relationships(con, stats, keys):
    accepted: list[Relationship] = []
    rejected: list[Rejected] = []
    by_name = {(t, s.name): s for t, cs in stats.items() for s in cs}
    for t, cs in stats.items():
        for s in cs:
            if s.name == keys[t] or s.distinct == 0 or s.kind not in (Kind.number, Kind.text):
                continue
            if s.kind is Kind.number and not s.whole:
                continue
            candidates = []
            for t2, key in keys.items():
                if not key or t2 == t or by_name[(t2, key)].kind is not s.kind:
                    continue
                score, role = name_score(s.name, t2, key)
                looks_like_id = words(s.name)[-1] in ID_WORDS
                if score < MIN_NAME and not looks_like_id:
                    continue
                present, matched = con.execute(
                    f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {_q(s.name)} IN (SELECT {_q(key)} FROM {_q(t2)}))"
                    f" FROM {_q(t)} WHERE {_q(s.name)} IS NOT NULL").fetchone()
                candidates.append((score, matched / present, t2, key, role, present - matched))
            candidates.sort(reverse=True)
            chosen = None
            for score, rate, t2, key, role, lost in candidates:
                if chosen is None and score >= MIN_NAME and rate >= MIN_MATCH:
                    chosen = Relationship(
                        table=t, column=s.name, to_table=t2, to_column=key, role=role,
                        match_rate=round(rate, 4), unmatched_rows=lost,
                        evidence=f"{rate:.1%} of {t}.{s.name} values exist in {t2}.{key}, "
                                 f"{t2}.{key} never repeats, and the names agree.")
                    accepted.append(chosen)
                elif rate >= MIN_MATCH:
                    why = ("the values overlap but the names have nothing in common, which small ids do by chance"
                           if score < MIN_NAME else f"'{chosen.to_table}' is a better match" if chosen else "unsure")
                    rejected.append(Rejected(t, s.name, t2, key, round(rate, 4), why))
                elif score >= MIN_NAME and chosen is None:
                    rejected.append(Rejected(t, s.name, t2, key, round(rate, 4),
                                             "the names agree but too few values match"))
    return accepted, rejected


def _values(con, table, s: Stats, findings):
    c = _q(s.name)
    raw = con.execute(
        f"SELECT {c}, COUNT(*) FROM {_q(table)} WHERE {c} IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall()
    groups: dict[str, list] = {}
    for v, n in raw:
        groups.setdefault(str(v).strip().upper(), []).append((v, n))
    mixed = [g for g in groups.values() if len(g) > 1]
    for g in mixed:
        findings.append(dict(kind="spelling", table=table, text=(
            f"{table}.{s.name} spells one value {len(g)} ways: " + ", ".join(repr(v) for v, _ in g) +
            ". Tally treats them as the same.")))
    return (sorted(groups) if mixed else [str(v) for v, _ in raw]), bool(mixed)


def _label(t: Table) -> str | None:
    texts = [c for c in t.columns if c.kind is Kind.text and c.role not in ("reference", "key")]
    for w in LABEL_WORDS:
        for c in texts:
            if w in words(c.name):
                return c.name
    return None


def _event_date(t: Table) -> str | None:
    dates = [c.name for c in t.columns if c.kind is Kind.date]
    events = [d for d in dates if not NOT_EVENTS & set(words(d))]
    return (events or [d for d in dates if "birth" not in words(d)] or [None])[0]


def _fact_or_dimension(t: Table, out: list, incoming: list) -> str:
    """Events have a date, something to add up, and point at who/what/where.

    Being referenced does not disqualify a table: disputes point at transactions, and
    transactions are still events. "Nothing references it" alone gets that wrong.
    """
    dated = t.date is not None and not NOT_EVENTS & set(words(t.date))
    adds = any(c.role == "measure" and not RATE_WORDS & set(words(c.name)) for c in t.columns)
    score = 1.0 * dated + 1.0 * adds + 1.0 * bool(out) + 0.5 * (not incoming) - 1.0 * bool(t.label)
    return "fact" if score >= 2 else "dimension"


def human(column: str) -> str:
    ws = words(column)
    return " ".join(ws[:-1] if len(ws) > 1 and ws[-1] in ID_WORDS else ws)


def vocabulary(m: SemanticModel) -> tuple[list[Measure], list[Dimension]]:
    measures, dims = [], []
    for t in m.tables:
        measures.append(Measure(name=f"{t.name}.count", table=t.name, agg="count", label=f"Number of {plural(t.noun)}"))
        for c in t.columns:
            what = human(c.name)
            full = what if set(words(t.noun)) & set(words(what)) else f"{t.noun} {what}"
            if c.role == "measure":
                adds = not RATE_WORDS & set(words(c.name))
                for agg, word in (("sum", "Total"), ("avg", "Average"), ("min", "Smallest"), ("max", "Largest")):
                    if agg != "sum" or adds:
                        measures.append(Measure(name=f"{t.name}.{c.name}.{agg}", table=t.name, agg=agg,
                                                column=c.name, label=f"{word} {full}"))
            if c.role == "reference":
                rel = next((r for r in m.relationships if r.table == t.name and r.column == c.name), None)
                noun = m.table(rel.to_table).noun if rel else what
                measures.append(Measure(name=f"{t.name}.{c.name}.count_distinct", table=t.name,
                                        agg="count_distinct", column=c.name,
                                        label=f"Different {plural(noun)} with a {t.noun}"))
            if c.role in ("attribute", "date", "measure"):
                entity = c.name == t.label and t.key is not None
                dims.append(Dimension(
                    name=f"{t.name}.{c.name}", table=t.name, column=c.name, entity=entity,
                    label=(t.noun if entity else full).capitalize()))
    return measures, dims


def plural(noun: str) -> str:
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        return noun[:-1] + "ies"
    return noun + ("es" if noun.endswith(("s", "x", "ch", "sh")) else "s")


def _path_choices(m: SemanticModel) -> list[PathChoice]:
    """The shortest route is suggested, but a person has to agree before it is used."""
    out = []
    for a in m.tables:
        for b in m.tables:
            if a.name != b.name:
                routes = m.routes(a.name, b.name)
                if len(routes) > 1:
                    out.append(PathChoice(table=a.name, to_table=b.name, route=[r.id for r in routes[0]]))
    return out


def _hidden_lookups(con, model, stats, findings):
    """Flat files: columns that always follow an id really describe that id."""
    for t in model.tables:
        by = {s.name: s for s in stats[t.name]}
        linked = {r.column for r in model.relationships if r.table == t.name}
        for c in t.columns:
            s = by[c.name]
            if c.role != "reference" or c.name in linked or not 1 < s.distinct <= s.rows * 0.5:
                continue
            stem = {w for w in words(c.name) if w not in ID_WORDS}
            for d in t.columns:
                if d.role != "attribute" or not stem & set(words(d.name)):
                    continue
                bad = con.execute(
                    f"SELECT COUNT(*) FROM (SELECT {_q(c.name)} FROM {_q(t.name)} WHERE {_q(c.name)} IS NOT NULL"
                    f" GROUP BY 1 HAVING COUNT(DISTINCT {_q(d.name)}) > 1)").fetchone()[0]
                if bad <= s.distinct * 0.05:
                    tail = f", except for {bad} of them" if bad else ""
                    findings.append(dict(kind="hidden_lookup", table=t.name, text=(
                        f"In '{t.name}', each {c.name} always has the same {d.name}{tail}. "
                        "This looks like a separate list stored inside the table.")))
