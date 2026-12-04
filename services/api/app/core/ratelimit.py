"""Fixed-window rate limits in Redis for abuse-prone endpoints (login, AI calls).

They fail open: if Redis is unreachable the request is allowed and the event logged, so
a cache outage degrades protection instead of locking every user out.
"""

import contextlib

from redis.exceptions import RedisError

from app.core.exceptions import RateLimitedError
from app.core.logging import get_logger
from app.core.redis import get_redis

log = get_logger(__name__)

Limit = tuple[int, int]  # (max events, window seconds)


async def hit(key: str, limit: Limit, *, count: bool = True, what: str = "attempts") -> None:
    """Raise RateLimitedError if `key` is over `limit`; optionally record this event."""
    max_n, window = limit
    try:
        r = get_redis()
        n = int(await r.get(key) or 0)
        if n >= max_n:
            ttl = await r.ttl(key)
            raise RateLimitedError(
                f"Too many {what}. Try again in {max(ttl, 1) // 60 + 1} minute(s)."
            )
        if count:
            pipe = r.pipeline()
            pipe.incr(key)
            pipe.expire(key, window, nx=True)
            await pipe.execute()
    except RedisError:
        log.warning("rate_limit_unavailable", scope=key.split(":")[1])


async def clear(key: str) -> None:
    with contextlib.suppress(RedisError):
        await get_redis().delete(key)
