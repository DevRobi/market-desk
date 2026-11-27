"""The demo's Parquet snapshot must hand the dashboard the same frames as the DuckDB loaders."""
from datetime import datetime

import pandas as pd

from marketdesk import fred, snapshot
from marketdesk.store import connect, latest_checks, load_prices, log_ingest, upsert_prices


def test_snapshot_round_trip_matches_duckdb(tmp_path, prices):
    db = tmp_path / "wh.duckdb"
    obs = pd.DataFrame({"date": pd.date_range("2024-01-01", periods=30, freq="D").date, "series_id": "DGS10",
                        "value": range(30)})
    with connect(db) as con:
        upsert_prices(con, prices, "test.csv")
        log_ingest(con, file="test.csv", status="loaded", rows_in=len(prices), rows_loaded=len(prices))
        con.execute("insert into check_results values ('r1', ?, ?, 'freshness', 'PASS', '', 'ok')",
                    [datetime.now(), datetime.now().date()])
        fred.init(con)
        con.register("o", obs)
        con.execute("insert into macro_obs select date, series_id, value, now() from o")
        con.execute("insert into macro_meta values ('DGS10', '10Y', 'D', '%', 'NSA', '', now())")

    out = tmp_path / "snap"
    with connect(db, read_only=True) as con:
        info = snapshot.export(con, out, ["AAA", "BBB", "^TNX"], ["DGS10"], ohlc_years=0.1)
        want_prices, want_obs, want_checks = load_prices(con), fred.load(con), latest_checks(con)

    assert info["rows"]["prices"] == len(prices) and info["fred_series"] == 1
    got = snapshot.load_prices(out)
    assert list(got.columns) == snapshot.PRICE_COLS
    pd.testing.assert_series_equal(got["close"], want_prices["close"], check_names=False)
    assert (got["date"] == want_prices["date"]).all() and (got["symbol"] == want_prices["symbol"]).all()
    assert got["open"].isna().sum() > 0  # OHLC trimmed to the recent window, close kept in full

    got_obs, meta = snapshot.load_fred(out)
    assert list(got_obs.columns) == ["date", "series_id", "value"] and len(got_obs) == len(want_obs)
    assert meta["frequency"].tolist() == ["D"]
    assert snapshot.load_checks(out)["check_name"].tolist() == want_checks["check_name"].tolist()
    assert len(snapshot.load_ingest(out)) == 1 and snapshot.manifest(out)["as_of"] == f"{prices['date'].max():%Y-%m-%d}"
