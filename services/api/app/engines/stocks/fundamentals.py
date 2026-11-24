"""Fundamental & valuation track (§7.3).

ANTI-LEAKAGE INVARIANT: only statements with `filing_date <= as_of` are visible. Both the
SQL query builder and the in-memory filter enforce it; `period_end` is never the cut-off.
"""

import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Select, select

from app.db.models import StockFundamental
from app.schemas.market import FundamentalSnapshot

QUARTERS = ("Q1", "Q2", "Q3", "Q4")
MIN_PEERS = 5


def point_in_time_query(instrument_id: uuid.UUID, as_of: date) -> Select[Any]:
    return (
        select(StockFundamental)
        .where(StockFundamental.instrument_id == instrument_id)
        .where(StockFundamental.filing_date <= as_of)
        .order_by(StockFundamental.period_end.desc())
    )


def point_in_time(snaps: Sequence[FundamentalSnapshot], as_of: date) -> list[FundamentalSnapshot]:
    return sorted(
        (s for s in snaps if s.filing_date <= as_of), key=lambda s: s.period_end, reverse=True
    )


@dataclass(frozen=True)
class FundamentalMetrics:
    revenue_yoy: float | None
    eps_yoy: float | None
    operating_margin: float | None
    fcf_yield: float | None
    net_debt_to_ebitda: float | None
    debt_to_equity: float | None
    trailing_pe: float | None
    dividend_yield: float | None
    latest_period_end: date | None
    latest_filing_date: date | None
    quarters_used: int

    def as_dict(self) -> dict[str, object]:
        d = asdict(self)
        for k in ("latest_period_end", "latest_filing_date"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


def _year_ago(qs: list[FundamentalSnapshot], s: FundamentalSnapshot) -> FundamentalSnapshot | None:
    for q in qs:
        if q.period_type == s.period_type and timedelta(
            days=330
        ) <= s.period_end - q.period_end <= timedelta(days=400):
            return q
    return None


def _growth(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or prev <= 0:
        return None
    return cur / prev - 1.0


def _ttm(qs: list[FundamentalSnapshot], attr: str, raw: bool = False) -> float | None:
    last4 = qs[:4]
    if len(last4) < 4 or (last4[0].period_end - last4[3].period_end).days > 300:
        return None  # need four consecutive quarters
    vals: list[Any] = [(q.raw_metrics.get(attr) if raw else getattr(q, attr)) for q in last4]
    if any(v is None for v in vals):
        return None
    return sum(float(v) for v in vals)


def compute_metrics(pit: Sequence[FundamentalSnapshot], price: float | None) -> FundamentalMetrics:
    qs = [s for s in pit if s.period_type in QUARTERS]
    if not qs:
        return FundamentalMetrics(None, None, None, None, None, None, None, None, None, None, 0)
    latest = qs[0]
    prior = _year_ago(qs, latest)
    rev_ttm = _ttm(qs, "revenue")
    eps_ttm = _ttm(qs, "eps_diluted")
    fcf_ttm = _ttm(qs, "free_cash_flow")
    ebitda_ttm = _ttm(qs, "ebitda", raw=True)
    op_ttm = _ttm(qs, "operating_income", raw=True)
    net_debt = latest.raw_metrics.get("net_debt")
    if net_debt is None and latest.total_debt is not None:
        cash = latest.raw_metrics.get("cash_and_equivalents")
        net_debt = latest.total_debt - float(cash) if cash is not None else None
    return FundamentalMetrics(
        revenue_yoy=_growth(latest.revenue, prior.revenue if prior else None),
        eps_yoy=_growth(latest.eps_diluted, prior.eps_diluted if prior else None),
        operating_margin=op_ttm / rev_ttm if op_ttm is not None and rev_ttm else None,
        fcf_yield=fcf_ttm / latest.market_cap
        if fcf_ttm is not None and latest.market_cap
        else None,
        net_debt_to_ebitda=(
            float(net_debt) / ebitda_ttm
            if net_debt is not None and ebitda_ttm and ebitda_ttm > 0
            else None
        ),
        debt_to_equity=(
            latest.total_debt / latest.total_equity
            if latest.total_debt is not None and latest.total_equity and latest.total_equity > 0
            else None
        ),
        trailing_pe=price / eps_ttm if price and eps_ttm is not None and eps_ttm > 0 else None,
        dividend_yield=latest.dividend_yield,
        latest_period_end=latest.period_end,
        latest_filing_date=latest.filing_date,
        quarters_used=len(qs),
    )


# (metric, higher_is_better)
PILLARS: dict[str, list[tuple[str, bool]]] = {
    "valuation": [("trailing_pe", False), ("fcf_yield", True)],
    "growth": [("revenue_yoy", True), ("eps_yoy", True)],
    "profitability": [("operating_margin", True), ("fcf_yield", True)],
    "balance_sheet": [("net_debt_to_ebitda", False), ("debt_to_equity", False)],
}


def _pct_rank(value: float, peers: list[float], higher_is_better: bool) -> float:
    below = sum(1 for p in peers if p < value) + 0.5 * sum(1 for p in peers if p == value)
    r = below / len(peers)
    return r if higher_is_better else 1.0 - r


def pillar_scores(
    m: FundamentalMetrics, peers: Sequence[FundamentalMetrics]
) -> dict[str, float | None]:
    """Each pillar = mean peer-percentile (0-100) of its available metrics. A metric needs
    ≥ MIN_PEERS peer observations; otherwise it is unscored (never guessed)."""
    out: dict[str, float | None] = {}
    for pillar, metrics in PILLARS.items():
        ranks: list[float] = []
        for name, hib in metrics:
            v = getattr(m, name)
            pv = [getattr(p, name) for p in peers if getattr(p, name) is not None]
            if v is not None and len(pv) >= MIN_PEERS:
                ranks.append(_pct_rank(v, pv, hib))
        out[pillar] = round(100 * sum(ranks) / len(ranks), 1) if ranks else None
    return out


def composite_score(pillars: dict[str, float | None]) -> float | None:
    vals = [v for v in pillars.values() if v is not None]
    return round(sum(vals) / len(vals), 1) if len(vals) >= 2 else None
