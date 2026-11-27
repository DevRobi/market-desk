"""Portfolio & watchlist: edit holdings and watchlist, track P&L, and chart every name with 10/50/200-day averages."""
import altair as alt
import pandas as pd
import streamlit as st

from common import ROOT, SNAPSHOT_DISABLED, data, money
from marketdesk import analytics, book, ingest
from marketdesk.config import DEMO, load_settings

st.title("Portfolio & watchlist")

settings = load_settings()  # re-read every run so saved edits show immediately
prices, _, _, _ = data()
have = set(prices["symbol"]) if not prices.empty else set()
POSITIONS = ROOT / "config" / "positions.csv"
WATCHLIST = ROOT / "config" / "watchlist.csv"


def save_and_fetch(kind: str, rows: pd.DataFrame) -> None:
    """Validate and save, then pull prices for any symbol the warehouse doesn't have yet."""
    if DEMO:  # no server to write config or fetch prices; the editors stay usable for a look
        st.info(f"Saving is {SNAPSHOT_DISABLED[0].lower()}{SNAPSHOT_DISABLED[1:]}", icon=":material/lock:")
        return
    records = rows.to_dict("records")
    try:
        with st.spinner("Saving and looking up new tickers…"):
            if kind == "positions":
                book.save_positions(POSITIONS, records)
            else:
                book.save_watchlist(WATCHLIST, records, held=[p.symbol for p in settings.positions])
        fresh = load_settings()
        missing = [s for s in fresh.symbols() if s not in have]
        if missing:
            with st.spinner(f"Fetching price history for {', '.join(missing)}…"):
                ingest.refresh_symbols(fresh, missing)
        st.cache_data.clear()
        st.toast("Saved" + (f" · prices loaded for {', '.join(missing)}" if missing else ""), icon=":material/check:")
        st.rerun()
    except book.BookError as exc:
        st.error(str(exc), icon=":material/error:")


# ---- holdings & P&L ----------------------------------------------------------
pos = analytics.positions_view(prices, settings)
if not pos.empty:
    totals = analytics.portfolio_totals(pos)
    with st.container(horizontal=True):
        st.metric("Market value", f"${totals['mv_usd']:,.0f}", border=True)
        st.metric("Day P&L", money(totals["day_pnl_usd"]), f"{totals['day_chg']:+.2%}", border=True)
        st.metric("Unrealized P&L", money(totals["unrealized_usd"]), f"{totals['return_on_cost']:+.1%} on cost", border=True)
        st.metric("Positions", totals["positions"], border=True)

with st.container(border=True):
    st.subheader("Holdings")
    if pos.empty:
        st.info("No holdings yet. Add them below.", icon=":material/info:")
    else:
        show = pos[["name", "symbol", "currency", "quantity", "cost_basis", "last", "day_chg", "day_pnl_usd",
                    "mv_usd", "weight", "return_local", "unrealized_usd"]].copy()
        for c in ["day_chg", "weight", "return_local"]:
            show[c] = show[c] * 100
        st.dataframe(
            show, hide_index=True, alt="Holdings marked to market",
            column_config={
                "name": "Position", "symbol": "Ticker", "currency": "Ccy",
                "quantity": st.column_config.NumberColumn("Qty", format="localized"),
                "cost_basis": st.column_config.NumberColumn("Cost / sh", format="localized"),
                "last": st.column_config.NumberColumn("Last", format="localized"),
                "day_chg": st.column_config.NumberColumn("1D", format="%+.2f%%"),
                "day_pnl_usd": st.column_config.NumberColumn("Day P&L $", format="%+,.0f"),
                "mv_usd": st.column_config.NumberColumn("Value $", format="%,.0f"),
                "weight": st.column_config.NumberColumn("Weight", format="%.1f%%"),
                "return_local": st.column_config.NumberColumn("Return", format="%+.1f%%"),
                "unrealized_usd": st.column_config.NumberColumn("Unrealized $", format="%+,.0f"),
            },
        )
        st.caption("Return is in the listing currency; $ figures convert at today's FX. London (GBp) prices and costs are in pence.")
    with st.expander("Edit holdings", icon=":material/edit:", expanded=pos.empty):
        current = pd.DataFrame([vars(p) for p in settings.positions], columns=book.POSITION_FIELDS)
        edited = st.data_editor(
            current, num_rows="dynamic", hide_index=True, key="edit_positions", width="stretch",
            column_config={
                "symbol": st.column_config.TextColumn("Ticker", required=True, help="Yahoo symbol, e.g. AAPL, ASML.AS, 7974.T, RR.L"),
                "name": st.column_config.TextColumn("Name", help="Leave blank to look it up"),
                "quantity": st.column_config.NumberColumn("Quantity", min_value=0.0, required=True),
                "cost_basis": st.column_config.NumberColumn("Cost per share", min_value=0.0, required=True,
                                                            help="In the quote currency (pence for London GBp listings)"),
                "currency": st.column_config.TextColumn("Currency", help="Leave blank to look it up (USD, EUR, JPY, GBp…)"),
            },
        )
        if st.button("Save holdings", icon=":material/save:", type="primary", key="save_positions"):
            save_and_fetch("positions", edited)

# ---- watchlist -----------------------------------------------------------------
with st.container(border=True):
    st.subheader("Watchlist")
    with st.expander("Edit watchlist", icon=":material/edit:", expanded=not settings.watchlist):
        current = pd.DataFrame([vars(w) for w in settings.watchlist], columns=book.WATCH_FIELDS)
        edited = st.data_editor(
            current, num_rows="dynamic", hide_index=True, key="edit_watchlist", width="stretch",
            column_config={"symbol": st.column_config.TextColumn("Ticker", required=True),
                           "name": st.column_config.TextColumn("Name", help="Leave blank to look it up"),
                           "note": st.column_config.TextColumn("Note", width="large")},
        )
        if st.button("Save watchlist", icon=":material/save:", type="primary", key="save_watchlist"):
            save_and_fetch("watchlist", edited)

# ---- trend table -----------------------------------------------------------------
names = {p.symbol: p.name for p in settings.positions} | {w.symbol: w.name for w in settings.watchlist}
groups = {p.symbol: "Holding" for p in settings.positions} | {w.symbol: "Watchlist" for w in settings.watchlist if w.symbol not in {p.symbol for p in settings.positions}}
status = analytics.ma_status(prices, list(names))
if not status.empty:
    status.insert(0, "name", status["symbol"].map(names))
    status.insert(1, "list", status["symbol"].map(groups))
    show = status[[c for c in ["name", "symbol", "list", "last", "vs_ma10", "vs_ma50", "vs_ma200", "trend", "cross"] if c in status]].copy()
    for c in ("vs_ma10", "vs_ma50", "vs_ma200"):
        if c in show:
            show[c] = show[c] * 100
    with st.container(border=True):
        st.subheader("Trend vs moving averages")
        st.dataframe(show, hide_index=True, alt="Distance from 10, 50 and 200-day moving averages",
                     column_config={"name": "Company", "symbol": "Ticker", "list": "List",
                                    "last": st.column_config.NumberColumn("Last", format="localized"),
                                    "vs_ma10": st.column_config.NumberColumn("vs 10-day", format="%+.1f%%"),
                                    "vs_ma50": st.column_config.NumberColumn("vs 50-day", format="%+.1f%%"),
                                    "vs_ma200": st.column_config.NumberColumn("vs 200-day", format="%+.1f%%"),
                                    "trend": "Trend", "cross": "Recent cross"})

# ---- charts ------------------------------------------------------------------------
st.subheader("Charts · 10, 50 and 200-day moving averages")
with st.container(horizontal=True, vertical_alignment="bottom"):
    which = st.segmented_control("Show", ["All", "Holdings", "Watchlist"], default="All", key="chart_which")
    span = st.segmented_control("Range", ["3M", "6M", "1Y", "2Y"], default="1Y", key="chart_span")
months = {"3M": 3, "6M": 6, "1Y": 12, "2Y": 24}[span or "1Y"]
chosen = [s for s, g in groups.items() if (which or "All") == "All" or g == ("Holding" if which == "Holdings" else "Watchlist")]
COLORS = alt.Scale(domain=["Close", "10-day", "50-day", "200-day"], range=["#E2E8F0", "#34D399", "#FBBF24", "#F87171"])

cols = st.columns(2)
for i, sym in enumerate(chosen):
    series = prices.loc[prices["symbol"] == sym].set_index("date")["close"] if not prices.empty else pd.Series(dtype=float)
    with cols[i % 2].container(border=True):
        row = status.loc[status["symbol"] == sym].iloc[0] if not status.empty and (status["symbol"] == sym).any() else None
        head = f"**{names.get(sym, sym)}** · {sym} · {groups.get(sym, '')}"
        if row is not None and pd.notna(row.get("last")):
            head += f"  \n{row['last']:,.2f} · {row['trend']}" + (f" · {row['cross']}" if row.get("cross") else "")
        st.markdown(head)
        if series.empty:
            st.caption("No price data yet.")
            continue
        frame = analytics.moving_averages(series)  # averages use full history, then the view is cut
        frame = frame.loc[frame.index.max() - pd.DateOffset(months=months):].reset_index()
        frame = frame.rename(columns={frame.columns[0]: "date"}).melt("date", var_name="Series", value_name="Value").dropna()
        chart = (
            alt.Chart(frame)
            .mark_line()
            .encode(
                x=alt.X("date:T", title=None, axis=alt.Axis(format="%b %y", labelOverlap=True)),
                y=alt.Y("Value:Q", title=None, scale=alt.Scale(zero=False), axis=alt.Axis(minExtent=48)),
                color=alt.Color("Series:N", scale=COLORS, legend=alt.Legend(orient="top", title=None)),
                strokeWidth=alt.condition("datum.Series == 'Close'", alt.value(2), alt.value(1.4)),
                tooltip=[alt.Tooltip("date:T", title="Date"), "Series:N", alt.Tooltip("Value:Q", format=",.2f")],
            )
            .properties(height=260)
        )
        st.altair_chart(chart, alt=f"{names.get(sym, sym)} price with 10, 50 and 200-day moving averages")
