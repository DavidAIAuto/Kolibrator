"""Redis connection pool, JSON cache helpers, token-bucket rate limiter, Pub/Sub."""

import json
import time
from typing import Any

from redis.asyncio import Redis

from app.core.config import get_settings

_redis: Redis | None = None


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None


async def cache_get_json(redis: Redis, key: str) -> Any | None:
    raw = await redis.get(key)
    return None if raw is None else json.loads(raw)


async def cache_set_json(redis: Redis, key: str, value: Any, ttl_seconds: int) -> None:
    await redis.set(key, json.dumps(value, default=str), ex=ttl_seconds)


async def publish_json(redis: Redis, channel: str, payload: dict[str, Any]) -> None:
    await redis.publish(channel, json.dumps(payload, default=str))


# Atomic refill-and-take. KEYS[1]=bucket; ARGV: capacity, refill_per_sec, now, cost.
_TOKEN_BUCKET_LUA = """
local cap = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1]) or cap
local ts = tonumber(state[2]) or now
tokens = math.min(cap, tokens + math.max(0, now - ts) * rate)
local allowed = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], math.ceil(cap / rate) + 1)
return allowed
"""


class TokenBucket:
    """Distributed token bucket: `capacity` burst, refilled at `refill_per_sec`."""

    def __init__(self, redis: Redis, key: str, capacity: float, refill_per_sec: float) -> None:
        self.redis = redis
        self.key = f"aq:rl:{key}"
        self.capacity = capacity
        self.refill_per_sec = refill_per_sec

    async def try_acquire(self, cost: float = 1.0) -> bool:
        result = await self.redis.eval(  # type: ignore[misc]
            _TOKEN_BUCKET_LUA,
            1,
            self.key,
            str(self.capacity),
            str(self.refill_per_sec),
            str(time.time()),
            str(cost),
        )
        return int(result) == 1
