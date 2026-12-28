"""Redis-backed sliding-window rate limiter with safe in-memory dev fallback."""
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional, Tuple

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger("neuro.ratelimit")


class RateLimiter:
    def __init__(self, redis_url: str = "") -> None:
        self._redis_url = redis_url.strip()
        self._redis = None
        self._init_attempted = False
        self._lock = threading.Lock()
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)
        self._token_buckets: Dict[str, Deque[Tuple[float, int]]] = defaultdict(deque)

    def _client(self):
        if self._init_attempted:
            return self._redis
        self._init_attempted = True
        if not self._redis_url:
            return None
        try:
            import redis

            client = redis.Redis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            client.ping()
            self._redis = client
            logger.info("Redis rate limiter connected")
        except Exception as exc:
            logger.warning("Redis unavailable, using in-memory limiter", extra={"extra_data": {"error": str(exc)}})
            self._redis = None
        return self._redis

    def health(self) -> Dict[str, object]:
        client = self._client()
        if client is None:
            return {"mode": "memory", "connected": False, "configured": bool(self._redis_url)}
        try:
            client.ping()
            return {"mode": "redis", "connected": True, "configured": True}
        except Exception as exc:
            return {"mode": "redis", "connected": False, "configured": True, "error": str(exc)}

    def check_rpm(self, key: str, limit: int, window_seconds: int = 60) -> Tuple[bool, int, int]:
        """Returns (allowed, remaining, retry_after_seconds)."""
        if limit <= 0:
            return True, 999999, 0
        now = time.time()
        window_start = now - window_seconds
        client = self._client()
        if client is not None:
            try:
                rkey = f"neuro:rl:rpm:{key}"
                pipe = client.pipeline()
                pipe.zremrangebyscore(rkey, 0, window_start)
                pipe.zcard(rkey)
                pipe.zadd(rkey, {f"{now:.6f}": now})
                pipe.expire(rkey, window_seconds + 5)
                _, current_count, _, _ = pipe.execute()
                if current_count >= limit:
                    client.zrem(rkey, f"{now:.6f}")
                    return False, 0, window_seconds
                return True, max(0, limit - int(current_count) - 1), 0
            except Exception:
                pass
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= window_start:
                q.popleft()
            if len(q) >= limit:
                retry = max(1, int(window_seconds - (now - q[0])))
                return False, 0, retry
            q.append(now)
            return True, max(0, limit - len(q)), 0

    def check_tpm(self, key: str, estimated_tokens: int, limit: int, window_seconds: int = 60) -> Tuple[bool, int]:
        if limit <= 0:
            return True, 0
        now = time.time()
        window_start = now - window_seconds
        with self._lock:
            q = self._token_buckets[key]
            while q and q[0][0] <= window_start:
                q.popleft()
            used = sum(v for _, v in q)
            if used + estimated_tokens > limit:
                retry = max(1, int(window_seconds - (now - q[0][0]))) if q else window_seconds
                return False, retry
            q.append((now, max(1, estimated_tokens)))
            return True, 0

    def cache_get(self, key: str) -> Optional[str]:
        client = self._client()
        if client is None:
            return None
        try:
            return client.get(f"neuro:cache:{key}")
        except Exception:
            return None

    def cache_set(self, key: str, value: str, ttl_seconds: int = 60) -> None:
        client = self._client()
        if client is None:
            return
        try:
            client.setex(f"neuro:cache:{key}", ttl_seconds, value)
        except Exception:
            pass

    def reset_memory(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._token_buckets.clear()


_limiter: Optional[RateLimiter] = None


def get_rate_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().redis_url)
    return _limiter
