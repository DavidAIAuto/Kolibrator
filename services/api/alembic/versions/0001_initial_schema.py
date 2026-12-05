"""Initial schema: all core tables, TimescaleDB hypertables, pgvector HNSW index.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-21

Table/column/index definitions are rendered from `app.db.models` metadata so the
ORM and the database stay in lock-step; extension + hypertable DDL is hand-written.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql

from alembic import context, op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXTENSIONS = ("vector", "pgcrypto")

# table -> time partitioning column. Both PKs lead with the time column (Timescale
# requires every unique index to include the partition column).
HYPERTABLES = {"market_ohlcv": "time", "sports_odds_snapshots": "captured_at"}


def _timescale_available() -> bool:
    """TimescaleDB is optional: hypertables only speed up the two time-series tables, and
    nothing queries Timescale features at runtime. Hosted Postgres without it (e.g. the
    Supabase free tier) gets plain tables. Offline SQL rendering assumes it is present."""
    if context.is_offline_mode():
        return True
    row = op.get_bind().execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb'")
    )
    return row.scalar() is not None


def upgrade() -> None:
    timescale = _timescale_available()
    if timescale:
        op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    for ext in EXTENSIONS:
        op.execute(f"CREATE EXTENSION IF NOT EXISTS {ext}")

    op.create_table(
        "economic_events",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=True),
        sa.Column("country", sa.String(length=16), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("event_name", sa.String(length=255), nullable=False),
        sa.Column("impact_level", sa.String(length=16), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actual_val", sa.String(length=64), nullable=True),
        sa.Column("forecast_val", sa.String(length=64), nullable=True),
        sa.Column("previous_val", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_economic_events")),
        sa.UniqueConstraint("external_id", name=op.f("uq_economic_events_external_id")),
    )
    op.create_index(
        "idx_econ_time_ccy", "economic_events", ["scheduled_at", "currency"], unique=False
    )
    op.create_table(
        "instruments",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("asset_class_tier", sa.String(length=32), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_instruments")),
        sa.UniqueConstraint("domain", "symbol", name=op.f("uq_instruments_domain_symbol")),
    )
    op.create_table(
        "model_registry",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("model_name", sa.String(length=64), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("artifact_path", sa.String(length=255), nullable=False),
        sa.Column("feature_schema_hash", sa.String(length=64), nullable=False),
        sa.Column("validation_brier", sa.Double(), nullable=True),
        sa.Column("validation_log_loss", sa.Double(), nullable=True),
        sa.Column("validation_ece", sa.Double(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("deployed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_model_registry")),
        sa.UniqueConstraint(
            "domain",
            "model_name",
            "version",
            name=op.f("uq_model_registry_domain_model_name_version"),
        ),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), server_default=sa.text("'user'"), nullable=False),
        sa.Column(
            "timezone", sa.String(length=64), server_default=sa.text("'UTC'"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )
    op.create_table(
        "market_ohlcv",
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("instrument_id", sa.UUID(), nullable=False),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("open", sa.Double(), nullable=False),
        sa.Column("high", sa.Double(), nullable=False),
        sa.Column("low", sa.Double(), nullable=False),
        sa.Column("close", sa.Double(), nullable=False),
        sa.Column("volume", sa.Double(), server_default=sa.text("0"), nullable=True),
        sa.Column("is_tick_volume", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("provider", sa.String(length=48), nullable=False),
        sa.Column("is_delayed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_market_ohlcv_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("time", "instrument_id", "timeframe", name=op.f("pk_market_ohlcv")),
    )
    op.create_index(
        "idx_ohlcv_inst_tf_time",
        "market_ohlcv",
        ["instrument_id", "timeframe", sa.literal_column("time DESC")],
        unique=False,
    )
    op.create_table(
        "news_documents",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("instrument_id", sa.UUID(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=128), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("sentiment_score", sa.Double(), nullable=True),
        sa.Column("embedding", Vector(1536), nullable=True),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_news_documents_instrument_id_instruments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_news_documents")),
    )
    op.create_index(
        "idx_news_embedding_hnsw",
        "news_documents",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "idx_news_pub",
        "news_documents",
        ["instrument_id", sa.literal_column("published_at DESC")],
        unique=False,
    )
    op.create_table(
        "notification_preferences",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("in_app_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("email_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "telegram_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("telegram_chat_id", sa.String(length=64), nullable=True),
        sa.Column("telegram_link_token", sa.String(length=64), nullable=True),
        sa.Column("cooldown_minutes", sa.Integer(), server_default=sa.text("240"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notification_preferences_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_notification_preferences")),
    )
    op.create_table(
        "paper_portfolios",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("domain_group", sa.String(length=24), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("currency", sa.String(length=8), server_default=sa.text("'USD'"), nullable=False),
        sa.Column("starting_capital", sa.Double(), nullable=False),
        sa.Column("current_cash", sa.Double(), nullable=False),
        sa.Column(
            "friction_config_json",
            postgresql.JSONB(astext_type=Text()),
            server_default=sa.text('\'{"slippage_bps": 5, "commission_flat": 0}\'::jsonb'),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_paper_portfolios_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paper_portfolios")),
    )
    op.create_table(
        "provider_mappings",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("instrument_id", sa.UUID(), nullable=False),
        sa.Column("provider_name", sa.String(length=48), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=False),
        sa.Column("exchange_code", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_provider_mappings_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_mappings")),
        sa.UniqueConstraint(
            "instrument_id",
            "provider_name",
            name=op.f("uq_provider_mappings_instrument_id_provider_name"),
        ),
        sa.UniqueConstraint(
            "provider_name",
            "external_id",
            name=op.f("uq_provider_mappings_provider_name_external_id"),
        ),
    )
    op.create_table(
        "sports_fixtures",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "sport", sa.String(length=24), server_default=sa.text("'FOOTBALL'"), nullable=False
        ),
        sa.Column("league_id", sa.UUID(), nullable=False),
        sa.Column("season", sa.String(length=16), nullable=False),
        sa.Column("home_team_id", sa.UUID(), nullable=False),
        sa.Column("away_team_id", sa.UUID(), nullable=False),
        sa.Column("kickoff_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status", sa.String(length=24), server_default=sa.text("'SCHEDULED'"), nullable=False
        ),
        sa.Column("home_score_ft", sa.Integer(), nullable=True),
        sa.Column("away_score_ft", sa.Integer(), nullable=True),
        sa.Column("home_score_ht", sa.Integer(), nullable=True),
        sa.Column("away_score_ht", sa.Integer(), nullable=True),
        sa.Column(
            "lineup_confirmed", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("venue", sa.String(length=160), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["away_team_id"],
            ["instruments.id"],
            name=op.f("fk_sports_fixtures_away_team_id_instruments"),
        ),
        sa.ForeignKeyConstraint(
            ["home_team_id"],
            ["instruments.id"],
            name=op.f("fk_sports_fixtures_home_team_id_instruments"),
        ),
        sa.ForeignKeyConstraint(
            ["league_id"], ["instruments.id"], name=op.f("fk_sports_fixtures_league_id_instruments")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sports_fixtures")),
    )
    op.create_index(
        "idx_fixtures_kickoff", "sports_fixtures", ["kickoff_at", "status"], unique=False
    )
    op.create_table(
        "stock_fundamentals",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("instrument_id", sa.UUID(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("filing_date", sa.Date(), nullable=False),
        sa.Column("period_type", sa.String(length=8), nullable=False),
        sa.Column("revenue", sa.Double(), nullable=True),
        sa.Column("net_income", sa.Double(), nullable=True),
        sa.Column("eps_diluted", sa.Double(), nullable=True),
        sa.Column("free_cash_flow", sa.Double(), nullable=True),
        sa.Column("total_debt", sa.Double(), nullable=True),
        sa.Column("total_equity", sa.Double(), nullable=True),
        sa.Column("pe_ratio", sa.Double(), nullable=True),
        sa.Column("ev_to_ebitda", sa.Double(), nullable=True),
        sa.Column("dividend_yield", sa.Double(), nullable=True),
        sa.Column("market_cap", sa.Double(), nullable=True),
        sa.Column(
            "raw_metrics_json",
            postgresql.JSONB(astext_type=Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_stock_fundamentals_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_fundamentals")),
        sa.UniqueConstraint(
            "instrument_id",
            "period_end",
            "period_type",
            name=op.f("uq_stock_fundamentals_instrument_id_period_end_period_type"),
        ),
    )
    op.create_index(
        "idx_fund_inst_filing",
        "stock_fundamentals",
        ["instrument_id", sa.literal_column("filing_date DESC")],
        unique=False,
    )
    op.create_table(
        "watchlists",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_watchlists_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_watchlists")),
    )
    op.create_table(
        "predictions",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("instrument_id", sa.UUID(), nullable=True),
        sa.Column("fixture_id", sa.UUID(), nullable=True),
        sa.Column("model_id", sa.UUID(), nullable=False),
        sa.Column("horizon", sa.String(length=16), nullable=False),
        sa.Column("market_type", sa.String(length=48), nullable=False),
        sa.Column("predicted_outcome", sa.String(length=48), nullable=False),
        sa.Column("probabilities_json", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("expected_range_json", postgresql.JSONB(astext_type=Text()), nullable=True),
        sa.Column("model_confidence_score", sa.Double(), nullable=False),
        sa.Column("model_confidence_label", sa.String(length=16), nullable=False),
        sa.Column("data_quality_score", sa.Double(), nullable=False),
        sa.Column("historical_accuracy_ref", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("abstained", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("abstention_reason", sa.String(length=255), nullable=True),
        sa.Column("data_freshness_status", sa.String(length=24), nullable=False),
        sa.Column("evidence_pack_json", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column("ai_explanation_json", postgresql.JSONB(astext_type=Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["fixture_id"],
            ["sports_fixtures.id"],
            name=op.f("fk_predictions_fixture_id_sports_fixtures"),
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_predictions_instrument_id_instruments"),
        ),
        sa.ForeignKeyConstraint(
            ["model_id"], ["model_registry.id"], name=op.f("fk_predictions_model_id_model_registry")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_predictions_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_predictions")),
    )
    op.create_index(
        "idx_preds_domain_created",
        "predictions",
        ["domain", sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "idx_preds_expires",
        "predictions",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("abstained = false"),
    )
    op.create_table(
        "sports_fixture_stats",
        sa.Column("fixture_id", sa.UUID(), nullable=False),
        sa.Column("team_id", sa.UUID(), nullable=False),
        sa.Column("is_home", sa.Boolean(), nullable=False),
        sa.Column("xg", sa.Double(), nullable=True),
        sa.Column("xga", sa.Double(), nullable=True),
        sa.Column("shots", sa.Integer(), nullable=True),
        sa.Column("shots_on_target", sa.Integer(), nullable=True),
        sa.Column("possession_pct", sa.Double(), nullable=True),
        sa.Column("corners", sa.Integer(), nullable=True),
        sa.Column("yellow_cards", sa.Integer(), nullable=True),
        sa.Column("red_cards", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["fixture_id"],
            ["sports_fixtures.id"],
            name=op.f("fk_sports_fixture_stats_fixture_id_sports_fixtures"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["instruments.id"],
            name=op.f("fk_sports_fixture_stats_team_id_instruments"),
        ),
        sa.PrimaryKeyConstraint("fixture_id", "team_id", name=op.f("pk_sports_fixture_stats")),
    )
    op.create_table(
        "sports_odds_snapshots",
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fixture_id", sa.UUID(), nullable=False),
        sa.Column("bookmaker", sa.String(length=64), nullable=False),
        sa.Column("market_type", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("line_value", sa.Double(), nullable=True),
        sa.Column("decimal_odds", sa.Double(), nullable=False),
        sa.Column("is_closing", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.ForeignKeyConstraint(
            ["fixture_id"],
            ["sports_fixtures.id"],
            name=op.f("fk_sports_odds_snapshots_fixture_id_sports_fixtures"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "captured_at",
            "fixture_id",
            "bookmaker",
            "market_type",
            "selection",
            name=op.f("pk_sports_odds_snapshots"),
        ),
    )
    op.create_table(
        "watchlist_items",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("watchlist_id", sa.UUID(), nullable=False),
        sa.Column("instrument_id", sa.UUID(), nullable=False),
        sa.Column(
            "alert_rules_json",
            postgresql.JSONB(astext_type=Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_watchlist_items_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["watchlist_id"],
            ["watchlists.id"],
            name=op.f("fk_watchlist_items_watchlist_id_watchlists"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_watchlist_items")),
        sa.UniqueConstraint(
            "watchlist_id",
            "instrument_id",
            name=op.f("uq_watchlist_items_watchlist_id_instrument_id"),
        ),
    )
    op.create_table(
        "alerts_log",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("prediction_id", sa.UUID(), nullable=True),
        sa.Column("channel", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=Text()), nullable=False),
        sa.Column(
            "delivered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["prediction_id"],
            ["predictions.id"],
            name=op.f("fk_alerts_log_prediction_id_predictions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_alerts_log_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alerts_log")),
    )
    op.create_table(
        "paper_positions_orders",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("portfolio_id", sa.UUID(), nullable=False),
        sa.Column("prediction_id", sa.UUID(), nullable=True),
        sa.Column("instrument_id", sa.UUID(), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("order_type", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Double(), nullable=False),
        sa.Column("limit_price", sa.Double(), nullable=True),
        sa.Column("entry_price", sa.Double(), nullable=True),
        sa.Column("stop_loss", sa.Double(), nullable=True),
        sa.Column("take_profit", sa.Double(), nullable=True),
        sa.Column("spread_cost", sa.Double(), server_default=sa.text("0"), nullable=False),
        sa.Column("slippage_cost", sa.Double(), server_default=sa.text("0"), nullable=False),
        sa.Column("commission_cost", sa.Double(), server_default=sa.text("0"), nullable=False),
        sa.Column("exit_price", sa.Double(), nullable=True),
        sa.Column("realized_pnl", sa.Double(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'OPEN'"), nullable=False),
        sa.Column(
            "opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_paper_positions_orders_instrument_id_instruments"),
        ),
        sa.ForeignKeyConstraint(
            ["portfolio_id"],
            ["paper_portfolios.id"],
            name=op.f("fk_paper_positions_orders_portfolio_id_paper_portfolios"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["prediction_id"],
            ["predictions.id"],
            name=op.f("fk_paper_positions_orders_prediction_id_predictions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paper_positions_orders")),
    )
    op.create_table(
        "paper_sports_bets",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("portfolio_id", sa.UUID(), nullable=False),
        sa.Column("prediction_id", sa.UUID(), nullable=True),
        sa.Column("fixture_id", sa.UUID(), nullable=False),
        sa.Column("market_type", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("bookmaker", sa.String(length=64), nullable=False),
        sa.Column("odds_taken", sa.Double(), nullable=False),
        sa.Column("model_probability", sa.Double(), nullable=False),
        sa.Column("ev_pct_at_placement", sa.Double(), nullable=False),
        sa.Column("stake_amount", sa.Double(), nullable=False),
        sa.Column("closing_sharp_odds", sa.Double(), nullable=True),
        sa.Column("clv_pct", sa.Double(), nullable=True),
        sa.Column("payout", sa.Double(), nullable=True),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'PENDING'"), nullable=False
        ),
        sa.Column(
            "placed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["fixture_id"],
            ["sports_fixtures.id"],
            name=op.f("fk_paper_sports_bets_fixture_id_sports_fixtures"),
        ),
        sa.ForeignKeyConstraint(
            ["portfolio_id"],
            ["paper_portfolios.id"],
            name=op.f("fk_paper_sports_bets_portfolio_id_paper_portfolios"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["prediction_id"],
            ["predictions.id"],
            name=op.f("fk_paper_sports_bets_prediction_id_predictions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paper_sports_bets")),
    )
    op.create_table(
        "prediction_evaluations",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("prediction_id", sa.UUID(), nullable=False),
        sa.Column("actual_outcome", sa.String(length=48), nullable=False),
        sa.Column("actual_numeric_value", sa.Double(), nullable=True),
        sa.Column("is_directional_correct", sa.Boolean(), nullable=True),
        sa.Column("brier_score", sa.Double(), nullable=True),
        sa.Column("log_loss", sa.Double(), nullable=True),
        sa.Column("mae", sa.Double(), nullable=True),
        sa.Column("rmse_component", sa.Double(), nullable=True),
        sa.Column("clv_pct", sa.Double(), nullable=True),
        sa.Column(
            "evaluated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["prediction_id"],
            ["predictions.id"],
            name=op.f("fk_prediction_evaluations_prediction_id_predictions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_prediction_evaluations")),
        sa.UniqueConstraint("prediction_id", name=op.f("uq_prediction_evaluations_prediction_id")),
    )

    # Default Timescale time index is redundant: each PK already leads with the time column.
    for table, time_col in HYPERTABLES.items() if timescale else ():
        op.execute(
            f"SELECT create_hypertable('{table}', by_range('{time_col}'), "
            "create_default_indexes => FALSE)"
        )


def downgrade() -> None:
    op.drop_table("prediction_evaluations")
    op.drop_table("paper_sports_bets")
    op.drop_table("paper_positions_orders")
    op.drop_table("alerts_log")
    op.drop_table("watchlist_items")
    op.drop_table("sports_odds_snapshots")
    op.drop_table("sports_fixture_stats")
    op.drop_table("predictions")
    op.drop_table("watchlists")
    op.drop_table("stock_fundamentals")
    op.drop_table("sports_fixtures")
    op.drop_table("provider_mappings")
    op.drop_table("paper_portfolios")
    op.drop_table("notification_preferences")
    op.drop_table("news_documents")
    op.drop_table("market_ohlcv")
    op.drop_table("users")
    op.drop_table("model_registry")
    op.drop_table("instruments")
    op.drop_table("economic_events")
    # Extensions are left installed: they may be shared with other schemas.
