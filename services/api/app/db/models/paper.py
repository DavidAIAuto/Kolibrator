"""Simulated ledgers only. No real-money execution (spec §1.5)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Double, ForeignKey, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, created_at_col, jsonb_obj, uuid_pk


class PaperPortfolio(Base):
    __tablename__ = "paper_portfolios"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    domain_group: Mapped[str] = mapped_column(String(24), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'USD'"))
    starting_capital: Mapped[float] = mapped_column(nullable=False)
    current_cash: Mapped[float] = mapped_column(nullable=False)
    friction_config_json: Mapped[dict[str, Any]] = jsonb_obj(
        """'{"slippage_bps": 5, "commission_flat": 0}'::jsonb"""
    )
    created_at: Mapped[datetime] = created_at_col()


def _zero() -> Mapped[float]:
    return mapped_column(Double, nullable=False, server_default=text("0"))


class PaperPositionOrder(Base):
    __tablename__ = "paper_positions_orders"

    id: Mapped[uuid.UUID] = uuid_pk()
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paper_portfolios.id", ondelete="CASCADE"), nullable=False
    )
    prediction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("predictions.id", ondelete="SET NULL")
    )
    instrument_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[float] = mapped_column(nullable=False)
    limit_price: Mapped[float | None]
    entry_price: Mapped[float | None]
    stop_loss: Mapped[float | None]
    take_profit: Mapped[float | None]
    spread_cost: Mapped[float] = _zero()
    slippage_cost: Mapped[float] = _zero()
    commission_cost: Mapped[float] = _zero()
    exit_price: Mapped[float | None]
    realized_pnl: Mapped[float | None]
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'OPEN'"))
    opened_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("now()"))
    closed_at: Mapped[datetime | None]


class PaperSportsBet(Base):
    __tablename__ = "paper_sports_bets"

    id: Mapped[uuid.UUID] = uuid_pk()
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paper_portfolios.id", ondelete="CASCADE"), nullable=False
    )
    prediction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("predictions.id", ondelete="SET NULL")
    )
    fixture_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sports_fixtures.id"), nullable=False)
    market_type: Mapped[str] = mapped_column(String(32), nullable=False)
    selection: Mapped[str] = mapped_column(String(32), nullable=False)
    bookmaker: Mapped[str] = mapped_column(String(64), nullable=False)
    odds_taken: Mapped[float] = mapped_column(nullable=False)
    model_probability: Mapped[float] = mapped_column(nullable=False)
    ev_pct_at_placement: Mapped[float] = mapped_column(nullable=False)
    stake_amount: Mapped[float] = mapped_column(nullable=False)
    closing_sharp_odds: Mapped[float | None]
    clv_pct: Mapped[float | None]
    payout: Mapped[float | None]
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'PENDING'")
    )
    placed_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("now()"))
    settled_at: Mapped[datetime | None]
