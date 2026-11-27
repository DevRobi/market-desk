"""Settings, instrument universe, holdings and watchlist.

Everything the pipeline needs is resolved here, so the rest of the code never
touches environment variables or hard-coded paths.
"""
from __future__ import annotations

import csv
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# Demo mode: the static in-browser build (stlite/Pyodide) or MARKETDESK_DEMO=1. The dashboard then reads a
# frozen Parquet snapshot instead of DuckDB, and refresh, network fetches and saving holdings are disabled.
DEMO = os.environ.get("MARKETDESK_DEMO", "").strip() == "1" or sys.platform == "emscripten"
SNAPSHOT_DIR = Path(os.environ.get("MARKETDESK_SNAPSHOT_DIR", ROOT / "snapshot"))

# Currencies that Yahoo quotes in minor units (pence, cents): (major, divisor).
MINOR_UNITS = {"GBp": ("GBP", 100.0), "GBX": ("GBP", 100.0), "ZAc": ("ZAR", 100.0), "ILA": ("ILS", 100.0)}

HOLDINGS = "Holdings"
WATCHLIST = "Watchlist"
FX_HELPERS = "FX (conversion)"
MACRO_CATALOG = "Macro catalog"


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    group: str
    unit: str = "price"  # "price" -> % changes; "yield" -> basis-point changes
    calendar: str = "weekday"  # "weekday" or "daily"
    section: str = "equity"  # "equity" (Equity desk) or "macro" (Macro chart pack)
    visible: bool = True  # hidden helpers (e.g. FX for position conversion)


@dataclass(frozen=True)
class Derived:
    """A series computed from two fetched ones: a spread (a - b) or a ratio (a / b)."""
    symbol: str
    name: str
    group: str
    a: str
    op: str
    b: str
    unit: str = "price"
    section: str = "macro"

    def as_instrument(self) -> Instrument:
        return Instrument(self.symbol, self.name, self.group, unit=self.unit, section=self.section)


@dataclass(frozen=True)
class Position:
    symbol: str
    name: str
    quantity: float
    cost_basis: float  # per share, in the quote currency (pence for GBp)
    currency: str

    @property
    def base_currency(self) -> str:
        return MINOR_UNITS.get(self.currency, (self.currency, 1.0))[0]

    @property
    def minor_divisor(self) -> float:
        return MINOR_UNITS.get(self.currency, (self.currency, 1.0))[1]


@dataclass(frozen=True)
class WatchItem:
    symbol: str
    name: str
    note: str = ""


def fx_symbol(currency: str) -> str | None:
    """Yahoo symbol giving USD per one unit of `currency`."""
    return None if currency == "USD" else f"{currency}USD=X"


@dataclass
class Settings:
    data_dir: Path
    universe: list[Instrument]
    positions: list[Position] = field(default_factory=list)
    watchlist: list[WatchItem] = field(default_factory=list)
    derived: list[Derived] = field(default_factory=list)
    macro_symbols: list[str] = field(default_factory=list)  # Yahoo series the macro chart book needs

    @property
    def inbox(self) -> Path:
        return self.data_dir / "inbox"

    @property
    def archive(self) -> Path:
        return self.data_dir / "archive"

    @property
    def quarantine(self) -> Path:
        return self.data_dir / "quarantine"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "marketdesk.duckdb"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        for d in (self.inbox, self.archive, self.quarantine, self.reports_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

    def instruments(self, include_hidden: bool = True) -> list[Instrument]:
        """Fetched instruments: universe + holdings + watchlist + FX for converting holdings."""
        out = list(self.universe)
        seen = {i.symbol for i in out}

        def add(inst: Instrument) -> None:
            if inst.symbol not in seen:
                out.append(inst)
                seen.add(inst.symbol)

        for p in self.positions:
            add(Instrument(p.symbol, p.name, HOLDINGS))
        for w in self.watchlist:
            add(Instrument(w.symbol, w.name, WATCHLIST))
        for p in self.positions:
            fx = fx_symbol(p.base_currency)
            if fx:
                add(Instrument(fx, f"{p.base_currency} in USD", FX_HELPERS, section="macro", visible=False))
        for sym in self.macro_symbols:
            add(Instrument(sym, sym, MACRO_CATALOG, section="macro", visible=False,
                           calendar="daily" if sym.endswith("-USD") else "weekday"))
        return out if include_hidden else [i for i in out if i.visible]

    def symbols(self) -> list[str]:
        return [i.symbol for i in self.instruments()]

    def section(self, name: str) -> list[Instrument]:
        """Visible instruments (fetched + derived) for one page."""
        allin = self.instruments(include_hidden=False) + [d.as_instrument() for d in self.derived]
        return [i for i in allin if i.section == name]


def load_universe(path: Path) -> tuple[list[Instrument], list[Derived]]:
    spec = yaml.safe_load(path.read_text())
    out: list[Instrument] = []
    for group in spec["groups"]:
        for item in group["instruments"]:
            out.append(
                Instrument(
                    symbol=item["symbol"],
                    name=item["name"],
                    group=group["name"],
                    unit=item.get("unit", group.get("unit", "price")),
                    calendar=item.get("calendar", group.get("calendar", "weekday")),
                    section=item.get("section", group.get("section", "equity")),
                )
            )
    symbols = [i.symbol for i in out]
    dupes = {s for s in symbols if symbols.count(s) > 1}
    if dupes:
        raise ValueError(f"Duplicate symbols in universe: {sorted(dupes)}")
    derived = [Derived(**d) for d in spec.get("derived", [])]
    for d in derived:
        if d.op not in ("-", "/"):
            raise ValueError(f"{d.symbol}: op must be '-' or '/'")
        missing = {d.a, d.b} - set(symbols)
        if missing:
            raise ValueError(f"{d.symbol}: inputs {sorted(missing)} are not in the universe")
    return out, derived


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="") as fh:
        return [r for r in csv.DictReader(fh) if (r.get("symbol") or "").strip()]


def load_positions(path: Path) -> list[Position]:
    return [
        Position(r["symbol"].strip(), r["name"].strip(), float(r["quantity"]), float(r["cost_basis"]), r["currency"].strip())
        for r in _rows(path)
    ]


def load_watchlist(path: Path) -> list[WatchItem]:
    return [WatchItem(r["symbol"].strip(), r["name"].strip(), (r.get("note") or "").strip()) for r in _rows(path)]


def load_settings() -> Settings:
    cfg = ROOT / "config"
    data_dir = Path(os.environ.get("MARKETDESK_DATA_DIR", ROOT / "data"))
    universe, derived = load_universe(Path(os.environ.get("MARKETDESK_UNIVERSE", cfg / "universe.yaml")))
    positions = load_positions(Path(os.environ.get("MARKETDESK_POSITIONS", cfg / "positions.csv")))
    watchlist = load_watchlist(Path(os.environ.get("MARKETDESK_WATCHLIST", cfg / "watchlist.csv")))
    try:
        from .macro import load_catalog, yahoo_symbols
        macro_symbols = yahoo_symbols(load_catalog())
    except (OSError, ValueError, KeyError):
        macro_symbols = []
    return Settings(data_dir=data_dir, universe=universe, positions=positions, watchlist=watchlist, derived=derived,
                    macro_symbols=macro_symbols)
