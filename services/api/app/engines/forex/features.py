"""Forex feature pipeline (§7.2). Every feature at bar t uses only data available at the
close of bar t. Higher-timeframe context is joined on the HTF bar's *close* time."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.engines.common import indicators as ind

TF_DELTA: dict[str, pd.Timedelta] = {
    "15m": pd.Timedelta(minutes=15),
    "1h": pd.Timedelta(hours=1),
    "4h": pd.Timedelta(hours=4),
    "1d": pd.Timedelta(days=1),
    "1w": pd.Timedelta(weeks=1),
}

MTF_CONTEXT: dict[str, list[str]] = {
    "15m": ["15m", "1h", "4h"],
    "1h": ["15m", "1h", "4h", "1d"],
    "4h": ["1h", "4h", "1d"],
    "1d": ["4h", "1d", "1w"],
    "1w": ["4h", "1d", "1w"],
}

CLASSES = ["DOWN", "RANGE", "UP"]
TARGET_K = 0.35


def dt_index(df: pd.DataFrame) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(df.index)


def higher_timeframes(horizon: str) -> list[str]:
    order = list(TF_DELTA)
    base = order.index(horizon)
    return [tf for tf in MTF_CONTEXT[horizon] if order.index(tf) > base]


def bars_to_frame(bars: list[dict[str, object]] | pd.DataFrame) -> pd.DataFrame:
    df = bars.copy() if isinstance(bars, pd.DataFrame) else pd.DataFrame(bars)
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return (
        df.sort_values("time")
        .drop_duplicates("time")
        .set_index("time")[["open", "high", "low", "close"]]
        .astype(float)
    )


def _structure_series(df: pd.DataFrame, k: int = 2) -> pd.Series:
    """+1 HH&HL, −1 LH&LL, 0 otherwise, using pivots confirmed k bars after they print."""
    piv = ind.swing_pivots(df, k)
    sh = df["high"].where(piv["swing_high"]).shift(k)  # visible only after confirmation
    sl = df["low"].where(piv["swing_low"]).shift(k)
    last_h, prev_h = sh.ffill(), sh.dropna().shift(1).reindex(df.index).ffill()
    last_l, prev_l = sl.ffill(), sl.dropna().shift(1).reindex(df.index).ffill()
    hh, hl = last_h > prev_h, last_l > prev_l
    lh, ll = last_h < prev_h, last_l < prev_l
    out = pd.Series(0.0, index=df.index)
    out[hh & hl] = 1.0
    out[lh & ll] = -1.0
    out[last_h.isna() | prev_h.isna() | last_l.isna() | prev_l.isna()] = np.nan
    return out


def _ema_stack(close: pd.Series) -> pd.Series:
    e9, e21, e50, e200 = (ind.ema(close, n) for n in (9, 21, 50, 200))
    bull = (e9 > e21) & (e21 > e50) & (e50 > e200)
    bear = (e9 < e21) & (e21 < e50) & (e50 < e200)
    out = pd.Series(0.0, index=close.index)
    out[bull] = 1.0
    out[bear] = -1.0
    out[e200.isna()] = np.nan
    return out


def base_features(df: pd.DataFrame, intraday: bool) -> pd.DataFrame:
    c = df["close"]
    a = ind.atr(df, 14)
    f = pd.DataFrame(index=df.index)
    for n in (9, 21, 50, 200):
        e = ind.ema(c, n)
        f[f"ema{n}_slope"] = (e - e.shift(3)) / a
        f[f"ema{n}_dist"] = (c - e) / a
    f["sma50_200"] = (ind.sma(c, 50) - ind.sma(c, 200)) / a
    dx = ind.adx(df, 14)
    f["adx"] = dx["adx"]
    f["di_diff"] = dx["plus_di"] - dx["minus_di"]
    f["rsi"] = ind.rsi(c, 14)
    m = ind.macd(c)
    f["macd_hist"] = m["hist"] / a
    f["macd_hist_slope"] = m["hist"].diff(3) / a
    bb = ind.bollinger(c)
    f["bb_pct_b"] = bb["pct_b"]
    f["bb_width_pctile"] = ind.rolling_percentile(bb["bandwidth"], 100)
    f["atr_pct"] = a / c
    f["atr_pctile"] = ind.rolling_percentile(a, 100)
    for n in (1, 3, 12):
        f[f"ret_{n}"] = (c - c.shift(n)) / a
    f["structure"] = _structure_series(df)
    f["ema_stack"] = _ema_stack(c)
    if intraday:
        idx = dt_index(df)
        hours = idx.hour + idx.minute / 60.0
        f["hour_sin"] = np.sin(2 * np.pi * hours / 24.0)
        f["hour_cos"] = np.cos(2 * np.pi * hours / 24.0)
    return f


def htf_context(df_htf: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Context columns keyed by the HTF bar's close time (open + duration)."""
    c = df_htf["close"]
    ctx = pd.DataFrame(index=dt_index(df_htf) + TF_DELTA[tf])
    ctx[f"htf_{tf}_ema_stack"] = _ema_stack(c).to_numpy()
    ctx[f"htf_{tf}_structure"] = _structure_series(df_htf).to_numpy()
    ctx[f"htf_{tf}_rsi"] = ind.rsi(c, 14).to_numpy()
    ctx[f"htf_{tf}_ema50_dist"] = ((c - ind.ema(c, 50)) / ind.atr(df_htf, 14)).to_numpy()
    return ctx


def build_features(frames: dict[str, pd.DataFrame], horizon: str) -> pd.DataFrame:
    """Feature matrix on the horizon timeframe with HTF context joined as-of bar close."""
    base = frames[horizon]
    feats = base_features(base, intraday=horizon in ("15m", "1h", "4h"))
    feats.index.name = "time"
    feats["_close_time"] = dt_index(base) + TF_DELTA[horizon]
    feats = feats.reset_index()
    for tf in higher_timeframes(horizon):
        if tf not in frames or frames[tf].empty:
            continue
        ctx = htf_context(frames[tf], tf).reset_index(names="_htf_close").sort_values("_htf_close")
        feats = pd.merge_asof(
            feats.sort_values("_close_time"),
            ctx,
            left_on="_close_time",
            right_on="_htf_close",
            direction="backward",
            allow_exact_matches=True,
        ).drop(columns="_htf_close")
    return feats.set_index("time").drop(columns="_close_time").sort_index()


def make_labels(df: pd.DataFrame, k: float = TARGET_K) -> pd.Series:
    """0=DOWN, 1=RANGE, 2=UP on next-bar close change vs k·ATR(14) at t. Last bar → NaN."""
    a = ind.atr(df, 14)
    chg = df["close"].shift(-1) - df["close"]
    lab = pd.Series(1.0, index=df.index)
    lab[chg > k * a] = 2.0
    lab[chg < -k * a] = 0.0
    lab[chg.isna() | a.isna()] = np.nan
    return lab


# --------------------------------------------------------------------------- S/R levels
@dataclass(frozen=True)
class Level:
    price: float
    touches: int
    kind: str  # SUPPORT | RESISTANCE


def support_resistance(
    df: pd.DataFrame, lookback: int = 200, tol_atr: float = 0.35, top: int = 3
) -> tuple[list[Level], list[Level]]:
    """Greedy tolerance clustering of confirmed swing highs/lows over `lookback` bars."""
    win = df.tail(lookback)
    a = float(ind.atr(df, 14).iloc[-1])
    if not np.isfinite(a) or a <= 0:
        return [], []
    piv = ind.swing_pivots(win)
    prices = np.sort(
        np.concatenate(
            [win["high"][piv["swing_high"]].to_numpy(), win["low"][piv["swing_low"]].to_numpy()]
        )
    )
    clusters: list[list[float]] = []
    for p in prices:
        if clusters and abs(p - float(np.mean(clusters[-1]))) <= tol_atr * a:
            clusters[-1].append(float(p))
        else:
            clusters.append([float(p)])
    close = float(df["close"].iloc[-1])
    levels = [(float(np.mean(c)), len(c)) for c in clusters]
    res = sorted((lv for lv in levels if lv[0] > close), key=lambda t: (-t[1], t[0] - close))[:top]
    sup = sorted((lv for lv in levels if lv[0] < close), key=lambda t: (-t[1], close - t[0]))[:top]
    return (
        [Level(round(p, 6), n, "SUPPORT") for p, n in sorted(sup, key=lambda t: -t[0])],
        [Level(round(p, 6), n, "RESISTANCE") for p, n in sorted(res, key=lambda t: t[0])],
    )


def classic_pivot(df: pd.DataFrame) -> float:
    last = df.iloc[-1]
    return float((last["high"] + last["low"] + last["close"]) / 3.0)


def rule_alignment(frames: dict[str, pd.DataFrame], horizon: str) -> tuple[float, dict[str, float]]:
    """Multi-timeframe rule sub-score s ∈ [−1, 1]: mean of 0.5·EMA-stack + 0.5·structure."""
    per_tf: dict[str, float] = {}
    for tf in MTF_CONTEXT[horizon]:
        df = frames.get(tf)
        if df is None or len(df) < 210:
            continue
        stack = _ema_stack(df["close"]).iloc[-1]
        struct = _structure_series(df).iloc[-1]
        if np.isnan(stack) or np.isnan(struct):
            continue
        per_tf[tf] = 0.5 * float(stack) + 0.5 * float(struct)
    if not per_tf:
        return 0.0, {}
    return float(np.mean(list(per_tf.values()))), per_tf


def rule_probabilities(s: float) -> dict[str, float]:
    """Map alignment s to a distribution: strong agreement → low RANGE mass."""
    p_range = 0.2 + 0.4 * (1.0 - abs(s))
    rest = 1.0 - p_range
    return {"DOWN": rest * (1 - s) / 2, "RANGE": p_range, "UP": rest * (1 + s) / 2}
