import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_user_repo
from app.core.exceptions import AuthError, ConflictError
from app.core.security import create_token, decode_token, hash_password, verify_password
from app.db.models import User
from app.main import app


class InMemoryUserRepo:
    def __init__(self) -> None:
        self.users: dict[uuid.UUID, User] = {}

    async def get_by_email(self, email: str) -> User | None:
        return next((u for u in self.users.values() if u.email == email.lower()), None)

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return self.users.get(user_id)

    async def create(self, *, email: str, password_hash: str, timezone: str) -> User:
        if await self.get_by_email(email):
            raise ConflictError("Email already registered")
        u = User(
            id=uuid.uuid4(),
            email=email.lower(),
            password_hash=password_hash,
            role="user",
            timezone=timezone,
            created_at=datetime.now(UTC),
        )
        self.users[u.id] = u
        return u

    async def update_password_hash(self, user: User, password_hash: str) -> None:
        user.password_hash = password_hash


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    from fakeredis import FakeAsyncRedis

    from app.api.v1 import auth as auth_routes
    from app.core import ratelimit

    fake = FakeAsyncRedis(decode_responses=True)
    monkeypatch.setattr(auth_routes, "get_redis", lambda: fake)
    monkeypatch.setattr(ratelimit, "get_redis", lambda: fake)
    repo = InMemoryUserRepo()
    app.dependency_overrides[get_user_repo] = lambda: repo
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


CREDS = {"email": "Analyst@Example.com", "password": "correct-horse-battery"}


# ---------------------------------------------------------------- pure security
def test_password_hash_roundtrip() -> None:
    h = hash_password("s3cret-password")
    assert h.startswith("$argon2id$")
    assert verify_password("s3cret-password", h)
    assert not verify_password("wrong", h)
    assert not verify_password("anything", "not-a-hash")


def test_token_roundtrip_and_type_enforced() -> None:
    uid = uuid.uuid4()
    access = create_token(uid, "access")
    assert decode_token(access, "access")["sub"] == str(uid)
    with pytest.raises(AuthError, match="Wrong token type"):
        decode_token(access, "refresh")


def test_expired_token_rejected() -> None:
    old = datetime.now(UTC) - timedelta(days=1)
    token = create_token(uuid.uuid4(), "access", now=old)
    with pytest.raises(AuthError, match="expired"):
        decode_token(token, "access")


def test_tampered_token_rejected() -> None:
    token = create_token(uuid.uuid4(), "access")
    head, body, sig = token.split(".")
    with pytest.raises(AuthError):
        decode_token(f"{head}.{body}.{sig[::-1]}", "access")


# ---------------------------------------------------------------- routes
async def test_register_login_me_flow(client: AsyncClient) -> None:
    r = await client.post("/api/v1/auth/register", json=CREDS)
    assert r.status_code == 201
    assert r.json()["email"] == "analyst@example.com"
    assert "password_hash" not in r.json()

    r = await client.post("/api/v1/auth/login", json=CREDS)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 15 * 60
    cookie = r.headers["set-cookie"]
    assert "aq_refresh=" in cookie and "HttpOnly" in cookie and "Path=/api/v1/auth" in cookie

    r = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert r.status_code == 200 and r.json()["email"] == "analyst@example.com"


async def test_duplicate_registration_conflicts(client: AsyncClient) -> None:
    assert (await client.post("/api/v1/auth/register", json=CREDS)).status_code == 201
    r = await client.post("/api/v1/auth/register", json=CREDS)
    assert r.status_code == 409 and r.json()["code"] == "conflict"


async def test_short_password_rejected(client: AsyncClient) -> None:
    r = await client.post("/api/v1/auth/register", json={**CREDS, "password": "short"})
    assert r.status_code == 422


@pytest.mark.parametrize(
    "creds",
    [
        {**CREDS, "password": "wrong-password-here"},
        {"email": "nobody@example.com", "password": "whatever-password"},
    ],
)
async def test_bad_login_is_generic_401(client: AsyncClient, creds: dict[str, str]) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    r = await client.post("/api/v1/auth/login", json=creds)
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid email or password"


async def test_me_requires_token(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    r = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer garbage"})
    assert r.status_code == 401


async def test_refresh_via_cookie_rotates_tokens(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    await client.post("/api/v1/auth/login", json=CREDS)  # cookie jar now holds aq_refresh
    r = await client.post("/api/v1/auth/refresh")
    assert r.status_code == 200
    assert decode_token(r.json()["access_token"], "access")
    assert "aq_refresh=" in r.headers["set-cookie"]


async def test_refresh_rejects_access_token_and_missing_cookie(client: AsyncClient) -> None:
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401
    client.cookies.set("aq_refresh", create_token(uuid.uuid4(), "access"), path="/api/v1/auth")
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401


async def test_logout_clears_cookie(client: AsyncClient) -> None:
    r = await client.post("/api/v1/auth/logout")
    assert r.status_code == 204
    assert 'aq_refresh=""' in r.headers["set-cookie"] or "Max-Age=0" in r.headers["set-cookie"]


# ---------------------------------------------------------------- abuse protection
async def test_login_locks_after_repeated_failures(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    bad = {**CREDS, "password": "wrong-password-here"}
    for _ in range(10):
        assert (await client.post("/api/v1/auth/login", json=bad)).status_code == 401
    r = await client.post("/api/v1/auth/login", json=bad)
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
    # Even the right password is refused while locked: guessing cannot continue.
    assert (await client.post("/api/v1/auth/login", json=CREDS)).status_code == 429


async def test_successful_login_resets_failure_count(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    bad = {**CREDS, "password": "wrong-password-here"}
    for _ in range(9):
        await client.post("/api/v1/auth/login", json=bad)
    assert (await client.post("/api/v1/auth/login", json=CREDS)).status_code == 200
    for _ in range(9):
        assert (await client.post("/api/v1/auth/login", json=bad)).status_code == 401


async def test_registration_is_rate_limited(client: AsyncClient) -> None:
    for i in range(10):
        body = {**CREDS, "email": f"user{i}@example.com"}
        assert (await client.post("/api/v1/auth/register", json=body)).status_code == 201
    r = await client.post("/api/v1/auth/register", json={**CREDS, "email": "x@example.com"})
    assert r.status_code == 429


async def test_refresh_token_is_single_use(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    await client.post("/api/v1/auth/login", json=CREDS)
    stolen = client.cookies.get("aq_refresh")
    assert (await client.post("/api/v1/auth/refresh")).status_code == 200  # rotates
    client.cookies.set("aq_refresh", stolen, path="/api/v1/auth")  # replay the old one
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401


async def test_logout_revokes_refresh_token(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    await client.post("/api/v1/auth/login", json=CREDS)
    token = client.cookies.get("aq_refresh")
    assert (await client.post("/api/v1/auth/logout")).status_code == 204
    client.cookies.set("aq_refresh", token, path="/api/v1/auth")
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401


async def test_refresh_with_malformed_subject_is_401_not_500(client: AsyncClient) -> None:
    client.cookies.set("aq_refresh", create_token("not-a-uuid", "refresh"), path="/api/v1/auth")
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401


async def test_register_rejects_unknown_timezone(client: AsyncClient) -> None:
    r = await client.post("/api/v1/auth/register", json={**CREDS, "timezone": "Mars/Olympus"})
    assert r.status_code == 422
