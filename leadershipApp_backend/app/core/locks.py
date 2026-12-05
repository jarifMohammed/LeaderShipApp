import asyncio
import logging
import time
import uuid
from typing import Dict, Optional, Tuple

from app.core.config import settings

logger = logging.getLogger("app.locks")

_MEMORY_LOCKS: Dict[str, Tuple[float, str]] = {}
_MEMORY_LOCK_MUTEX = asyncio.Lock()

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class ConversationLock:
    """
    Acquires an atomic distributed lock (lock:conv:{id}) with TTL (default 60s)
    and a unique fencing token to prevent lock-theft on lease expiration.
    Falls back gracefully to an in-memory lock if Redis is unavailable in tests or offline.
    """

    def __init__(self, conversation_id: str, ttl: int = 60):
        self.lock_key = f"lock:conv:{conversation_id}"
        self.ttl = ttl
        self.acquired = False
        self.lock_token: Optional[str] = None
        self._redis_client = None

    async def _get_redis(self):
        try:
            import redis.asyncio as aioredis
            redis_url = getattr(settings, "REDIS_URL", "redis://localhost:6379/0")
            client = aioredis.from_url(redis_url, decode_responses=True)
            await client.ping()
            return client
        except Exception:
            return None

    @staticmethod
    async def _close_redis(client) -> None:
        try:
            if hasattr(client, "aclose"):
                await client.aclose()
            elif hasattr(client, "close"):
                await client.close()
        except Exception:
            pass

    async def acquire(self) -> bool:
        """Attempts to acquire the lock with a unique fencing token."""
        token = str(uuid.uuid4())

        # 1. Try Redis distributed lock
        redis_client = await self._get_redis()
        if redis_client is not None:
            self._redis_client = redis_client
            try:
                res = await redis_client.set(self.lock_key, token, nx=True, ex=self.ttl)
                if res:
                    self.lock_token = token
                    self.acquired = True
                    return True
                await self._close_redis(redis_client)
                self._redis_client = None
                return False
            except Exception as e:
                logger.warning("Redis lock acquisition failed (%s); falling back to in-memory lock", e)
                await self._close_redis(redis_client)
                self._redis_client = None

        # 2. In-memory fallback (still fenced by lock_token)
        async with _MEMORY_LOCK_MUTEX:
            now = time.monotonic()
            expired = [k for k, (exp, _) in _MEMORY_LOCKS.items() if exp <= now]
            for k in expired:
                _MEMORY_LOCKS.pop(k, None)

            if self.lock_key in _MEMORY_LOCKS:
                return False

            _MEMORY_LOCKS[self.lock_key] = (now + self.ttl, token)
            self.lock_token = token
            self.acquired = True
            return True

    async def release(self) -> None:
        """Releases the lock only if our fencing token still owns the lease."""
        if not self.acquired or not self.lock_token:
            return

        token = self.lock_token

        if self._redis_client is not None:
            try:
                await self._redis_client.eval(_RELEASE_LOCK_LUA, 1, self.lock_key, token)
            except Exception as e:
                logger.warning("Redis fenced lock release failed for %s: %s", self.lock_key, e)
            finally:
                await self._close_redis(self._redis_client)
                self._redis_client = None

        async with _MEMORY_LOCK_MUTEX:
            entry = _MEMORY_LOCKS.get(self.lock_key)
            if entry is not None and entry[1] == token:
                _MEMORY_LOCKS.pop(self.lock_key, None)

        self.acquired = False
        self.lock_token = None
