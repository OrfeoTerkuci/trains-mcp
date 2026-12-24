"""Client-side rate limiting, so we stay inside iRail's limit."""

import asyncio
import time
from collections.abc import Awaitable, Callable


class RateLimiter:
    """Spaces calls at least ``1 / rate_per_sec`` apart.

    Callers queue on a lock and are released one interval apart, so bursts are
    smoothed rather than rejected.
    """

    def __init__(
        self,
        rate_per_sec: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be positive")
        self._interval = 1.0 / rate_per_sec
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_at = float("-inf")

    async def acquire(self) -> None:
        async with self._lock:
            now = self._clock()
            if now < self._next_at:
                await self._sleep(self._next_at - now)
                now = max(self._clock(), self._next_at)
            self._next_at = now + self._interval
