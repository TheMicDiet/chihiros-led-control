"""Durable writes for device programs that require explicit failure recovery."""

import asyncio
from collections.abc import Callable
from typing import Any

from homeassistant.helpers.storage import Store, get_internal_store_manager


async def async_write_program(store: Store[Any], state: Any, *, after_save: Callable[[], None] | None = None) -> None:
    """Finish the atomic write before releasing the caller's lock, even on cancellation."""
    # Store.async_save defers during shutdown and swallows write failures.
    # Its underlying atomic writer preserves the Store format but reports both.
    data = {"version": store.version, "minor_version": store.minor_version, "key": store.key, "data": state}
    get_internal_store_manager(store.hass).async_invalidate(store.key)
    task = asyncio.create_task(store._async_write_data(data))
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
