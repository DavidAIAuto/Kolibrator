"""JWT auth. Access token returned in JSON (kept in memory by the SPA); refresh token
lives in an httpOnly cookie scoped to /api/v1/auth so JavaScript never sees it."""

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Cookie, Request, Response, status
from redis.exceptions import RedisError

from app.api.deps import CurrentUser, UserRepoDep
from app.core import ratelimit
from app.core.config import get_settings
from app.core.exceptions import AuthError
from app.core.logging import get_logger
from app.core.redis import get_redis
from app.core.security import (
    create_token,
    decode_token,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.db.models import User
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserPublic

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "aq_refresh"
_COOKIE_PATH = "/api/v1/auth"

log = get_logger(__name__)

# Brute-force limits (fixed windows, see app/core/ratelimit.py).
LOGIN_PER_ACCOUNT = (10, 15 * 60)  # failed attempts per email+IP per 15 min
LOGIN_PER_IP = (50, 15 * 60)
# Failed attempts on one account from any number of IPs (stops distributed guessing).
LOGIN_PER_EMAIL = (30, 15 * 60)
REGISTER_PER_IP = (10, 3600)


def _client_ip(request: Request) -> str:
    # Deliberately not X-Forwarded-For: it is client-controlled unless a trusted proxy
    # rewrites it. Behind a hosting proxy, uvicorn runs with --proxy-headers and
    # FORWARDED_ALLOW_IPS set to the proxy, so request.client is the real visitor.
    return request.client.host if request.client else "unknown"


def _revoked_key(jti: str) -> str:
    return f"aq:auth:revoked:{jti}"


async def _revoke(payload: dict[str, object]) -> None:
    """Remember a refresh token's jti until it would have expired anyway."""
    jti, exp = payload.get("jti"), payload.get("exp")
    if not isinstance(jti, str) or not isinstance(exp, int | float):
        return
    ttl = int(exp - datetime.now(UTC).timestamp())
    if ttl > 0:
        try:
            await get_redis().set(_revoked_key(jti), "1", ex=ttl)
        except RedisError:
            log.warning("auth_revocation_unavailable")


async def _consume(payload: dict[str, object]) -> bool:
    """Atomically mark a refresh token as used. True only for the first caller, so two
    concurrent refreshes with the same token cannot both succeed. Fails closed: without
    Redis a refresh token cannot be proven unused, so the user signs in again instead."""
    jti, exp = payload.get("jti"), payload.get("exp")
    if not isinstance(jti, str) or not isinstance(exp, int | float):
        return False  # every token we issue carries both
    ttl = max(int(exp - datetime.now(UTC).timestamp()), 1)
    try:
        return bool(await get_redis().set(_revoked_key(jti), "1", ex=ttl, nx=True))
    except RedisError:
        log.warning("auth_revocation_unavailable")
        return False


# Verified against when the email is unknown so response timing doesn't leak which
# emails are registered.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


def _issue_tokens(response: Response, user: User) -> TokenResponse:
    s = get_settings()
    access = create_token(user.id, "access", extra_claims={"role": user.role})
    refresh = create_token(user.id, "refresh")
    response.set_cookie(
        REFRESH_COOKIE,
        refresh,
        max_age=s.jwt_refresh_expire_days * 86400,
        httponly=True,
        secure=s.environment in ("staging", "production") or s.cookie_samesite == "none",
        samesite=s.cookie_samesite,
        path=_COOKIE_PATH,
    )
    return TokenResponse(access_token=access, expires_in=s.jwt_access_expire_minutes * 60)


def _clear_refresh_cookie(response: Response) -> None:
    s = get_settings()
    response.delete_cookie(
        REFRESH_COOKIE,
        path=_COOKIE_PATH,
        httponly=True,
        secure=s.environment in ("staging", "production") or s.cookie_samesite == "none",
        samesite=s.cookie_samesite,
    )


@router.post("/register", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, request: Request, repo: UserRepoDep) -> User:
    await ratelimit.hit(f"aq:auth:register:{_client_ip(request)}", REGISTER_PER_IP)
    return await repo.create(
        email=body.email, password_hash=hash_password(body.password), timezone=body.timezone
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest, request: Request, response: Response, repo: UserRepoDep
) -> TokenResponse:
    ip = _client_ip(request)
    account_key = f"aq:auth:login:{ip}:{body.email.lower()}"
    ip_key = f"aq:auth:login-ip:{ip}"
    email_key = f"aq:auth:login-email:{body.email.lower()}"
    await ratelimit.hit(account_key, LOGIN_PER_ACCOUNT, count=False)
    await ratelimit.hit(ip_key, LOGIN_PER_IP, count=False)
    await ratelimit.hit(email_key, LOGIN_PER_EMAIL, count=False)
    user = await repo.get_by_email(body.email)
    if user is None:
        verify_password(body.password, _DUMMY_HASH)
    if user is None or not verify_password(body.password, user.password_hash):
        await ratelimit.hit(account_key, LOGIN_PER_ACCOUNT)
        await ratelimit.hit(ip_key, LOGIN_PER_IP)
        await ratelimit.hit(email_key, LOGIN_PER_EMAIL)
        raise AuthError("Invalid email or password")
    await ratelimit.clear(account_key)
    if needs_rehash(user.password_hash):
        await repo.update_password_hash(user, hash_password(body.password))
    return _issue_tokens(response, user)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    response: Response,
    repo: UserRepoDep,
    aq_refresh: Annotated[str | None, Cookie()] = None,
) -> TokenResponse:
    if not aq_refresh:
        raise AuthError("Missing refresh token")
    payload = decode_token(aq_refresh, "refresh")
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise AuthError("Invalid token subject") from exc
    # One-time use: the old token dies as the new one is issued. Reuse of a rotated or
    # logged-out token is refused and its cookie cleared.
    if not await _consume(payload):
        _clear_refresh_cookie(response)
        raise AuthError("Session expired, please sign in again")
    user = await repo.get_by_id(user_id)
    if user is None:
        raise AuthError("User no longer exists")
    return _issue_tokens(response, user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response, aq_refresh: Annotated[str | None, Cookie()] = None) -> None:
    if aq_refresh:
        with contextlib.suppress(AuthError):  # already invalid or expired: nothing to revoke
            await _revoke(decode_token(aq_refresh, "refresh"))
    _clear_refresh_cookie(response)


@router.get("/me", response_model=UserPublic)
async def me(user: CurrentUser) -> User:
    return user
