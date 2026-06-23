"""Tests for the opt-in local folder watcher service."""

import asyncio
from pathlib import Path


async def test_watcher_start_stop_status(tmp_path: Path) -> None:
    """Watcher status moves through idle -> running -> idle."""
    from app.services.watcher import WatcherService

    service = WatcherService(folder_path=tmp_path, on_change=lambda _: None)

    assert service.status().state == "idle"
    service.start()
    assert service.status().state == "running"
    service.stop()
    assert service.status().state == "idle"


async def test_watcher_debounces_supported_file_changes(tmp_path: Path) -> None:
    """Supported file changes trigger exactly one debounced callback."""
    from app.services.watcher import WatcherService

    changed: list[Path] = []
    service = WatcherService(
        folder_path=tmp_path,
        on_change=lambda path: changed.append(path),
        debounce_seconds=0,
    )
    note = tmp_path / "notes.md"
    note.write_text("# Note", encoding="utf-8")

    await service.handle_path_changed(note)
    await service.handle_path_changed(tmp_path / "ignored.txt")

    assert changed == [note]
    assert service.status().last_event_path == str(note)


async def test_watcher_poll_once_detects_changed_supported_files(
    tmp_path: Path,
) -> None:
    """Polling snapshots mtimes and dispatches supported file changes."""
    from app.services.watcher import WatcherService

    changed: list[Path] = []
    service = WatcherService(
        folder_path=tmp_path,
        on_change=lambda path: changed.append(path),
        debounce_seconds=0,
    )
    note = tmp_path / "notes.md"
    ignored = tmp_path / "ignored.txt"
    note.write_text("# Before", encoding="utf-8")
    ignored.write_text("before", encoding="utf-8")

    service.start()
    note.write_text("# After", encoding="utf-8")
    ignored.write_text("after", encoding="utf-8")

    await service.poll_once()

    assert changed == [note]
    assert service.status().last_event_path == str(note)


async def test_watcher_poll_once_detects_deleted_supported_files(
    tmp_path: Path,
) -> None:
    """Polling dispatches deleted supported paths so raw indexes can refresh."""
    from app.services.watcher import WatcherService

    changed: list[Path] = []
    service = WatcherService(
        folder_path=tmp_path,
        on_change=lambda path: changed.append(path),
        debounce_seconds=0,
    )
    note = tmp_path / "notes.md"
    note.write_text("# Before", encoding="utf-8")

    service.start()
    note.unlink()

    await service.poll_once()

    assert changed == [note]
    assert service.status().last_event_path == str(note)


async def test_watcher_poll_once_coalesces_multiple_changes_into_one_callback(
    tmp_path: Path,
) -> None:
    """One poll should dispatch every changed supported file in stable order."""
    from app.services.watcher import WatcherService

    changed: list[Path] = []
    service = WatcherService(
        folder_path=tmp_path,
        on_change=lambda path: changed.append(path),
        debounce_seconds=0,
    )
    first = tmp_path / "a.md"
    second = tmp_path / "b.md"
    first.write_text("# A1", encoding="utf-8")
    second.write_text("# B1", encoding="utf-8")

    service.start()
    first.write_text("# A2", encoding="utf-8")
    second.write_text("# B2", encoding="utf-8")

    await service.poll_once()

    assert changed == [first, second]


def test_watcher_supported_files_skips_inaccessible_paths(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """One restricted path should not crash the watcher scan."""
    from app.services.watcher import WatcherService

    good = tmp_path / "good.md"
    bad = tmp_path / "bad.md"
    good.write_text("# Good", encoding="utf-8")
    bad.write_text("# Bad", encoding="utf-8")
    original_is_file = Path.is_file

    def flaky_is_file(path: Path) -> bool:
        if path == bad:
            raise PermissionError("restricted")
        return original_is_file(path)

    monkeypatch.setattr(Path, "is_file", flaky_is_file)
    service = WatcherService(folder_path=tmp_path, on_change=lambda _: None)

    assert service._supported_files() == [good]


async def test_watcher_poll_once_dispatches_batch_concurrently(
    tmp_path: Path,
) -> None:
    """A batch of file changes should debounce and process in parallel."""
    from app.services.watcher import WatcherService

    started: list[Path] = []
    release = asyncio.Event()

    async def on_change(path: Path) -> None:
        started.append(path)
        if len(started) == 2:
            release.set()
        await release.wait()

    service = WatcherService(
        folder_path=tmp_path,
        on_change=on_change,
        debounce_seconds=0,
    )
    first = tmp_path / "a.md"
    second = tmp_path / "b.md"
    first.write_text("# A1", encoding="utf-8")
    second.write_text("# B1", encoding="utf-8")

    service.start()
    first.write_text("# A2", encoding="utf-8")
    second.write_text("# B2", encoding="utf-8")

    await asyncio.wait_for(service.poll_once(), timeout=1)

    assert started == [first, second]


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
        on_change=lambda _: None,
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
        on_change=lambda _: None,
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
        on_change=lambda _: None,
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
