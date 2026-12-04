"""Sync football data and (re)fit the Dixon-Coles ratings.

    uv run python -m scripts.train_sports --sync     # football-data.co.uk + Odds API fixtures
    uv run python -m scripts.train_sports            # refit only, from stored results

Results, xG and odds come from football-data.co.uk (free, no key); fixtures beyond its
few-day window come from The Odds API's free /events endpoint.
"""

import argparse
import asyncio

from app.db.repositories import market as mrepo
from app.db.session import SessionLocal, engine
from app.engines.sports.training import fit_and_register
from app.services.data_sync import sync_footballdata, sync_league_odds
from scripts._common import report, version_tag


async def main(sync: bool, weeks: int, activate: bool, odds: bool) -> None:
    async with SessionLocal() as s:
        if sync:
            for lg in await mrepo.list_instruments(s, "SPORTS_LEAGUE"):
                fd = await sync_footballdata(s, lg)
                ev = await sync_league_odds(s, lg, with_odds=odds)
                print(f"  ↓ {lg.symbol}: {fd} | odds-api {ev}")
        print("\nFitting ratings:")
        validation = await fit_and_register(
            s, weeks=weeks, activate=activate, version=version_tag()
        )
        if validation:
            print("\nPooled walk-forward holdout:")
            report(validation)
    await engine.dispose()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sync", action="store_true", help="download results/fixtures first")
    ap.add_argument("--odds", action="store_true", help="also spend Odds API credits on odds")
    ap.add_argument("--weeks", type=int, default=8, help="walk-forward evaluation weeks")
    ap.add_argument("--no-activate", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.sync, a.weeks, not a.no_activate, a.odds))
