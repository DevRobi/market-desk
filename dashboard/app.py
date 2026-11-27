"""Market Desk dashboard.

    streamlit run dashboard/app.py

Equity desk is the default page; the macro chart pack is a separate page.
The dashboard only reads the DuckDB warehouse; `python -m marketdesk run`
(or the sidebar button) is what writes it.
"""
from __future__ import annotations

import subprocess
import sys

import streamlit as st

from common import REPO_URL, ROOT, SNAPSHOT_DISABLED, data, has_data, snapshot_as_of
from marketdesk.config import DEMO

st.set_page_config(page_title="Market Desk", page_icon=":material/monitoring:", layout="wide",
                   initial_sidebar_state="collapsed")

pages = st.navigation(
    [
        st.Page("app_pages/equity_desk.py", title="Equity desk", icon=":material/candlestick_chart:", default=True),
        st.Page("app_pages/portfolio.py", title="Portfolio & watchlist", icon=":material/account_balance_wallet:"),
        st.Page("app_pages/macro_pack.py", title="Macro chart book", icon=":material/public:"),
        st.Page("app_pages/data_health.py", title="Data health", icon=":material/fact_check:"),
    ],
    position="top",
)

with st.sidebar:
    st.subheader("Pipeline")
    if st.button("Refresh data", icon=":material/refresh:", width="stretch", disabled=DEMO,
                 help=SNAPSHOT_DISABLED if DEMO else "Runs fetch → load → check → report (last month of bars)"):
        with st.status("Running pipeline…") as status:
            proc = subprocess.run([sys.executable, "-m", "marketdesk", "run", "--period", "1mo"],
                                  cwd=ROOT, capture_output=True, text=True)
            st.code((proc.stderr or proc.stdout)[-2500:], language="text")
            ok = proc.returncode == 0
            status.update(label="Pipeline finished" if ok else "Pipeline failed", state="complete" if ok else "error")
        st.cache_data.clear()
    if has_data():
        prices, _, checks_df, ingest_df = data()
        sev = set(checks_df["severity"]) if not checks_df.empty else set()
        label, color = (("Data: failures", "red") if "FAIL" in sev else ("Data: warnings", "orange") if "WARN" in sev
                        else ("Data OK", "green"))
        st.badge(label, color=color)
        if not ingest_df.empty:
            st.caption(f"Last load {ingest_df['received_at'].max():%Y-%m-%d %H:%M} · latest bar "
                       f"{prices['date'].max():%Y-%m-%d} · {prices['symbol'].nunique()} series")

if DEMO:
    st.info(f"Live snapshot of my local app, data as of {snapshot_as_of() or 'the last export'}. "
            f"Code: [{REPO_URL}](https://{REPO_URL})", icon=":material/photo_camera:")

pages.run()
