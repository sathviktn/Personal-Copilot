# Connectors
> Last Updated: 2026-06-11
> Status: Active

## Overview
A connector turns an external document source (local folder, Google Drive, Slack, …) into a stream of LangChain `Document` objects ready for chunking and embedding. Each connector owns its own discovery and loading logic; downstream pipeline stages stay source-agnostic.

## Interface
The shared base class will live at `backend/app/connectors/base.py` (Phase 2). For Phase 1 we have one concrete connector:

```python
class LocalFolderConnector:
    def __init__(self, root_path: Path) -> None: ...
    def iter_supported_files(self) -> Iterable[Path]: ...
    def load_file(self, file_path: Path) -> Iterable[Document]: ...
    def list_documents(self) -> Iterable[Document]: ...
```

Connectors must:
- Yield LangChain `Document` instances.
- Set `metadata["source"]` to a **logical, source-relative path** (e.g. `"about-me/bio.md"`, not the absolute filesystem path) so downstream storage stays portable across hosts.
- Preserve any extra metadata the loader provides (e.g. `page` from PyPDFLoader).

## `LocalFolderConnector`

Recursively walks `root_path`, loads supported file types, and yields documents.

| Behaviour | Detail |
|---|---|
| Supported types | `.md` via `TextLoader` (UTF-8); `.pdf` via `PyPDFLoader` (one `Document` per page) |
| Recursion | `Path.rglob("*")` over the vault root |
| Hidden folders | Any directory whose name starts with `.` (e.g. `.obsidian`, `.trash`, `.git`) is skipped, along with all its descendants |
| `metadata["source"]` | Path **relative to `root_path`**, overriding the absolute path that loaders set by default |
| Unsupported files | Host-path ingest skips them; browser upload reports them as failed artifacts before calling the connector |

`IngestService` uses `iter_supported_files()` and `load_file()` so a single
corrupt PDF can be logged, skipped, and shown in `/ingest/status` without
aborting the rest of the folder. `list_documents()` remains as a convenience
wrapper for tests and one-shot loading.

## Related
- [Architecture](architecture.md)
- [Development Guide](development-guide.md)
