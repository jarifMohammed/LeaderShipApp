import asyncio
import time
from enum import Enum
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(RuntimeError):
    """Raised immediately when a circuit breaker is OPEN and failing fast."""


class CircuitBreaker:
    """Async stateful circuit breaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED)."""

    def __init__(
        self,
        name: str,
        failure_threshold: int = 3,
        recovery_timeout: float = 30.0,
    ):
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_timeout = max(0.01, recovery_timeout)
        self.state: CircuitState = CircuitState.CLOSED
        self.failure_count: int = 0
        self._opened_at: float = 0.0
        self._probe_in_flight: bool = False
        self._lock = asyncio.Lock()

    async def _before_call(self) -> bool:
        """Validates whether the call may proceed; returns True if it is a HALF_OPEN probe."""
        async with self._lock:
            if self.state == CircuitState.CLOSED:
                return False

            if self.state == CircuitState.OPEN:
                if (time.monotonic() - self._opened_at) < self.recovery_timeout:
                    raise CircuitOpenError(f"Circuit '{self.name}' is OPEN")
                self.state = CircuitState.HALF_OPEN
                self._probe_in_flight = True
                return True

            # HALF_OPEN: allow only a single probe in flight
            if self._probe_in_flight:
                raise CircuitOpenError(f"Circuit '{self.name}' probe already in flight")
            self._probe_in_flight = True
            return True

    async def _record_success(self, is_probe: bool) -> None:
        async with self._lock:
            self.failure_count = 0
            if is_probe:
                self._probe_in_flight = False
            self.state = CircuitState.CLOSED

    async def _record_failure(self, is_probe: bool) -> None:
        async with self._lock:
            if is_probe:
                self._probe_in_flight = False
            if is_probe or self.state == CircuitState.HALF_OPEN:
                self.state = CircuitState.OPEN
                self._opened_at = time.monotonic()
                return

            self.failure_count += 1
            if self.failure_count >= self.failure_threshold:
                self.state = CircuitState.OPEN
                self._opened_at = time.monotonic()

    async def _release_probe_on_cancel(self) -> None:
        async with self._lock:
            self._probe_in_flight = False

    async def call(
        self,
        fn: Callable[..., Awaitable[T]],
        *args,
        timeout: float | None = None,
        **kwargs,
    ) -> T:
        is_probe = await self._before_call()
        try:
            coro = fn(*args, **kwargs)
            if timeout is not None:
                result = await asyncio.wait_for(coro, timeout=timeout)
            else:
                result = await coro
        except asyncio.CancelledError:
            if is_probe:
                await self._release_probe_on_cancel()
            raise
        except Exception:
            await self._record_failure(is_probe)
            raise
        await self._record_success(is_probe)
        return result

    def reset(self) -> None:
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self._opened_at = 0.0
        self._probe_in_flight = False


qdrant_circuit_breaker = CircuitBreaker(
    name="qdrant",
    failure_threshold=3,
    recovery_timeout=30.0,
)
