"""DB-free checks that the ORM metadata matches TECH_SPEC §5.1."""

import importlib.util
from pathlib import Path

from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.db.models import HYPERTABLES, Base

EXPECTED_TABLES = {
    "users",
    "notification_preferences",
    "instruments",
    "provider_mappings",
    "market_ohlcv",
    "stock_fundamentals",
    "economic_events",
    "sports_fixtures",
    "sports_fixture_stats",
    "sports_odds_snapshots",
    "news_documents",
    "model_registry",
    "predictions",
    "prediction_evaluations",
    "watchlists",
    "watchlist_items",
    "alerts_log",
    "paper_portfolios",
    "paper_positions_orders",
    "paper_sports_bets",
}

MIGRATION = Path(__file__).parents[2] / "alembic" / "versions" / "0001_initial_schema.py"


def _index_names(table: str) -> set[str]:
    return {i.name for i in Base.metadata.tables[table].indexes if i.name}


def test_all_spec_tables_registered() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_hypertable_primary_keys_include_time_column() -> None:
    for table, time_col in HYPERTABLES.items():
        pk_cols = [c.name for c in Base.metadata.tables[table].primary_key.columns]
        assert pk_cols[0] == time_col, f"{table} PK must lead with {time_col}"


def test_spec_indexes_present() -> None:
    assert "idx_fund_inst_filing" in _index_names("stock_fundamentals")
    assert "idx_ohlcv_inst_tf_time" in _index_names("market_ohlcv")
    assert {"idx_news_pub", "idx_news_embedding_hnsw"} <= _index_names("news_documents")
    assert {"idx_preds_domain_created", "idx_preds_expires"} <= _index_names("predictions")


def test_fundamentals_track_filing_date_for_point_in_time_queries() -> None:
    col = Base.metadata.tables["stock_fundamentals"].c.filing_date
    assert not col.nullable


def test_prediction_has_four_metric_columns() -> None:
    cols = Base.metadata.tables["predictions"].c
    for name in (
        "probabilities_json",
        "model_confidence_score",
        "model_confidence_label",
        "data_quality_score",
        "historical_accuracy_ref",
    ):
        assert not cols[name].nullable, name


def test_ddl_compiles_for_postgres() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    for table in Base.metadata.sorted_tables:
        str(CreateTable(table).compile(dialect=dialect))
        for idx in table.indexes:
            str(CreateIndex(idx).compile(dialect=dialect))
    partial = next(
        i for i in Base.metadata.tables["predictions"].indexes if i.name == "idx_preds_expires"
    )
    assert "WHERE abstained = false" in str(CreateIndex(partial).compile(dialect=dialect))


def test_migration_covers_every_table() -> None:
    spec = importlib.util.spec_from_file_location("m0001", MIGRATION)
    assert spec and spec.loader
    source = MIGRATION.read_text()
    for table in EXPECTED_TABLES:
        assert f'"{table}"' in source, f"migration missing {table}"
    for table in HYPERTABLES:
        assert table in source
    assert "CREATE EXTENSION IF NOT EXISTS" in source
