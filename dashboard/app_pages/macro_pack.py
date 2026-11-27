"""Macro chart book: a scorecard of the whole economy, then ~140 charts by theme with recession shading."""
import altair as alt
import pandas as pd
import streamlit as st

from common import data, fred_data
from marketdesk import fred, macro

st.title("Macro chart book")

charts = macro.load_catalog()
prices, _, _, _ = data()
fred_obs, fred_meta = fred_data()


@st.cache_data(ttl="10m", show_spinner="Building charts…")
def build(prices_key, fred_key):
    series = macro.build(charts, prices, fred_obs)
    return series, macro.scorecard(charts, series), macro.recessions(fred_obs)


series, card, recessions = build((len(prices), str(prices["date"].max()) if not prices.empty else ""),
                                  (len(fred_obs), str(fred_obs["date"].max()) if not fred_obs.empty else ""))
have = int((card["status"] == "ok").sum()) if not card.empty else 0
missing_fred = fred_obs.empty
st.caption(f"{have} of {len(charts)} charts have data · market series from Yahoo Finance, economic series from "
           f"FRED (St. Louis Fed) · grey bands mark NBER recessions")
if missing_fred:
    st.warning("Economic data (FRED) isn't loaded yet, so inflation, labour, growth, housing, credit-spread and Fed "
               "charts are empty. Get a free key at fredaccount.stlouisfed.org/apikeys, add `FRED_API_KEY=...` to "
               "`market-desk/.env`, then run `python -m marketdesk macro` (or Refresh data).",
               icon=":material/key:", title="FRED key needed")

names = macro.themes(charts)
c1, c2, c3 = st.columns([5, 2, 1], vertical_alignment="bottom")
with_data = [t for t in names if not card.empty and ((card["theme"] == t) & (card["status"] == "ok")).any()]
chosen = c1.pills("Themes", names, selection_mode="multi", default=(with_data or names)[:3], key="macro_themes")
span = c2.segmented_control("Range", ["1Y", "3Y", "5Y", "10Y", "Max"], default="5Y", key="macro_span")
per_row = c3.selectbox("Per row", [2, 3, 4], index=1, key="macro_per_row")
years = {"1Y": 1, "3Y": 3, "5Y": 5, "10Y": 10, "Max": 100}[span or "5Y"]
chosen = chosen or names[:1]

# ---- scorecard -----------------------------------------------------------------------
with st.container(border=True):
    st.subheader("Economy at a glance")
    st.caption("Latest reading, change over 1/3/12 months (in the chart's own units) and where today sits in its "
               "own 10-year range (0% = lowest, 100% = highest; shorter where less history exists).")
    view = card[card["theme"].isin(chosen) & (card["status"] == "ok")] if not card.empty else card
    if view.empty:
        st.info("No data for the selected themes yet.", icon=":material/info:")
    else:
        table = view[["theme", "name", "unit", "date", "last", "chg_1m", "chg_3m", "chg_1y", "percentile", "since", "spark"]].copy()
        table["date"] = pd.to_datetime(table["date"]).dt.date
        table["since"] = pd.to_datetime(table["since"]).dt.year
        st.dataframe(
            table, hide_index=True, alt="Macro scorecard", height=min(38 * len(table) + 40, 700),
            column_config={
                "theme": "Theme", "name": st.column_config.TextColumn("Series", width="large"), "unit": "Unit",
                "date": st.column_config.DateColumn("As of"),
                "last": st.column_config.NumberColumn("Latest", format="%.2f"),
                "chg_1m": st.column_config.NumberColumn("1M chg", format="%+.2f"),
                "chg_3m": st.column_config.NumberColumn("3M chg", format="%+.2f"),
                "chg_1y": st.column_config.NumberColumn("1Y chg", format="%+.2f"),
                "percentile": st.column_config.ProgressColumn("10-yr percentile", min_value=0, max_value=100, format="%.0f%%"),
                "since": st.column_config.NumberColumn("Pctile since", format="%d",
                                                       help="Start of the data behind the percentile; FRED carries only ~3 years of ICE credit spreads"),
                "spark": st.column_config.LineChartColumn("Recent trend", width="medium"),
            },
        )

# ---- chart book --------------------------------------------------------------------
def small_chart(s: pd.Series, unit: str, show_ma: bool) -> alt.LayerChart:
    start = s.index.max() - pd.DateOffset(years=years)
    view = s.loc[start:]
    frame = pd.DataFrame({"date": view.index, "value": view.to_numpy()})
    layers = []
    bands = [(max(a, start), b) for a, b in recessions if b >= start]
    if bands:
        rect = pd.DataFrame(bands, columns=["start", "end"])
        layers.append(alt.Chart(rect).mark_rect(color="#94A3B8", opacity=0.18).encode(x="start:T", x2="end:T"))
    if show_ma and len(s) > 200:
        ma = s.rolling(200).mean().reindex(view.index)
        layers.append(alt.Chart(pd.DataFrame({"date": view.index, "ma": ma.to_numpy()})).mark_line(
            strokeWidth=1, strokeDash=[3, 3], color="#94A3B8").encode(x="date:T", y="ma:Q"))
    zero = frame["value"].min() < 0 < frame["value"].max()
    if zero:
        layers.append(alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#64748B", strokeWidth=1).encode(y="y:Q"))
    layers.append(alt.Chart(frame).mark_line(strokeWidth=1.8, color="#60A5FA").encode(
        x=alt.X("date:T", title=None, axis=alt.Axis(format="%b %y" if years <= 3 else "%Y", labelOverlap=True, tickCount=5)),
        y=alt.Y("value:Q", title=None, scale=alt.Scale(zero=False), axis=alt.Axis(tickCount=4, minExtent=46)),
        tooltip=[alt.Tooltip("date:T", title="Date"), alt.Tooltip("value:Q", title=unit or "Value", format=",.2f")],
    ))
    return alt.layer(*layers).properties(height=170)


by_id = {r["id"]: r for r in card.to_dict("records")} if not card.empty else {}
for theme in chosen:
    st.subheader(theme)
    items = [c for c in charts if c.theme == theme]
    cols = st.columns(per_row)
    for i, chart in enumerate(items):
        s = series.get(chart.id, pd.Series(dtype=float))
        row = by_id.get(chart.id, {})
        with cols[i % per_row].container(border=True):
            if s.empty:
                st.markdown(f"**{chart.name}**")
                st.caption(("Needs FRED key" if any(src == "FRED" for src, _ in chart.refs) and missing_fred else "No data yet")
                           + f" · {chart.why}")
                continue
            last = row.get("last")
            chg = row.get("chg_1y")
            st.markdown(f"**{chart.name}**  \n{last:,.2f} {chart.unit} · 1Y {chg:+,.2f}" if last is not None and pd.notna(chg)
                        else f"**{chart.name}**")
            is_market = all(src == "Y" for src, _ in chart.refs) and chart.transform == "level"
            st.altair_chart(small_chart(s, chart.unit, show_ma=is_market), alt=f"{chart.name}, {span}")
            st.caption(chart.why + (" · dashed: 200-day average" if is_market and len(s) > 200 else ""))
