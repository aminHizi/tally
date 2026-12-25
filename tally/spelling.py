"""Finds what a misspelled word or name was meant to be. Runs on this computer: no value is sent anywhere."""
from __future__ import annotations

import unicodedata

from rapidfuzz import process
from rapidfuzz.distance import OSA

from .model import Filter, Kind, Query, SemanticModel


def fold(text: str) -> str:
    """'  Évry ' and 'evry' are the same word to a reader."""
    bare = unicodedata.normalize("NFKD", str(text))
    return " ".join("".join(c for c in bare if not unicodedata.combining(c)).casefold().split())


def closest(word: str, choices: list[str], limit: int = 4) -> list[str]:
    """The choices at the fewest typing mistakes from `word`, or none if all are too far to be a slip."""
    word = fold(word)
    allowed = 0 if len(word) < 4 else 1 if len(word) < 8 else 2
    if not allowed:
        return []
    hits = process.extract(word, choices, scorer=OSA.distance, processor=fold, score_cutoff=allowed, limit=limit)
    return [c for c, d, _ in hits if d == hits[0][1]]


class Unsure(Exception):
    """A value isn't in the data. `near` holds what may have been meant."""

    def __init__(self, value: str, label: str, near: list[str]):
        super().__init__(value)
        self.value, self.label, self.near = value, label, near


def settle(con, model: SemanticModel, q: Query) -> tuple[Query, list[str]]:
    """Matches every text value in the filters to one that exists, so a slip never looks like "no records"."""
    notes: list[str] = []

    def fix(f: Filter) -> Filter:
        if f.dimension == "date" or f.op not in ("in", "not_in"):
            return f
        d = model.dimension(f.dimension)
        c = model.table(d.table).column(d.column)
        if c.kind is not Kind.text:
            return f
        known = c.values or [r[0] for r in con.execute(
            f'SELECT DISTINCT "{d.column}" FROM "{d.table}" WHERE "{d.column}" IS NOT NULL LIMIT 200000').fetchall()]
        same: dict[str, list[str]] = {}
        for k in known:
            same.setdefault(fold(k), []).append(k)
        values = []
        for v in f.values:
            if fold(v) in same:
                values += same[fold(v)]
                continue
            near = closest(v, known)
            # A wrong category is easy to spot in the answer. A wrong person isn't, so always ask.
            if len(near) == 1 and not d.entity:
                notes.append(f"'{v}' was read as '{near[0]}'.")
                values.append(near[0])
                continue
            part = [k for k in known if f" {fold(v)} " in f" {fold(k)} "]
            raise Unsure(str(v), d.label.lower(), near or sorted(part)[:4])
        return f.model_copy(update={"values": list(dict.fromkeys(values))})

    q = q.model_copy(update=dict(
        filters=[fix(f) for f in q.filters], part=[fix(f) for f in q.part],
        links=[x.model_copy(update={"filters": [fix(f) for f in x.filters]}) for x in q.links]))
    return q, notes
