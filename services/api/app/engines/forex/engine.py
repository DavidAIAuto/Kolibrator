"""Forex engine: pure function from (bars, events, model) → EngineResult. No I/O here."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from app.engines.common import indicators as ind
from app.engines.common.abstention import (
    NO_EDGE_NOTE,
    beats_baseline,
    data_quality_score,
    evaluate_abstention,
    event_risk_penalty,
    fx_separation_ok,
    model_confidence,
    weak_signal_confidence,
    weak_signal_note,
)
from app.engines.common.registry import ModelArtifact
from app.engines.common.result import EngineResult, accuracy_ref, round_probs, shap_drivers
from app.engines.common.walkforward import predict_calibrated, top_contributions
from app.engines.forex import features as F
from app.engines.forex.volatility import volatility_cone, volatility_regime
from app.schemas.prediction import Domain, FreshnessStatus, SignalDriver

MIN_BASE_BARS = 260
ML_WEIGHT = 0.8  # final = 0.8·calibrated LightGBM + 0.2·MTF rule distribution
TIER_SPREAD_PIPS = {"MAJOR": 1.0, "MINOR": 2.5, "EXOTIC": 40.0}


@dataclass(frozen=True)
class EconEvent:
    event_name: str
    currency: str
    impact_level: str
    scheduled_at: datetime


@dataclass(frozen=True)
class FxInstrumentMeta:
    symbol: str
    base_ccy: str
    quote_ccy: str
    pip_size: float
    tier: str

    @property
    def est_spread(self) -> float:
        return TIER_SPREAD_PIPS.get(self.tier, 3.0) * self.pip_size


def completed_bars(df: pd.DataFrame, tf: str, as_of: datetime) -> pd.DataFrame:
    """Drop the in-progress bar: keep bars whose close time ≤ as_of."""
    if df.empty:
        return df
    close_times = F.dt_index(df) + F.TF_DELTA[tf]
    return df[close_times <= pd.Timestamp(as_of)]


def model_name_for(horizon: str) -> str:
    return f"fx_lgbm_{horizon}"


def analyze_forex(
    *,
    meta: FxInstrumentMeta,
    horizon: str,
    frames: dict[str, pd.DataFrame],
    freshness: FreshnessStatus,
    provider_timestamps: dict[str, datetime],
    events: list[EconEvent] | None,
    model: ModelArtifact | None,
    as_of: datetime,
) -> EngineResult:
    frames = {tf: completed_bars(df, tf, as_of) for tf, df in frames.items()}
    base = frames.get(horizon, pd.DataFrame())
    missing: list[str] = []
    if len(base) < MIN_BASE_BARS:
        missing.append(f"price_history_depth ({len(base)}/{MIN_BASE_BARS} {horizon} bars)")
    for tf in F.higher_timeframes(horizon):
        if tf not in frames or len(frames[tf]) < 210:
            missing.append(f"higher_timeframe_context_{tf}")
    if events is None:
        missing.append("economic_calendar")

    last_open = base.index[-1] if len(base) else pd.Timestamp(as_of)
    # Forecast target: close of the bar after the last completed one.
    expires_at = (last_open + 2 * F.TF_DELTA[horizon]).to_pydatetime()
    ev = events or []
    pair_ccys = {meta.base_ccy, meta.quote_ccy}
    in_horizon = [
        e
        for e in ev
        if e.impact_level == "HIGH"
        and e.currency in pair_ccys
        and as_of <= e.scheduled_at <= expires_at
    ]
    imminent = next((e for e in in_horizon if e.scheduled_at - as_of <= timedelta(hours=2)), None)
    catalysts = [
        {
            "event": e.event_name,
            "currency": e.currency,
            "impact": e.impact_level,
            "scheduled_at": e.scheduled_at.isoformat(),
        }
        for e in sorted(ev, key=lambda e: e.scheduled_at)
        if e.currency in pair_ccys and e.scheduled_at >= as_of
    ][:8]

    dq = data_quality_score(freshness, horizon, missing)
    ha = accuracy_ref(model)
    domain_metrics: dict[str, Any] = {"symbol": meta.symbol, "timeframe": horizon}
    probs: dict[str, float] = {}
    sub_models: dict[str, dict[str, float]] = {}
    drivers: list[SignalDriver] = []
    conflicts: list[str] = []
    invalidation: list[str] = []
    expected_range: dict[str, float] | None = None
    predicted = "ABSTAIN"

    enough = len(base) >= MIN_BASE_BARS
    if enough:
        a = float(ind.atr(base, 14).iloc[-1])
        close = float(base["close"].iloc[-1])
        supports, resistances = F.support_resistance(base)
        cone = volatility_cone(base["close"], event_in_horizon=bool(in_horizon))
        atr_pct = float(ind.rolling_percentile(ind.atr(base, 14), 100).iloc[-1])
        s, per_tf = F.rule_alignment(frames, horizon)
        rule_p = F.rule_probabilities(s)
        sub_models["mtf_rules"] = round_probs(rule_p)
        expected_range = {
            "lower_1sigma": round(cone.lower_1s, 6),
            "upper_1sigma": round(cone.upper_1s, 6),
            "lower_2sigma": round(cone.lower_2s, 6),
            "upper_2sigma": round(cone.upper_2s, 6),
        }
        domain_metrics.update(
            {
                "last_close": close,
                "reference_bar_open": last_open.isoformat(),
                "atr14": a,
                "target_threshold": F.TARGET_K * a,
                "support_levels": [{"price": lv.price, "touches": lv.touches} for lv in supports],
                "resistance_levels": [
                    {"price": lv.price, "touches": lv.touches} for lv in resistances
                ],
                "pivot": round(F.classic_pivot(base), 6),
                "volatility_regime": volatility_regime(atr_pct, bool(in_horizon)),
                "volatility_model": cone.method,
                "sigma_per_bar": cone.sigma,
                "bands_event_expanded": cone.event_expanded,
                "mtf_alignment_score": round(s, 4),
                "mtf_alignment_by_tf": per_tf,
                "market_structure": ind.market_structure(base),
                "rsi14": float(ind.rsi(base["close"]).iloc[-1]),
                "adx14": float(ind.adx(base)["adx"].iloc[-1]),
                "estimated_spread": meta.est_spread,
            }
        )

        if model is not None:
            X = F.build_features(frames, horizon)
            X = X.reindex(columns=model.feature_names)
            x_last = X.iloc[[-1]]
            k = len(F.CLASSES)
            ml = predict_calibrated(model.payload["model"], model.payload["calibrator"], x_last, k)[
                0
            ]
            ml_p = dict(zip(F.CLASSES, (float(v) for v in ml), strict=True))
            sub_models["lightgbm_isotonic"] = round_probs(ml_p)
            probs = round_probs(
                {c: ML_WEIGHT * ml_p[c] + (1 - ML_WEIGHT) * rule_p[c] for c in F.CLASSES}
            )
            predicted = max(probs, key=lambda c: probs[c])
            cls_idx = F.CLASSES.index(predicted)
            drivers = shap_drivers(
                top_contributions(model.payload["model"], x_last, cls_idx, k),
                x_last,
                predicted,
                _driver_direction,
            )
            conflicts = _fx_conflicts(predicted, ml_p, rule_p, domain_metrics)
            inv_price = _invalidation_price(predicted, close, a, supports, resistances, base)
            if inv_price is not None:
                domain_metrics["invalidation_level"] = round(inv_price, 6)
                invalidation.append(
                    f"{'Close below' if predicted == 'UP' else 'Close above'} {inv_price:.5f} "
                    "(nearest opposing structure ± 0.5·ATR)"
                )
                domain_metrics["implied_rr_ratio"] = _implied_rr(
                    predicted, close, inv_price, expected_range, meta.est_spread
                )
        if in_horizon:
            invalidation.append(
                "Scheduled high-impact event(s) in horizon: "
                + ", ".join(f"{e.currency} {e.event_name}" for e in in_horizon)
            )

    conf = model_confidence(
        probs or {c: 1 / 3 for c in F.CLASSES},
        list(sub_models.values()),
        event_penalty=event_risk_penalty(len(in_horizon)),
    )
    decision = evaluate_abstention(
        data_quality=dq.score,
        horizon=horizon,
        probs=probs or None,
        imminent_binary_event=f"{imminent.currency} {imminent.event_name}" if imminent else None,
        separation_ok=fx_separation_ok(probs) if probs else True,
        extra_block=(
            None
            if model is not None
            else f"No validated FX model deployed for horizon {horizon} "
            f"(run scripts/train_forex.py)"
        ),
    )
    if decision.abstained:
        predicted = "ABSTAIN"
    elif decision.weak_signal:
        conf = weak_signal_confidence(conf)
        conflicts.insert(0, weak_signal_note(probs))
    if not decision.abstained and model is not None and not beats_baseline(model.validation):
        # Confidence must reflect the track record: a horizon with no proven edge is LOW.
        conf = weak_signal_confidence(conf)
        if NO_EDGE_NOTE not in conflicts:
            conflicts.append(NO_EDGE_NOTE)

    return EngineResult(
        domain=Domain.FOREX,
        asset_label=meta.symbol,
        horizon=horizon,
        market_type="DIRECTION",
        as_of=as_of,
        expires_at=expires_at,
        freshness=freshness,
        probabilities=probs,
        predicted_outcome=predicted,
        confidence=conf,
        data_quality=dq,
        abstention=decision,
        historical_accuracy=ha,
        provider_timestamps=provider_timestamps,
        missing_fields=missing,
        expected_range=expected_range,
        top_drivers=drivers,
        conflicting_signals=conflicts,
        invalidation_criteria=invalidation,
        domain_metrics=domain_metrics,
        upcoming_catalysts=catalysts,
        sub_models=sub_models,
    )


def _driver_direction(predicted: str, contrib: float) -> Any:
    if predicted == "RANGE":
        return "NEUTRAL"
    pushes_toward = contrib > 0
    if predicted == "UP":
        return "BULLISH" if pushes_toward else "BEARISH"
    return "BEARISH" if pushes_toward else "BULLISH"


def _fx_conflicts(
    predicted: str, ml: dict[str, float], rule: dict[str, float], m: dict[str, Any]
) -> list[str]:
    out: list[str] = []
    ml_top, rule_top = max(ml, key=lambda c: ml[c]), max(rule, key=lambda c: rule[c])
    if ml_top != rule_top:
        out.append(f"LightGBM favours {ml_top} while multi-timeframe rules favour {rule_top}")
    rsi = m.get("rsi14")
    if predicted == "UP" and rsi is not None and rsi > 70:
        out.append(f"RSI14 {rsi:.1f} is overbought against a bullish call")
    if predicted == "DOWN" and rsi is not None and rsi < 30:
        out.append(f"RSI14 {rsi:.1f} is oversold against a bearish call")
    structure = m.get("market_structure")
    if predicted == "UP" and structure == "DOWNTREND":
        out.append("Swing structure is LH/LL (downtrend) against a bullish call")
    if predicted == "DOWN" and structure == "UPTREND":
        out.append("Swing structure is HH/HL (uptrend) against a bearish call")
    adx = m.get("adx14")
    if predicted in ("UP", "DOWN") and adx is not None and adx < 20:
        out.append(f"ADX14 {adx:.1f} indicates a weak trend")
    return out


def _invalidation_price(
    predicted: str,
    close: float,
    atr: float,
    supports: list[F.Level],
    resistances: list[F.Level],
    base: pd.DataFrame,
) -> float | None:
    if predicted == "UP":
        below = [lv.price for lv in supports if lv.price < close]
        ref = max(below) if below else float(base["low"].tail(20).min())
        return ref - 0.5 * atr
    if predicted == "DOWN":
        above = [lv.price for lv in resistances if lv.price > close]
        ref = min(above) if above else float(base["high"].tail(20).max())
        return ref + 0.5 * atr
    return None


def _implied_rr(
    predicted: str, entry: float, inv: float, rng: dict[str, float], spread: float
) -> float | None:
    if predicted == "UP":
        reward, risk = rng["upper_1sigma"] - entry - spread, entry - inv + spread
    elif predicted == "DOWN":
        reward, risk = entry - rng["lower_1sigma"] - spread, inv - entry + spread
    else:
        return None
    if risk <= 0:
        return None
    return round(float(np.clip(reward / risk, -10, 10)), 3)
