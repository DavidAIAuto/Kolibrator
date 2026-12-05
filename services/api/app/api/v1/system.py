from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel
from redis.exceptions import RedisError

from app.api.deps import CurrentUser
from app.core.config import get_settings
from app.core.redis import get_redis
from app.providers.base import freshness_from_age
from app.providers.registry import provider_catalogue
from app.schemas.prediction import FreshnessStatus

router = APIRouter(prefix="/system", tags=["system"])


class ProviderStatus(BaseModel):
    name: str
    label: str
    category: str
    implemented: bool
    configured: bool
    circuit_open: bool | None  # None = Redis unreachable, state unknown
    last_success_at: datetime | None
    freshness: FreshnessStatus


@router.get("/providers", response_model=list[ProviderStatus])
async def provider_status(_: CurrentUser) -> list[ProviderStatus]:
    redis = get_redis()
    out: list[ProviderStatus] = []
    # Only sources actually in use: which integrations are unconfigured is operator
    # information, not something every signed-in user needs to see.
    for p in (p for p in provider_catalogue(get_settings()) if p.implemented and p.configured):
        circuit_open: bool | None
        last_ok: datetime | None = None
        try:
            circuit_open = bool(await redis.exists(f"aq:cb:{p.name}:open"))
            raw = await redis.get(f"aq:prov:{p.name}:last_ok")
            last_ok = datetime.fromisoformat(raw) if raw else None
        except RedisError:
            circuit_open = None
        if not (p.implemented and p.configured) or circuit_open:
            freshness = FreshnessStatus.UNAVAILABLE
        else:
            freshness = freshness_from_age(last_ok)
        out.append(
            ProviderStatus(
                name=p.name,
                label=p.label,
                category=p.category,
                implemented=p.implemented,
                configured=p.configured,
                circuit_open=circuit_open,
                last_success_at=last_ok,
                freshness=freshness,
            )
        )
    return out
