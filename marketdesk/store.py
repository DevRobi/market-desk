"""DuckDB warehouse: one file, queryable with plain SQL by anyone on the team.

    duckdb data/marketdesk.duckdb "select * from latest_prices"
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pandas as pd

SCHEMA = """
create table if not exists prices (
    date        date    not null,
    symbol      varchar not null,
    open        double,
    high        double,
    low         double,
    close       double  not null,
    adj_close   double,
    volume      double,
    source_file varchar,
    loaded_at   timestamp,
    primary key (date, symbol)
);
create table if not exists ingest_log (
    file          varchar,
    sha256        varchar,
    received_at   timestamp,
    rows_in       integer,
    rows_loaded   integer,
    rows_rejected integer,
    status        varchar,   -- loaded | duplicate | quarantined
    message       varchar
);
create table if not exists rejects (
    file   varchar,
    date   varchar,
    symbol varchar,
    close  varchar,
    reason varchar
);
create table if not exists check_results (
    run_id   varchar,
    run_at   timestamp,
    as_of    date,
    check_name varchar,
    severity varchar,        -- PASS | WARN | FAIL
    symbol   varchar,
    detail   varchar
);
create or replace view latest_prices as
    select * from prices
    qualify row_number() over (partition by symbol order by date desc) = 1;
"""


@contextmanager
def connect(db_path: Path, read_only: bool = False):
    if read_only and not db_path.exists():
        raise FileNotFoundError(f"{db_path} does not exist yet; run `python -m marketdesk run` first")
    import duckdb  # imported here so the in-browser demo (which reads a Parquet snapshot) never needs it

    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path), read_only=read_only)
    try:
        if not read_only:
            for stmt in filter(str.strip, SCHEMA.split(";")):
                con.execute(stmt).fetchall()
        yield con
    finally:
        con.close()


def already_loaded(con, sha256: str) -> bool:
    rows = con.execute(
        "select count(*) from ingest_log where sha256 = ? and status = 'loaded'", [sha256]
    ).fetchall()
    return bool(rows and rows[0][0])


def upsert_prices(con, clean: pd.DataFrame, source_file: str) -> int:
    if clean.empty:
        return 0
    frame = clean.assign(source_file=source_file, loaded_at=datetime.now())
    con.register("incoming", frame)
    try:
        con.execute(
            """
            insert or replace into prices
            select date, symbol, open, high, low, close, adj_close, volume, source_file, loaded_at
            from incoming
            """
        )
    finally:
        con.unregister("incoming")
    return len(frame)


def log_ingest(con, **row) -> None:
    con.execute(
        "insert into ingest_log values (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            row["file"], row.get("sha256"), row.get("received_at", datetime.now()), row.get("rows_in", 0),
            row.get("rows_loaded", 0), row.get("rows_rejected", 0), row["status"], row.get("message", ""),
        ],
    )


def log_rejects(con, file: str, rejects: pd.DataFrame) -> None:
    if rejects.empty:
        return
    frame = pd.DataFrame(
        {
            "file": file,
            "date": rejects.get("date").astype(str),
            "symbol": rejects.get("symbol").astype(str),
            "close": rejects.get("close").astype(str),
            "reason": rejects["reason"].astype(str),
        }
    )
    con.register("rej", frame)
    try:
        con.execute("insert into rejects select * from rej")
    finally:
        con.unregister("rej")


def save_checks(con, run_id: str, as_of, results) -> None:
    now = datetime.now()
    con.executemany(
        "insert into check_results values (?, ?, ?, ?, ?, ?, ?)",
        [[run_id, now, as_of, r.check, r.severity, r.symbol, r.detail] for r in results],
    )


def load_prices(con, symbols: list[str] | None = None) -> pd.DataFrame:
    sql = "select date, symbol, open, high, low, close, adj_close, volume from prices"
    params: list = []
    if symbols:
        sql += f" where symbol in ({', '.join('?' * len(symbols))})"
        params = list(symbols)
    df = con.execute(sql + " order by symbol, date", params).df()
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    return df


def latest_checks(con) -> pd.DataFrame:
    return con.execute(
        """
        select * from check_results
        where run_id = (select run_id from check_results order by run_at desc limit 1)
        order by case severity when 'FAIL' then 0 when 'WARN' then 1 else 2 end, check_name, symbol
        """
    ).df()


def ingest_history(con, limit: int = 20) -> pd.DataFrame:
    return con.execute("select * from ingest_log order by received_at desc limit ?", [limit]).df()
