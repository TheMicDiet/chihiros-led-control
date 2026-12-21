"""Durable writes for device programs that require explicit failure recovery."""

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

from homeassistant.helpers.storage import Store

_STORE_WRITE_TAKES_PATH = "path" in inspect.signature(Store._async_write_data).parameters


async def _write_data(store: Store[Any], data: dict[str, Any]) -> None:
    # HA 2025.11 kept the cache on the manager and passed the path to the writer.
    if hasattr(store, "_io"):
        store._io.async_invalidate_cache()
    else:
        store._manager.async_invalidate(store.key)
    args = (store.path, data) if _STORE_WRITE_TAKES_PATH else (data,)
    await store._async_write_data(*args)


async def async_write_program(store: Store[Any], state: Any, *, after_save: Callable[[], None] | None = None) -> None:
    """Finish the atomic write before releasing the caller's lock, even on cancellation."""
    # Store.async_save defers during shutdown and swallows write failures.
    # Its underlying atomic writer preserves the Store format but reports both.
    data = {"version": store.version, "minor_version": store.minor_version, "key": store.key, "data": state}
    task = asyncio.create_task(_write_data(store, data))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if after_save is not None:
        after_save()
    if cancelled:
        raise asyncio.CancelledError
