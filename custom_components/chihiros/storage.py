"""Durable writes for device programs that require explicit failure recovery."""

import asyncio
import inspect
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError

_LOGGER = logging.getLogger(__name__)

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


class DeferredProgramStore[T]:
    """Serialize debounced and durable writes through one writer per loaded device."""

    def __init__(self, hass: HomeAssistant, store: Store[T], snapshot: Callable[[], T], delay: float) -> None:
        """Keep the caller's snapshot function and write it only when dirty."""
        self.store = store
        self._hass = hass
        self._snapshot = snapshot
        self._delay = delay
        self._lock = asyncio.Lock()
        self._revision = self._saved_revision = 0
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._cancel_final_write: CALLBACK_TYPE | None = None
        self._closed = False

    @callback
    def async_mark_dirty(self) -> None:
        """Debounce disk I/O while ensuring Home Assistant shutdown flushes pending state."""
        if self._closed:
            return
        self._revision += 1
        if self._cancel_timer is not None:
            self._cancel_timer()
        self._cancel_timer = async_call_later(self._hass, self._delay, self._async_background_flush)
        if self._cancel_final_write is None:
            self._cancel_final_write = self._hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_FINAL_WRITE, self._async_final_write
            )

    async def _async_final_write(self, event: Event) -> None:
        self._cancel_final_write = None
        await self._async_background_flush(event)

    async def _async_background_flush(self, _event: datetime | Event) -> None:
        try:
            await self.async_flush()
        except WriteError:
            _LOGGER.exception("Could not save %s", self.store.key)

    @callback
    def _cancel_pending(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None
        if self._cancel_final_write is not None:
            self._cancel_final_write()
            self._cancel_final_write = None

    async def async_flush(self) -> None:
        """Persist the latest revision, including changes made during a write."""
        async with self._lock:
            if self._closed:
                return
            while self._saved_revision != self._revision:
                await self._async_write_revision(self._revision)
            self._cancel_pending()

    async def _async_write_revision(self, revision: int) -> None:
        def mark_saved() -> None:
            self._saved_revision = revision

        await async_write_program(self.store, self._snapshot(), after_save=mark_saved)

    async def async_close(self) -> None:
        """Drain writes before reload or removal, leaving no delayed writer behind."""
        try:
            await self.async_flush()
        finally:
            self._closed = True
            self._cancel_pending()
