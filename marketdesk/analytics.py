"""Turn the price table into the numbers people look at every morning."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .config import Derived, Instrument, Settings, fx_symbol

LOOKBACKS = {"1w": pd.DateOffset(days=7), "1m": pd.DateOffset(months=1), "3m": pd.DateOffset(months=3), "1y": pd.DateOffset(years=1)}


def change(unit: str, now: float, then: float) -> float:
    """% change for prices, basis-point change for yields quoted in percent."""
    if then is None or now is None or pd.isna(then) or pd.isna(now):
        return float("nan")
    if unit == "yield":
        return (now - then) * 100.0
    if then == 0:
        return float("nan")
    return now / then - 1.0


def value_asof(series: pd.Series, when: pd.Timestamp) -> float:
    """Last close on or before `when` (series indexed by date, sorted)."""
    s = series.loc[:when]
    return float(s.iloc[-1]) if len(s) else float("nan")


def instrument_snapshot(series: pd.Series, unit: str) -> dict:
    """Summary stats for one close-price series indexed by date."""
    series = series.dropna().sort_index()
    if series.empty:
        return {}
    last_date = series.index[-1]
    last = float(series.iloc[-1])
    prev = float(series.iloc[-2]) if len(series) > 1 else float("nan")
    out = {"last_date": last_date, "last": last, "prev": prev, "chg_1d": change(unit, last, prev)}
    for key, offset in LOOKBACKS.items():
        out[f"chg_{key}"] = change(unit, last, value_asof(series, last_date - offset))
    year_end = pd.Timestamp(year=last_date.year - 1, month=12, day=31)
    out["chg_ytd"] = change(unit, last, value_asof(series, year_end))

    window = series.loc[last_date - pd.DateOffset(years=1):]
    hi, lo = float(window.max()), float(window.min())
    out["hi_52w"], out["lo_52w"] = hi, lo
    out["range_pos"] = (last - lo) / (hi - lo) if hi > lo else float("nan")

    daily = (series.diff() * 100.0) if unit == "yield" else series.pct_change()
    daily = daily.dropna()
    hist = daily.iloc[-61:-1]  # the 60 moves before today's
    sd = float(hist.std()) if len(hist) >= 20 else float("nan")
    out["z_1d"] = out["chg_1d"] / sd if sd and not math.isnan(sd) and sd > 0 else float("nan")
    ma200 = series.iloc[-200:].mean() if len(series) >= 200 else float("nan")
    out["vs_ma200"] = (last - ma200) if unit == "yield" else (last / ma200 - 1 if ma200 else float("nan"))
    vol = daily.iloc[-20:].std()
    out["vol_20d"] = float(vol * math.sqrt(252)) if len(daily) >= 20 and unit == "price" else float("nan")
    out["spark"] = [round(float(v), 6) for v in series.iloc[-63:].tolist()]
    return out


def derived_prices(prices: pd.DataFrame, derived: list[Derived]) -> pd.DataFrame:
    """Close-only long frame for spreads (a - b) and ratios (a / b) on common dates."""
    if prices.empty or not derived:
        return pd.DataFrame(columns=["date", "symbol", "close"])
    wide = prices.pivot_table(index="date", columns="symbol", values="close")
    frames = []
    for d in derived:
        if d.a not in wide or d.b not in wide:
            continue
        both = wide[[d.a, d.b]].dropna()
        val = both[d.a] - both[d.b] if d.op == "-" else both[d.a] / both[d.b]
        frames.append(pd.DataFrame({"date": val.index, "symbol": d.symbol, "close": val.to_numpy()}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "symbol", "close"])


def with_derived(prices: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    extra = derived_prices(prices, settings.derived)
    return pd.concat([prices, extra], ignore_index=True) if not extra.empty else prices


def relative_to(snap: pd.DataFrame, benchmark: str, cols=("chg_1w", "chg_1m", "chg_3m", "chg_ytd")) -> pd.DataFrame:
    """Each row's return minus the benchmark's over the same window (price units only)."""
    bench = snap.set_index("symbol").loc[benchmark] if benchmark in set(snap["symbol"]) else None
    out = snap.copy()
    for c in cols:
        out[f"rel_{c[4:]}"] = out[c] - (bench[c] if bench is not None else float("nan"))
    return out


def snapshot(prices: pd.DataFrame, instruments: list[Instrument]) -> pd.DataFrame:
    """One row per instrument with returns, 52w range, vol and move z-score."""
    by_symbol = {s: g.set_index("date")["close"] for s, g in prices.groupby("symbol")} if not prices.empty else {}
    rows = []
    for inst in instruments:
        stats = instrument_snapshot(by_symbol[inst.symbol], inst.unit) if inst.symbol in by_symbol else {}
        rows.append({"group": inst.group, "section": inst.section, "symbol": inst.symbol, "name": inst.name,
                     "unit": inst.unit, **stats})
    df = pd.DataFrame(rows)
    if "last" not in df.columns:
        df["last"] = np.nan
    return df


def positions_view(prices: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Positions marked to the latest close and converted to USD.

    Cost is converted at today's FX, so the P&L shown is in local-currency
    terms translated to USD, not a true USD P&L including FX moves since entry.
    """
    if not settings.positions:
        return pd.DataFrame()
    closes = {s: g.set_index("date")["close"].sort_index() for s, g in prices.groupby("symbol")} if not prices.empty else {}

    def last_two(sym: str) -> tuple[float, float, object]:
        s = closes.get(sym)
        if s is None or s.empty:
            return float("nan"), float("nan"), None
        prev = float(s.iloc[-2]) if len(s) > 1 else float("nan")
        return float(s.iloc[-1]), prev, s.index[-1].date()

    rows = []
    for p in settings.positions:
        last, prev, last_date = last_two(p.symbol)
        fx_sym = fx_symbol(p.base_currency)
        fx = 1.0 if fx_sym is None else last_two(fx_sym)[0]
        major_last = last / p.minor_divisor
        major_prev = prev / p.minor_divisor
        major_cost = p.cost_basis / p.minor_divisor
        rows.append(
            {
                "symbol": p.symbol, "name": p.name, "currency": p.currency, "quantity": p.quantity,
                "last_date": last_date, "last": last, "cost_basis": p.cost_basis, "fx_to_usd": fx,
                "mv_usd": p.quantity * major_last * fx,
                "cost_usd": p.quantity * major_cost * fx,
                "day_pnl_usd": p.quantity * (major_last - major_prev) * fx,
                "day_chg": last / prev - 1 if prev else float("nan"),
                "return_local": last / p.cost_basis - 1 if p.cost_basis else float("nan"),
            }
        )
    df = pd.DataFrame(rows)
    df["unrealized_usd"] = df["mv_usd"] - df["cost_usd"]
    total = df["mv_usd"].sum(min_count=1)
    df["weight"] = df["mv_usd"] / total if total and not pd.isna(total) else float("nan")
    return df


def portfolio_totals(pos: pd.DataFrame) -> dict:
    if pos.empty:
        return {}
    mv = float(pos["mv_usd"].sum())
    day = float(pos["day_pnl_usd"].sum())
    unreal = float(pos["unrealized_usd"].sum())
    cost = float(pos["cost_usd"].sum())
    return {
        "mv_usd": mv,
        "day_pnl_usd": day,
        "day_chg": day / (mv - day) if mv - day else float("nan"),
        "unrealized_usd": unreal,
        "return_on_cost": unreal / cost if cost else float("nan"),
        "positions": int(len(pos)),
    }


def unusual_moves(snap: pd.DataFrame, threshold: float = 2.0) -> pd.DataFrame:
    """Instruments whose latest move is large relative to their own recent volatility."""
    if "z_1d" not in snap.columns:
        return snap.iloc[0:0]
    out = snap[snap["z_1d"].abs() >= threshold].copy()
    return out.reindex(out["z_1d"].abs().sort_values(ascending=False).index)


MA_WINDOWS = (10, 50, 200)


def moving_averages(series: pd.Series, windows=MA_WINDOWS) -> pd.DataFrame:
    """Close plus simple moving averages; an average is blank until it has a full window."""
    series = series.dropna().sort_index()
    frame = pd.DataFrame({"Close": series})
    for w in windows:
        frame[f"{w}-day"] = series.rolling(w, min_periods=w).mean()
    return frame


def _trend(last: float, ma: dict) -> str:
    known = {w: v for w, v in ma.items() if v is not None and not math.isnan(v)}
    if len(known) < len(MA_WINDOWS):
        return "Not enough history"
    above = [last > v for v in known.values()]
    ordered = known[10] > known[50] > known[200]
    if all(above) and ordered:
        return "Uptrend (above all, stacked)"
    if not any(above) and known[10] < known[50] < known[200]:
        return "Downtrend (below all, stacked)"
    if last > known[200]:
        return "Above 200-day, mixed"
    return "Below 200-day, mixed"


def ma_status(prices: pd.DataFrame, symbols: list[str], cross_lookback: int = 20) -> pd.DataFrame:
    """Per symbol: last close, the 10/50/200-day averages, % distance from each, trend and recent crosses."""
    rows = []
    for sym in symbols:
        s = prices.loc[prices["symbol"] == sym].set_index("date")["close"] if not prices.empty else pd.Series(dtype=float)
        if s.empty:
            rows.append({"symbol": sym, "trend": "No price data"})
            continue
        frame = moving_averages(s)
        last = float(frame["Close"].iloc[-1])
        ma = {w: float(frame[f"{w}-day"].iloc[-1]) if pd.notna(frame[f"{w}-day"].iloc[-1]) else float("nan") for w in MA_WINDOWS}
        row = {"symbol": sym, "last_date": frame.index[-1], "last": last,
               **{f"ma{w}": ma[w] for w in MA_WINDOWS},
               **{f"vs_ma{w}": (last / ma[w] - 1) if ma[w] and not math.isnan(ma[w]) else float("nan") for w in MA_WINDOWS},
               "trend": _trend(last, ma), "cross": ""}
        both = frame[["50-day", "200-day"]].dropna()
        if len(both) > cross_lookback:
            diff = (both["50-day"] - both["200-day"]).iloc[-(cross_lookback + 1):]
            sign = diff.gt(0)
            if sign.iloc[-1] and not sign.iloc[0]:
                row["cross"] = "Golden cross (50 above 200) in last month"
            elif not sign.iloc[-1] and sign.iloc[0]:
                row["cross"] = "Death cross (50 below 200) in last month"
        rows.append(row)
    return pd.DataFrame(rows)
