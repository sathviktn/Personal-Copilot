"""Feature-scoped API route modules.

Each module owns one endpoint family and any process-local background
state that family needs (built on :mod:`app.core.jobs` primitives):

* ``health`` — liveness + dependency probes
* ``ingest`` — folder/upload ingestion and its progress store
* ``wiki`` — LLM Wiki compile endpoints + opt-in debounced auto-compile
* ``watcher`` — folder watcher lifecycle + poll loop
* ``google_drive`` — OAuth endpoints (experimental, disabled by default)
* ``query`` — the grounded RAG query endpoint
* ``reminders`` — list bill reminders and apply user actions (#79)

``app.main`` wires every router onto the FastAPI app. Cross-module calls
(ingest → watcher/wiki, watcher → wiki) go through module attributes so
tests can monkeypatch one module without touching the others.
"""
