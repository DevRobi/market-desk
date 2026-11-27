"""Shared data loading and formatting for the dashboard pages."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from marketdesk import analytics  # noqa: E402
from marketdesk import snapshot as demo_snapshot  # noqa: E402
from marketdesk.config import DEMO, SNAPSHOT_DIR, load_settings  # noqa: E402
from marketdesk.store import connect, ingest_history, latest_checks, load_prices  # noqa: E402

# Holdings and watchlist names link to the ValueLine tear sheet (portfolio project #1). The demo has no
# ValueLine server to link to, so the column is dropped there unless VALUELINE_URL is set.
TEARSHEET_URL = os.environ.get("VALUELINE_URL", None if DEMO else "http://localhost:3100/stock/{symbol}")
REPO_URL = "github.com/DevRobi/market-desk"
SNAPSHOT_DISABLED = "Disabled in the snapshot: this is a frozen copy of the local app with no server behind it."

settings = load_settings()


def has_data() -> bool:
    return demo_snapshot.exists(SNAPSHOT_DIR) if DEMO else settings.db_path.exists()


def _data_mtime() -> float:
    return (SNAPSHOT_DIR / "prices.parquet" if DEMO else settings.db_path).stat().st_mtime


def snapshot_as_of() -> str:
    """The demo snapshot's as-of date ("" outside demo mode)."""
    return demo_snapshot.manifest(SNAPSHOT_DIR).get("as_of", "") if DEMO else ""


@st.cache_data(ttl="10m", show_spinner="Loading prices…")
def _load(db_mtime: float):
    if DEMO:
        prices = demo_snapshot.load_prices(SNAPSHOT_DIR)
        return (prices, analytics.with_derived(prices, settings), demo_snapshot.load_checks(SNAPSHOT_DIR),
                demo_snapshot.load_ingest(SNAPSHOT_DIR))
    with connect(settings.db_path, read_only=True) as con:
        prices = load_prices(con)
        return prices, analytics.with_derived(prices, settings), latest_checks(con), ingest_history(con, 10)


def data():
    """(prices, prices incl. derived series, latest checks, ingest log). Stops the page if empty."""
    if not has_data():
        st.info("No data yet. Use **Refresh data** in the sidebar, or run `python -m marketdesk run`.", title="Empty warehouse")
        st.stop()
    return _load(_data_mtime())


@st.cache_data(ttl="10m")
def snapshot_for(section: str, db_mtime: float) -> pd.DataFrame:
    _, allp, _, _ = _load(db_mtime)
    return analytics.snapshot(allp, settings.section(section))


def snap(section: str) -> pd.DataFrame:
    data()
    return snapshot_for(section, _data_mtime())


def fmt_chg(v: float, unit: str = "price") -> str:
    if pd.isna(v):
        return "–"
    if unit == "yield":
        return "0 bp" if round(v) == 0 else f"{v:+.0f} bp"
    return f"{v:+.2%}"


def fmt_level(v: float, unit: str = "price") -> str:
    if pd.isna(v):
        return "–"
    if unit == "yield":
        return f"{v:.2f}%"
    return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.2f}" if abs(v) >= 10 else f"{v:,.4f}"


def money(v: float) -> str:
    return f"{'+' if v >= 0 else '-'}${abs(v):,.0f}"


def tearsheet_link(symbol: str) -> str | None:
    """Only US listings: ValueLine fundamentals come from SEC filings."""
    if not TEARSHEET_URL:
        return None
    if any(c in symbol for c in ".=^-") and not symbol.endswith(("-A", "-B")):
        return None
    return TEARSHEET_URL.format(symbol=symbol.replace("-", "."))


def market_table(df: pd.DataFrame, title: str, link: bool = False, extra_cols: tuple = ()) -> None:
    """Standard snapshot table: % for prices, bp for yields, 52w range bar, 3-month sparkline."""
    if df.empty:
        return
    unit = df["unit"].iloc[0]
    cols = ["name", "last", "chg_1d", "chg_1w", "chg_1m", "chg_ytd", "vs_ma200", "range_pos", "spark", *extra_cols]
    table = df[[c for c in cols if c in df.columns]].copy()
    table["spark"] = table["spark"].apply(lambda s: s if isinstance(s, list) else [])
    table["last"] = table["last"].apply(lambda v: v if pd.isna(v) else round(v, 2) if abs(v) >= 10 else round(v, 4))
    if unit == "price":
        for c in ["chg_1d", "chg_1w", "chg_1m", "chg_ytd", "vs_ma200"]:
            table[c] = table[c] * 100
    if link and TEARSHEET_URL:
        table.insert(1, "tearsheet", df["symbol"].map(tearsheet_link).fillna(""))
    chg = "%+.0f bp" if unit == "yield" else "%+.2f%%"
    st.dataframe(
        table, hide_index=True, alt=title,
        column_config={
            "name": st.column_config.TextColumn("Name", width="medium"),
            "tearsheet": st.column_config.LinkColumn("Tear sheet", display_text="open ↗", width="small",
                                                     help="ValueLine tear sheet (run the ValueLine app locally)"),
            "last": st.column_config.NumberColumn("Last", format="%.2f%%" if unit == "yield" else "localized"),
            "chg_1d": st.column_config.NumberColumn("1D", format=chg),
            "chg_1w": st.column_config.NumberColumn("1W", format=chg),
            "chg_1m": st.column_config.NumberColumn("1M", format=chg),
            "chg_ytd": st.column_config.NumberColumn("YTD", format=chg),
            "vs_ma200": st.column_config.NumberColumn("vs 200d", format=chg, help="Distance from the 200-day average"),
            "range_pos": st.column_config.ProgressColumn("52w range", min_value=0.0, max_value=1.0, format="percent",
                                                         help="Last price between the 52-week low (0%) and high (100%)"),
            "spark": st.column_config.LineChartColumn("3 months", width="medium"),
            "z_1d": st.column_config.NumberColumn("1D σ", format="%+.1f", help="Today's move in units of 60-day volatility"),
            "note": st.column_config.TextColumn("Note"),
        },
    )


def line_chart(frame: pd.DataFrame, title: str, height: int = 420, yfmt: str = ",.4~f") -> alt.Chart:
    return (
        alt.Chart(frame.dropna())
        .mark_line(strokeWidth=2)
        .encode(
            x=alt.X("date:T", title=None),
            y=alt.Y("Value:Q", title=None, scale=alt.Scale(zero=False), axis=alt.Axis(format=yfmt)),
            color=alt.Color("Series:N", scale=alt.Scale(domain=["Close", "50-day avg", "200-day avg"],
                                                        range=["#60A5FA", "#FBBF24", "#A78BFA"]),
                            legend=alt.Legend(orient="top", title=None)),
            tooltip=[alt.Tooltip("date:T", title="Date"), "Series:N", alt.Tooltip("Value:Q", format=yfmt)],
        )
        .properties(height=height)
    )


@st.cache_data(ttl="10m", show_spinner="Loading macro data…")
def _load_fred(db_mtime: float):
    if DEMO:
        return demo_snapshot.load_fred(SNAPSHOT_DIR)
    from marketdesk import fred
    with connect(settings.db_path, read_only=True) as con:
        try:
            return fred.load(con), fred.meta(con)
        except Exception:  # table not created yet (no FRED run)
            return pd.DataFrame(columns=["date", "series_id", "value"]), pd.DataFrame()


def fred_data():
    if not has_data():
        return pd.DataFrame(columns=["date", "series_id", "value"]), pd.DataFrame()
    return _load_fred(_data_mtime())
