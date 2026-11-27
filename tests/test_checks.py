from datetime import date

import pandas as pd

from marketdesk import checks
from marketdesk.config import Instrument

from .conftest import make_series


def severities(results, check=None):
    return [r.severity for r in results if check is None or r.check == check]


def last_day(prices):
    return prices["date"].max().date()


def test_clean_data_passes_everything(prices, instruments):
    as_of = last_day(prices) + pd.offsets.BDay(1)
    results = checks.run_all(prices, instruments, as_of.date())
    assert checks.overall_status(results) == "PASS", [r for r in results if r.severity != "PASS"]


def test_business_days_between():
    # Fri -> next Tue: only Monday is strictly between
    assert checks.business_days_between(date(2026, 11, 20), date(2026, 11, 24)) == 1
    assert checks.business_days_between(date(2026, 11, 24), date(2026, 11, 24)) == 0


def test_late_feed_warns_then_fails(prices, instruments):
    end = last_day(prices)
    warn = checks.check_freshness(prices, instruments, (pd.Timestamp(end) + pd.offsets.BDay(3)).date())
    fail = checks.check_freshness(prices, instruments, (pd.Timestamp(end) + pd.offsets.BDay(6)).date())
    assert set(severities(warn)) == {"WARN"}
    assert set(severities(fail)) == {"FAIL"}


def test_crypto_uses_calendar_days():
    btc = make_series("BTC", freq="D", days=100)
    inst = [Instrument("BTC", "Bitcoin", "Risk", calendar="daily")]
    end = last_day(btc)
    ok = checks.check_freshness(btc, inst, end + pd.Timedelta(days=1))
    late = checks.check_freshness(btc, inst, end + pd.Timedelta(days=4))
    assert severities(ok) == ["PASS"] and severities(late) == ["WARN"]


def test_missing_symbol_fails(prices, instruments):
    extra = instruments + [Instrument("ZZZ", "Missing", "Equities")]
    res = checks.check_completeness(prices, extra)
    assert ("FAIL", "ZZZ") in [(r.severity, r.symbol) for r in res]


def test_gap_in_history_warns(prices, instruments):
    aaa = prices[prices["symbol"] == "AAA"]
    holed = pd.concat([prices[prices["symbol"] != "AAA"], aaa.drop(aaa.index[200:210])])
    res = checks.check_completeness(holed, instruments)
    assert ("WARN", "AAA") in [(r.severity, r.symbol) for r in res]


def test_stub_history_fails(prices, instruments):
    stub = pd.concat([prices, make_series("CCC", days=1)])
    inst = instruments + [Instrument("CCC", "Stub", "Equities")]
    res = checks.check_history_depth(stub, inst)
    assert [(r.severity, r.symbol) for r in res] == [("FAIL", "CCC")]


def test_future_dates_fail(prices):
    as_of = last_day(prices) - pd.Timedelta(days=10)
    res = checks.check_future_dates(prices, as_of)
    assert set(severities(res)) == {"FAIL"}


def test_impossible_bar_fails(prices, instruments):
    bad = prices.copy()
    i = bad[bad["symbol"] == "AAA"].index[-1]
    bad.loc[i, ["high", "low"]] = [90.0, 110.0]
    res = checks.check_ohlc(bad, instruments)
    assert ("FAIL", "AAA") in [(r.severity, r.symbol) for r in res]


def test_negative_yield_is_not_flagged_as_bad_price(instruments):
    tnx = make_series("^TNX", start_price=4.0, days=30)
    tnx.loc[tnx.index[-1], ["open", "high", "low", "close"]] = [-0.1, 0.0, -0.2, -0.1]
    res = checks.check_ohlc(tnx, instruments)
    assert "FAIL" not in severities(res)


def test_bad_tick_is_flagged(prices, instruments):
    bad = prices.copy()
    i = bad[bad["symbol"] == "BBB"].index[-1]
    bad.loc[i, ["close", "high"]] = bad.loc[i, "close"] * 1.5  # e.g. a missed 2:3 reverse split
    res = checks.check_jumps(bad, instruments)
    assert ("WARN", "BBB") in [(r.severity, r.symbol) for r in res]


def test_yield_jump_measured_in_bp(instruments):
    tnx = make_series("^TNX", start_price=4.0, days=120, seed=5)
    tnx.loc[tnx.index[-1], "close"] = tnx["close"].iloc[-2] + 0.5  # +50bp in a day
    res = checks.check_jumps(tnx, instruments)
    assert any("+50bp" in r.detail for r in res)


def test_frozen_series_warns(prices, instruments):
    frozen = prices.copy()
    idx = frozen[frozen["symbol"] == "AAA"].index[-5:]
    frozen.loc[idx, "close"] = 123.0
    res = checks.check_stale_values(frozen, instruments)
    assert [(r.severity, r.symbol) for r in res] == [("WARN", "AAA")]


def test_unpriced_position_fails():
    pos = pd.DataFrame([{"symbol": "X", "last": float("nan"), "fx_to_usd": 1.0, "currency": "USD",
                         "mv_usd": float("nan"), "cost_usd": 100.0, "unrealized_usd": float("nan"), "weight": float("nan")}])
    assert severities(checks.check_portfolio(pos)) == ["FAIL"]
