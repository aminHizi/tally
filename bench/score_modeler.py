"""How well does the modeller recover relationships nobody declared?"""
import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench.datasets import BANK_TRUTH, SHOP_TRUTH, build_bank, build_shop  # noqa: E402
from tally.modeler import propose  # noqa: E402


def score(build, truth):
    con = duckdb.connect()
    build(con)
    p = propose(con)
    got = {(r.table, r.column, r.to_table, r.to_column) for r in p.model.relationships}
    return dict(found=len(got & truth), expected=len(truth), wrong=sorted(got - truth),
                missed=sorted(truth - got), rejected=len(p.rejected), proposal=p)


if __name__ == "__main__":
    for name, b, t in (("bank", build_bank, BANK_TRUTH), ("shop", build_shop, SHOP_TRUTH)):
        s = score(b, t)
        p = s.pop("proposal")
        print(name, s)
        print("  facts:", [x.name for x in p.model.tables if x.kind == "fact"])
        print("  dims :", [x.name for x in p.model.tables if x.kind == "dimension"])
        for x in p.findings:
            print("  -", x["text"])
        for c in p.model.paths:
            print("  ?", c.table, "->", c.to_table, c.route)
