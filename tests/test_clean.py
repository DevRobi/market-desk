import pandas as pd
import pytest

from marketdesk.clean import SchemaError, clean_prices


def raw(rows):
    return pd.DataFrame(rows, columns=["Date", "Symbol", "Open", "High", "Low", "Close", "Volume"])


def test_normalizes_columns_and_types():
    clean, rejects = clean_prices(raw([["2026-01-02", " AAA ", "1", "2", "0.5", "1.5", "10"]]))
    assert list(clean.columns) == ["date", "symbol", "open", "high", "low", "close", "adj_close", "volume"]
    assert clean.loc[0, "symbol"] == "AAA"
    assert clean.loc[0, "close"] == 1.5
    assert rejects.empty


def test_rejects_bad_rows_with_reasons():
    clean, rejects = clean_prices(raw([
        ["2026-01-02", "AAA", 1, 2, 0.5, 1.5, 10],
        ["not a date", "AAA", 1, 2, 0.5, 1.5, 10],
        ["2026-01-03", "", 1, 2, 0.5, 1.5, 10],
        ["2026-01-04", "AAA", 1, 2, 0.5, None, 10],
    ]))
    assert len(clean) == 1
    assert sorted(rejects["reason"]) == ["missing close", "missing symbol", "unparseable date"]


def test_duplicate_keeps_last_and_reports_first():
    clean, rejects = clean_prices(raw([
        ["2026-01-02", "AAA", 1, 2, 0.5, 1.5, 10],
        ["2026-01-02", "AAA", 1, 2, 0.5, 1.7, 10],  # vendor correction
    ]))
    assert len(clean) == 1 and clean.loc[0, "close"] == 1.7
    assert rejects.loc[0, "reason"].startswith("duplicate")


def test_missing_column_is_schema_error():
    with pytest.raises(SchemaError):
        clean_prices(pd.DataFrame({"date": ["2026-01-02"], "symbol": ["AAA"], "close": [1.0]}))
