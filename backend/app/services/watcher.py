"""Local folder watcher service.

Phase 2 starts watching after a successful local-folder ingest rather
than at app boot. This service stores a simple mtime snapshot and
exposes ``poll_once`` so FastAPI can run a small background polling loop
without adding a platform-specific filesystem observer dependency.
"""

import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# Shared with the connector and the upload endpoint — one definition
# of "ingestable file" across the whole app.
from app.connectors.local_folder import SUPPORTED_SUFFIXES  # noqa: E402


@dataclass
class WatcherStatus:
    """Serializable watcher state snapshot."""

    state: str = "idle"
    folder_path: str | None = None
    last_event_path: str | None = None
    error: str | None = None


class WatcherService:
    """Small watcher state machine with debounced per-file change handling."""

    def __init__(
        self,
        folder_path: Path,
        on_change: Callable[[Path], object],
        debounce_seconds: float = 1.0,
    ) -> None:
        self.folder_path = Path(folder_path)
        self.on_change = on_change
        self.debounce_seconds = debounce_seconds
        self._status = WatcherStatus(folder_path=str(self.folder_path))
        self._seen: dict[Path, float] = {}

    def start(self) -> WatcherStatus:
        """Mark the watcher running and snapshot the current files."""
        self._status.state = "running"
        self._status.error = None
        self.snapshot()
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

    async def handle_path_changed(self, path: Path) -> None:
        """Debounce and process one changed path if it is supported."""
        path = Path(path)
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            return
        if self.debounce_seconds > 0:
            await asyncio.sleep(self.debounce_seconds)
        self._status.last_event_path = str(path)
        result = self.on_change(path)
        if asyncio.iscoroutine(result):
            await result

    def snapshot(self) -> None:
        """Record current supported files and mtimes without dispatching."""
        self._seen = self._scan_files()

    async def poll_once(self) -> None:
        """Scan once and dispatch files whose mtimes changed since snapshot."""
        if self._status.state != "running":
            return
        try:
            current = await asyncio.to_thread(self._scan_files)
            changed = [
                path
                for path, mtime in current.items()
                if self._seen.get(path) != mtime
            ]
            deleted = [path for path in self._seen if path not in current]
            self._seen = current
            for path in changed + deleted:
                await self.handle_path_changed(path)
        except OSError as exc:
            self.mark_error(str(exc))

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
        """Return supported files under the watched folder in stable order."""
        if not self.folder_path.exists():
            return []
        results: list[Path] = []
        try:
            for root, dirs, files in os.walk(self.folder_path):
                dirs[:] = [
                    directory for directory in dirs if not directory.startswith(".")
                ]
                for file_name in files:
                    if file_name.startswith("."):
                        continue
                    path = Path(root) / file_name
                    if path.suffix.lower() in SUPPORTED_SUFFIXES:
                        results.append(path)
        except OSError:
            return []
        return sorted(results)
