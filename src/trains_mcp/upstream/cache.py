"""An async loading cache: TTL and LRU from cachetools, plus single-flight loads."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Hashable

from cachetools import TTLCache

logger = logging.getLogger(__name__)


class LoadingCache[V]:
    """Caches successful loads for ``ttl`` seconds, keeping at most ``maxsize`` entries.

    Expiry and LRU eviction come from ``cachetools.TTLCache``. What it lacks
    for async code is single flight: concurrent callers asking for the same
    missing key share one load, so a burst of identical tool calls costs one
    upstream request. That matters when the upstream limits its callers.

    Failed loads are not cached: the next caller tries again.
    """

    def __init__(
        self,
        ttl: float,
        maxsize: int = 256,
        *,
        name: str = "cache",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._name = name
        self._entries: TTLCache[Hashable, V, float] = TTLCache(maxsize, ttl, timer=clock)
        self._in_flight: dict[Hashable, asyncio.Future[V]] = {}

    def __len__(self) -> int:
        return len(self._entries)

    async def get_or_load(self, key: Hashable, load: Callable[[], Awaitable[V]]) -> V:
        # One lookup, not `in` then `[]`: the entry could expire in between.
        try:
            cached = self._entries[key]
        except KeyError:
            pass
        else:
            self._log("hit", key)
            return cached

        pending = self._in_flight.get(key)
        if pending is not None:
            self._log("shared", key)
            # shield: one waiter being cancelled must not cancel the shared load.
            return await asyncio.shield(pending)

        self._log("miss", key)
        future: asyncio.Future[V] = asyncio.get_running_loop().create_future()
        self._in_flight[key] = future
        try:
            value = await load()
        except asyncio.CancelledError:
            future.cancel()
            raise
        except BaseException as exc:
            future.set_exception(exc)
            # Mark the exception as retrieved: with no other waiters, asyncio
            # would otherwise log "Future exception was never retrieved".
            future.exception()
            raise
        else:
            future.set_result(value)
            self._entries[key] = value
            return value
        finally:
            del self._in_flight[key]

    def clear(self) -> None:
        self._entries.clear()

    def _log(self, outcome: str, key: Hashable) -> None:
        logger.debug("cache %s", outcome, extra={"cache": self._name, "key": repr(key)})
