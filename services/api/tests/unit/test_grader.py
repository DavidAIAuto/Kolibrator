from datetime import UTC, datetime

import pandas as pd
import pytest

from app.evaluation.grader import (
    FixtureResult,
    GradeInput,
    grade_forex,
    grade_sports,
    grade_stock,
    stock_reference_day,
)
from app.evaluation.performance import GradedRow, base_rate_scores, slices, summarize

FX_PROBS = {"DOWN": 0.2, "RANGE": 0.3, "UP": 0.5}


def _bars(start: str, closes: list[float], freq: str) -> pd.DataFrame:
    idx = pd.date_range(start, periods=len(closes), freq=freq, tz="UTC")
    return pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes}, index=idx)


def _fx_input(ref_open: str, last_close: float = 1.1000, thr: float = 0.0010) -> GradeInput:
    ref = pd.Timestamp(ref_open)
    return GradeInput(
        domain="FOREX",
        horizon="1h",
        predicted_outcome="UP",
        probabilities=FX_PROBS,
        domain_metrics={
            "reference_bar_open": ref.isoformat(),
            "last_close": last_close,
            "target_threshold": thr,
        },
        expected_range={"lower_1sigma": 1.0990, "upper_1sigma": 1.1010},
        expires_at=(ref + pd.Timedelta(hours=2)).to_pydatetime(),
    )


# ------------------------------------------------------------------ forex
@pytest.mark.parametrize(
    ("next_close", "label"),
    [(1.1020, "UP"), (1.0980, "DOWN"), (1.1005, "RANGE"), (1.1010, "RANGE")],
)
def test_forex_labels_mirror_training_threshold(next_close: float, label: str) -> None:
    bars = _bars("2025-01-06 10:00", [1.1000, next_close, 1.2], "1h")
    g = grade_forex(_fx_input("2025-01-06 10:00"), bars, datetime(2025, 1, 7, tzinfo=UTC))
    assert g is not None
    assert g.actual_outcome == label
    assert g.is_directional_correct is (label == "UP")
    assert g.brier_score is not None and 0.0 <= g.brier_score <= 2.0
    assert g.target_time == datetime(2025, 1, 6, 11, tzinfo=UTC)


def test_forex_uses_only_bars_after_reference() -> None:
    """No look-ahead the other way either: bars at or before the reference never count."""
    bars = _bars("2025-01-06 08:00", [9.0, 9.0, 1.1000, 1.1020], "1h")
    g = grade_forex(_fx_input("2025-01-06 10:00"), bars, datetime(2025, 1, 7, tzinfo=UTC))
    assert g is not None and g.actual_outcome == "UP"
    assert g.actual_numeric_value == pytest.approx((1.1020 / 1.1000 - 1) * 100)


def test_forex_waits_for_target_bar_to_close() -> None:
    bars = _bars("2025-01-06 10:00", [1.1000, 1.1020], "1h")
    early = datetime(2025, 1, 6, 11, 30, tzinfo=UTC)
    assert grade_forex(_fx_input("2025-01-06 10:00"), bars, early) is None
    on_time = datetime(2025, 1, 6, 12, 0, tzinfo=UTC)
    assert grade_forex(_fx_input("2025-01-06 10:00"), bars, on_time) is not None


def test_forex_range_error_against_band_midpoint() -> None:
    bars = _bars("2025-01-06 10:00", [1.1000, 1.1020], "1h")
    g = grade_forex(_fx_input("2025-01-06 10:00"), bars, datetime(2025, 1, 7, tzinfo=UTC))
    assert g is not None and g.mae == pytest.approx(0.0020)


def test_abstained_is_never_graded() -> None:
    g = _fx_input("2025-01-06 10:00")
    abstained = GradeInput(**{**g.__dict__, "abstained": True})
    bars = _bars("2025-01-06 10:00", [1.1000, 1.1020], "1h")
    assert grade_forex(abstained, bars, datetime(2025, 1, 7, tzinfo=UTC)) is None


def test_missing_reference_fields_are_ungradeable() -> None:
    g = GradeInput(
        domain="FOREX",
        horizon="1h",
        predicted_outcome="UP",
        probabilities=FX_PROBS,
        domain_metrics={},
        expected_range=None,
        expires_at=datetime(2025, 1, 6, 12, tzinfo=UTC),
    )
    bars = _bars("2025-01-06 10:00", [1.1000, 1.1020], "1h")
    assert grade_forex(g, bars, datetime(2025, 1, 7, tzinfo=UTC)) is None


# ------------------------------------------------------------------ stocks
def _stock_input(ref_day: str, horizon: str, last_close: float) -> GradeInput:
    from pandas.tseries.offsets import BDay

    h = {"1d": 1, "1w": 5, "1m": 21}[horizon]
    exp = pd.Timestamp(ref_day, tz="UTC") + BDay(h) + pd.Timedelta(hours=21)
    return GradeInput(
        domain="STOCK",
        horizon=horizon,
        predicted_outcome="UP",
        probabilities={"DOWN": 0.4, "UP": 0.6},
        domain_metrics={"last_close": last_close},
        expected_range=None,
        expires_at=exp.to_pydatetime(),
    )


def test_stock_reference_day_inverts_engine_expiry() -> None:
    g = _stock_input("2025-01-06", "1w", 100.0)
    assert stock_reference_day(g.expires_at, "1w") == pd.Timestamp("2025-01-06", tz="UTC")


def test_stock_grades_h_bars_after_reference() -> None:
    closes = [100.0, 101, 102, 103, 104, 99.0, 150.0]  # 5th bar after the reference: 99
    bars = _bars("2025-01-06", closes, "B")
    g = grade_stock(_stock_input("2025-01-06", "1w", 100.0), bars, datetime(2025, 2, 1, tzinfo=UTC))
    assert g is not None
    assert g.actual_outcome == "DOWN"
    assert g.is_directional_correct is False
    assert g.brier_score == pytest.approx(0.6**2 + 0.6**2)


def test_stock_waits_for_enough_completed_bars() -> None:
    bars = _bars("2025-01-06", [100.0, 101, 102], "B")
    g = grade_stock(_stock_input("2025-01-06", "1w", 100.0), bars, datetime(2025, 2, 1, tzinfo=UTC))
    assert g is None


def test_stock_incomplete_daily_bar_is_ignored() -> None:
    bars = _bars("2025-01-06", [100.0, 105.0], "B")
    before_close = datetime(2025, 1, 7, 15, tzinfo=UTC)  # US session still open
    assert grade_stock(_stock_input("2025-01-06", "1d", 100.0), bars, before_close) is None
    after_close = datetime(2025, 1, 7, 22, tzinfo=UTC)
    g = grade_stock(_stock_input("2025-01-06", "1d", 100.0), bars, after_close)
    assert g is not None and g.actual_outcome == "UP"


# ------------------------------------------------------------------ sports
def _sports_input() -> GradeInput:
    return GradeInput(
        domain="SPORTS",
        horizon="PRE_MATCH",
        predicted_outcome="HOME",
        probabilities={"HOME": 0.5, "DRAW": 0.3, "AWAY": 0.2},
        domain_metrics={},
        expected_range=None,
        expires_at=datetime(2025, 1, 6, tzinfo=UTC),
    )


@pytest.mark.parametrize(("h", "a", "label"), [(2, 1, "HOME"), (1, 1, "DRAW"), (0, 3, "AWAY")])
def test_sports_full_time_result(h: int, a: int, label: str) -> None:
    g = grade_sports(_sports_input(), FixtureResult("FT", h, a))
    assert g is not None and g.actual_outcome == label
    assert g.actual_numeric_value == h - a


def test_sports_unfinished_match_waits() -> None:
    assert grade_sports(_sports_input(), FixtureResult("SCHEDULED", None, None)) is None
    assert grade_sports(_sports_input(), FixtureResult("FT", None, 1)) is None


# ------------------------------------------------------------------ performance
def _row(pred: str, actual: str, p_up: float, horizon: str = "1h") -> GradedRow:
    probs = {"DOWN": 1 - p_up, "UP": p_up}
    bs = sum((v - (1.0 if k == actual else 0.0)) ** 2 for k, v in probs.items())
    return GradedRow("STOCK", horizon, "m v1", None, probs, pred, actual, bs, None, pred == actual)


def test_base_rate_is_constant_forecast_of_observed_frequencies() -> None:
    rows = [_row("UP", "UP", 0.6), _row("UP", "UP", 0.6), _row("UP", "DOWN", 0.6)]
    # Frequencies: UP 2/3, DOWN 1/3 → per-row Brier of that constant forecast.
    up_hit = (1 / 3) ** 2 + (1 / 3) ** 2
    down_hit = (2 / 3) ** 2 + (2 / 3) ** 2
    assert base_rate_scores(rows) == pytest.approx([up_hit, up_hit, down_hit])


def test_summary_and_slices() -> None:
    rows = [_row("UP", "UP", 0.9), _row("DOWN", "DOWN", 0.1), _row("UP", "DOWN", 0.55, "1d")]
    s = summarize(rows)
    assert s.count == 3
    assert s.directional_accuracy == pytest.approx(2 / 3)
    assert s.brier is not None and s.base_rate_brier is not None
    assert s.beats_base_rate is (s.brier < s.base_rate_brier)
    by = dict(slices(rows)["horizon"])
    assert by["STOCK · 1h"].count == 2 and by["STOCK · 1d"].count == 1


def test_empty_summary() -> None:
    s = summarize([])
    assert s.count == 0 and s.brier is None and s.beats_base_rate is None


def test_ece_ignores_rows_without_correctness() -> None:
    r = _row("UP", "UP", 0.8)
    unscored = GradedRow("STOCK", "1h", "m", None, r.probabilities, "UP", "X", None, None, None)
    s = summarize([r, unscored])
    assert s.ece == pytest.approx(0.2)
