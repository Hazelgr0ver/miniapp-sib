"""
In-memory sliding-window rate limiter per user_id.

Default: 60 requests / 60 seconds per user.

Will be replaced by Redis-based implementation (INCR + EXPIRE)
when Redis is wired.
"""

import time
from fastapi import HTTPException, status
from redis.exceptions import RedisError


class RateLimiter:
    def __init__(self, max_requests: int = 60, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds

    def check(self, user_id: str) -> None:
        window_slot = int(time.time()) // self.window_seconds
        key = f"rl:{{{user_id}}}:{window_slot}"
        try:
            from src.backend.ingress.app.services.publisher import get_client
            client = get_client()
            count = client.incr(key)
            if count == 1:
                client.expire(key, self.window_seconds * 2)
            if count > self.max_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=(
                        f"Слишком много запросов: лимит {self.max_requests} "
                        f"за {self.window_seconds} сек на пользователя"
                    ),
                    headers={"Retry-After": str(self.window_seconds)},
                )
        except HTTPException:
            raise
        except RedisError:
            pass


rate_limiter = RateLimiter(max_requests=60, window_seconds=60)
