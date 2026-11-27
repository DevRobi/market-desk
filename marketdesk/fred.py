"""FRED (Federal Reserve Economic Data, St. Louis Fed) via the official API.

Needs a free API key: https://fredaccount.stlouisfed.org/apikeys  -> put it in
market-desk/.env as  FRED_API_KEY=...  (or export it). The keyless graph-download
links are bot-protected and block bursts, so this uses the documented API with a
polite rate limit (FRED allows 120 requests/minute per key).

Tables (DuckDB):
  macro_obs(date, series_id, value, loaded_at)        one row per observation
  macro_meta(series_id, title, frequency, units, ...)  as described by FRED
Re-fetches the last ~13 months each run so revised releases (payrolls, GDP) replace old values.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from .config import ROOT

log = logging.getLogger(__name__)
API = "https://api.stlouisfed.org/fred"
USER_AGENT = "MarketDesk/1.0 (personal research; python)"
MIN_INTERVAL = 0.6  # seconds between requests (~100/min, under FRED's 120/min)

SCHEMA = """
create table if not exists macro_obs (
    date date not null, series_id varchar not null, value double, loaded_at timestamp,
    primary key (date, series_id));
create table if not exists macro_meta (
    series_id varchar primary key, title varchar, frequency varchar, units varchar,
    seasonal_adjustment varchar, last_updated varchar, fetched_at timestamp);
"""


class FredError(RuntimeError):
    pass


def api_key() -> str | None:
    key = os.environ.get("FRED_API_KEY")
    if key:
        return key.strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.strip().startswith("FRED_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"\'') or None
    return None


class Client:
    def __init__(self, key: str | None = None, opener=None, sleep=time.sleep):
        self.key = key or api_key()
        if not self.key:
            raise FredError("No FRED API key. Get a free one at https://fredaccount.stlouisfed.org/apikeys "
                            "and add FRED_API_KEY=... to market-desk/.env")
        self.opener = opener or (lambda url: urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=60).read())
        self.sleep = sleep
        self._last = 0.0

    def _get(self, path: str, **params) -> dict:
        params.update(api_key=self.key, file_type="json")
        url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
        for attempt in range(4):
            wait = MIN_INTERVAL - (time.monotonic() - self._last)
            if wait > 0:
                self.sleep(wait)
            self._last = time.monotonic()
            try:
                return json.loads(self.opener(url))
            except urllib.error.HTTPError as exc:
                if exc.code == 429 or exc.code >= 500:
                    self.sleep(2 ** attempt * 5)  # back off: 5, 10, 20 s
                    continue
                if exc.code == 400:
                    raise FredError(f"FRED rejected {params.get('series_id')}: check the series id") from exc
                raise FredError(f"FRED HTTP {exc.code} for {params.get('series_id')}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt == 3:
                    raise FredError(f"FRED unreachable: {exc}") from exc
                self.sleep(2 ** attempt * 5)
        raise FredError(f"FRED kept rate-limiting {params.get('series_id')}")

    def meta(self, series_id: str) -> dict:
        s = (self._get("series", series_id=series_id).get("seriess") or [{}])[0]
        return {"series_id": series_id, "title": s.get("title"), "frequency": s.get("frequency_short"),
                "units": s.get("units_short"), "seasonal_adjustment": s.get("seasonal_adjustment_short"),
                "last_updated": s.get("last_updated")}

    def observations(self, series_id: str, start: str) -> pd.DataFrame:
        obs = self._get("series/observations", series_id=series_id, observation_start=start).get("observations", [])
        frame = pd.DataFrame(obs, columns=["date", "value"]) if obs else pd.DataFrame(columns=["date", "value"])
        frame["value"] = pd.to_numeric(frame["value"].replace(".", None), errors="coerce")  # "." = missing
        frame["date"] = pd.to_datetime(frame["date"]).dt.date
        frame["series_id"] = series_id
        return frame.dropna(subset=["value"])[["date", "series_id", "value"]]


def init(con) -> None:
    """Create the tables if missing. Read-only connections (the dashboard) skip this."""
    have = {r[0] for r in con.execute("select table_name from information_schema.tables").fetchall()}
    if {"macro_obs", "macro_meta"} <= have:
        return
    for stmt in filter(str.strip, SCHEMA.split(";")):
        con.execute(stmt).fetchall()


def refresh(con, series_ids, client: Client | None = None, history_start: str = "2000-01-01",
            revision_window_days: int = 400, progress=lambda msg: None) -> dict:
    """Fetch new (and recently revised) observations for each series. Returns counts and failures."""
    init(con)
    client = client or Client()
    last = dict(con.execute("select series_id, max(date) from macro_obs group by 1").fetchall())
    known_meta = {r[0] for r in con.execute("select series_id from macro_meta").fetchall()}
    loaded, failed = 0, {}
    for i, sid in enumerate(dict.fromkeys(series_ids), 1):
        progress(f"FRED {i}/{len(series_ids)}: {sid}")
        try:
            if sid not in known_meta:
                m = client.meta(sid)
                con.execute("insert or replace into macro_meta values (?,?,?,?,?,?,?)",
                            [m["series_id"], m["title"], m["frequency"], m["units"], m["seasonal_adjustment"],
                             m["last_updated"], datetime.now()]).fetchall()
            start = history_start if sid not in last else (last[sid] - timedelta(days=revision_window_days)).isoformat()
            frame = client.observations(sid, start)
            if frame.empty:
                continue
            frame = frame.assign(loaded_at=datetime.now())
            con.register("incoming_macro", frame)
            try:
                con.execute("insert or replace into macro_obs select date, series_id, value, loaded_at from incoming_macro").fetchall()
            finally:
                con.unregister("incoming_macro")
            loaded += len(frame)
        except FredError as exc:
            failed[sid] = str(exc)
            log.warning("FRED %s failed: %s", sid, exc)
    return {"series": len(series_ids), "observations_loaded": loaded, "failed": failed}


def _has_tables(con) -> bool:
    have = {r[0] for r in con.execute("select table_name from information_schema.tables").fetchall()}
    return {"macro_obs", "macro_meta"} <= have


def load(con, series_ids=None) -> pd.DataFrame:
    if not _has_tables(con):
        return pd.DataFrame(columns=["date", "series_id", "value"])
    sql = "select date, series_id, value from macro_obs"
    params: list = []
    if series_ids:
        sql += f" where series_id in ({', '.join('?' * len(series_ids))})"
        params = list(series_ids)
    frame = con.execute(sql + " order by series_id, date", params).df()
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
    return frame


def meta(con) -> pd.DataFrame:
    if not _has_tables(con):
        return pd.DataFrame(columns=["series_id", "frequency"])
    return con.execute("select * from macro_meta").df()


# Expected release cadence -> how old the latest observation may be before it's "late".
# Monthly data is dated the 1st of the month and published 2-6 weeks after the month ends.
# Lagged monthly releases (JOLTS, Case-Shiller) arrive ~2-3 months after the month they describe;
# quarterly series (delinquencies, debt) up to ~8 months after the quarter starts.
STALE_DAYS = {"D": (6, 14), "W": (14, 30), "BW": (21, 45), "M": (100, 140), "Q": (280, 400), "SA": (400, 550), "A": (560, 800)}


def freshness(frame: pd.DataFrame, meta_frame: pd.DataFrame, as_of: date) -> list[dict]:
    """[{series_id, severity, detail}] for series whose latest observation is overdue for its frequency."""
    if frame.empty:
        return []
    freq = dict(zip(meta_frame["series_id"], meta_frame["frequency"])) if not meta_frame.empty else {}
    out = []
    for sid, g in frame.groupby("series_id"):
        last = g["date"].max().date()
        warn, fail = STALE_DAYS.get(freq.get(sid) or "M", STALE_DAYS["M"])
        age = (as_of - last).days
        if age > fail:
            out.append({"series_id": sid, "severity": "FAIL", "detail": f"latest observation {last} ({age} days old, {freq.get(sid)})"})
        elif age > warn:
            out.append({"series_id": sid, "severity": "WARN", "detail": f"latest observation {last} ({age} days old, {freq.get(sid)})"})
    return out
