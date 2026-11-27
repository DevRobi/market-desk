import altair as alt
import pandas as pd
import streamlit as st

from common import data, fmt_chg, fmt_level, line_chart, market_table, settings, snap
from marketdesk import analytics
from marketdesk.config import HOLDINGS, WATCHLIST

st.title("Equity desk")
prices, allp, _, _ = data()
eq = snap("equity")
by = eq.set_index("symbol")

# ---- headline tiles ---------------------------------------------------------
TILES = ["^GSPC", "^NDX", "^RUT", "^STOXX50E", "^N225", "^VIX"]
with st.container(horizontal=True):
    for sym in TILES:
        if sym not in by.index or pd.isna(by.loc[sym, "last"]):
            continue
        r = by.loc[sym]
        is_ratio = "/" in sym
        st.metric(
            "Breadth (RSP/SPY), 1M" if is_ratio else r["name"],
            f"{r['chg_1m']:+.2%}" if is_ratio else fmt_level(r["last"]),
            None if is_ratio else fmt_chg(r["chg_1d"]),
            delta_color="inverse" if sym == "^VIX" else "normal",
            chart_data=r["spark"][-40:], chart_type="line", border=True,
            help="Equal-weight vs cap-weight S&P 500 over one month: negative = narrow, mega-cap-led market" if is_ratio else None,
        )

unusual = analytics.unusual_moves(eq[~eq["symbol"].str.contains("/")])
if not unusual.empty:
    st.warning(
        ", ".join(f"**{r['name']}** {fmt_chg(r['chg_1d'])} ({r['z_1d']:+.1f}σ)" for r in unusual.head(8).to_dict("records")),
        title="Moves outside the normal range (≥ 2σ of each name's 60-day volatility)", icon=":material/bolt:",
    )

# ---- holdings & watchlist ---------------------------------------------------
with st.container(border=True):
    st.subheader("Holdings")
    market_table(eq[eq["group"] == HOLDINGS], "Holdings snapshot", link=True, extra_cols=("z_1d",))
with st.container(border=True):
    st.subheader("Watchlist")
    wl = eq[eq["group"] == WATCHLIST].merge(
        pd.DataFrame([{"symbol": w.symbol, "note": w.note} for w in settings.watchlist]), on="symbol", how="left")
    market_table(wl, "Watchlist snapshot", link=True, extra_cols=("z_1d", "note"))

# ---- sectors and style ------------------------------------------------------
window = st.segmented_control("Window", ["1W", "1M", "3M", "YTD"], default="1M", key="rel_window")
key = {"1W": "1w", "1M": "1m", "3M": "3m", "YTD": "ytd"}[window or "1M"]
rel = analytics.relative_to(eq, "SPY")

left, right = st.columns([3, 2])
with left.container(border=True):
    st.markdown(f"**US sectors vs S&P 500 (SPY), {window or '1M'}**")
    sec = rel[rel["group"] == "US sectors"][["name", f"rel_{key}", f"chg_{key}"]].dropna()
    sec = sec.rename(columns={f"rel_{key}": "rel", f"chg_{key}": "abs"})
    bars = (
        alt.Chart(sec)
        .mark_bar(cornerRadiusEnd=3, height=14)
        .encode(
            x=alt.X("rel:Q", title="Excess return vs SPY", axis=alt.Axis(format="+.1%")),
            y=alt.Y("name:N", sort="-x", title=None),
            color=alt.condition("datum.rel >= 0", alt.value("#34D399"), alt.value("#F87171")),
            tooltip=[alt.Tooltip("name:N", title="Sector"), alt.Tooltip("rel:Q", title="vs SPY", format="+.2%"),
                     alt.Tooltip("abs:Q", title="Absolute", format="+.2%")],
        )
        .properties(height=330)
    )
    st.altair_chart(bars, alt="Sector performance relative to the S&P 500")

with right.container(border=True):
    st.markdown("**Style and factor ratios** (rising = left side outperforming)")
    ratios = eq[eq["symbol"].str.contains("/")][["name", "chg_1w", "chg_1m", "chg_3m", "chg_ytd", "spark"]].copy()
    for c in ["chg_1w", "chg_1m", "chg_3m", "chg_ytd"]:
        ratios[c] = ratios[c] * 100
    st.dataframe(
        ratios, hide_index=True, alt="Style ratio changes",
        column_config={"name": "Ratio", **{c: st.column_config.NumberColumn(c[4:].upper(), format="%+.1f%%")
                                          for c in ["chg_1w", "chg_1m", "chg_3m", "chg_ytd"]},
                       "spark": st.column_config.LineChartColumn("3 months")},
    )
    factors = rel[(rel["group"] == "US style and factors") & ~rel["symbol"].str.contains("/")][["name", f"rel_{key}"]].dropna()
    factors = factors[~factors["name"].str.contains("cap weight") & ~factors["name"].str.contains("/")]
    factors[f"rel_{key}"] = factors[f"rel_{key}"] * 100
    st.dataframe(factors, hide_index=True, alt="Factor ETFs vs SPY",
                 column_config={"name": "Factor ETF", f"rel_{key}": st.column_config.NumberColumn(
                     f"vs SPY, {window or '1M'}", format="%+.2f%%")})

with st.container(border=True):
    st.subheader("Global indices")
    market_table(eq[eq["group"] == "Global indices"], "Global equity indices")

# ---- chart explorer ---------------------------------------------------------
with st.container(border=True):
    st.subheader("Chart")
    fetched = [i for i in settings.section("equity") if "/" not in i.symbol]
    names = {f"{i.name} ({i.symbol})": i for i in fetched}
    c1, c2 = st.columns([3, 2], vertical_alignment="bottom")
    pick = c1.selectbox("Instrument", list(names), index=0)
    span = c2.segmented_control("Range", ["3M", "6M", "1Y", "2Y"], default="1Y", key="span")
    inst = names[pick]
    s = prices[prices["symbol"] == inst.symbol].set_index("date")["close"].sort_index()
    if s.empty:
        st.info("No data for this instrument yet.")
    else:
        frame = pd.DataFrame({"Close": s, "50-day avg": s.rolling(50).mean(), "200-day avg": s.rolling(200).mean()})
        months = {"3M": 3, "6M": 6, "1Y": 12, "2Y": 24}[span or "1Y"]
        frame = frame.loc[s.index.max() - pd.DateOffset(months=months):].reset_index()
        frame = frame.melt("date", var_name="Series", value_name="Value")
        st.altair_chart(line_chart(frame, inst.name), alt=f"{inst.name} price with 50 and 200-day averages")
