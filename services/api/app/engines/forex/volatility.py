"""EWMA / GARCH(1,1) volatility and the horizon volatility cone (§7.2)."""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from scipy.optimize import minimize

EVENT_BAND_MULTIPLIER = 1.35


def log_returns(close: pd.Series) -> NDArray[np.float64]:
    r: NDArray[np.float64] = np.diff(np.log(close.to_numpy(dtype=float)))
    out: NDArray[np.float64] = r[np.isfinite(r)]
    return out


def ewma_sigma(returns: NDArray[np.float64], lam: float = 0.94) -> float:
    """RiskMetrics EWMA one-step-ahead σ."""
    if len(returns) < 20:
        raise ValueError("need ≥ 20 returns for EWMA")
    var = float(np.var(returns[:20]))
    for r in returns[20:]:
        var = lam * var + (1 - lam) * r * r
    return math.sqrt(var)


@dataclass(frozen=True)
class Garch:
    omega: float
    alpha: float
    beta: float
    sigma_next: float


def garch11(returns: NDArray[np.float64]) -> Garch | None:
    """Gaussian QMLE GARCH(1,1) on de-meaned returns. None if it fails to converge or is
    non-stationary, so callers fall back to EWMA."""
    r = returns[-1500:] - returns[-1500:].mean()
    if len(r) < 250:
        return None
    var0 = float(r.var())
    scale = 1.0 / math.sqrt(var0) if var0 > 0 else 1.0
    z = r * scale  # unit-variance for numerical stability

    def nll(theta: NDArray[np.float64]) -> float:
        w, a, b = theta
        if w <= 0 or a < 0 or b < 0 or a + b >= 0.999:
            return 1e10
        h = np.empty_like(z)
        h[0] = 1.0
        for t in range(1, len(z)):
            h[t] = w + a * z[t - 1] ** 2 + b * h[t - 1]
        return float(0.5 * np.sum(np.log(h) + z**2 / h))

    res = minimize(
        nll,
        x0=np.array([0.05, 0.08, 0.9]),
        method="L-BFGS-B",
        bounds=[(1e-6, 1.0), (0.0, 0.5), (0.0, 0.998)],
    )
    w, a, b = (float(x) for x in res.x)
    if not res.success or a + b >= 0.999:
        return None
    h = 1.0
    for t in range(1, len(z)):
        h = w + a * z[t - 1] ** 2 + b * h
    h_next = w + a * z[-1] ** 2 + b * h
    return Garch(w / scale**2, a, b, math.sqrt(h_next) / scale)


@dataclass(frozen=True)
class VolCone:
    sigma: float  # one-bar log-return σ used
    method: str
    lower_1s: float
    upper_1s: float
    lower_2s: float
    upper_2s: float
    event_expanded: bool


def volatility_cone(
    close: pd.Series, *, horizon_bars: int = 1, event_in_horizon: bool = False
) -> VolCone:
    r = log_returns(close)
    g = garch11(r)
    sigma, method = (g.sigma_next, "GARCH(1,1)") if g else (ewma_sigma(r), "EWMA(0.94)")
    s_h = sigma * math.sqrt(horizon_bars)
    if event_in_horizon:
        s_h *= EVENT_BAND_MULTIPLIER
    p = float(close.iloc[-1])
    return VolCone(
        sigma=sigma,
        method=method,
        lower_1s=p * math.exp(-s_h),
        upper_1s=p * math.exp(s_h),
        lower_2s=p * math.exp(-2 * s_h),
        upper_2s=p * math.exp(2 * s_h),
        event_expanded=event_in_horizon,
    )


def volatility_regime(atr_percentile: float | None, event_in_horizon: bool) -> str:
    if event_in_horizon:
        return "EXTREME_EVENT"
    if atr_percentile is None or not np.isfinite(atr_percentile):
        return "NORMAL"
    if atr_percentile < 0.2:
        return "LOW_COMPRESSION"
    if atr_percentile > 0.8:
        return "ELEVATED"
    return "NORMAL"
