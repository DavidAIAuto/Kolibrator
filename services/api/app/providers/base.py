"""Provider ABCs, Redis circuit breaker, and the read-through cache with STALE fallback.

Invariant (spec §1.2): adapters never fabricate data. When upstream fails we serve the
last good cached payload marked STALE; with no cached copy we raise ProviderUnavailable
so callers can emit an explicit UNAVAILABLE state.
"""

import abc
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.logging import get_logger
from app.core.redis import TokenBucket, cache_get_json, cache_set_json
from app.schemas.market import (
    EarningsEvent,
    EconomicEventIn,
    FundamentalSnapshot,
    OHLCVBundle,
    Quote,
)
from app.schemas.prediction import FreshnessStatus

log = get_logger(__name__)

M = TypeVar("M", bound=BaseModel)

TIMEFRAME_SECONDS: dict[str, int] = {
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
    "1w": 604800,
}
LAST_GOOD_TTL_SECONDS = 7 * 86400


# --------------------------------------------------------------------------- errors
class ProviderError(Exception):
    """Non-retryable upstream error (bad symbol, 4xx, schema change)."""


class ProviderRetryableError(ProviderError):
    """5xx / 429 / timeout. Counts toward the circuit breaker."""


class ProviderUnavailable(ProviderError):
    """No usable data: not configured, circuit open, or upstream down with no cache."""


class LocalRateLimited(ProviderUnavailable):
    """Our own per-minute limiter said no: a wait, not an outage. The data is fine; the
    caller may retry in a few seconds."""


class CircuitOpenError(ProviderUnavailable):
    pass


# --------------------------------------------------------------------------- breaker
class CircuitBreaker:
    """Opens after `threshold` consecutive retryable failures within `window_seconds`."""

    def __init__(
        self,
        redis: Redis,
        provider: str,
        *,
        threshold: int = 3,
        window_seconds: int = 60,
        open_seconds: int = 120,
    ) -> None:
        self.redis = redis
        self.provider = provider
        self.threshold = threshold
        self.window_seconds = window_seconds
        self.open_seconds = open_seconds
        self.errors_key = f"aq:cb:{provider}:errors"
        self.open_key = f"aq:cb:{provider}:open"

    async def is_open(self) -> bool:
        return bool(await self.redis.exists(self.open_key))

    async def record_failure(self) -> None:
        count = await self.redis.incr(self.errors_key)
        if count == 1:
            await self.redis.expire(self.errors_key, self.window_seconds)
        if count >= self.threshold:
            await self.redis.set(self.open_key, "1", ex=self.open_seconds)
            await self.redis.delete(self.errors_key)
            log.warning("circuit_opened", provider=self.provider, seconds=self.open_seconds)

    async def record_success(self) -> None:
        await self.redis.delete(self.errors_key)


# --------------------------------------------------------------------------- freshness
def classify_bar_freshness(
    last_bar: datetime, timeframe: str, *, is_delayed: bool, now: datetime | None = None
) -> FreshnessStatus:
    now = now or datetime.now(UTC)
    step = TIMEFRAME_SECONDS[timeframe]
    # A bar is timestamped at its open; allow two full bars plus delay slack.
    slack = 900 if is_delayed else 120
    if (now - last_bar).total_seconds() > 2 * step + slack:
        return FreshnessStatus.STALE
    if timeframe in ("1d", "1w"):
        return FreshnessStatus.EOD
    return FreshnessStatus.DELAYED_15M if is_delayed else FreshnessStatus.LIVE


def freshness_from_age(last_ok: datetime | None, now: datetime | None = None) -> FreshnessStatus:
    if last_ok is None:
        return FreshnessStatus.UNAVAILABLE
    age = (now or datetime.now(UTC)) - last_ok
    return FreshnessStatus.LIVE if age <= timedelta(minutes=10) else FreshnessStatus.STALE


# --------------------------------------------------------------------------- base http
class BaseHTTPProvider:
    name: str = "base"
    base_url: str = ""
    timeout_seconds: float = 10.0

    def __init__(
        self,
        api_key: str | None,
        redis: Redis,
        *,
        client: httpx.AsyncClient | None = None,
        bucket: TokenBucket | None = None,
    ) -> None:
        self.api_key = api_key
        self.redis = redis
        self.client = client or httpx.AsyncClient(timeout=self.timeout_seconds)
        self.breaker = CircuitBreaker(redis, self.name)
        self.bucket = bucket

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def aclose(self) -> None:
        await self.client.aclose()

    def _auth_params(self) -> dict[str, str]:
        return {"apikey": self.api_key or ""}

    def _check_payload(self, payload: Any) -> None:
        """Vendors that signal errors inside a 200 body override this."""

    async def _get_json(
        self,
        path: str,
        params: dict[str, Any],
        *,
        bucket: TokenBucket | bool | None = True,
        request_timeout: float | None = None,
    ) -> Any:
        """`bucket=True` uses the provider's limiter, a TokenBucket overrides it, and
        False/None skips it (only for endpoints that cost nothing against the plan)."""
        if not self.configured:
            raise ProviderUnavailable(f"{self.name}: API key not configured")
        if await self.breaker.is_open():
            raise CircuitOpenError(f"{self.name}: circuit open")
        limiter = self.bucket if bucket is True else (bucket or None)
        if limiter is not None and not await limiter.try_acquire():
            raise LocalRateLimited(f"{self.name}: local rate limit reached")
        try:
            resp = await self.client.get(
                f"{self.base_url}{path}",
                params={**params, **self._auth_params()},
                timeout=request_timeout if request_timeout else httpx.USE_CLIENT_DEFAULT,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            await self.breaker.record_failure()
            raise ProviderRetryableError(f"{self.name}: {type(exc).__name__}") from exc
        if resp.status_code == 429 or resp.status_code >= 500:
            await self.breaker.record_failure()
            raise ProviderRetryableError(f"{self.name}: HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise ProviderError(f"{self.name}: HTTP {resp.status_code}")
        payload = resp.json()
        try:
            self._check_payload(payload)
        except ProviderRetryableError:
            await self.breaker.record_failure()
            raise
        await self.breaker.record_success()
        await self._mark_ok()
        return payload

    async def _mark_ok(self) -> None:
        with contextlib.suppress(RedisError):
            await self.redis.set(
                f"aq:prov:{self.name}:last_ok", datetime.now(UTC).isoformat(), ex=7 * 86400
            )

    async def _cached(
        self,
        key: str,
        ttl_seconds: int,
        model: type[M],
        fetch: Callable[[], Awaitable[M]],
        *,
        mark_stale: Callable[[M], M],
        raise_rate_limited: bool = False,
    ) -> M:
        """Read-through cache. Fresh hit → return; miss → fetch & store (+ last-good copy);
        fetch failure → last-good copy passed through `mark_stale`; none → unavailable.
        With `raise_rate_limited`, hitting our own limiter is re-raised instead of serving
        the old copy, so an interactive caller can wait for the next slot."""
        hit = await cache_get_json(self.redis, key)
        if hit is not None:
            return model.model_validate(hit)
        try:
            fresh = await fetch()
        except ProviderError as exc:
            if raise_rate_limited and isinstance(exc, LocalRateLimited):
                raise
            last_good = await cache_get_json(self.redis, f"{key}:lkg")
            if last_good is None:
                if isinstance(exc, ProviderUnavailable):
                    raise
                raise ProviderUnavailable(str(exc)) from exc
            log.info("serving_stale_cache", provider=self.name, key=key, reason=str(exc))
            return mark_stale(model.model_validate(last_good))
        dumped = fresh.model_dump(mode="json")
        await cache_set_json(self.redis, key, dumped, ttl_seconds)
        await cache_set_json(self.redis, f"{key}:lkg", dumped, LAST_GOOD_TTL_SECONDS)
        return fresh


def stale_bundle(b: OHLCVBundle) -> OHLCVBundle:
    return b.model_copy(update={"freshness": FreshnessStatus.STALE})


def stale_quote(q: Quote) -> Quote:
    return q.model_copy(update={"freshness": FreshnessStatus.STALE})


# --------------------------------------------------------------------------- ABCs (§9.1)
class MarketDataProvider(abc.ABC):
    @abc.abstractmethod
    async def get_ohlcv(self, symbol: str, timeframe: str, limit: int) -> OHLCVBundle: ...

    @abc.abstractmethod
    async def get_latest_quote(self, symbol: str) -> Quote: ...


class FundamentalsProvider(abc.ABC):
    @abc.abstractmethod
    async def get_financials(self, symbol: str) -> list[FundamentalSnapshot]: ...

    @abc.abstractmethod
    async def get_earnings_calendar(self, symbol: str) -> list[EarningsEvent]: ...


class MacroProvider(abc.ABC):
    @abc.abstractmethod
    async def get_economic_calendar(self, start: date, end: date) -> list[EconomicEventIn]: ...


class SportsProvider(abc.ABC):
    @abc.abstractmethod
    async def get_fixtures(
        self, league_id: str, date_from: date, date_to: date
    ) -> list[dict[str, Any]]: ...

    @abc.abstractmethod
    async def get_fixture_stats(self, fixture_id: str) -> list[dict[str, Any]]: ...

    @abc.abstractmethod
    async def get_injuries_lineups(self, fixture_id: str) -> dict[str, Any]: ...


class OddsProvider(abc.ABC):
    @abc.abstractmethod
    async def get_odds(self, sport_key: str, markets: list[str]) -> list[dict[str, Any]]: ...
