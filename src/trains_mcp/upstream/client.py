"""HTTP client for one upstream: timeouts, retries, rate limiting and request logs."""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable, Mapping

import httpx

from trains_mcp.config import HTTP_TIMEOUT, USER_AGENT
from trains_mcp.errors import RateLimitedError, UpstreamError, UpstreamUnavailableError
from trains_mcp.upstream.ratelimit import RateLimiter
from trains_mcp.upstream.retry import RetryPolicy, parse_retry_after

logger = logging.getLogger(__name__)

type QueryParams = Mapping[str, str | int]


class UpstreamClient:
    """GETs from one upstream, retrying 429, 5xx and transport failures.

    Every attempt, retries included, goes through the rate limiter first, so a
    retry storm cannot push us past the provider's limits.

    ``get`` returns the first response that is not retryable, whatever its
    status: the caller decides what a 400 or 404 means. Only
    when retries run out does this class raise.
    """

    def __init__(
        self,
        source: str,
        *,
        base_url: str = "",
        default_params: QueryParams | None = None,
        policy: RetryPolicy | None = None,
        limiter: RateLimiter | None = None,
        timeout: httpx.Timeout = HTTP_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.source = source
        self._policy = policy or RetryPolicy()
        self._limiter = limiter
        self._sleep = sleep
        self._uniform = uniform
        self._client = httpx.AsyncClient(
            base_url=base_url,
            params=dict(default_params or {}),
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    async def get(self, url: str, params: QueryParams | None = None) -> httpx.Response:
        policy = self._policy
        for attempt in range(1, policy.max_attempts + 1):
            if self._limiter is not None:
                await self._limiter.acquire()
            last_attempt = attempt == policy.max_attempts
            started = time.perf_counter()
            try:
                response = await self._client.get(url, params=params)
            except httpx.TransportError as exc:
                self._log_failure(url, attempt, started, exc)
                if last_attempt:
                    raise UpstreamUnavailableError(
                        f"{self.source} did not respond after {attempt} attempts "
                        f"({type(exc).__name__}). Try again later."
                    ) from exc
                await self._sleep(policy.backoff(attempt, self._uniform))
                continue
            except httpx.RequestError as exc:
                # Name the type only: the URL behind the exception says where someone travels.
                raise UpstreamError(
                    f"Request to {self.source} failed ({type(exc).__name__})."
                ) from exc

            self._log_response(response, attempt, started)
            if response.status_code not in policy.retry_statuses:
                return response

            retry_after = parse_retry_after(response.headers.get("Retry-After"))
            # A Retry-After longer than our longest backoff (e.g. a quota reset)
            # is not worth waiting for inside a tool call: report it instead.
            if last_attempt or (retry_after is not None and retry_after > policy.max_delay):
                raise _exhausted(self.source, response, attempt, retry_after)
            if retry_after is None:
                retry_after = policy.backoff(attempt, self._uniform)
            delay = retry_after
            logger.info(
                "retrying",
                extra={"source": self.source, "attempt": attempt, "delay_s": round(delay, 3)},
            )
            await self._sleep(delay)

        raise AssertionError("unreachable: the loop returns or raises")

    async def aclose(self) -> None:
        await self._client.aclose()

    def _log_response(self, response: httpx.Response, attempt: int, started: float) -> None:
        # Log the path only: the query string says where and when someone travels.
        extra: dict[str, object] = {
            "source": self.source,
            "method": response.request.method,
            "path": response.request.url.path,
            "status": response.status_code,
            "attempt": attempt,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        }
        rate_headers = {
            name.lower(): value
            for name, value in response.headers.items()
            if name.lower().startswith("x-ratelimit")
        }
        if rate_headers:
            extra["rate_limit"] = rate_headers
        logger.info("upstream response", extra=extra)

    def _log_failure(self, url: str, attempt: int, started: float, exc: Exception) -> None:
        logger.warning(
            "upstream request failed",
            extra={
                "source": self.source,
                "path": httpx.URL(url).path,
                "attempt": attempt,
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "error": type(exc).__name__,
            },
        )


def _exhausted(
    source: str, response: httpx.Response, attempts: int, retry_after: float | None
) -> Exception:
    if response.status_code == 429:
        hint = (
            f" Retry after about {round(retry_after)} seconds."
            if retry_after is not None
            else " Try again in a little while."
        )
        return RateLimitedError(f"{source} is rate limiting requests.{hint}", retry_after)
    return UpstreamUnavailableError(
        f"{source} kept failing with HTTP {response.status_code} after {attempts} attempts. "
        "Try again later."
    )
