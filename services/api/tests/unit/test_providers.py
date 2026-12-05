import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fakeredis import FakeAsyncRedis

from app.core.redis import TokenBucket
from app.providers.base import (
    CircuitBreaker,
    ProviderError,
    ProviderUnavailable,
    classify_bar_freshness,
)
from app.providers.fmp import FMPProvider, merge_statements
from app.providers.oddsapi import match_team
from app.providers.twelvedata import TwelveDataProvider
from app.schemas.prediction import FreshnessStatus

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
async def redis() -> AsyncIterator[FakeAsyncRedis]:
    r = FakeAsyncRedis(decode_responses=True)
    yield r
    await r.aclose()


def mock_client(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _recent_bars(n: int = 3, step: timedelta = timedelta(minutes=15)) -> list[dict[str, str]]:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    return [
        {
            "datetime": (now - step * (n - i)).strftime("%Y-%m-%d %H:%M:%S"),
            "open": "1.1000",
            "high": "1.1010",
            "low": "1.0990",
            "close": "1.1005",
        }
        for i in range(n)
    ]


# ---------------------------------------------------------------- circuit breaker
async def test_breaker_opens_after_three_consecutive_failures(redis: FakeAsyncRedis) -> None:
    cb = CircuitBreaker(redis, "x")
    await cb.record_failure()
    await cb.record_failure()
    assert not await cb.is_open()
    await cb.record_failure()
    assert await cb.is_open()
    assert 0 < await redis.ttl("aq:cb:x:open") <= 120


async def test_breaker_success_resets_consecutive_count(redis: FakeAsyncRedis) -> None:
    cb = CircuitBreaker(redis, "x")
    await cb.record_failure()
    await cb.record_failure()
    await cb.record_success()
    await cb.record_failure()
    assert not await cb.is_open()


# ---------------------------------------------------------------- token bucket
async def test_token_bucket_limits_burst(redis: FakeAsyncRedis) -> None:
    bucket = TokenBucket(redis, "t", capacity=3, refill_per_sec=0.0001)
    results = [await bucket.try_acquire() for _ in range(5)]
    assert results == [True, True, True, False, False]


# ---------------------------------------------------------------- freshness
def test_freshness_classification() -> None:
    now = datetime.now(UTC)
    assert (
        classify_bar_freshness(now - timedelta(minutes=15), "15m", is_delayed=False, now=now)
        == FreshnessStatus.LIVE
    )
    assert (
        classify_bar_freshness(now - timedelta(minutes=15), "15m", is_delayed=True, now=now)
        == FreshnessStatus.DELAYED_15M
    )
    assert (
        classify_bar_freshness(now - timedelta(hours=3), "15m", is_delayed=False, now=now)
        == FreshnessStatus.STALE
    )
    assert (
        classify_bar_freshness(now - timedelta(days=1), "1d", is_delayed=False, now=now)
        == FreshnessStatus.EOD
    )


# ---------------------------------------------------------------- twelvedata
async def test_twelvedata_parses_ohlcv_and_caches(redis: FakeAsyncRedis) -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert req.url.path == "/time_series"
        assert req.url.params["interval"] == "15min"
        assert req.url.params["apikey"] == "k"
        return httpx.Response(200, json={"status": "ok", "values": _recent_bars()})

    td = TwelveDataProvider("k", redis, client=mock_client(handler))
    b = await td.get_ohlcv("EUR/USD", "15m", 3)
    assert len(b.bars) == 3 and b.bars[0].time < b.bars[-1].time
    assert b.is_tick_volume and not b.is_delayed
    assert b.freshness == FreshnessStatus.LIVE
    await td.get_ohlcv("EUR/USD", "15m", 3)
    assert calls == 1  # second call served from cache


async def test_equities_marked_delayed_by_default(redis: FakeAsyncRedis) -> None:
    td = TwelveDataProvider(
        "k",
        redis,
        client=mock_client(lambda _: httpx.Response(200, json={"values": _recent_bars()})),
    )
    b = await td.get_ohlcv("AAPL", "15m", 3)
    assert b.is_delayed and b.freshness == FreshnessStatus.DELAYED_15M


async def test_unconfigured_provider_is_unavailable_never_fabricated(
    redis: FakeAsyncRedis,
) -> None:
    td = TwelveDataProvider(None, redis, client=mock_client(lambda _: httpx.Response(500)))
    with pytest.raises(ProviderUnavailable, match="not configured"):
        await td.get_ohlcv("EUR/USD", "1h", 10)


async def test_error_in_200_body_counts_toward_breaker(redis: FakeAsyncRedis) -> None:
    body = {"status": "error", "code": 429, "message": "credits exhausted"}
    td = TwelveDataProvider(
        "k", redis, client=mock_client(lambda _: httpx.Response(200, json=body))
    )
    td.bucket = None  # isolate the breaker from the local rate limiter
    for _ in range(3):
        with pytest.raises(ProviderUnavailable):
            await td.get_latest_quote("EUR/USD")
    assert await td.breaker.is_open()


async def test_upstream_failure_serves_last_good_copy_as_stale(redis: FakeAsyncRedis) -> None:
    healthy = True

    def handler(_: httpx.Request) -> httpx.Response:
        if healthy:
            return httpx.Response(200, json={"values": _recent_bars()})
        return httpx.Response(503)

    td = TwelveDataProvider("k", redis, client=mock_client(handler))
    first = await td.get_ohlcv("EUR/USD", "1h", 3)
    assert first.freshness != FreshnessStatus.STALE

    healthy = False
    await redis.delete("aq:ohlcv:twelvedata:EUR/USD:1h")  # primary TTL expired
    stale = await td.get_ohlcv("EUR/USD", "1h", 3)
    assert stale.freshness == FreshnessStatus.STALE
    assert stale.bars == first.bars  # same real data, only relabelled


async def test_local_rate_limit_is_raised_not_hidden_behind_old_copy(
    redis: FakeAsyncRedis,
) -> None:
    """Hitting our own per-minute limit must surface (so an analysis can wait for a slot),
    not silently return an hours-old cached copy labelled stale."""
    from app.providers.base import LocalRateLimited

    class NoTokens:
        async def try_acquire(self, cost: float = 1.0) -> bool:
            return False

    td = TwelveDataProvider(
        "k",
        redis,
        client=mock_client(lambda _: httpx.Response(200, json={"values": _recent_bars()})),
    )
    await td.get_ohlcv("EUR/USD", "1h", 3)  # stores a last-good copy
    await redis.delete("aq:ohlcv:twelvedata:EUR/USD:1h")  # primary TTL expired
    td.bucket = NoTokens()  # type: ignore[assignment]
    with pytest.raises(LocalRateLimited):
        await td.get_ohlcv("EUR/USD", "1h", 3)


async def test_non_retryable_4xx_does_not_trip_breaker(redis: FakeAsyncRedis) -> None:
    td = TwelveDataProvider("k", redis, client=mock_client(lambda _: httpx.Response(404)))
    for _ in range(4):
        with pytest.raises(ProviderError):
            await td.get_latest_quote("NOPE")
    assert not await td.breaker.is_open()


# ---------------------------------------------------------------- fmp
INCOME: list[dict[str, Any]] = [
    {
        "date": "2026-06-30",
        "period": "Q2",
        "filingDate": "2026-08-01",
        "revenue": 100.0,
        "netIncome": 20.0,
        "epsDiluted": 1.5,
    },
    {
        "date": "2026-03-31",
        "period": "Q1",
        "fillingDate": "2026-05-02",  # legacy v3 spelling
        "revenue": 90.0,
        "netIncome": 18.0,
        "epsdiluted": 1.3,
    },
    {"date": "2025-12-31", "period": "Q4", "revenue": 80.0},  # no filing date → dropped
]


def test_fmp_merge_requires_filing_date_and_handles_spellings() -> None:
    bal = [
        {"date": "2026-06-30", "period": "Q2", "totalDebt": 50.0, "totalStockholdersEquity": 200.0}
    ]
    cf = [{"date": "2026-06-30", "period": "Q2", "freeCashFlow": 25.0}]
    km = [{"date": "2026-06-30", "period": "Q2", "marketCap": 3000.0, "evToEBITDA": 22.0}]
    rt = [{"date": "2026-06-30", "period": "Q2", "priceToEarningsRatio": 30.0}]
    rows = merge_statements(INCOME, bal, cf, km, rt)
    assert [r.period_type for r in rows] == ["Q2", "Q1"]
    q2, q1 = rows
    assert str(q2.filing_date) == "2026-08-01" and q2.total_debt == 50.0
    assert q2.free_cash_flow == 25.0 and q2.market_cap == 3000.0 and q2.pe_ratio == 30.0
    assert str(q1.filing_date) == "2026-05-02" and q1.eps_diluted == 1.3
    assert q1.total_debt is None  # missing statement → None, not invented


async def test_fmp_get_financials_end_to_end(redis: FakeAsyncRedis) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["symbol"] == "AAPL"
        data = INCOME if req.url.path.endswith("/income-statement") else []
        return httpx.Response(200, content=json.dumps(data))

    fmp = FMPProvider("k", redis, client=mock_client(handler))
    rows = await fmp.get_financials("AAPL")
    assert len(rows) == 2 and all(r.filing_date for r in rows)


# ------------------------------------------------------------------ Odds API team mapping
# football-data.co.uk display names (the rated teams), England + a few others.
_FD_TEAMS = [
    "Man City", "Man United", "Newcastle", "Nott'm Forest", "Brighton", "Tottenham", "West Ham",
    "West Brom", "Wolves", "Sheffield United", "Sheffield Weds", "Bristol City", "Bristol Rvs",
    "Preston", "Northampton", "QPR", "Leeds", "Cardiff", "Swansea", "Norwich",
]  # fmt: skip


@pytest.mark.parametrize(
    ("odds_name", "expected"),
    [
        ("Manchester City", "Man City"),
        ("Manchester United", "Man United"),
        ("Newcastle United", "Newcastle"),
        ("Nottingham Forest", "Nott'm Forest"),
        ("Brighton and Hove Albion", "Brighton"),
        ("Tottenham Hotspur", "Tottenham"),
        ("Cardiff City", "Cardiff"),  # "City" must not pull it towards Man City
        ("Norwich City", "Norwich"),
        ("Leeds United", "Leeds"),
        ("Queens Park Rangers", "QPR"),
        # Same-city traps: the club-type word separates them.
        ("Sheffield Wednesday", "Sheffield Weds"),
        ("Sheffield United", "Sheffield United"),
        ("Bristol Rovers", "Bristol Rvs"),
        ("Bristol City", "Bristol City"),
        ("West Ham United", "West Ham"),
        ("West Bromwich Albion", "West Brom"),
        ("Wolverhampton Wanderers", "Wolves"),
        # "North" shares a stem with "Northampton" but is a different word.
        ("Preston North End", "Preston"),
        # Absent clubs stay unmatched instead of borrowing a rating.
        ("Hull City", None),
        ("Coventry City", None),
        ("Burnley", None),
    ],
)
def test_match_team_england(odds_name: str, expected: str | None) -> None:
    assert match_team(odds_name, {n: n for n in _FD_TEAMS}) == expected


def test_match_team_leftover_word_owned_by_another_club() -> None:
    teams = {n: n for n in ("Independiente", "Ind. Rivadavia", "Racing Club")}
    assert match_team("Independiente Rivadavia", teams) == "Ind. Rivadavia"
    assert match_team("Independiente", teams) == "Independiente"
    swiss = {n: n for n in ("Zurich", "Grasshoppers", "Basel")}
    assert match_team("Grasshopper Zürich", swiss) == "Grasshoppers"
    assert match_team("FC Zürich", swiss) == "Zurich"


def test_match_team_aliases_apply_only_where_their_target_exists() -> None:
    # "vitoria" is aliased to Portugal's Guimaraes, but Brazil has its own Vitoria.
    assert match_team("Vitoria", {"Vitoria": 1, "Bahia": 2}) == 1
    assert match_team("Vitória SC", {"Guimaraes": 1, "Porto": 2}) == 1


def test_match_team_reserve_teams_and_special_letters() -> None:
    assert match_team("Real Sociedad B", {"Sociedad": 1}) is None
    assert match_team("Real Sociedad B", {"Sociedad": 1, "Sociedad B": 2}) == 2
    assert match_team("Bodø/Glimt", {"Bodo/Glimt": 1, "Molde": 2}) == 1
    assert match_team("Śląsk Wrocław", {"Slask Wroclaw": 1, "Legia": 2}) == 1


def test_match_team_refuses_ambiguous_subset() -> None:
    assert match_team("Milan Inter", {"Inter": 1, "Milan": 2}) is None


# ------------------------------------------------------------------ football-data.co.uk
_E0 = (
    "\ufeffDiv,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,HTHG,HTAG,HxG,AxG,HS,AS,HST,AST,"
    "HC,AC,HY,AY,HR,AR,PSCH,PSCD,PSCA,AvgCH,AvgCD,AvgCA,AvgC>2.5,AvgC<2.5\n"
    "E0,21/08/2026,20:00,Arsenal,Coventry,3,0,H,2,0,1.88,0.2,20,4,6,1,8,2,1,1,0,0,"
    "1.2,7.2,15,1.19,6.8,14.2,1.57,2.38\n"
    "E0,05/12/2026,15:00,Chelsea,Leeds,,,,,,,,,,,,,,,,,,,,,,,,,\n"
)
_NEW = (
    "Country,League,Season,Date,Time,Home,Away,HG,AG,Res,PSCH,PSCD,PSCA\n"
    "Argentina,Liga Profesional ,2026,23/11/2026,20:00,Gimnasia L.P.,Newells Old Boys,"
    "2,2,D,2.1,3.1,3.6\n"
    "Argentina,Copa De La Liga Profesional,2026,20/11/2026,20:00,Boca Juniors,Tigre,1,0,H,1.5,4,6\n"
)


def test_footballdata_parses_results_stats_odds_and_uk_time() -> None:
    from datetime import UTC, datetime

    from app.providers.footballdata import parse_main

    rows = parse_main(_E0, "E0")
    done, upcoming = rows[0], rows[1]
    # 20:00 UK in August is BST (UTC+1); 15:00 UK in December is GMT.
    assert done.kickoff_at == datetime(2026, 8, 21, 19, 0, tzinfo=UTC)
    assert upcoming.kickoff_at == datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    assert done.finished and (done.home_goals, done.away_goals) == (3, 0)
    assert not upcoming.finished and upcoming.odds == []
    assert done.stats["home"]["xg"] == 1.88 and done.stats["away"]["xga"] == 1.88
    books = {(o.bookmaker, o.selection) for o in done.odds}
    assert ("pinnacle", "HOME") in books and ("market_avg", "OVER") in books


def test_footballdata_extra_league_filters_competition_despite_trailing_spaces() -> None:
    from app.providers.footballdata import LEAGUES_BY_CODE, parse_extra

    rows = parse_extra(_NEW, LEAGUES_BY_CODE["ARG"])
    assert [(r.home, r.away) for r in rows] == [("Gimnasia L.P.", "Newells Old Boys")]
    assert rows[0].finished and len(rows[0].odds) == 3


def test_footballdata_season_code_and_country_scoped_symbols() -> None:
    from datetime import date

    from app.providers.footballdata import season_code, team_symbol

    assert season_code(date(2026, 11, 24)) == "2627"
    assert season_code(date(2027, 5, 1)) == "2627"
    assert season_code(date(2027, 7, 1)) == "2728"
    assert team_symbol("Argentina", "Racing Club") != team_symbol("Spain", "Racing Club")


async def test_footballdata_cache_roundtrip_with_decoded_redis() -> None:
    """The app's Redis client decodes responses to str; the cache must accept that."""
    import fakeredis

    from app.providers.footballdata import FootballDataClient

    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, text=_E0, headers={"last-modified": "Tue, 24 Nov 2026 09:32:25 GMT"}
        )

    fd = FootballDataClient(redis, client=mock_client(handler))
    first = await fd.fetch("/mmz4281/2627/E0.csv")
    second = await fd.fetch("/mmz4281/2627/E0.csv")
    assert first == second and calls == 1
    assert first[1].isoformat() == "2026-11-24T09:32:25+00:00"
