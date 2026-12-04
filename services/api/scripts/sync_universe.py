"""Load the full instrument universe. Idempotent; safe to re-run (e.g. weekly).

  * Stocks: every NASDAQ/NYSE common stock, ADR and REIT, plus US ETFs (Twelve Data lists).
  * Forex: Major, Minor and Exotic pairs (Twelve Data list).
  * Football: football-data.co.uk leagues + Odds-API-only competitions (UCL, UEL, ...).
    The original API-Football leagues are deactivated, not deleted: their fixtures and
    predictions stay readable, but they no longer appear in lists or scheduled syncs.

Run: cd services/api && uv run python -m scripts.sync_universe [--skip-markets]
Costs 3 Twelve Data credits (reference lists); football leagues cost nothing.
"""

import argparse
import asyncio
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Instrument, ProviderMapping
from app.db.session import SessionLocal, engine
from app.providers import twelvedata as tdm
from app.providers.footballdata import LEAGUES, ODDS_ONLY_LEAGUES
from app.services import providers as P

RETIRED_LEAGUES = ("EPL", "LALIGA", "BUNDESLIGA", "SERIEA", "LIGUE1")
CHUNK = 1000


def _chunks(rows: Sequence[dict[str, Any]], n: int = CHUNK) -> Iterable[Sequence[dict[str, Any]]]:
    for i in range(0, len(rows), n):
        yield rows[i : i + n]


async def upsert_instruments(
    s: AsyncSession,
    domain: str,
    rows: list[dict[str, Any]],
    mappings: dict[str, dict[str, str]],
    *,
    refresh_names: bool = False,
) -> int:
    """rows: {symbol, display_name, asset_class_tier, metadata_json}.
    mappings: symbol → {provider: external id}."""
    before = (
        (await s.execute(select(Instrument.symbol).where(Instrument.domain == domain)))
        .scalars()
        .all()
    )
    for chunk in _chunks(rows):
        stmt = insert(Instrument).values([{"domain": domain, **r} for r in chunk])
        if refresh_names:
            stmt = stmt.on_conflict_do_update(
                index_elements=["domain", "symbol"],
                set_={
                    "display_name": stmt.excluded.display_name,
                    "metadata_json": stmt.excluded.metadata_json,
                    "is_active": True,
                },
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=["domain", "symbol"])
        await s.execute(stmt)
    ids = dict(
        (
            await s.execute(
                select(Instrument.symbol, Instrument.id).where(Instrument.domain == domain)
            )
        )
        .tuples()
        .all()
    )
    map_rows = [
        {"instrument_id": ids[sym], "provider_name": prov, "external_id": ext}
        for sym, provs in mappings.items()
        if sym in ids
        for prov, ext in provs.items()
    ]
    for chunk in _chunks(map_rows):
        await s.execute(insert(ProviderMapping).values(list(chunk)).on_conflict_do_nothing())
    return len(ids) - len(before)


def _pip(quote: str) -> float:
    return 0.01 if quote in ("JPY", "HUF", "ISK", "KRW", "CLP") else 0.0001


async def markets(s: AsyncSession) -> None:
    td = P.twelvedata()
    stocks = await tdm.list_us_stocks(td)
    etfs = await tdm.list_us_etfs(td)
    pairs = await tdm.list_forex_pairs(td)

    stock_rows: list[dict[str, Any]] = [
        {
            "symbol": r["symbol"],
            "display_name": r["name"][:160],
            "asset_class_tier": "US_ETF" if r["type"] == "ETF" else "US_EQUITY",
            "metadata_json": {"exchange": r["exchange"], "type": r["type"]},
        }
        for r in {r["symbol"]: r for r in [*etfs, *stocks]}.values()  # stocks win on clash
    ]
    n = await upsert_instruments(
        s,
        "STOCK",
        stock_rows,
        {r["symbol"]: {"twelvedata": r["symbol"], "fmp": r["symbol"]} for r in stock_rows},
    )
    print(f"  stocks: {len(stock_rows)} listed, {n} new")

    fx_rows: list[dict[str, Any]] = []
    for r in pairs:
        base, quote = r["symbol"].split("/")
        fx_rows.append(
            {
                "symbol": r["symbol"],
                "display_name": f"{r['symbol']} · {r['base']} / {r['quote']}"[:160],
                "asset_class_tier": r["group"].upper(),
                "metadata_json": {"base_ccy": base, "quote_ccy": quote, "pip_size": _pip(quote)},
            }
        )
    n = await upsert_instruments(
        s, "FOREX", fx_rows, {r["symbol"]: {"twelvedata": r["symbol"]} for r in fx_rows}
    )
    print(f"  forex: {len(fx_rows)} listed, {n} new")


async def football(s: AsyncSession) -> None:
    # Each Odds API key may belong to one league only (unique constraint). Release the keys
    # held by the retired API-Football leagues so their successors can claim them.
    retired_ids = select(Instrument.id).where(
        Instrument.domain == "SPORTS_LEAGUE", Instrument.symbol.in_(RETIRED_LEAGUES)
    )
    await s.execute(
        delete(ProviderMapping).where(
            ProviderMapping.provider_name == "oddsapi",
            ProviderMapping.instrument_id.in_(retired_ids),
        )
    )
    rows: list[dict[str, Any]] = []
    maps: dict[str, dict[str, str]] = {}
    for lg in (*LEAGUES, *ODDS_ONLY_LEAGUES):
        rows.append(
            {
                "symbol": lg.code,
                "display_name": lg.name,
                "asset_class_tier": "FOOTBALL",
                "metadata_json": {
                    "country": lg.country,
                    "family": lg.family,
                    "odds_priority": lg.odds_priority,
                },
            }
        )
        m: dict[str, str] = {"oddsapi": lg.oddsapi_key} if lg.oddsapi_key else {}
        if lg.family != "oddsapi":
            m["footballdata"] = lg.code
        maps[lg.code] = m
    n = await upsert_instruments(s, "SPORTS_LEAGUE", rows, maps, refresh_names=True)
    # A league's odds key can change between catalogue versions: keep the mapping current.
    for code, m in maps.items():
        if "oddsapi" not in m:
            continue
        inst_id = (
            await s.execute(
                select(Instrument.id).where(
                    Instrument.domain == "SPORTS_LEAGUE", Instrument.symbol == code
                )
            )
        ).scalar_one()
        await s.execute(
            update(ProviderMapping)
            .where(
                ProviderMapping.instrument_id == inst_id,
                ProviderMapping.provider_name == "oddsapi",
            )
            .values(external_id=m["oddsapi"])
        )
    res = await s.execute(
        update(Instrument)
        .where(Instrument.domain == "SPORTS_LEAGUE", Instrument.symbol.in_(RETIRED_LEAGUES))
        .values(is_active=False)
    )
    print(f"  football: {len(rows)} competitions, {n} new, {res.rowcount} retired")  # type: ignore[attr-defined]


async def main(skip_markets: bool) -> None:
    async with SessionLocal() as s, s.begin():
        await football(s)
    if not skip_markets:
        async with SessionLocal() as s, s.begin():
            await markets(s)
    await engine.dispose()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-markets", action="store_true", help="football only (no API credits)")
    asyncio.run(main(ap.parse_args().skip_markets))
