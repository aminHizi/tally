"""Read-only connections. Every source is exposed to the engine as plain DuckDB views."""
from __future__ import annotations

import re
from pathlib import Path

import duckdb

from .model import TallyError


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _s(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def open_csv_folder(folder: str) -> duckdb.DuckDBPyConnection:
    files = sorted(Path(folder).glob("*.csv")) if Path(folder).is_dir() else []
    if not files:
        raise TallyError(f"No .csv files found in {folder}")
    con = duckdb.connect()
    for f in files:
        name = re.sub(r"\W+", "_", f.stem).strip("_").lower()
        con.execute(f"CREATE TABLE {_q(name)} AS SELECT * FROM read_csv({_s(f.as_posix())}, sample_size=-1)")
    return con


def open_duckdb(path: str) -> duckdb.DuckDBPyConnection:
    if not Path(path).is_file():
        raise TallyError(f"No file at {path}")
    return _attach(f"ATTACH {_s(path)} AS src (READ_ONLY)", "main")


def open_postgres(dsn: str, schema: str = "public") -> duckdb.DuckDBPyConnection:
    """Postgres or Supabase. Attached read-only, so no statement can change the data."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL postgres; LOAD postgres;")
        con.execute(f"ATTACH {_s(dsn)} AS src (TYPE postgres, READ_ONLY)")
    except duckdb.Error:
        # The driver's message can repeat the connection string, password included.
        raise TallyError("Could not connect to Postgres. Check the address, user and password.") from None
    return _views(con, schema)


def _attach(sql: str, schema: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(sql)
    return _views(con, schema)


def _views(con, schema: str):
    names = [r[0] for r in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name='src' AND schema_name=? ORDER BY 1",
        [schema]).fetchall()]
    if not names:
        raise TallyError(f"No tables found in schema '{schema}'.")
    for n in names:
        con.execute(f"CREATE VIEW {_q(n)} AS SELECT * FROM src.{_q(schema)}.{_q(n)}")
    return con
