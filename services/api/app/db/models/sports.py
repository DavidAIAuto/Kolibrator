import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import Base, jsonb_obj, uuid_pk


class SportsFixture(Base):
    __tablename__ = "sports_fixtures"
    __table_args__ = (Index("idx_fixtures_kickoff", "kickoff_at", "status"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    sport: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'FOOTBALL'")
    )
    league_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    season: Mapped[str] = mapped_column(String(16), nullable=False)
    home_team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    away_team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    kickoff_at: Mapped[datetime] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'SCHEDULED'")
    )
    home_score_ft: Mapped[int | None]
    away_score_ft: Mapped[int | None]
    home_score_ht: Mapped[int | None]
    away_score_ht: Mapped[int | None]
    lineup_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    venue: Mapped[str | None] = mapped_column(String(160))
    metadata_json: Mapped[dict[str, Any]] = jsonb_obj()


class SportsFixtureStats(Base):
    __tablename__ = "sports_fixture_stats"

    fixture_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sports_fixtures.id", ondelete="CASCADE"), primary_key=True
    )
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    is_home: Mapped[bool] = mapped_column(Boolean, nullable=False)
    xg: Mapped[float | None]
    xga: Mapped[float | None]
    shots: Mapped[int | None]
    shots_on_target: Mapped[int | None]
    possession_pct: Mapped[float | None]
    corners: Mapped[int | None]
    yellow_cards: Mapped[int | None]
    red_cards: Mapped[int | None]


class SportsOddsSnapshot(Base):
    """TimescaleDB hypertable partitioned on `captured_at` (created in migration 0001)."""

    __tablename__ = "sports_odds_snapshots"

    captured_at: Mapped[datetime] = mapped_column(primary_key=True)
    fixture_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sports_fixtures.id", ondelete="CASCADE"), primary_key=True
    )
    bookmaker: Mapped[str] = mapped_column(String(64), primary_key=True)
    market_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    selection: Mapped[str] = mapped_column(String(32), primary_key=True)
    line_value: Mapped[float | None]
    decimal_odds: Mapped[float] = mapped_column(nullable=False)
    is_closing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
