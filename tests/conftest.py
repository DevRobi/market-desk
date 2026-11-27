import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from marketdesk.config import Instrument, Position, Settings  # noqa: E402


def make_series(symbol: str, start: str = "2025-01-01", days: int = 300, start_price: float = 100.0,
                seed: int = 0, freq: str = "B") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.date_range(start, periods=days, freq=freq)
    close = start_price * np.exp(np.cumsum(rng.normal(0, 0.01, days)))
    return pd.DataFrame({
        "date": dates, "symbol": symbol, "open": close, "high": close * 1.01,
        "low": close * 0.99, "close": close, "adj_close": close, "volume": 1_000.0,
    })


@pytest.fixture
def instruments():
    return [
        Instrument("AAA", "Alpha", "Equities"),
        Instrument("BBB", "Beta", "Equities"),
        Instrument("^TNX", "US 10Y", "Rates", unit="yield"),
    ]


@pytest.fixture
def prices():
    return pd.concat([
        make_series("AAA", seed=1),
        make_series("BBB", seed=2),
        make_series("^TNX", start_price=4.0, seed=3),
    ], ignore_index=True)


@pytest.fixture
def settings(tmp_path, instruments):
    return Settings(
        data_dir=tmp_path / "data",
        universe=instruments,
        positions=[
            Position("AAA", "Alpha", 10, 90.0, "USD"),
            Position("LLL", "London Co", 1000, 400.0, "GBp"),
        ],
    )
