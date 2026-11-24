"""Seed canonical instruments + provider mappings. Idempotent (ON CONFLICT DO NOTHING).

Run: cd services/api && uv run python -m scripts.seed_instruments
"""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import Instrument, ProviderMapping
from app.db.session import SessionLocal, engine


@dataclass
class Seed:
    domain: str
    symbol: str
    display_name: str
    tier: str
    mappings: dict[str, str] = field(default_factory=dict)  # provider -> external_id
    metadata: dict[str, Any] = field(default_factory=dict)


def _fx(pair: str, tier: str) -> Seed:
    base, quote = pair.split("/")
    pip = 0.01 if quote == "JPY" else 0.0001
    meta = {"base_ccy": base, "quote_ccy": quote, "pip_size": pip}
    return Seed("FOREX", pair, pair, tier, {"twelvedata": pair}, meta)


def _stock(ticker: str, name: str, tier: str = "US_EQUITY") -> Seed:
    return Seed("STOCK", ticker, name, tier, {"twelvedata": ticker, "fmp": ticker})


def _league(code: str, name: str, apifootball_id: str, odds_key: str, country: str) -> Seed:
    maps = {"apifootball": apifootball_id, "oddsapi": odds_key}
    return Seed("SPORTS_LEAGUE", code, name, "FOOTBALL", maps, {"country": country})


SEEDS: list[Seed] = [
    *[
        _fx(p, "MAJOR")
        for p in ("EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "NZD/USD")
    ],
    *[_fx(p, "MINOR") for p in ("EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY", "EUR/CHF")],
    *[_fx(p, "EXOTIC") for p in ("USD/TRY", "USD/ZAR", "USD/MXN")],
    _stock("SPY", "SPDR S&P 500 ETF (benchmark)", "US_ETF"),
    _stock("AAPL", "Apple Inc."),
    _stock("MSFT", "Microsoft Corp."),
    _stock("NVDA", "NVIDIA Corp."),
    _stock("AMZN", "Amazon.com Inc."),
    _stock("GOOGL", "Alphabet Inc. Class A"),
    _stock("META", "Meta Platforms Inc."),
    _stock("TSLA", "Tesla Inc."),
    _stock("JPM", "JPMorgan Chase & Co."),
    _stock("XOM", "Exxon Mobil Corp."),
    _stock("JNJ", "Johnson & Johnson"),
    _league("EPL", "Premier League", "39", "soccer_epl", "England"),
    _league("LALIGA", "La Liga", "140", "soccer_spain_la_liga", "Spain"),
    _league("BUNDESLIGA", "Bundesliga", "78", "soccer_germany_bundesliga", "Germany"),
    _league("SERIEA", "Serie A", "135", "soccer_italy_serie_a", "Italy"),
    _league("LIGUE1", "Ligue 1", "61", "soccer_france_ligue_one", "France"),
    _league("UCL", "UEFA Champions League", "2", "soccer_uefa_champs_league", "Europe"),
]
# Teams are created by the API-Football fixture sync (Phase 2), not hand-seeded.


async def seed() -> tuple[int, int]:
    inst_rows = mapping_rows = 0
    async with SessionLocal() as session, session.begin():
        for s in SEEDS:
            res = await session.execute(
                insert(Instrument)
                .values(
                    domain=s.domain,
                    symbol=s.symbol,
                    display_name=s.display_name,
                    asset_class_tier=s.tier,
                    metadata_json=s.metadata,
                )
                .on_conflict_do_nothing(index_elements=["domain", "symbol"])
            )
            inst_rows += res.rowcount or 0  # type: ignore[attr-defined]
            inst_id = (
                await session.execute(
                    select(Instrument.id).where(
                        Instrument.domain == s.domain, Instrument.symbol == s.symbol
                    )
                )
            ).scalar_one()
            for provider, ext_id in s.mappings.items():
                res = await session.execute(
                    insert(ProviderMapping)
                    .values(instrument_id=inst_id, provider_name=provider, external_id=ext_id)
                    .on_conflict_do_nothing()
                )
                mapping_rows += res.rowcount or 0  # type: ignore[attr-defined]
    await engine.dispose()
    return inst_rows, mapping_rows


if __name__ == "__main__":
    i, m = asyncio.run(seed())
    print(f"Seeded {i} new instruments, {m} new provider mappings ({len(SEEDS)} defined).")
