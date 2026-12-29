"""Keep the source schema snapshot current while the server runs (docs/scale.md, Schema discovery)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import logging

from ihub_semantic import config
from ihub_semantic.db import active_source

logger = logging.getLogger(__name__)


def start() -> bool:
    """Start a background discovery unless one is running. Never raises: a source that cannot be reached is
    reported by the requests that need it and by `/api/status`."""
    try:
        return active_source().start_refresh()
    except Exception:
        logger.warning("Could not start source discovery", exc_info=True)
        return False


@asynccontextmanager
async def background_discovery(refresh_s: float | None = None):
    """While the server runs: read what changed in the source schema at startup and then every `refresh_s`
    seconds (CATALOG_DISCOVERY_REFRESH_S). Requests read the saved snapshot meanwhile; startup never waits."""
    interval = config.DISCOVERY_REFRESH_S if refresh_s is None else refresh_s

    async def every_interval():
        while True:
            await asyncio.to_thread(start)
            await asyncio.sleep(interval)

    task = asyncio.create_task(every_interval())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
