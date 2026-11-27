"""Command line.

    python -m marketdesk fetch     # vendor role: write a drop into data/inbox
    python -m marketdesk load      # pipeline: inbox -> DuckDB (+ archive/quarantine)
    python -m marketdesk check     # run data checks, store results, exit 1 on FAIL
    python -m marketdesk report    # EOD HTML + Excel into data/reports
    python -m marketdesk run       # all of the above, the scheduled job
"""
from __future__ import annotations

import argparse
import logging
import sys
import uuid
from datetime import date

from . import analytics, checks, ingest, report
from .config import load_settings
from .store import connect, ingest_history, load_prices, save_checks

log = logging.getLogger("marketdesk")


def setup_logging(settings) -> None:
    settings.ensure_dirs()
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(), logging.FileHandler(settings.logs_dir / "marketdesk.log")):
        h.setFormatter(fmt)
        root.addHandler(h)
    logging.getLogger("yfinance").setLevel(logging.WARNING)


def macro_checks(con, as_of: date) -> list:
    """FRED release freshness, judged against each series' own frequency."""
    from . import fred, macro
    obs, meta = fred.load(con), fred.meta(con)
    wanted = set(macro.fred_ids(macro.load_catalog()))
    obs = obs[obs["series_id"].isin(wanted)] if not obs.empty else obs  # series dropped from the catalog aren't judged
    if obs.empty:
        return [checks.CheckResult("macro_freshness", "WARN", "", "no FRED data loaded yet (add FRED_API_KEY to .env)")]
    late = fred.freshness(obs, meta, as_of)
    out = [checks.CheckResult("macro_freshness", r["severity"], "FRED:" + r["series_id"], r["detail"]) for r in late]
    return out or [checks.CheckResult("macro_freshness", "PASS", "", f"{obs['series_id'].nunique()} FRED series current for their release schedule")]


def cmd_macro(settings) -> None:
    from . import fred, macro
    if not fred.api_key():
        log.warning("FRED skipped: no FRED_API_KEY (free at https://fredaccount.stlouisfed.org/apikeys); add it to .env")
        return
    ids = macro.fred_ids(macro.load_catalog())
    with connect(settings.db_path) as con:
        result = fred.refresh(con, ids, progress=lambda m: None)
    log.info("FRED: %d series, %d observations loaded, %d failed", result["series"], result["observations_loaded"], len(result["failed"]))
    for sid, err in result["failed"].items():
        log.warning("FRED %s: %s", sid, err)


def cmd_check(settings, as_of: date):
    with connect(settings.db_path) as con:
        prices = load_prices(con)
        pos = analytics.positions_view(prices, settings)
        results = checks.run_all(prices, settings.instruments(), as_of, pos)
        results += macro_checks(con, as_of)
        save_checks(con, uuid.uuid4().hex[:12], as_of, results)
    status = checks.overall_status(results)
    for r in results:
        if r.severity != "PASS":
            log.warning("[%s] %s %s: %s", r.severity, r.check, r.symbol, r.detail)
    log.info("data status %s (%d results)", status, len(results))
    return status, results


def cmd_report(settings, as_of: date, results=None):
    with connect(settings.db_path) as con:
        prices = load_prices(con)
        hist = ingest_history(con)
    allin = settings.instruments() + [d.as_instrument() for d in settings.derived]
    snap = analytics.snapshot(analytics.with_derived(prices, settings), allin)
    pos = analytics.positions_view(prices, settings)
    if results is None:
        results = checks.run_all(prices, settings.instruments(), as_of, pos)
    ctx = report.build_context(
        snap, pos, analytics.portfolio_totals(pos), results, hist, as_of, analytics.unusual_moves(snap)
    )
    html = report.render_html(ctx, settings.reports_dir / f"eod_{as_of:%Y%m%d}.html")
    xlsx = report.write_excel(snap, pos, results, settings.reports_dir / f"eod_{as_of:%Y%m%d}.xlsx")
    log.info("wrote %s and %s", html, xlsx)
    return html, xlsx


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="marketdesk")
    parser.add_argument("command", choices=["fetch", "load", "macro", "check", "report", "run"])
    parser.add_argument("--period", default="2y", help="history to request on fetch (e.g. 5d, 1mo, 2y)")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    args = parser.parse_args(argv)

    settings = load_settings()
    setup_logging(settings)
    try:
        if args.command in ("fetch", "run"):
            ingest.fetch_drop(settings, period=args.period)
        if args.command in ("macro", "run"):
            cmd_macro(settings)
        if args.command in ("load", "run"):
            for r in ingest.load_inbox(settings):
                log.info("%s -> %s %s", r.file, r.status, r.message)
        status, results = "PASS", None
        if args.command in ("check", "run"):
            status, results = cmd_check(settings, args.as_of)
        if args.command in ("report", "run"):
            cmd_report(settings, args.as_of, results)
    except Exception:
        log.exception("marketdesk %s failed", args.command)
        return 2
    return 1 if args.command == "check" and status == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
