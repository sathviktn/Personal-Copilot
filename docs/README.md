# Documentation

Every document behind the [front-page README](../README.md), one line each.

| Doc | Contents |
|---|---|
| [Architecture](architecture.md) | System layout, module map, ADR summary table |
| [API reference](api.md) | Every endpoint with request/response shapes and curl examples |
| [Ingestion pipeline](ingestion-pipeline.md) | Chunker, embedder, transactional re-ingest |
| [Wiki compiler](wiki-compiler.md) | LLM Wiki generation, auto-compile triggering, query fallback |
| [Connectors](connectors.md) | Local folder, experimental Google Drive, read-only Gmail |
| [Proactive assistant](proactive-assistant.md) | Design of the Gmail → facts → reminders layer, failure modes, evaluation results |
| [Gmail reminders demo](demo-gmail-reminders.md) | Step-by-step manual walkthrough against a test inbox |
| [Development guide](development-guide.md) | Quick start in detail, troubleshooting, `make setup`, model tiers, run commands, project layout |
| [MCP server](mcp.md) | Read-only tools for Claude Desktop / Claude Code: setup, privacy trade-off, how to turn it off |
| [Security & threat model](security.md) | Local single-user assumptions, attack surface, controls, open findings |
| [Choosing a chat model](choosing-a-model.md) | The two measured chat models side by side: accuracy, speed, memory, thinking on and off, which to pick |
| [Evaluation](evaluation.md) | RAG golden set: tiers, retrieval metrics, comparing a flag on vs off, recorded baseline |
| [Research & citations](research.md) | Annotated bibliography behind the design |
| [Configuration](configuration.md) | The settings you are most likely to change, and how the backend reads them |
| [Roadmap](roadmap.md) | Phases, milestones and what is planned next |
| [Demo media](demo-media.md) | How the README clips are recorded, and what is trimmed |
| [ADRs](adr/) | The decision records behind the current stack (ADR-010, answer ratings, is proposed; ADR-011, bring your own chat model, is accepted) |
| [Contributing](../CONTRIBUTING.md) | How to run the checks, branch and commit rules, where questions go |
| [Security policy](../SECURITY.md) | Supported version and how to report a vulnerability privately |
