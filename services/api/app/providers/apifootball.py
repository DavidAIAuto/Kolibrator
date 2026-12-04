"""API-Football v3 adapter: fixtures/results, team stats (incl. xG), injuries, lineups."""

from datetime import UTC, date, datetime
from typing import Any

import httpx
from pydantic import BaseModel, RootModel
from redis.asyncio import Redis

from app.core.redis import TokenBucket
from app.providers.base import (
    BaseHTTPProvider,
    ProviderError,
    ProviderRetryableError,
    SportsProvider,
)

STATUS_MAP = {
    "TBD": "SCHEDULED",
    "NS": "SCHEDULED",
    "1H": "LIVE",
    "HT": "LIVE",
    "2H": "LIVE",
    "ET": "LIVE",
    "BT": "LIVE",
    "P": "LIVE",
    "SUSP": "LIVE",
    "INT": "LIVE",
    "LIVE": "LIVE",
    "FT": "FT",
    "AET": "FT",
    "PEN": "FT",
    "PST": "PST",
    "CANC": "CANC",
    "ABD": "CANC",
    "AWD": "FT",
    "WO": "FT",
}


class AFFixture(BaseModel):
    af_fixture_id: int
    league_id: int
    season: int
    kickoff_at: datetime
    status: str
    venue: str | None
    home_id: int
    home_name: str
    away_id: int
    away_name: str
    home_ft: int | None
    away_ft: int | None
    home_ht: int | None
    away_ht: int | None


class AFTeamStats(BaseModel):
    team_id: int
    xg: float | None
    shots: int | None
    shots_on_target: int | None
    possession_pct: float | None
    corners: int | None
    yellow_cards: int | None
    red_cards: int | None


class AFAbsence(BaseModel):
    team_id: int
    player_id: int
    player: str
    status: str  # OUT | DOUBTFUL
    reason: str | None


class _Fixtures(RootModel[list[AFFixture]]):
    pass


class _Stats(RootModel[list[AFTeamStats]]):
    pass


class _Absences(RootModel[list[AFAbsence]]):
    pass


def _int(v: Any) -> int | None:
    try:
        return None if v in (None, "") else int(str(v).rstrip("%"))
    except ValueError:
        return None


def _float(v: Any) -> float | None:
    try:
        return None if v in (None, "") else float(str(v).rstrip("%"))
    except ValueError:
        return None


def parse_fixture(r: dict[str, Any]) -> AFFixture:
    fx, lg, teams = r["fixture"], r["league"], r["teams"]
    goals, ht = r.get("goals") or {}, (r.get("score") or {}).get("halftime") or {}
    return AFFixture(
        af_fixture_id=fx["id"],
        league_id=lg["id"],
        season=lg["season"],
        kickoff_at=datetime.fromisoformat(fx["date"]).astimezone(UTC),
        status=STATUS_MAP.get(fx["status"]["short"], "SCHEDULED"),
        venue=(fx.get("venue") or {}).get("name"),
        home_id=teams["home"]["id"],
        home_name=teams["home"]["name"],
        away_id=teams["away"]["id"],
        away_name=teams["away"]["name"],
        home_ft=goals.get("home"),
        away_ft=goals.get("away"),
        home_ht=ht.get("home"),
        away_ht=ht.get("away"),
    )


def parse_stats(rows: list[dict[str, Any]]) -> list[AFTeamStats]:
    out: list[AFTeamStats] = []
    for r in rows:
        s = {x["type"]: x["value"] for x in r.get("statistics", [])}
        out.append(
            AFTeamStats(
                team_id=r["team"]["id"],
                xg=_float(s.get("expected_goals")),
                shots=_int(s.get("Total Shots")),
                shots_on_target=_int(s.get("Shots on Goal")),
                possession_pct=_float(s.get("Ball Possession")),
                corners=_int(s.get("Corner Kicks")),
                yellow_cards=_int(s.get("Yellow Cards")),
                red_cards=_int(s.get("Red Cards")),
            )
        )
    return out


class APIFootballProvider(BaseHTTPProvider, SportsProvider):
    name = "apifootball"
    base_url = "https://v3.football.api-sports.io"

    def __init__(
        self, api_key: str | None, redis: Redis, *, client: httpx.AsyncClient | None = None
    ) -> None:
        # Free plan: 100 requests/day (and 10/min). A burst of 10, then the daily allowance
        # spread out, so the quota cannot be exhausted in the first minutes of the day.
        bucket = TokenBucket(redis, self.name, capacity=10, refill_per_sec=90 / 86400)
        super().__init__(api_key, redis, client=client, bucket=bucket)

    def _auth_params(self) -> dict[str, str]:
        return {}

    async def _get_json(
        self,
        path: str,
        params: dict[str, Any],
        *,
        bucket: TokenBucket | bool | None = True,
        request_timeout: float | None = None,
    ) -> Any:
        self.client.headers["x-apisports-key"] = self.api_key or ""
        return await super()._get_json(path, params, bucket=bucket, request_timeout=request_timeout)

    def _check_payload(self, payload: Any) -> None:
        errs = payload.get("errors") if isinstance(payload, dict) else None
        if errs:
            msg = f"{self.name}: {errs}"
            if "rateLimit" in str(errs) or "requests" in str(errs).lower():
                raise ProviderRetryableError(msg)
            raise ProviderError(msg)

    async def get_fixtures(
        self, league_id: str, date_from: date, date_to: date, season: int | None = None
    ) -> list[dict[str, Any]]:
        s = season or (date_from.year if date_from.month >= 7 else date_from.year - 1)

        async def fetch() -> _Fixtures:
            p = await self._get_json(
                "/fixtures",
                {
                    "league": league_id,
                    "season": s,
                    "from": date_from.isoformat(),
                    "to": date_to.isoformat(),
                },
            )
            return _Fixtures([parse_fixture(r) for r in p.get("response", [])])

        res = await self._cached(
            f"aq:af:fx:{league_id}:{s}:{date_from}:{date_to}",
            1800,
            _Fixtures,
            fetch,
            mark_stale=lambda x: x,
        )
        return [f.model_dump() for f in res.root]

    async def get_season_results(self, league_id: str, season: int) -> list[AFFixture]:
        async def fetch() -> _Fixtures:
            p = await self._get_json("/fixtures", {"league": league_id, "season": season})
            return _Fixtures([parse_fixture(r) for r in p.get("response", [])])

        res = await self._cached(
            f"aq:af:season:{league_id}:{season}", 21600, _Fixtures, fetch, mark_stale=lambda x: x
        )
        return res.root

    async def get_fixture_stats(self, fixture_id: str) -> list[dict[str, Any]]:
        async def fetch() -> _Stats:
            p = await self._get_json("/fixtures/statistics", {"fixture": fixture_id})
            return _Stats(parse_stats(p.get("response", [])))

        res = await self._cached(
            f"aq:af:stats:{fixture_id}", 86400 * 30, _Stats, fetch, mark_stale=lambda x: x
        )
        return [s.model_dump() for s in res.root]

    async def get_injuries_lineups(self, fixture_id: str) -> dict[str, Any]:
        async def fetch() -> _Absences:
            p = await self._get_json("/injuries", {"fixture": fixture_id})
            out = []
            for r in p.get("response", []):
                pl = r.get("player") or {}
                kind = str(pl.get("type", ""))
                status = (
                    "OUT"
                    if kind == "Missing Fixture"
                    else "DOUBTFUL"
                    if kind == "Questionable"
                    else None
                )
                if status:
                    out.append(
                        AFAbsence(
                            team_id=r["team"]["id"],
                            player_id=pl.get("id", 0),
                            player=pl.get("name", "?"),
                            status=status,
                            reason=pl.get("reason"),
                        )
                    )
            return _Absences(out)

        res = await self._cached(
            f"aq:af:inj:{fixture_id}", 900, _Absences, fetch, mark_stale=lambda x: x
        )
        lineups = await self._get_json("/fixtures/lineups", {"fixture": fixture_id})
        return {
            "absences": [a.model_dump() for a in res.root],
            "lineup_confirmed": bool(lineups.get("response")),
        }

    async def team_goal_shares(self, team_id: int, season: int) -> dict[int, float]:
        """Player share of team league goals (proxy for attacking contribution)."""
        goals: dict[int, float] = {}
        page = 1
        while page <= 3:
            p = await self._get_json("/players", {"team": team_id, "season": season, "page": page})
            for r in p.get("response", []):
                g = sum((st.get("goals") or {}).get("total") or 0 for st in r.get("statistics", []))
                if g:
                    goals[r["player"]["id"]] = goals.get(r["player"]["id"], 0) + g
            if page >= (p.get("paging") or {}).get("total", 1):
                break
            page += 1
        total = sum(goals.values())
        return {pid: g / total for pid, g in goals.items()} if total else {}
