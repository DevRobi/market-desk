import pandas as pd
import streamlit as st

from common import data, settings
from marketdesk import analytics

st.title("Data health")
st.caption("What the latest pipeline run checked. FAIL = don't use the number until someone looks; "
           "WARN = probably fine (exchange holiday, real market move) but worth a glance.")

prices, _, check_df, ingest_df = data()

if check_df.empty:
    st.info("No checks stored yet. Run `python -m marketdesk check`.")
else:
    with st.container(horizontal=True):
        for sev in ("FAIL", "WARN", "PASS"):
            st.metric(sev, int((check_df["severity"] == sev).sum()), border=True)
    st.dataframe(
        check_df[["severity", "check_name", "symbol", "detail"]], hide_index=True, alt="Data check results",
        column_config={"severity": "Severity", "check_name": "Check", "symbol": "Symbol",
                       "detail": st.column_config.TextColumn("Detail", width="large")},
    )

st.subheader("File loads")
st.dataframe(
    ingest_df[["received_at", "file", "status", "rows_in", "rows_loaded", "rows_rejected", "message"]],
    hide_index=True, alt="Ingest log",
    column_config={"received_at": st.column_config.DatetimeColumn("Received", format="YYYY-MM-DD HH:mm"),
                   "message": st.column_config.TextColumn("Notes", width="large")},
)

st.subheader("Latest bar by series")
latest = analytics.snapshot(prices, settings.instruments())[["group", "name", "symbol", "last_date"]]
latest = latest.sort_values("last_date")
st.dataframe(latest, hide_index=True, alt="Latest bar date per series",
             column_config={"last_date": st.column_config.DateColumn("Latest bar")})
