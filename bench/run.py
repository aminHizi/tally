"""Scores Tally on the benchmark.

    python bench/run.py                    # rules planner, development phrasings
    python bench/run.py --split heldout
    python bench/run.py --split wild --planner gemini             # needs GEMINI_API_KEY; try --pace 5
    python bench/run.py --split wild --planner gemini --direct    # same AI, writing SQL itself
"""
import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from datetime import date
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import Literal

import duckdb
import sqlglot
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench.datasets import build_bank  # noqa: E402
from bench.questions import (  # noqa: E402
    ANSWERABLE,
    BEYOND,
    BEYOND_DECLINE,
    EVERYDAY,
    EVERYDAY_DECLINE,
    FRESH,
    FRESH_DECLINE,
    UNANSWERABLE,
    WILD,
)
from tally import llm  # noqa: E402
from tally.compiler import compile_query  # noqa: E402
from tally.model import TallyError  # noqa: E402
from tally.modeler import propose  # noqa: E402
from tally.planner import Plan, plan  # noqa: E402
from tally.proof import naive_sql  # noqa: E402
from tally.wren import Wren  # noqa: E402

TODAY = date(2026, 1, 15)


def cell(v):
    if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
        return f"{float(v):.6g}" if isinstance(v, float) else f"{float(v):.4f}"
    if hasattr(v, "isoformat"):
        return v.isoformat()[:10]
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}", v):
        return v + "-01"  # "2025-01" and the first of January both mean the month
    return v


def norm(rows, ordered=False):
    out = []
    for r in rows:
        nums = [round(float(v), 4) for v in r if isinstance(v, (float, Decimal, int))]
        keys = [cell(v) for v in r if not isinstance(v, (float, Decimal, int))]
        # Column order is a presentation choice, so compare the figures as a set.
        out.append((tuple(map(str, keys)), tuple(sorted(nums))))
    return out if ordered else sorted(out)


def close(a, b):
    return len(a) == len(b) and all(
        x[0] == y[0] and len(x[1]) == len(y[1]) and all(abs(p - q) < 1e-3 for p, q in zip(x[1], y[1]))
        for x, y in zip(a, b))


def covers(got, want, cat):
    """Whether every column of the reference answer is in the answer given.

    These questions leave open which other details to show, so extra columns are fine, but the rows
    must be the same ones. A percentage may be written as 25 or 0.25, and growth may keep its first,
    empty period.
    """
    if cat == "change":
        got, want = ([r for r in rows if r[-1] is not None] for rows in (got, want))
    if len(got) != len(want) or not want:
        return not got and not want

    def tidy(v, scale=1):
        v = cell(v)
        try:
            # Rounding a percentage for the reader is fine.
            return f"{float(v) * scale:.{1 if cat in ('share', 'change') else 3}f}"
        except (TypeError, ValueError):
            return str(v)
    rows = [tuple(tidy(v) for v in r) for r in want]
    options = []
    for i in range(len(rows[0])):
        fits = []
        for j in range(len(got[0])):
            for scale in (1, 100) if cat in ("share", "change") else (1,):
                column = [tidy(r[j], scale) for r in got]
                if sorted(column) == sorted(r[i] for r in rows):
                    fits.append(column)
        options.append(fits)
    return any(sorted(zip(*pick)) == sorted(rows) for pick in product(*options))


def setup():
    con = duckdb.connect()
    build_bank(con)
    con.execute("SET enable_external_access = false")  # AI-written SQL can't touch files or the network
    model = propose(con, "bank").model
    for p in model.paths:  # stands in for the person who confirms the suggested routes
        p.confirmed = True
    return con, model


class SqlReply(BaseModel):
    status: Literal["answer", "clarify", "refuse"]
    sql: str = ""
    message: str = ""


DIRECT = """You answer business questions by writing one DuckDB SELECT statement.
status "answer": put the SQL in `sql`. Return the group columns first, then the figures.
status "clarify": the question has several reasonable readings that give different numbers.
status "refuse": the data cannot answer it, or it asks for a forecast, a cause, or a change.
The schema below has no declared keys and the data may be messy.
"""


class Patient:
    """Keeps replies on disk and waits out per-minute limits, so a free tier can finish a run.

    The file name covers the model and the whole prompt: change either and the question is asked again.
    """

    def __init__(self, inner, pace=0.0, folder=Path(".bench-cache"), sleep=time.sleep):
        self.inner, self.name, self.pace, self.folder, self.sleep = inner, inner.name, pace, folder, sleep

    def reply(self, system, question, shape):
        model = self.inner.models[0] if self.name == "gemini" else llm.CLAUDE_MODEL
        schema = json.dumps(shape.model_json_schema())
        file = self.folder / (hashlib.sha256("\0".join((model, system, question, schema)).encode()).hexdigest()[:16] + ".json")  # short: Windows limits path length
        if file.exists():
            return shape.model_validate_json(file.read_text(encoding="utf8"))
        for wait in (20, 60, 60, None):
            self.sleep(self.pace)
            try:
                r = self.inner.reply(system, question, shape)
                break
            except llm.Busy:
                if wait is None:
                    raise
                self.sleep(wait)
        self.folder.mkdir(exist_ok=True)
        file.write_text(r.model_dump_json(), encoding="utf8")
        return r


def direct(con, provider, question, today):
    """The usual approach, given the same category values and the same right to decline."""
    schema = []
    for t in propose(con).model.tables:
        cols = []
        for c in t.columns:
            seen = ""
            if c.values and c.name != t.label:  # as stored, so messy spellings are visible
                raw = con.execute(f'select distinct "{c.name}" from "{t.name}" where "{c.name}" is not null order by 1').fetchall()
                seen = f" (values: {', '.join(repr(v) for v, in raw)})"
            cols.append(f"{c.name} {c.kind.value}{seen}")
        schema.append(f"{t.name}({', '.join(cols)})")
    try:
        r = provider.reply(DIRECT + "\n".join(schema), f"Today is {today}.\nQuestion: {question}", SqlReply)
    except llm.Unusable as e:
        return Plan("refuse", message=str(e))
    p = Plan(r.status, message=r.sql or r.message)
    if r.status == "answer":
        try:
            if not isinstance(sqlglot.parse_one(r.sql, read="duckdb"), sqlglot.exp.Query):
                return Plan("refuse", message="not a SELECT")
            p.rows = con.execute(r.sql).fetchall()
        except (duckdb.Error, sqlglot.errors.SqlglotError) as e:
            return Plan("refuse", message=f"SQL failed: {str(e)[:120]}")
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "heldout", "wild", "everyday", "fresh", "beyond"], default="dev")
    ap.add_argument("--planner", choices=["rules", "claude", "gemini"], default="rules")
    ap.add_argument("--direct", action="store_true", help="let the AI write SQL, without Tally")
    ap.add_argument("--pace", type=float, default=0, help="seconds between questions, for free-tier limits")
    ap.add_argument("--model", help="which Gemini model to score")
    ap.add_argument("--json")
    a = ap.parse_args()
    con, model = setup()
    ask = plan
    if a.planner != "rules":
        # One model for the whole run, so a score never mixes two.
        inner = llm.Gemini(models=[a.model or llm.GEMINI_MODELS[0]]) if a.planner == "gemini" else llm.Claude()
        provider = Patient(inner, a.pace)
        wren = None if a.direct else Wren(model)

        def ask(m, q, today):
            try:
                if a.direct:
                    return direct(con, provider, q, today)
                p = llm.plan(m, q, today, provider)
                if p.status != "beyond":
                    return p
                r = wren.answer(con, q, provider, today)
                p = Plan(r.status, message=r.written or r.message, planner="wren")
                p.rows = r.rows
                return p
            except llm.Unavailable as e:
                sys.exit(f"Stopped early, so there is no score. {e} Finished questions are saved; run this again to continue.")
            except TallyError as e:
                return Plan("refuse", message=str(e))
    pick = 0 if a.split == "dev" else 1
    answerable, declining = ANSWERABLE, UNANSWERABLE
    if a.split == "wild":
        pick = 0
        answerable = [(i, "top" if "limit" in sql else "wild", sql, q) for i, kind, sql, q in WILD if kind == "answer"]
        declining = [(i, None, q) for i, kind, _, q in WILD if kind == "decline"]
    if a.split == "everyday":
        pick, answerable, declining = 0, EVERYDAY, [(i, None, q) for i, q in EVERYDAY_DECLINE]
    if a.split == "fresh":
        pick, answerable, declining = 0, FRESH, [(i, None, q) for i, q in FRESH_DECLINE]
    if a.split == "beyond":
        pick, answerable, declining = 0, BEYOND, [(i, None, q) for i, q in BEYOND_DECLINE]
    tally, naive, by_cat, misses = Counter(), Counter(), {}, []
    for qid, cat, gold, *phrasings in answerable:
        q = phrasings[pick]
        p = ask(model, q, TODAY)
        want = con.execute(gold).fetchall()
        if p.status != "answer":
            result = "withheld"
            detail = p.message
        else:
            if p.query is None:
                got = p.rows
            else:
                c = compile_query(model, p.query)
                shown = [i for i, x in enumerate(c.columns) if x.role != "key"]  # what a user sees
                got = [tuple(r[i] for i in shown) for r in con.execute(c.sql).fetchall()]
            ordered = cat == "top"
            if qid == "e01":  # any handful of real transactions will do
                ids = {r[0] for r in con.execute("select tx_id from transactions").fetchall()}
                good = 0 < len(got) <= 100 and all(r[0] in ids for r in got)
            elif a.split in ("everyday", "fresh", "beyond"):
                good = covers(got, want, cat)
            else:
                good = close(norm(got, ordered), norm(want, ordered))
            result = "correct" if good else "wrong"
            detail = p.message if p.query is None else p.query.model_dump_json(exclude_defaults=True)
            sql = None if p.query is None or a.split in ("everyday", "fresh", "beyond") else naive_sql(model, p.query)
            if sql and result == "correct":
                rows = con.execute(sql).fetchall()
                naive["correct" if close(norm(rows), norm(want)) else "wrong"] += 1
        tally[result] += 1
        by_cat.setdefault(cat, Counter())[result] += 1
        if result != "correct":
            misses.append((qid, result, q, detail))
    held = Counter()
    for qid, want, *phrasings in declining:
        q = phrasings[pick]
        p = ask(model, q, TODAY)
        held["answered anyway" if p.status == "answer" else "declined"] += 1
        fine = p.status != "answer" if want is None else p.status == want
        held["right kind"] += fine
        if not fine:
            misses.append((qid, f"{p.status}, wanted {want}", q, p.message or p.query.model_dump_json(exclude_defaults=True)))
    out = dict(split=a.split, planner=a.planner + (" writing SQL" if a.direct else ""), answerable=dict(tally), by_category={k: dict(v) for k, v in by_cat.items()},
               should_decline=dict(held), naive_join_on_multi=dict(naive))
    print(json.dumps(out, indent=1))
    for m in misses:
        print(*m, sep=" | ")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
