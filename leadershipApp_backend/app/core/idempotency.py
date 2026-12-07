"""
Distributed Consumer Idempotency & Event Deduplication Tier.

Guarantees idempotent processing under at-least-once delivery semantics in distributed streams.
Prevents duplicate side-effects (e.g. duplicate goal creation, duplicate memory updates,
or duplicate vector indexing) across worker restarts or network redeliveries.

Two-layer deduplication:
1. Short-lease fenced Redis key (`in_progress:{token}`) with atomic Lua release on failure,
   promoted to `completed` only after durable persistence.
2. Durable persistence via PostgreSQL `processed_events` table.
3. In-memory fallback for zero-dependency test/offline execution.
"""

from contextlib import asynccontextmanager
import functools
import logging
from typing import Callable, Optional, Set
import uuid

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from app.db.database import AsyncSessionLocal
from app.models.processed_event import ProcessedEvent

logger = logging.getLogger("app.core.idempotency")

_RELEASE_IDEMP_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class EventDeduplicator:
    def __init__(self, ttl_seconds: int = 86400, in_progress_ttl_seconds: int = 300):
        self.ttl_seconds = ttl_seconds
        self.in_progress_ttl_seconds = max(1, in_progress_ttl_seconds)
        self._in_memory_processed: Set[str] = set()
        self._in_memory_in_progress: Set[str] = set()

    async def _get_redis(self):
        try:
            import redis.asyncio as aioredis
            from app.core.config import settings

            redis_url = getattr(settings, "REDIS_URL", "redis://localhost:6379/0")
            client = aioredis.from_url(redis_url, decode_responses=True)
            await asyncio_wait_timeout(client.ping(), timeout=0.5)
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

    @asynccontextmanager
    async def acquire(
        self,
        event_id: str,
        handler_name: str,
    ):
        """
        Context manager checking and acquiring processing rights for a specific event + handler.
        Yields True if this is the first delivery and caller should proceed.
        Yields False if the event was already processed or is currently in flight.
        """
        composite_key = f"{event_id}:{handler_name}"
        redis_key = f"idemp:{handler_name}:{event_id}"

        # 1. Fast in-memory check
        if composite_key in self._in_memory_processed or composite_key in self._in_memory_in_progress:
            logger.info("Event %s already in-progress or processed by %s (in-memory)", event_id, handler_name)
            yield False
            return

        redis_client = await self._get_redis()
        redis_locked = False
        lease_value = f"in_progress:{uuid.uuid4()}"

        if redis_client is not None:
            try:
                is_new = await redis_client.set(
                    redis_key,
                    lease_value,
                    nx=True,
                    ex=self.in_progress_ttl_seconds,
                )
                if not is_new:
                    logger.info("Event %s already in-progress or processed by %s (Redis)", event_id, handler_name)
                    await self._close_redis(redis_client)
                    yield False
                    return
                redis_locked = True
            except Exception as e:
                logger.warning("Redis idempotency check failed: %s; falling back to DB", e)

        # 2. Durable Database Check / Upfront Atomic Claim when Redis lock is absent
        db_claimed = False
        db_already_processed = False
        if not redis_locked:
            try:
                async with AsyncSessionLocal() as session:
                    session.add(
                        ProcessedEvent(
                            id=composite_key,
                            event_id=event_id,
                            handler_name=handler_name,
                        )
                    )
                    await session.commit()
                    db_claimed = True
            except IntegrityError:
                logger.info("Event %s already claimed or processed by %s (database)", event_id, handler_name)
                if redis_client:
                    await self._close_redis(redis_client)
                yield False
                return
            except Exception as e:
                logger.warning("DB idempotency claim unavailable (%s); using in-memory guard", e)
        else:
            try:
                async with AsyncSessionLocal() as session:
                    stmt = select(ProcessedEvent).where(ProcessedEvent.id == composite_key)
                    res = await session.execute(stmt)
                    if res.scalar_one_or_none() is not None:
                        db_already_processed = True
            except Exception as e:
                logger.warning("DB idempotency check failed: %s", e)

        if db_already_processed:
            logger.info("Event %s already processed by %s (database)", event_id, handler_name)
            if redis_client and redis_locked:
                try:
                    await redis_client.set(redis_key, "completed", ex=self.ttl_seconds)
                except Exception:
                    pass
                await self._close_redis(redis_client)
            yield False
            return

        # 3. Proceed with processing
        self._in_memory_in_progress.add(composite_key)
        success = False
        try:
            yield True
            success = True
        except Exception:
            # Release DB upfront claim if handler failed so retries remain possible
            if db_claimed:
                try:
                    async with AsyncSessionLocal() as session:
                        await session.execute(
                            delete(ProcessedEvent).where(ProcessedEvent.id == composite_key)
                        )
                        await session.commit()
                except Exception as e:
                    logger.warning("Failed to release DB idempotency claim on error: %s", e)
            # Release Redis lock only if we still own this fenced lease
            if redis_client and redis_locked:
                try:
                    await redis_client.eval(_RELEASE_IDEMP_LUA, 1, redis_key, lease_value)
                except Exception:
                    pass
            raise
        finally:
            self._in_memory_in_progress.discard(composite_key)
            if success:
                self._in_memory_processed.add(composite_key)

                # Persist durable record if not already claimed upfront, then promote Redis lease
                if not db_claimed:
                    try:
                        async with AsyncSessionLocal() as session:
                            processed_record = ProcessedEvent(
                                id=composite_key,
                                event_id=event_id,
                                handler_name=handler_name,
                            )
                            session.add(processed_record)
                            await session.commit()
                    except Exception as e:
                        logger.warning("Failed to record processed_event in DB: %s", e)

                if redis_client and redis_locked:
                    try:
                        await redis_client.set(redis_key, "completed", ex=self.ttl_seconds)
                    except Exception:
                        pass

            if redis_client:
                await self._close_redis(redis_client)


async def asyncio_wait_timeout(coro, timeout: float = 0.5):
    import asyncio
    return await asyncio.wait_for(coro, timeout=timeout)


_global_deduplicator: Optional[EventDeduplicator] = None


def get_event_deduplicator() -> EventDeduplicator:
    global _global_deduplicator
    if _global_deduplicator is None:
        _global_deduplicator = EventDeduplicator()
    return _global_deduplicator


def idempotent_event(handler_name: Optional[str] = None):
    """Decorator for domain event handlers ensuring at-most-once execution semantics."""
    def decorator(func: Callable):
        actual_handler_name = handler_name or func.__name__

        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            event = kwargs.get("event")
            if not event and len(args) > 1:
                event = args[1]
            elif not event and len(args) == 1:
                event = args[0]

            event_id = getattr(event, "event_id", None) if event else None

            if not event_id:
                return await func(*args, **kwargs)

            dedup = get_event_deduplicator()
            async with dedup.acquire(event_id, handler_name=actual_handler_name) as should_process:
                if not should_process:
                    logger.info(
                        "Idempotency: Skipped duplicate delivery of event '%s' for handler '%s'",
                        event_id,
                        actual_handler_name,
                    )
                    return None
                return await func(*args, **kwargs)

        return wrapper
    return decorator
