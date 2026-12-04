"""football-data.co.uk adapter: free CSV results, fixtures and bookmaker odds (no API key).

Two file families:
  * main leagues  — /mmz4281/<season>/<code>.csv (one file per season), with xG/shots for
    most top divisions; upcoming matches for the next few days are in /fixtures.csv.
  * extra leagues — /new/<country>.csv (all seasons in one file, closing odds only);
    upcoming matches in /new_league_fixtures.csv.

Kick-off times in these files are UK local time (Europe/London) and are converted to UTC.
Nothing is synthesised: rows without a parseable date or teams are skipped.
"""

import contextlib
import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import httpx
from redis.asyncio import Redis

from app.core.logging import get_logger
from app.providers.base import ProviderError, ProviderRetryableError, ProviderUnavailable

log = get_logger(__name__)

UK = ZoneInfo("Europe/London")
BASE_URL = "https://www.football-data.co.uk"


@dataclass(frozen=True)
class League:
    code: str  # our instrument symbol, e.g. "E0" or "BRA"
    name: str
    country: str
    family: str  # "main" | "extra"
    league_filter: str | None = None  # extra files can hold several competitions
    oddsapi_key: str | None = None
    odds_priority: int = 3  # 1 = spend Odds API credits on it first


MAIN = "main"
EXTRA = "extra"

LEAGUES: tuple[League, ...] = (
    League("E0", "Premier League", "England", MAIN, None, "soccer_epl", 1),
    League("E1", "Championship", "England", MAIN, None, "soccer_efl_champ", 2),
    League("E2", "League One", "England", MAIN, None, "soccer_england_league1"),
    League("E3", "League Two", "England", MAIN, None, "soccer_england_league2"),
    League("EC", "National League", "England", MAIN),
    League("SC0", "Premiership", "Scotland", MAIN, None, "soccer_spl", 2),
    League("SC1", "Championship", "Scotland", MAIN),
    League("SC2", "League One", "Scotland", MAIN),
    League("SC3", "League Two", "Scotland", MAIN),
    League("D1", "Bundesliga", "Germany", MAIN, None, "soccer_germany_bundesliga", 1),
    League("D2", "2. Bundesliga", "Germany", MAIN, None, "soccer_germany_bundesliga2", 2),
    League("I1", "Serie A", "Italy", MAIN, None, "soccer_italy_serie_a", 1),
    League("I2", "Serie B", "Italy", MAIN, None, "soccer_italy_serie_b"),
    League("SP1", "La Liga", "Spain", MAIN, None, "soccer_spain_la_liga", 1),
    League("SP2", "Segunda División", "Spain", MAIN, None, "soccer_spain_segunda_division"),
    League("F1", "Ligue 1", "France", MAIN, None, "soccer_france_ligue_one", 1),
    League("F2", "Ligue 2", "France", MAIN),
    League("N1", "Eredivisie", "Netherlands", MAIN, None, "soccer_netherlands_eredivisie", 2),
    League("B1", "Pro League", "Belgium", MAIN, None, "soccer_belgium_first_div", 2),
    League("P1", "Primeira Liga", "Portugal", MAIN, None, "soccer_portugal_primeira_liga", 2),
    League("T1", "Süper Lig", "Turkey", MAIN, None, "soccer_turkey_super_league", 2),
    League("G1", "Super League", "Greece", MAIN, None, "soccer_greece_super_league"),
    League(
        "ARG",
        "Liga Profesional",
        "Argentina",
        EXTRA,
        "Liga Profesional",
        "soccer_argentina_primera_division",
        2,
    ),
    League("AUT", "Bundesliga", "Austria", EXTRA, "Bundesliga", "soccer_austria_bundesliga"),
    League("BRA", "Série A", "Brazil", EXTRA, "Serie A", "soccer_brazil_campeonato", 2),
    League("CHN", "Super League", "China", EXTRA, "Super League"),
    League("DNK", "Superliga", "Denmark", EXTRA, "Superliga", "soccer_denmark_superliga"),
    League("FIN", "Veikkausliiga", "Finland", EXTRA, "Veikkausliiga"),
    League("IRL", "Premier Division", "Ireland", EXTRA, "Premier Division"),
    League("JPN", "J1 League", "Japan", EXTRA, "J1 League", "soccer_japan_j_league"),
    League("MEX", "Liga MX", "Mexico", EXTRA, "Liga MX", "soccer_mexico_ligamx", 2),
    League("NOR", "Eliteserien", "Norway", EXTRA, "Eliteserien", "soccer_norway_eliteserien"),
    League("POL", "Ekstraklasa", "Poland", EXTRA, "Ekstraklasa", "soccer_poland_ekstraklasa"),
    League("ROU", "Superliga", "Romania", EXTRA, "Superliga"),
    League("SWE", "Allsvenskan", "Sweden", EXTRA, "Allsvenskan", "soccer_sweden_allsvenskan"),
    League(
        "SWZ",
        "Super League",
        "Switzerland",
        EXTRA,
        "Super League",
        "soccer_switzerland_superleague",
    ),
    League("USA", "MLS", "USA", EXTRA, "MLS", "soccer_usa_mls", 2),
)
LEAGUES_BY_CODE = {lg.code: lg for lg in LEAGUES}

# Competitions football-data.co.uk does not cover. Fixtures and odds come from The Odds API
# only; there is no domestic-style rating table, so the engine forecasts them from the
# bookmaker consensus.
ODDS_ONLY_LEAGUES: tuple[League, ...] = (
    League("UCL", "Champions League", "Europe", "oddsapi", None, "soccer_uefa_champs_league", 1),
    League("UEL", "Europa League", "Europe", "oddsapi", None, "soccer_uefa_europa_league", 2),
    League(
        "UECL",
        "Conference League",
        "Europe",
        "oddsapi",
        None,
        "soccer_uefa_europa_conference_league",
    ),
    League(
        "LIB",
        "Copa Libertadores",
        "South America",
        "oddsapi",
        None,
        "soccer_conmebol_copa_libertadores",
    ),
    League("SAU", "Pro League", "Saudi Arabia", "oddsapi", None, "soccer_saudi_arabia_pro_league"),
)


def season_code(d: date) -> str:
    """European season label used in /mmz4281 paths: 2026/27 → "2627" (season starts July)."""
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def team_slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]+", "_", s).strip("_")[:40]


def team_symbol(country: str, name: str) -> str:
    """Country-scoped, so "Racing" in Argentina and Spain never share a rating."""
    return f"FD_{team_slug(country)[:12]}_{team_slug(name)}"


# --------------------------------------------------------------------------- parsing
@dataclass
class OddsRow:
    bookmaker: str
    market_type: str  # 1X2 | OU_2_5
    selection: str  # HOME | DRAW | AWAY | OVER | UNDER
    decimal_odds: float
    line_value: float | None = None


@dataclass
class FDMatch:
    league: str
    kickoff_at: datetime  # UTC
    home: str
    away: str
    home_goals: int | None = None
    away_goals: int | None = None
    home_ht: int | None = None
    away_ht: int | None = None
    stats: dict[str, dict[str, float | int | None]] = field(default_factory=dict)  # home/away
    odds: list[OddsRow] = field(default_factory=list)

    @property
    def finished(self) -> bool:
        return self.home_goals is not None and self.away_goals is not None

    @property
    def natural_key(self) -> str:
        return f"{self.league}:{self.kickoff_at.date().isoformat()}:{self.home}:{self.away}"


def parse_kickoff(d: str, t: str | None) -> datetime | None:
    d = (d or "").strip()
    if not d:
        return None
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            day = datetime.strptime(d, fmt).date()
            break
        except ValueError:
            continue
    else:
        return None
    hm = time(15, 0)  # older seasons have no Time column; a nominal UK 15:00 slot
    if t and re.fullmatch(r"\d{1,2}:\d{2}", t.strip()):
        h, m = (int(x) for x in t.strip().split(":"))
        hm = time(h, m)
    return datetime.combine(day, hm, tzinfo=UK).astimezone(UTC)


def _f(row: dict[str, str], key: str) -> float | None:
    v = (row.get(key) or "").strip()
    try:
        x = float(v)
    except ValueError:
        return None
    return x if x == x else None  # NaN guard


def _i(row: dict[str, str], key: str) -> int | None:
    x = _f(row, key)
    return None if x is None else int(x)


# (column prefix, bookmaker id) — closing (C) columns are used for finished matches.
_BOOKS = (("PS", "pinnacle"), ("B365", "bet365"), ("Avg", "market_avg"), ("Max", "market_max"))


def _odds(row: dict[str, str], closing: bool) -> list[OddsRow]:
    out: list[OddsRow] = []
    c = "C" if closing else ""
    for prefix, book in _BOOKS:
        trio = [_f(row, f"{prefix}{c}{s}") for s in ("H", "D", "A")]
        if all(x is not None and x > 1.0 for x in trio):
            out += [
                OddsRow(book, "1X2", sel, float(x))  # type: ignore[arg-type]
                for sel, x in zip(("HOME", "DRAW", "AWAY"), trio, strict=True)
            ]
        over, under = _f(row, f"{prefix}{c}>2.5"), _f(row, f"{prefix}{c}<2.5")
        if over and under and over > 1.0 and under > 1.0:
            out += [
                OddsRow(book, "OU_2_5", "OVER", over, 2.5),
                OddsRow(book, "OU_2_5", "UNDER", under, 2.5),
            ]
    return out


def _stats(row: dict[str, str]) -> dict[str, dict[str, float | int | None]]:
    def side(p: str, o: str) -> dict[str, float | int | None]:
        return {
            "xg": _f(row, f"{p}xG"),
            "xga": _f(row, f"{o}xG"),
            "shots": _i(row, f"{p}S"),
            "shots_on_target": _i(row, f"{p}ST"),
            "corners": _i(row, f"{p}C"),
            "yellow_cards": _i(row, f"{p}Y"),
            "red_cards": _i(row, f"{p}R"),
        }

    return {"home": side("H", "A"), "away": side("A", "H")}


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))


def parse_main(text: str, league: str, *, upcoming: bool = False) -> list[FDMatch]:
    """A /mmz4281 season file, or /fixtures.csv filtered to `league` (upcoming=True)."""
    out: list[FDMatch] = []
    for r in _rows(text):
        if (r.get("Div") or "").strip() != league:
            continue
        ko = parse_kickoff(r.get("Date", ""), r.get("Time"))
        home, away = (r.get("HomeTeam") or "").strip(), (r.get("AwayTeam") or "").strip()
        if ko is None or not home or not away:
            continue
        hg, ag = (None, None) if upcoming else (_i(r, "FTHG"), _i(r, "FTAG"))
        m = FDMatch(league, ko, home, away, hg, ag, _i(r, "HTHG"), _i(r, "HTAG"))
        if m.finished:
            m.stats = _stats(r)
        m.odds = _odds(r, closing=m.finished)
        out.append(m)
    return out


def parse_extra(text: str, league: League, *, upcoming: bool = False) -> list[FDMatch]:
    """A /new/<country>.csv file, or /new_league_fixtures.csv (upcoming=True)."""
    out: list[FDMatch] = []
    for r in _rows(text):
        if (r.get("Country") or "").strip() != league.country:
            continue
        if league.league_filter and (r.get("League") or "").strip() != league.league_filter:
            continue
        ko = parse_kickoff(r.get("Date", ""), r.get("Time"))
        home, away = (r.get("Home") or "").strip(), (r.get("Away") or "").strip()
        if ko is None or not home or not away:
            continue
        hg, ag = (None, None) if upcoming else (_i(r, "HG"), _i(r, "AG"))
        m = FDMatch(league.code, ko, home, away, hg, ag)
        m.odds = _odds(r, closing=m.finished)
        out.append(m)
    return out


# --------------------------------------------------------------------------- client
CACHE_TTL_SECONDS = 3 * 3600  # files change at most a few times a day


class FootballDataClient:
    """Downloads CSVs with a Redis cache; returns (text, last_modified)."""

    def __init__(self, redis: Redis, client: httpx.AsyncClient | None = None) -> None:
        self.redis = redis
        self.client = client or httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": "kolibrator-data-sync/1.0"},
        )

    async def aclose(self) -> None:
        await self.client.aclose()

    async def fetch(self, path: str, ttl: int = CACHE_TTL_SECONDS) -> tuple[str, datetime]:
        key = f"aq:fd:{path}"
        raw = await self.redis.hgetall(key)  # type: ignore[misc]
        cached = {
            (k.decode() if isinstance(k, bytes) else k): (
                v.decode("utf-8", "replace") if isinstance(v, bytes) else v
            )
            for k, v in raw.items()
        }
        if "body" in cached and "modified" in cached:
            return cached["body"], datetime.fromisoformat(cached["modified"])
        try:
            resp = await self.client.get(f"{BASE_URL}{path}")
        except httpx.HTTPError as exc:
            raise ProviderRetryableError(f"footballdata: {exc.__class__.__name__}") from exc
        if resp.status_code == 404:
            raise ProviderUnavailable(f"footballdata: {path} not published")
        if resp.status_code >= 500 or resp.status_code == 429:
            raise ProviderRetryableError(f"footballdata: HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise ProviderError(f"footballdata: HTTP {resp.status_code}")
        body = resp.content.decode("utf-8", "replace")
        modified = datetime.now(UTC)
        if lm := resp.headers.get("last-modified"):
            with contextlib.suppress(ValueError):
                modified = datetime.strptime(lm, "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=UTC)
        await self.redis.hset(key, mapping={"body": body, "modified": modified.isoformat()})  # type: ignore[misc]
        await self.redis.expire(key, ttl)
        # Same health marker the HTTP providers write, read by /system/providers.
        await self.redis.set(
            "aq:prov:footballdata:last_ok", datetime.now(UTC).isoformat(), ex=7 * 86400
        )
        return body, modified

    async def results(self, league: League, seasons_back: int = 2) -> list[FDMatch]:
        """Finished matches: current season plus `seasons_back` earlier ones."""
        if league.family == EXTRA:
            text, _ = await self.fetch(f"/new/{league.code}.csv")
            return [m for m in parse_extra(text, league) if m.finished]
        out: list[FDMatch] = []
        today = datetime.now(UTC).date()
        for back in range(seasons_back + 1):
            code = season_code(date(today.year - back, today.month, 1))
            try:
                text, _ = await self.fetch(f"/mmz4281/{code}/{league.code}.csv")
            except ProviderUnavailable:
                continue  # season not started yet / league not covered that year
            out += [m for m in parse_main(text, league.code) if m.finished]
        return out

    async def upcoming(self, league: League) -> tuple[list[FDMatch], datetime | None]:
        """Scheduled matches (next few days) with pre-match odds, and the file timestamp."""
        if league.family == EXTRA:
            text, modified = await self.fetch("/new_league_fixtures.csv", ttl=3600)
            return parse_extra(text, league, upcoming=True), modified
        text, modified = await self.fetch("/fixtures.csv", ttl=3600)
        return parse_main(text, league.code, upcoming=True), modified
