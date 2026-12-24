import asyncio

import pytest

from tests.conftest import FakeClock
from trains_mcp.upstream.ratelimit import RateLimiter

pytestmark = pytest.mark.anyio


def make_limiter(clock: FakeClock, *, rate: float = 1.0) -> RateLimiter:
    return RateLimiter(rate, clock=clock, sleep=clock.sleep)


async def test_first_call_does_not_wait(clock: FakeClock) -> None:
    await make_limiter(clock).acquire()
    assert clock.sleeps == []


async def test_calls_are_spaced_by_the_interval(clock: FakeClock) -> None:
    limiter = make_limiter(clock, rate=2.0)
    for _ in range(3):
        await limiter.acquire()
    assert clock.sleeps == [0.5, 0.5]


async def test_no_wait_once_the_interval_has_passed(clock: FakeClock) -> None:
    limiter = make_limiter(clock)
    await limiter.acquire()
    clock.now += 5
    await limiter.acquire()
    assert clock.sleeps == []


async def test_partial_wait(clock: FakeClock) -> None:
    limiter = make_limiter(clock)
    await limiter.acquire()
    clock.now += 0.25
    await limiter.acquire()
    assert clock.sleeps == [0.75]


async def test_concurrent_callers_are_serialised(clock: FakeClock) -> None:
    limiter = make_limiter(clock)
    await asyncio.gather(*(limiter.acquire() for _ in range(4)))
    assert clock.sleeps == [1.0, 1.0, 1.0]


def test_rejects_non_positive_rate() -> None:
    with pytest.raises(ValueError, match="positive"):
        RateLimiter(0)
