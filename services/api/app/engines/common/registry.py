"""Versioned model artifacts on disk + `model_registry` rows in Postgres."""

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ModelRegistry

ARTIFACT_ROOT = Path(__file__).resolve().parents[3] / "artifacts" / "models"


def feature_schema_hash(feature_names: list[str]) -> str:
    return hashlib.sha256(json.dumps(feature_names).encode()).hexdigest()[:64]


@dataclass
class ModelArtifact:
    """Everything an engine needs at inference time. Pickled with joblib."""

    domain: str
    model_name: str
    version: str
    feature_names: list[str]
    payload: dict[str, Any]  # estimator(s), calibrator, params …
    validation: dict[str, Any] = field(default_factory=dict)  # brier/log_loss/ece/n/…
    trained_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    @property
    def schema_hash(self) -> str:
        return feature_schema_hash(self.feature_names)


def artifact_path(domain: str, model_name: str, version: str) -> Path:
    return ARTIFACT_ROOT / domain.lower() / model_name / f"{version}.joblib"


def save_artifact(art: ModelArtifact) -> Path:
    path = artifact_path(art.domain, art.model_name, art.version)
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(art, path)
    return path


_cache: dict[str, ModelArtifact] = {}


def load_artifact(path: str | Path) -> ModelArtifact:
    key = str(path)
    if key not in _cache:
        obj = joblib.load(path)
        if not isinstance(obj, ModelArtifact):
            raise TypeError(f"{path} is not a ModelArtifact")
        _cache[key] = obj
    return _cache[key]


def clear_cache() -> None:
    _cache.clear()


@dataclass(frozen=True)
class ActiveModel:
    id: uuid.UUID
    artifact: ModelArtifact
    row: ModelRegistry


async def get_active_model(
    session: AsyncSession, domain: str, model_name: str
) -> ActiveModel | None:
    row = (
        await session.execute(
            select(ModelRegistry)
            .where(
                ModelRegistry.domain == domain,
                ModelRegistry.model_name == model_name,
                ModelRegistry.is_active.is_(True),
            )
            .order_by(ModelRegistry.deployed_at.desc().nulls_last())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    path = Path(row.artifact_path)
    if not path.is_absolute():
        path = ARTIFACT_ROOT.parent.parent / path
    if not path.exists():
        return None
    art = load_artifact(path)
    if art.schema_hash != row.feature_schema_hash:
        raise RuntimeError(f"feature schema mismatch for {domain}/{model_name}@{row.version}")
    return ActiveModel(id=row.id, artifact=art, row=row)


async def register_and_activate(session: AsyncSession, art: ModelArtifact, path: Path) -> uuid.UUID:
    """Insert a registry row for `art` and make it the single active version."""
    await session.execute(
        update(ModelRegistry)
        .where(ModelRegistry.domain == art.domain, ModelRegistry.model_name == art.model_name)
        .values(is_active=False)
    )
    rel = path.relative_to(ARTIFACT_ROOT.parent.parent) if path.is_absolute() else path
    row = ModelRegistry(
        domain=art.domain,
        model_name=art.model_name,
        version=art.version,
        artifact_path=str(rel),
        feature_schema_hash=art.schema_hash,
        validation_brier=art.validation.get("brier"),
        validation_log_loss=art.validation.get("log_loss"),
        validation_ece=art.validation.get("ece"),
        is_active=True,
        deployed_at=datetime.now(UTC),
    )
    session.add(row)
    await session.flush()
    return row.id
