"""The Odds API v4 adapter (decimal odds for h2h and totals)."""

import difflib
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, RootModel
from redis.asyncio import Redis

from app.core.redis import TokenBucket
from app.providers.base import BaseHTTPProvider, OddsProvider


class OddsLine(BaseModel):
    bookmaker: str
    market_type: str  # 1X2 | OU_2_5
    selection: str  # HOME | DRAW | AWAY | OVER | UNDER
    line_value: float | None
    decimal_odds: float
    last_update: datetime


class OddsEvent(BaseModel):
    event_id: str
    commence_time: datetime
    home_team: str
    away_team: str
    lines: list[OddsLine]


class _Events(RootModel[list[OddsEvent]]):
    pass


def parse_event(e: dict[str, Any]) -> OddsEvent:
    lines: list[OddsLine] = []
    home, away = e["home_team"], e["away_team"]
    for bk in e.get("bookmakers", []):
        upd = datetime.fromisoformat(
            bk.get("last_update", e["commence_time"]).replace("Z", "+00:00")
        )
        for m in bk.get("markets", []):
            for o in m.get("outcomes", []):
                if m["key"] == "h2h":
                    sel = "HOME" if o["name"] == home else "AWAY" if o["name"] == away else "DRAW"
                    lines.append(
                        OddsLine(
                            bookmaker=bk["key"],
                            market_type="1X2",
                            selection=sel,
                            line_value=None,
                            decimal_odds=float(o["price"]),
                            last_update=upd,
                        )
                    )
                elif m["key"] == "totals" and float(o.get("point", 0)) == 2.5:
                    lines.append(
                        OddsLine(
                            bookmaker=bk["key"],
                            market_type="OU_2_5",
                            selection=o["name"].upper(),
                            line_value=2.5,
                            decimal_odds=float(o["price"]),
                            last_update=upd,
                        )
                    )
    return OddsEvent(
        event_id=e["id"],
        commence_time=datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")),
        home_team=home,
        away_team=away,
        lines=lines,
    )


_STOP = {"fc", "cf", "afc", "sc", "ac", "as", "ss", "us", "club", "de", "the", "calcio", "1."}


def normalize_team(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(t for t in s.split() if t not in _STOP)


def match_event(
    events: list[OddsEvent], home: str, away: str, kickoff: datetime, min_ratio: float = 0.72
) -> OddsEvent | None:
    """Pair a fixture with an odds event by kickoff (±3h) and fuzzy team names."""
    best: tuple[float, OddsEvent] | None = None
    h, a = normalize_team(home), normalize_team(away)
    for ev in events:
        if abs(ev.commence_time - kickoff) > timedelta(hours=3):
            continue
        score = min(
            difflib.SequenceMatcher(None, h, normalize_team(ev.home_team)).ratio(),
            difflib.SequenceMatcher(None, a, normalize_team(ev.away_team)).ratio(),
        )
        if score >= min_ratio and (best is None or score > best[0]):
            best = (score, ev)
    return best[1] if best else None


class OddsAPIProvider(BaseHTTPProvider, OddsProvider):
    name = "oddsapi"
    base_url = "https://api.the-odds-api.com/v4"

    def __init__(
        self, api_key: str | None, redis: Redis, *, client: httpx.AsyncClient | None = None
    ) -> None:
        bucket = TokenBucket(redis, self.name, capacity=5, refill_per_sec=500 / (30 * 86400))
        super().__init__(api_key, redis, client=client, bucket=bucket)

    def _auth_params(self) -> dict[str, str]:
        return {"apiKey": self.api_key or ""}

    async def get_odds(
        self, sport_key: str, markets: list[str] | None = None
    ) -> list[dict[str, Any]]:
        return [e.model_dump() for e in await self.get_events(sport_key, markets)]

    async def get_events(self, sport_key: str, markets: list[str] | None = None) -> list[OddsEvent]:
        mk = ",".join(markets or ["h2h", "totals"])

        async def fetch() -> _Events:
            p = await self._get_json(
                f"/sports/{sport_key}/odds",
                {"regions": "eu,uk", "markets": mk, "oddsFormat": "decimal"},
            )
            if not isinstance(p, list):
                return _Events([])
            return _Events([parse_event(e) for e in p])

        res = await self._cached(
            f"aq:odds:{sport_key}:{mk}", 900, _Events, fetch, mark_stale=lambda x: x
        )
        return res.root

    @staticmethod
    def now() -> datetime:
        return datetime.now(UTC)
