"""Normalised provider payloads. Adapters translate vendor JSON into these shapes."""

from datetime import date, datetime

from pydantic import BaseModel

from app.schemas.prediction import FreshnessStatus


class OHLCVBar(BaseModel):
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None


class OHLCVBundle(BaseModel):
    symbol: str
    timeframe: str
    provider: str
    bars: list[OHLCVBar]
    is_tick_volume: bool
    is_delayed: bool
    freshness: FreshnessStatus
    fetched_at: datetime


class Quote(BaseModel):
    symbol: str
    provider: str
    price: float
    bid: float | None = None
    ask: float | None = None
    timestamp: datetime
    is_delayed: bool
    freshness: FreshnessStatus


class FundamentalSnapshot(BaseModel):
    """One reporting period. `filing_date` is mandatory: rows without it cannot be used
    point-in-time and are dropped by adapters (spec §1.4)."""

    period_end: date
    filing_date: date
    period_type: str
    revenue: float | None = None
    net_income: float | None = None
    eps_diluted: float | None = None
    free_cash_flow: float | None = None
    total_debt: float | None = None
    total_equity: float | None = None
    pe_ratio: float | None = None
    ev_to_ebitda: float | None = None
    dividend_yield: float | None = None
    market_cap: float | None = None
    raw_metrics: dict[str, float | str | None] = {}


class EarningsEvent(BaseModel):
    symbol: str
    date: date
    eps_estimated: float | None = None
    eps_actual: float | None = None


class EconomicEventIn(BaseModel):
    external_id: str | None
    country: str
    currency: str
    event_name: str
    impact_level: str
    scheduled_at: datetime
    actual_val: str | None = None
    forecast_val: str | None = None
    previous_val: str | None = None
