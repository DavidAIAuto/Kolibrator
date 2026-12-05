"""Twelve Data adapter (FX + US equities OHLCV and quotes)."""

from datetime import UTC, datetime
from typing import Any

import httpx
from redis.asyncio import Redis

from app.core.redis import TokenBucket
from app.providers.base import (
    BaseHTTPProvider,
    MarketDataProvider,
    ProviderError,
    ProviderRetryableError,
    classify_bar_freshness,
    stale_bundle,
    stale_quote,
)
from app.schemas.market import OHLCVBar, OHLCVBundle, Quote

INTERVALS = {"15m": "15min", "1h": "1h", "4h": "4h", "1d": "1day", "1w": "1week"}
OHLCV_TTL = {"15m": 60, "1h": 300, "4h": 900, "1d": 1800, "1w": 1800}


def _is_fx(symbol: str) -> bool:
    return "/" in symbol


def _parse_dt(raw: str) -> datetime:
    fmt = "%Y-%m-%d %H:%M:%S" if " " in raw else "%Y-%m-%d"
    return datetime.strptime(raw, fmt).replace(tzinfo=UTC)


def _opt_float(v: Any) -> float | None:
    return None if v in (None, "") else float(v)


class TwelveDataProvider(BaseHTTPProvider, MarketDataProvider):
    name = "twelvedata"
    base_url = "https://api.twelvedata.com"

    def __init__(
        self,
        api_key: str | None,
        redis: Redis,
        *,
        client: httpx.AsyncClient | None = None,
        equities_delayed: bool = True,
        credits_per_minute: int = 8,
    ) -> None:
        # Twelve Data enforces credits per minute, so any 60 s window may hold at most
        # `capacity + 60 * refill` requests. Splitting N evenly keeps that ≤ N while still
        # allowing a burst large enough for one multi-timeframe FX analysis (4 calls at N=8).
        half = max(credits_per_minute // 2, 1)
        bucket = TokenBucket(
            redis, self.name, capacity=half, refill_per_sec=(credits_per_minute - half) / 60
        )
        super().__init__(api_key, redis, client=client, bucket=bucket)
        # Conservative default: label equity data delayed unless the plan is known real-time.
        self.equities_delayed = equities_delayed

    def _check_payload(self, payload: Any) -> None:
        if isinstance(payload, dict) and payload.get("status") == "error":
            code = int(payload.get("code", 0))
            msg = f"{self.name}: {code} {payload.get('message', '')}"
            if code == 429 or code >= 500:
                raise ProviderRetryableError(msg)
            raise ProviderError(msg)

    def _delayed(self, symbol: str) -> bool:
        return False if _is_fx(symbol) else self.equities_delayed

    async def get_ohlcv(self, symbol: str, timeframe: str, limit: int = 300) -> OHLCVBundle:
        if timeframe not in INTERVALS:
            raise ProviderError(f"unsupported timeframe {timeframe}")

        async def fetch() -> OHLCVBundle:
            payload = await self._get_json(
                "/time_series",
                {
                    "symbol": symbol,
                    "interval": INTERVALS[timeframe],
                    "outputsize": limit,
                    "timezone": "UTC",
                    "order": "asc",
                },
            )
            values = payload.get("values") or []
            if not values:
                raise ProviderError(f"{self.name}: no bars for {symbol} {timeframe}")
            bars = [
                OHLCVBar(
                    time=_parse_dt(v["datetime"]),
                    open=float(v["open"]),
                    high=float(v["high"]),
                    low=float(v["low"]),
                    close=float(v["close"]),
                    volume=_opt_float(v.get("volume")),
                )
                for v in values
            ]
            bars.sort(key=lambda b: b.time)
            delayed = self._delayed(symbol)
            return OHLCVBundle(
                symbol=symbol,
                timeframe=timeframe,
                provider=self.name,
                bars=bars,
                is_tick_volume=_is_fx(symbol),
                is_delayed=delayed,
                freshness=classify_bar_freshness(bars[-1].time, timeframe, is_delayed=delayed),
                fetched_at=datetime.now(UTC),
            )

        return await self._cached(
            f"aq:ohlcv:{self.name}:{symbol}:{timeframe}",
            OHLCV_TTL[timeframe],
            OHLCVBundle,
            fetch,
            mark_stale=stale_bundle,
            # Analyses wait for a free slot (data_sync.fetch_bars) rather than run on an
            # hours-old copy; background jobs fall back to the bars stored in Postgres.
            raise_rate_limited=True,
        )

    async def get_latest_quote(self, symbol: str) -> Quote:
        async def fetch() -> Quote:
            p = await self._get_json("/quote", {"symbol": symbol, "timezone": "UTC"})
            if "close" not in p:
                raise ProviderError(f"{self.name}: malformed quote for {symbol}")
            ts = (
                datetime.fromtimestamp(int(p["last_quote_at"]), UTC)
                if p.get("last_quote_at")
                else datetime.fromtimestamp(int(p["timestamp"]), UTC)
                if p.get("timestamp")
                else _parse_dt(p["datetime"])
            )
            delayed = self._delayed(symbol)
            return Quote(
                symbol=symbol,
                provider=self.name,
                price=float(p["close"]),
                bid=None,  # Twelve Data /quote is mid/last only; spread simulated downstream
                ask=None,
                timestamp=ts,
                is_delayed=delayed,
                freshness=classify_bar_freshness(ts, "15m", is_delayed=delayed),
            )

        ttl = 30 if _is_fx(symbol) else 60
        return await self._cached(
            f"aq:quote:{self.name}:{symbol}", ttl, Quote, fetch, mark_stale=stale_quote
        )


# --------------------------------------------------------------------------- reference data
STOCK_EXCHANGES = frozenset({"NASDAQ", "NYSE"})
ETF_EXCHANGES = frozenset({"NASDAQ", "NYSE", "CBOE"})  # excludes OTC and unlisted funds
STOCK_TYPES = frozenset({"Common Stock", "American Depositary Receipt", "REIT"})
FX_GROUPS = frozenset({"Major", "Minor", "Exotic"})  # Exotic-Cross: illiquid, rarely quoted


async def list_us_stocks(td: TwelveDataProvider) -> list[dict[str, str]]:
    """NASDAQ/NYSE common stocks, ADRs and REITs: [{symbol, name, exchange, type}]."""
    p = await td._get_json("/stocks", {"country": "United States"}, request_timeout=120.0)
    rows = p.get("data", []) if isinstance(p, dict) else []
    return [
        {
            "symbol": r["symbol"],
            "name": r.get("name") or r["symbol"],
            "exchange": r["exchange"],
            "type": r["type"],
        }
        for r in rows
        if r.get("exchange") in STOCK_EXCHANGES and r.get("type") in STOCK_TYPES and r.get("symbol")
    ]


async def list_us_etfs(td: TwelveDataProvider) -> list[dict[str, str]]:
    p = await td._get_json("/etfs", {"country": "United States"}, request_timeout=120.0)
    rows = p.get("data", []) if isinstance(p, dict) else []
    return [
        {
            "symbol": r["symbol"],
            "name": r.get("name") or r["symbol"],
            "exchange": r.get("exchange", ""),
            "type": "ETF",
        }
        for r in rows
        if r.get("symbol") and r.get("exchange") in ETF_EXCHANGES
    ]


async def list_forex_pairs(td: TwelveDataProvider) -> list[dict[str, str]]:
    p = await td._get_json("/forex_pairs", {}, request_timeout=120.0)
    rows = p.get("data", []) if isinstance(p, dict) else []
    return [
        {
            "symbol": r["symbol"],
            "group": r["currency_group"],
            "base": r.get("currency_base", ""),
            "quote": r.get("currency_quote", ""),
        }
        for r in rows
        if r.get("currency_group") in FX_GROUPS and "/" in (r.get("symbol") or "")
    ]
