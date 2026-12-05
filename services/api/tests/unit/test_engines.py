"""End-to-end engine runs on synthetic data: contracts, abstention, four-metric separation."""

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app.engines.common.abstention import (
    confidence_label,
    data_quality_score,
    evaluate_abstention,
    fx_separation_ok,
    model_confidence,
)
from app.engines.common.calibration import MulticlassIsotonicCalibrator
from app.engines.common.registry import ModelArtifact
from app.engines.common.walkforward import train_walk_forward, walk_forward_splits
from app.engines.forex import features as F
from app.engines.forex.engine import EconEvent, FxInstrumentMeta, analyze_forex
from app.engines.sports import dixon_coles as dc
from app.engines.sports import features as sf
from app.engines.sports.devig import OddsQuote
from app.engines.sports.engine import FixtureContext, SportsInputs, analyze_fixture
from app.engines.stocks import technicals as tc
from app.engines.stocks.engine import StockInputs, analyze_stock
from app.evaluation.metrics import (
    brier_multiclass,
    clv_pct,
    expected_calibration_error,
    log_loss,
)
from app.schemas.prediction import ConfidenceLabel, FreshnessStatus, PredictionEvidencePack
from tests.helpers import resample_ohlc, synthetic_ohlc

EURUSD = FxInstrumentMeta("EUR/USD", "EUR", "USD", 0.0001, "MAJOR")


# ------------------------------------------------------------------ common gate
def test_data_quality_deductions() -> None:
    assert data_quality_score(FreshnessStatus.LIVE, "1h", []).score == 1.0
    assert data_quality_score(FreshnessStatus.STALE, "1d", []).score == 0.6
    assert data_quality_score(FreshnessStatus.DELAYED_15M, "1h", []).score == 0.85
    assert data_quality_score(FreshnessStatus.DELAYED_15M, "1d", []).score == 1.0
    assert data_quality_score(FreshnessStatus.LIVE, "1h", ["a", "b"]).score == 0.8


def test_confidence_mapping_and_penalty() -> None:
    assert confidence_label(39.9) == ConfidenceLabel.LOW
    assert confidence_label(40) == ConfidenceLabel.MODERATE
    assert confidence_label(70) == ConfidenceLabel.MODERATE
    assert confidence_label(70.1) == ConfidenceLabel.HIGH
    sharp = {"UP": 0.8, "DOWN": 0.1, "RANGE": 0.1}
    agree = model_confidence(sharp, [sharp, sharp])
    disagree = model_confidence(sharp, [sharp, {"UP": 0.1, "DOWN": 0.8, "RANGE": 0.1}])
    assert agree.score > disagree.score
    assert model_confidence(sharp, [sharp], event_penalty=25).score == pytest.approx(
        agree.score - 25
    )
    uniform = {"UP": 1 / 3, "DOWN": 1 / 3, "RANGE": 1 / 3}
    assert model_confidence(uniform, [uniform]).components["sharpness"] == pytest.approx(0.0)
    assert model_confidence(sharp, [sharp], cap=70).label != ConfidenceLabel.HIGH


@pytest.mark.parametrize(
    ("kwargs", "abstain", "fragment"),
    [
        ({"data_quality": 0.6}, True, "Data quality"),
        ({"imminent_binary_event": "USD CPI"}, True, "within 2h"),
        ({"imminent_binary_event": "USD CPI", "horizon": "4h"}, False, None),
        ({"separation_ok": False}, False, None),  # weak signal → low-confidence lean
        ({"extra_block": "no model"}, True, "no model"),
        ({}, False, None),
    ],
)
def test_abstention_rules(kwargs: dict[str, object], abstain: bool, fragment: str | None) -> None:
    base: dict[str, object] = {
        "data_quality": 0.9,
        "horizon": "1h",
        "probs": {"UP": 0.6, "DOWN": 0.4},
    }
    d = evaluate_abstention(**{**base, **kwargs})  # type: ignore[arg-type]
    assert d.abstained is abstain
    if fragment:
        assert fragment in (d.reason or "")


def test_weak_signal_is_issued_as_low_confidence_lean() -> None:
    from app.engines.common.abstention import (
        Confidence,
        weak_signal_confidence,
        weak_signal_note,
    )

    d = evaluate_abstention(
        data_quality=0.9, horizon="1d", probs={"UP": 0.52, "DOWN": 0.48}, separation_ok=False
    )
    assert not d.abstained and d.weak_signal
    capped = weak_signal_confidence(Confidence(80.0, ConfidenceLabel.HIGH, {}))
    assert capped.label == ConfidenceLabel.LOW and capped.score <= 39.0
    assert "slight lean" in weak_signal_note({"UP": 0.52, "DOWN": 0.48})


def test_fx_separation_threshold() -> None:
    assert not fx_separation_ok({"UP": 0.53, "DOWN": 0.2, "RANGE": 0.27})
    assert fx_separation_ok({"UP": 0.54, "DOWN": 0.2, "RANGE": 0.26})
    assert fx_separation_ok({"UP": 0.2, "DOWN": 0.25, "RANGE": 0.55})


# ------------------------------------------------------------------ metrics
def test_metrics() -> None:
    p = {"HOME": 0.5, "DRAW": 0.3, "AWAY": 0.2}
    assert brier_multiclass(p, "HOME") == pytest.approx(0.25 + 0.09 + 0.04)
    assert 0 <= brier_multiclass(p, "AWAY") <= 2
    assert log_loss(p, "DRAW") == pytest.approx(-math.log(0.3))
    assert expected_calibration_error([0.9, 0.9], [1, 1]) == pytest.approx(0.1)
    assert clv_pct(2.2, 2.0) == pytest.approx(10.0)


def test_isotonic_calibration_improves_overconfident_model() -> None:
    rng = np.random.default_rng(0)
    y = rng.integers(0, 3, 3000)
    raw = np.full((3000, 3), 0.05)
    raw[np.arange(3000), y] = 0.9  # right…
    flip = rng.random(3000) < 0.5  # …only half the time: overconfident
    raw[flip] = np.roll(raw[flip], 1, axis=1)
    cal = MulticlassIsotonicCalibrator(3).fit(raw[:2000], y[:2000]).transform(raw[2000:])
    assert np.allclose(cal.sum(axis=1), 1.0)
    conf_raw = raw[2000:].max(axis=1)
    conf_cal = cal.max(axis=1)
    hit = raw[2000:].argmax(axis=1) == y[2000:]
    assert expected_calibration_error(conf_cal, hit) < expected_calibration_error(conf_raw, hit)


def test_walk_forward_splits_are_ordered_with_gap() -> None:
    for tr, te in walk_forward_splits(1000, 5, gap=5):
        assert tr.max() + 5 < te.min()


# ------------------------------------------------------------------ forex end-to-end
@pytest.fixture(scope="module")
def fx_setup() -> tuple[dict[str, pd.DataFrame], ModelArtifact, datetime]:
    h1 = synthetic_ohlc(24 * 220, "1h", seed=11)
    frames = {
        "1h": h1,
        "4h": resample_ohlc(h1, "4h"),
        "1d": resample_ohlc(h1, "1D"),
        "15m": synthetic_ohlc(10, "15min"),
    }
    X = F.build_features(frames, "1h")
    y = F.make_labels(h1).reindex(X.index)
    ok = y.notna() & X["ema200_dist"].notna()
    wf = train_walk_forward(
        X[ok], y[ok].to_numpy(dtype=np.int64), F.CLASSES, n_splits=3, params={"n_estimators": 60}
    )
    art = ModelArtifact(
        "FOREX",
        "fx_lgbm_1h",
        "test",
        wf.feature_names,
        {"model": wf.model, "calibrator": wf.calibrator},
        wf.validation,
    )
    as_of = (h1.index[-1] + pd.Timedelta(hours=1)).to_pydatetime()
    return frames, art, as_of


def test_forex_engine_end_to_end(
    fx_setup: tuple[dict[str, pd.DataFrame], ModelArtifact, datetime],
) -> None:
    frames, art, as_of = fx_setup
    r = analyze_forex(
        meta=EURUSD,
        horizon="1h",
        frames=frames,
        freshness=FreshnessStatus.LIVE,
        provider_timestamps={"twelvedata": as_of},
        events=[],
        model=art,
        as_of=as_of,
    )
    pack = r.evidence_pack()  # validates Σp = 1 when not abstained
    assert set(r.probabilities) == {"DOWN", "RANGE", "UP"}
    assert math.isclose(sum(r.probabilities.values()), 1.0, abs_tol=1e-9)
    assert 0 <= r.confidence.score <= 100 and 0 <= r.data_quality.score <= 1
    assert r.historical_accuracy.sample_size > 0 and r.historical_accuracy.brier_score is not None
    rng_ = r.expected_range
    assert (
        rng_
        and rng_["lower_2sigma"]
        < rng_["lower_1sigma"]
        < rng_["upper_1sigma"]
        < rng_["upper_2sigma"]
    )
    assert {"support_levels", "resistance_levels", "pivot", "volatility_regime"} <= set(
        r.domain_metrics
    )
    assert r.top_drivers and math.isclose(sum(d.weight for d in r.top_drivers), 1.0, abs_tol=1e-3)
    assert isinstance(pack, PredictionEvidencePack)
    if r.abstention.abstained:
        assert r.predicted_outcome == "ABSTAIN"


def test_forex_abstains_on_imminent_event(
    fx_setup: tuple[dict[str, pd.DataFrame], ModelArtifact, datetime],
) -> None:
    frames, art, as_of = fx_setup
    nfp = EconEvent("Non-Farm Payrolls", "USD", "HIGH", as_of + timedelta(minutes=45))
    r = analyze_forex(
        meta=EURUSD,
        horizon="1h",
        frames=frames,
        freshness=FreshnessStatus.LIVE,
        provider_timestamps={},
        events=[nfp],
        model=art,
        as_of=as_of,
    )
    assert r.abstention.abstained and "within 2h" in (r.abstention.reason or "")
    assert r.predicted_outcome == "ABSTAIN"
    assert r.domain_metrics["volatility_regime"] == "EXTREME_EVENT"
    assert r.domain_metrics["bands_event_expanded"] is True
    assert r.confidence.components["event_penalty"] >= 20


def test_forex_without_model_abstains_but_reports_structure(
    fx_setup: tuple[dict[str, pd.DataFrame], ModelArtifact, datetime],
) -> None:
    frames, _, as_of = fx_setup
    r = analyze_forex(
        meta=EURUSD,
        horizon="1h",
        frames=frames,
        freshness=FreshnessStatus.LIVE,
        provider_timestamps={},
        events=[],
        model=None,
        as_of=as_of,
    )
    assert r.abstention.abstained and "No validated FX model" in (r.abstention.reason or "")
    assert r.probabilities == {} and r.expected_range is not None
    assert r.historical_accuracy.sample_size == 0


def test_forex_stale_feed_triggers_quality_abstention(
    fx_setup: tuple[dict[str, pd.DataFrame], ModelArtifact, datetime],
) -> None:
    frames, art, as_of = fx_setup
    r = analyze_forex(
        meta=EURUSD,
        horizon="1h",
        frames=frames,
        freshness=FreshnessStatus.STALE,
        provider_timestamps={},
        events=None,
        model=art,
        as_of=as_of,
    )
    assert r.data_quality.score == pytest.approx(0.5)  # −0.40 stale, −0.10 calendar
    assert r.abstention.abstained and "Data quality" in (r.abstention.reason or "")
    assert "economic_calendar" in r.missing_fields


# ------------------------------------------------------------------ stocks end-to-end
def test_stock_engine_end_to_end_with_earnings_risk() -> None:
    d = synthetic_ohlc(900, "1D", seed=21, price=180.0, vol=0.015, volume=True)
    spy = synthetic_ohlc(900, "1D", seed=22, price=500.0, vol=0.01, volume=True)
    X = tc.technical_features(d, spy)
    y = tc.direction_labels(d, "1w").reindex(X.index)
    ok = y.notna() & X["ema200_dist"].notna()
    wf = train_walk_forward(
        X[ok],
        y[ok].to_numpy(dtype=np.int64),
        ["DOWN", "UP"],
        n_splits=3,
        gap=5,
        params={"n_estimators": 60},
    )
    art = ModelArtifact(
        "STOCK",
        "stk_lgbm_1w",
        "test",
        wf.feature_names,
        {"model": wf.model, "calibrator": wf.calibrator},
        wf.validation,
    )
    as_of = (d.index[-1] + pd.Timedelta(hours=22)).to_pydatetime()
    inputs = StockInputs(
        "SYN",
        d,
        spy,
        fundamentals=[],
        peer_metrics=[],
        next_earnings=(as_of + timedelta(days=2)).date(),
        earnings_feed_ok=True,
        past_earnings=[d.index[300].date(), d.index[363].date(), d.index[426].date()],
    )
    r = analyze_stock(
        inputs=inputs,
        horizon="1w",
        model=art,
        freshness=FreshnessStatus.EOD,
        provider_timestamps={},
        as_of=as_of,
    )
    r.evidence_pack()
    assert r.domain_metrics["binary_earnings_risk"] is True
    assert r.confidence.score <= 70  # capped at MODERATE
    assert "fundamentals" in r.missing_fields
    assert r.domain_metrics["post_earnings_avg_abs_move"] is not None
    if not r.abstention.abstained:
        assert set(r.probabilities) == {"DOWN", "UP"}


# ------------------------------------------------------------------ sports end-to-end
def test_sports_engine_end_to_end() -> None:
    from tests.unit.test_dixon_coles import _simulate

    matches, _ = _simulate(seasons=2)
    params = dc.fit_dixon_coles(matches, xi=0.0)
    art = ModelArtifact(
        "SPORTS",
        "dixon_coles",
        "test",
        [],
        {"params": {"EPL": params}},
        {"brier": 0.6, "log_loss": 1.0, "sample_size": 120, "base_rate_brier": 0.63},
    )
    kickoff = datetime(2026, 11, 22, 15, tzinfo=UTC)
    ctx = FixtureContext(
        "fx1", "EPL", "T10", "T01", "Ten FC", "One FC", kickoff, lineup_confirmed=False
    )
    hist = [
        sf.TeamMatch(t, "X", kickoff - timedelta(days=4 * i + 3), True, 1, 1, 1.2, 1.1)
        for t in ("T10", "T01")
        for i in range(8)
    ]
    hist += [
        sf.TeamMatch("T10", "X", kickoff + timedelta(days=1), True, 9, 0, 9.0, 0.1)
    ]  # leak bait
    odds = [
        OddsQuote("pinnacle", s, o) for s, o in (("HOME", 1.70), ("DRAW", 3.90), ("AWAY", 5.20))
    ]
    r = analyze_fixture(
        ctx=ctx,
        inputs=SportsInputs(hist, odds, home_absences=[], away_absences=[]),
        model=art,
        freshness=FreshnessStatus.LIVE,
        provider_timestamps={},
        as_of=kickoff - timedelta(hours=5),
    )
    r.evidence_pack()
    assert set(r.probabilities) == {"HOME", "DRAW", "AWAY"}
    assert r.probabilities["HOME"] > r.probabilities["AWAY"]
    m = r.domain_metrics
    assert "market_devigged" in r.sub_models and m["value_table"]
    assert math.isclose(sum(m["markets"]["1X2"].values()), 1.0, abs_tol=1e-3)
    assert r.expires_at > kickoff


def test_sports_engine_unknown_team_abstains() -> None:
    from tests.unit.test_dixon_coles import _simulate

    params = dc.fit_dixon_coles(_simulate(seasons=1)[0], xi=0.0)
    art = ModelArtifact("SPORTS", "dixon_coles", "t", [], {"params": {"EPL": params}})
    kickoff = datetime(2026, 11, 22, 15, tzinfo=UTC)
    ctx = FixtureContext("f", "EPL", "T01", "PROMOTED", "One", "Promoted", kickoff, True)
    r = analyze_fixture(
        ctx=ctx,
        inputs=SportsInputs([], None),
        model=art,
        freshness=FreshnessStatus.LIVE,
        provider_timestamps={},
        as_of=kickoff,
    )
    assert r.abstention.abstained and r.predicted_outcome == "ABSTAIN"
    assert "bookmaker_odds" in r.missing_fields


# ------------------------------------------------------------------ no-data path (regression)
def _empty_bars() -> pd.DataFrame:
    """Shape returned by mrepo.load_ohlcv when nothing is stored and providers are down."""
    return pd.DataFrame(columns=["open", "high", "low", "close", "volume"]).set_index(
        pd.DatetimeIndex([], tz="UTC", name="time")
    )


def test_forex_with_no_data_abstains_unavailable() -> None:
    now = datetime(2026, 11, 21, 12, tzinfo=UTC)
    frames = {tf: _empty_bars() for tf in F.MTF_CONTEXT["1h"]}
    r = analyze_forex(
        meta=EURUSD,
        horizon="1h",
        frames=frames,
        freshness=FreshnessStatus.UNAVAILABLE,
        provider_timestamps={},
        events=None,
        model=None,
        as_of=now,
    )
    r.evidence_pack()
    assert r.abstention.abstained and r.predicted_outcome == "ABSTAIN"
    assert r.probabilities == {} and r.expected_range is None
    assert r.data_quality.score < 0.65
    assert any(m.startswith("price_history_depth") for m in r.missing_fields)


def test_stock_with_no_data_abstains_unavailable() -> None:
    now = datetime(2026, 11, 21, 22, tzinfo=UTC)
    inputs = StockInputs(
        "SYN",
        _empty_bars(),
        _empty_bars(),
        fundamentals=None,
        peer_metrics=[],
        next_earnings=None,
        earnings_feed_ok=False,
        past_earnings=[],
    )
    r = analyze_stock(
        inputs=inputs,
        horizon="1w",
        model=None,
        freshness=FreshnessStatus.UNAVAILABLE,
        provider_timestamps={},
        as_of=now,
    )
    r.evidence_pack()
    assert r.abstention.abstained and r.probabilities == {}
    assert {"fundamentals", "earnings_calendar"} <= set(r.missing_fields)


def test_confidence_reflects_track_record() -> None:
    from app.engines.common.abstention import beats_baseline

    assert beats_baseline({"brier": 0.49, "base_rate_brier": 0.55})
    assert not beats_baseline({"brier": 0.50, "base_rate_brier": 0.4997})  # no edge
    assert not beats_baseline({})  # unproven counts as no edge
    assert not beats_baseline(None)


# ------------------------------------------------------------------ no proven edge → no call
def test_edge_block_reason() -> None:
    from app.engines.common.abstention import NO_EDGE_REASON, edge_block

    assert edge_block({"brier": 0.49, "base_rate_brier": 0.55}) is None
    assert edge_block({"brier": 0.5000, "base_rate_brier": 0.4997}) == NO_EDGE_REASON
    assert edge_block(None) == NO_EDGE_REASON


def _stock_model_and_inputs() -> tuple[ModelArtifact, StockInputs, datetime]:
    d = synthetic_ohlc(900, "1D", seed=31, price=120.0, vol=0.015, volume=True)
    spy = synthetic_ohlc(900, "1D", seed=32, price=500.0, vol=0.01, volume=True)
    X = tc.technical_features(d, spy)
    y = tc.direction_labels(d, "1w").reindex(X.index)
    ok = y.notna() & X["ema200_dist"].notna()
    wf = train_walk_forward(
        X[ok],
        y[ok].to_numpy(dtype=np.int64),
        ["DOWN", "UP"],
        n_splits=3,
        gap=5,
        params={"n_estimators": 40},
    )
    art = ModelArtifact(
        "STOCK",
        "stk_lgbm_1w",
        "t",
        wf.feature_names,
        {"model": wf.model, "calibrator": wf.calibrator},
        wf.validation,
    )
    as_of = (d.index[-1] + pd.Timedelta(hours=22)).to_pydatetime()
    inputs = StockInputs(
        "SYN",
        d,
        spy,
        fundamentals=[],
        peer_metrics=[],
        next_earnings=None,
        earnings_feed_ok=True,
        past_earnings=[],
    )
    return art, inputs, as_of


def test_stock_without_edge_abstains_with_plain_reason() -> None:
    from dataclasses import replace

    from app.engines.common.abstention import NO_EDGE_REASON

    art, inputs, as_of = _stock_model_and_inputs()
    no_edge = replace(
        art, validation={"brier": 0.5000, "base_rate_brier": 0.4994, "sample_size": 28785}
    )
    r = analyze_stock(
        inputs=inputs,
        horizon="1w",
        model=no_edge,
        freshness=FreshnessStatus.EOD,
        provider_timestamps={},
        as_of=as_of,
    )
    assert r.abstention.abstained and r.abstention.reason == NO_EDGE_REASON
    assert r.predicted_outcome == "ABSTAIN"
    assert r.expected_range is not None  # the price range is still reported

    edge = replace(art, validation={"brier": 0.48, "base_rate_brier": 0.50, "sample_size": 28785})
    r2 = analyze_stock(
        inputs=inputs,
        horizon="1w",
        model=edge,
        freshness=FreshnessStatus.EOD,
        provider_timestamps={},
        as_of=as_of,
    )
    assert r2.abstention.reason != NO_EDGE_REASON


def test_forex_without_edge_abstains(
    fx_setup: tuple[dict[str, pd.DataFrame], ModelArtifact, datetime],
) -> None:
    from dataclasses import replace

    from app.engines.common.abstention import NO_EDGE_REASON

    frames, art, as_of = fx_setup
    no_edge = replace(art, validation={"brier": 0.60, "base_rate_brier": 0.55})
    r = analyze_forex(
        meta=EURUSD,
        horizon="1h",
        frames=frames,
        freshness=FreshnessStatus.LIVE,
        provider_timestamps={},
        events=[],
        model=no_edge,
        as_of=as_of,
    )
    assert r.abstention.abstained and r.abstention.reason == NO_EDGE_REASON


def test_sports_without_edge_falls_back_to_bookmaker_consensus() -> None:
    from tests.unit.test_dixon_coles import _simulate

    params = dc.fit_dixon_coles(_simulate(seasons=2)[0], xi=0.0)
    art = ModelArtifact(
        "SPORTS",
        "dixon_coles",
        "t",
        [],
        {"params": {"EPL": params}},
        {"brier": 0.66, "base_rate_brier": 0.63, "sample_size": 120},
    )
    kickoff = datetime(2026, 11, 22, 15, tzinfo=UTC)
    ctx = FixtureContext("fx2", "EPL", "T10", "T01", "Ten FC", "One FC", kickoff, False)
    hist = [
        sf.TeamMatch(t, "X", kickoff - timedelta(days=4 * i + 3), True, 1, 1, 1.2, 1.1)
        for t in ("T10", "T01")
        for i in range(8)
    ]
    odds = [
        OddsQuote("pinnacle", s, o) for s, o in (("HOME", 1.70), ("DRAW", 3.90), ("AWAY", 5.20))
    ]
    r = analyze_fixture(
        ctx=ctx,
        inputs=SportsInputs(hist, odds, home_absences=[], away_absences=[]),
        model=art,
        freshness=FreshnessStatus.LIVE,
        provider_timestamps={},
        as_of=kickoff - timedelta(hours=5),
    )
    assert r.domain_metrics.get("forecast_source") == "bookmaker_consensus"
    assert "dixon_coles" not in r.sub_models and "market_devigged" in r.sub_models


def test_sports_badge_follows_what_the_forecast_is_built_on() -> None:
    """A rating forecast is as fresh as its ratings; stale odds next to it are reported
    separately (odds_freshness) instead of labelling the whole forecast out of date."""
    from tests.unit.test_dixon_coles import _simulate

    params = dc.fit_dixon_coles(_simulate(seasons=2)[0], xi=0.0)
    kickoff = datetime(2026, 11, 22, 15, tzinfo=UTC)
    ctx = FixtureContext("fx3", "EPL", "T10", "T01", "Ten FC", "One FC", kickoff, False)
    hist = [
        sf.TeamMatch(t, "X", kickoff - timedelta(days=4 * i + 3), True, 1, 1, 1.2, 1.1)
        for t in ("T10", "T01")
        for i in range(8)
    ]
    odds = [
        OddsQuote("pinnacle", s, o) for s, o in (("HOME", 1.70), ("DRAW", 3.90), ("AWAY", 5.20))
    ]
    rated = ModelArtifact(
        "SPORTS",
        "dixon_coles",
        "t",
        [],
        {"params": {"EPL": params}},
        {"brier": 0.60, "base_rate_brier": 0.63, "sample_size": 120},
    )
    r = analyze_fixture(
        ctx=ctx,
        inputs=SportsInputs(hist, odds, home_absences=[], away_absences=[]),
        model=rated,
        freshness=FreshnessStatus.STALE,
        provider_timestamps={},
        as_of=kickoff - timedelta(hours=30),
        ratings_freshness=FreshnessStatus.LIVE,
    )
    assert r.domain_metrics["forecast_source"] == "dixon_coles_xg"
    assert r.freshness == FreshnessStatus.LIVE
    assert r.domain_metrics["odds_freshness"] == "STALE"

    consensus = analyze_fixture(
        ctx=ctx,
        inputs=SportsInputs(hist, odds, home_absences=[], away_absences=[]),
        model=None,
        freshness=FreshnessStatus.STALE,
        provider_timestamps={},
        as_of=kickoff - timedelta(hours=30),
        ratings_freshness=FreshnessStatus.LIVE,
    )
    assert consensus.freshness == FreshnessStatus.STALE  # built on the odds themselves
