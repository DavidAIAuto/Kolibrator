"""Stock engine (§7.3): dual-track technical + fundamental. Pure function, no I/O."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd
from pandas.tseries.offsets import BDay

from app.engines.common.abstention import (
    NO_EDGE_NOTE,
    beats_baseline,
    binary_separation_ok,
    data_quality_score,
    evaluate_abstention,
    model_confidence,
    weak_signal_confidence,
    weak_signal_note,
)
from app.engines.common.registry import ModelArtifact
from app.engines.common.result import EngineResult, accuracy_ref, round_probs, shap_drivers
from app.engines.common.walkforward import predict_calibrated, top_contributions
from app.engines.forex.volatility import volatility_cone
from app.engines.stocks import fundamentals as fd
from app.engines.stocks import technicals as tc
from app.schemas.market import FundamentalSnapshot
from app.schemas.prediction import Domain, FreshnessStatus, SignalDriver

CLASSES = ["DOWN", "UP"]
MIN_BARS = 260
MIN_SEPARATION = 0.54
EARNINGS_CONFIDENCE_CAP = 70.0  # ≤ MODERATE
FALLBACK_EARNINGS_WIDEN = 1.5
# Weight of the fundamental track in the final UP probability, by horizon.
FUND_WEIGHT = {"1d": 0.0, "1w": 0.15, "1m": 0.5}
FUND_PROB_SPAN = 0.2  # composite 0 → p_up 0.3, 50 → 0.5, 100 → 0.7


def model_name_for(horizon: str) -> str:
    return f"stk_lgbm_{horizon}"


@dataclass(frozen=True)
class StockInputs:
    symbol: str
    bars: pd.DataFrame  # daily OHLCV indexed by UTC timestamp
    spy_bars: pd.DataFrame | None
    fundamentals: list[FundamentalSnapshot] | None  # None = feed unavailable
    peer_metrics: list[fd.FundamentalMetrics]
    next_earnings: date | None
    earnings_feed_ok: bool
    past_earnings: list[date]


def fundamental_probability(composite: float) -> float:
    return 0.5 + FUND_PROB_SPAN * (composite - 50.0) / 50.0


def analyze_stock(
    *,
    inputs: StockInputs,
    horizon: str,
    model: ModelArtifact | None,
    freshness: FreshnessStatus,
    provider_timestamps: dict[str, datetime],
    as_of: datetime,
) -> EngineResult:
    ts = pd.Timestamp(as_of)
    bars = tc.completed_daily(inputs.bars, ts)
    spy = tc.completed_daily(inputs.spy_bars, ts) if inputs.spy_bars is not None else None
    h = tc.HORIZON_BARS[horizon]
    last_day = pd.DatetimeIndex(bars.index)[-1].normalize() if len(bars) else ts.normalize()
    expires_at = (last_day + BDay(h) + pd.Timedelta(hours=tc.US_CLOSE_UTC_HOUR)).to_pydatetime()

    missing: list[str] = []
    if len(bars) < MIN_BARS:
        missing.append(f"price_history_depth ({len(bars)}/{MIN_BARS} daily bars)")
    if spy is None or spy.empty:
        missing.append("spy_benchmark")
    if not inputs.earnings_feed_ok:
        missing.append("earnings_calendar")
    pit = fd.point_in_time(inputs.fundamentals or [], as_of.date())
    if inputs.fundamentals is None or not pit:
        missing.append("fundamentals")

    price = float(bars["close"].iloc[-1]) if len(bars) else None
    fm = fd.compute_metrics(pit, price)
    pillars = fd.pillar_scores(fm, inputs.peer_metrics)
    composite = fd.composite_score(pillars)
    if pit and composite is None:
        missing.append("sector_peer_percentiles")

    earnings_risk = bool(
        inputs.next_earnings and as_of.date() <= inputs.next_earnings <= expires_at.date()
    )
    metrics: dict[str, Any] = {
        "symbol": inputs.symbol,
        "last_close": price,
        "fundamental_metrics": fm.as_dict(),
        "fundamental_pillars": pillars,
        "fundamental_score": composite,
        "binary_earnings_risk": earnings_risk,
        "next_earnings_date": inputs.next_earnings.isoformat() if inputs.next_earnings else None,
    }
    probs: dict[str, float] = {}
    sub: dict[str, dict[str, float]] = {}
    drivers: list[SignalDriver] = []
    conflicts: list[str] = []
    expected_range: dict[str, float] | None = None
    dq = data_quality_score(freshness, horizon, missing)

    if len(bars) >= MIN_BARS:
        cone_widen = 1.0
        post_move: float | None = None
        if earnings_risk:
            post_move = tc.post_earnings_abs_move(
                bars, [pd.Timestamp(d, tz="UTC") for d in inputs.past_earnings]
            )
            if post_move is None:
                missing.append("post_earnings_move_history")
                dq = data_quality_score(freshness, horizon, missing)
                cone_widen = FALLBACK_EARNINGS_WIDEN
        cone = volatility_cone(bars["close"], horizon_bars=h)
        sigma_h = cone.sigma * np.sqrt(h) * cone_widen
        if post_move is not None:
            sigma_h = float(np.sqrt(sigma_h**2 + post_move**2))
        expected_range = {
            "lower_1sigma": round(price * float(np.exp(-sigma_h)), 4),  # type: ignore[operator]
            "upper_1sigma": round(price * float(np.exp(sigma_h)), 4),  # type: ignore[operator]
            "lower_2sigma": round(price * float(np.exp(-2 * sigma_h)), 4),  # type: ignore[operator]
            "upper_2sigma": round(price * float(np.exp(2 * sigma_h)), 4),  # type: ignore[operator]
        }
        feats = tc.technical_features(bars, spy)
        last = feats.iloc[-1]
        metrics.update(
            {
                "volatility_model": cone.method,
                "sigma_horizon": round(sigma_h, 6),
                "post_earnings_avg_abs_move": post_move,
                "technicals": {
                    k: (None if pd.isna(v) else round(float(v), 6)) for k, v in last.items()
                },
            }
        )
        if model is not None:
            X = feats.reindex(columns=model.feature_names).iloc[[-1]]
            p = predict_calibrated(model.payload["model"], model.payload["calibrator"], X, 2)[0]
            tech = {"DOWN": float(p[0]), "UP": float(p[1])}
            sub["technical_lightgbm"] = round_probs(tech)
            metrics["technical_bias"] = "BULLISH" if tech["UP"] >= 0.5 else "BEARISH"
            w = FUND_WEIGHT[horizon] if composite is not None else 0.0
            p_up = tech["UP"]
            if composite is not None:
                f_up = fundamental_probability(composite)
                sub["fundamental_track"] = round_probs({"DOWN": 1 - f_up, "UP": f_up})
                p_up = (1 - w) * tech["UP"] + w * f_up
                fb = "BULLISH" if composite >= 60 else "BEARISH" if composite <= 40 else "NEUTRAL"
                metrics["fundamental_bias"] = fb
                if fb != "NEUTRAL" and fb != metrics["technical_bias"]:
                    conflicts.append(
                        f"Technical track is {metrics['technical_bias']} "
                        f"(P(up) {tech['UP']:.1%}) but fundamental score "
                        f"{composite:.0f}/100 is {fb}"
                    )
            metrics["fundamental_weight"] = w
            probs = round_probs({"DOWN": 1 - p_up, "UP": p_up})
            pred = max(probs, key=lambda c: probs[c])
            drivers = shap_drivers(
                top_contributions(model.payload["model"], X, CLASSES.index(pred), 2, top=5),
                X,
                pred,
                lambda p_, v: "BULLISH" if (v > 0) == (p_ == "UP") else "BEARISH",
            )
            rsi = metrics["technicals"].get("rsi14")
            if rsi is not None and pred == "UP" and rsi > 70:
                conflicts.append(f"RSI14 {rsi:.1f} overbought against a bullish call")
            if rsi is not None and pred == "DOWN" and rsi < 30:
                conflicts.append(f"RSI14 {rsi:.1f} oversold against a bearish call")

    conf = model_confidence(
        probs or {"DOWN": 0.5, "UP": 0.5},
        list(sub.values()),
        cap=EARNINGS_CONFIDENCE_CAP if earnings_risk else 100.0,
    )
    decision = evaluate_abstention(
        data_quality=dq.score,
        horizon=horizon,
        probs=probs or None,
        separation_ok=binary_separation_ok(probs, MIN_SEPARATION) if probs else True,
        extra_block=None
        if model is not None
        else f"No validated stock model deployed for horizon {horizon} "
        "(run scripts/train_stocks.py)",
    )
    predicted = "ABSTAIN" if decision.abstained else max(probs, key=lambda c: probs[c])
    if decision.weak_signal:
        conf = weak_signal_confidence(conf)
        conflicts.insert(0, weak_signal_note(probs))
    if not decision.abstained and model is not None and not beats_baseline(model.validation):
        # Confidence must reflect the track record: a horizon with no proven edge is LOW.
        conf = weak_signal_confidence(conf)
        if NO_EDGE_NOTE not in conflicts:
            conflicts.append(NO_EDGE_NOTE)
    invalidation = []
    if expected_range and predicted == "UP":
        invalidation.append(f"Close below {expected_range['lower_1sigma']:.2f} (−1σ) before expiry")
    if expected_range and predicted == "DOWN":
        invalidation.append(f"Close above {expected_range['upper_1sigma']:.2f} (+1σ) before expiry")
    if earnings_risk:
        invalidation.append(
            f"Earnings release on {inputs.next_earnings} inside the horizon (binary event)"
        )
    return EngineResult(
        domain=Domain.STOCK,
        asset_label=inputs.symbol,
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
        historical_accuracy=accuracy_ref(model),
        provider_timestamps=provider_timestamps,
        missing_fields=missing,
        expected_range=expected_range,
        top_drivers=drivers,
        conflicting_signals=conflicts,
        invalidation_criteria=invalidation,
        domain_metrics=metrics,
        upcoming_catalysts=(
            [{"event": "Earnings", "date": inputs.next_earnings.isoformat()}]
            if inputs.next_earnings
            else []
        ),
        sub_models=sub,
    )
