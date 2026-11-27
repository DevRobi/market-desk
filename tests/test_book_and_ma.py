import csv

import numpy as np
import pandas as pd
import pytest

from marketdesk import analytics, book


def fake_lookup(symbol):
    return {"name": f"{symbol} Inc", "currency": "GBp" if symbol.endswith(".L") else "USD"}


def test_positions_are_cleaned_merged_and_enriched(tmp_path):
    rows = [
        {"symbol": " aapl ", "quantity": "10", "cost_basis": "150"},
        {"symbol": "AAPL", "quantity": 10, "cost_basis": 250},       # same ticker: merged at average cost
        {"symbol": "rr.l", "quantity": 100, "cost_basis": 520},     # currency looked up -> pence
        {"symbol": "", "quantity": None, "cost_basis": None},        # blank editor row ignored
    ]
    saved = book.save_positions(tmp_path / "p.csv", rows, lookup_fn=fake_lookup)
    assert [r["symbol"] for r in saved] == ["AAPL", "RR.L"]
    assert saved[0]["quantity"] == 20 and saved[0]["cost_basis"] == pytest.approx(200)
    assert saved[1]["currency"] == "GBp" and saved[1]["name"] == "RR.L Inc"
    with open(tmp_path / "p.csv") as fh:
        assert [r["symbol"] for r in csv.DictReader(fh)] == ["AAPL", "RR.L"]


@pytest.mark.parametrize("qty,cost,msg", [("x", 1, "quantity"), (0, 1, "quantity"), (1, -5, "cost basis")])
def test_bad_numbers_are_rejected_before_saving(tmp_path, qty, cost, msg):
    path = tmp_path / "p.csv"
    with pytest.raises(book.BookError, match=msg):
        book.save_positions(path, [{"symbol": "AAPL", "quantity": qty, "cost_basis": cost, "name": "A", "currency": "USD"}])
    assert not path.exists()


def test_watchlist_dedupes_and_keeps_notes(tmp_path):
    saved = book.save_watchlist(tmp_path / "w.csv", [{"symbol": "msft", "note": "cloud"}, {"symbol": "MSFT"}],
                                lookup_fn=fake_lookup)
    assert saved == [{"symbol": "MSFT", "name": "MSFT Inc", "note": "cloud"}]


def test_moving_averages_and_trend():
    dates = pd.bdate_range("2024-01-01", periods=260)
    up = pd.Series(np.linspace(100, 200, 260), index=dates)
    frame = analytics.moving_averages(up)
    assert frame["200-day"].iloc[:199].isna().all() and frame["200-day"].notna().iloc[-1]
    assert frame["10-day"].iloc[-1] == pytest.approx(up.iloc[-10:].mean())
    prices = pd.DataFrame({"date": dates, "symbol": "UP", "close": up.values})
    status = analytics.ma_status(prices, ["UP", "MISSING"]).set_index("symbol")
    assert status.loc["UP", "trend"].startswith("Uptrend")
    assert status.loc["UP", "vs_ma200"] > 0
    assert status.loc["MISSING", "trend"] == "No price data"


def test_golden_cross_is_detected():
    dates = pd.bdate_range("2023-01-01", periods=420)
    values = np.r_[np.linspace(200, 100, 300), np.linspace(100, 260, 120)]
    prices = pd.DataFrame({"date": dates, "symbol": "X", "close": values})
    found = [analytics.ma_status(prices.iloc[:n], ["X"]).iloc[0]["cross"] for n in range(300, 421, 5)]
    assert any(c.startswith("Golden cross") for c in found)
