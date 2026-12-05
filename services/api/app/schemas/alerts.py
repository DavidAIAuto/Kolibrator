"""Watchlists, alert rules, the in-app alert feed and notification settings (Phase 4)."""

import secrets
import uuid
from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_RULES_PER_ITEM = 10


def _rule_id() -> str:
    return secrets.token_hex(4)


class _RuleBase(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)  # Infinity cannot be stored in JSONB
    id: str = Field(default_factory=_rule_id, pattern=r"^[a-f0-9]{8}$")
    enabled: bool = True


class PredictionSignalRule(_RuleBase):
    """A new forecast for the instrument that is confident enough."""

    type: Literal["PREDICTION_SIGNAL"] = "PREDICTION_SIGNAL"
    horizon: str | None = Field(default=None, max_length=8)  # None = any horizon
    min_confidence: Literal["LOW", "MODERATE", "HIGH"] = "MODERATE"
    min_probability: float = Field(default=0.55, ge=0.34, le=0.99)


class PriceCrossRule(_RuleBase):
    """The latest close crosses `level` in `direction`."""

    type: Literal["PRICE_CROSS"] = "PRICE_CROSS"
    level: float = Field(gt=0)
    direction: Literal["ABOVE", "BELOW"]


class EventImminentRule(_RuleBase):
    """A high-impact economic release for either currency of an FX pair is coming up."""

    type: Literal["EVENT_IMMINENT"] = "EVENT_IMMINENT"
    within_hours: int = Field(default=2, ge=1, le=72)


AlertRule = Annotated[
    PredictionSignalRule | PriceCrossRule | EventImminentRule, Field(discriminator="type")
]


class RulesUpdate(BaseModel):
    rules: list[AlertRule] = Field(max_length=MAX_RULES_PER_ITEM)


# ------------------------------------------------------------------ watchlists
class WatchlistCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class WatchlistItemCreate(BaseModel):
    domain: Literal["FOREX", "STOCK"]
    symbol: str = Field(min_length=1, max_length=64)


class LatestPrediction(BaseModel):
    id: uuid.UUID
    horizon: str
    predicted_outcome: str
    top_probability: float | None
    model_confidence_label: str
    abstained: bool
    created_at: datetime


class WatchlistItemOut(BaseModel):
    id: uuid.UUID
    instrument_id: uuid.UUID
    domain: str
    symbol: str
    display_name: str
    rules: list[AlertRule]
    last_price: float | None
    last_price_at: datetime | None
    latest_prediction: LatestPrediction | None


class WatchlistOut(BaseModel):
    id: uuid.UUID
    name: str
    created_at: datetime
    items: list[WatchlistItemOut]


# ------------------------------------------------------------------ alert feed
class AlertOut(BaseModel):
    id: uuid.UUID
    title: str
    body: str
    kind: str
    prediction_id: uuid.UUID | None
    instrument_symbol: str | None
    delivered_at: datetime
    read_at: datetime | None


class AlertFeed(BaseModel):
    items: list[AlertOut]
    unread: int


# ------------------------------------------------------------------ settings
class SettingsOut(BaseModel):
    email: str
    timezone: str
    in_app_enabled: bool
    email_enabled: bool
    telegram_enabled: bool
    telegram_linked: bool
    cooldown_minutes: int
    email_available: bool  # the server has an email provider configured
    telegram_available: bool  # the server has a Telegram bot configured


class SettingsUpdate(BaseModel):
    timezone: str | None = Field(default=None, max_length=64)
    in_app_enabled: bool | None = None
    email_enabled: bool | None = None
    telegram_enabled: bool | None = None
    cooldown_minutes: int | None = Field(default=None, ge=5, le=10080)

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, v: str | None) -> str | None:
        if v is not None and v not in available_timezones():
            raise ValueError("unknown timezone")
        return v


class TelegramLink(BaseModel):
    url: str
    expires_in_minutes: int


class ChannelTestResult(BaseModel):
    channel: str
    delivered: bool
    detail: str | None = None
