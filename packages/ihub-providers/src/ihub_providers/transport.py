"""Connection pools and a shared in-process limit across synchronous and asynchronous callers."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
import ssl
from threading import BoundedSemaphore
from time import monotonic

import httpx

from ihub_core import CallStats, ProviderTimeoutError, UnavailableError
from .codec import Binding, HttpCall, HttpResult


def remaining(deadline: float) -> float:
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise ProviderTimeoutError("Provider request deadline expired")
    return seconds


@contextmanager
def network_errors() -> Iterator[None]:
    try:
        yield
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError("Provider request timed out") from exc
    except httpx.RequestError as exc:
        raise UnavailableError("Provider connection failed") from exc


class HttpTransport:
    def __init__(self, *, timeout: float = 90, max_concurrency: int = 8, proxy: str | None = None,
                 ca_bundle: str | None = None, transport: httpx.MockTransport | None = None):
        if timeout <= 0 or max_concurrency < 1:
            raise ValueError("Timeout and concurrency limit must be positive")
        options = dict(proxy=proxy, verify=ssl.create_default_context(cafile=ca_bundle), transport=transport)
        self._sync = httpx.Client(**options)
        self._async = httpx.AsyncClient(**options)
        self._slots = BoundedSemaphore(max_concurrency)
        self.timeout = timeout

    def _options(self, binding: Binding, call: HttpCall, deadline: float) -> dict:
        return dict(method=call.method, url=binding.base_url.rstrip("/") + "/" + call.path.lstrip("/"),
                    headers=binding.headers, json=call.json, timeout=min(self.timeout, remaining(deadline)))

    @staticmethod
    def _result(response: httpx.Response) -> HttpResult:
        try:
            body = response.json()
        except (ValueError, UnicodeError):
            body = None
        return HttpResult(response.status_code, response.headers, body, CallStats(
            1, len(response.request.content), response.num_bytes_downloaded or len(response.content)))

    def send(self, binding: Binding, call: HttpCall, deadline: float) -> HttpResult:
        if not self._slots.acquire(timeout=remaining(deadline)):
            raise ProviderTimeoutError("Timed out waiting for a provider slot")
        try:
            with network_errors():
                response = self._sync.request(**self._options(binding, call, deadline))
            remaining(deadline)
            return self._result(response)
        finally:
            self._slots.release()

    async def asend(self, binding: Binding, call: HttpCall, deadline: float) -> HttpResult:
        # Waiting tasks can be cancelled without reserving a permit or blocking a worker thread.
        async with asyncio.timeout(remaining(deadline)):
            while not self._slots.acquire(blocking=False):
                await asyncio.sleep(min(0.01, remaining(deadline)))
            try:
                with network_errors():
                    response = await self._async.request(**self._options(binding, call, deadline))
                return self._result(response)
            finally:
                self._slots.release()

    def close(self) -> None:
        """Close the synchronous pool. Use aclose after using the async API."""
        self._sync.close()

    async def aclose(self) -> None:
        await self._async.aclose()
        self.close()
