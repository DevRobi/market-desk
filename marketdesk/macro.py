"""Macro chart book: catalog loading, series construction, transforms and scorecard statistics."""
from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import yaml

from .config import ROOT

TOKEN = re.compile(r"\b(FRED|Y):([A-Za-z0-9_.^=\-]+)")
CATALOG = ROOT / "config" / "macro.yaml"


@dataclass(frozen=True)
class Chart:
    id: str
    name: str
    theme: str
    series: str            # "FRED:ID", "Y:SYM" or an expression
    transform: str = "level"
    unit: str = ""
    why: str = ""

    @property
    def refs(self) -> list[tuple[str, str]]:
        return TOKEN.findall(self.series)


def load_catalog(path: Path = CATALOG) -> list[Chart]:
    spec = yaml.safe_load(path.read_text())
    charts, seen = [], set()
    for theme in spec["themes"]:
        for item in theme["charts"]:
            series = item["series"]["expr"] if isinstance(item["series"], dict) else item["series"]
            if item["id"] in seen:
                raise ValueError(f"duplicate chart id {item['id']}")
            seen.add(item["id"])
            chart = Chart(item["id"], item["name"], theme["name"], series, item.get("transform", "level"),
                          item.get("unit", ""), item.get("why", ""))
            if not chart.refs:
                raise ValueError(f"{chart.id}: series must reference FRED:<id> or Y:<symbol>")
            charts.append(chart)
    return charts


def themes(charts: list[Chart]) -> list[str]:
    return list(dict.fromkeys(c.theme for c in charts))


def yahoo_symbols(charts) -> list[str]:
    return list(dict.fromkeys(sym for c in charts for src, sym in c.refs if src == "Y"))


def fred_ids(charts, extra=("USREC",)) -> list[str]:
    return list(dict.fromkeys([sid for c in charts for src, sid in c.refs if src == "FRED"] + list(extra)))


# ---- safe arithmetic over aligned series -------------------------------------------------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _eval(node, env):
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.left, env), _eval(node.right, env))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_eval(node.operand, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    raise ValueError("only + - * / numbers and series references are allowed")


def raw_series(chart: Chart, market: dict[str, pd.Series], fred: dict[str, pd.Series]) -> pd.Series:
    """The chart's underlying series (before transform). Empty if an input is missing."""
    names, inputs = {}, []
    for i, (src, sym) in enumerate(chart.refs):
        s = (fred if src == "FRED" else market).get(sym)
        if s is None or s.dropna().empty:
            return pd.Series(dtype=float)
        names[f"{src}:{sym}"] = f"v{i}"
        inputs.append(s.dropna().sort_index())
    if len(inputs) == 1 and chart.series.strip() == chart.refs[0][0] + ":" + chart.refs[0][1]:
        return inputs[0]
    # Align on the union of dates and carry each input forward (weekly TGA vs daily RRP, etc.).
    frame = pd.concat(inputs, axis=1).sort_index().ffill().dropna()
    env = {f"v{i}": frame.iloc[:, i] for i in range(len(inputs))}
    expr = TOKEN.sub(lambda m: names[m.group(0)], chart.series)
    result = _eval(ast.parse(expr, mode="eval"), env)
    return result if isinstance(result, pd.Series) else pd.Series(dtype=float)


def _periods_per_year(s: pd.Series) -> int:
    if len(s) < 3:
        return 12
    days = (s.index[-1] - s.index[0]).days / max(len(s) - 1, 1)
    return 252 if days < 4 else 52 if days < 10 else 12 if days < 45 else 4


def transform(s: pd.Series, how: str) -> pd.Series:
    s = s.dropna()
    if s.empty or how in ("level", "", None):
        return s
    n = _periods_per_year(s)
    if how == "yoy":
        if n == 252:  # daily: compare with the value one year earlier by date
            prior = s.reindex(s.index - pd.DateOffset(years=1), method="ffill").to_numpy()
            return (s / pd.Series(prior, index=s.index) - 1).mul(100).dropna()
        return s.pct_change(n).mul(100).dropna()
    if how == "ann3m":
        k = {252: 63, 52: 13, 12: 3, 4: 1}[n]
        return ((s / s.shift(k)) ** (n / k) - 1).mul(100).dropna()
    if how == "chg12":
        return (s - s.shift(n)).dropna()
    if how == "k":
        return s / 1000
    if how == "ma4":
        return s.rolling(4).mean().dropna()
    raise ValueError(f"unknown transform {how}")


def build(charts, market_prices: pd.DataFrame, fred_obs: pd.DataFrame) -> dict[str, pd.Series]:
    market = {sym: g.set_index("date")["close"] for sym, g in market_prices.groupby("symbol")} if not market_prices.empty else {}
    fred = {sid: g.set_index("date")["value"] for sid, g in fred_obs.groupby("series_id")} if not fred_obs.empty else {}
    out = {}
    for c in charts:
        try:
            out[c.id] = transform(raw_series(c, market, fred), c.transform)
        except (ValueError, ZeroDivisionError):
            out[c.id] = pd.Series(dtype=float)
    return out


def recessions(fred_obs: pd.DataFrame) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """NBER recession periods from FRED:USREC (1 = recession month)."""
    if fred_obs.empty:
        return []
    s = fred_obs.loc[fred_obs["series_id"] == "USREC"].set_index("date")["value"].sort_index()
    periods, start = [], None
    for when, flag in s.items():
        if flag >= 1 and start is None:
            start = when
        elif flag < 1 and start is not None:
            periods.append((start, when))
            start = None
    if start is not None:
        periods.append((start, s.index[-1]))
    return periods


def value_at(s: pd.Series, when: pd.Timestamp) -> float:
    s = s.loc[:when]
    return float(s.iloc[-1]) if len(s) else float("nan")


def scorecard(charts, series: dict[str, pd.Series], lookback_years: int = 10) -> pd.DataFrame:
    """Latest value, changes over 1/3/12 months and where today sits in the last N years."""
    rows = []
    for c in charts:
        s = series.get(c.id, pd.Series(dtype=float)).dropna()
        if s.empty:
            rows.append({"theme": c.theme, "id": c.id, "name": c.name, "unit": c.unit, "status": "No data"})
            continue
        last_date, last = s.index[-1], float(s.iloc[-1])
        window = s.loc[last_date - pd.DateOffset(years=lookback_years):]
        pct = float((window < last).mean() * 100) if len(window) > 10 else float("nan")
        sd = window.std()
        rows.append({
            "theme": c.theme, "id": c.id, "name": c.name, "unit": c.unit, "status": "ok",
            "date": last_date, "last": last,
            "chg_1m": last - value_at(s, last_date - pd.DateOffset(months=1)),
            "chg_3m": last - value_at(s, last_date - pd.DateOffset(months=3)),
            "chg_1y": last - value_at(s, last_date - pd.DateOffset(years=1)),
            "percentile": pct,
            "since": window.index[0],  # the percentile's actual base (some FRED series carry only ~3 years)
            "z": (last - window.mean()) / sd if sd and not math.isnan(sd) and sd > 0 else float("nan"),
            "spark": [round(float(v), 4) for v in s.iloc[-60:]] if len(s) > 1 else [],
        })
    return pd.DataFrame(rows)
