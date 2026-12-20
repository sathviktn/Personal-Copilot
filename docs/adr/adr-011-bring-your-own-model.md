# ADR-011: Bring your own chat model

Status: Accepted | Date: 2026-12-20 | Issue: [#306](https://github.com/sathviktn/personal-copilot/issues/306) · Milestone M14

## Context

Today every chat-model call goes to Ollama on this machine ([ADR-004](adr-004-ollama-local.md)).
The default model changed twice in a year (`qwen3:14b`, then `qwen3.5:9b` in #304), and new
models now arrive every few months, often first on servers other than Ollama. The owner wants the
chat model to be the user's choice: another local server, or a cloud model for people who accept
that trade-off.

#306 asks for the design only. This record is that design; nothing here changes code. The owner accepted it on 2026-12-20, including the three design rules and the four resolved questions at the end.

### Where the app depends on Ollama today

| Place | What it does with Ollama |
|---|---|
| `backend/app/services/chat_model.py` | `local_chat_model()` is the one place a `ChatOllama` is built. It always sets `reasoning=False` (thinking off, #155: an answer took 26.6 s with it unset, 2.3 s with it off) and `num_ctx=LLM_NUM_CTX` (one context size, so Ollama never reloads the model, #158). `answer_thinking()` lets one question turn thinking on (#291). |
| `services/rag_service.py` | `OllamaAnswerer` writes answers with `ainvoke` and streams them with `astream` (#167). `OllamaHyde` writes the HyDE search passage. |
| `services/agentic_retrieval.py` | `OllamaSufficiencyJudge`: one call with a JSON schema (`format=`) that decides whether to search again (#171). |
| `services/chunk_context.py` | `OllamaContextLLM`: one JSON-schema call per document at ingest, sending the document's first 12,000 characters (`DOCUMENT_MAX_CHARS`) and its passages (#169). |
| `services/fact_extractor.py` | `OllamaFactLLM`: one JSON-schema call per bill email, with the email body (#76). |
| `services/wiki_compiler.py` | `OllamaWikiLLM`: one call per file, sending the file's **full text** (`generate_page`). |
| `services/ingestion.py` | `OllamaEmbeddings` for every chunk and every question (`nomic-embed-text`, tied to the `vector(768)` column). |
| `services/model_errors.py` | Turns `ollama.ResponseError` 404 into "run `ollama pull ...`". Used by `/query` and the MCP server. |
| `api/health.py` | Probes Ollama's `/`, `/api/version` and `/api/tags`; reports whether each model is pulled. |
| `frontend/src/firstRunDisplay.ts` | Turns `/health` into the first-run rows "Ollama", "Embedding model", "Chat model", each with an `ollama ...` fix command. |
| `tests/test_llm_reasoning_off.py` | Fails if anything in `app/` other than `chat_model.py` names `ChatOllama`, and checks every call site sends `reasoning=False`. |

Three facts shape the design:

- **One factory already exists.** Every chat call goes through `local_chat_model()`, so a second
  kind of model can be added in one place.
- **Embeddings stay on Ollama** whatever chat model is chosen. So Ollama remains a requirement of
  the app; only the chat model becomes a choice.
- **`LLM_PROVIDER` reads nothing.** No field in `core/config.py` reads it. It was dropped from
  `CLAUDE.md` in #255 (`test_dev_automation.py` asserts it stays out), but env files made from older
  examples may still carry it (the setup-script test fixture still has `LLM_PROVIDER=ollama`).
  Older docs once suggested `openai` there.

## Decision

The owner and the coordinator agreed these on 2026-12-20. They are recorded as decided.

| # | Decision | Why |
|---|---|---|
| D1 | **Cloud providers are allowed, off by default, opt-in.** | Some users want the strongest model and accept sending passages out. Off by default keeps the local promise for everyone else. |
| D2 | **Set up inside the app** (Settings page), not only in the env file. | Changing a model should not mean editing a file and restarting. |
| D3 | **A small chat-model interface with two adapters.** Adapter one is today's Ollama path, unchanged. Adapter two speaks the OpenAI-style chat protocol, which LM Studio, llama.cpp's server, vLLM, OpenAI and OpenRouter all accept. | Two adapters cover nearly every server people run. The Ollama path keeps the two settings that matter (#155, #158). |
| D4 | **Search and embeddings stay local, always.** | The `vector(768)` column is tied to `nomic-embed-text`; a different embedder means re-indexing everything. Embedding the whole corpus in the cloud would also send every document out. |
| D5 | **Bill extraction refuses a non-local chat model.** | ADR-009 promises email bodies never reach a cloud model. |
| D6 | **Cloud needs two deliberate steps:** a non-local address AND an explicit allow-cloud setting, with a typed confirmation naming the provider in the UI. | One mistyped address must never send passages out. |
| D7 | **A permanent label in the chat while a cloud model is active:** "Answers by X. The passages used are sent to X." | The user should never forget where their text goes. |
| D8 | **The API key lives in a file only the user can read** (`.local/`, mode 0600, the Gmail token pattern in `gmail_auth.py`). Never in the database, logs, `/health`, traces or the admin page, and never sent back to the browser: the UI shows "saved, ends in ...1234". | A key is a credential; the database is backed up and read by admin routes. |
| D9 | **"Test connection" before saving.** It reports: model found, JSON-schema replies supported, thinking control supported. | Servers differ. The user learns what works before relying on it. |
| D10 | **Features that need a fixed reply shape check the capability** and say plainly when the server lacks it. | The agentic check, contextual retrieval and bill extraction all rely on Ollama's `format=` today. |
| D11 | **The existing request guards cover the new write routes** (`core/request_guards.py`: Host and Origin). | Same protection as every other write route (S1, S2 in `docs/security.md`). |
| D12 | **Provider list in v1:** Ollama, local OpenAI-style server, cloud OpenAI-style server (with an address field). | Covers the common cases without a per-vendor list to maintain. |
| D13 | **The README promise changes** from "nothing leaves your computer" to "local by default, cloud only when you turn it on" (wording below). | The old sentence would be untrue once cloud exists. |
| D14 | **Built in three issues** (listed at the end). The pull request that handles the key is merged by the owner himself. | Small, reviewable steps; the key path gets the owner's own review. |

### Design rules

Reading the code turned up three places where the agreed decisions need a rule to hold. The owner
accepted all three on 2026-12-20; they are decided, like D1 to D14.

| # | Rule | Why |
|---|---|---|
| R1 | **Jobs that read whole documents run on a local model only.** Wiki compile and contextual retrieval refuse a cloud model, like bill extraction (D5). | `wiki_compiler.py` sends each file's full text; `chunk_context.py` sends up to 12,000 characters of every document with two or more chunks. On a cloud model, compiling the wiki once would send almost the whole corpus out. Without this rule the promise "the whole corpus is never sent" is false. |
| R2 | **The key is tied to the host it was saved for.** Changing the address to a different host deletes the saved key; the adapter sends the key only to that host; the client follows no redirects. | Otherwise anyone who can change the address can point it at their own server and receive the key in the `Authorization` header. |
| R3 | **The server checks the cloud steps, not only the UI.** A save with a non-local address is refused unless the same request carries `allow_cloud: true` and a `confirm_provider` equal to the address's host name. | The UI's typed confirmation is worthless if a script can skip it. |

## The interface

### What the app needs from a chat model

| Need | Used by | Today (Ollama) |
|---|---|---|
| Answer once | answers, HyDE, wiki compile | `ainvoke` |
| Stream an answer | `/query/stream` (#167) | `astream` |
| A reply that must match a JSON schema | agentic check, contextual retrieval, bill extraction | `format=<schema>` |
| Thinking on or off | every call off; chat answers opt-in (#291) | `reasoning=` |
| One context size | every call (#158) | `num_ctx=` |
| Say what it supports | Test connection, `/health`, the features in D10 | none today |

### Module and types

A new module `backend/app/services/chat_provider.py` holds the interface and the two adapters.
`chat_model.py` stays the one entry point every caller uses, so no caller changes.

```python
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from langchain_core.messages import BaseMessage

ProviderKind = Literal["ollama", "openai_compatible"]


@dataclass(frozen=True)
class ChatCapabilities:
    """What one configured chat model can do, from Test connection."""

    model_found: bool
    streaming: bool
    json_schema: bool  # replies can be forced to a JSON schema
    thinking_control: bool  # thinking can be switched off per call
    context_size_control: bool  # the app can set the context size
    is_local: bool  # address is on this machine (see Settings)


class ChatModel(Protocol):
    """One chat call: the app's whole need from a provider."""

    async def answer(self, messages: list[BaseMessage]) -> str: ...
    def stream(self, messages: list[BaseMessage]) -> AsyncIterator[str]: ...
    async def answer_json(
        self, messages: list[BaseMessage], schema: dict[str, Any]
    ) -> str: ...


class ChatProvider(Protocol):
    """Builds chat models with the shared settings and reports capabilities."""

    kind: ProviderKind

    def chat_model(self, *, temperature: float, thinking: bool) -> ChatModel: ...

    async def capabilities(self) -> ChatCapabilities: ...
```

- **`OllamaProvider`** wraps today's code exactly: it builds `ChatOllama` with `reasoning`,
  `num_ctx=LLM_NUM_CTX` and, for `answer_json`, `format=schema`. Its capabilities are fixed: all
  true, `is_local` from the address.
- **`OpenAICompatibleProvider`** calls `POST {base}/chat/completions` (with `stream: true` for
  streaming) and `GET {base}/models` for the model check. Capabilities come from Test connection.

### How the factory and the guard test evolve

- `local_chat_model()` keeps its signature for issue (a), and becomes a thin call into the active
  provider. Its name stops being accurate once cloud exists; issue (c) renames it to `chat_model()`
  and updates the callers in the same change.
- `ChatOllama` is then named only in `chat_provider.py` (`OllamaProvider`).
  `test_only_the_factory_names_chat_ollama` changes its allowed file from `chat_model.py` to
  `chat_provider.py`, and gains a twin: nothing outside `chat_provider.py` may open an HTTP client
  to the chat provider's address.
- `test_every_call_site_disables_reasoning` keeps running against the Ollama adapter unchanged.
  A new test records the exact `ChatOllama` keyword arguments for every call site in
  `tests/llm_call_sites.py` and compares them with a snapshot taken from today's code: the proof that
  the Ollama path did not change.
- `model_errors.failure_message()` becomes provider-neutral: Ollama keeps its `ollama pull` hint; the
  OpenAI-style adapter maps 401/403 to "the server refused the API key", 404 to "the server has no
  model named X", and anything else to "the chat model server is not answering".

### Which library the OpenAI-style adapter uses

What is installed today: `httpx` is a runtime dependency (`pyproject.toml`). The `openai` package is
in `uv.lock` (2.36.0), but only because the dev-only `deepeval` pulls it in. `langchain-openai` is
not in the lock at all.

**Choice: plain `httpx`, no new dependency.** The adapter needs three calls: one request, one
streamed request (server-sent events, one `data:` line per piece), and one model list. That is a
small amount of code, and on a path that carries an API key it keeps every header and log line in
our hands. It is also the same reason LiteLLM was rejected (below).

The fallback, if streaming edge cases prove costly, is the official `openai` SDK as a new runtime
dependency (it is already resolved in the lock through `deepeval`). I have not checked its current
API in detail, so this record does not name its calls.

## Capability gaps

What each kind of server can do, and what the user sees when it cannot. "Varies" means it depends
on the server and model, and Test connection finds out.

| Feature | Ollama | Local OpenAI-style | Cloud OpenAI-style | When missing, the user sees |
|---|---|---|---|---|
| Streaming | yes | yes (`stream: true`) | yes | Not expected to be missing. If a server does not stream, the answer appears whole when done. |
| JSON-schema replies | yes (`format=`) | varies | varies (OpenAI's `response_format` with a JSON schema; others differ) | Agentic retrieval: the "search again" step is skipped, with a one-line note in Settings. Contextual retrieval: refused under R1 anyway on cloud; on a local server without it, sync says "contextual lines need JSON replies; indexed as plain passages". Bill extraction: Gmail card says "bill reading needs a local model that supports JSON replies". |
| Thinking control | yes (`reasoning=`) | varies; no standard field | varies; no standard field | The chat's Thinking switch is hidden. Calls that must not think (all JSON calls) are sent as they are; a model that thinks anyway is slower, and Test connection warns about it. |
| Context size per call | yes (`num_ctx=`) | no: set on the server | no: fixed by the model | Nothing in the chat. Settings says "context size is set by your server". `LLM_NUM_CTX` and the 12,000-character contextual-retrieval cut (sized for 8,192 tokens) are then not enforced by the app. |
| Model list for the health check | yes (`/api/tags`) | usually (`GET /models`) | usually (`GET /models`) | The first-run "Chat model" row shows "could not check" instead of a fix command; answers still work if the model exists. |

I am not certain how each local server names its thinking switch or its JSON-schema field, so this
record does not name them. The rule is: if Test connection cannot prove a capability, the app
treats it as missing.

## Settings

### New settings and defaults

| Env name | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | `ollama` or `openai_compatible`. Any other value stops the server at startup with a message naming the two values. |
| `LLM_BASE_URL` | empty | Address of an OpenAI-style server (for example `http://127.0.0.1:1234/v1`). Empty with `ollama` means `OLLAMA_BASE_URL`. |
| `LLM_ALLOW_CLOUD` | `false` | Must be `true` before a non-local address is used (D6). |
| `LLM_API_KEY_PATH` | `.local/llm-api-key` | Where the key file lives (D8). A path, not the key; there is no env setting that holds the key. |
| `LLM_SETTINGS_PATH` | `.local/model-settings.json` | Where the in-app choice is saved. |

`LLM_MODEL`, `LLM_NUM_CTX` and `LLM_THINKING` keep their meaning. `LLM_PROVIDER` resolves the
unused line: it becomes a real setting, and its strict values mean an old `LLM_PROVIDER=openai`
fails loudly instead of quietly switching providers. Adding it back to `CLAUDE.md` and
`.env.example` happens in issue (a), together with updating the `test_dev_automation.py` check.

### Where the in-app choice is stored

In a JSON file at `LLM_SETTINGS_PATH` (mode 0600), not in Postgres. It holds provider, address, model
name, allow-cloud, the confirmed provider name and the key's last four characters. It is not stored
in Postgres for two reasons. `make reset-db` and `POST /admin/reset` should not reset the model
choice. And the MCP server (a separate process, `mcp_server.py`) must read the same choice without
a database round trip at startup.

The key itself is a separate file at `LLM_API_KEY_PATH`, written the way `GmailAuthService.save_token`
writes the token (`os.open(..., 0o600)`), together with the host it belongs to (R2).

### Precedence

1. The env file and environment give the defaults.
2. A saved in-app choice overrides them, field by field, for both the API and the MCP server.
3. "Reset to file settings" in the Settings page deletes the saved choice (and the key file).

The backend reads the saved file once per call to the factory, so a change takes effect on the next
question without a restart.

### What `/health` and the first-run guide report

Ollama stays required for embeddings, so the `ollama` flag, the "Ollama" row and the "Embedding
model" row do not change. `/health` gains a `chat` object: `provider` (`ollama` or
`openai_compatible`), `is_local`, `host` (for a cloud provider only, so the label can name it),
`model`, and `model_present` (`true`, `false`, or `null` when the server could not list models).
Never the key, never the full address of a local server.

For a non-Ollama provider the first-run "Chat model" row says "provider reachable, model found" when
it is, "could not check" when the server cannot list models, and "model X not found on the server"
otherwise. It offers no `ollama pull` command for a model Ollama does not serve. The existing
`models` list keeps only the embedding model in that case.

## Privacy and security

### What is sent to a cloud provider, per feature

Only while a cloud provider is active (D6). With Ollama or a local server, nothing leaves the
machine, as today.

| Feature | Sent to the cloud provider | Not sent |
|---|---|---|
| Chat answer (`/query`, `/query/stream`) | the question, the passages retrieved for it (top 5 in Medium, up to 20 in High), the last few conversation turns, the system prompt | other passages, file contents beyond the passages |
| HyDE (if `HYDE_ENABLED`) | the question | passages |
| Agentic check (if enabled and JSON replies are supported) | the question, the passages so far, the conversation turns | |
| MCP `ask_documents` | the same as a chat answer: it uses the same answer path | |
| Wiki compile | nothing: refused on cloud (R1) | full file text |
| Contextual retrieval | nothing: refused on cloud (R1) | document text |
| Bill extraction | nothing: refused on non-local models (D5) | email bodies |
| Embeddings and search | nothing: always local (D4) | chunk text, questions as vectors |

The whole corpus is never sent. What a cloud provider receives over time is every question asked and
every passage those questions retrieved.

### Key storage and redaction

- The key is written once, by `PUT /settings/model`, to the key file (mode 0600), with its host.
- `GET /settings/model` returns `key_saved: true` and `key_last4`, never the key.
- The key is sent only as an `Authorization` header to its own host (R2), never in a URL, so the
  `httpx` request log line (which logs the URL) cannot carry it.
- Traces record the provider kind and model name only. The admin page and `/admin/config` never see
  the key: it is not a `Settings` field. As a second line of defence, `admin._redact` also masks
  names ending in `_key`. Today it masks only `_secret`, `_token` and `_password`, so a future
  `llm_api_key` field would otherwise be shown in the clear.
- Error messages from the provider are logged by type and status only, never with the response body
  (it can echo the prompt, which holds passages), following the #254 rule in `rag_service.py`.

### The confirmation step and the chat label

Choosing "Cloud OpenAI-style" in Settings shows what will be sent, in the words of the table above,
then asks the user to type the provider's host name (for example `api.openai.com`) to confirm. The
Save request carries that typed name; the server compares it (R3).

While a cloud provider is active, the chat shows a permanent line above the composer: "Answers by
api.openai.com. The passages used are sent to api.openai.com." It cannot be dismissed. The MCP
`ask_documents` result notice gains the same sentence.

### What counts as "local"

An address is local only if its host is `localhost`, `127.0.0.1`, `[::1]`, or `host.docker.internal`
(the Compose stack reaches host Ollama that way: `infra/docker/docker-compose.yml`). Everything else
is non-local, including another computer on the home network, because the passages then cross the
network (resolved question 2).

### Changes to the threat model (`docs/security.md`)

| New threat | Control |
|---|---|
| A website the user visits changes the provider address (cross-site request) | `PUT /settings/model` is a write route behind the Origin guard (S1, #98): a foreign `Origin` gets 403 before the route. It accepts JSON only, so a cross-site request also needs a preflight, which CORS refuses. |
| DNS rebinding reads the saved settings | Host guard (S2, #99) answers 400 to a foreign `Host`; the key is never in any response anyway. |
| A changed address steals the key | R2: a new host deletes the key; no redirects followed. |
| A script skips the UI confirmation | R3: the server checks `allow_cloud` and `confirm_provider` itself. A request with no `Origin` (a local script) passes the Origin guard, as every route does today: local processes are already trusted (A3). |
| A hostile document instructs the model | T4 already covers this, and the fencing is unchanged. What changes: a third party's model now reads the planted text, and its resistance is not measured (see Evaluation). A hostile passage can also be exfiltrated by being sent, which is the same exposure as any passage. |
| A cloud provider keeps what it receives | Outside this app's control, like the MCP trade-off (`docs/mcp.md`). The confirmation step and the label make it the user's informed choice. |
| The key file under Compose | Token files under Compose are still an open gap (#142). Issue (b) gives the key file the same volume rules as the Gmail token, and the docs say so until #142 closes. |

### The README and profile promise

Today (`README.md`): "Nothing leaves your computer unless you switch on an integration (Gmail or
Google Drive) or connect an outside assistant to it."

New wording, from issue (c) on:

> Everything runs on your computer by default. Your documents leave it only if you turn on something
> that sends them: a cloud chat model, Gmail or Google Drive, or an outside assistant connected to it.
> Search always stays on your computer, and the whole collection is never sent anywhere.

`docs/architecture.md` ("personal data never leaves the machine by default") stays true as written.
ADR-004's "no data leaves the machine" gets a one-line note pointing here.

## Evaluation

**The Ollama path is unchanged.** Proof, in issue (a), without a long run:

1. The keyword-argument snapshot test above: every call site builds `ChatOllama` with exactly
   today's arguments.
2. The existing fast golden gate and the whole `pytest` suite, unchanged and green.
3. One short live run: `make experiment CONFIG=baseline MODES=fast JUDGE=off` (about 4 minutes),
   compared with the recorded Fast row for `qwen3.5:9b` in `docs/evaluation.md`.

The full three-mode run with the judge (about 40 minutes) runs once, at the end of M14 (resolved
question 3), because the owner paused long measurement runs on 2026-12-20.

**Other providers: nothing is claimed.** No answer quality, speed, refusal rate or injection
resistance is measured for any non-Ollama model. The docs and the Settings page say so. Anyone can
measure one with the experiment runner (#290) by adding a configuration that points at it; the
result then appears in the generated table like any other run. Until then, `docs/choosing-a-model.md`
lists only measured models.

## Alternatives considered

| Option | For | Against | Outcome |
|---|---|---|---|
| **Interface with two adapters (chosen)** | Ollama keeps its exact settings; one adapter covers most other servers | Two code paths to test | Chosen (D3) |
| One library for every provider (LiteLLM) | Hundreds of providers at once | A large dependency on the path that carries keys; hides Ollama's `think` and `num_ctx`, the two settings #155 and #158 depend on | Rejected |
| Ollama's own OpenAI-style endpoint for everything | One protocol | Cannot switch thinking off or set the context size per call, so Ollama would answer 10x slower and reload the model | Rejected |
| Settings file only | Less to build; no new write route | Changing a model means editing a file and restarting; the owner wants it in the app | Considered, not chosen by the owner (D2) |
| Local servers only, no cloud | Keeps the old promise word for word | Shuts out users who want the strongest model and accept the trade-off | Considered, not chosen by the owner (D1) |
| Key in the database | One store | Backed up, readable by admin routes, survives the wrong resets | Rejected (D8) |

## Consequences

- The chat model becomes a setting. A new model on Ollama needs nothing new; a new model on another
  server needs only its address.
- Ollama stays required, for embeddings. The app is "local embeddings, chat model of your choice".
- With a cloud model the app can do less: no wiki compile, no contextual retrieval, no bill
  extraction (R1, D5), and the Thinking switch may be hidden.
- Answer quality with other providers is unmeasured until someone measures it.
- The README promise changes (D13). The MCP privacy section and `docs/security.md` gain the cloud
  provider as a second, separate trade-off.

## Build split

Three issues, built in order. None is filed by this record.

### (a) Connection layer and adapters, settings file only

- **Scope:** `chat_provider.py` with the interface and both adapters; `chat_model.py` calls it;
  `LLM_PROVIDER`, `LLM_BASE_URL` in `config.py`, `.env.example` and `CLAUDE.md`; local addresses only
  (a non-local address fails at startup, since cloud does not exist yet); capability checks in the
  agentic check, contextual retrieval and bill extraction; provider-neutral `model_errors`; the
  `/health` `chat` object and the first-run row.
- **Tests first:** the keyword-argument snapshot; the updated `ChatOllama` guard; adapter tests
  against a fake OpenAI-style server (`httpx.MockTransport`): answer, stream, JSON reply, 401, 404,
  missing model list; a non-local address refused; strict `LLM_PROVIDER` values.
- **Accepted when:** the Ollama snapshot matches; the full local gate is green; the short Fast run
  matches the recorded row; a local LM Studio or llama.cpp server answers a question (manual check).
- **Merged by:** the coordinator after review. No key is handled here.

### (b) In-app settings page with key storage

- **Scope:** `GET /settings/model`, `PUT /settings/model`, `POST /settings/model/test` (Test
  connection, D9); the settings file and the key file (0600, tied to host, R2); a "Chat model"
  section on the Settings page with Test connection and "Reset to file settings"; `admin._redact`
  masks `_key`; the MCP server reads the same files.
- **Tests first:** key file mode is 0600; key never in any response, log line, trace or
  `/admin/config` (a canary key searched for in all of them); a host change deletes the key; no
  redirect followed; foreign `Origin` gets 403 on both write routes; Test connection reports each
  capability from a fake server; Vitest for the section, including "saved, ends in ...1234".
- **Accepted when:** all of the above, plus the full local gate. Still local addresses only.
- **Merged by: the owner himself** (D14). This is the pull request that handles the key.

### (c) Cloud opt-in, label and wording

- **Scope:** `LLM_ALLOW_CLOUD`; the cloud provider option with the what-is-sent text and typed
  confirmation; server-side checks (R3); refusal of wiki compile, contextual retrieval and bill
  extraction on cloud (R1, D5), each with its plain message; the permanent chat label and the MCP
  notice; rename `local_chat_model` to `chat_model`; README, `docs/mcp.md`, `docs/security.md`,
  ADR-004 note.
- **Tests first:** a non-local save without `allow_cloud` or with a wrong `confirm_provider` is
  refused; each refusing feature refuses with its message; the label shows exactly while a cloud
  provider is active; a Playwright test for the confirmation flow; the README sentence check in
  `test_docs_consistency.py`.
- **Accepted when:** all of the above and the full local gate.
- **Merged by:** the coordinator after review, unless the owner wants this one too.

## Resolved questions

The owner decided all four on 2026-12-20, accepting the recommendation on each.

| # | Question | Decision |
|---|---|---|
| 1 | Should wiki compile and contextual retrieval be allowed on a cloud model? Each would send whole documents. | No. They stay local-only (R1), so "the whole collection is never sent" stays true. Allowing them later would need a second, separate opt-in and a new decision. |
| 2 | Is a model server on another computer at home "local"? | No. It needs the cloud steps and shows the label, because passages cross the network. A user-filled `LLM_LOCAL_HOSTS` list would need a new decision. |
| 3 | What proves issue (a) left Ollama unchanged? | The keyword-argument snapshot test plus the 4-minute Fast run for issue (a). The full three-mode run with the judge runs once, at the end of M14. |
| 4 | Where does the in-app choice live? | In a file under `.local/` (`LLM_SETTINGS_PATH`), not a database table. A database reset does not reset the model, and the MCP server reads it without the database. |
