"""Vendor drop -> clean, queryable dataset.

Two halves, deliberately separate:

1. `fetch_drop` plays the role of the vendor. It pulls daily bars from Yahoo
   Finance and writes a CSV plus a manifest (expected symbols, row count,
   checksum) into data/inbox/, the way a real vendor SFTP drop looks.
2. `load_inbox` is the pipeline. It does not care where files came from: it
   checks each file against its manifest, validates the schema, cleans it,
   upserts it into DuckDB, and moves it to archive/ (or quarantine/ if it is
   unreadable). Every file gets a row in ingest_log; every thrown-away row gets
   a row in rejects with a reason.

So swapping Yahoo for a real vendor only means replacing step 1.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd

from .clean import SchemaError, clean_prices
from .config import Settings
from .store import already_loaded, connect, log_ingest, log_rejects, upsert_prices

log = logging.getLogger(__name__)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def yahoo_to_long(raw: pd.DataFrame, symbols: list[str]) -> pd.DataFrame:
    """Flatten yfinance's (symbol, field) column MultiIndex into long rows."""
    frames = []
    level0 = set(raw.columns.get_level_values(0)) if isinstance(raw.columns, pd.MultiIndex) else set()
    for sym in symbols:
        if sym not in level0:
            continue
        sub = raw[sym].copy()
        sub.columns = [str(c).strip().lower().replace(" ", "_") for c in sub.columns]
        sub = sub.dropna(subset=["close"])
        if sub.empty:
            continue
        sub = sub.reset_index().rename(columns={"Date": "date", "index": "date"})
        sub["symbol"] = sym
        frames.append(sub)
    if not frames:
        return pd.DataFrame(columns=["date", "symbol", "open", "high", "low", "close", "adj_close", "volume"])
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    return out[["date", "symbol", "open", "high", "low", "close", "adj_close", "volume"]]


def fetch_drop(settings: Settings, period: str = "2y", now: datetime | None = None,
               symbols: list[str] | None = None) -> Path:
    """Pull bars from Yahoo and write <inbox>/prices_<stamp>.csv + manifest.

    `symbols` limits the pull (e.g. tickers just added to the portfolio); default is everything.
    """
    import yfinance as yf  # imported lazily so tests never need the network

    settings.ensure_dirs()
    symbols = list(symbols) if symbols else settings.symbols()
    log.info("fetching %d symbols from Yahoo (period=%s)", len(symbols), period)
    raw = yf.download(
        symbols, period=period, interval="1d", auto_adjust=False,
        progress=False, group_by="ticker", threads=True,
    )
    long = yahoo_to_long(raw, symbols)
    now = now or datetime.now()
    path = settings.inbox / f"prices_{now:%Y%m%d_%H%M%S_%f}.csv"
    long.to_csv(path, index=False)
    manifest = {
        "file": path.name,
        "created_at": now.isoformat(timespec="seconds"),
        "expected_symbols": symbols,
        "row_count": int(len(long)),
        "sha256": sha256_of(path),
    }
    path.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=2))
    got = long["symbol"].nunique() if not long.empty else 0
    log.info("wrote %s: %d rows, %d/%d symbols", path.name, len(long), got, len(symbols))
    return path


@dataclass
class IngestResult:
    file: str
    status: str  # loaded | duplicate | quarantined
    rows_in: int = 0
    rows_loaded: int = 0
    rows_rejected: int = 0
    message: str = ""


def check_manifest(path: Path, df: pd.DataFrame) -> list[str]:
    """Compare a drop to its manifest. Returns human-readable problems."""
    mpath = path.with_suffix(".manifest.json")
    if not mpath.exists():
        return ["no manifest: cannot verify completeness"]
    manifest = json.loads(mpath.read_text())
    problems = []
    if manifest.get("sha256") and manifest["sha256"] != sha256_of(path):
        problems.append("checksum mismatch: file changed after the vendor wrote it")
    if int(manifest.get("row_count", -1)) != len(df):
        problems.append(f"row count {len(df)} != manifest {manifest.get('row_count')}")
    expected = set(manifest.get("expected_symbols", []))
    got = set(df["symbol"].astype(str)) if "symbol" in df.columns else set()
    missing = sorted(expected - got)
    if missing:
        problems.append(f"{len(missing)} expected symbol(s) absent: {', '.join(missing[:10])}")
    return problems


def _move(path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for p in (path, path.with_suffix(".manifest.json")):
        if p.exists():
            shutil.move(str(p), dest_dir / p.name)


def load_file(con, settings: Settings, path: Path) -> IngestResult:
    digest = sha256_of(path)
    if already_loaded(con, digest):
        log.info("%s already loaded (same checksum); archiving", path.name)
        log_ingest(con, file=path.name, sha256=digest, status="duplicate", message="identical file loaded before")
        _move(path, settings.archive)
        return IngestResult(path.name, "duplicate", message="identical file loaded before")

    try:
        raw = pd.read_csv(path)
        manifest_problems = check_manifest(path, raw)
        clean, rejects = clean_prices(raw)
    except (SchemaError, pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as exc:
        log.error("%s quarantined: %s", path.name, exc)
        log_ingest(con, file=path.name, sha256=digest, status="quarantined", message=str(exc))
        _move(path, settings.quarantine)
        return IngestResult(path.name, "quarantined", message=str(exc))

    loaded = upsert_prices(con, clean, path.name)
    log_rejects(con, path.name, rejects)
    message = "; ".join(manifest_problems)
    log_ingest(
        con, file=path.name, sha256=digest, rows_in=len(raw), rows_loaded=loaded,
        rows_rejected=len(rejects), status="loaded", message=message,
    )
    for p in manifest_problems:
        log.warning("%s: %s", path.name, p)
    log.info("%s loaded: %d rows in, %d loaded, %d rejected", path.name, len(raw), loaded, len(rejects))
    _move(path, settings.archive)
    return IngestResult(path.name, "loaded", len(raw), loaded, len(rejects), message)


def load_inbox(settings: Settings) -> list[IngestResult]:
    settings.ensure_dirs()
    files = sorted(settings.inbox.glob("*.csv"))
    if not files:
        log.info("inbox empty")
        return []
    with connect(settings.db_path) as con:
        return [load_file(con, settings, f) for f in files]


def refresh_symbols(settings: Settings, symbols: list[str], period: str = "2y") -> list[IngestResult]:
    """Fetch and load just these symbols (2y covers a 200-day moving average)."""
    if not symbols:
        return []
    fetch_drop(settings, period=period, symbols=symbols)
    return load_inbox(settings)
