import uuid
from datetime import date
from typing import Any

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, jsonb_obj, uuid_pk


class StockFundamental(Base):
    """Point-in-time equity fundamentals.

    ANTI-LEAKAGE INVARIANT (spec §1.4): every read path MUST filter on
    `filing_date <= as_of`, never on `period_end`.
    """

    __tablename__ = "stock_fundamentals"
    __table_args__ = (
        UniqueConstraint("instrument_id", "period_end", "period_type"),
        Index("idx_fund_inst_filing", "instrument_id", text("filing_date DESC")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    instrument_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    period_end: Mapped[date] = mapped_column(nullable=False)
    filing_date: Mapped[date] = mapped_column(nullable=False)
    period_type: Mapped[str] = mapped_column(String(8), nullable=False)
    revenue: Mapped[float | None]
    net_income: Mapped[float | None]
    eps_diluted: Mapped[float | None]
    free_cash_flow: Mapped[float | None]
    total_debt: Mapped[float | None]
    total_equity: Mapped[float | None]
    pe_ratio: Mapped[float | None]
    ev_to_ebitda: Mapped[float | None]
    dividend_yield: Mapped[float | None]
    market_cap: Mapped[float | None]
    raw_metrics_json: Mapped[dict[str, Any]] = jsonb_obj()
