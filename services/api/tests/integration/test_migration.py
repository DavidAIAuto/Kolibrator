"""Requires a migrated Postgres: `make infra && make migrate-host && make test-integration`."""

import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings

pytestmark = pytest.mark.integration
API_DIR = Path(__file__).parents[2]


async def _scalars(sql: str) -> set[str]:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as conn:
            return {row[0] for row in (await conn.execute(text(sql))).all()}
    except OSError as exc:  # connection refused
        pytest.skip(f"database not reachable: {exc}")
    finally:
        await engine.dispose()


async def test_extensions_installed() -> None:
    exts = await _scalars("SELECT extname FROM pg_extension")
    assert {"timescaledb", "vector", "pgcrypto"} <= exts


async def test_hypertables_created() -> None:
    names = await _scalars("SELECT hypertable_name FROM timescaledb_information.hypertables")
    assert {"market_ohlcv", "sports_odds_snapshots"} <= names


async def test_hnsw_index_exists() -> None:
    defs = await _scalars(
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_news_embedding_hnsw'"
    )
    assert any("hnsw" in d and "vector_cosine_ops" in d for d in defs)


async def test_all_tables_exist() -> None:
    names = await _scalars("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    assert len(names - {"alembic_version"}) == 20


def test_no_drift_between_models_and_migration() -> None:
    result = subprocess.run(
        ["alembic", "check"], cwd=API_DIR, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
