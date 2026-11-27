"""Frozen Parquet snapshot of the warehouse, for the static in-browser demo (stlite on Pyodide).

`scripts/export_demo_snapshot.py` writes it from DuckDB; in demo mode the dashboard reads it with pandas and gets
the same DataFrames as the DuckDB loaders in `store` and `fred` return.

    snapshot/
      manifest.json          as-of date, row counts
      prices.parquet         date, symbol, close (+ open/high/low/adj_close/volume for the recent window)
      macro_obs.parquet      date, series_id, value  (FRED)
      macro_meta.parquet     FRED series descriptions
      check_results.parquet  latest check run
      ingest_log.parquet     recent file loads
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

PRICE_COLS = ["date", "symbol", "open", "high", "low", "close", "adj_close", "volume"]
FRED_COLS = ["date", "series_id", "value"]
FILES = ("prices", "macro_obs", "macro_meta", "check_results", "ingest_log")


# ---- reading (demo mode) -------------------------------------------------------------------
def _read(snapshot_dir: Path, name: str) -> pd.DataFrame:
    path = Path(snapshot_dir) / f"{name}.parquet"
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def manifest(snapshot_dir: Path) -> dict:
    path = Path(snapshot_dir) / "manifest.json"
    return json.loads(path.read_text()) if path.exists() else {}


def exists(snapshot_dir: Path) -> bool:
    return (Path(snapshot_dir) / "prices.parquet").exists()


def load_prices(snapshot_dir: Path) -> pd.DataFrame:
    df = _read(snapshot_dir, "prices")
    if df.empty:
        return pd.DataFrame(columns=PRICE_COLS)
    for col in PRICE_COLS:
        if col not in df:
            df[col] = float("nan")
    df["date"] = pd.to_datetime(df["date"])
    return df[PRICE_COLS].sort_values(["symbol", "date"], ignore_index=True)


def load_fred(snapshot_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    obs = _read(snapshot_dir, "macro_obs")
    if obs.empty:
        return pd.DataFrame(columns=FRED_COLS), pd.DataFrame(columns=["series_id", "frequency"])
    obs["date"] = pd.to_datetime(obs["date"])
    return obs[FRED_COLS].sort_values(["series_id", "date"], ignore_index=True), _read(snapshot_dir, "macro_meta")


def load_checks(snapshot_dir: Path) -> pd.DataFrame:
    return _read(snapshot_dir, "check_results")


def load_ingest(snapshot_dir: Path) -> pd.DataFrame:
    return _read(snapshot_dir, "ingest_log")


# ---- writing (export script) ---------------------------------------------------------------
def export(con, out_dir: Path, symbols: list[str], fred_ids: list[str], ohlc_years: float = 2.0,
           price_years: float | None = None, daily_macro_full_years: float | None = None) -> dict:
    """Write the snapshot from an open (read-only) DuckDB connection. Returns the manifest.

    Only `close` is used by the dashboard, so the full history keeps just that; open/high/low/adj_close/volume
    are kept for the last `ohlc_years`. `price_years` trims price history; `daily_macro_full_years` thins daily
    FRED series to weekly (last observation of each week) beyond that many years. Both are off by default
    because the whole warehouse compresses to a few MB.
    """
    from . import fred
    from .store import ingest_history, latest_checks, load_prices

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    prices = load_prices(con, symbols)
    as_of = prices["date"].max()
    if price_years:
        prices = prices[prices["date"] >= as_of - pd.DateOffset(days=int(365.25 * price_years))]
    old = prices["date"] < as_of - pd.DateOffset(days=int(365.25 * ohlc_years))
    prices.loc[old, ["open", "high", "low", "adj_close", "volume"]] = float("nan")

    obs = fred.load(con, fred_ids)
    meta = fred.meta(con)
    meta = meta[meta["series_id"].isin(fred_ids)] if not meta.empty else meta
    if daily_macro_full_years and not obs.empty:
        daily = set(meta.loc[meta["frequency"] == "D", "series_id"]) if not meta.empty else set()
        cutoff = obs["date"].max() - pd.DateOffset(days=int(365.25 * daily_macro_full_years))
        old = obs["series_id"].isin(daily) & (obs["date"] < cutoff)
        weekly = (obs[old].assign(week=lambda f: f["date"].dt.to_period("W"))
                  .groupby(["series_id", "week"]).tail(1).drop(columns="week"))
        obs = pd.concat([weekly, obs[~old]]).sort_values(["series_id", "date"], ignore_index=True)

    frames = {
        "prices": prices,
        "macro_obs": obs,
        "macro_meta": meta,
        "check_results": latest_checks(con),
        "ingest_log": ingest_history(con, 10),
    }
    for name, frame in frames.items():
        frame.to_parquet(out_dir / f"{name}.parquet", index=False, compression="zstd")

    info = {
        "as_of": f"{as_of:%Y-%m-%d}",
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "rows": {name: int(len(frame)) for name, frame in frames.items()},
        "symbols": int(prices["symbol"].nunique()),
        "fred_series": int(obs["series_id"].nunique()) if not obs.empty else 0,
        "bytes": {f"{name}.parquet": (out_dir / f"{name}.parquet").stat().st_size for name in frames},
    }
    (out_dir / "manifest.json").write_text(json.dumps(info, indent=2))
    return info
