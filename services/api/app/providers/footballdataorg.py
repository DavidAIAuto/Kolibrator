"""football-data.org v4: today's and live match scores for the free tier's competitions.

Free tier: 10 requests/minute and scores that can lag the real match by a few minutes.
One `/matches` request returns every match of every covered competition for a date
range, and it is cached for 60 s, so the live page costs about one request a minute no
matter how many people watch it.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx
from pydantic import BaseModel
from redis.asyncio import Redis

from app.core.redis import TokenBucket
from app.providers.base import BaseHTTPProvider

# football-data.org competition code → our league symbol (football-data.co.uk naming).
COMPETITION_TO_LEAGUE: dict[str, str] = {
    "PL": "E0",
    "ELC": "E1",
    "BL1": "D1",
    "PD": "SP1",
    "SA": "I1",
    "FL1": "F1",
    "DED": "N1",
    "PPL": "P1",
    "BSA": "BRA",
    "CL": "UCL",
}

# Their status values → what the page shows.
STATUS_MAP: dict[str, str] = {
    "IN_PLAY": "LIVE",
    "PAUSED": "HT",
    "FINISHED": "FT",
    "AWARDED": "FT",
    "SCHEDULED": "UPCOMING",
    "TIMED": "UPCOMING",
    "POSTPONED": "POSTPONED",
    "SUSPENDED": "SUSPENDED",
    "CANCELLED": "CANCELLED",
}

LIVE_CACHE_TTL_SECONDS = 60


@dataclass(frozen=True)
class LiveMatch:
    ext_id: int
    competition_code: str
    competition_name: str
    home: str
    away: str
    kickoff_at: datetime
    status: str  # LIVE | HT | FT | UPCOMING | POSTPONED | SUSPENDED | CANCELLED
    minute: int | None
    home_score: int | None
    away_score: int | None
    ht_home: int | None
    ht_away: int | None
    # Every name the feed gives for each team (short name first, then the official name):
    # matching tries them all, since either may be the one our fixtures use.
    home_names: tuple[str, ...] = ()
    away_names: tuple[str, ...] = ()


def _int(v: Any) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _team(t: dict[str, Any] | None) -> str:
    t = t or {}
    return str(t.get("shortName") or t.get("name") or "?")


def _names(t: dict[str, Any] | None) -> tuple[str, ...]:
    t = t or {}
    return tuple(dict.fromkeys(str(n) for n in (t.get("shortName"), t.get("name")) if n))


def parse_matches(payload: dict[str, Any]) -> list[LiveMatch]:
    """Matches from a v4 `/matches` payload. While a match is in play, `score.fullTime`
    holds the current score. Malformed rows are skipped rather than guessed."""
    out: list[LiveMatch] = []
    for m in payload.get("matches") or []:
        try:
            kickoff = datetime.fromisoformat(str(m["utcDate"]).replace("Z", "+00:00"))
            comp = m.get("competition") or {}
            score = m.get("score") or {}
            ft = score.get("fullTime") or {}
            ht = score.get("halfTime") or {}
            out.append(
                LiveMatch(
                    ext_id=int(m["id"]),
                    competition_code=str(comp.get("code") or ""),
                    competition_name=str(comp.get("name") or ""),
                    home=_team(m.get("homeTeam")),
                    away=_team(m.get("awayTeam")),
                    kickoff_at=kickoff.astimezone(UTC),
                    status=STATUS_MAP.get(str(m.get("status")), "UPCOMING"),
                    minute=_int(m.get("minute")),
                    home_score=_int(ft.get("home")),
                    away_score=_int(ft.get("away")),
                    ht_home=_int(ht.get("home")),
                    ht_away=_int(ht.get("away")),
                    home_names=_names(m.get("homeTeam")),
                    away_names=_names(m.get("awayTeam")),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


class _MatchesPayload(BaseModel):
    payload: dict[str, Any]
    stale: bool = False


class FootballDataOrgProvider(BaseHTTPProvider):
    name = "footballdataorg"
    base_url = "https://api.football-data.org/v4"

    def __init__(
        self, api_key: str | None, redis: Redis, *, client: httpx.AsyncClient | None = None
    ) -> None:
        # Free plan: 10 requests/minute. Stay under it with a burst of 5, then 5 a minute.
        bucket = TokenBucket(redis, self.name, capacity=5, refill_per_sec=5 / 60)
        super().__init__(api_key, redis, client=client, bucket=bucket)

    def _auth_params(self) -> dict[str, str]:
        return {}  # the key travels in a header, never in the URL

    async def _get_json(
        self,
        path: str,
        params: dict[str, Any],
        *,
        bucket: TokenBucket | bool | None = True,
        request_timeout: float | None = None,
    ) -> Any:
        self.client.headers["X-Auth-Token"] = self.api_key or ""
        return await super()._get_json(path, params, bucket=bucket, request_timeout=request_timeout)

    async def matches(self, date_from: date, date_to: date) -> tuple[list[LiveMatch], bool]:
        """All covered matches in [date_from, date_to]; second value True if the feed was
        unreachable and the last good copy is being shown."""

        async def fetch() -> _MatchesPayload:
            p = await self._get_json(
                "/matches",
                {"dateFrom": date_from.isoformat(), "dateTo": date_to.isoformat()},
            )
            return _MatchesPayload(payload=p if isinstance(p, dict) else {})

        res = await self._cached(
            f"aq:fdorg:matches:{date_from.isoformat()}:{date_to.isoformat()}",
            LIVE_CACHE_TTL_SECONDS,
            _MatchesPayload,
            fetch,
            mark_stale=lambda r: r.model_copy(update={"stale": True}),
        )
        return parse_matches(res.payload), res.stale
