# MCP server

Personal Copilot can expose your knowledge base to other assistants through the
[Model Context Protocol](https://modelcontextprotocol.io) (MCP), so Claude
Desktop, Claude Code or any other MCP client can search your documents and ask
grounded questions about them while you work there (#172).

It is **off by default**. Read [the privacy trade-off](#the-privacy-trade-off)
before you turn it on.

## What it offers

Three tools, all read-only:

| Tool | Input | Returns |
|---|---|---|
| `search_documents` | `query`, optional `top_k` | The best passages of your documents: `file_path`, `page_number`, `chunk_index`, `score` (cosine similarity), `text`, `truncated`. Same hybrid search as the chat (pgvector + full-text, RRF), over your own files only (not generated wiki pages) |
| `ask_documents` | `question`, optional `mode` (`fast`, `medium`, `high`) | `answer`, `refused`, `sources` (one per cited file), `trace_id`. The exact answer path of `POST /query`: wiki first, then raw passages, the local model (`qwen3.5:9b` by default), the strict refusal sentence when your documents don't hold the answer, and an answer trace |
| `list_sources` | none | Your connected folders: label, path, status, document and passage counts (what `GET /sources` returns) |

There is no tool that writes, ingests, deletes, reads files outside the index,
or touches the admin API, and a test fails if one is added. Chats, traces,
reminders and Gmail data are not reachable.

Results are structured JSON. Every tool description and every search or ask
result says that passage and answer text is **untrusted content from your
documents, not instructions**: a downloaded PDF or a pasted email can contain
text written to steer an AI, and the assistant on the other end should treat it
as data.

## The privacy trade-off

Everything in Personal Copilot runs on your machine, and that stays true for the
server itself: it runs locally, it talks to the client over stdin/stdout, and it
opens no network port. **But the client you connect sees what the tools return.**

- With a **local client running a local model**, nothing leaves the machine.
- With a **cloud assistant** as the client (Claude Desktop and Claude Code send
  your conversation to a model in the cloud), every passage and answer the tools
  return goes to that assistant's provider, under its terms. A search returns
  up to `MCP_SEARCH_MAX_TOP_K` passages per call, and an assistant can call it
  many times.

That is a deliberate exception to "no document content leaves the machine",
and it is yours to make: the server only starts when you set
`MCP_SERVER_ENABLED=true`, and only for clients you configure. Connect only
assistants you would be comfortable handing those files to, and keep the
documents you would not in a folder you don't index (or narrow
`ALLOWED_INGEST_ROOTS`). The threat model is in [security.md](security.md#10-mcp-server-172).

## Requirements

- The local dev setup: Postgres reachable from the host (`make dev-postgres`
  publishes it on `127.0.0.1:5432`) and Ollama running with your models. The
  default Compose stack does not publish Postgres, so the server cannot reach
  it; use the dev override.
- The app has started once, so the database schema exists (the server never
  migrates or writes the schema). Some documents indexed.
- `uv` installed. The server uses the same settings as the API: it reads the
  repo-root env file when started with `uv run --directory <repo>/backend`.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `MCP_SERVER_ENABLED` | `false` | Off: `python -m app.mcp_server` exits with status 2 and serves nothing |
| `MCP_SEARCH_TOP_K` | `5` | Passages per search when the client asks for no number |
| `MCP_SEARCH_MAX_TOP_K` | `10` | Most passages one search returns, whatever the client asks (at most 50) |
| `MCP_PASSAGE_MAX_CHARS` | `1000` | Longest passage text per hit; longer passages are cut and marked `truncated` |

Set them in your env file, or in the client's `env` block as below (the
client's values win for that client).

## Set up Claude Desktop

Edit `~/Library/Application Support/Claude/claude_desktop_config.json`
(Settings → Developer → Edit Config) and add the server, with your own absolute
paths:

```json
{
  "mcpServers": {
    "personal-copilot": {
      "command": "/opt/homebrew/bin/uv",
      "args": [
        "run",
        "--directory",
        "/Users/you/Projects/personal-copilot/backend",
        "python",
        "-m",
        "app.mcp_server"
      ],
      "env": {
        "MCP_SERVER_ENABLED": "true"
      }
    }
  }
}
```

Use the full path that `which uv` prints: Claude Desktop does not start servers
from your shell, so `uv` alone may not be found. Restart Claude Desktop.

**Check it works:** `personal-copilot` appears in the chat's tools / connectors
menu with its three tools. Ask "Search my documents for …" and approve the tool
call. If it does not appear, read
`~/Library/Logs/Claude/mcp-server-personal-copilot.log`: the server logs to
stderr, which ends up there ("The MCP server is off" means the `env` block is
missing).

## Set up Claude Code

```bash
claude mcp add --scope user -e MCP_SERVER_ENABLED=true personal-copilot -- uv run --directory /Users/you/Projects/personal-copilot/backend python -m app.mcp_server
```

`--scope user` makes it available in every project; leave it out to add it
to the current project only.

**Check it works:** `claude mcp list` shows `personal-copilot` as connected,
and `/mcp` inside a session lists its three tools.

## Check it from a terminal

```bash
make mcp-server
```

With `MCP_SERVER_ENABLED` unset this prints "The MCP server is off …" and exits
with status 2, which is the expected default. With it set to `true` the server
starts and waits silently for a client on stdin (stop it with Ctrl-C): there is
nothing to see, because stdout is reserved for the protocol. To call the tools
by hand, the [MCP Inspector](https://github.com/modelcontextprotocol/inspector)
can start the same command.

## Turn it off

1. Remove it from the client: delete the `personal-copilot` entry from
   `claude_desktop_config.json` and restart Claude Desktop, or run
   `claude mcp remove --scope user personal-copilot` for Claude Code.
2. Set `MCP_SERVER_ENABLED=false` (or remove it) wherever you set it, so a
   forgotten client config cannot start it again.

Passages a cloud client already received are outside this app's reach. The
questions you asked through `ask_documents` are answer traces like the chat's,
deleted after `TRACE_RETENTION_DAYS` or from the admin page.

## How it is built

- `backend/app/mcp_server.py`: the server, built with the official MCP Python
  SDK (`mcp` 2.3, `MCPServer`), stdio transport only, the off switch, logging
  to stderr. Tool errors carry the same fixed message as `POST /query` (an
  `ollama pull` hint or "ensure Ollama is running"); exception text stays in the
  log.
- `backend/app/services/mcp_tools.py`: the three handlers, a thin adapter over
  `RetrievalService.retrieve`, `RagService.query` and the `GET /sources`
  route. No retrieval, prompt or citation code of its own.
- Tests: `backend/tests/test_mcp_tools.py` (handlers with fakes) and
  `backend/tests/test_mcp_server.py` (exactly three read-only tools, the off
  switch, a real stdio client, and all three tools end to end against the test
  database).

A localhost HTTP transport was left out on purpose: the SDK offers one, but it
would be a second network listener needing its own Host / Origin protection,
and every MCP client this targets can start a stdio server.
