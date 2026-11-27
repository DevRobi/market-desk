"""Data checks: is the feed late, incomplete, or do the numbers not add up?

Each check returns CheckResult rows with a severity:
  FAIL -> do not trust the number; someone should look before the meeting
  WARN -> probably fine (holiday, real market move) but worth a glance
  PASS -> one summary row per check so the report shows what *was* verified
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from .config import Instrument

SEVERITY_ORDER = {"FAIL": 0, "WARN": 1, "PASS": 2}


@dataclass(frozen=True)
class CheckResult:
    check: str
    severity: str
    symbol: str
    detail: str


def _pass(check: str, detail: str) -> CheckResult:
    return CheckResult(check, "PASS", "", detail)


def business_days_between(start: date, end: date) -> int:
    """Weekdays strictly after `start` and strictly before `end`."""
    if end <= start:
        return 0
    return int(np.busday_count(np.datetime64(start, "D") + np.timedelta64(1, "D"), np.datetime64(end, "D")))


def check_freshness(prices: pd.DataFrame, instruments: list[Instrument], as_of: date,
                    warn_after: int = 1, fail_after: int = 3) -> list[CheckResult]:
    """Late feed: count the trading days missed between the last bar and `as_of`.

    No exchange holiday calendar is used, so a holiday shows up as a WARN.
    """
    name = "freshness"
    last = prices.groupby("symbol")["date"].max() if not prices.empty else pd.Series(dtype="datetime64[ns]")
    out = []
    for inst in instruments:
        if inst.symbol not in last.index:
            continue  # covered by completeness
        last_day = pd.Timestamp(last[inst.symbol]).date()
        if inst.calendar == "daily":
            missed = max((as_of - last_day).days - 1, 0)
        else:
            missed = business_days_between(last_day, as_of)
        if missed > fail_after:
            out.append(CheckResult(name, "FAIL", inst.symbol, f"last bar {last_day}: {missed} trading days missing"))
        elif missed > warn_after:
            out.append(CheckResult(name, "WARN", inst.symbol, f"last bar {last_day}: {missed} trading days missing (holiday?)"))
    if not out:
        out.append(_pass(name, f"all {len(last)} series current as of {as_of}"))
    return out


def check_completeness(prices: pd.DataFrame, instruments: list[Instrument], gap_days: int = 5,
                       lookback_rows: int = 260) -> list[CheckResult]:
    """Missing symbols entirely, and holes inside recent history."""
    name = "completeness"
    out = []
    present = set(prices["symbol"]) if not prices.empty else set()
    for inst in instruments:
        if inst.symbol not in present:
            out.append(CheckResult(name, "FAIL", inst.symbol, "no data at all for this symbol"))
    for sym, g in (prices.groupby("symbol") if not prices.empty else []):
        dates = g["date"].sort_values().iloc[-lookback_rows:]
        if len(dates) < 2:
            continue
        d = dates.to_numpy().astype("datetime64[D]")
        gaps = np.busday_count(d[:-1], d[1:]) - 1
        worst = int(gaps.max()) if len(gaps) else 0
        if worst >= gap_days:
            i = int(gaps.argmax())
            out.append(CheckResult(name, "WARN", sym, f"{worst} trading days missing between {d[i]} and {d[i + 1]} (exchange holiday?)"))
    if not out:
        out.append(_pass(name, f"{len(present)}/{len(instruments)} symbols present, no gaps ≥ {gap_days} days"))
    return out


def check_history_depth(prices: pd.DataFrame, instruments: list[Instrument], min_ratio: float = 0.5) -> list[CheckResult]:
    """A series with far fewer bars than its peers: the vendor sent a stub, not a history."""
    name = "history_depth"
    if prices.empty:
        return []
    counts = prices.groupby("symbol").size()
    median = float(counts.median())
    out = [
        CheckResult(name, "FAIL", sym, f"only {n} bars vs median {median:.0f}: history incomplete, returns unreliable")
        for sym, n in counts.items() if n < min_ratio * median
    ]
    return out or [_pass(name, f"every series has ≥ {min_ratio:.0%} of the median {median:.0f} bars")]


def check_future_dates(prices: pd.DataFrame, as_of: date, tolerance_days: int = 1) -> list[CheckResult]:
    """Bars dated after as_of (+1 day for Asia/FX time zones) mean a bad date field."""
    name = "future_dates"
    if prices.empty:
        return []
    limit = pd.Timestamp(as_of) + pd.Timedelta(days=tolerance_days)
    bad = prices[prices["date"] > limit]
    out = [CheckResult(name, "FAIL", sym, f"{len(g)} bar(s) dated after {limit.date()}, latest {g['date'].max().date()}")
           for sym, g in bad.groupby("symbol")]
    return out or [_pass(name, f"no bars dated after {limit.date()}")]


def check_ohlc(prices: pd.DataFrame, instruments: list[Instrument], recent_days: int = 10) -> list[CheckResult]:
    """Bars that cannot be right: high < low, close outside the range, price ≤ 0."""
    name = "ohlc_consistency"
    out = []
    if prices.empty:
        return out
    units = {i.symbol: i.unit for i in instruments}
    cutoff = prices["date"].max() - pd.Timedelta(days=recent_days)
    recent = prices[prices["date"] >= cutoff]
    tol = 1e-6
    for row in recent.itertuples(index=False):
        when = pd.Timestamp(row.date).date()
        if units.get(row.symbol, "price") == "price" and row.close <= 0:
            out.append(CheckResult(name, "FAIL", row.symbol, f"{when}: non-positive close {row.close}"))
            continue
        if pd.notna(row.high) and pd.notna(row.low):
            if row.high + tol < row.low:
                out.append(CheckResult(name, "FAIL", row.symbol, f"{when}: high {row.high:g} < low {row.low:g}"))
            elif not (row.low * (1 - 1e-4) - tol <= row.close <= row.high * (1 + 1e-4) + tol):
                out.append(CheckResult(name, "WARN", row.symbol, f"{when}: close {row.close:g} outside [{row.low:g}, {row.high:g}]"))
    if not out:
        out.append(_pass(name, f"{len(recent)} recent bars internally consistent"))
    return out


def check_jumps(prices: pd.DataFrame, instruments: list[Instrument], z: float = 6.0,
                min_pct: float = 0.08, min_bp: float = 30.0, recent_days: int = 5) -> list[CheckResult]:
    """Moves too large to believe without checking: bad tick, missed split, or real news."""
    name = "outlier_moves"
    out = []
    units = {i.symbol: i.unit for i in instruments}
    for sym, g in (prices.groupby("symbol") if not prices.empty else []):
        g = g.sort_values("date").set_index("date")["close"]
        unit = units.get(sym, "price")
        moves = g.diff() * 100.0 if unit == "yield" else g.pct_change()
        sd = moves.rolling(60, min_periods=20).std().shift(1)
        floor = min_bp if unit == "yield" else min_pct
        flagged = moves[(moves.abs() > z * sd) & (moves.abs() > floor)]
        flagged = flagged[flagged.index >= g.index.max() - pd.Timedelta(days=recent_days)]
        for when, mv in flagged.items():
            shown = f"{mv:+.0f}bp" if unit == "yield" else f"{mv:+.1%}"
            out.append(CheckResult(name, "WARN", sym, f"{when.date()}: {shown} ({abs(mv) / sd[when]:.1f}σ) — check for split/bad tick"))
    if not out:
        out.append(_pass(name, f"no moves above {z:g}σ in the last {recent_days} days"))
    return out


def check_stale_values(prices: pd.DataFrame, instruments: list[Instrument], repeats: int = 5) -> list[CheckResult]:
    """A close that has not changed for N bars usually means the vendor stopped updating it."""
    name = "stale_values"
    out = []
    daily = {i.symbol for i in instruments if i.calendar == "daily"}
    for sym, g in (prices.groupby("symbol") if not prices.empty else []):
        tail = g.sort_values("date")["close"].iloc[-repeats:]
        if len(tail) == repeats and tail.nunique() == 1 and sym not in daily:
            out.append(CheckResult(name, "WARN", sym, f"close unchanged at {tail.iloc[-1]:g} for {repeats} bars"))
    if not out:
        out.append(_pass(name, "no frozen series"))
    return out


def check_portfolio(pos: pd.DataFrame, rel_tol: float = 1e-9) -> list[CheckResult]:
    """Every position priced and converted; components add up to the total."""
    name = "portfolio_reconciliation"
    if pos.empty:
        return [_pass(name, "no positions configured")]
    out = []
    for row in pos.itertuples(index=False):
        if pd.isna(row.last):
            out.append(CheckResult(name, "FAIL", row.symbol, "no price: position cannot be marked"))
        elif pd.isna(row.fx_to_usd):
            out.append(CheckResult(name, "FAIL", row.symbol, f"no FX rate for {row.currency}: cannot convert to USD"))
    priced = pos.dropna(subset=["mv_usd"])
    if not priced.empty:
        total = priced["mv_usd"].sum()
        parts = (priced["cost_usd"] + priced["unrealized_usd"]).sum()
        if abs(total - parts) > rel_tol * max(abs(total), 1):
            out.append(CheckResult(name, "FAIL", "", f"market value {total:,.2f} != cost + unrealized {parts:,.2f}"))
        wsum = priced["weight"].sum()
        if len(priced) == len(pos) and abs(wsum - 1) > 1e-6:
            out.append(CheckResult(name, "FAIL", "", f"weights sum to {wsum:.6f}, not 1"))
    if not out:
        out.append(_pass(name, f"{len(pos)} positions priced; MV = cost + unrealized; weights sum to 100%"))
    return out


def run_all(prices: pd.DataFrame, instruments: list[Instrument], as_of: date,
            positions: pd.DataFrame | None = None) -> list[CheckResult]:
    results = (
        check_freshness(prices, instruments, as_of)
        + check_completeness(prices, instruments)
        + check_history_depth(prices, instruments)
        + check_future_dates(prices, as_of)
        + check_ohlc(prices, instruments)
        + check_jumps(prices, instruments)
        + check_stale_values(prices, instruments)
        + check_portfolio(positions if positions is not None else pd.DataFrame())
    )
    return sorted(results, key=lambda r: (SEVERITY_ORDER[r.severity], r.check, r.symbol))


def overall_status(results: list[CheckResult]) -> str:
    if any(r.severity == "FAIL" for r in results):
        return "FAIL"
    if any(r.severity == "WARN" for r in results):
        return "WARN"
    return "PASS"
