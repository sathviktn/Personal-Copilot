"""Tests for the opt-in local folder watcher service."""

import asyncio
from pathlib import Path


async def test_watcher_start_stop_status(tmp_path: Path) -> None:
    """Watcher status moves through idle -> running -> idle."""
    from app.services.watcher import WatcherService

    service = WatcherService(folder_path=tmp_path, on_batch=lambda _: None)

    assert service.status().state == "idle"
    service.start()
    assert service.status().state == "running"
    service.stop()
    assert service.status().state == "idle"


class FakeClock:
    """Manually advanced monotonic clock so debounce tests never sleep."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_watcher_poll_once_detects_changed_supported_files(
    tmp_path: Path,
) -> None:
    """Polling snapshots mtimes and dispatches supported file changes."""
    from app.services.watcher import WatcherService

    batches: list[list[Path]] = []
    service = WatcherService(
        folder_path=tmp_path,
        on_batch=batches.append,
        debounce_seconds=0,
    )
    note = tmp_path / "notes.md"
    ignored = tmp_path / "ignored.log"
    note.write_text("# Before", encoding="utf-8")
    ignored.write_text("before", encoding="utf-8")

    service.start()
    note.write_text("# After", encoding="utf-8")
    ignored.write_text("after", encoding="utf-8")

    await service.poll_once()

    assert batches == [[note]]
    assert service.status().last_event_path == str(note)


async def test_watcher_poll_once_detects_deleted_supported_files(
    tmp_path: Path,
) -> None:
    """Polling dispatches deleted supported paths so raw indexes can refresh."""
    from app.services.watcher import WatcherService

    batches: list[list[Path]] = []
    service = WatcherService(
        folder_path=tmp_path,
        on_batch=batches.append,
        debounce_seconds=0,
    )
    note = tmp_path / "notes.md"
    note.write_text("# Before", encoding="utf-8")

    service.start()
    note.unlink()

    await service.poll_once()

    assert batches == [[note]]
    assert service.status().last_event_path == str(note)


async def test_bulk_change_of_50_files_dispatches_one_batch(tmp_path: Path) -> None:
    """#36: a bulk edit/move triggers ONE batched callback, not N."""
    from app.services.watcher import WatcherService

    batches: list[list[Path]] = []
    files = [tmp_path / f"note-{i:02d}.md" for i in range(50)]
    for f in files:
        f.write_text("v1", encoding="utf-8")
    service = WatcherService(
        folder_path=tmp_path, on_batch=batches.append, debounce_seconds=0
    )

    service.start()
    for f in files:
        f.write_text("v2 longer", encoding="utf-8")
    await service.poll_once()

    assert len(batches) == 1
    assert batches[0] == sorted(files)


async def test_changes_across_polls_coalesce_until_folder_is_quiet(
    tmp_path: Path,
) -> None:
    """Changes spread over several polls flush together once quiet for debounce.

    Models a slow bulk copy: files keep landing on each poll, so nothing is
    dispatched until a poll finds no new changes for ``debounce_seconds``.
    """
    import os

    from app.services.watcher import WatcherService

    clock = FakeClock()
    batches: list[list[Path]] = []
    service = WatcherService(
        folder_path=tmp_path,
        on_batch=batches.append,
        debounce_seconds=1.0,
        clock=clock,
    )
    service.start()

    first = tmp_path / "a.md"
    first.write_text("a", encoding="utf-8")
    await service.poll_once()  # t=0: change seen, timer starts
    clock.now = 0.6
    second = tmp_path / "b.md"
    second.write_text("b", encoding="utf-8")
    os.utime(second, (5, 5))  # distinct mtime regardless of fs resolution
    await service.poll_once()  # t=0.6: another change, timer restarts
    clock.now = 1.2
    await service.poll_once()  # quiet for only 0.6s: still pending
    assert batches == []

    clock.now = 1.7
    await service.poll_once()  # quiet for 1.1s >= 1.0: flush once
    clock.now = 5.0
    await service.poll_once()  # nothing pending: no extra callback

    assert batches == [[first, second]]


async def test_watcher_awaits_async_batch_callback(tmp_path: Path) -> None:
    """An async on_batch is awaited (the API passes a coroutine function)."""
    from app.services.watcher import WatcherService

    handled: list[list[Path]] = []

    async def on_batch(paths: list[Path]) -> None:
        await asyncio.sleep(0)
        handled.append(paths)

    note = tmp_path / "a.md"
    note.write_text("1", encoding="utf-8")
    service = WatcherService(
        folder_path=tmp_path, on_batch=on_batch, debounce_seconds=0
    )
    service.start()
    note.write_text("22", encoding="utf-8")

    await asyncio.wait_for(service.poll_once(), timeout=1)

    assert handled == [[note]]


async def test_watcher_does_not_poll_when_stopped(tmp_path: Path) -> None:
    """A stopped watcher neither scans nor dispatches."""
    from app.services.watcher import WatcherService

    batches: list[list[Path]] = []
    service = WatcherService(
        folder_path=tmp_path, on_batch=batches.append, debounce_seconds=0
    )
    service.start()
    service.stop()
    (tmp_path / "new.md").write_text("x", encoding="utf-8")

    await service.poll_once()

    assert batches == []


def test_watcher_supported_files_does_not_stat_each_candidate(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Directory walking should not call `Path.is_file()` for every candidate."""
    from app.services.watcher import WatcherService

    good = tmp_path / "good.md"
    good.write_text("# Good", encoding="utf-8")

    def fail_is_file(path: Path) -> bool:
        raise AssertionError("os.walk file names should avoid Path.is_file")

    monkeypatch.setattr(Path, "is_file", fail_is_file)
    service = WatcherService(folder_path=tmp_path, on_batch=lambda _: None)

    assert service._supported_files() == [good]


async def test_watcher_ignores_hidden_files_and_directories(tmp_path: Path) -> None:
    """Hidden vault metadata should not be scanned or dispatched."""
    from app.services.watcher import WatcherService

    visible = tmp_path / "notes.md"
    hidden_file = tmp_path / ".secret.md"
    hidden_dir = tmp_path / ".obsidian"
    hidden_nested = hidden_dir / "state.md"
    visible.write_text("# Visible", encoding="utf-8")
    hidden_file.write_text("# Hidden", encoding="utf-8")
    hidden_dir.mkdir()
    hidden_nested.write_text("# Hidden state", encoding="utf-8")

    service = WatcherService(
        folder_path=tmp_path,
        on_batch=lambda _: None,
        debounce_seconds=0,
    )

    assert service._supported_files() == [visible]


def test_watcher_scan_ignores_files_deleted_before_stat(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Concurrent deletes during scan should not fail the watcher."""
    from app.services.watcher import WatcherService

    vanished = tmp_path / "vanished.md"
    service = WatcherService(
        folder_path=tmp_path,
        on_batch=lambda _: None,
        debounce_seconds=0,
    )
    original_exists = Path.exists
    original_stat = Path.stat

    def fake_exists(path: Path) -> bool:
        if path == vanished:
            return True
        return original_exists(path)

    def fake_stat(path: Path):
        if path == vanished:
            raise FileNotFoundError
        return original_stat(path)

    monkeypatch.setattr(service, "_supported_files", lambda: [vanished])
    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(Path, "stat", fake_stat)

    assert service._scan_files() == {}


def test_watcher_scan_ignores_other_stat_os_errors(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Permission and transient filesystem errors should not stop polling."""
    from app.services.watcher import WatcherService

    restricted = tmp_path / "restricted.md"
    service = WatcherService(
        folder_path=tmp_path,
        on_batch=lambda _: None,
        debounce_seconds=0,
    )
    original_exists = Path.exists
    original_stat = Path.stat

    def fake_exists(path: Path) -> bool:
        if path == restricted:
            return True
        return original_exists(path)

    def fake_stat(path: Path):
        if path == restricted:
            raise PermissionError("restricted")
        return original_stat(path)

    monkeypatch.setattr(service, "_supported_files", lambda: [restricted])
    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(Path, "stat", fake_stat)

    assert service._scan_files() == {}


async def test_paths_the_batch_returns_are_retried_on_a_later_poll(
    tmp_path: Path,
) -> None:
    """#264: a path ``on_batch`` hands back stays pending and is retried after
    the debounce window, without another edit; one that is handled is not."""
    from app.services.watcher import WatcherService

    clock = FakeClock()
    batches: list[list[Path]] = []
    answers = [[], None]  # popped from the end: skip once, then handled

    def on_batch(paths: list[Path]) -> list[Path] | None:
        batches.append(paths)
        return paths if answers.pop() is None else []

    note = tmp_path / "a.md"
    note.write_text("1", encoding="utf-8")
    service = WatcherService(
        folder_path=tmp_path, on_batch=on_batch, debounce_seconds=1.0, clock=clock
    )
    service.start()
    note.write_text("22", encoding="utf-8")

    await service.poll_once()  # change seen; folder not quiet yet
    clock.now = 1.0
    await service.poll_once()  # flush: the batch skips the path
    await service.poll_once()  # retry waits for the debounce window again
    assert batches == [[note]]
    clock.now = 2.0
    await service.poll_once()  # retried without another edit
    clock.now = 10.0
    await service.poll_once()  # handled: nothing left to retry

    assert batches == [[note], [note]]
