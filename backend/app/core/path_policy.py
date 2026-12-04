"""Ingest folder allowlist: which host folders the API may read (#25).

``POST /ingest`` and ``POST /sources`` accept an absolute host path from an
unauthenticated client (browsers can't reveal real folder paths, so the user
types one). Without a policy, any page or process that can reach the API
could make the backend read and index any folder the OS user can read.

Load-bearing decisions:

* **Resolve first, compare second.** Both the candidate and every root go
  through :meth:`pathlib.Path.resolve`, which collapses ``..`` and follows
  symlinks. A symlink that *lives* under an allowed root but *points*
  elsewhere therefore resolves outside it and is rejected.
* **Component-wise containment.** :meth:`pathlib.PurePath.is_relative_to`
  compares path parts, so ``/home/me/docs-evil`` is not "inside"
  ``/home/me/docs`` the way a naive ``startswith`` check would claim.
* **Defaults stay usable.** With ``ALLOWED_INGEST_ROOTS`` unset the roots are
  ``DOCS_FOLDER`` plus the user's home directory, so the common "notes live
  somewhere under ~" case keeps working with zero config; set the variable
  to narrow (or widen, e.g. an external drive) the allowlist.

Individual *files* that are symlinks out of an allowed vault are handled
separately by :class:`app.connectors.local_folder.LocalFolderConnector`,
which skips any file whose resolved path leaves the vault root.
"""

from pathlib import Path

from app.core.config import settings


class IngestPathNotAllowedError(PermissionError):
    """Raised when a requested ingest folder is outside every allowed root."""


def _allowlist_detail(roots: list[Path]) -> str:
    """The 403 text: which folders work, then how to allow another.

    Naming the roots matters under Docker Compose (#204): the user types a
    host path that does not exist in the container, and only the mount
    (``/workspace``) can work, so "add its parent to the allowlist" alone
    sends them the wrong way. The roots are the user's own config, so
    showing them to the (local, single-user) client reveals nothing new.
    """
    names = ", ".join(str(root) for root in roots)
    return (
        f"Folder is outside the allowed ingest roots ({names}). Use a folder "
        "under one of them, or add its parent to ALLOWED_INGEST_ROOTS."
    )


def allowed_ingest_roots() -> list[Path]:
    """Return the resolved allowlist roots, applying the default when unset.

    Returns:
        ``ALLOWED_INGEST_ROOTS`` resolved, or ``[DOCS_FOLDER, $HOME]``
        resolved when the setting is empty.
    """
    configured = settings.allowed_ingest_roots or [
        settings.docs_folder,
        str(Path.home()),
    ]
    return [Path(root).expanduser().resolve() for root in configured]


def require_allowed_ingest_path(folder_path: str) -> Path:
    """Validate an ingest folder against the allowlist.

    Args:
        folder_path: Path supplied by the client (absolute, relative to the
            backend's working directory, or ``~``-prefixed).

    Returns:
        The fully resolved path, safe to hand to a connector.

    Raises:
        IngestPathNotAllowedError: If the resolved path is not inside any
            allowed root.
    """
    # strict=False: a missing folder still resolves lexically, so a typo is
    # judged by where it *would* be and the connector reports "not found".
    resolved = Path(folder_path).expanduser().resolve()
    roots = allowed_ingest_roots()
    if any(resolved.is_relative_to(root) for root in roots):
        return resolved
    raise IngestPathNotAllowedError(_allowlist_detail(roots))
