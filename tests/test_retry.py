from datetime import UTC, datetime

import httpx
import pytest
import respx

from tests.conftest import FakeClock
from trains_mcp.errors import RateLimitedError, UpstreamError, UpstreamUnavailableError
from trains_mcp.upstream.client import UpstreamClient
from trains_mcp.upstream.ratelimit import RateLimiter
from trains_mcp.upstream.retry import RetryPolicy, parse_retry_after

pytestmark = pytest.mark.anyio

URL = "https://api.example.test/items"


def make_client(
    clock: FakeClock,
    *,
    limiter: RateLimiter | None = None,
    default_params: dict[str, str | int] | None = None,
) -> UpstreamClient:
    # uniform returns the upper bound, so delays are deterministic.
    return UpstreamClient(
        "Example",
        limiter=limiter,
        default_params=default_params,
        sleep=clock.sleep,
        uniform=lambda _lo, hi: hi,
    )


class TestRetryPolicy:
    def test_backoff_doubles_and_caps(self) -> None:
        policy = RetryPolicy(base_delay=0.5, max_delay=3.0)
        upper = [policy.backoff(n, lambda _lo, hi: hi) for n in range(1, 6)]
        assert upper == [0.5, 1.0, 2.0, 3.0, 3.0]

    def test_backoff_is_jittered_from_zero(self) -> None:
        calls: list[tuple[float, float]] = []

        def uniform(lo: float, hi: float) -> float:
            calls.append((lo, hi))
            return lo

        assert RetryPolicy().backoff(2, uniform) == 0.0
        assert calls == [(0.0, 1.0)]

    def test_rejects_zero_attempts(self) -> None:
        with pytest.raises(ValueError, match="max_attempts"):
            RetryPolicy(max_attempts=0)


class TestParseRetryAfter:
    def test_seconds(self) -> None:
        assert parse_retry_after("7") == 7.0

    def test_http_date(self) -> None:
        now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
        assert parse_retry_after("Tue, 15 Dec 2026 12:00:30 GMT", now=now) == 30.0

    def test_date_in_the_past_is_zero(self) -> None:
        now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
        assert parse_retry_after("Tue, 15 Dec 2026 11:00:00 GMT", now=now) == 0.0

    @pytest.mark.parametrize("value", [None, "", "soon", "-1"])
    def test_unreadable(self, value: str | None) -> None:
        assert parse_retry_after(value) is None


class TestUpstreamClient:
    async def test_returns_first_success(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        route = respx_mock.get(URL).respond(200, json={"ok": True})
        client = make_client(clock)
        response = await client.get(URL)
        assert response.json() == {"ok": True}
        assert route.call_count == 1
        assert clock.sleeps == []

    async def test_retries_429_then_succeeds(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        route = respx_mock.get(URL).mock(
            side_effect=[httpx.Response(429), httpx.Response(200, json={})]
        )
        response = await make_client(clock).get(URL)
        assert response.status_code == 200
        assert route.call_count == 2
        assert clock.sleeps == [0.5]

    async def test_honours_retry_after(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        respx_mock.get(URL).mock(
            side_effect=[httpx.Response(503, headers={"Retry-After": "2"}), httpx.Response(200)]
        )
        await make_client(clock).get(URL)
        assert clock.sleeps == [2.0]

    async def test_long_retry_after_is_not_waited_for(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        route = respx_mock.get(URL).respond(429, headers={"Retry-After": "3600"})
        with pytest.raises(RateLimitedError, match="3600 seconds") as info:
            await make_client(clock).get(URL)
        assert info.value.retry_after == 3600.0
        assert route.call_count == 1
        assert clock.sleeps == []

    async def test_gives_up_after_max_attempts_on_5xx(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        route = respx_mock.get(URL).respond(503)
        with pytest.raises(UpstreamUnavailableError, match="HTTP 503 after 3 attempts"):
            await make_client(clock).get(URL)
        assert route.call_count == 3
        assert clock.sleeps == [0.5, 1.0]

    async def test_gives_up_on_repeated_429(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        respx_mock.get(URL).respond(429)
        with pytest.raises(RateLimitedError, match="rate limiting"):
            await make_client(clock).get(URL)

    @pytest.mark.parametrize("status", [400, 401, 404])
    async def test_does_not_retry_other_4xx(
        self, respx_mock: respx.MockRouter, clock: FakeClock, status: int
    ) -> None:
        route = respx_mock.get(URL).respond(status)
        response = await make_client(clock).get(URL)
        assert response.status_code == status
        assert route.call_count == 1

    async def test_retries_timeouts(self, respx_mock: respx.MockRouter, clock: FakeClock) -> None:
        route = respx_mock.get(URL).mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200)]
        )
        response = await make_client(clock).get(URL)
        assert response.status_code == 200
        assert route.call_count == 2

    async def test_reports_unreachable_upstream(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        respx_mock.get(URL).mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(UpstreamUnavailableError, match="ConnectError"):
            await make_client(clock).get(URL)

    async def test_non_transport_request_error_is_not_retried(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        route = respx_mock.get(URL).mock(side_effect=httpx.DecodingError("bad gzip"))
        with pytest.raises(UpstreamError, match="DecodingError"):
            await make_client(clock).get(URL)
        assert route.call_count == 1

    async def test_every_attempt_goes_through_the_limiter(
        self, respx_mock: respx.MockRouter, clock: FakeClock
    ) -> None:
        respx_mock.get(URL).respond(503)
        limiter = RateLimiter(1.0, clock=clock, sleep=clock.sleep)
        with pytest.raises(UpstreamUnavailableError):
            await make_client(clock, limiter=limiter).get(URL)
        # Backoffs of 0.5 and 1 s, and the limiter fills the first one up to a full second.
        assert clock.sleeps == [0.5, 0.5, 1.0]

    async def test_params_are_sent_but_not_logged(
        self,
        respx_mock: respx.MockRouter,
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        route = respx_mock.get(URL).respond(200)
        client = make_client(clock, default_params={"format": "json"})
        with caplog.at_level("DEBUG"):
            await client.get(URL, params={"from": "home-station"})
        sent = route.calls.last.request.url
        assert sent.params["format"] == "json"
        assert sent.params["from"] == "home-station"
        ours = [r for r in caplog.records if r.name.startswith("trains_mcp")]
        assert ours
        assert all("home-station" not in str(vars(r)) for r in ours)
