"""Public live goals board: no sign-in, rate-limited per visitor, cached for 30 s."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
from app.core.redis import get_redis
from app.db.session import get_db
from app.schemas.live import LiveBoardOut
from app.services import live

router = APIRouter(prefix="/live", tags=["live"])
DB = Annotated[AsyncSession, Depends(get_db)]

# The page refreshes every 30 s; this leaves room for several open tabs per visitor.
BOARD_PER_IP = (30, 60)


@router.get("/football", response_model=LiveBoardOut)
async def football_board(request: Request, db: DB) -> LiveBoardOut:
    ip = request.client.host if request.client else "unknown"
    await ratelimit.hit(f"aq:live:{ip}", BOARD_PER_IP, what="refreshes")
    return await live.cached_board(db, get_redis())
