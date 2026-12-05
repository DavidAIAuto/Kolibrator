import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.redis import close_redis
from app.db.session import engine

settings = get_settings()
configure_logging()
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    worker = None
    task: asyncio.Task[None] | None = None
    if settings.run_worker_in_api:
        from arq.worker import create_worker

        from app.workers.settings import WorkerSettings

        # Signals stay with uvicorn; the worker is closed below on shutdown.
        worker = create_worker(WorkerSettings, handle_signals=False)  # type: ignore[arg-type]
        task = asyncio.create_task(worker.async_run())
        log.info("worker_started_in_api")
    try:
        yield
    finally:
        if worker is not None and task is not None:
            await worker.close()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await close_redis()
        await engine.dispose()


app = FastAPI(
    title="KOLIBRATOR API",
    version="0.1.0",
    lifespan=lifespan,
    # Interactive docs only where developers need them; the schema is still generated for
    # `make types` via app.openapi().
    docs_url="/docs" if settings.environment in ("development", "test") else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.environment in ("development", "test") else None,
)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-site",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@app.middleware("http")
async def security_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    try:
        response = await call_next(request)
    except Exception:
        # Unexpected errors become a generic JSON 500 here, inside the CORS middleware, so
        # browsers see a real error instead of a CORS failure ("cannot reach the API").
        # Details go to the log only, never to the client.
        log.exception("unhandled_error", path=request.url.path, method=request.method)
        response = JSONResponse(
            status_code=500,
            content={
                "detail": "Something went wrong on our side. Please try again.",
                "code": "internal_error",
            },
        )
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    if settings.environment in ("staging", "production"):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
register_exception_handlers(app)
app.include_router(api_router)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
