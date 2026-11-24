import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.models.base import Base, created_at_col, uuid_pk


class ModelRegistry(Base):
    __tablename__ = "model_registry"
    __table_args__ = (UniqueConstraint("domain", "model_name", "version"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    model_name: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    artifact_path: Mapped[str] = mapped_column(String(255), nullable=False)
    feature_schema_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    validation_brier: Mapped[float | None]
    validation_log_loss: Mapped[float | None]
    validation_ece: Mapped[float | None]
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    deployed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_col()


class Prediction(Base):
    """Immutable prediction record carrying the four orthogonal metrics (spec §1.3)."""

    __tablename__ = "predictions"
    __table_args__ = (
        Index("idx_preds_domain_created", "domain", text("created_at DESC")),
        Index("idx_preds_expires", "expires_at", postgresql_where=text("abstained = false")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    instrument_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("instruments.id"))
    fixture_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sports_fixtures.id"))
    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_registry.id"), nullable=False)
    horizon: Mapped[str] = mapped_column(String(16), nullable=False)
    market_type: Mapped[str] = mapped_column(String(48), nullable=False)
    predicted_outcome: Mapped[str] = mapped_column(String(48), nullable=False)
    probabilities_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    expected_range_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    model_confidence_score: Mapped[float] = mapped_column(nullable=False)
    model_confidence_label: Mapped[str] = mapped_column(String(16), nullable=False)
    data_quality_score: Mapped[float] = mapped_column(nullable=False)
    historical_accuracy_ref: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    abstained: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    abstention_reason: Mapped[str | None] = mapped_column(String(255))
    data_freshness_status: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence_pack_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    ai_explanation_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime] = mapped_column(nullable=False)

    evaluation: Mapped["PredictionEvaluation | None"] = relationship(
        back_populates="prediction", lazy="raise", uselist=False
    )


class PredictionEvaluation(Base):
    __tablename__ = "prediction_evaluations"

    id: Mapped[uuid.UUID] = uuid_pk()
    prediction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("predictions.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    actual_outcome: Mapped[str] = mapped_column(String(48), nullable=False)
    actual_numeric_value: Mapped[float | None]
    is_directional_correct: Mapped[bool | None]
    brier_score: Mapped[float | None]
    log_loss: Mapped[float | None]
    mae: Mapped[float | None]
    rmse_component: Mapped[float | None]
    clv_pct: Mapped[float | None]
    evaluated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("now()"))

    prediction: Mapped[Prediction] = relationship(back_populates="evaluation", lazy="raise")
