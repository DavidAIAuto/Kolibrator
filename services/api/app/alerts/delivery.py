"""Alert channels (Phase 4): in-app feed, email (Resend), Telegram.

Each channel fails independently: an email outage never blocks the Telegram message or
the in-app feed. Payload builders are pure so they can be unit-tested.
"""

import html
import json
import secrets
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger(__name__)

RESEND_URL = "https://api.resend.com/emails"
TELEGRAM_API = "https://api.telegram.org"
HTTP_TIMEOUT = httpx.Timeout(10.0)


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    link_path: str | None = None  # e.g. /history?prediction=<id>


def in_app_channel(user_id: object) -> str:
    return f"aq:alerts:{user_id}"


def email_payload(sender: str, to: str, m: Message, app_url: str | None) -> dict[str, Any]:
    link = f"{app_url.rstrip('/')}{m.link_path}" if app_url and m.link_path else None
    text = m.body + (f"\n\nOpen in KOLIBRATOR: {link}" if link else "")
    text += "\n\nYou can change or turn off these alerts in Settings."
    body_html = f"<p>{html.escape(m.body)}</p>"
    if link:
        body_html += f'<p><a href="{html.escape(link, quote=True)}">Open in KOLIBRATOR</a></p>'
    body_html += '<p style="color:#888">You can change or turn off these alerts in Settings.</p>'
    return {
        "from": sender,
        "to": [to],
        "subject": m.title,
        "text": text,
        "html": body_html,
    }


def telegram_payload(chat_id: str, m: Message, app_url: str | None) -> dict[str, Any]:
    text = f"<b>{html.escape(m.title)}</b>\n{html.escape(m.body)}"
    if app_url and m.link_path:
        text += f'\n<a href="{html.escape(app_url.rstrip("/") + m.link_path, quote=True)}">Open</a>'
    return {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }


async def send_email(to: str, m: Message) -> tuple[bool, str | None]:
    s = get_settings()
    if s.resend_api_key is None:
        return False, "Email is not configured on the server"
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
            r = await c.post(
                RESEND_URL,
                headers={"Authorization": f"Bearer {s.resend_api_key.get_secret_value()}"},
                json=email_payload(s.email_from, to, m, s.app_url),
            )
        if r.status_code >= 400:
            detail = _error_detail(r)
            log.warning("email_failed", status=r.status_code, detail=detail)
            return False, detail
        return True, None
    except httpx.HTTPError as exc:
        log.warning("email_failed", error=type(exc).__name__)
        return False, "Could not reach the email provider"


def _error_detail(r: httpx.Response) -> str:
    try:
        body = r.json()
    except (json.JSONDecodeError, ValueError):
        return f"HTTP {r.status_code}"
    if isinstance(body, dict):
        return str(body.get("message") or body.get("description") or f"HTTP {r.status_code}")
    return f"HTTP {r.status_code}"


async def telegram_call(method: str, payload: dict[str, Any] | None = None) -> Any:
    """Call a Bot API method; returns `result` or raises httpx.HTTPError / ValueError.
    The token is part of the URL, so it is never logged."""
    s = get_settings()
    if s.telegram_bot_token is None:
        raise ValueError("Telegram is not configured on the server")
    url = f"{TELEGRAM_API}/bot{s.telegram_bot_token.get_secret_value()}/{method}"
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
        r = await c.post(url, json=payload or {})
    body = r.json()
    if not body.get("ok"):
        raise ValueError(str(body.get("description") or f"HTTP {r.status_code}"))
    return body.get("result")


async def send_telegram(chat_id: str, m: Message) -> tuple[bool, str | None]:
    try:
        await telegram_call("sendMessage", telegram_payload(chat_id, m, get_settings().app_url))
        return True, None
    except (httpx.HTTPError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) else "Could not reach Telegram"
        log.warning("telegram_failed", detail=detail)
        return False, detail


# ------------------------------------------------------------------ Telegram pairing
def new_link_token() -> str:
    return secrets.token_urlsafe(24)  # 32 chars, fits telegram_link_token (64) and /start


def parse_start_token(update: dict[str, Any]) -> tuple[str, str] | None:
    """(chat_id, token) from a `/start <token>` message, else None."""
    msg = update.get("message") or {}
    text = str(msg.get("text") or "").strip()
    chat = msg.get("chat") or {}
    if not text.startswith("/start") or "id" not in chat:
        return None
    parts = text.split(maxsplit=1)
    if len(parts) != 2 or not parts[1].strip():
        return None
    return str(chat["id"]), parts[1].strip()
