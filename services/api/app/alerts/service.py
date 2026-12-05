"""Alert evaluation, delivery fan-out and Telegram pairing (Phase 4). Run by the worker.

Redis keys (all prefixed `aq:alert:` unless noted):
- `cd:{item}:{rule}`        cooldown, SET NX with the user's cooldown as TTL
- `dd:{item}:{rule}:{key}`  once-only alerts (one per economic event)
- `px:{item}:{rule}`        last price seen, so a cross needs a move across the level
- `seen:{item}:{rule}`      newest forecast time already checked
- `aq:tg:offset`, `aq:tg:link:{token}`, `aq:tg:me`  Telegram polling and pairing

Budgets: Twelve Data's free plan is 8 req/min and 800/day, shared with the market sync
and interactive analyses, so the watched-instrument refresh makes at most one bar fetch
and one system forecast per run, with a daily cap on forecasts.
"""

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts import delivery as dlv
from app.alerts.rules import (
    EventFacts,
    FiredAlert,
    PredictionFacts,
    check_events,
    check_predictions,
    check_price,
)
from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.redis import publish_json
from app.db.models import Instrument, NotificationPreference, User, WatchlistItem
from app.db.repositories import market as mrepo
from app.db.repositories import watchlists as wrepo
from app.engines.forex.features import TF_DELTA
from app.schemas.alerts import (
    AlertRule,
    EventImminentRule,
    PredictionSignalRule,
    PriceCrossRule,
)
from app.services import data_sync as ds
from app.services import universe

log = get_logger(__name__)

_RULES = TypeAdapter(list[AlertRule])
K = "aq:alert:"
TG_LINK_TTL_MIN = 30
DEFAULT_HORIZON = {"FOREX": "4h", "STOCK": "1w"}
SYSTEM_FORECASTS_PER_DAY = 24
FIRST_LOOKBACK = timedelta(minutes=15)


def parse_rules(raw: dict[str, Any] | None) -> list[AlertRule]:
    try:
        return _RULES.validate_python((raw or {}).get("rules", []))
    except ValidationError:
        log.warning("alert_rules_invalid")
        return []


def _jsonable(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = json.loads(json.dumps(d, default=str))
    return out


# ------------------------------------------------------------------ snapshots
# Plain values taken before any I/O. A failed rule rolls the session back, which expires
# every loaded ORM object; reading one afterwards would trigger a lazy load and fail.
@dataclass(frozen=True)
class Recipient:
    user_id: uuid.UUID
    email: str
    in_app: bool
    email_on: bool
    telegram_chat: str | None  # set only when Telegram is enabled and linked
    cooldown_minutes: int

    @classmethod
    def of(cls, user: User, p: NotificationPreference) -> "Recipient":
        return cls(
            user_id=user.id,
            email=user.email,
            in_app=p.in_app_enabled,
            email_on=p.email_enabled,
            telegram_chat=p.telegram_chat_id if p.telegram_enabled else None,
            cooldown_minutes=p.cooldown_minutes,
        )


@dataclass(frozen=True)
class Target:
    item_id: uuid.UUID
    owner_id: uuid.UUID
    instrument_id: uuid.UUID
    symbol: str
    domain: str
    currencies: tuple[str, ...]
    rules: tuple[AlertRule, ...]

    @classmethod
    def of(cls, item: WatchlistItem, owner_id: uuid.UUID, inst: Instrument) -> "Target":
        md = inst.metadata_json or {}
        ccys = (
            (str(md.get("base_ccy", inst.symbol[:3])), str(md.get("quote_ccy", inst.symbol[-3:])))
            if inst.domain == "FOREX"
            else ()
        )
        return cls(
            item.id,
            owner_id,
            inst.id,
            inst.symbol,
            inst.domain,
            ccys,
            tuple(parse_rules(item.alert_rules_json)),
        )


# ------------------------------------------------------------------ delivery fan-out
async def deliver(
    session: AsyncSession,
    redis: Redis,
    to: Recipient,
    alert: FiredAlert,
    symbol: str | None,
) -> list[str]:
    """Send one alert on every enabled channel. Returns the channels that delivered."""
    link = f"/history?prediction={alert.prediction_id}" if alert.prediction_id else "/watchlists"
    msg = dlv.Message(alert.title, alert.body, link)
    payload = _jsonable(
        {"body": alert.body, "kind": alert.kind, "symbol": symbol, "link": link, **alert.payload}
    )
    pid = alert.prediction_id if isinstance(alert.prediction_id, uuid.UUID) else None
    sent: list[str] = []
    if to.in_app:
        row = await wrepo.add_alert(
            session,
            user_id=to.user_id,
            channel=wrepo.IN_APP,
            title=alert.title,
            payload=payload,
            prediction_id=pid,
        )
        row_id = str(row.id)
        await session.commit()
        await publish_json(
            redis, dlv.in_app_channel(to.user_id), {"id": row_id, "title": alert.title, **payload}
        )
        sent.append(wrepo.IN_APP)
    if to.email_on:
        ok, _ = await dlv.send_email(to.email, msg)
        if ok:
            sent.append("EMAIL")
    if to.telegram_chat:
        ok, _ = await dlv.send_telegram(to.telegram_chat, msg)
        if ok:
            sent.append("TELEGRAM")
    for ch in sent:
        if ch != wrepo.IN_APP:  # outbound channels are logged for the audit trail only
            await wrepo.add_alert(
                session,
                user_id=to.user_id,
                channel=ch,
                title=alert.title,
                payload=payload,
                prediction_id=pid,
            )
    await session.commit()
    return sent


async def _may_fire(
    redis: Redis, item_id: uuid.UUID, rule_id: str, alert: FiredAlert, cooldown_min: int
) -> bool:
    if alert.dedupe_key:
        return bool(
            await redis.set(
                f"{K}dd:{item_id}:{rule_id}:{alert.dedupe_key}", "1", nx=True, ex=4 * 86400
            )
        )
    return bool(
        await redis.set(f"{K}cd:{item_id}:{rule_id}", "1", nx=True, ex=max(cooldown_min, 1) * 60)
    )


# ------------------------------------------------------------------ evaluation
async def _price_alert(
    redis: Redis, t: Target, rule: PriceCrossRule, cur: float | None
) -> FiredAlert | None:
    key = f"{K}px:{t.item_id}:{rule.id}"
    prev_raw = await redis.get(key)
    if cur is not None:
        await redis.set(key, repr(cur), ex=7 * 86400)
    prev = float(prev_raw) if prev_raw is not None else None
    return check_price(rule, t.symbol, prev, cur)


async def _prediction_alert(
    session: AsyncSession, redis: Redis, t: Target, rule: PredictionSignalRule, now: datetime
) -> FiredAlert | None:
    key = f"{K}seen:{t.item_id}:{rule.id}"
    raw = await redis.get(key)
    since = datetime.fromisoformat(raw) if raw else now - FIRST_LOOKBACK
    preds = await wrepo.predictions_since(session, t.instrument_id, t.owner_id, since)
    facts = [
        PredictionFacts(
            p.id,
            p.horizon,
            p.predicted_outcome,
            p.probabilities_json,
            p.model_confidence_label,
            p.abstained,
            p.created_at,
        )
        for p in preds
    ]
    newest = max((f.created_at for f in facts), default=since)
    await redis.set(key, newest.isoformat(), ex=30 * 86400)
    return check_predictions(rule, t.symbol, facts)


async def _event_alerts(
    session: AsyncSession, t: Target, rule: EventImminentRule, now: datetime
) -> list[FiredAlert]:
    if not t.currencies:
        return []
    rows = await mrepo.economic_events_between(
        session, t.currencies, now, now + timedelta(hours=rule.within_hours)
    )
    facts = [
        EventFacts(e.id, e.currency, e.event_name, e.impact_level, e.scheduled_at) for e in rows
    ]
    return check_events(rule, t.symbol, facts, now)


async def evaluate_alerts(
    session: AsyncSession, redis: Redis, now: datetime | None = None
) -> dict[str, int]:
    now = now or datetime.now(UTC)
    fired = delivered = 0
    targets = [Target.of(i, uid, inst) for i, uid, inst in await wrepo.items_with_rules(session)]
    recipients: dict[uuid.UUID, Recipient] = {}
    for uid in {t.owner_id for t in targets}:
        user = await session.get(User, uid)
        if user is not None:
            recipients[uid] = Recipient.of(user, await wrepo.get_prefs(session, uid))
    await session.commit()  # get_prefs may have created default rows
    prices: dict[uuid.UUID, float | None] = {}
    for t in targets:
        to = recipients.get(t.owner_id)
        if to is None:
            continue
        for rule in t.rules:
            if not rule.enabled:
                continue
            alerts: list[FiredAlert] = []
            try:
                if isinstance(rule, PriceCrossRule):
                    if t.instrument_id not in prices:
                        lp = await wrepo.latest_price(session, t.instrument_id)
                        prices[t.instrument_id] = lp[0] if lp else None
                    a = await _price_alert(redis, t, rule, prices[t.instrument_id])
                    alerts = [a] if a else []
                elif isinstance(rule, PredictionSignalRule):
                    a = await _prediction_alert(session, redis, t, rule, now)
                    alerts = [a] if a else []
                else:
                    alerts = await _event_alerts(session, t, rule, now)
            except Exception as exc:  # one broken rule must not stop the others
                log.warning("alert_rule_failed", item=str(t.item_id), error=str(exc))
                await session.rollback()
                continue
            for a in alerts:
                if not await _may_fire(redis, t.item_id, rule.id, a, to.cooldown_minutes):
                    continue
                fired += 1
                try:
                    if await deliver(session, redis, to, a, t.symbol):
                        delivered += 1
                except Exception as exc:
                    log.warning("alert_delivery_failed", item=str(t.item_id), error=str(exc))
                    await session.rollback()
    return {"fired": fired, "delivered": delivered}


# ------------------------------------------------------------------ keeping watched items fresh
def forecast_is_stale(last: datetime | None, domain: str, horizon: str, now: datetime) -> bool:
    if last is None:
        return True
    step = TF_DELTA[horizon].to_pytimedelta() if domain == "FOREX" else timedelta(days=1)
    return now - last >= max(step, timedelta(hours=1))


async def refresh_watched(
    session: AsyncSession, redis: Redis, now: datetime | None = None
) -> dict[str, int]:
    """One bar refresh for a watched instrument outside the core lists (round robin), and at
    most one new system forecast for an item with a forecast rule whose forecast is stale."""
    from app.services.analysis import analyze_forex, analyze_stock

    now = now or datetime.now(UTC)
    out = {"bars": 0, "forecasts": 0}
    core = {"FOREX": set(universe.CORE_FX), "STOCK": set(universe.CORE_STOCKS)}
    extra = [
        i
        for i in await wrepo.watched_instruments(session)
        if i.domain in core and i.symbol not in core[i.domain]
    ]
    if extra:
        slot = int(now.timestamp() // 1800)
        inst = extra[slot % len(extra)]
        b = await ds.fetch_bars(session, inst, "1h" if inst.domain == "FOREX" else "1d", limit=300)
        out["bars"] = int(b.source == "twelvedata")

    day_key = f"{K}forecasts:{now:%Y%m%d}"
    if int(await redis.get(day_key) or 0) >= SYSTEM_FORECASTS_PER_DAY:
        return out
    wanted: dict[tuple[uuid.UUID, str], Instrument] = {}
    for item, _uid, inst in await wrepo.items_with_rules(session):
        for rule in parse_rules(item.alert_rules_json):
            if isinstance(rule, PredictionSignalRule) and rule.enabled and inst.domain in core:
                wanted[(inst.id, rule.horizon or DEFAULT_HORIZON[inst.domain])] = inst
    for (inst_id, horizon), inst in sorted(wanted.items(), key=lambda kv: kv[1].symbol):
        last = await wrepo.latest_system_forecast(session, inst_id, horizon)
        if not forecast_is_stale(last, inst.domain, horizon, now):
            continue
        try:
            if inst.domain == "FOREX":
                await analyze_forex(session, inst.symbol, horizon, None)
            else:
                await analyze_stock(session, inst.symbol, horizon, None)
        except Exception as exc:
            log.warning("watched_forecast_failed", symbol=inst.symbol, error=str(exc))
            await session.rollback()
        pipe = redis.pipeline()
        pipe.incr(day_key)
        pipe.expire(day_key, 2 * 86400)
        await pipe.execute()
        out["forecasts"] = 1
        break  # one per run
    return out


# ------------------------------------------------------------------ Telegram pairing
async def telegram_bot_username(redis: Redis) -> str | None:
    cached = await redis.get("aq:tg:me")
    if cached:
        return str(cached)
    try:
        me = await dlv.telegram_call("getMe")
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("telegram_getme_failed", error=str(exc))
        return None
    name = str(me.get("username") or "")
    if name:
        await redis.set("aq:tg:me", name, ex=86400)
    return name or None


async def create_link(
    session: AsyncSession, redis: Redis, user_id: uuid.UUID
) -> tuple[str, int] | None:
    """A t.me deep link that pairs this user's Telegram chat when they press Start."""
    bot = await telegram_bot_username(redis)
    if not bot:
        return None
    prefs = await wrepo.get_prefs(session, user_id)
    token = dlv.new_link_token()
    prefs.telegram_link_token = token
    await session.commit()
    await redis.set(f"aq:tg:link:{token}", str(user_id), ex=TG_LINK_TTL_MIN * 60)
    return f"https://t.me/{bot}?start={token}", TG_LINK_TTL_MIN


async def poll_telegram(session: AsyncSession, redis: Redis) -> dict[str, int]:
    """Handle `/start <token>` messages via getUpdates (works without a public webhook)."""
    if get_settings().telegram_bot_token is None:
        return {"updates": 0, "linked": 0}
    offset = int(await redis.get("aq:tg:offset") or 0)
    try:
        updates: Sequence[dict[str, Any]] = await dlv.telegram_call(
            "getUpdates", {"offset": offset, "timeout": 0, "allowed_updates": ["message"]}
        )
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("telegram_poll_failed", error=str(exc))
        return {"updates": 0, "linked": 0}
    linked = 0
    for u in updates:
        await redis.set("aq:tg:offset", int(u["update_id"]) + 1)
        parsed = dlv.parse_start_token(u)
        if parsed is None:
            continue
        chat_id, token = parsed
        prefs = await wrepo.prefs_by_link_token(session, token)
        if prefs is None or not await redis.get(f"aq:tg:link:{token}"):
            reply = "This link has expired. Open Settings in KOLIBRATOR and connect Telegram again."
        else:
            prefs.telegram_chat_id = chat_id
            prefs.telegram_link_token = None
            prefs.telegram_enabled = True
            await session.commit()
            await redis.delete(f"aq:tg:link:{token}")
            linked += 1
            reply = "Connected. KOLIBRATOR alerts will arrive here."
        await dlv.send_telegram(chat_id, dlv.Message("KOLIBRATOR", reply))
    return {"updates": len(updates), "linked": linked}
