"""A document deleted from disk must leave the index (#175).

Before #175 a source sync only *added or replaced* chunks: a file removed
from the folder kept its raw chunks, its compiled wiki page, and stayed
answerable in chat, while the source row's counts (taken from the files
ingested this run) claimed it was gone. These tests drive the real
pipeline against the test Postgres with fake embeddings and temp folders:

* a sync reconciles the source against the folder, scoped by ``source_id``;
* the wiki page compiled from a removed file goes in the same transaction
  and the wiki reports itself stale until recompiled;
* a missing or unreadable folder deletes nothing and errors the source;
* the watcher reconciles once on start;
* end to end, the deleted file's answer becomes the refusal.
"""

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from langchain_core.messages import BaseMessage

from tests.eval.test_golden_set_fast import HashEmbeddings

# monkeypatch targets: the production wiring builds these (#255).
ANSWERER_TARGET = "app.services.rag_service.OllamaAnswerer"

GYM_PLAN = "Current squat working weight is 92.5 kg for five sets of five."
BIO = "Robin builds Personal Copilot, a local-first assistant."


@pytest.fixture
def client(require_db) -> TestClient:
    """App client against the migrated test database."""
    from app.main import app

    return TestClient(app)


@pytest_asyncio.fixture(autouse=True)
async def _clean(require_db, monkeypatch: pytest.MonkeyPatch):
    """Empty chunks + sources around each test; fake embeddings throughout."""
    import app.services.ingestion as ingestion_module

    monkeypatch.setattr(ingestion_module, "get_embeddings", lambda: HashEmbeddings())
    await _wipe()
    yield
    await _wipe()


async def _wipe() -> None:
    """Delete every chunk and source row."""
    from sqlalchemy import delete

    from app.core.database import AsyncSessionLocal, init_db
    from app.models.chunk import ChunkRecord
    from app.models.source import SourceRecord

    await init_db()
    async with AsyncSessionLocal() as session:
        await session.execute(delete(ChunkRecord))
        await session.execute(delete(SourceRecord))
        await session.commit()


def _vault(root: Path, name: str, files: dict[str, str]) -> Path:
    """Create a folder holding ``files`` (relative path -> text)."""
    vault = root / name
    for relative, text in files.items():
        target = vault / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    vault.mkdir(exist_ok=True)
    return vault


async def _add_and_sync(client: TestClient, label: str, vault: Path) -> str:
    """Register ``vault`` as a source and run its first sync; return its id."""
    import app.api.sources as sources_api

    created = client.post(
        "/sources",
        json={"label": label, "source": {"type": "local", "folder_path": str(vault)}},
    ).json()
    await sources_api._run_source_sync(created["id"])
    return created["id"]


async def _resync(source_id: str) -> None:
    """Run one more sync of an existing source, awaited."""
    import app.api.sources as sources_api

    await sources_api._run_source_sync(source_id)


async def _rows(
    namespace: str = "raw", source_id: str | None = None
) -> list[tuple[str, str | None, str]]:
    """Return ``(file_path, source_id, content)`` for chunks in ``namespace``."""
    from sqlalchemy import select

    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord

    stmt = select(ChunkRecord).where(ChunkRecord.namespace == namespace)
    if source_id is not None:
        stmt = stmt.where(ChunkRecord.source_id == UUID(source_id))
    async with AsyncSessionLocal() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return [
        (row.file_path, str(row.source_id) if row.source_id else None, row.content)
        for row in rows
    ]


def _source(client: TestClient, source_id: str) -> dict:
    """The source's dashboard summary."""
    return next(
        s for s in client.get("/sources").json()["sources"] if s["id"] == source_id
    )


# --- 1. delete -> sync -> gone, counts match the index ----------------------


async def test_sync_removes_chunks_of_a_file_deleted_from_the_folder(
    client: TestClient, tmp_path: Path
) -> None:
    """The reported bug: b.md deleted on disk must leave the index on re-sync."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "b.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    assert {path for path, _, _ in await _rows()} == {"a.md", "b.md"}

    (vault / "b.md").unlink()
    await _resync(source_id)

    rows = await _rows(source_id=source_id)
    assert {path for path, _, _ in rows} == {"a.md"}
    summary = _source(client, source_id)
    assert summary["status"] == "done"
    assert summary["documents"] == 1
    assert summary["chunks"] == len(rows)


async def test_renamed_file_keeps_only_its_new_path(
    client: TestClient, tmp_path: Path
) -> None:
    """A rename is a delete plus an add: the old path must not linger."""
    vault = _vault(tmp_path, "notes", {"old-name.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)

    (vault / "old-name.md").rename(vault / "new-name.md")
    await _resync(source_id)

    assert {path for path, _, _ in await _rows()} == {"new-name.md"}


async def test_file_no_longer_ingestible_counts_as_removed(
    client: TestClient, tmp_path: Path
) -> None:
    """Moved into a hidden folder or renamed to an unsupported type = gone."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "b.md": GYM_PLAN, "c.md": "c"})
    source_id = await _add_and_sync(client, "Notes", vault)

    (vault / ".trash").mkdir()
    (vault / "b.md").rename(vault / ".trash" / "b.md")
    (vault / "c.md").rename(vault / "c.bak")
    await _resync(source_id)

    assert {path for path, _, _ in await _rows()} == {"a.md"}


async def test_empty_but_existing_folder_means_everything_was_deleted(
    client: TestClient, tmp_path: Path
) -> None:
    """An existing folder with no documents is a legitimate empty source."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "sub/b.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)

    (vault / "a.md").unlink()
    (vault / "sub" / "b.md").unlink()
    await _resync(source_id)

    assert await _rows() == []
    summary = _source(client, source_id)
    assert (summary["status"], summary["documents"], summary["chunks"]) == (
        "done",
        0,
        0,
    )


# --- 2. scoping: other sources and chat uploads are never touched -----------


async def test_two_sources_with_the_same_relative_path_stay_independent(
    client: TestClient, tmp_path: Path
) -> None:
    """Both sources hold ``notes.md``: syncing or reconciling one leaves the other."""
    vault_a = _vault(tmp_path, "a", {"notes.md": "Alpha vault notes."})
    vault_b = _vault(tmp_path, "b", {"notes.md": "Bravo vault notes."})
    source_a = await _add_and_sync(client, "A", vault_a)
    source_b = await _add_and_sync(client, "B", vault_b)

    # Syncing B must not have replaced A's notes.md (same relative path).
    assert [c for _, _, c in await _rows(source_id=source_a)] == ["Alpha vault notes."]

    (vault_a / "notes.md").unlink()
    await _resync(source_a)

    assert await _rows(source_id=source_a) == []
    assert [c for _, _, c in await _rows(source_id=source_b)] == ["Bravo vault notes."]
    assert _source(client, source_b)["documents"] == 1


async def test_reconcile_never_touches_chunks_without_a_source(
    client: TestClient, tmp_path: Path
) -> None:
    """Chat uploads and one-off ``/ingest`` rows (``source_id`` NULL) survive."""
    from app.services.ingestion import IngestService

    upload = _vault(tmp_path, "upload", {"notes.md": "Uploaded in chat."})
    await IngestService().ingest_folder(upload)
    vault = _vault(tmp_path, "notes", {"notes.md": "Source copy."})
    source_id = await _add_and_sync(client, "Notes", vault)

    (vault / "notes.md").unlink()
    await _resync(source_id)

    assert await _rows() == [("notes.md", None, "Uploaded in chat.")]


# --- 3. wiki ----------------------------------------------------------------


class _EchoWikiLLM:
    """Wiki LLM stand-in: the page body is the fenced document's raw content."""

    async def ainvoke(self, messages: list[BaseMessage]) -> str:
        fenced = str(messages[-1].content)
        return fenced.split(">\n", 2)[2].rsplit("\n</document>", 1)[0]


async def _compile_wiki() -> None:
    """Compile the wiki over every raw chunk with the echo LLM."""
    import app.api.wiki as wiki_api
    from app.services.wiki_compiler import WikiCompiler

    await WikiCompiler(llm=_EchoWikiLLM()).compile_and_store(
        await wiki_api._raw_documents_from_db()
    )


async def test_sync_removes_wiki_page_of_deleted_file_and_marks_wiki_stale(
    client: TestClient, tmp_path: Path
) -> None:
    """The removed file's page goes; the index (which lists it) goes; stale."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "gym-plan.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    await _compile_wiki()
    assert client.get("/wiki/status").json()["stale"] is False
    assert {p for p, _, _ in await _rows("wiki")} == {
        "wiki/a.md",
        "wiki/gym-plan.md",
        "wiki/index.md",
    }

    (vault / "gym-plan.md").unlink()
    await _resync(source_id)

    assert {p for p, _, _ in await _rows("wiki")} == {"wiki/a.md"}
    assert client.get("/wiki/status").json()["stale"] is True

    await _compile_wiki()
    assert client.get("/wiki/status").json()["stale"] is False


async def test_wiki_page_kept_while_another_source_still_has_the_file(
    client: TestClient, tmp_path: Path
) -> None:
    """The wiki merges same-path files; the page stays while one copy remains."""
    vault_a = _vault(tmp_path, "a", {"notes.md": "Alpha vault notes."})
    vault_b = _vault(tmp_path, "b", {"notes.md": "Bravo vault notes."})
    source_a = await _add_and_sync(client, "A", vault_a)
    await _add_and_sync(client, "B", vault_b)
    await _compile_wiki()

    (vault_a / "notes.md").unlink()
    await _resync(source_a)

    assert "wiki/notes.md" in {p for p, _, _ in await _rows("wiki")}
    assert client.get("/wiki/status").json()["stale"] is False


async def test_recompile_drops_wiki_pages_whose_file_is_gone(
    client: TestClient, tmp_path: Path
) -> None:
    """A page left from before this fix is removed by the next compile."""
    from app.services.ingestion import IngestService

    vault = _vault(tmp_path, "notes", {"a.md": BIO, "gym-plan.md": GYM_PLAN})
    await IngestService().ingest_folder(vault)
    await _compile_wiki()
    # Simulate the pre-#175 leak: raw rows gone, wiki page left behind.
    await IngestService().delete_file_chunks("gym-plan.md", source_type="local")
    await IngestService().ingest_documents(
        [
            Document(
                page_content="Orphan page.",
                metadata={
                    "file_path": "wiki/gym-plan.md",
                    "page_number": 1,
                    "chunk_index": 0,
                    "source_type": "wiki",
                    "namespace": "wiki",
                    "file_hash": "",
                    "indexed_at": datetime.now(timezone.utc),
                },
            )
        ],
        namespace="wiki",
    )

    await _compile_wiki()

    assert {p for p, _, _ in await _rows("wiki")} == {"wiki/a.md", "wiki/index.md"}


async def test_disconnecting_a_source_also_removes_its_wiki_pages(
    client: TestClient, tmp_path: Path
) -> None:
    """#103: DELETE /sources/{id} leaves no wiki page citing its files."""
    vault = _vault(tmp_path, "notes", {"gym-plan.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    await _compile_wiki()

    assert client.delete(f"/sources/{source_id}").status_code == 204

    assert await _rows("wiki") == []


async def test_watcher_style_single_file_delete_drops_its_wiki_page(
    client: TestClient, tmp_path: Path
) -> None:
    """``delete_local_path`` (the running watcher's delete) cleans the wiki too."""
    from app.services.ingestion import IngestService

    vault = _vault(tmp_path, "notes", {"a.md": BIO, "gym-plan.md": GYM_PLAN})
    await IngestService().ingest_folder(vault)
    await _compile_wiki()

    (vault / "gym-plan.md").unlink()
    await IngestService().delete_local_path(vault, vault / "gym-plan.md")

    assert {p for p, _, _ in await _rows("wiki")} == {"wiki/a.md"}
    assert client.get("/wiki/status").json()["stale"] is True


# --- 4. missing / unreadable folder deletes nothing -------------------------


async def test_sync_of_missing_folder_deletes_nothing_and_errors(
    client: TestClient, tmp_path: Path
) -> None:
    """Unmounted drive or renamed folder: no mass delete; the source says why."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "b.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    before = sorted(await _rows())

    vault.rename(tmp_path / "renamed")
    await _resync(source_id)

    assert sorted(await _rows()) == before
    summary = _source(client, source_id)
    assert summary["status"] == "error"
    assert summary["error"]
    assert summary["documents"] == 2


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="permission bits are not enforced for root or on Windows",
)
async def test_sync_of_unreadable_folder_deletes_nothing_and_errors(
    client: TestClient, tmp_path: Path
) -> None:
    """An unreadable folder must not look like an empty one."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "sub/b.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    before = sorted(await _rows())

    locked = vault / "sub"
    locked.chmod(0)
    try:
        await _resync(source_id)
    finally:
        locked.chmod(0o755)

    assert sorted(await _rows()) == before
    assert _source(client, source_id)["status"] == "error"


# --- 5. watcher -------------------------------------------------------------


async def test_watcher_start_reconciles_deletions_made_while_stopped(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Starting the watcher over a source's folder forgets files deleted earlier."""
    import app.api.watcher as watcher_api

    vault = _vault(tmp_path, "notes", {"a.md": BIO, "b.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    (vault / "b.md").unlink()

    await watcher_api._reconcile_watched_folder(vault)

    assert {p for p, _, _ in await _rows(source_id=source_id)} == {"a.md"}
    assert _source(client, source_id)["documents"] == 1


async def test_watcher_loop_reconciles_once_before_polling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The poll loop's first step is the start-up reconciliation."""
    import app.api.watcher as watcher_api

    calls: list[str] = []

    class OnePollWatcher:
        def __init__(self) -> None:
            self.polls = 0

        def status(self):
            return type("S", (), {"state": "running" if self.polls < 1 else "idle"})()

        async def poll_once(self) -> None:
            calls.append("poll")
            self.polls += 1

    async def fake_reconcile(folder: Path) -> None:
        calls.append(f"reconcile:{folder.name}")

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(watcher_api, "_watcher", OnePollWatcher())
    monkeypatch.setattr(watcher_api, "_watcher_folder_path", tmp_path)
    monkeypatch.setattr(watcher_api, "_reconcile_watched_folder", fake_reconcile)
    monkeypatch.setattr(watcher_api.asyncio, "sleep", no_sleep)

    await watcher_api._watcher_loop()

    assert calls == [f"reconcile:{tmp_path.name}", "poll"]


async def test_watcher_start_reconcile_skips_a_missing_folder(
    client: TestClient, tmp_path: Path
) -> None:
    """Watcher start over a vanished source folder deletes nothing."""
    import app.api.watcher as watcher_api

    vault = _vault(tmp_path, "notes", {"a.md": BIO})
    await _add_and_sync(client, "Notes", vault)
    before = await _rows()
    vault.rename(tmp_path / "gone")

    await watcher_api._reconcile_watched_folder(vault)

    assert await _rows() == before


async def test_watcher_edit_in_a_source_folder_keeps_source_ownership(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A watched edit re-indexes the source's file in place: no duplicate rows."""
    import app.api.watcher as watcher_api
    import app.api.wiki as wiki_api

    monkeypatch.setattr(wiki_api, "_schedule_wiki_compile", lambda **_: None)
    vault = _vault(tmp_path, "notes", {"a.md": BIO})
    source_id = await _add_and_sync(client, "Notes", vault)

    (vault / "a.md").write_text("Edited bio.", encoding="utf-8")
    await watcher_api._watcher_ingest([vault / "a.md"], folder_path=vault.resolve())

    assert await _rows() == [("a.md", source_id, "Edited bio.")]


async def test_watcher_poll_on_missing_folder_reports_error_not_deletions(
    tmp_path: Path,
) -> None:
    """A watched folder that disappears is an error, not "every file deleted"."""
    from app.services.watcher import WatcherService

    vault = _vault(tmp_path, "notes", {"a.md": BIO})
    batches: list[list[Path]] = []
    watcher = WatcherService(vault, on_batch=batches.append, debounce_seconds=0)
    watcher.start()

    vault.rename(tmp_path / "gone")
    await watcher.poll_once()

    assert batches == []
    assert watcher.status().state == "error"


# --- 6. end to end: the answer is gone ---------------------------------------


class _GymAnswerer:
    """LLM stand-in: answers the squat question only from retrieved context."""

    def __init__(self, chat_model=None) -> None:  # signature-compatible
        pass

    async def answer(self, question, docs, mode="medium", conversation_context=None):
        from app.services.rag_service import REFUSAL

        context = " ".join(d.page_content for d in docs)
        return "92.5 kg" if "92.5" in context else REFUSAL


async def test_deleted_file_is_no_longer_answerable(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After delete + sync, the only-that-file question gets the refusal."""
    import app.services.retrieval as retrieval_module
    from app.services.rag_service import REFUSAL

    monkeypatch.setattr(ANSWERER_TARGET, _GymAnswerer)
    monkeypatch.setattr(
        retrieval_module, "_get_embeddings_for_running_loop", lambda: HashEmbeddings()
    )
    question = {"question": "What is my squat working weight?", "mode": "fast"}
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "gym-plan.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    before = client.post("/query", json=question).json()
    assert before["answer"] == "92.5 kg"
    assert [s["file_path"] for s in before["sources"]] == ["gym-plan.md"]

    (vault / "gym-plan.md").unlink()
    await _resync(source_id)

    after = client.post("/query", json=question).json()
    assert after["answer"] == REFUSAL
    assert after["sources"] == []


# --- also checked: emptied and unparseable files ----------------------------


async def test_file_emptied_on_disk_loses_its_old_content(
    client: TestClient, tmp_path: Path
) -> None:
    """Editing a file down to nothing removes its previous chunks."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "gym-plan.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)

    (vault / "gym-plan.md").write_text("", encoding="utf-8")
    await _resync(source_id)

    assert {p for p, _, _ in await _rows()} == {"a.md"}
    assert _source(client, source_id)["documents"] == 1


async def test_file_that_became_unparseable_loses_its_old_content(
    client: TestClient, tmp_path: Path
) -> None:
    """A file that no longer parses must not keep answering from old text."""
    vault = _vault(tmp_path, "notes", {"a.md": BIO, "gym-plan.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)

    (vault / "gym-plan.md").write_bytes(b"\xff\xfe\x00not utf-8 \xc3\x28")
    await _resync(source_id)

    assert {p for p, _, _ in await _rows()} == {"a.md"}
    summary = _source(client, source_id)
    assert summary["status"] == "error"  # the failure is still surfaced
    assert summary["documents"] == 1


async def test_watcher_started_on_missing_folder_is_in_error(tmp_path: Path) -> None:
    """Starting over a folder that does not exist reports an error up front."""
    from app.services.watcher import WatcherService

    watcher = WatcherService(tmp_path / "missing", on_batch=lambda _: None)

    status = watcher.start()

    assert status.state == "error"
    assert status.error


async def test_sync_without_a_trustworthy_listing_deletes_nothing(
    client: TestClient, tmp_path: Path
) -> None:
    """Drive results carry no ``present`` (it skips unlistable folders): no deletes."""
    import app.api.sources as sources_api

    vault = _vault(tmp_path, "notes", {"a.md": BIO, "b.md": GYM_PLAN})
    source_id = await _add_and_sync(client, "Notes", vault)
    before = sorted(await _rows())

    drive_like = {"status": "ok", "documents": 0, "chunks": 0, "files": []}
    await sources_api._record_sync_result(source_id, drive_like, None)

    assert sorted(await _rows()) == before
    assert _source(client, source_id)["documents"] == 2
