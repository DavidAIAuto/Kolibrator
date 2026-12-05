import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fakeredis.aioredis import FakeRedis
from pydantic import ValidationError

from app.alerts import delivery as dlv
from app.alerts.rules import (
    EventFacts,
    FiredAlert,
    PredictionFacts,
    check_events,
    check_predictions,
    check_price,
    prediction_matches,
    price_crossed,
)
from app.alerts.service import _may_fire, forecast_is_stale, parse_rules
from app.schemas.alerts import (
    EventImminentRule,
    PredictionSignalRule,
    PriceCrossRule,
    RulesUpdate,
    SettingsUpdate,
)

NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


# ------------------------------------------------------------------ price
@pytest.mark.parametrize(
    ("prev", "cur", "direction", "crossed"),
    [
        (1.09, 1.11, "ABOVE", True),
        (1.09, 1.10, "ABOVE", True),  # touching the level counts
        (1.10, 1.11, "ABOVE", False),  # already at the level: no new cross
        (1.11, 1.12, "ABOVE", False),
        (1.11, 1.09, "BELOW", True),
        (1.09, 1.08, "BELOW", False),
        (None, 1.11, "ABOVE", False),  # first observation never fires
        (1.09, None, "ABOVE", False),
    ],
)
def test_price_crossed(
    prev: float | None, cur: float | None, direction: str, crossed: bool
) -> None:
    assert price_crossed(prev, cur, 1.10, direction) is crossed


def test_price_alert_wording() -> None:
    a = check_price(PriceCrossRule(level=1.1, direction="ABOVE"), "EUR/USD", 1.09, 1.1012)
    assert a is not None
    assert a.title == "EUR/USD has risen above 1.10000"
    assert "1.10120" in a.body
    disabled = PriceCrossRule(level=1.1, direction="ABOVE", enabled=False)
    assert check_price(disabled, "EUR/USD", 1.09, 1.11) is None


# ------------------------------------------------------------------ prediction signal
def _pred(**kw: object) -> PredictionFacts:
    base: dict[str, object] = {
        "id": uuid.uuid4(),
        "horizon": "4h",
        "predicted_outcome": "UP",
        "probabilities": {"DOWN": 0.2, "RANGE": 0.2, "UP": 0.6},
        "confidence_label": "MODERATE",
        "abstained": False,
        "created_at": NOW,
    }
    base.update(kw)
    return PredictionFacts(**base)  # type: ignore[arg-type]


def test_prediction_thresholds() -> None:
    rule = PredictionSignalRule(min_confidence="MODERATE", min_probability=0.55)
    assert prediction_matches(rule, _pred())
    assert not prediction_matches(rule, _pred(confidence_label="LOW"))
    assert not prediction_matches(rule, _pred(probabilities={"UP": 0.5, "DOWN": 0.5}))
    assert not prediction_matches(rule, _pred(abstained=True))
    assert prediction_matches(rule, _pred(confidence_label="HIGH"))


def test_prediction_horizon_filter() -> None:
    rule = PredictionSignalRule(horizon="1h")
    assert not prediction_matches(rule, _pred(horizon="4h"))
    assert prediction_matches(rule, _pred(horizon="1h"))


def test_prediction_alert_uses_newest_match() -> None:
    old = _pred(created_at=NOW - timedelta(hours=1))
    new = _pred(created_at=NOW, predicted_outcome="DOWN", probabilities={"DOWN": 0.7, "UP": 0.3})
    a = check_predictions(PredictionSignalRule(), "EUR/USD", [new, old])
    assert a is not None and a.prediction_id == new.id
    assert "70% chance" in a.body and "fall" in a.title
    assert "not a certainty" in a.body


def test_no_match_no_alert() -> None:
    assert check_predictions(PredictionSignalRule(), "X", [_pred(abstained=True)]) is None


# ------------------------------------------------------------------ events
def _event(minutes: int, impact: str = "HIGH") -> EventFacts:
    return EventFacts(
        uuid.uuid4(), "USD", "Non-Farm Payrolls", impact, NOW + timedelta(minutes=minutes)
    )


def test_events_inside_window_and_high_impact_only() -> None:
    rule = EventImminentRule(within_hours=2)
    fired = check_events(
        rule, "EUR/USD", [_event(30), _event(90, "MEDIUM"), _event(180), _event(-5)], NOW
    )
    assert [a.title for a in fired] == ["USD Non-Farm Payrolls in 30 minutes"]
    assert fired[0].dedupe_key is not None and fired[0].dedupe_key.startswith("event:")


# ------------------------------------------------------------------ cooldown and dedupe
async def test_cooldown_blocks_repeat_until_expiry() -> None:
    r = FakeRedis(decode_responses=True)
    item = uuid.uuid4()
    a = FiredAlert("PRICE_CROSS", "t", "b")
    assert await _may_fire(r, item, "abcd1234", a, 60)
    assert not await _may_fire(r, item, "abcd1234", a, 60)
    assert await _may_fire(r, item, "ffff0000", a, 60)  # other rules are independent
    assert 0 < await r.ttl(f"aq:alert:cd:{item}:abcd1234") <= 3600


async def test_event_alert_fires_once_per_event() -> None:
    r = FakeRedis(decode_responses=True)
    item = uuid.uuid4()
    e1 = FiredAlert("EVENT_IMMINENT", "t", "b", dedupe_key="event:1")
    e2 = FiredAlert("EVENT_IMMINENT", "t", "b", dedupe_key="event:2")
    assert await _may_fire(r, item, "abcd1234", e1, 60)
    assert not await _may_fire(r, item, "abcd1234", e1, 60)
    assert await _may_fire(r, item, "abcd1234", e2, 60)  # a different event still fires


# ------------------------------------------------------------------ schemas
def test_rules_union_round_trip() -> None:
    body = RulesUpdate.model_validate(
        {
            "rules": [
                {"type": "PRICE_CROSS", "level": 1.1, "direction": "ABOVE"},
                {"type": "PREDICTION_SIGNAL", "min_probability": 0.6},
                {"type": "EVENT_IMMINENT", "within_hours": 4},
            ]
        }
    )
    stored = {"rules": [r.model_dump(mode="json") for r in body.rules]}
    back = parse_rules(stored)
    assert [type(r) for r in back] == [PriceCrossRule, PredictionSignalRule, EventImminentRule]
    assert all(len(r.id) == 8 for r in back)


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "PRICE_CROSS", "level": -1, "direction": "ABOVE"},
        {"type": "PRICE_CROSS", "level": 1, "direction": "SIDEWAYS"},
        {"type": "PREDICTION_SIGNAL", "min_probability": 1.5},
        {"type": "EVENT_IMMINENT", "within_hours": 0},
        {"type": "NOPE"},
    ],
)
def test_invalid_rules_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RulesUpdate.model_validate({"rules": [bad]})


def test_too_many_rules_rejected() -> None:
    rule = {"type": "PREDICTION_SIGNAL"}
    with pytest.raises(ValidationError):
        RulesUpdate.model_validate({"rules": [rule] * 11})


def test_corrupt_stored_rules_are_ignored() -> None:
    assert parse_rules({"rules": [{"type": "???"}]}) == []
    assert parse_rules(None) == []


def test_timezone_validation() -> None:
    assert SettingsUpdate(timezone="Europe/Berlin").timezone == "Europe/Berlin"
    with pytest.raises(ValidationError):
        SettingsUpdate(timezone="Mars/Olympus")


# ------------------------------------------------------------------ channels
def test_email_payload_escapes_and_links() -> None:
    m = dlv.Message("EUR/USD <alert>", "Price & more <b>", "/history?prediction=1")
    p = dlv.email_payload("a@b.c", "u@x.y", m, "https://app.example/")
    assert p["to"] == ["u@x.y"] and p["subject"] == "EUR/USD <alert>"
    assert "&lt;b&gt;" in p["html"] and "<b>" not in p["html"]
    assert "https://app.example/history?prediction=1" in p["text"]


def test_telegram_payload_html_mode_escaped() -> None:
    m = dlv.Message("A <b>", "x & y", None)
    p = dlv.telegram_payload("42", m, None)
    assert p["parse_mode"] == "HTML" and p["chat_id"] == "42"
    assert p["text"] == "<b>A &lt;b&gt;</b>\nx &amp; y"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/start abc123", ("7", "abc123")),
        ("/start   abc123  ", ("7", "abc123")),
        ("/start", None),
        ("hello", None),
    ],
)
def test_parse_start_token(text: str, expected: tuple[str, str] | None) -> None:
    upd = {"update_id": 1, "message": {"text": text, "chat": {"id": 7}}}
    assert dlv.parse_start_token(upd) == expected


def test_link_tokens_are_unique_and_short() -> None:
    a, b = dlv.new_link_token(), dlv.new_link_token()
    assert a != b and len(a) <= 64


# ------------------------------------------------------------------ freshness of system forecasts
def test_forecast_staleness() -> None:
    assert forecast_is_stale(None, "FOREX", "4h", NOW)
    assert not forecast_is_stale(NOW - timedelta(hours=3), "FOREX", "4h", NOW)
    assert forecast_is_stale(NOW - timedelta(hours=4), "FOREX", "4h", NOW)
    assert forecast_is_stale(NOW - timedelta(minutes=61), "FOREX", "15m", NOW)  # floor of 1h
    assert not forecast_is_stale(NOW - timedelta(hours=20), "STOCK", "1w", NOW)
