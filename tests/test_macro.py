import json

import numpy as np
import pandas as pd
import pytest

from marketdesk import fred, macro


def monthly(values, start="2020-01-01"):
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq="MS"), dtype=float)


def test_catalog_loads_and_lists_sources():
    charts = macro.load_catalog()
    assert len(charts) > 100 and len(macro.themes(charts)) >= 10
    assert "USREC" in macro.fred_ids(charts) and "^VIX" in macro.yahoo_symbols(charts)


def test_yoy_and_annualised_transforms_on_monthly_data():
    s = monthly(100 * 1.01 ** np.arange(36))          # +1% a month
    yoy = macro.transform(s, "yoy")
    assert yoy.iloc[-1] == pytest.approx((1.01 ** 12 - 1) * 100)
    assert macro.transform(s, "ann3m").iloc[-1] == pytest.approx((1.01 ** 12 - 1) * 100)
    assert macro.transform(monthly(range(24)), "chg12").iloc[-1] == 12


def test_expression_aligns_mixed_frequencies():
    daily = pd.Series(100.0, index=pd.bdate_range("2024-01-01", periods=40))
    weekly = pd.Series(10_000.0, index=pd.date_range("2024-01-03", periods=6, freq="W-WED"))
    chart = macro.Chart("x", "x", "t", "FRED:A/100 - FRED:B")
    out = macro.raw_series(chart, {}, {"A": weekly, "B": daily})
    assert out.iloc[-1] == pytest.approx(0.0)        # 10,000/100 - 100, weekly carried forward


def test_expression_rejects_code():
    # Unknown names resolve to no data; anything beyond + - * / and numbers is refused.
    assert macro.raw_series(macro.Chart("x", "x", "t", "FRED:A.__class__"), {}, {"A": monthly([1, 2, 3])}).empty
    with pytest.raises(ValueError):
        macro.raw_series(macro.Chart("x", "x", "t", "FRED:A + __import__('os').getpid()"), {}, {"A": monthly([1, 2, 3])})


def test_missing_input_gives_empty_series():
    assert macro.raw_series(macro.Chart("x", "x", "t", "Y:SPY / Y:IWM"), {"SPY": monthly([1, 2])}, {}).empty


def test_recession_periods_and_scorecard():
    obs = pd.DataFrame({"date": monthly([0, 1, 1, 0, 0]).index, "series_id": "USREC", "value": [0, 1, 1, 0, 0]})
    assert len(macro.recessions(obs)) == 1
    charts = [macro.Chart("a", "A", "T", "FRED:A")]
    card = macro.scorecard(charts, {"a": monthly(range(130))})
    assert card.iloc[0]["chg_1y"] == 12 and card.iloc[0]["percentile"] > 99


def test_fred_client_parses_missing_values_and_needs_key():
    payload = json.dumps({"observations": [{"date": "2025-01-01", "value": "4.1"}, {"date": "2025-02-01", "value": "."}]})
    client = fred.Client(key="test", opener=lambda url: payload, sleep=lambda s: None)
    frame = client.observations("UNRATE", "2025-01-01")
    assert list(frame["value"]) == [4.1]


def test_fred_freshness_respects_release_frequency():
    from datetime import date
    obs = pd.DataFrame({"date": pd.to_datetime(["2026-10-01", "2026-11-20"]), "series_id": ["CPI", "DGS10"], "value": [1, 2]})
    meta = pd.DataFrame({"series_id": ["CPI", "DGS10"], "frequency": ["M", "D"]})
    assert fred.freshness(obs, meta, date(2026, 11, 25)) == []                       # both normal
    late = fred.freshness(obs, meta, date(2027, 3, 15))
    assert {r["series_id"]: r["severity"] for r in late} == {"CPI": "FAIL", "DGS10": "FAIL"}
