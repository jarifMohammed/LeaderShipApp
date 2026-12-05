import asyncio
import json
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.api.v1.user.chat import ChatRequest, _stream_response
from app.core.locks import ConversationLock
from app.workflows.chat_workflow import WorkflowNodes


class Slice1DistributedLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_lock_release_does_not_steal_new_holders_in_memory_lock(self):
        conv_id = str(uuid.uuid4())
        lock1 = ConversationLock(conv_id, ttl=1)
        self.assertTrue(await lock1.acquire())

        # Simulate TTL expiration while lock1 is still executing
        from app.core import locks as locks_module

        async with locks_module._MEMORY_LOCK_MUTEX:
            entry = locks_module._MEMORY_LOCKS[lock1.lock_key]
            # Force expiry in the past regardless of internal tuple/float representation
            if isinstance(entry, tuple):
                locks_module._MEMORY_LOCKS[lock1.lock_key] = (time.monotonic() - 10.0, entry[1])
            else:
                locks_module._MEMORY_LOCKS[lock1.lock_key] = time.monotonic() - 10.0

        lock2 = ConversationLock(conv_id, ttl=30)
        self.assertTrue(await lock2.acquire())

        # lock1 finishes late and releases: it must NOT delete lock2's lock
        await lock1.release()

        lock3 = ConversationLock(conv_id, ttl=30)
        try:
            self.assertFalse(await lock3.acquire(), "lock1 stole lock2's active lease")
        finally:
            await lock2.release()

    async def test_redis_release_uses_atomic_fencing_lua_script_not_blind_delete(self):
        conv_id = str(uuid.uuid4())
        mock_redis = MagicMock()
        mock_redis.ping = AsyncMock(return_value=True)
        mock_redis.set = AsyncMock(return_value=True)
        mock_redis.eval = AsyncMock(return_value=1)
        mock_redis.delete = AsyncMock(return_value=1)
        mock_redis.close = AsyncMock()
        mock_redis.aclose = AsyncMock()

        lock = ConversationLock(conv_id, ttl=30)
        lock._get_redis = AsyncMock(return_value=mock_redis)

        self.assertTrue(await lock.acquire())
        set_args, set_kwargs = mock_redis.set.call_args
        self.assertEqual(set_args[0], lock.lock_key)
        self.assertNotEqual(set_args[1], "locked", "lock value must be a unique fencing token")
        self.assertTrue(set_kwargs.get("nx"))
        self.assertEqual(set_kwargs.get("ex"), 30)

        await lock.release()
        mock_redis.delete.assert_not_called()
        mock_redis.eval.assert_awaited_once()
        eval_args = mock_redis.eval.call_args.args
        self.assertIn('redis.call("get", KEYS[1]) == ARGV[1]', eval_args[0])
        self.assertEqual(eval_args[1], 1)
        self.assertEqual(eval_args[2], lock.lock_key)
        self.assertEqual(eval_args[3], set_args[1])


class Slice1CircuitBreakerTests(unittest.IsolatedAsyncioTestCase):
    async def test_qdrant_circuit_breaker_opens_and_recovers_via_half_open(self):
        from app.core.circuit_breaker import CircuitBreaker, CircuitState

        breaker = CircuitBreaker(name="qdrant-test", failure_threshold=2, recovery_timeout=0.3)
        self.assertEqual(breaker.state, CircuitState.CLOSED)

        nodes = WorkflowNodes(rag_circuit_breaker=breaker)
        nodes._fetch_history = AsyncMock(return_value=[])
        nodes.chat_history_service.get_or_create_conversation = AsyncMock(return_value=MagicMock())
        nodes.chat_history_service.get_working_state = AsyncMock(return_value=None)
        nodes.coaching_memory_service.update_working_state = AsyncMock(side_effect=lambda **kw: kw["previous_state"])
        nodes.query_rewriting = AsyncMock(side_effect=lambda s: {**s, "rewritten_query": s["message"]})
        nodes._fetch_client_dossier_context = AsyncMock(return_value="Dossier Context")

        calls = 0

        async def failing_fetch(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            raise RuntimeError("Qdrant connection refused")

        nodes._fetch_documents = failing_fetch

        def make_state():
            return {
                "user_id": "42",
                "message": "How do I align my VP team?",
                "conversation_id": str(uuid.uuid4()),
                "metadata": {},
            }

        # Failure 1 -> still CLOSED
        res1 = await nodes.retrieve_data(make_state())
        self.assertTrue(res1["metadata"]["rag_degraded"])
        self.assertEqual(breaker.state, CircuitState.CLOSED)

        # Failure 2 -> trips OPEN
        res2 = await nodes.retrieve_data(make_state())
        self.assertTrue(res2["metadata"]["rag_degraded"])
        self.assertEqual(breaker.state, CircuitState.OPEN)
        self.assertEqual(calls, 2)

        # While OPEN, retrieve_data fails fast without calling _fetch_documents
        res3 = await nodes.retrieve_data(make_state())
        self.assertTrue(res3["metadata"]["rag_degraded"])
        self.assertEqual(res3["retrieved_docs"], [])
        self.assertEqual(calls, 2, "OPEN circuit must fail fast without invoking Qdrant")

        # Wait for recovery cooldown -> HALF_OPEN probe succeeds -> CLOSED
        await asyncio.sleep(0.35)

        async def healthy_fetch(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            return [{"filename": "playbook.pdf", "similarity": 0.91}]

        nodes._fetch_documents = healthy_fetch
        res4 = await nodes.retrieve_data(make_state())
        self.assertFalse(res4["metadata"]["rag_degraded"])
        self.assertEqual(len(res4["retrieved_docs"]), 1)
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        self.assertEqual(calls, 3)


class Slice1SSEStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_client_disconnect_cancels_in_flight_task_and_releases_lock(self):
        cancelled = False
        closed = False

        class _SlowStreamWorkflow:
            async def process_message_stream(self, **_kwargs):
                nonlocal cancelled, closed
                try:
                    await asyncio.sleep(5.0)
                    yield json.dumps({"type": "token", "content": "late"})
                except asyncio.CancelledError:
                    cancelled = True
                    raise
                finally:
                    closed = True

        lock = ConversationLock(str(uuid.uuid4()), ttl=30)
        self.assertTrue(await lock.acquire())

        disconnect_checks = 0

        class _FakeHttpRequest:
            async def is_disconnected(self):
                nonlocal disconnect_checks
                disconnect_checks += 1
                return disconnect_checks >= 2

        events = [
            event
            async for event in _stream_response(
                _SlowStreamWorkflow(),
                current_user=SimpleNamespace(id="user-1"),
                request=ChatRequest(message="Hello", stream=True),
                heartbeat_interval=0.02,
                lock=lock,
                http_request=_FakeHttpRequest(),
            )
        ]

        self.assertTrue(cancelled, "in-flight fetch_task must be cancelled on client disconnect")
        self.assertTrue(closed, "underlying async generator must be closed on disconnect")
        self.assertFalse(lock.acquired, "ConversationLock must be released on disconnect")
        self.assertNotIn("data: [DONE]\n\n", events)

    async def test_early_generator_close_cancels_task_and_releases_lock(self):
        cancelled = False

        class _SlowStreamWorkflow:
            async def process_message_stream(self, **_kwargs):
                nonlocal cancelled
                try:
                    await asyncio.sleep(5.0)
                    yield json.dumps({"type": "token", "content": "late"})
                except asyncio.CancelledError:
                    cancelled = True
                    raise

        lock = ConversationLock(str(uuid.uuid4()), ttl=30)
        self.assertTrue(await lock.acquire())

        gen = _stream_response(
            _SlowStreamWorkflow(),
            current_user=SimpleNamespace(id="user-1"),
            request=ChatRequest(message="Hello", stream=True),
            heartbeat_interval=0.02,
            lock=lock,
        )
        first = await gen.__anext__()
        self.assertEqual(first, ": ping\n\n")
        await gen.aclose()

        self.assertTrue(cancelled)
        self.assertFalse(lock.acquired)


if __name__ == "__main__":
    unittest.main()
