"""Live out-of-sample track record (Phase 3). Aggregates only: no prediction rows leave
this endpoint, so it covers every graded prediction regardless of owner."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.db.repositories import evaluation as erepo
from app.db.session import get_db
from app.evaluation import performance as perf
from app.schemas.performance import (
    MetricSummary,
    ModelOption,
    PerformanceResponse,
    ReliabilityBinOut,
    SliceRow,
)

router = APIRouter(prefix="/performance", tags=["performance"])
DB = Annotated[AsyncSession, Depends(get_db)]


def _out(s: perf.Summary) -> MetricSummary:
    return MetricSummary(
        count=s.count,
        brier=s.brier,
        base_rate_brier=s.base_rate_brier,
        beats_base_rate=s.beats_base_rate,
        log_loss=s.log_loss,
        directional_accuracy=s.directional_accuracy,
        ece=s.ece,
    )


@router.get("", response_model=PerformanceResponse)
async def get_performance(
    user: CurrentUser,
    db: DB,
    domain: Annotated[str | None, Query(pattern="^(FOREX|STOCK|SPORTS)$")] = None,
    horizon: Annotated[str | None, Query(max_length=16)] = None,
    model_id: uuid.UUID | None = None,
    regime: Annotated[str | None, Query(max_length=32)] = None,
    since: datetime | None = None,
) -> PerformanceResponse:
    triples = await erepo.graded_predictions(
        db, domain=domain, horizon=horizon, model_id=model_id, since=since
    )
    models: dict[uuid.UUID, str] = {}
    rows: list[perf.GradedRow] = []
    for p, e, m in triples:
        label = f"{m.model_name} v{m.version}"
        models.setdefault(m.id, label)
        dm = (p.evidence_pack_json or {}).get("domain_metrics", {})
        row_regime = dm.get("volatility_regime")
        if regime and row_regime != regime:
            continue
        rows.append(
            perf.GradedRow(
                domain=p.domain,
                horizon=p.horizon,
                model_label=label,
                regime=str(row_regime) if row_regime else None,
                probabilities=p.probabilities_json,
                predicted_outcome=p.predicted_outcome,
                actual_outcome=e.actual_outcome,
                brier_score=e.brier_score,
                log_loss=e.log_loss,
                correct=e.is_directional_correct,
            )
        )
    return PerformanceResponse(
        overall=_out(perf.summarize(rows)),
        reliability=[
            ReliabilityBinOut(
                lower=b.lower,
                upper=b.upper,
                count=b.count,
                mean_confidence=b.mean_confidence,
                accuracy=b.accuracy,
            )
            for b in perf.reliability(rows)
        ],
        slices={
            dim: [SliceRow(key=k, summary=_out(s)) for k, s in vals]
            for dim, vals in perf.slices(rows).items()
        },
        models=[ModelOption(id=k, label=v) for k, v in models.items()],
        pending_grading=await erepo.count_pending(db, datetime.now(UTC)),
    )
