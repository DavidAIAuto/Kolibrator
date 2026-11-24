"""Short-term technical track (§7.3). Daily bars; every value at t uses data ≤ t."""

import numpy as np
import pandas as pd

from app.engines.common import indicators as ind

HORIZON_BARS = {"1d": 1, "1w": 5, "1m": 21}
US_CLOSE_UTC_HOUR = 21  # conservative (covers EST); a daily bar counts as complete after this


def completed_daily(df: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame:
    if df.empty:
        return df
    close_times = pd.DatetimeIndex(df.index).normalize() + pd.Timedelta(hours=US_CLOSE_UTC_HOUR)
    return df[close_times <= as_of]


def technical_features(df: pd.DataFrame, spy: pd.DataFrame | None) -> pd.DataFrame:
    c = df["close"]
    a = ind.atr(df, 14)
    f = pd.DataFrame(index=df.index)
    for n in (1, 5, 20, 60):
        f[f"ret_{n}d"] = c.pct_change(n)
    if spy is not None and not spy.empty:
        spy_c = spy["close"].reindex(df.index).ffill()
        f["rs_vs_spy_20d"] = c.pct_change(20) - spy_c.pct_change(20)
        r, rb = c.pct_change(), spy_c.pct_change()
        f["beta_60d"] = r.rolling(60, min_periods=40).cov(rb) / rb.rolling(60, min_periods=40).var()
    else:
        f["rs_vs_spy_20d"] = np.nan
        f["beta_60d"] = np.nan
    if "volume" in df and df["volume"].notna().any():
        v = df["volume"].astype(float)
        f["volume_ratio"] = v / ind.sma(v, 20)
    else:
        f["volume_ratio"] = np.nan
    f["rsi14"] = ind.rsi(c, 14)
    m = ind.macd(c)
    f["macd_hist_pct"] = m["hist"] / c
    for n in (20, 50, 200):
        f[f"ema{n}_dist"] = (c - ind.ema(c, n)) / a
    e20, e50, e200 = ind.ema(c, 20), ind.ema(c, 50), ind.ema(c, 200)
    f["ema_stack"] = np.where(
        (e20 > e50) & (e50 > e200), 1.0, np.where((e20 < e50) & (e50 < e200), -1.0, 0.0)
    )
    f.loc[e200.isna(), "ema_stack"] = np.nan
    f["atr_pct"] = a / c
    f["gap_pct"] = df["open"] / c.shift(1) - 1.0
    f["bb_pct_b"] = ind.bollinger(c)["pct_b"]
    f["dist_52w_high"] = c / c.rolling(252, min_periods=120).max() - 1.0
    return f


def direction_labels(df: pd.DataFrame, horizon: str) -> pd.Series:
    """1 = close h bars ahead > close now (UP), 0 otherwise. Tail → NaN."""
    h = HORIZON_BARS[horizon]
    fwd = df["close"].shift(-h) / df["close"] - 1.0
    lab = (fwd > 0).astype(float)
    lab[fwd.isna()] = np.nan
    return lab


def post_earnings_abs_move(df: pd.DataFrame, earnings_dates: list[pd.Timestamp]) -> float | None:
    """Mean |close(d+1)/close(d−1) − 1| around past earnings dates found in the bars."""
    moves: list[float] = []
    idx = pd.DatetimeIndex(df.index).normalize()
    for d in earnings_dates:
        pos = idx.searchsorted(d.normalize())
        if 1 <= pos < len(df) - 1:
            moves.append(abs(df["close"].iloc[pos + 1] / df["close"].iloc[pos - 1] - 1.0))
    return float(np.mean(moves)) if len(moves) >= 2 else None
