"""Local folder watcher service.

Phase 2 starts watching after a successful local-folder ingest rather
than at app boot. This service stores a simple mtime snapshot and
exposes ``poll_once`` so FastAPI can run a small background polling loop
without adding a platform-specific filesystem observer dependency.

Debounce is *coalescing* (#36): changed paths accumulate in a pending set
across polls and are handed to ``on_batch`` as ONE list once the folder
has been quiet for ``debounce_seconds``. A bulk copy/move of 50 files is
therefore one batch job, not 50 sleeping tasks and 50 re-ingests. The
clock is injectable so tests can drive time without sleeping.

A folder that cannot be listed (unmounted, renamed, unreadable) is an
error, never "every file was deleted" (#175): the scan raises, ``poll_once``
marks the watcher failed, and no batch is dispatched.
"""

import asyncio
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# Shared with the connector and the upload endpoint — one definition
# of "ingestable file" across the whole app.
from app.connectors.local_folder import (  # noqa: E402
    SUPPORTED_SUFFIXES,
    raise_walk_error,
)


@dataclass
class WatcherStatus:
    """Serializable watcher state snapshot."""

    state: str = "idle"
    folder_path: str | None = None
    last_event_path: str | None = None
    error: str | None = None


class WatcherService:
    """Small watcher state machine that dispatches debounced change batches."""

    def __init__(
        self,
        folder_path: Path,
        on_batch: Callable[[list[Path]], object],
        debounce_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create an idle watcher.

        Args:
            folder_path: Folder to scan recursively.
            on_batch: Called with every changed/deleted supported path once
                changes settle; may be sync or async. It may return a list
                of paths it skipped; those are retried on a later poll.
            debounce_seconds: Quiet period required before a batch flushes.
                ``0`` flushes on the same poll that saw the changes.
            clock: Monotonic time source (injectable for tests).
        """
        self.folder_path = Path(folder_path)
        self.on_batch = on_batch
        self.debounce_seconds = debounce_seconds
        self._clock = clock
        self._status = WatcherStatus(folder_path=str(self.folder_path))
        self._seen: dict[Path, float] = {}
        # Insertion-ordered set of paths waiting for the folder to settle.
        self._pending: dict[Path, None] = {}
        self._last_change_at: float | None = None

    def start(self) -> WatcherStatus:
        """Mark the watcher running and snapshot the current files.

        A folder that cannot be listed leaves the watcher in ``error``.
        """
        self._status.state = "running"
        self._status.error = None
        try:
            self.snapshot()
        except OSError as exc:
            self.mark_error(str(exc))
        return self.status()

    def stop(self) -> WatcherStatus:
        """Mark the watcher idle. Safe to call repeatedly."""
        self._status.state = "idle"
        return self.status()

    def status(self) -> WatcherStatus:
        """Return a copy of the current watcher status."""
        return WatcherStatus(
            state=self._status.state,
            folder_path=self._status.folder_path,
            last_event_path=self._status.last_event_path,
            error=self._status.error,
        )

    def snapshot(self) -> None:
        """Record current supported files and mtimes without dispatching."""
        self._seen = self._scan_files()

    async def poll_once(self) -> None:
        """Scan once, queue changed/deleted paths, flush the batch if settled."""
        if self._status.state != "running":
            return
        try:
            current = await asyncio.to_thread(self._scan_files)
        except OSError as exc:
            self.mark_error(str(exc))
            return
        changed = [p for p, mtime in current.items() if self._seen.get(p) != mtime]
        deleted = [p for p in self._seen if p not in current]
        self._seen = current
        if changed or deleted:
            self._pending.update(dict.fromkeys(changed + deleted))
            # Any new change restarts the quiet-period timer.
            self._last_change_at = self._clock()
        await self._flush_if_settled()

    async def _flush_if_settled(self) -> None:
        """Hand every pending path to ``on_batch`` once the folder is quiet."""
        if not self._pending or self._last_change_at is None:
            return
        if self._clock() - self._last_change_at < self.debounce_seconds:
            return
        batch = sorted(self._pending)
        # Clear before dispatch: a failing batch is logged by the callback,
        # not retried forever on every poll.
        self._pending.clear()
        self._last_change_at = None
        self._status.last_event_path = str(batch[-1])
        result = self.on_batch(batch)
        if asyncio.iscoroutine(result):
            result = await result
        self._retry_later(result)

    def _retry_later(self, skipped: object) -> None:
        """Queue again the paths a batch handed back as not handled yet (#264).

        ``on_batch`` returns the paths it skipped, e.g. a file whose source
        was syncing: the sync may already have read the old text, so the
        change must not be dropped. They wait one more debounce window and
        go out with the next flush, from a later poll, never in a loop.
        Anything that is not a list (``None``) means "all handled".
        """
        if not isinstance(skipped, list) or not skipped:
            return
        self._pending.update(dict.fromkeys(skipped))
        self._last_change_at = self._clock()

    def mark_error(self, error: str) -> None:
        """Mark the watcher failed so status callers can surface the issue."""
        self._status.state = "error"
        self._status.error = error

    def _scan_files(self) -> dict[Path, float]:
        """Blocking helper that snapshots supported files and mtimes."""
        mtimes: dict[Path, float] = {}
        for path in self._supported_files():
            try:
                mtimes[path] = path.stat().st_mtime
            except OSError:
                continue
        return mtimes

    def _supported_files(self) -> list[Path]:
        """Return supported files under the watched folder in stable order.

        Raises:
            OSError: The folder, or a folder inside it, cannot be listed.
                Returning ``[]`` here would report every file as deleted.
        """
        results: list[Path] = []
        for root, dirs, files in os.walk(self.folder_path, onerror=raise_walk_error):
            dirs[:] = [directory for directory in dirs if not directory.startswith(".")]
            for file_name in files:
                if file_name.startswith("."):
                    continue
                path = Path(root) / file_name
                if path.suffix.lower() in SUPPORTED_SUFFIXES:
                    results.append(path)
        return sorted(results)
