"""Breaks the compiler, the schema designer and the Wren layer on purpose and checks that the tests notice.

    python tests/mutants.py            # all of them
    python tests/mutants.py wren schema
"""
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTANTS = {
    "inner join drops unmatched rows": ('join_type="left"', 'join_type="inner"'),
    "not_in loses empty values": ("exp.or_(left.is_(exp.null()), exp.not_(left.isin(*lits)))",
                                  "exp.not_(left.isin(*lits))"),
    "group entities by name only": ("if dim and dim.entity:", "if False:"),
    "spelling variants not merged": ("if c.normalize else ref", "if False else ref"),
    "measures of the other table leak in": ("if m.table == table else exp.null()", "if m.table == table else exp.Count(this=exp.Star())"),
    "missing count stays empty": ('if m.agg in ("count", "count_distinct"):\n                v =',
                                  "if False:\n                v ="),
    "count distinct counts all": ("exp.Count(this=exp.Distinct(expressions=[ref]))", "exp.Count(this=ref)"),
    "gte becomes gt": ('"gte": exp.GTE', '"gte": exp.GT'),
    "without becomes with": ("return found if x.present else", "return found if True else"),
    "a link forgets its own filters": ("*(there.condition(f) for f in x.filters)]", "]"),
    "a limit on groups is ignored": ("    for x in q.having:\n        figure", "    for x in []:\n        figure"),
    "a percentage of the wrong whole": ('expression=exp.func("NULLIF", c("m0"), exp.Literal.number(0)))))\n        extra.append(OutputColumn("share", "Percentage"',
                                        'expression=exp.func("NULLIF", c("p0"), exp.Literal.number(0)))))\n        extra.append(OutputColumn("share", "Percentage"'),
    "growth across a gap": ("exp.If(this=adjacent, true=grown)", "exp.If(this=exp.true(), true=grown)"),
    "filters ignored": ("return select.where(*where) if where else select", "return select"),
}

SCHEMA_MUTANTS = {
    "schema: inner join loses rows": ('f"LEFT JOIN {_q(r.to_table)}', 'f"JOIN {_q(r.to_table)}'),
    "schema: repeated money is kept": ('if kind != "fact" and adds_up(c):', "if False:"),
    "schema: rates are added up": ('"measure" if adds_up(c) else "rate"', '"measure"'),
    "schema: the chosen route is ignored": ("if [x.id for x in r] == chosen)", "if False)"),
    "schema: only one airport is drawn": ("if len(direct) > 1 else", "if False else"),
    "schema: a view replaces a table": ("while name in self.taken:", "while False:"),
}


WREN_MUTANTS = {
    "wren: any function is allowed": ("if f.name.lower() not in HARMLESS:", "if False:"),
    "wren: any table is allowed": ("strict_mode=True, deny_data_readers=True", "strict_mode=False"),
    "wren: repeated rows are added up": ("if len(hit) < len(columns):", "return set()\n    if False:"),
    "wren: repeats inside a subquery are missed": ("return c.table in again or c.name.lower() in carried.get(c.table, ())",
                                                   "return c.table in again"),
    "wren: a table joined to nothing passes": ("if n not in reached and on and any(u <= on for u in unique[n]):",
                                               "if n not in reached and any(u <= (on or u) for u in unique[n]):"),
    "wren: spelling variants not merged": ('f"upper(trim({_q(c.name)})) AS {_q(c.name)}" if c.normalize', "_q(c.name) if c.normalize"),
}


SHOP_MUTANTS = {
    "shop: cancelled sales are counted": ("WHERE NOT", "WHERE TRUE OR NOT"),
    "shop: a failed check still shows the figure": ("passed=n == raw", "passed=True"),
    "shop: quiet customers off by the last day": ("HAVING max(day) < DATE", "HAVING max(day) <= DATE"),
    "shop: a whole order's total is added per line": ("shop.per_order = True", "shop.per_order = False"),
    "shop: receipts counted by line": ("count(DISTINCT receipt)", "count(receipt)"),
    "shop: an invoice's tax is added per line": ("            shop.whole.add(c.name)\n    tax = p.get", "            pass\n    tax = p.get"),
    "shop: unpaid invoices count as paid": ('test = f"{paid} IS NOT NULL AND', 'test = f"{paid} IS NOT NULL OR'),
    "shop: unknown words are dropped": ("return [w for w in text.split() if w.strip", "return [w for w in [] if w.strip"),
}

FILES_MUTANTS = {
    "files: total lines are kept": ("    if n:\n        con.execute(f\"DELETE FROM {s.raw} WHERE {where}\")", "    if False:\n        pass"),
    "files: every date is day first": ('order = "day" if tried["day"] >= tried["month"] else "month"', 'order = "day"'),
    "files: two-digit years go to the year 25": ("regexp_matches({text}, '\\\\d{{4}}')", "TRUE"),
    "files: the same export twice counts twice": ("if both and both >= 0.5 * max(1, shared):", "if False:"),
    "files: a coupon tells two orders apart": ('if full and\n                     kinds[c] != "DATE" and re.fullmatch(KEY, c) and not NOT_KEY & set(c.split("_"))',
                                                 'if kinds[c] != "DATE" and re.fullmatch(KEY, c)'),
    "files: codes lose their zeros": ("if not code and numeric", "if numeric"),
}


def run(item):
    name, (old, new) = item
    part = name.split(":")[0] if ":" in name else "compiler"
    with tempfile.TemporaryDirectory() as tmp:
        for d in ("tally", "tests", "bench"):
            shutil.copytree(ROOT / d, Path(tmp) / d, ignore=shutil.ignore_patterns("__pycache__"))
        f = Path(tmp) / "tally" / f"{part}.py"
        text = f.read_text(encoding="utf8")
        assert old in text, f"mutant no longer applies: {name}"
        f.write_text(text.replace(old, new), encoding="utf8")
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
             *([f"tests/test_{part}.py", *(["tests/test_exports.py"] if part in ("shop", "files") else [])] if part != "compiler" else ["tests/test_behaviour.py", "tests/test_compiler_properties.py", "tests/test_questions.py"])],
            cwd=tmp, capture_output=True, text=True, env={**os.environ, "TALLY_EXAMPLES": "120", "TALLY_NO_SHRINK": "1"})
        return name, r.returncode == 1


if __name__ == "__main__":
    with ThreadPoolExecutor(int(os.environ.get("TALLY_WORKERS", 4))) as pool:
        wanted = [x for x in [*MUTANTS.items(), *SCHEMA_MUTANTS.items(), *WREN_MUTANTS.items(), *SHOP_MUTANTS.items(), *FILES_MUTANTS.items()]
                  if not sys.argv[1:] or x[0].startswith(tuple(sys.argv[1:]))]
        results = list(pool.map(run, wanted))
    for name, caught in results:
        print("caught  " if caught else "SURVIVED", name)
    sys.exit(not all(c for _, c in results))
