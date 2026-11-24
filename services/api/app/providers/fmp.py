"""Financial Modeling Prep adapter (fundamentals + earnings calendar).

Point-in-time guarantee: every snapshot carries the SEC filing date. Statements without
one are dropped rather than guessed, so downstream `filing_date <= as_of` filters hold.
"""

from datetime import UTC, date, datetime
from typing import Any

import httpx
from pydantic import RootModel
from redis.asyncio import Redis

from app.core.logging import get_logger
from app.core.redis import TokenBucket
from app.providers.base import BaseHTTPProvider, FundamentalsProvider, ProviderError
from app.schemas.market import EarningsEvent, FundamentalSnapshot

log = get_logger(__name__)

FUND_TTL = 86400
_PERIODS = {"Q1", "Q2", "Q3", "Q4", "FY"}


def _first(d: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _num(d: dict[str, Any], *keys: str) -> float | None:
    v = _first(d, *keys)
    return None if v is None else float(v)


def _date(v: Any) -> date | None:
    if not v:
        return None
    return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()


class _Snapshots(RootModel[list[FundamentalSnapshot]]):
    pass


class _Earnings(RootModel[list[EarningsEvent]]):
    pass


def merge_statements(
    income: list[dict[str, Any]],
    balance: list[dict[str, Any]],
    cashflow: list[dict[str, Any]],
    metrics: list[dict[str, Any]],
    ratios: list[dict[str, Any]],
) -> list[FundamentalSnapshot]:
    def index(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
        return {(str(r.get("date")), str(r.get("period"))): r for r in rows}

    bal, cf, km, rt = index(balance), index(cashflow), index(metrics), index(ratios)
    out: list[FundamentalSnapshot] = []
    for inc in income:
        key = (str(inc.get("date")), str(inc.get("period")))
        period_end = _date(inc.get("date"))
        filing = _date(_first(inc, "filingDate", "fillingDate", "acceptedDate"))
        period = str(inc.get("period") or "")
        if period_end is None or filing is None or period not in _PERIODS:
            log.info("fmp_row_dropped_not_point_in_time", key=key)
            continue
        b, c, m, r = bal.get(key, {}), cf.get(key, {}), km.get(key, {}), rt.get(key, {})
        out.append(
            FundamentalSnapshot(
                period_end=period_end,
                filing_date=filing,
                period_type=period,
                revenue=_num(inc, "revenue"),
                net_income=_num(inc, "netIncome"),
                eps_diluted=_num(inc, "epsDiluted", "epsdiluted"),
                free_cash_flow=_num(c, "freeCashFlow"),
                total_debt=_num(b, "totalDebt"),
                total_equity=_num(b, "totalStockholdersEquity", "totalEquity"),
                pe_ratio=_num(r, "priceToEarningsRatio", "priceEarningsRatio"),
                ev_to_ebitda=_num(m, "evToEBITDA", "enterpriseValueOverEBITDA"),
                dividend_yield=_num(r, "dividendYield"),
                market_cap=_num(m, "marketCap"),
                raw_metrics={
                    "operating_income": _num(inc, "operatingIncome"),
                    "ebitda": _num(inc, "ebitda"),
                    "cash_and_equivalents": _num(b, "cashAndCashEquivalents"),
                    "net_debt": _num(b, "netDebt"),
                },
            )
        )
    out.sort(key=lambda s: s.period_end, reverse=True)
    return out


class FMPProvider(BaseHTTPProvider, FundamentalsProvider):
    name = "fmp"
    base_url = "https://financialmodelingprep.com/stable"

    def __init__(
        self, api_key: str | None, redis: Redis, *, client: httpx.AsyncClient | None = None
    ) -> None:
        # Free tier ≈ 250 calls/day: small burst, slow refill.
        bucket = TokenBucket(redis, self.name, capacity=10, refill_per_sec=250 / 86400)
        super().__init__(api_key, redis, client=client, bucket=bucket)

    async def _list(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        payload = await self._get_json(path, params)
        if isinstance(payload, dict) and "Error Message" in payload:
            raise ProviderError(f"{self.name}: {payload['Error Message']}")
        if not isinstance(payload, list):
            raise ProviderError(f"{self.name}: unexpected payload for {path}")
        return payload

    async def get_financials(self, symbol: str, limit: int = 12) -> list[FundamentalSnapshot]:
        async def fetch() -> _Snapshots:
            p = {"symbol": symbol, "period": "quarter", "limit": limit}
            rows = merge_statements(
                await self._list("/income-statement", p),
                await self._list("/balance-sheet-statement", p),
                await self._list("/cash-flow-statement", p),
                await self._list("/key-metrics", p),
                await self._list("/ratios", p),
            )
            if not rows:
                raise ProviderError(f"{self.name}: no point-in-time fundamentals for {symbol}")
            return _Snapshots(rows)

        result = await self._cached(
            f"aq:fund:{self.name}:{symbol}", FUND_TTL, _Snapshots, fetch, mark_stale=lambda s: s
        )
        return result.root

    async def get_earnings_calendar(self, symbol: str) -> list[EarningsEvent]:
        async def fetch() -> _Earnings:
            rows = await self._list("/earnings", {"symbol": symbol})
            events = [
                EarningsEvent(
                    symbol=symbol,
                    date=d,
                    eps_estimated=_num(r, "epsEstimated"),
                    eps_actual=_num(r, "epsActual"),
                )
                for r in rows
                if (d := _date(r.get("date"))) is not None
            ]
            return _Earnings(sorted(events, key=lambda e: e.date))

        result = await self._cached(
            f"aq:earn:{self.name}:{symbol}", 21600, _Earnings, fetch, mark_stale=lambda e: e
        )
        return result.root

    async def next_earnings_date(self, symbol: str, as_of: date | None = None) -> date | None:
        today = as_of or datetime.now(UTC).date()
        upcoming = [e.date for e in await self.get_earnings_calendar(symbol) if e.date >= today]
        return min(upcoming) if upcoming else None
