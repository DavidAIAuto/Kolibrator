"""Pure alert-rule evaluation and message wording (Phase 4). No I/O here.

Messages are written for non-experts, like the AI prompts: plain words, no jargon.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.schemas.alerts import EventImminentRule, PredictionSignalRule, PriceCrossRule

CONFIDENCE_RANK = {"LOW": 0, "MODERATE": 1, "HIGH": 2}
OUTCOME_WORDS = {
    "UP": "rise",
    "DOWN": "fall",
    "RANGE": "move sideways",
}


@dataclass(frozen=True)
class FiredAlert:
    kind: str
    title: str
    body: str
    prediction_id: Any = None
    dedupe_key: str | None = None  # fires at most once per key (e.g. per economic event)
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PredictionFacts:
    id: Any
    horizon: str
    predicted_outcome: str
    probabilities: Mapping[str, float]
    confidence_label: str
    abstained: bool
    created_at: datetime


@dataclass(frozen=True)
class EventFacts:
    id: Any
    currency: str
    name: str
    impact: str
    scheduled_at: datetime


def _fmt_price(p: float) -> str:
    return f"{p:,.5f}" if p < 20 else f"{p:,.2f}"


# ------------------------------------------------------------------ price
def price_crossed(prev: float | None, cur: float | None, level: float, direction: str) -> bool:
    """A cross needs a previous observation on the other side (or exactly on the level)."""
    if prev is None or cur is None:
        return False
    if direction == "ABOVE":
        return prev < level <= cur
    return prev > level >= cur


def check_price(
    rule: PriceCrossRule, symbol: str, prev: float | None, cur: float | None
) -> FiredAlert | None:
    if not rule.enabled or not price_crossed(prev, cur, rule.level, rule.direction):
        return None
    word = "risen above" if rule.direction == "ABOVE" else "fallen below"
    assert cur is not None
    return FiredAlert(
        kind="PRICE_CROSS",
        title=f"{symbol} has {word} {_fmt_price(rule.level)}",
        body=f"The latest price is {_fmt_price(cur)}.",
        payload={"level": rule.level, "direction": rule.direction, "price": cur},
    )


# ------------------------------------------------------------------ prediction signal
def prediction_matches(rule: PredictionSignalRule, p: PredictionFacts) -> bool:
    if not rule.enabled or p.abstained:
        return False
    if rule.horizon and p.horizon != rule.horizon:
        return False
    if CONFIDENCE_RANK.get(p.confidence_label, -1) < CONFIDENCE_RANK[rule.min_confidence]:
        return False
    top = p.probabilities.get(p.predicted_outcome)
    return top is not None and top >= rule.min_probability


def check_predictions(
    rule: PredictionSignalRule, symbol: str, preds: Sequence[PredictionFacts]
) -> FiredAlert | None:
    """The newest matching forecast, if any (one alert per run, not one per forecast)."""
    hits = sorted((p for p in preds if prediction_matches(rule, p)), key=lambda p: p.created_at)
    if not hits:
        return None
    p = hits[-1]
    chance = p.probabilities[p.predicted_outcome]
    verb = OUTCOME_WORDS.get(p.predicted_outcome, p.predicted_outcome.lower())
    return FiredAlert(
        kind="PREDICTION_SIGNAL",
        title=f"New {p.horizon} forecast for {symbol}: likely to {verb}",
        body=(
            f"The model gives a {chance * 100:.0f}% chance that {symbol} will {verb} "
            f"over the next {p.horizon} ({p.confidence_label.lower()} confidence). "
            "This is a probability, not a certainty."
        ),
        prediction_id=p.id,
        payload={"outcome": p.predicted_outcome, "probability": chance, "horizon": p.horizon},
    )


# ------------------------------------------------------------------ economic events
def check_events(
    rule: EventImminentRule, symbol: str, events: Sequence[EventFacts], now: datetime
) -> list[FiredAlert]:
    if not rule.enabled:
        return []
    horizon = now + timedelta(hours=rule.within_hours)
    out: list[FiredAlert] = []
    for e in events:
        if e.impact.upper() != "HIGH" or not (now <= e.scheduled_at <= horizon):
            continue
        mins = int((e.scheduled_at - now).total_seconds() // 60)
        when = f"{mins} minutes" if mins < 120 else f"{mins // 60} hours"
        out.append(
            FiredAlert(
                kind="EVENT_IMMINENT",
                title=f"{e.currency} {e.name} in {when}",
                body=(
                    f"A major {e.currency} economic release is due, which can move {symbol} "
                    "sharply. Forecasts are less reliable around it."
                ),
                dedupe_key=f"event:{e.id}",
                payload={"event": e.name, "currency": e.currency, "at": e.scheduled_at},
            )
        )
    return out
