"""Export a frozen Parquet snapshot of the warehouse for the static in-browser demo.

    python scripts/export_demo_snapshot.py                       # data/marketdesk.duckdb -> snapshot/
    python scripts/export_demo_snapshot.py --db path/to/marketdesk.duckdb --out snapshot

Opens DuckDB read-only. Writes prices for every instrument the config needs (universe, holdings, watchlist,
FX helpers, macro-book Yahoo series), the FRED observations config/macro.yaml uses plus USREC, FRED metadata,
the latest check run and the recent ingest log. Rerun any time; files are overwritten.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from marketdesk import macro, snapshot  # noqa: E402
from marketdesk.config import load_settings  # noqa: E402
from marketdesk.store import connect  # noqa: E402

BUDGET_MB = 25


def main(argv=None) -> int:
    settings = load_settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=settings.db_path, help="DuckDB warehouse (opened read-only)")
    ap.add_argument("--out", type=Path, default=ROOT / "snapshot", help="output directory")
    ap.add_argument("--ohlc-years", type=float, default=2.0, help="keep open/high/low/volume for this many years")
    ap.add_argument("--price-years", type=float, default=None, help="trim price history (default: keep all)")
    ap.add_argument("--thin-daily-macro-after", type=float, default=None, metavar="YEARS",
                    help="thin daily FRED series to weekly beyond this many years (default: keep all)")
    args = ap.parse_args(argv)

    symbols = settings.symbols()
    fred_ids = macro.fred_ids(macro.load_catalog())
    with connect(args.db, read_only=True) as con:
        info = snapshot.export(con, args.out, symbols, fred_ids, ohlc_years=args.ohlc_years,
                               price_years=args.price_years, daily_macro_full_years=args.thin_daily_macro_after)

    total = sum(info["bytes"].values())
    print(f"Snapshot as of {info['as_of']} -> {args.out}")
    for name, rows in info["rows"].items():
        print(f"  {name:<14} {rows:>9,} rows  {info['bytes'][name + '.parquet'] / 1024:>8,.0f} KB")
    print(f"  {info['symbols']} price series, {info['fred_series']} FRED series, total {total / 1e6:.1f} MB")
    missing = sorted(set(symbols) - set(snapshot.load_prices(args.out)["symbol"]))
    if missing:
        print(f"  warning: no prices for {', '.join(missing)}")
    if total > BUDGET_MB * 1e6:
        print(f"  warning: over the {BUDGET_MB} MB budget; try --price-years 3 or --thin-daily-macro-after 2")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
