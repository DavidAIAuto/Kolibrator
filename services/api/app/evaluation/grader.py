"""Grade an issued prediction against what actually happened (Phase 3).

Each domain grades with the exact label definition its model was trained on, so the live
track record is comparable with the walk-forward validation numbers:

- FOREX: the bar after the reference bar (`features.make_labels`): UP / RANGE / DOWN on
  close(next) − last_close vs ±k·ATR, the threshold stored at issue time.
- STOCK: the close `HORIZON_BARS[h]` daily bars after the reference day
  (`technicals.direction_labels`): UP if higher, else DOWN.
- SPORTS: the full-time score: HOME / DRAW / AWAY.

Only data strictly after the reference point is read. Nothing is graded until the target
bar (or match) is complete. Abstained predictions are never graded.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pandas as pd
from pandas.tseries.offsets import BDay

from app.engines.forex.features import TF_DELTA
from app.engines.stocks.technicals import HORIZON_BARS, US_CLOSE_UTC_HOUR, completed_daily
from app.evaluation.metrics import brier_multiclass, log_loss

FINISHED_STATUSES = frozenset({"FT"})


@dataclass(frozen=True)
class GradeInput:
    domain: str
    horizon: str
    predicted_outcome: str
    probabilities: Mapping[str, float]
    domain_metrics: Mapping[str, Any]
    expected_range: Mapping[str, float] | None
    expires_at: datetime
    abstained: bool = False


@dataclass(frozen=True)
class Grade:
    actual_outcome: str
    actual_numeric_value: float | None
    is_directional_correct: bool | None
    brier_score: float | None
    log_loss: float | None
    mae: float | None
    rmse_component: float | None
    target_time: datetime | None = None


@dataclass(frozen=True)
class FixtureResult:
    status: str
    home_score_ft: int | None
    away_score_ft: int | None


def _score(g: GradeInput, actual: str) -> tuple[bool | None, float | None, float | None]:
    probs = {k: float(v) for k, v in g.probabilities.items()}
    if actual not in probs:
        return None, None, None
    return g.predicted_outcome == actual, brier_multiclass(probs, actual), log_loss(probs, actual)


def _range_error(g: GradeInput, realised: float) -> tuple[float | None, float | None]:
    r = g.expected_range or {}
    lo, hi = r.get("lower_1sigma"), r.get("upper_1sigma")
    if lo is None or hi is None:
        return None, None
    err = realised - (float(lo) + float(hi)) / 2.0
    return abs(err), err * err


def _price_grade(
    g: GradeInput, actual: str, ref_close: float, close: float, at: pd.Timestamp
) -> Grade:
    correct, bs, ll = _score(g, actual)
    mae, sq = _range_error(g, close)
    return Grade(
        actual_outcome=actual,
        actual_numeric_value=(close / ref_close - 1.0) * 100.0 if ref_close else None,
        is_directional_correct=correct,
        brier_score=bs,
        log_loss=ll,
        mae=mae,
        rmse_component=sq,
        target_time=at.to_pydatetime(),
    )


def grade_forex(g: GradeInput, bars: pd.DataFrame, now: datetime) -> Grade | None:
    """`bars` are the horizon-timeframe bars (index = bar open time, UTC)."""
    if g.abstained or g.horizon not in TF_DELTA:
        return None
    dm = g.domain_metrics
    ref_raw, ref_close, thr = (
        dm.get("reference_bar_open"),
        dm.get("last_close"),
        dm.get("target_threshold"),
    )
    if ref_raw is None or ref_close is None or thr is None or bars.empty:
        return None
    ref_open = pd.Timestamp(ref_raw)
    if ref_open.tzinfo is None:
        ref_open = ref_open.tz_localize("UTC")
    later = bars[pd.DatetimeIndex(bars.index) > ref_open]
    if later.empty:
        return None
    at = pd.Timestamp(later.index[0])
    if at + TF_DELTA[g.horizon] > pd.Timestamp(now):
        return None  # the target bar has not closed yet
    close = float(later["close"].iloc[0])
    chg = close - float(ref_close)
    actual = "UP" if chg > float(thr) else "DOWN" if chg < -float(thr) else "RANGE"
    return _price_grade(g, actual, float(ref_close), close, at)


def stock_reference_day(expires_at: datetime, horizon: str) -> pd.Timestamp:
    """Invert the engine's `expires_at = last_day + BDay(h) + US close`."""
    h = HORIZON_BARS[horizon]
    exp = pd.Timestamp(expires_at)
    return pd.Timestamp((exp - pd.Timedelta(hours=US_CLOSE_UTC_HOUR)).normalize() - BDay(h))


def grade_stock(g: GradeInput, bars: pd.DataFrame, now: datetime) -> Grade | None:
    """`bars` are daily bars. The target is the h-th completed bar after the reference day."""
    if g.abstained or g.horizon not in HORIZON_BARS or bars.empty:
        return None
    done = completed_daily(bars, pd.Timestamp(now))
    if done.empty:
        return None
    days = pd.DatetimeIndex(done.index).normalize()
    ref_day = stock_reference_day(g.expires_at, g.horizon)
    hits = (days == ref_day).nonzero()[0]
    if len(hits) == 0:
        return None
    target = int(hits[0]) + HORIZON_BARS[g.horizon]
    if target >= len(done):
        return None
    ref_close = float(g.domain_metrics.get("last_close") or done["close"].iloc[int(hits[0])])
    close = float(done["close"].iloc[target])
    actual = "UP" if close / ref_close - 1.0 > 0 else "DOWN"
    return _price_grade(g, actual, ref_close, close, pd.Timestamp(done.index[target]))


def grade_sports(g: GradeInput, fx: FixtureResult) -> Grade | None:
    if g.abstained or fx.status not in FINISHED_STATUSES:
        return None
    if fx.home_score_ft is None or fx.away_score_ft is None:
        return None
    diff = fx.home_score_ft - fx.away_score_ft
    actual = "HOME" if diff > 0 else "AWAY" if diff < 0 else "DRAW"
    correct, bs, ll = _score(g, actual)
    return Grade(
        actual_outcome=actual,
        actual_numeric_value=float(diff),
        is_directional_correct=correct,
        brier_score=bs,
        log_loss=ll,
        mae=None,
        rmse_component=None,
    )
