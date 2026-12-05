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


# Letters that NFKD does not decompose to ASCII (they would otherwise vanish: "Bodø" → "bod").
_TRANSLIT = str.maketrans(
    {"ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "ß": "ss", "æ": "ae", "Æ": "AE", "ı": "i",
     "đ": "d", "Đ": "D", "þ": "th", "ð": "d"}
)  # fmt: skip


def normalize_team(name: str) -> str:
    s = unicodedata.normalize("NFKD", name.translate(_TRANSLIT))
    s = s.encode("ascii", "ignore").decode().lower()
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


# Odds API name → football-data.co.uk name (both normalized), for pairs the token rules
# cannot resolve safely. Built from a full comparison of both sources' current team lists.
TEAM_ALIASES: dict[str, str] = {
    # England
    "manchester city": "man city",
    "manchester united": "man united",
    "nottingham forest": "nott m forest",
    "queens park rangers": "qpr",
    "west bromwich albion": "west brom",
    "wolverhampton wanderers": "wolves",
    "sheffield wednesday": "sheffield weds",
    "peterborough united": "peterboro",
    # Germany / Austria
    "borussia monchengladbach": "m gladbach",
    "eintracht frankfurt": "ein frankfurt",
    "bayer leverkusen": "leverkusen",
    "hertha berlin": "hertha",
    "austria wien": "austria vienna",
    # Spain
    "atletico madrid": "ath madrid",
    "celta vigo": "celta",
    "espanyol": "espanol",
    "real sociedad": "sociedad",
    "real sociedad b": "sociedad b",
    "real betis": "betis",
    "real racing santander": "santander",
    "real valladolid": "valladolid",
    "celta fortuna": "celta b",
    # France / Italy / Netherlands / Belgium / Portugal / Greece / Switzerland
    "paris saint germain": "paris sg",
    "inter milan": "inter",
    "fortuna sittard": "for sittard",
    "nec": "nijmegen",  # official name has no city (football-data.org: "NEC")
    "az": "az alkmaar",
    "cercle brugge ksv": "cercle brugge",
    "vitoria": "guimaraes",
    "levadiakos": "levadeiakos",
    "aek athens": "aek",
    "atromitos athens": "atromitos",
    "cracovia krakow": "cracovia",
    "wisla krakow": "wisla",
    "brighton and hove albion": "brighton",
    "preston north end": "preston",
    "grasshopper zurich": "grasshoppers",
    # Turkey
    "amed sk": "amedspor",
    "basaksehir": "buyuksehyr",
    "erzurum bb": "erzurumspor",
    # Americas / Asia
    "atletico mineiro": "atletico mg",
    "atletico paranaense": "athletico pr",
    "independiente rivadavia": "ind rivadavia",
    "instituto cordoba": "instituto",
    "austria lustenau": "a lustenau",
    "tokyo verdy": "verdy",
    "urawa red diamonds": "urawa reds",
}

# Words that name a club *type* rather than the club: "City" alone would make every
# "X City" look like Man City. Not used to find a match, but a candidate's own club-type
# word must appear in the other name ("Sheffield United" never matches "Sheffield
# Wednesday", "Bristol City" never matches "Bristol Rovers").
GENERIC_TOKENS = frozenset(
    {
        "city", "united", "town", "county", "athletic", "wanderers", "rovers", "albion",
        "rangers", "hotspur", "sporting", "club", "sk", "if", "bk", "ff", "fk", "sv", "cd",
        "ud", "sd", "cp", "sc", "ca", "bc", "rc", "aif", "ik", "jk", "nk", "ks", "ksv", "is",
    }
)  # fmt: skip
RESERVE_MARKERS = frozenset({"b", "ii", "u21", "u23"})  # second teams are different clubs


def _tokens(name: str) -> list[str]:
    return normalize_team(name).split()


def _key_tokens(name: str) -> frozenset[str]:
    """Distinctive tokens: no club-type words, no numbers, no 1-2 letter fragments, but
    reserve-team markers are kept. 3-letter words stay ("Ham" separates West Ham)."""
    toks = _tokens(name)
    keep = frozenset(
        t
        for t in toks
        if t in RESERVE_MARKERS or (len(t) >= 3 and not t.isdigit() and t not in GENERIC_TOKENS)
    )
    return keep or frozenset(toks)


def _generic(name: str) -> frozenset[str]:
    return frozenset(
        t
        for t in _tokens(name)
        if t in {"city", "united", "rovers", "wanderers", "town", "county", "athletic", "albion"}
    )


def _same(a: str, b: str) -> bool:
    """Token equality tolerant of short suffix variants (hamburger≈hamburg, goztepe≈goztep)
    but not of different words sharing a stem ("north" is not "northampton")."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 5 and len(long_) - len(short) <= 3 and long_.startswith(short)


def _covers(small: frozenset[str], big: frozenset[str]) -> bool:
    return all(any(_same(a, b) for b in big) for a in small)


def match_team(odds_name: str, candidates: dict[str, Any]) -> Any | None:
    """Map an Odds API team name onto one of `candidates` ({display name: value}).

    Deliberately strict: a wrong match silently applies another team's rating, while no
    match makes the engine abstain or fall back to the bookmaker consensus. Order: alias →
    identical name → identical distinctive tokens → the single candidate whose tokens the
    name contains (or that contains the name's tokens). Every token match must also pass
    the club-type guard and the leftover-word check. Ties → None.
    """
    norm = normalize_team(odds_name)
    by_norm = {normalize_team(n): v for n, v in candidates.items()}
    if TEAM_ALIASES.get(norm) in by_norm:  # aliases are global; apply only where they fit
        return by_norm[TEAM_ALIASES[norm]]
    if norm in by_norm:
        return by_norm[norm]
    target = _key_tokens(odds_name)
    odds_generic = _generic(odds_name)
    keyed = {n: _key_tokens(n) for n in candidates}

    odds_reserve = target & RESERVE_MARKERS

    def plausible(n: str) -> bool:
        if (keyed[n] & RESERVE_MARKERS) != odds_reserve:
            return False  # a reserve side is a different team from its first team
        if not _generic(n) <= odds_generic and odds_generic:
            return False  # "Sheffield United" vs "Sheffield Wednesday"
        if _generic(n) and not odds_generic and not _generic(n) <= set(_tokens(odds_name)):
            # candidate is "X United/City/...", the odds name has no club-type word: only
            # acceptable if no other candidate shares the same distinctive tokens
            twins = [m for m in keyed if m != n and keyed[m] == keyed[n]]
            if twins:
                return False
        # Leftover words in the odds name that another candidate owns → a different club
        # ("Independiente Rivadavia" is not "Independiente": "Ind. Rivadavia" exists).
        extras = [t for t in target if not any(_same(t, k) for k in keyed[n])]
        return not any(any(_same(t, k) for k in keyed[m]) for m in keyed if m != n for t in extras)

    exact = [v for n, v in candidates.items() if keyed[n] == target and plausible(n)]
    if exact:
        return exact[0] if len(exact) == 1 else None
    subset = [v for n, v in candidates.items() if _covers(keyed[n], target) and plausible(n)]
    if subset:
        return subset[0] if len(subset) == 1 else None
    # Odds API name is the short one ("Bilbao" vs "Ath Bilbao"): same uniqueness rule.
    superset = [v for n, v in candidates.items() if _covers(target, keyed[n]) and plausible(n)]
    return superset[0] if len(superset) == 1 else None


# Free plan: 500 credits/month; every /odds call costs len(markets) × len(regions).
# One region keeps each call at 2 credits; /events (fixtures without odds) is free.
MONTHLY_CREDITS = 500
REGIONS = "eu"
DEFAULT_MARKETS = ("h2h", "totals")
CREDITS_PER_CALL = len(REGIONS.split(",")) * len(DEFAULT_MARKETS)


class OddsAPIProvider(BaseHTTPProvider, OddsProvider):
    name = "oddsapi"
    base_url = "https://api.the-odds-api.com/v4"

    def __init__(
        self, api_key: str | None, redis: Redis, *, client: httpx.AsyncClient | None = None
    ) -> None:
        # Budget in calls, not credits: burst of one sweep over six leagues, and the rest of
        # the monthly allowance spread evenly so the quota cannot run out mid-month.
        calls_per_month = MONTHLY_CREDITS // CREDITS_PER_CALL
        burst = 6
        bucket = TokenBucket(
            redis,
            self.name,
            capacity=burst,
            refill_per_sec=(calls_per_month - burst) / (30 * 86400),
        )
        super().__init__(api_key, redis, client=client, bucket=bucket)
        self.free_bucket = TokenBucket(redis, f"{self.name}:free", capacity=10, refill_per_sec=1.0)

    def _auth_params(self) -> dict[str, str]:
        return {"apiKey": self.api_key or ""}

    async def get_odds(
        self, sport_key: str, markets: list[str] | None = None
    ) -> list[dict[str, Any]]:
        return [e.model_dump() for e in await self.get_events(sport_key, markets)]

    async def get_events(self, sport_key: str, markets: list[str] | None = None) -> list[OddsEvent]:
        mk = ",".join(markets or DEFAULT_MARKETS)

        async def fetch() -> _Events:
            p = await self._get_json(
                f"/sports/{sport_key}/odds",
                {"regions": REGIONS, "markets": mk, "oddsFormat": "decimal"},
            )
            if not isinstance(p, list):
                return _Events([])
            return _Events([parse_event(e) for e in p])

        res = await self._cached(
            f"aq:odds:{sport_key}:{mk}", 900, _Events, fetch, mark_stale=lambda x: x
        )
        return res.root

    async def list_events(self, sport_key: str) -> list[OddsEvent]:
        """Upcoming fixtures without odds. Costs no credits, so it has its own polite limit
        instead of drawing on the monthly odds budget."""

        async def fetch() -> _Events:
            p = await self._get_json(f"/sports/{sport_key}/events", {}, bucket=self.free_bucket)
            if not isinstance(p, list):
                return _Events([])
            return _Events([parse_event(e) for e in p])

        res = await self._cached(
            f"aq:odds-events:{sport_key}", 3 * 3600, _Events, fetch, mark_stale=lambda x: x
        )
        return res.root

    @staticmethod
    def now() -> datetime:
        return datetime.now(UTC)
