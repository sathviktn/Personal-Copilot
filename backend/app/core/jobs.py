"""Shared background-job primitives for the API layer.

The app runs three long-lived background concerns in one process —
ingest jobs, wiki compiles, and the folder watcher loop. Before Phase 2
consolidation each owned its own ad-hoc global state machine; this
module now provides the two primitives they all share:

* :class:`StatusStore` — a lock-protected status dict that background
  tasks write and polling endpoints snapshot. The lock is defensive
  (the app is single-event-loop), but it makes the store safe even if a
  future change touches it from a thread.
* :class:`SingletonTask` — an owner for at most one ``asyncio.Task``
  with ensure/reschedule/cancel (and awaited ``cancel_and_wait``)
  semantics. ``ensure`` backs the watcher poll loop ("start it if it
  isn't running"); ``reschedule`` backs the debounced wiki auto-compile
  ("cancel the pending one and restart the timer").
"""

import asyncio
from collections.abc import Callable, Coroutine, Iterable, Iterator
from copy import deepcopy
from threading import RLock
from typing import Any

# A zero-arg callable producing the coroutine a SingletonTask should run.
TaskFactory = Callable[[], Coroutine[Any, Any, None]]


class StatusStore:
    """Thread-safe status dict for one background concern.

    Supports mapping-style access (``store["state"]``, ``store.update(...)``,
    ``dict(**store)``) so route code and tests can treat it like the plain
    dict it replaced, while every access stays behind one lock.
    """

    def __init__(self, initial: dict) -> None:
        self._lock = RLock()
        self._initial = deepcopy(initial)
        self._status = deepcopy(initial)

    def update(self, mapping: dict | None = None, **fields: Any) -> None:
        """Merge a mapping and/or keyword fields into the status atomically."""
        with self._lock:
            if mapping:
                self._status.update(mapping)
            self._status.update(fields)

    def reset(self, **overrides: Any) -> None:
        """Restore the initial status, then apply ``overrides``."""
        with self._lock:
            self._status = deepcopy(self._initial)
            self._status.update(overrides)

    def try_claim(self, state: str, busy: Iterable[str]) -> bool:
        """Reset to ``state`` unless the current state is in ``busy``.

        Check and mark happen under one lock with no ``await`` between, so
        of two requests racing for the same job exactly one wins (#259).
        A route that awaited between a separate check and mark let both in.

        Returns:
            ``True`` if this caller claimed it, ``False`` if already busy.
        """
        with self._lock:
            if self._status["state"] in set(busy):
                return False
            self.reset(state=state)
            return True

    def snapshot(self) -> dict:
        """Return an isolated deep copy safe for FastAPI to serialize."""
        with self._lock:
            return deepcopy(self._status)

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            return self._status[key]

    def __setitem__(self, key: str, value: Any) -> None:
        with self._lock:
            self._status[key] = value

    # keys() + __getitem__ make ``SomeModel(**store)`` work.
    def keys(self) -> Iterator[str]:
        return iter(self.snapshot().keys())


class SingletonTask:
    """Owner of at most one asyncio task for a background concern."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    def is_running(self) -> bool:
        """Return whether the owned task exists and hasn't finished."""
        return self._task is not None and not self._task.done()

    def ensure(self, factory: TaskFactory) -> None:
        """Start the task if it isn't already running (watcher-loop pattern)."""
        if not self.is_running():
            self._task = asyncio.create_task(factory())

    def reschedule(self, factory: TaskFactory) -> None:
        """Cancel any pending run and start a fresh one (debounce pattern)."""
        self.cancel()
        self._task = asyncio.create_task(factory())

    def cancel(self) -> None:
        """Cancel the owned task if it is still running."""
        if self.is_running():
            assert self._task is not None  # narrowed by is_running
            self._task.cancel()

    async def cancel_and_wait(self) -> None:
        """Cancel the owned task and return only once it has fully unwound.

        ``cancel()`` merely *requests* cancellation; the task notices at its
        next ``await``. Callers that must not race the task's tail — e.g.
        ``DELETE /gmail`` (#82) purging rows a cancelled sync might still be
        committing — await this instead. The task's ``CancelledError`` (or
        any error it raised while unwinding) is swallowed here: the caller
        asked for it to stop, not for its result.
        """
        task = self._task
        self.cancel()
        if task is not None and not task.done():
            await asyncio.gather(task, return_exceptions=True)
