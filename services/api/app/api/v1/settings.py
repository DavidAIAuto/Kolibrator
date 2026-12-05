"""Account and notification settings, Telegram pairing and channel tests (Phase 4)."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts import delivery as dlv
from app.alerts import service as alerts
from app.alerts.rules import FiredAlert
from app.api.deps import CurrentUser
from app.core import ratelimit
from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.redis import get_redis
from app.db.models import NotificationPreference, User
from app.db.repositories import watchlists as wrepo
from app.db.session import get_db
from app.schemas.alerts import ChannelTestResult, SettingsOut, SettingsUpdate, TelegramLink

router = APIRouter(prefix="/settings", tags=["settings"])
DB = Annotated[AsyncSession, Depends(get_db)]

TESTS_PER_HOUR = (6, 3600)
LINKS_PER_HOUR = (10, 3600)


def _out(user: User, p: NotificationPreference) -> SettingsOut:
    s = get_settings()
    return SettingsOut(
        email=user.email,
        timezone=user.timezone,
        in_app_enabled=p.in_app_enabled,
        email_enabled=p.email_enabled,
        telegram_enabled=p.telegram_enabled,
        telegram_linked=p.telegram_chat_id is not None,
        cooldown_minutes=p.cooldown_minutes,
        email_available=s.resend_api_key is not None,
        telegram_available=s.telegram_bot_token is not None,
    )


@router.get("", response_model=SettingsOut)
async def get_settings_(user: CurrentUser, db: DB) -> SettingsOut:
    p = await wrepo.get_prefs(db, user.id)
    await db.commit()
    return _out(user, p)


@router.put("", response_model=SettingsOut)
async def update_settings(body: SettingsUpdate, user: CurrentUser, db: DB) -> SettingsOut:
    p = await wrepo.get_prefs(db, user.id)
    s = get_settings()
    if body.email_enabled and s.resend_api_key is None:
        raise AppError("Email alerts are not available on this server")
    if body.telegram_enabled and p.telegram_chat_id is None:
        raise AppError("Connect Telegram first")
    if body.timezone is not None:
        u = await db.get(User, user.id)
        if u is not None:
            u.timezone = body.timezone
            user = u
    for field in ("in_app_enabled", "email_enabled", "telegram_enabled", "cooldown_minutes"):
        v = getattr(body, field)
        if v is not None:
            setattr(p, field, v)
    await db.commit()
    return _out(user, p)


@router.post("/telegram/link", response_model=TelegramLink)
async def telegram_link(user: CurrentUser, db: DB) -> TelegramLink:
    if get_settings().telegram_bot_token is None:
        raise AppError("Telegram is not available on this server")
    await ratelimit.hit(f"aq:tglink:{user.id}", LINKS_PER_HOUR, what="link requests")
    made = await alerts.create_link(db, get_redis(), user.id)
    if made is None:
        raise AppError("Could not reach Telegram. Try again in a minute.")
    url, ttl = made
    return TelegramLink(url=url, expires_in_minutes=ttl)


@router.delete("/telegram", status_code=status.HTTP_204_NO_CONTENT)
async def telegram_unlink(user: CurrentUser, db: DB) -> Response:
    p = await wrepo.get_prefs(db, user.id)
    p.telegram_chat_id = None
    p.telegram_link_token = None
    p.telegram_enabled = False
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/test/{channel}", response_model=ChannelTestResult)
async def test_channel(
    channel: Literal["in_app", "email", "telegram"], user: CurrentUser, db: DB
) -> ChannelTestResult:
    await ratelimit.hit(f"aq:alerttest:{user.id}", TESTS_PER_HOUR, what="test messages")
    msg = dlv.Message(
        "KOLIBRATOR test alert",
        "This is a test. Your alerts will arrive like this.",
        "/settings",
    )
    if channel == "email":
        ok, detail = await dlv.send_email(user.email, msg)
        return ChannelTestResult(channel=channel, delivered=ok, detail=detail)
    if channel == "telegram":
        p = await wrepo.get_prefs(db, user.id)
        if p.telegram_chat_id is None:
            return ChannelTestResult(channel=channel, delivered=False, detail="Not connected")
        ok, detail = await dlv.send_telegram(p.telegram_chat_id, msg)
        return ChannelTestResult(channel=channel, delivered=ok, detail=detail)
    to = alerts.Recipient(user.id, user.email, True, False, None, 0)
    sent = await alerts.deliver(db, get_redis(), to, FiredAlert("TEST", msg.title, msg.body), None)
    return ChannelTestResult(channel=channel, delivered=bool(sent))
