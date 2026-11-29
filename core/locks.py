from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import weakref
from typing import AsyncIterator

_LOOP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _current_loop_registry() -> dict[int, asyncio.Lock]:
    loop = asyncio.get_running_loop()
    registry = _LOOP_LOCKS.get(loop)
    if registry is None:
        registry = {}
        _LOOP_LOCKS[loop] = registry
    return registry


def get_user_lock(user_id: int) -> asyncio.Lock:
    """Return a per-user non-reentrant lock bound to the active event loop."""
    uid = int(user_id)
    registry = _current_loop_registry()
    lock = registry.get(uid)
    if lock is None:
        lock = asyncio.Lock()
        registry[uid] = lock
    return lock


@asynccontextmanager
async def acquire_two_user_locks(first_user_id: int, second_user_id: int) -> AsyncIterator[None]:
    """Acquire two user locks in ascending user_id order to prevent deadlocks."""
    first = int(first_user_id)
    second = int(second_user_id)
    if first == second:
        async with get_user_lock(first):
            yield
        return

    low, high = (first, second) if first < second else (second, first)
    async with get_user_lock(low):
        async with get_user_lock(high):
            yield
