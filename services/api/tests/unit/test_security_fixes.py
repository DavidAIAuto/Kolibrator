"""Regression tests for the security review fixes."""

import json
import time
from typing import Any

import pytest
from fakeredis.aioredis import FakeRedis
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.api.v1 import auth
from app.api.v1.ai import MAX_CONVERSATION_CHARS, ChatRequest
from app.schemas.alerts import RulesUpdate
from app.schemas.paper import BetRequest, OrderRequest


def _payload() -> dict[str, Any]:
    return {"jti": "abc123", "exp": time.time() + 3600}


async def test_refresh_token_is_single_use(monkeypatch: pytest.MonkeyPatch) -> None:
    r = FakeRedis(decode_responses=True)
    monkeypatch.setattr(auth, "get_redis", lambda: r)
    assert await auth._consume(_payload()) is True
    assert await auth._consume(_payload()) is False  # replay (or a concurrent twin) loses


async def test_refresh_fails_closed_without_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    class Down:
        async def set(self, *a: Any, **k: Any) -> None:
            raise RedisError("down")

    monkeypatch.setattr(auth, "get_redis", lambda: Down())
    assert await auth._consume(_payload()) is False


async def test_token_without_jti_is_refused() -> None:
    assert await auth._consume({"exp": time.time() + 60}) is False


@pytest.mark.parametrize(
    ("model", "body"),
    [
        (RulesUpdate, '{"rules":[{"type":"PRICE_CROSS","level":Infinity,"direction":"ABOVE"}]}'),
        (
            OrderRequest,
            '{"domain":"FOREX","symbol":"EUR/USD","side":"BUY","quantity":1,"stop_loss":NaN}',
        ),
        (
            BetRequest,
            '{"prediction_id":"6f1c2b9e-0000-4000-8000-000000000000","selection":"HOME",'
            '"bookmaker":"x","stake":Infinity}',
        ),
    ],
)
def test_non_finite_numbers_rejected(model: Any, body: str) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(json.loads(body))


def test_chat_size_is_bounded() -> None:
    long = "x" * 4000
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"messages": [{"role": "user", "content": "x" * 4001}]})
    too_much = [{"role": "user", "content": long}] * (MAX_CONVERSATION_CHARS // 4000 + 1)
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"messages": too_much})
    with pytest.raises(ValidationError):  # must end with the user's turn
        ChatRequest.model_validate(
            {"messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]}
        )
    ok = ChatRequest.model_validate({"messages": [{"role": "user", "content": long}]})
    assert len(ok.messages) == 1


def test_health_and_unhandled_errors_leak_nothing() -> None:
    from app.main import app

    @app.get("/__boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    try:
        c = TestClient(app, raise_server_exceptions=False)
        assert c.get("/health").json() == {"status": "ok"}
        r = c.get("/__boom", headers={"Origin": "http://localhost:3000"})
        assert r.status_code == 500
        assert "secret" not in r.text and r.json()["code"] == "internal_error"
        # CORS headers are present, so browsers show the error instead of "cannot connect".
        assert r.headers.get("access-control-allow-origin") == "http://localhost:3000"
    finally:
        app.router.routes = [rt for rt in app.router.routes if getattr(rt, "path", "") != "/__boom"]
