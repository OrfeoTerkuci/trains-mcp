import asyncio

import pytest

from tests.conftest import FakeClock
from trains_mcp.upstream.cache import LoadingCache

pytestmark = pytest.mark.anyio


class Loader:
    """Counts calls and returns the call number."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self) -> int:
        self.calls += 1
        return self.calls


async def test_hit_within_ttl(clock: FakeClock) -> None:
    cache = LoadingCache[int](ttl=60, clock=clock)
    load = Loader()
    assert await cache.get_or_load("k", load) == 1
    clock.now += 59
    assert await cache.get_or_load("k", load) == 1
    assert load.calls == 1


async def test_reload_after_ttl(clock: FakeClock) -> None:
    cache = LoadingCache[int](ttl=60, clock=clock)
    load = Loader()
    await cache.get_or_load("k", load)
    clock.now += 60
    assert await cache.get_or_load("k", load) == 2


async def test_keys_are_independent(clock: FakeClock) -> None:
    cache = LoadingCache[int](ttl=60, clock=clock)
    load = Loader()
    assert await cache.get_or_load(("latest", "vrt"), load) == 1
    assert await cache.get_or_load(("latest", "gva"), load) == 2


async def test_evicts_least_recently_used(clock: FakeClock) -> None:
    cache = LoadingCache[str](ttl=60, maxsize=2, clock=clock)

    async def value(v: str) -> str:
        return v

    await cache.get_or_load("a", lambda: value("a"))
    await cache.get_or_load("b", lambda: value("b"))
    await cache.get_or_load("a", lambda: value("unused"))  # touch "a"
    await cache.get_or_load("c", lambda: value("c"))  # evicts "b"
    assert len(cache) == 2
    assert await cache.get_or_load("a", lambda: value("new-a")) == "a"
    assert await cache.get_or_load("b", lambda: value("new-b")) == "new-b"


async def test_failures_are_not_cached(clock: FakeClock) -> None:
    cache = LoadingCache[int](ttl=60, clock=clock)
    attempts = 0

    async def flaky() -> int:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("boom")
        return 42

    with pytest.raises(RuntimeError, match="boom"):
        await cache.get_or_load("k", flaky)
    assert await cache.get_or_load("k", flaky) == 42


async def test_concurrent_misses_share_one_load(clock: FakeClock) -> None:
    cache = LoadingCache[int](ttl=60, clock=clock)
    calls = 0
    release = asyncio.Event()

    async def slow() -> int:
        nonlocal calls
        calls += 1
        await release.wait()
        return 7

    tasks = [asyncio.create_task(cache.get_or_load("k", slow)) for _ in range(5)]
    await asyncio.sleep(0)
    release.set()
    assert await asyncio.gather(*tasks) == [7] * 5
    assert calls == 1


async def test_concurrent_waiters_see_the_shared_failure(clock: FakeClock) -> None:
    cache = LoadingCache[int](ttl=60, clock=clock)
    release = asyncio.Event()

    async def failing() -> int:
        await release.wait()
        raise RuntimeError("upstream down")

    tasks = [asyncio.create_task(cache.get_or_load("k", failing)) for _ in range(3)]
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(r, RuntimeError) for r in results)
    assert len(cache) == 0
