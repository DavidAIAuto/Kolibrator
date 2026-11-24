"""Synthetic market data for unit tests ONLY (spec §1.2: never used outside tests)."""

import numpy as np
import pandas as pd


def synthetic_ohlc(
    n: int,
    freq: str = "1h",
    start: str = "2024-01-01",
    seed: int = 0,
    drift: float = 0.0,
    vol: float = 0.002,
    price: float = 1.1,
    volume: bool = False,
) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n, freq=freq, tz="UTC")
    # Mild regime persistence so models have *some* signal to find.
    eps = rng.normal(0, vol, n)
    ar = np.zeros(n)
    for i in range(1, n):
        ar[i] = 0.15 * ar[i - 1] + eps[i]
    close = price * np.exp(np.cumsum(ar + drift))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.normal(0, vol / 2, n)) * close
    df = pd.DataFrame(
        {
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
        },
        index=idx,
    )
    if volume:
        df["volume"] = rng.integers(1_000_000, 5_000_000, n).astype(float)
    return df


def resample_ohlc(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    return df.resample(rule, label="left", closed="left").agg(agg).dropna()
