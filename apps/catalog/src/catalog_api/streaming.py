"""Agent runs as Server-Sent Events, so the person waiting sees each step as it happens.

A route opts in by passing its work to `respond`. A request that sends `Accept: text/event-stream` gets
`progress` events while the work runs, then one `result` event with the body the route returns as JSON, or
one `error` event with the status and detail the JSON route would have answered with. Any other request gets
the plain JSON response, unchanged. Closing the stream asks the run to stop at its next checkpoint
(`progress.check`); a model or tool call already in flight finishes first.
"""
from __future__ import annotations

from collections.abc import Callable
import contextvars
import inspect
import json
import logging
import queue
import threading

import anyio
from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from ihub_semantic import progress

KEEPALIVE_S = 10
HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
_DONE = object()

logger = logging.getLogger(__name__)


def wants_stream(request: Request) -> bool:
    return "text/event-stream" in request.headers.get("accept", "")


def respond(request: Request, work: Callable[[], dict]):
    """Run `work` and answer with its result as JSON, or as a stream of its progress when the client asks."""
    if not wants_stream(request):
        return work()
    events: queue.Queue = queue.Queue()
    cancelled = threading.Event()

    def run():
        try:
            with progress.listen(lambda event: events.put(("progress", event)), cancelled):
                result = work()
            events.put(("result", jsonable_encoder(result)))
        except Exception as exc:
            events.put(("error", _error(request, exc)))
        finally:
            events.put(_DONE)

    # The run keeps this request's context (identity, AI services) after the route returns.
    context = contextvars.copy_context()
    threading.Thread(target=context.run, args=(run,), name="agent-run", daemon=True).start()
    return StreamingResponse(_frames(events, cancelled), media_type="text/event-stream", headers=HEADERS)


async def _frames(events: queue.Queue, cancelled: threading.Event):
    try:
        while True:
            try:
                item = await anyio.to_thread.run_sync(events.get, True, KEEPALIVE_S, abandon_on_cancel=True)
            except queue.Empty:
                yield ": waiting\n\n"
                continue
            if item is _DONE:
                return
            kind, data = item
            yield f"event: {kind}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"
    finally:
        cancelled.set()


def _error(request: Request, exc: Exception) -> dict:
    """The status and detail the app's exception handlers give this error as a JSON response."""
    if isinstance(exc, HTTPException):
        return {"status": exc.status_code, "detail": exc.detail}
    handlers = request.app.exception_handlers
    handler = next((handlers[kind] for kind in type(exc).__mro__ if kind in handlers), None)
    if handler is not None and not inspect.iscoroutinefunction(handler):
        response = handler(request, exc)
        return {"status": response.status_code, **json.loads(response.body)}
    logger.exception("Agent run failed", exc_info=exc)
    return {"status": 500, "detail": "Internal Server Error"}
