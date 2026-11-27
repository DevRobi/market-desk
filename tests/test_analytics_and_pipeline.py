import json
import math

import pandas as pd
import pytest

from marketdesk import analytics, checks, ingest, report
from marketdesk.store import connect, ingest_history, load_prices

from .conftest import make_series


def test_change_units():
    assert analytics.change("price", 110, 100) == pytest.approx(0.10)
    assert analytics.change("yield", 4.25, 4.00) == pytest.approx(25.0)  # basis points
    assert math.isnan(analytics.change("price", 1, 0))


def test_snapshot_lookbacks_and_range(prices, instruments):
    snap = analytics.snapshot(prices, instruments).set_index("symbol")
    aaa = prices[prices["symbol"] == "AAA"].set_index("date")["close"]
    assert snap.loc["AAA", "last"] == pytest.approx(aaa.iloc[-1])
    assert snap.loc["AAA", "chg_1d"] == pytest.approx(aaa.iloc[-1] / aaa.iloc[-2] - 1)
    assert 0 <= snap.loc["AAA", "range_pos"] <= 1
    assert snap.loc["^TNX", "unit"] == "yield"
    assert len(snap.loc["AAA", "spark"]) == 63


def test_positions_convert_pence_and_fx(settings):
    px = pd.concat([
        make_series("AAA", days=10, start_price=100),
        make_series("LLL", days=10, start_price=500),  # quoted in pence
        make_series("GBPUSD=X", days=10, start_price=1.25),
    ])
    pos = analytics.positions_view(px, settings).set_index("symbol")
    lll_last = px[px["symbol"] == "LLL"]["close"].iloc[-1]
    fx = px[px["symbol"] == "GBPUSD=X"]["close"].iloc[-1]
    assert pos.loc["LLL", "mv_usd"] == pytest.approx(1000 * lll_last / 100 * fx)
    assert pos["weight"].sum() == pytest.approx(1.0)
    assert checks.overall_status(checks.check_portfolio(pos.reset_index())) == "PASS"


def test_settings_add_fx_helpers(settings):
    syms = settings.symbols()
    assert "GBPUSD=X" in syms and "LLL" in syms
    hidden = [i for i in settings.instruments() if not i.visible]
    assert [i.symbol for i in hidden] == ["GBPUSD=X"]


def write_drop(settings, df, name="prices_1.csv", manifest_symbols=None, row_count=None):
    settings.ensure_dirs()
    path = settings.inbox / name
    df.to_csv(path, index=False)
    path.with_suffix(".manifest.json").write_text(json.dumps({
        "expected_symbols": manifest_symbols or sorted(df["symbol"].unique()),
        "row_count": row_count if row_count is not None else len(df),
        "sha256": ingest.sha256_of(path),
    }))
    return path


def test_pipeline_loads_archives_and_is_idempotent(settings, prices):
    write_drop(settings, prices)
    [res] = ingest.load_inbox(settings)
    assert res.status == "loaded" and res.rows_loaded == len(prices) and res.message == ""
    assert (settings.archive / "prices_1.csv").exists() and not any(settings.inbox.iterdir())

    # Same file again -> recognised by checksum, not double-loaded
    (settings.archive / "prices_1.csv").rename(settings.inbox / "prices_1.csv")
    [res2] = ingest.load_inbox(settings)
    assert res2.status == "duplicate"
    with connect(settings.db_path) as con:
        assert len(load_prices(con)) == len(prices)


def test_upsert_overwrites_corrected_values(settings, prices):
    write_drop(settings, prices)
    ingest.load_inbox(settings)
    fix = prices.tail(1).copy()
    fix["close"] = 999.0
    write_drop(settings, fix, name="prices_2.csv")
    ingest.load_inbox(settings)
    with connect(settings.db_path) as con:
        df = load_prices(con)
    assert len(df) == len(prices)
    assert df.sort_values("date").iloc[-1]["close"] == 999.0 or 999.0 in df["close"].values


def test_incomplete_drop_is_loaded_but_flagged(settings, prices):
    write_drop(settings, prices, manifest_symbols=["AAA", "BBB", "^TNX", "MISSING"])
    [res] = ingest.load_inbox(settings)
    assert res.status == "loaded" and "MISSING" in res.message
    with connect(settings.db_path) as con:
        assert "MISSING" in ingest_history(con)["message"].iloc[0]


def test_tampered_file_flagged(settings, prices):
    path = write_drop(settings, prices)
    with path.open("a") as fh:
        fh.write("2030-01-01,AAA,1,1,1,1,1,1\n")
    [res] = ingest.load_inbox(settings)
    assert "checksum mismatch" in res.message and "row count" in res.message


def test_unreadable_file_quarantined(settings):
    settings.ensure_dirs()
    (settings.inbox / "garbage.csv").write_text("foo,bar\n1,2\n")
    [res] = ingest.load_inbox(settings)
    assert res.status == "quarantined"
    assert (settings.quarantine / "garbage.csv").exists()


def test_report_renders(settings, prices, tmp_path, instruments):
    snap = analytics.snapshot(prices, instruments)
    results = checks.run_all(prices, instruments, prices["date"].max().date())
    ctx = report.build_context(snap, pd.DataFrame(), {}, results, pd.DataFrame(), prices["date"].max().date(),
                               analytics.unusual_moves(snap))
    html = report.render_html(ctx, tmp_path / "r.html").read_text()
    assert "Market Desk" in html and "US 10Y" in html and "<svg" in html
    xlsx = report.write_excel(snap, pd.DataFrame(), results, tmp_path / "r.xlsx")
    assert pd.read_excel(xlsx, sheet_name="Markets").shape[0] == len(instruments)


def test_formatting():
    assert report.fmt_change(-0.2, "yield") == "0 bp"
    assert report.fmt_change(12.4, "yield") == "+12 bp"
    assert report.fmt_change(0.0123) == "+1.2%"
    assert report.fmt_change(float("nan")) == "–"


def test_derived_spread_and_ratio():
    from marketdesk.config import Derived
    px = pd.concat([
        make_series("A", days=30, start_price=4.0, seed=1),
        make_series("B", days=30, start_price=2.0, seed=2),
    ])
    out = analytics.derived_prices(px, [Derived("A-B", "spread", "Rates", "A", "-", "B", unit="yield"),
                                        Derived("A/B", "ratio", "X", "A", "/", "B")])
    wide = px.pivot_table(index="date", columns="symbol", values="close")
    spread = out[out["symbol"] == "A-B"].set_index("date")["close"]
    ratio = out[out["symbol"] == "A/B"].set_index("date")["close"]
    assert spread.iloc[-1] == pytest.approx(wide["A"].iloc[-1] - wide["B"].iloc[-1])
    assert ratio.iloc[-1] == pytest.approx(wide["A"].iloc[-1] / wide["B"].iloc[-1])


def test_relative_to_benchmark(prices, instruments):
    snap = analytics.snapshot(prices, instruments)
    rel = analytics.relative_to(snap, "AAA").set_index("symbol")
    assert rel.loc["AAA", "rel_1m"] == pytest.approx(0.0)
    assert rel.loc["BBB", "rel_1m"] == pytest.approx(rel.loc["BBB", "chg_1m"] - rel.loc["AAA", "chg_1m"])


def test_real_config_is_valid():
    from marketdesk.config import load_settings
    s = load_settings()
    assert s.section("equity") and s.section("macro")
    assert {i.symbol for i in s.section("macro")} & {"US10Y-3M", "CU/AU"}
