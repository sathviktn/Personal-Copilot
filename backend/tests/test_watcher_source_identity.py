"""The watcher handles a source's file as that source's file (#260).

The watcher watches one folder (normally ``DOCS_FOLDER``); sources are
folders inside it. Before #260 a change to ``<docs>/probe/garage.md`` was
indexed again as ``probe/garage.md`` with no source, beside the source's
own ``garage.md`` row, which kept the old text; a delete then forgot only
the watcher's copy, so the deleted file stayed answerable.

These tests run the real pipeline against the test Postgres with fake
embeddings and temp folders:

* the issue's reproduction ends with one row holding the new text under the
  source's id, and none after the delete;
* ownerless duplicates written before the fix are removed;
* a file outside every source keeps the documented behaviour;
* nested sources resolve to the innermost;
* an event for a source that is syncing or being deleted writes nothing,
  and the watcher's own claim never hides a sync that started meanwhile;
* the start-up reconciliation covers sources inside the watched folder.
"""

from pathlib import Path

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from tests.eval.test_golden_set_fast import HashEmbeddings
from tests.test_forget_deleted_files import _add_and_sync, _rows, _vault, _wipe

OLD = "The garage door code is 9052."
NEW = "The garage door code is 7730."


@pytest.fixture
def client(require_db) -> TestClient:
    """App client against the migrated test database."""
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(autouse=True)
async def _clean(require_db, monkeypatch: pytest.MonkeyPatch):
    """Empty index, no live progress, fake embeddings, no wiki compiles."""
    import app.api.sources as sources_api
    import app.api.wiki as wiki_api
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: HashEmbeddings())
    monkeypatch.setattr(wiki_api, "_schedule_wiki_compile", lambda **_: None)
    sources_api._source_progress.clear()
    await _wipe()
    yield
    await _wipe()
    sources_api._source_progress.clear()


async def _event(docs: Path, *paths: Path) -> None:
    """Hand one settled batch to the watcher watching ``docs``."""
    import app.api.watcher as watcher_api

    await watcher_api._watcher_ingest(list(paths), folder_path=docs.resolve())


def _docs_with_probe(tmp_path: Path) -> tuple[Path, Path]:
    """``<docs>/probe/garage.md`` saying the old code."""
    docs = tmp_path / "workspace"
    probe = _vault(docs, "probe", {"garage.md": OLD})
    return docs, probe


async def test_reproduction_edit_then_delete_inside_a_source(
    client: TestClient, tmp_path: Path
) -> None:
    """One row with the new text under the source, then none after the delete."""
    import app.api.sources as sources_api

    docs, probe = _docs_with_probe(tmp_path)
    source_id = await _add_and_sync(client, "Probe", probe)

    (probe / "garage.md").write_text(NEW, encoding="utf-8")
    await _event(docs, probe / "garage.md")

    assert await _rows() == [("garage.md", source_id, NEW)]
    assert source_id not in sources_api._source_progress  # claim released

    (probe / "garage.md").unlink()
    await _event(docs, probe / "garage.md")

    assert await _rows() == []


async def test_ownerless_duplicate_from_before_the_fix_is_removed(
    client: TestClient, tmp_path: Path
) -> None:
    """An un-owned ``probe/garage.md`` row goes when the source file is handled."""
    from app.services.ingestion import IngestService

    docs, probe = _docs_with_probe(tmp_path)
    source_id = await _add_and_sync(client, "Probe", probe)
    # What the watcher wrote before #260: DOCS_FOLDER-relative, no source.
    await IngestService().ingest_local_path(docs.resolve(), probe / "garage.md")
    assert ("probe/garage.md", None, OLD) in await _rows()

    (probe / "garage.md").write_text(NEW, encoding="utf-8")
    await _event(docs, probe / "garage.md")

    assert await _rows() == [("garage.md", source_id, NEW)]


async def test_file_outside_every_source_is_indexed_relative_to_the_watched_folder(
    client: TestClient, tmp_path: Path
) -> None:
    """Documented behaviour: path relative to DOCS_FOLDER, no source id."""
    docs, probe = _docs_with_probe(tmp_path)
    await _add_and_sync(client, "Probe", probe)
    loose = docs / "loose.md"
    loose.write_text("A loose note.", encoding="utf-8")

    await _event(docs, loose)

    assert ("loose.md", None, "A loose note.") in await _rows()
    loose.unlink()
    await _event(docs, loose)
    assert all(path != "loose.md" for path, _, _ in await _rows())


async def test_a_sibling_folder_with_a_shared_prefix_is_not_the_source(
    client: TestClient, tmp_path: Path
) -> None:
    """``probe2/x.md`` is not inside source ``probe`` (folders, not strings)."""
    docs, probe = _docs_with_probe(tmp_path)
    await _add_and_sync(client, "Probe", probe)
    other = _vault(docs, "probe2", {"x.md": "Other note."})

    await _event(docs, other / "x.md")

    assert ("probe2/x.md", None, "Other note.") in await _rows()


async def test_nested_sources_resolve_to_the_innermost(
    client: TestClient, tmp_path: Path
) -> None:
    """The longest matching source folder owns the event."""
    docs = tmp_path / "workspace"
    outer = _vault(docs, "outer", {"inner/x.md": OLD})
    inner = outer / "inner"
    outer_id = await _add_and_sync(client, "Outer", outer)
    inner_id = await _add_and_sync(client, "Inner", inner)

    (inner / "x.md").write_text(NEW, encoding="utf-8")
    await _event(docs, inner / "x.md")

    assert await _rows(source_id=inner_id) == [("x.md", inner_id, NEW)]
    # The outer source's own copy is refreshed by its next sync, not here.
    assert await _rows(source_id=outer_id) == [("inner/x.md", outer_id, OLD)]
    assert all(owner is not None for _, owner, _ in await _rows())


@pytest.mark.parametrize("state", ["running", "deleting"])
async def test_event_for_a_busy_source_writes_nothing(
    client: TestClient, tmp_path: Path, state: str
) -> None:
    """A syncing or deleting source is left to that job; no row is written beside it."""
    import app.api.sources as sources_api

    docs, probe = _docs_with_probe(tmp_path)
    source_id = await _add_and_sync(client, "Probe", probe)
    sources_api._progress_store(source_id).reset(state=state)

    (probe / "garage.md").write_text(NEW, encoding="utf-8")
    await _event(docs, probe / "garage.md")

    assert await _rows() == [("garage.md", source_id, OLD)]
    assert sources_api._source_progress[source_id]["state"] == state


async def test_sources_are_claimed_while_the_watcher_writes(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delete gets 409 mid-write, the admin guard sees it, and a sync that
    started meanwhile keeps its own claim when the watcher finishes."""
    import app.api.admin as admin_api
    import app.api.sources as sources_api
    from app.services.ingestion import IngestService

    docs, probe = _docs_with_probe(tmp_path)
    source_id = await _add_and_sync(client, "Probe", probe)
    seen: dict[str, object] = {}
    real_ingest = IngestService.ingest_local_path

    async def observing_ingest(self, *args, **kwargs):
        seen["delete"] = client.delete(f"/sources/{source_id}").status_code
        seen["jobs"] = admin_api._running_jobs()
        # A source sync starting now takes the store over (see _run_source_sync).
        sources_api._progress_store(source_id).reset(state="running")
        return await real_ingest(self, *args, **kwargs)

    monkeypatch.setattr(IngestService, "ingest_local_path", observing_ingest)
    (probe / "garage.md").write_text(NEW, encoding="utf-8")
    await _event(docs, probe / "garage.md")

    assert seen["delete"] == 409
    assert "source sync" in seen["jobs"]
    assert sources_api._source_progress[source_id]["state"] == "running"


async def test_start_up_reconcile_covers_sources_inside_the_watched_folder(
    client: TestClient, tmp_path: Path
) -> None:
    """Watching DOCS_FOLDER forgets files deleted from a source folder inside it."""
    import app.api.watcher as watcher_api

    docs = tmp_path / "workspace"
    probe = _vault(docs, "probe", {"a.md": OLD, "b.md": NEW})
    source_id = await _add_and_sync(client, "Probe", probe)
    (probe / "b.md").unlink()

    await watcher_api._reconcile_watched_folder(docs.resolve())

    assert {p for p, _, _ in await _rows(source_id=source_id)} == {"a.md"}


async def test_start_up_reconcile_skips_a_busy_source(
    client: TestClient, tmp_path: Path
) -> None:
    """A syncing source is not reconciled under its running sync."""
    import app.api.sources as sources_api
    import app.api.watcher as watcher_api

    docs = tmp_path / "workspace"
    probe = _vault(docs, "probe", {"a.md": OLD, "b.md": NEW})
    source_id = await _add_and_sync(client, "Probe", probe)
    (probe / "b.md").unlink()
    sources_api._progress_store(source_id).reset(state="running")

    assert await watcher_api._reconcile_watched_folder(docs.resolve()) == []
    assert {p for p, _, _ in await _rows(source_id=source_id)} == {"a.md", "b.md"}


async def test_change_skipped_during_a_sync_is_indexed_after_it_ends(
    client: TestClient, tmp_path: Path
) -> None:
    """#264: the poll loop retries a change the busy source skipped, so it is
    indexed once the sync is over, with no further edit to the file."""
    import os

    import app.api.sources as sources_api
    import app.api.watcher as watcher_api
    from app.services.watcher import WatcherService

    docs, probe = _docs_with_probe(tmp_path)
    source_id = await _add_and_sync(client, "Probe", probe)
    watched = docs.resolve()
    service = WatcherService(
        folder_path=watched,
        on_batch=lambda paths: watcher_api._watcher_ingest(paths, watched),
        debounce_seconds=0,
    )
    service.start()
    # A sync of the source is running and has already read garage.md.
    sources_api._progress_store(source_id).reset(state="running")
    garage = probe / "garage.md"
    garage.write_text(NEW, encoding="utf-8")
    os.utime(garage, (1, 1))  # a different mtime from the snapshot

    await service.poll_once()
    assert await _rows() == [("garage.md", source_id, OLD)]

    sources_api._source_progress.pop(source_id)  # the sync ended
    await service.poll_once()

    assert await _rows() == [("garage.md", source_id, NEW)]
