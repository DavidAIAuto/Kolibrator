from fastapi import APIRouter

from app.api.v1 import (
    ai,
    alerts,
    auth,
    engines,
    live,
    paper,
    performance,
    predictions,
    settings,
    system,
    watchlists,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(system.router)
api_router.include_router(engines.router)
api_router.include_router(predictions.router)
api_router.include_router(performance.router)
api_router.include_router(ai.router)
api_router.include_router(watchlists.router)
api_router.include_router(alerts.router)
api_router.include_router(settings.router)
api_router.include_router(paper.router)
api_router.include_router(live.router)
