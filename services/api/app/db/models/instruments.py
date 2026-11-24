import uuid
from typing import Any

from sqlalchemy import Boolean, ForeignKey, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.models.base import Base, jsonb_obj, uuid_pk


class Instrument(Base):
    """Canonical instrument: FX pair, stock, sports team or league."""

    __tablename__ = "instruments"
    __table_args__ = (UniqueConstraint("domain", "symbol"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    asset_class_tier: Mapped[str | None] = mapped_column(String(32))
    metadata_json: Mapped[dict[str, Any]] = jsonb_obj()
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    provider_mappings: Mapped[list["ProviderMapping"]] = relationship(
        back_populates="instrument", lazy="raise", cascade="all, delete-orphan"
    )


class ProviderMapping(Base):
    __tablename__ = "provider_mappings"
    __table_args__ = (
        UniqueConstraint("provider_name", "external_id"),
        UniqueConstraint("instrument_id", "provider_name"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    instrument_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    provider_name: Mapped[str] = mapped_column(String(48), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    exchange_code: Mapped[str | None] = mapped_column(String(32))

    instrument: Mapped[Instrument] = relationship(back_populates="provider_mappings", lazy="raise")
