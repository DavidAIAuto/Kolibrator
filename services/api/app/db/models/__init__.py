"""Import every model so `Base.metadata` is complete for Alembic and tests."""

from app.db.models.base import Base
from app.db.models.fundamentals import StockFundamental
from app.db.models.instruments import Instrument, ProviderMapping
from app.db.models.market import EconomicEvent, MarketOHLCV
from app.db.models.ml import ModelRegistry, Prediction, PredictionEvaluation
from app.db.models.news import NewsDocument
from app.db.models.paper import PaperPortfolio, PaperPositionOrder, PaperSportsBet
from app.db.models.sports import SportsFixture, SportsFixtureStats, SportsOddsSnapshot
from app.db.models.users import NotificationPreference, User
from app.db.models.watchlists import AlertLog, Watchlist, WatchlistItem

HYPERTABLES: dict[str, str] = {
    "market_ohlcv": "time",
    "sports_odds_snapshots": "captured_at",
}

__all__ = [
    "HYPERTABLES",
    "AlertLog",
    "Base",
    "EconomicEvent",
    "Instrument",
    "MarketOHLCV",
    "ModelRegistry",
    "NewsDocument",
    "NotificationPreference",
    "PaperPortfolio",
    "PaperPositionOrder",
    "PaperSportsBet",
    "Prediction",
    "PredictionEvaluation",
    "ProviderMapping",
    "SportsFixture",
    "SportsFixtureStats",
    "SportsOddsSnapshot",
    "StockFundamental",
    "User",
    "Watchlist",
    "WatchlistItem",
]
