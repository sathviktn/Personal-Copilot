# Connectors
> Last Updated: 2026-06-09
> Status: Active

## Overview
A connector turns an external document source (local folder or Google Drive) into a stream of LangChain `Document` objects ready for chunking and embedding. Each connector owns its own discovery and loading logic; downstream pipeline stages stay source-agnostic.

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
| Supported types | `.md`/`.txt` via `TextLoader` (UTF-8); `.pdf` via `PyPDFLoader` (one `Document` per page); `.docx` via `python-docx` (paragraphs + table rows); `.pptx` via `python-pptx` (one `Document` per slide, slide number = page for citations). The set lives once in `SUPPORTED_SUFFIXES` (`connectors/local_folder.py`) and is shared by the watcher and the upload endpoint |
| Recursion | `Path.rglob("*")` over the vault root |
| Hidden folders | Any directory whose name starts with `.` (e.g. `.obsidian`, `.trash`, `.git`) is skipped, along with all its descendants |
| `metadata["source"]` | Path **relative to `root_path`**, overriding the absolute path that loaders set by default |
| Unsupported files | Silently skipped (no exception) |

## Google Drive connector (experimental — disabled by default)

The API schema includes:

```json
{"type": "google_drive", "folder_id": "root"}
```

The Drive connector is fully implemented (real OAuth, token persistence, readonly BFS traversal) but **disabled by default**: `GOOGLE_DRIVE_ENABLED=false` makes every Drive route return `404` until you register your own Google OAuth app and set the credentials. Treat it as experimental — the local-folder path is the supported core:

| Piece | Detail |
|---|---|
| Auth URL | `GET /google-drive/auth/url` builds the Google OAuth browser URL from env config |
| Callback | `GET /google-drive/auth/callback?code=...` exchanges the code and writes token JSON locally |
| Token file | `GOOGLE_DRIVE_TOKEN_PATH` — code default `./workspace/.google-drive-token.json`; `.env.example` overrides to `.local/google-drive-token.json` (keeps tokens out of the document vault); Docker uses `/workspace/.google-drive-token.json` |
| Scope | Google Drive readonly |
| Supported content | Google Docs (exported as plain text), Markdown/plain-text files, PDFs |
| Traversal | Recursive from the configured folder id |

Unsupported Drive MIME types are skipped rather than failing the whole ingest job. The frontend keeps Drive controls compact: connect once, enter a folder id (or use `root`), and start ingest through the same background job/status path as local sources.

## Related
- [Architecture](architecture.md)
- [Development Guide](development-guide.md)
