"""Your positions and watchlist: validate, enrich and save the two CSV files the app reads.

config/positions.csv  symbol,name,quantity,cost_basis,currency
config/watchlist.csv  symbol,name,note

Edits from the dashboard come through here, so a typo can't break the pipeline: symbols are
normalised, numbers checked, duplicates merged, and missing names/currencies looked up once
from Yahoo (cost basis is in the listing's quote currency, e.g. pence for GBp).
"""
from __future__ import annotations

import csv
import math
from pathlib import Path

POSITION_FIELDS = ["symbol", "name", "quantity", "cost_basis", "currency"]
WATCH_FIELDS = ["symbol", "name", "note"]


class BookError(ValueError):
    """A row the user must fix before saving."""


def _clean_symbol(value) -> str:
    return str(value or "").strip().upper().replace(" ", "")


def _number(value, label: str, symbol: str) -> float:
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        raise BookError(f"{symbol}: {label} must be a number") from None
    if not math.isfinite(number) or number <= 0:
        raise BookError(f"{symbol}: {label} must be greater than zero")
    return number


def lookup(symbol: str) -> dict:
    """Name and quote currency from Yahoo; empty dict if unavailable (never raises)."""
    try:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        info = {}
        try:
            info = ticker.get_info() or {}
        except Exception:
            info = {}
        currency = info.get("currency") or getattr(ticker.fast_info, "currency", None)
        name = info.get("shortName") or info.get("longName")
        return {k: v for k, v in {"name": name, "currency": currency}.items() if v}
    except Exception:
        return {}


def clean_positions(rows, lookup_fn=lookup) -> list[dict]:
    out: dict[str, dict] = {}
    for row in rows:
        symbol = _clean_symbol(row.get("symbol"))
        if not symbol:
            continue  # blank editor rows
        quantity = _number(row.get("quantity"), "quantity", symbol)
        cost = _number(row.get("cost_basis"), "cost basis", symbol)
        name = str(row.get("name") or "").strip()
        currency = str(row.get("currency") or "").strip()
        if not name or not currency:
            found = lookup_fn(symbol)
            name = name or found.get("name") or symbol
            currency = currency or found.get("currency") or "USD"
        if symbol in out:  # same symbol twice: merge into one position at average cost
            prev = out[symbol]
            total = prev["quantity"] + quantity
            prev["cost_basis"] = (prev["quantity"] * prev["cost_basis"] + quantity * cost) / total
            prev["quantity"] = total
            continue
        out[symbol] = {"symbol": symbol, "name": name, "quantity": quantity, "cost_basis": cost, "currency": currency}
    return list(out.values())


def clean_watchlist(rows, held=(), lookup_fn=lookup) -> list[dict]:
    out: dict[str, dict] = {}
    held = {_clean_symbol(s) for s in held}
    for row in rows:
        symbol = _clean_symbol(row.get("symbol"))
        if not symbol or symbol in out:
            continue
        name = str(row.get("name") or "").strip() or lookup_fn(symbol).get("name") or symbol
        out[symbol] = {"symbol": symbol, "name": name, "note": str(row.get("note") or "").strip()}
    return list(out.values())


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fields})
    tmp.replace(path)  # atomic: a crash never leaves a half-written file


def save_positions(path: Path, rows, lookup_fn=lookup) -> list[dict]:
    cleaned = clean_positions(rows, lookup_fn)
    _write(path, POSITION_FIELDS, cleaned)
    return cleaned


def save_watchlist(path: Path, rows, held=(), lookup_fn=lookup) -> list[dict]:
    cleaned = clean_watchlist(rows, held, lookup_fn)
    _write(path, WATCH_FIELDS, cleaned)
    return cleaned
