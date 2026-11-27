# Market Desk

> **Live snapshot:** [https://devrobi.github.io/demo/market-desk/](https://devrobi.github.io/demo/market-desk/) (the real frontend on frozen data, no backend needed) · **All projects:** [https://devrobi.github.io](https://devrobi.github.io)

**An equity-focused morning dashboard, a vendor-file → clean-dataset pipeline, data-feed checks and an automated end-of-day report, in one small Python project.**

I built this to replace the 20 minutes I spent every morning clicking through browser tabs before looking at my own names. It answers four questions in order:

1. **How are my holdings and watchlist doing, and is anything moving abnormally?** (Equity desk)
2. **What are sectors, styles and global indices doing relative to the S&P?** (Equity desk)
3. **What is the macro backdrop?** Rates, curve, dollar, commodities, credit and crypto, as a scannable chart book. (Macro chart pack, a separate page)
4. **Can I trust today's numbers?** (Data health, plus checks in the report)

| Equity desk | Macro chart pack |
|---|---|
| ![Equity desk](docs/equity_desk.jpg) | ![Macro chart pack](docs/macro_pack.jpg) |

| End-of-day report (HTML, email-safe) | Data health |
|---|---|
| ![EOD report](docs/eod_report.jpg) | ![Data health](docs/data_health.jpg) |

## Live snapshot (runs in the browser)

**[devrobi.github.io/demo/market-desk](https://devrobi.github.io/demo/market-desk/)** runs this same dashboard code
with [stlite](https://github.com/whitphx/stlite) (Streamlit on Pyodide/WebAssembly), against a frozen copy of the data.
No server: the first load takes 10-30 s while Python starts in the browser.

In the browser (`sys.platform == "emscripten"`, or `MARKETDESK_DEMO=1` locally) the dashboard reads a Parquet snapshot
instead of DuckDB, and refresh, Yahoo/FRED fetches and saving holdings are disabled.

```bash
make demo-snapshot                         # data/marketdesk.duckdb (read-only) -> snapshot/*.parquet (~3 MB)
make demo DEMO_OUT=../showcase/demo/market-desk
python3 -m http.server -d build/demo       # default DEMO_OUT; it will not load from file://
```

## How it works

```
 Yahoo Finance ──fetch──▶ data/inbox/prices_<ts>.csv  + .manifest.json   (plays the "vendor drop")
                                   │
                                load│  manifest check (row count, checksum, expected symbols)
                                   │  schema check ──fail──▶ data/quarantine/
                                   │  clean: types, dedupe (keep vendor correction), reject rows w/ reason
                                   ▼
                     DuckDB  data/marketdesk.duckdb
                     prices · ingest_log · rejects · check_results · latest_prices (view)
                                   │
                    ┌──────────────┼───────────────────────────┐
                 check           report                     dashboard
     freshness, completeness,   EOD HTML + Excel        Streamlit: Equity desk,
     history depth, future      (holdings first,        Portfolio, Macro chart pack,
     dates, OHLC sanity,        macro last)             Data health
     outlier moves, frozen
     series, portfolio recon
```

The fetch step and the pipeline are deliberately separate. The loader doesn't know where files come from, so replacing Yahoo with a real vendor SFTP drop only changes `fetch`.

**Data checks**: each one returns PASS, WARN or FAIL, is stored per run, and appears in the report and dashboard.

| Check | Catches |
|---|---|
| `freshness` | feed is late: trading days missed since the last bar (crypto uses calendar days) |
| `completeness` | a symbol missing entirely; holes inside the history |
| `history_depth` | vendor sent a stub instead of a history |
| `future_dates` | bars dated after the as-of date (bad date field) |
| `ohlc_consistency` | high < low, close outside the day's range, non-positive prices (yields exempt) |
| `outlier_moves` | moves > 6σ of the name's own volatility: bad tick or missed split |
| `stale_values` | close unchanged for 5 bars: vendor stopped updating |
| `portfolio_reconciliation` | every position priced and FX-converted; MV = cost + unrealized; weights sum to 100% |

Also handled: yields are shown in **basis points**, not percent changes. London listings are quoted in **pence** (GBp ÷ 100). Non-USD holdings convert through FX pairs, which are fetched automatically.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
make run          # fetch → load → check → report  (writes data/reports/eod_YYYYMMDD.html/.xlsx)
make dashboard    # http://localhost:8601
make test         # 48 tests, no network
```

Query the warehouse directly: `duckdb data/marketdesk.duckdb "select * from latest_prices"`.

**Your own names**: edit `config/positions.csv` (holdings) and `config/watchlist.csv`. The ones included are a **sample portfolio**. Edit `config/universe.yaml` to change indices, sectors and the macro series, including derived spreads and ratios such as `10Y − 3M` or `copper / gold`.

**Schedule it** (weekdays 07:00): `cp ops/com.marketdesk.daily.plist ~/Library/LaunchAgents/ && launchctl load ~/Library/LaunchAgents/com.marketdesk.daily.plist`. `python -m marketdesk check` exits 1 on any FAIL, so a scheduler or CI can alert on it.

Holdings and watchlist names link to their **tear sheet** ([Equity Tear Sheets](https://github.com/DevRobi/equity-tearsheets), my fundamentals app, `VALUELINE_URL`) for the next step, valuation.

## What went wrong, and what I'd do differently

- **Yahoo's CSI 300 history is one bar.** `000300.SS` returned only the latest day, so 1M/YTD/52-week figures would have been computed on nothing. My first completeness check only looked for gaps, so it passed. I added `history_depth`, which caught it, and swapped in the Shanghai Composite. Lesson: test the check against the failure you actually expect, not the one that's easy to write.
- **Time zones make "today" ambiguous.** At 10pm New York time, Tokyo, Hong Kong and FX already have tomorrow's bar and US futures don't. Freshness and future-date checks need a one-day tolerance, and "1D change" means different calendar days for different rows. A production version should store the bar's exchange time zone.
- **No exchange holiday calendar.** Chinese New Year shows up as a 6-day gap WARN. That's acceptable (it says "holiday?"), but `pandas_market_calendars` would turn it into a PASS.
- **Cost is converted at today's FX**, so USD P&L excludes currency moves since entry. A real book needs trade-date FX.
- **Yahoo is unofficial and delayed.** It's fine for my own morning read, not for a fund. The vendor-drop design is there so swapping the source is a one-function change.
- **DuckDB 2.0 tripped me up**: a half-read query result blocks the connection. Every query now reads its result fully.
