"""Paper trading and betting (Phase 5). Simulated ledgers only, amounts in USD."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DomainGroup = Literal["TRADING", "SPORTS"]
Side = Literal["BUY", "SELL"]
OrderType = Literal["MARKET", "LIMIT"]


class PortfolioCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=80)
    domain_group: DomainGroup = "TRADING"
    starting_capital: float = Field(default=10_000.0, ge=100.0, le=10_000_000.0)


class PortfolioSummary(BaseModel):
    id: uuid.UUID
    name: str
    domain_group: str
    currency: str
    starting_capital: float
    cash: float
    equity: float
    realized_pnl: float
    unrealized_pnl: float
    open_positions: int
    pending_bets: int
    created_at: datetime


class OrderRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    domain: Literal["FOREX", "STOCK"]
    symbol: str = Field(min_length=1, max_length=64)
    side: Side
    order_type: OrderType = "MARKET"
    quantity: float = Field(gt=0, le=1e9)
    limit_price: float | None = Field(default=None, gt=0)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)
    prediction_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _limit_needs_price(self) -> "OrderRequest":
        if self.order_type == "LIMIT" and self.limit_price is None:
            raise ValueError("a limit order needs a limit price")
        if self.order_type == "MARKET" and self.limit_price is not None:
            raise ValueError("a market order takes no limit price")
        return self


class OrderPreview(BaseModel):
    symbol: str
    mid: float
    price_time: datetime
    fill_price: float
    spread_cost: float
    slippage_cost: float
    commission: float
    notional_usd: float
    margin_required_usd: float
    margin_available_usd: float
    ok: bool
    problem: str | None = None


class OrderOut(BaseModel):
    id: uuid.UUID
    domain: str
    symbol: str
    display_name: str
    side: str
    order_type: str
    quantity: float
    limit_price: float | None
    entry_price: float | None
    stop_loss: float | None
    take_profit: float | None
    spread_cost: float
    slippage_cost: float
    commission_cost: float
    exit_price: float | None
    realized_pnl: float | None
    mark_price: float | None
    unrealized_pnl: float | None
    status: str
    opened_at: datetime
    closed_at: datetime | None
    prediction_id: uuid.UUID | None


class BetQuoteRequest(BaseModel):
    prediction_id: uuid.UUID
    selection: Literal["HOME", "DRAW", "AWAY"]
    bookmaker: str | None = Field(default=None, max_length=64)


class BookPrice(BaseModel):
    bookmaker: str
    odds: float


class BetQuote(BaseModel):
    fixture: str
    kickoff_at: datetime
    selection: str
    bookmaker: str
    odds: float
    model_probability: float
    ev_pct: float
    suggested_stake: float
    max_stake: float
    bankroll: float
    books: list[BookPrice]


class BetRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    prediction_id: uuid.UUID
    selection: Literal["HOME", "DRAW", "AWAY"]
    bookmaker: str = Field(min_length=1, max_length=64)
    stake: float = Field(gt=0, le=10_000_000)


class BetOut(BaseModel):
    id: uuid.UUID
    fixture: str
    kickoff_at: datetime
    selection: str
    bookmaker: str
    odds_taken: float
    model_probability: float
    ev_pct_at_placement: float
    stake_amount: float
    closing_sharp_odds: float | None
    clv_pct: float | None
    payout: float | None
    status: str
    placed_at: datetime
    settled_at: datetime | None
    score: str | None


class EquityPoint(BaseModel):
    time: datetime
    equity: float


class PortfolioDetail(BaseModel):
    summary: PortfolioSummary
    orders: list[OrderOut]
    bets: list[BetOut]
    equity: list[EquityPoint]
