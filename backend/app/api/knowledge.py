"""Indexed files API (#183): what the knowledge base holds, read-only.

The user-facing counterpart of ``/admin/files`` and ``/admin/chunks``:
the Knowledge base panel's "Indexed files" view calls these routes so a
user can check which documents and passages the assistant answers from
without a database client or the admin token.

Load-bearing decisions:

* **No token, nothing new to expose.** Every route only reads text that
  ``/query`` could already cite, and only for the user's own documents
  (``raw`` chunks). Like the rest of the API it sits behind the request
  guards (``app.core.request_guards``): a rebound ``Host`` gets 400 before
  any route runs, so a DNS-rebinding page cannot read passages (#99,
  docs/security.md S2). The routes only read, so the cross-origin write
  guard (#98) does not come into play.
* **Documents, not storage.** Paths are the ones citations show.
  Generated ``wiki/...`` pages appear only as ``has_wiki_page`` and are
  "not indexed" if asked for directly. No ids, vectors or embeddings.
* **Paged passages.** One file can hold thousands of passages, so they come
  back ``limit`` at a time (at most :data:`MAX_PASSAGES_PER_PAGE`) with the
  file's ``total``. File lists are small (one row per document) and are not
  paged.

The SQL lives in :mod:`app.services.knowledge_index`.
"""

from fastapi import APIRouter, HTTPException, Query

from app.models.schemas import (
    KnowledgeFilesResponse,
    KnowledgePassagesResponse,
    KnowledgeSummaryResponse,
)
from app.services import knowledge_index

#: Upper bound for one page of passages; a passage is ~400 characters.
MAX_PASSAGES_PER_PAGE = 100
#: Page size when the client does not ask for one.
DEFAULT_PASSAGES_PER_PAGE = 20

router = APIRouter(prefix="/knowledge")


@router.get(
    "/summary",
    response_model=KnowledgeSummaryResponse,
    summary="Summarise the knowledge base",
)
async def knowledge_summary() -> KnowledgeSummaryResponse:
    """How many documents and passages are indexed, and the wiki's state.

    Backs the one-line summary, e.g. "8 files, 46 passages, wiki up to date".
    """
    return KnowledgeSummaryResponse(**await knowledge_index.summarize())


@router.get(
    "/files",
    response_model=KnowledgeFilesResponse,
    summary="List indexed documents",
)
async def knowledge_files() -> KnowledgeFilesResponse:
    """Every indexed document by path: passages, last indexed, wiki page."""
    files = await knowledge_index.list_documents()
    return KnowledgeFilesResponse.model_validate({"files": files})


@router.get(
    "/files/passages",
    response_model=KnowledgePassagesResponse,
    summary="Read one document's passages",
    responses={404: {"description": "The path is not an indexed document."}},
)
async def knowledge_passages(
    file_path: str = Query(
        description="A document path exactly as GET /knowledge/files lists it."
    ),
    offset: int = Query(default=0, ge=0, description="Passages to skip."),
    limit: int = Query(
        default=DEFAULT_PASSAGES_PER_PAGE, ge=1, le=MAX_PASSAGES_PER_PAGE
    ),
) -> KnowledgePassagesResponse:
    """The text that was indexed for one document, in reading order.

    The path is a query parameter, not part of the URL path, because
    document paths contain slashes.
    """
    page = await knowledge_index.read_passages(file_path, offset, limit)
    if page is None:
        raise HTTPException(status_code=404, detail="File is not indexed")
    return KnowledgePassagesResponse.model_validate(page)
