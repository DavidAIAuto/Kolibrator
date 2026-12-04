from fastapi import APIRouter

from app.api.v1 import ai, auth, engines, performance, predictions, system

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(system.router)
api_router.include_router(engines.router)
api_router.include_router(predictions.router)
api_router.include_router(performance.router)
api_router.include_router(ai.router)
