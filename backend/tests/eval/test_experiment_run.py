"""The live experiment run: one configuration, end to end (``-m eval``, #290).

Started by ``python -m tests.eval.experiment <name>`` (``make experiment``),
which puts the configuration into the process environment before this
module, and the app, are imported. Run directly without
``EXPERIMENT_CONFIG`` it skips, so a plain ``pytest -m eval`` never wipes
the test database for a 40-minute run nobody asked for.

Steps (docs/evaluation.md, "Experiments"):

1. Check that the app's settings took the configuration.
2. Drop and re-migrate the test database, index the golden corpus, time it.
3. Score retrieval on that index (``retrieval_metrics``).
4. Start a real ``uvicorn`` on a free 127.0.0.1 port; per mode, wait for a
   quiet machine (``quiet_gate.py``, #291), then ask the 42 golden
   questions through ``POST /query/stream``, the chat's own path,
   timing the first token and the ``done`` event; read Ollama's ``/api/ps``
   after each answer for the memory column.
5. Unload the chat model when it is not the judge, then judge every grounded
   answer that did not refuse with the constant judge (``JUDGE_MODEL``).
6. Write one result file per mode and unload every model the run used.

Why a real server rather than ``TestClient``: the test client hands back the
response only when the app has finished, so time to first token would equal
the total time. Only a real socket shows when the first token left.
"""

import asyncio
import json
import os
import platform
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from tests.eval import experiment_results as er
from tests.eval import retrieval_metrics as rm
from tests.eval.answer_checks import REFUSAL, faithfulness
from tests.eval.experiment_config import (
    REPO_ROOT,
    ExperimentConfig,
    get_config,
    settings_mismatches,
)
from tests.eval.experiment_table import RUNS_DIR
from tests.eval.golden_corpus import write_corpus
from tests.eval.golden_set import GOLDEN_CASES
from tests.eval.quiet_gate import gate_settings, wait_for_quiet
from tests.eval.test_retrieval_metrics import CANDIDATE_CHUNKS, MEASURED_CASES

# Same ceiling for one stuck judge call as the slow tier (test_golden_set.py).
os.environ.setdefault("DEEPEVAL_PER_ATTEMPT_TIMEOUT_SECONDS_OVERRIDE", "600")

pytestmark = pytest.mark.eval

BACKEND_DIR = Path(__file__).resolve().parents[2]
# One question may take a while on a slow model in High mode; never forever.
ANSWER_TIMEOUT_S = 300.0
SERVER_START_TIMEOUT_S = 90.0


def _config() -> ExperimentConfig:
    """The configuration the runner started us with; skip when there is none."""
    name = os.environ.get("EXPERIMENT_CONFIG")
    if not name:
        pytest.skip("start with `make experiment CONFIG=<name>` (#290)")
    return get_config(name)


def _modes(config: ExperimentConfig) -> tuple[str, ...]:
    """``EXPERIMENT_MODES`` (comma-separated), else every mode of the config."""
    text = os.environ.get("EXPERIMENT_MODES", "")
    return tuple(m for m in config.modes if m in text.split(",")) or config.modes


def _judge_on() -> bool:
    return os.environ.get("EXPERIMENT_JUDGE", "on").strip().lower() != "off"


async def _clean_index() -> float:
    """Drop and re-migrate every app table, index the corpus; ingest seconds."""
    from app.core.reset_db import reset_db
    from app.services.ingestion import IngestService

    await reset_db()
    with tempfile.TemporaryDirectory(prefix="experiment-corpus-") as folder:
        write_corpus(Path(folder))
        started = time.perf_counter()
        await IngestService().ingest_folder(folder_path=folder, source_type="local")
        return round(time.perf_counter() - started, 1)


async def _retrieval_report() -> dict:
    """The retrieval tier's report on the fresh index (raw namespace)."""
    from app.services.retrieval import RetrievalService

    retriever = RetrievalService()
    results = []
    for case in MEASURED_CASES:
        docs = await retriever.retrieve(
            case["question"], top_k=CANDIDATE_CHUNKS, namespace="raw"
        )
        results.append(rm.score_case(case, docs))
    return rm.build_report(results, meta={})


def _skip_unless_judge_pulled() -> None:
    """Skip the run, before indexing, when the judge model is not pulled (#304)."""
    from tests.eval.ollama_judge import judge_missing_message

    pulled = [m["name"] for m in _ollama("/api/tags").get("models", [])]
    message = judge_missing_message(er.JUDGE_MODEL, pulled)
    if message:
        pytest.skip(message)


@pytest_asyncio.fixture(scope="session")
async def experiment_index(require_db, require_ollama) -> dict:
    """Configuration checked, clean index built and scored, once per run."""
    from app.core.config import settings

    config = _config()
    mismatches = settings_mismatches(config, settings)
    assert not mismatches, f"settings did not take the configuration: {mismatches}"
    if _judge_on():
        _skip_unless_judge_pulled()
    ingest_seconds = await _clean_index()
    report = await _retrieval_report()
    return {
        "config": config,
        "ingest_seconds": ingest_seconds,
        "retrieval": er.retrieval_summary(report),
    }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(base_url: str, server: subprocess.Popen) -> None:
    """Poll ``/health`` until the server answers or the deadline passes."""
    deadline = time.monotonic() + SERVER_START_TIMEOUT_S
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"backend exited with {server.returncode}")
        try:
            if httpx.get(f"{base_url}/health", timeout=2).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    raise TimeoutError("backend did not answer /health in time")


@contextmanager
def backend_server() -> Iterator[str]:
    """A real ``uvicorn`` with this process's environment; yields its URL."""
    port = _free_port()
    command = [sys.executable, "-m", "uvicorn", "app.main:app"]
    command += ["--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"]
    server = subprocess.Popen(command, cwd=BACKEND_DIR, env=dict(os.environ))
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_health(base_url, server)
        yield base_url
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


async def _ask(
    client: httpx.AsyncClient, base_url: str, question: str, mode: str
) -> tuple[str, list[str], float, float]:
    """One streamed question: ``(answer, cited, total s, first token s)``."""
    started = time.perf_counter()
    first: float | None = None
    body = {"question": question, "mode": mode}
    async with client.stream("POST", f"{base_url}/query/stream", json=body) as resp:
        resp.raise_for_status()
        async for event, data in _events(resp):
            if event == "token" and first is None:
                first = time.perf_counter() - started
            elif event == "done":
                total = time.perf_counter() - started
                cited = [s["file_path"] for s in data["sources"]]
                return data["answer"], cited, total, first or total
            elif event == "error":
                total = time.perf_counter() - started
                return f"[error] {data['message']}", [], total, first or total
    raise RuntimeError("stream ended without a done or error event")


async def _events(resp: httpx.Response) -> AsyncIterator[tuple[str, dict]]:
    """Parsed SSE events as they arrive."""
    pending: list[str] = []
    async for line in resp.aiter_lines():
        pending.append(line)
        if line == "":
            for parsed in er.parse_sse(pending):
                yield parsed
            pending = []


def _ollama(path: str) -> dict:
    """GET a JSON endpoint of the host's Ollama (version, tags, ps)."""
    from app.core.config import settings

    resp = httpx.get(f"{settings.ollama_base_url.rstrip('/')}{path}", timeout=10)
    resp.raise_for_status()
    return resp.json()


async def _ask_all(base_url: str, mode: str) -> tuple[list[er.AnswerRecord], int]:
    """Every golden question in one mode; records and the peak loaded bytes."""
    records, peak = [], 0
    async with httpx.AsyncClient(timeout=ANSWER_TIMEOUT_S) as client:
        for case in GOLDEN_CASES:
            answer, cited, total, first = await _ask(
                client, base_url, case["question"], mode
            )
            records.append(er.record_answer(case, answer, cited, total, first))
            peak = max(peak, er.loaded_bytes(_ollama("/api/ps")))
    correct = sum(r.passed for r in records)
    median = statistics.median(r.total_seconds for r in records)
    print(f"\n{mode}: {correct}/{len(records)} correct, median {median:.1f} s")
    return records, peak


def _unload(*models: str) -> None:
    """``ollama stop`` each model (frees memory; never restarts Ollama)."""
    ollama = shutil.which("ollama")
    if ollama is None:
        print("ollama CLI not found: models left loaded")
        return
    for model in dict.fromkeys(models):
        subprocess.run([ollama, "stop", model], check=False, capture_output=True)


async def _judge(records: list[er.AnswerRecord]) -> list[er.JudgeVerdict]:
    """Faithfulness of every grounded answer that did not refuse."""
    from tests.eval.ollama_judge import build_judge

    judge = build_judge(model=er.JUDGE_MODEL)
    cases = {case["id"]: case for case in GOLDEN_CASES}
    verdicts = []
    for record in records:
        if record.kind != "grounded" or record.answer == REFUSAL:
            continue
        case, cited = cases[record.case_id], list(record.cited)
        try:
            score, _ = await asyncio.to_thread(
                faithfulness, case, record.answer, cited, judge
            )
            verdicts.append(er.JudgeVerdict(record.case_id, score))
        except Exception as exc:  # any judge failure is recorded, not raised
            error = f"{type(exc).__name__}: {exc}"[:300]
            verdicts.append(er.JudgeVerdict(record.case_id, None, error))
    return verdicts


def _code_version() -> str:
    """Short commit hash, ``-dirty`` when code (not docs) has local changes."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False
        ).stdout.strip()

    dirty = git("status", "--porcelain", "--", ".", ":(exclude)docs")
    return git("rev-parse", "--short", "HEAD") + ("-dirty" if dirty else "")


def _machine() -> str:
    """Processor architecture, OS and memory, e.g. ``arm64 Darwin, 24 GB``."""
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return f"{platform.machine()} {platform.system()}, {memory / 2**30:.0f} GB"


def _runtime(config: ExperimentConfig, answered: dict) -> dict:
    """Provenance and cost facts for one row.

    The load average is the answer phase's own, start and end, and the
    quiet gate's report sits beside it (#291).
    """
    tags = _ollama("/api/tags")
    return {
        "date": date.today().isoformat(),
        "code_version": _code_version(),
        "ollama_version": _ollama("/api/version").get("version"),
        "machine": _machine(),
        "load_average": answered["load"],
        "quiet_gate": answered["gate"],
        "chat_model_bytes": er.model_bytes(tags, config.chat_model),
        "embedding_model_bytes": er.model_bytes(tags, config.embedding_model),
        "peak_loaded_bytes": answered["peak"],
    }


def _one_minute_load() -> float:
    return round(os.getloadavg()[0], 1)


async def _answer_modes(modes: tuple[str, ...]) -> dict[str, dict]:
    """Ask every mode against one server, each after the quiet gate.

    Returns per mode: records, peak memory, the gate's report and the load
    average at the start and end of the timed answer phase.
    """
    threshold, max_wait = gate_settings(os.environ)
    answered: dict[str, dict] = {}
    with backend_server() as base_url:
        for mode in modes:
            gate = await asyncio.to_thread(wait_for_quiet, threshold, max_wait)
            print(f"\n{mode}: quiet gate {gate.as_dict()}")
            load_start = _one_minute_load()
            records, peak = await _ask_all(base_url, mode)
            answered[mode] = {
                "records": records,
                "peak": peak,
                "gate": gate.as_dict(),
                "load": {"start": load_start, "end": _one_minute_load()},
            }
    return answered


def _write(index: dict, mode: str, answered: dict, verdicts) -> Path:
    """Build and write one mode's result file; returns its path."""
    config = index["config"]
    result = er.build_result(
        config=config,
        mode=mode,
        records=answered["records"],
        judge=er.judge_summary(verdicts),
        verdicts={v.case_id: v for v in verdicts or []},
        retrieval=index["retrieval"],
        ingest_seconds=index["ingest_seconds"],
        runtime=_runtime(config, answered),
    )
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = er.result_file(RUNS_DIR, config.name, mode)
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return path


async def test_experiment_run(experiment_index: dict) -> None:
    """Answer, judge and record every mode of the configuration."""
    config = experiment_index["config"]
    modes = _modes(config)
    try:
        answered = await _answer_modes(modes)
        if config.chat_model != er.JUDGE_MODEL:
            _unload(config.chat_model)  # never two big models in memory at once
        for mode in modes:
            verdicts = await _judge(answered[mode]["records"]) if _judge_on() else None
            path = _write(experiment_index, mode, answered[mode], verdicts)
            print(f"wrote {path.relative_to(REPO_ROOT)}")
    finally:
        _unload(config.chat_model, er.JUDGE_MODEL, config.embedding_model)
    assert all(len(a["records"]) == len(GOLDEN_CASES) for a in answered.values())
