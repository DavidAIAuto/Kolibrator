"""Core universe: the instruments kept warm by the worker and used for model training.

Every listed instrument (≈6k stocks, ≈290 FX pairs) can be analysed on demand; its bars are
fetched at analysis time. The free Twelve Data plan (8 req/min, 800/day) cannot keep the
whole list fresh, so scheduled syncs and training baskets are limited to this core set.
"""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Instrument

CORE_FX: tuple[str, ...] = (
    # majors
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "USD/CHF",
    "AUD/USD",
    "USD/CAD",
    "NZD/USD",
    # crosses
    "EUR/GBP",
    "EUR/JPY",
    "GBP/JPY",
    "AUD/JPY",
    "EUR/CHF",
    "EUR/AUD",
    "GBP/CHF",
    "CAD/JPY",
    # liquid exotics
    "USD/MXN",
    "USD/ZAR",
    "USD/TRY",
    "USD/SGD",
    "USD/HKD",
)

BENCHMARK = "SPY"
# Large caps across all eleven GICS sectors, plus broad and sector ETFs as benchmarks.
CORE_STOCKS: tuple[str, ...] = (
    BENCHMARK, "QQQ", "IWM", "DIA",
    # technology / communication
    "AAPL", "MSFT", "NVDA", "GOOGL", "META", "AVGO", "ORCL", "CRM", "ADBE", "AMD", "INTC",
    "CSCO", "NFLX", "DIS", "TMUS",
    # consumer
    "AMZN", "TSLA", "HD", "MCD", "NKE", "SBUX", "WMT", "COST", "PG", "KO", "PEP",
    # financials
    "JPM", "BAC", "WFC", "GS", "MS", "V", "MA", "BRK.B", "AXP",
    # health care
    "JNJ", "UNH", "LLY", "PFE", "MRK", "ABBV", "TMO",
    # energy / materials / industrials / utilities / real estate
    "XOM", "CVX", "COP", "LIN", "CAT", "BA", "GE", "HON", "UPS", "NEE", "DUK", "PLD", "AMT",
)  # fmt: skip


async def core_instruments(
    session: AsyncSession, domain: str, symbols: Sequence[str] | None = None
) -> list[Instrument]:
    """Active instruments of `domain` whose symbol is in the core list, in list order."""
    wanted = list(symbols or (CORE_FX if domain == "FOREX" else CORE_STOCKS))
    rows = (
        (
            await session.execute(
                select(Instrument).where(
                    Instrument.domain == domain,
                    Instrument.symbol.in_(wanted),
                    Instrument.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    order = {s: i for i, s in enumerate(wanted)}
    return sorted(rows, key=lambda i: order[i.symbol])
