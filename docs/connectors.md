# Connectors
> Last Updated: 2026-06-09
> Status: Active

## Overview
A connector turns an external document source (local folder, Google Drive, Slack, …) into a stream of LangChain `Document` objects ready for chunking and embedding. Each connector owns its own discovery and loading logic; downstream pipeline stages stay source-agnostic.

## Interface
The shared connector protocol lives at `backend/app/connectors/base.py`:

```python
class SourceConnector(Protocol):
    def list_documents(self) -> Iterable[Document]: ...
```

Connectors must:
- Yield LangChain `Document` instances.
- Set `metadata["source"]` to a **logical, source-relative path** (e.g. `"about-me/bio.md"`, not the absolute filesystem path) so downstream storage stays portable across hosts.
- Preserve any extra metadata the loader provides (e.g. `page` from PyPDFLoader).

## Enabled connector: `LocalFolderConnector`

Recursively walks `root_path`, loads supported file types, and yields documents.

| Behaviour | Detail |
|---|---|
| Supported types | `.md` via `TextLoader` (UTF-8); `.pdf` via `PyPDFLoader` (one `Document` per page) |
| Recursion | `Path.rglob("*")` over the vault root |
| Hidden folders | Any directory whose name starts with `.` (e.g. `.obsidian`, `.trash`, `.git`) is skipped, along with all its descendants |
| `metadata["source"]` | Path **relative to `root_path`**, overriding the absolute path that loaders set by default |
| Unsupported files | Silently skipped (no exception) |

## Typed but disabled: Google Drive

The API schema includes:

```json
{"type": "google_drive", "folder_id": "root"}
```

Connector construction raises `NotImplementedError` until Phase 2.x adds OAuth, token storage, and deterministic integration tests. The frontend keeps Google Drive disabled so users do not mistake the typed placeholder for a working connector.

## Related
- [Architecture](architecture.md)
- [Development Guide](development-guide.md)
