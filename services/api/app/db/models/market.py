import uuid
from datetime import datetime

from sqlalchemy import Boolean, Double, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, uuid_pk


class MarketOHLCV(Base):
    """TimescaleDB hypertable partitioned on `time` (created in migration 0001)."""

    __tablename__ = "market_ohlcv"
    __table_args__ = (
        Index("idx_ohlcv_inst_tf_time", "instrument_id", "timeframe", text("time DESC")),
    )

    time: Mapped[datetime] = mapped_column(primary_key=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    timeframe: Mapped[str] = mapped_column(String(16), primary_key=True)
    open: Mapped[float] = mapped_column(nullable=False)
    high: Mapped[float] = mapped_column(nullable=False)
    low: Mapped[float] = mapped_column(nullable=False)
    close: Mapped[float] = mapped_column(nullable=False)
    volume: Mapped[float | None] = mapped_column(Double, server_default=text("0"))
    is_tick_volume: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    provider: Mapped[str] = mapped_column(String(48), nullable=False)
    is_delayed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    fetched_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("now()"))


class EconomicEvent(Base):
    __tablename__ = "economic_events"
    __table_args__ = (Index("idx_econ_time_ccy", "scheduled_at", "currency"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    external_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    country: Mapped[str] = mapped_column(String(16), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    event_name: Mapped[str] = mapped_column(String(255), nullable=False)
    impact_level: Mapped[str] = mapped_column(String(16), nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(nullable=False)
    actual_val: Mapped[str | None] = mapped_column(String(64))
    forecast_val: Mapped[str | None] = mapped_column(String(64))
    previous_val: Mapped[str | None] = mapped_column(String(64))
