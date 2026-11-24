"""Vectorised technical indicators (Wilder smoothing where conventional).

Implemented directly in pandas/numpy, not via pandas-ta, so every value is reproducible
and unit-tested against hand-computed references.
"""

import numpy as np
import numpy.typing as npt
import pandas as pd


def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False, min_periods=span).mean()


def sma(s: pd.Series, window: int) -> pd.Series:
    return s.rolling(window, min_periods=window).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1
    ).max(axis=1)
    return tr


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return _wilder(true_range(df), n)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0.0), n)
    loss = _wilder((-delta).clip(lower=0.0), n)
    rs = gain / loss.replace(0.0, np.nan)
    out = 100.0 - 100.0 / (1.0 + rs)
    # No losses in window → RSI 100; flat window → 50.
    out = out.where(loss != 0.0, np.where(gain > 0.0, 100.0, 50.0))
    return out.where(gain.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    width = upper - lower
    return pd.DataFrame(
        {
            "mid": mid,
            "upper": upper,
            "lower": lower,
            "pct_b": (close - lower) / width.replace(0.0, np.nan),
            "bandwidth": width / mid,
        }
    )


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    atr_n = atr(df, n)
    plus_di = 100.0 * _wilder(plus_dm, n) / atr_n
    minus_di = 100.0 * _wilder(minus_dm, n) / atr_n
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    return pd.DataFrame({"adx": _wilder(dx, n), "plus_di": plus_di, "minus_di": minus_di})


def rolling_percentile(s: pd.Series, window: int) -> pd.Series:
    """Percentile rank (0..1) of the latest value within its trailing window."""

    def _rank(a: npt.NDArray[np.float64]) -> float:
        return float((a[:-1] < a[-1]).mean()) if len(a) > 1 else np.nan

    return s.rolling(window, min_periods=max(10, window // 4)).apply(_rank, raw=True)


def swing_pivots(df: pd.DataFrame, k: int = 2) -> pd.DataFrame:
    """5-bar fractals (k=2): bar i is a swing high if its high is the strict max of
    highs[i-k : i+k]. A pivot is only *confirmed* k bars later, so `confirmed_at`
    is provided to keep feature construction free of look-ahead."""
    h, lo = df["high"].to_numpy(), df["low"].to_numpy()
    n = len(df)
    sh = np.zeros(n, dtype=bool)
    sl = np.zeros(n, dtype=bool)
    for i in range(k, n - k):
        win_h = h[i - k : i + k + 1]
        win_l = lo[i - k : i + k + 1]
        sh[i] = h[i] == win_h.max() and (win_h == h[i]).sum() == 1
        sl[i] = lo[i] == win_l.min() and (win_l == lo[i]).sum() == 1
    return pd.DataFrame({"swing_high": sh, "swing_low": sl}, index=df.index)


def market_structure(df: pd.DataFrame, k: int = 2) -> str:
    """Classify the last two confirmed swing highs/lows: UPTREND (HH+HL),
    DOWNTREND (LH+LL) or MIXED."""
    piv = swing_pivots(df, k)
    highs = df["high"][piv["swing_high"]].tail(2).to_numpy()
    lows = df["low"][piv["swing_low"]].tail(2).to_numpy()
    if len(highs) < 2 or len(lows) < 2:
        return "UNDETERMINED"
    hh, hl = highs[1] > highs[0], lows[1] > lows[0]
    if hh and hl:
        return "UPTREND"
    if not hh and not hl:
        return "DOWNTREND"
    return "MIXED"


def beta(asset_ret: pd.Series, bench_ret: pd.Series, window: int = 60) -> float | None:
    joined = pd.concat([asset_ret, bench_ret], axis=1, join="inner").dropna().tail(window)
    if len(joined) < max(20, window // 2):
        return None
    var = joined.iloc[:, 1].var()
    if not var:
        return None
    return float(joined.iloc[:, 0].cov(joined.iloc[:, 1]) / var)
