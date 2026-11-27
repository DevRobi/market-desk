"""Schema validation and cleaning for vendor price drops.

A drop is a long-format CSV: one row per (date, symbol). Rows that cannot be
trusted are not silently dropped; they come back in a `rejects` frame with a
reason so the ingest log can say exactly what was thrown away and why.
"""
from __future__ import annotations

import pandas as pd

REQUIRED_COLUMNS = ["date", "symbol", "open", "high", "low", "close", "volume"]
OPTIONAL_COLUMNS = ["adj_close"]
NUMERIC = ["open", "high", "low", "close", "adj_close", "volume"]


class SchemaError(ValueError):
    """The file is not a price drop we understand; quarantine it."""


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    return df


def validate_schema(df: pd.DataFrame) -> None:
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise SchemaError(f"missing required columns: {missing}")
    if df.empty:
        raise SchemaError("file has no rows")


def clean_prices(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (clean, rejects). `rejects` has the original row plus `reason`."""
    df = normalize_columns(raw)
    validate_schema(df)
    if "adj_close" not in df.columns:
        df["adj_close"] = pd.NA

    df["symbol"] = df["symbol"].astype("string").str.strip()
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    for col in NUMERIC:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    reasons = pd.Series(pd.NA, index=df.index, dtype="string")
    reasons[df["symbol"].isna() | (df["symbol"] == "")] = "missing symbol"
    reasons[reasons.isna() & df["date"].isna()] = "unparseable date"
    reasons[reasons.isna() & df["close"].isna()] = "missing close"

    rejects = df[reasons.notna()].assign(reason=reasons[reasons.notna()])
    df = df[reasons.isna()]

    # Same (date, symbol) twice: keep the last occurrence (vendors resend
    # corrected rows at the end of a file) and report the overwritten ones.
    dup_mask = df.duplicated(["date", "symbol"], keep="last")
    if dup_mask.any():
        rejects = pd.concat([rejects, df[dup_mask].assign(reason="duplicate (date, symbol); later row kept")])
        df = df[~dup_mask]

    cols = ["date", "symbol", "open", "high", "low", "close", "adj_close", "volume"]
    clean = df[cols].sort_values(["symbol", "date"]).reset_index(drop=True)
    clean["date"] = clean["date"].dt.date
    return clean, rejects.reset_index(drop=True)
