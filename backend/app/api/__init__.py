"""Feature-scoped API route modules.

Each module owns one endpoint family and any process-local background
state that family needs (built on :mod:`app.core.jobs` primitives):

* ``health`` — liveness + dependency probes
* ``ingest`` — folder/upload ingestion and its progress store
* ``wiki`` — LLM Wiki compile endpoints + opt-in debounced auto-compile
* ``watcher`` — folder watcher lifecycle + poll loop
* ``google_drive`` — OAuth endpoints (experimental, disabled by default)
* ``gmail`` — read-only Gmail OAuth, status, manual sync, and disconnect &
  delete; owns the sync poll loop (ADR-009; 404 unless ``GMAIL_ENABLED``)
* ``query`` — the grounded RAG query endpoint
* ``conversations`` — chat history CRUD
* ``sources`` — durable local-folder / Drive sources and their sync jobs
* ``knowledge`` — read-only "Indexed files" view: summary, documents,
  passages (#183; no token, user documents only)
* ``reminders`` — list bill reminders and apply user actions (#79)
* ``admin`` — system API: inspect, clear, reset (#161; 404 unless
  ``ADMIN_API_ENABLED``, then token-gated)

``app.main`` wires every router onto the FastAPI app. Cross-module calls
(ingest → watcher/wiki, watcher → wiki) go through module attributes so
tests can monkeypatch one module without touching the others.
"""
