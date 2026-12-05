"""In-app alert feed (Phase 4): list, mark read, and a live SSE stream per user."""

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.delivery import in_app_channel
from app.api.deps import CurrentUser
from app.core.exceptions import NotFoundError, RateLimitedError
from app.core.logging import get_logger
from app.core.redis import get_redis
from app.db.models import AlertLog
from app.db.repositories import watchlists as wrepo
from app.db.session import get_db
from app.schemas.alerts import AlertFeed, AlertOut

router = APIRouter(prefix="/alerts", tags=["alerts"])
DB = Annotated[AsyncSession, Depends(get_db)]
log = get_logger(__name__)

HEARTBEAT_S = 25.0
MAX_STREAMS_PER_USER = 5  # a few tabs; each stream holds a Redis connection


def to_out(a: AlertLog) -> AlertOut:
    p: dict[str, Any] = a.payload_json or {}
    return AlertOut(
        id=a.id,
        title=a.title,
        body=str(p.get("body", "")),
        kind=str(p.get("kind", "")),
        prediction_id=a.prediction_id,
        instrument_symbol=p.get("symbol"),
        delivered_at=a.delivered_at,
        read_at=a.read_at,
    )


@router.get("", response_model=AlertFeed)
async def list_alerts(
    user: CurrentUser,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    before: datetime | None = None,
) -> AlertFeed:
    rows = await wrepo.list_alerts(db, user.id, limit, before)
    return AlertFeed(items=[to_out(a) for a in rows], unread=await wrepo.unread_count(db, user.id))


@router.post("/{alert_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(alert_id: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    if not await wrepo.mark_read(db, user.id, alert_id, datetime.now(UTC)):
        raise NotFoundError("Alert not found or already read")
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def mark_all_read(user: CurrentUser, db: DB) -> Response:
    await wrepo.mark_read(db, user.id, None, datetime.now(UTC))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream_alerts(request: Request, user: CurrentUser) -> StreamingResponse:
    """New alerts as they are delivered (`event: alert`), plus heartbeats. Authenticated
    once at connect; the client reconnects when the stream ends."""
    channel = in_app_channel(user.id)
    slots = f"aq:sse:{user.id}"
    r = get_redis()
    try:
        n = int(await r.incr(slots))
        await r.expire(slots, 3600)
    except Exception:  # Redis down: the stream could not work anyway
        raise RateLimitedError("Live alerts are unavailable right now") from None
    if n > MAX_STREAMS_PER_USER:
        await r.decr(slots)
        raise RateLimitedError("Too many open alert connections. Close some tabs.")

    async def events() -> AsyncIterator[str]:
        pubsub = r.pubsub()
        await pubsub.subscribe(channel)
        try:
            yield "event: ready\ndata: {}\n\n"
            while not await request.is_disconnected():
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=HEARTBEAT_S)
                if msg is None:
                    yield ": keep-alive\n\n"
                    continue
                data = msg.get("data")
                try:
                    json.loads(data)
                except (TypeError, ValueError):
                    continue
                yield f"event: alert\ndata: {data}\n\n"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # Redis down: end the stream, the client reconnects
            log.warning("alert_stream_failed", error=type(exc).__name__)
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()  # type: ignore[no-untyped-call]
            with contextlib.suppress(Exception):
                await r.decr(slots)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
