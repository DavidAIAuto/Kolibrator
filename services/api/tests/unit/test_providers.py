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
_DB_TEAMS = [
    # API-Football display names, as stored (subset of the 2024 top-five leagues).
    "Brighton", "Tottenham", "Newcastle", "Ipswich", "Manchester City", "Manchester United",
    "Bayern München", "1899 Hoffenheim", "FC Augsburg", "SV Elversberg", "VfB Stuttgart",
    "Borussia Dortmund", "Borussia Mönchengladbach", "Athletic Club", "Osasuna", "Alaves",
    "Atletico Madrid", "Real Madrid", "Real Betis", "AC Milan", "Inter", "Atalanta", "AS Roma",
    "Paris Saint Germain", "Lens", "Monaco", "Stade Brestois 29", "Le Havre",
]


@pytest.mark.parametrize(
    ("odds_name", "expected"),
    [
        ("Brighton and Hove Albion", "Brighton"),
        ("Tottenham Hotspur", "Tottenham"),
        ("Newcastle United", "Newcastle"),
        ("Ipswich Town", "Ipswich"),
        ("Manchester City", "Manchester City"),
        ("Manchester United", "Manchester United"),
        ("Bayern Munich", "Bayern München"),
        ("TSG Hoffenheim", "1899 Hoffenheim"),
        ("Augsburg", "FC Augsburg"),
        ("Elversberg", "SV Elversberg"),
        ("VfB Stuttgart", "VfB Stuttgart"),
        ("Borussia Monchengladbach", "Borussia Mönchengladbach"),
        ("Athletic Bilbao", "Athletic Club"),
        ("CA Osasuna", "Osasuna"),
        ("Alavés", "Alaves"),
        ("Atlético Madrid", "Atletico Madrid"),
        ("AC Milan", "AC Milan"),
        ("Inter Milan", "Inter"),
        ("Atalanta BC", "Atalanta"),
        ("RC Lens", "Lens"),
        ("AS Monaco", "Monaco"),
        ("Brest", "Stade Brestois 29"),
        ("Paris Saint Germain", "Paris Saint Germain"),
        # Clubs absent from the rated set must stay unmatched, never borrow a rating.
        ("Paris FC", None),
        ("Le Mans FC", None),
        ("Leeds United", None),
        ("Hull City", None),
        ("Real Racing Club de Santander", None),
        ("1. FC Köln", None),
    ],
)
def test_match_team(odds_name: str, expected: str | None) -> None:
    candidates = {n: n for n in _DB_TEAMS}
    assert match_team(odds_name, candidates) == expected


def test_match_team_refuses_ambiguous_subset() -> None:
    # Not an alias, and its tokens contain both "inter" and "milan": refuse to guess.
    assert match_team("Milan Inter", {"Inter": 1, "AC Milan": 2}) is None
