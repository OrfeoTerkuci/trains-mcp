import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import respx

from trains_mcp.config import IRAIL_BASE_URL

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def respx_mock() -> Iterator[respx.MockRouter]:
    """Mock all httpx traffic. Any request without a matching route fails the test."""
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        yield router


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """For tests that run a command, which reconfigures the root logger."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


class FakeClock:
    """A monotonic clock that only moves when told to, plus a matching sleep."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def read_fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def mock_stations(router: respx.MockRouter) -> list[respx.Route]:
    return [
        router.get(f"{IRAIL_BASE_URL}/stations", params={"lang": lang}).respond(
            200, json=read_fixture(f"stations_{lang}")
        )
        for lang in ("nl", "fr", "en")
    ]


def mock_irail(router: respx.MockRouter, path: str, fixture: str, status: int = 200) -> respx.Route:
    return router.get(f"{IRAIL_BASE_URL}{path}").respond(status, json=read_fixture(fixture))
