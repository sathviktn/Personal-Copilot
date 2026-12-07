"""Tests for the ingest folder allowlist (#25).

``POST /ingest`` and ``POST /sources`` take an arbitrary host path from an
unauthenticated client. Without an allowlist they would read anything the
OS user can read. These tests pin the policy in ``app.core.path_policy``:

* default roots are ``DOCS_FOLDER`` + the user's home directory;
* ``ALLOWED_INGEST_ROOTS`` replaces the defaults;
* paths are checked *after* resolving symlinks and ``..`` so neither can be
  used to escape an allowed root;
* the HTTP layer answers 403 and starts no work for a rejected path.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import path_policy
from app.core.config import settings
from app.core.path_policy import IngestPathNotAllowedError


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Return ``(allowed_root, outside_dir)`` with only the first allowlisted."""
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    monkeypatch.setattr(settings, "allowed_ingest_roots", [str(allowed)])
    return allowed, outside


def test_default_roots_are_docs_folder_and_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no explicit setting, DOCS_FOLDER and $HOME are the roots."""
    monkeypatch.setattr(settings, "allowed_ingest_roots", [])
    monkeypatch.setattr(settings, "docs_folder", str(tmp_path / "docs"))

    assert path_policy.allowed_ingest_roots() == [
        (tmp_path / "docs").resolve(),
        Path.home().resolve(),
    ]


def test_explicit_roots_replace_the_defaults(roots: tuple[Path, Path]) -> None:
    """ALLOWED_INGEST_ROOTS is the whole allowlist, not an addition."""
    allowed, _ = roots
    assert path_policy.allowed_ingest_roots() == [allowed.resolve()]


def test_folder_inside_an_allowed_root_is_returned_resolved(
    roots: tuple[Path, Path],
) -> None:
    """Nested folders under a root pass and come back as resolved paths."""
    allowed, _ = roots
    nested = allowed / "notes" / "2026"
    nested.mkdir(parents=True)

    assert path_policy.require_allowed_ingest_path(str(nested)) == nested.resolve()


def test_the_root_itself_is_allowed(roots: tuple[Path, Path]) -> None:
    """Ingesting exactly the allowed root is fine."""
    allowed, _ = roots
    assert path_policy.require_allowed_ingest_path(str(allowed)) == allowed.resolve()


def test_folder_outside_every_root_is_rejected(roots: tuple[Path, Path]) -> None:
    """A sibling of the allowed root is refused."""
    _, outside = roots
    with pytest.raises(IngestPathNotAllowedError):
        path_policy.require_allowed_ingest_path(str(outside))


def test_rejection_names_the_allowed_roots(roots: tuple[Path, Path]) -> None:
    """The 403 says which folders *do* work (#204).

    Under Docker Compose a user types their host path, which does not exist in
    the container; the message must point them at the mount (``/workspace``)
    rather than only at a setting they cannot usefully change.
    """
    allowed, outside = roots
    with pytest.raises(IngestPathNotAllowedError) as excinfo:
        path_policy.require_allowed_ingest_path(str(outside))
    assert str(allowed.resolve()) in str(excinfo.value)
    assert "ALLOWED_INGEST_ROOTS" in str(excinfo.value)


def test_dot_dot_traversal_cannot_escape(roots: tuple[Path, Path]) -> None:
    """``allowed/../outside`` normalizes to ``outside`` and is refused."""
    allowed, _ = roots
    with pytest.raises(IngestPathNotAllowedError):
        path_policy.require_allowed_ingest_path(str(allowed / ".." / "outside"))


def test_prefix_lookalike_is_not_inside_the_root(roots: tuple[Path, Path]) -> None:
    """``/x/allowed-evil`` must not match root ``/x/allowed`` by string prefix."""
    allowed, _ = roots
    lookalike = allowed.parent / (allowed.name + "-evil")
    lookalike.mkdir()
    with pytest.raises(IngestPathNotAllowedError):
        path_policy.require_allowed_ingest_path(str(lookalike))


def test_symlink_inside_root_pointing_outside_is_rejected(
    roots: tuple[Path, Path],
) -> None:
    """A symlink that lives under the root but targets elsewhere is refused."""
    allowed, outside = roots
    link = allowed / "escape"
    link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(IngestPathNotAllowedError):
        path_policy.require_allowed_ingest_path(str(link))


def test_symlinked_file_escaping_the_vault_is_not_ingested(
    roots: tuple[Path, Path],
) -> None:
    """Inside an allowed vault, a file symlink to an outside file is skipped."""
    from app.connectors.local_folder import LocalFolderConnector

    allowed, outside = roots
    (outside / "secret.md").write_text("# Secret\n\nleak", encoding="utf-8")
    (allowed / "ok.md").write_text("# Ok\n\nfine", encoding="utf-8")
    (allowed / "leak.md").symlink_to(outside / "secret.md")

    connector = LocalFolderConnector(allowed)
    # The walk-then-load path ``IngestService.ingest_folder`` takes.
    docs = [
        doc
        for path in connector.iter_supported_files()
        for doc in connector.load_file(path)
    ]

    assert [d.metadata["source"] for d in docs] == ["ok.md"]


# --- HTTP layer -----------------------------------------------------------


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


def test_ingest_outside_allowlist_is_403_and_starts_nothing(
    roots: tuple[Path, Path], client: TestClient
) -> None:
    """POST /ingest refuses the path before any background job is queued."""
    from app.api import ingest as ingest_api

    _, outside = roots
    resp = client.post(
        "/ingest", json={"source": {"type": "local", "folder_path": str(outside)}}
    )

    assert resp.status_code == 403
    assert "ALLOWED_INGEST_ROOTS" in resp.json()["detail"]
    assert ingest_api._ingest_status["state"] != "running"


def test_create_source_outside_allowlist_is_403(
    require_db, roots: tuple[Path, Path], client: TestClient
) -> None:
    """POST /sources refuses the path and persists no source row."""
    _, outside = roots
    before = client.get("/sources").json()["sources"]

    resp = client.post(
        "/sources",
        json={"label": "x", "source": {"type": "local", "folder_path": str(outside)}},
    )

    assert resp.status_code == 403
    assert client.get("/sources").json()["sources"] == before


@pytest.mark.asyncio
async def test_sync_of_a_source_outside_allowlist_is_403(
    require_db, roots: tuple[Path, Path], client: TestClient
) -> None:
    """A row created before the allowlist (or before it narrowed) can't sync."""
    from app.core.database import AsyncSessionLocal, init_db
    from app.models.source import SourceRecord

    _, outside = roots
    await init_db()
    async with AsyncSessionLocal() as session:
        row = SourceRecord(type="local", label="legacy", folder_path=str(outside))
        session.add(row)
        await session.commit()
        await session.refresh(row)

    try:
        resp = client.post(f"/sources/{row.id}/sync")
        assert resp.status_code == 403
    finally:
        async with AsyncSessionLocal() as session:
            stale = await session.get(SourceRecord, row.id)
            if stale is not None:
                await session.delete(stale)
                await session.commit()
