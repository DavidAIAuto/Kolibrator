"""Password hashing (Argon2id) and JWT access/refresh token handling."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthError

TokenType = Literal["access", "refresh"]

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def create_token(
    subject: uuid.UUID | str,
    token_type: TokenType,
    *,
    extra_claims: dict[str, Any] | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> str:
    s = settings or get_settings()
    issued = now or datetime.now(UTC)
    ttl = (
        timedelta(minutes=s.jwt_access_expire_minutes)
        if token_type == "access"
        else timedelta(days=s.jwt_refresh_expire_days)
    )
    payload: dict[str, Any] = {
        "sub": str(subject),
        "type": token_type,
        "iat": issued,
        "exp": issued + ttl,
        "jti": uuid.uuid4().hex,
        **(extra_claims or {}),
    }
    return jwt.encode(payload, s.jwt_secret_key.get_secret_value(), algorithm=s.jwt_algorithm)


def decode_token(
    token: str, expected_type: TokenType, *, settings: Settings | None = None
) -> dict[str, Any]:
    s = settings or get_settings()
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            s.jwt_secret_key.get_secret_value(),
            algorithms=[s.jwt_algorithm],
            options={"require": ["sub", "exp", "iat", "type"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("Invalid token") from exc
    if payload.get("type") != expected_type:
        raise AuthError("Wrong token type")
    return payload
