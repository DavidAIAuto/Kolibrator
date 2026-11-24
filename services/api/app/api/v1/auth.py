"""JWT auth. Access token returned in JSON (kept in memory by the SPA); refresh token
lives in an httpOnly cookie scoped to /api/v1/auth so JavaScript never sees it."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Cookie, Response, status

from app.api.deps import CurrentUser, UserRepoDep
from app.core.config import get_settings
from app.core.exceptions import AuthError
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
        secure=s.environment in ("staging", "production"),
        samesite="lax",
        path=_COOKIE_PATH,
    )
    return TokenResponse(access_token=access, expires_in=s.jwt_access_expire_minutes * 60)


@router.post("/register", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, repo: UserRepoDep) -> User:
    return await repo.create(
        email=body.email, password_hash=hash_password(body.password), timezone=body.timezone
    )


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, response: Response, repo: UserRepoDep) -> TokenResponse:
    user = await repo.get_by_email(body.email)
    if user is None:
        verify_password(body.password, _DUMMY_HASH)
        raise AuthError("Invalid email or password")
    if not verify_password(body.password, user.password_hash):
        raise AuthError("Invalid email or password")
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
    user = await repo.get_by_id(uuid.UUID(payload["sub"]))
    if user is None:
        raise AuthError("User no longer exists")
    return _issue_tokens(response, user)  # rotates the refresh cookie


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response) -> None:
    response.delete_cookie(REFRESH_COOKIE, path=_COOKIE_PATH)


@router.get("/me", response_model=UserPublic)
async def me(user: CurrentUser) -> User:
    return user
