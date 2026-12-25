"""Runs only when TALLY_TEST_POSTGRES holds a connection string to a scratch database."""
import os

import duckdb
import pytest

from bench.datasets import BANK_TRUTH, build_bank
from tally.engine import Workspace
from tally.model import TallyError
from tally.sources import open_postgres
from tally.wren import Wren

DSN = os.environ.get("TALLY_TEST_POSTGRES")


@pytest.mark.skipif(not DSN, reason="set TALLY_TEST_POSTGRES to run")
def test_same_answers_as_the_local_copy():
    local = duckdb.connect()
    build_bank(local)
    local.execute("INSTALL postgres; LOAD postgres;")
    local.execute(f"ATTACH '{DSN}' AS pg (TYPE postgres)")
    for (t,) in local.execute("select table_name from duckdb_tables() where database_name='memory'").fetchall():
        local.execute(f"drop table if exists pg.public.{t}")
        local.execute(f"create table pg.public.{t} as select * from memory.main.{t}")
    local.execute("DETACH pg")
    con = open_postgres(DSN)
    a, b = Workspace(con, "pg", "rules"), Workspace(local, "local", "rules")
    assert {(r.table, r.column, r.to_table, r.to_column) for r in a.model.relationships} == BANK_TRUTH
    for q in ("total transaction amount by channel", "monthly fees in 2025", "disputes by reason",
              "total transaction amount and number of disputes by channel", "latest 5 loans",
              "what percent of loans are late for each purpose", "growth of fees by quarter",
              "how many accounts had no transactions in December 2025", "customers with more than 3 accounts"):
        x, y = a.ask(q), b.ask(q)
        assert x["status"] == "answer" and x["rows"] == y["rows"], q
    # SQL written by an AI goes through Wren to the same tables.
    pytest.importorskip("wren", reason="WrenAI is optional")
    text = ("select t.channel, median(t.amount) as m, count(d.dispute_id) as n from transactions t "
            "left join (select tx_id, min(dispute_id) as dispute_id from disputes group by tx_id) d on d.tx_id=t.tx_id "
            "group by 1 order by 1")
    x, y = (Wren(s.model).run(s.con, Wren(s.model).plan(text)[0], 50) for s in (a, b))
    assert len(x[1]) == 4 and x == y
    # The schema page's SQL is meant to be run in the user's own database, so run it there.
    writer = duckdb.connect()
    writer.execute("LOAD postgres")
    writer.execute(f"ATTACH '{DSN}' AS pg (TYPE postgres)")
    for shape in ("star", "snowflake"):
        for fact in ("transactions", "disputes"):
            d = a.schema(fact, shape)["design"]
            for view in d["sql"].split(";\n\n"):
                writer.execute("CALL postgres_execute('pg', ?)", [view])
            built, stored = (writer.execute(f"SELECT * FROM postgres_query('pg', 'SELECT COUNT(*) FROM {x}')").fetchone()
                             for x in (d["nodes"][0]["view"], fact))
            assert built == stored
            for n in d["nodes"]:
                writer.execute("CALL postgres_execute('pg', ?)", [f"DROP VIEW {n['view']}"])
    with pytest.raises(duckdb.Error):
        con.execute("delete from src.public.accounts")


def test_failed_login_does_not_leak_the_password():
    with pytest.raises(TallyError) as e:
        open_postgres("host=127.0.0.1 port=1 user=x password=hunter2 dbname=x connect_timeout=2")
    assert "hunter2" not in str(e.value) and e.value.__suppress_context__
