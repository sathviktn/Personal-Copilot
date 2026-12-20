"""Tests for ``make setup`` (``scripts/setup_local.py``, #205) and the
hardware tiers it recommends (``scripts/model_tiers.json``, #206).

The script lives outside ``backend/`` because it runs *before* the backend
venv exists (plain ``python3``, standard library only), so it is loaded here
by path. Every side effect goes through a ``System`` object; these tests
hand it a :class:`FakeSystem` that answers from canned state, so they need
no Docker, no Ollama, no network and never touch the real repo: each test
works in a throwaway copy of the files the script reads (``tmp_path``).
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "setup_local.py"
TIERS_FILE = REPO_ROOT / "scripts" / "model_tiers.json"
DEV_GUIDE = REPO_ROOT / "docs" / "development-guide.md"
README = REPO_ROOT / "README.md"
MAKEFILE = REPO_ROOT / "Makefile"

# Names of the two env files, kept in one place. The real local env file is
# never read or written by these tests: they only ever exist under tmp_path.
LOCAL_ENV_NAME = "." + "env"
EXAMPLE_ENV_NAME = LOCAL_ENV_NAME + ".example"

EXAMPLE_ENV_TEXT = (
    "# LLM\n"
    "LLM_MODEL=qwen3.5:9b\n"
    "LLM_PROVIDER=ollama\n"
    "LLM_NUM_CTX=8192            # one context size for every qwen3 call\n"
    "OLLAMA_BASE_URL=http://localhost:11434\n"
)

GIB = 1024**3


def _load_script() -> ModuleType:
    """Import ``scripts/setup_local.py`` as a module (it is not a package)."""
    spec = importlib.util.spec_from_file_location("setup_local", SCRIPT)
    assert spec and spec.loader, f"cannot load {SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    sys.modules["setup_local"] = module  # dataclasses resolve types via this
    spec.loader.exec_module(module)
    return module


setup_local = _load_script()


class FakeSystem:
    """Canned answers for every probe the script makes, plus a call log.

    Mutating commands update the fake state the way the real tool would
    (``ollama pull`` adds the model, ``npm ci`` writes npm's hidden
    lockfile), so a second run sees a set-up machine, as in real life.
    """

    def __init__(self, root: Path, out: io.StringIO, **state: object) -> None:
        self.root = root
        self.out = out
        self.tools = set(
            state.get("tools", {"docker", "uv", "node", "npm", "ollama"})  # type: ignore[call-overload]
        )
        self.docker_running = state.get("docker_running", True)
        self.node_version = state.get("node_version", "v26.3.1")
        self.ollama_up = state.get("ollama_up", True)
        self.models = list(
            state.get("models", ["qwen3.5:9b", "nomic-embed-text:latest"])  # type: ignore[call-overload]
        )
        self.memory_gb = state.get("memory_gb", 24)
        self.busy_ports = set(state.get("busy_ports", ()))  # type: ignore[call-overload]
        self.uv_in_sync = state.get("uv_in_sync", True)
        self.pull_rc = state.get("pull_rc", 0)
        self.calls: list[list[str]] = []
        self.output_at_pull: list[str] = []

    # -- probes -----------------------------------------------------------
    def which(self, name: str) -> str | None:
        return f"/usr/bin/{name}" if name in self.tools else None

    def http_get(self, url: str, timeout: float = 2.0) -> str | None:
        if not self.ollama_up:
            return None
        assert url.endswith("/api/tags"), url
        return json.dumps({"models": [{"name": m} for m in self.models]})

    def memory_bytes(self) -> int | None:
        if self.memory_gb is None:
            return None
        return int(float(self.memory_gb) * GIB)  # type: ignore[arg-type]

    def port_in_use(self, port: int) -> bool:
        return port in self.busy_ports

    # -- commands ---------------------------------------------------------
    def run(
        self, args: list[str], cwd: Path | None = None, capture: bool = True
    ) -> tuple[int, str]:
        self.calls.append(list(args))
        handler = {
            "docker": self._docker,
            "uv": self._uv,
            "node": self._node,
            "npm": self._npm,
            "ollama": self._ollama,
        }[args[0]]
        return handler(args)

    def _docker(self, args: list[str]) -> tuple[int, str]:
        return (0, "29.1.0\n") if self.docker_running else (1, "Cannot connect\n")

    def _uv(self, args: list[str]) -> tuple[int, str]:
        if args[1] == "--version":
            return 0, "uv 0.11.7\n"
        if "--check" in args:
            return (0, "") if self.uv_in_sync else (1, "Would install 3 packages\n")
        self.uv_in_sync = True
        (self.root / "backend" / ".venv").mkdir(exist_ok=True)
        return 0, ""

    def _node(self, args: list[str]) -> tuple[int, str]:
        return 0, f"{self.node_version}\n"

    def _npm(self, args: list[str]) -> tuple[int, str]:
        modules = self.root / "frontend" / "node_modules"
        modules.mkdir(exist_ok=True)
        (modules / ".package-lock.json").write_text("{}")
        return 0, ""

    def _ollama(self, args: list[str]) -> tuple[int, str]:
        assert args[1] == "pull", args
        self.output_at_pull.append(self.out.getvalue())
        if self.pull_rc == 0:
            self.models.append(args[2])
        return int(self.pull_rc), ""  # type: ignore[call-overload]


MUTATING = (["uv", "sync", "--locked"], ["npm", "ci"])


def _mutating_calls(fake: FakeSystem) -> list[list[str]]:
    """Calls that would change the machine (installs, downloads)."""
    return [
        c
        for c in fake.calls
        if (c[0] == "ollama" and c[1] == "pull")
        or c == MUTATING[1]
        or (c[:3] == MUTATING[0] and "--check" not in c)
    ]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A minimal fake checkout: the files the script reads, nothing more."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "model_tiers.json").write_text(TIERS_FILE.read_text())
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / ".nvmrc").write_text("26\n")
    (tmp_path / "frontend" / "package-lock.json").write_text("{}")
    (tmp_path / "backend").mkdir()
    (tmp_path / EXAMPLE_ENV_NAME).write_text(EXAMPLE_ENV_TEXT)
    return tmp_path


def _make_ready(repo: Path) -> None:
    """Put the fake checkout in the state a finished ``make setup`` leaves."""
    (repo / LOCAL_ENV_NAME).write_text(EXAMPLE_ENV_TEXT)
    (repo / "backend" / ".venv").mkdir()
    modules = repo / "frontend" / "node_modules"
    modules.mkdir()
    (modules / ".package-lock.json").write_text("{}")


def _run(repo: Path, *args: str, **state: object) -> tuple[int, str, FakeSystem]:
    """Run the script's ``main`` against the fake checkout and fake system."""
    out = io.StringIO()
    fake = FakeSystem(repo, out, **state)
    code = setup_local.main(list(args), system=fake, root=repo, out=out)
    return code, out.getvalue(), fake


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every file under ``root`` with its bytes, to prove nothing changed."""
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# -- every check passing ----------------------------------------------------


def test_ready_machine_check_mode_is_all_green_and_exits_zero(repo: Path) -> None:
    _make_ready(repo)

    code, output, fake = _run(repo, "--check")

    assert code == 0, output
    assert "[FAIL]" not in output and "[warn]" not in output
    assert "[todo]" not in output
    for name in ("Docker", "uv", "Node", "Ollama", "Models", "Ports"):
        assert re.search(rf"\[ ok \] {name}", output), f"{name} not green:\n{output}"
    assert output.rstrip().splitlines()[-1].strip() == "Next: make compose-up"
    assert _mutating_calls(fake) == []


# -- each check failing -----------------------------------------------------


@pytest.mark.parametrize(
    ("state", "problem", "fix"),
    [
        ({"tools": {"uv", "node", "npm", "ollama"}}, "Docker", "Install Docker"),
        ({"docker_running": False}, "daemon is not running", "Start Docker"),
        ({"tools": {"docker", "node", "npm", "ollama"}}, "uv", "astral.sh/uv"),
        ({"tools": {"docker", "uv", "npm", "ollama"}}, "Node", "nvm install 26"),
        ({"node_version": "v24.11.0"}, "found v24.11.0, need 26", "nvm install 26"),
        ({"tools": {"docker", "uv", "node", "ollama"}}, "npm", "Node 26"),
        ({"tools": {"docker", "uv", "node", "npm"}}, "Ollama", "ollama.com/download"),
        ({"ollama_up": False}, "not reachable", "ollama serve"),
        (
            {"models": ["nomic-embed-text:latest"]},
            "qwen3.5:9b",
            "ollama pull qwen3.5:9b",
        ),
        (
            {"models": ["qwen3.5:9b"]},
            "nomic-embed-text",
            "ollama pull nomic-embed-text",
        ),
    ],
    ids=[
        "docker-missing",
        "docker-stopped",
        "uv-missing",
        "node-missing",
        "node-wrong-major",
        "npm-missing",
        "ollama-missing",
        "ollama-stopped",
        "chat-model-missing",
        "embedding-model-missing",
    ],
)
def test_each_failing_check_names_the_problem_and_fix(
    repo: Path, state: dict, problem: str, fix: str
) -> None:
    _make_ready(repo)

    code, output, _ = _run(repo, "--check", **state)

    assert code == 1, output
    fail_lines = [line for line in output.splitlines() if "[FAIL]" in line]
    assert any(problem in line for line in fail_lines), output
    assert fix in output, output
    assert "Next: fix the [FAIL] items above, then run: make setup-check" in output


def test_busy_port_warns_with_fix_but_does_not_fail(repo: Path) -> None:
    """A port in use is a run-time conflict, not a broken install."""
    _make_ready(repo)

    code, output, _ = _run(repo, "--check", busy_ports={8000})

    assert code == 0, output
    assert re.search(r"\[warn\] Ports\s+8000 in use", output), output
    assert "lsof -nP -iTCP:8000 -sTCP:LISTEN" in output


def test_failed_model_pull_fails_setup(repo: Path) -> None:
    _make_ready(repo)

    code, output, _ = _run(repo, models=["nomic-embed-text:latest"], pull_rc=1)

    assert code == 1, output
    assert "ollama pull qwen3.5:9b" in output


# -- check-only mode changes nothing ----------------------------------------


def test_check_mode_changes_nothing_on_a_fresh_clone(repo: Path) -> None:
    before = _snapshot(repo)

    code, output, fake = _run(repo, "--check", uv_in_sync=False)

    assert _snapshot(repo) == before
    assert _mutating_calls(fake) == []
    assert not (repo / LOCAL_ENV_NAME).exists()
    assert "would create" in output and "would run uv sync" in output
    assert "would run npm ci" in output
    assert code == 0, output
    assert output.rstrip().splitlines()[-1].strip() == "Next: make setup"


def test_check_mode_reports_missing_models_without_pulling(repo: Path) -> None:
    code, output, fake = _run(repo, "--check", models=[])

    assert code == 1
    assert _mutating_calls(fake) == []
    assert "~7.6 GB" in output  # says how big the download would be


# -- setup mode -------------------------------------------------------------


def test_setup_on_fresh_clone_installs_and_prints_downloads_first(repo: Path) -> None:
    code, output, fake = _run(repo, models=[], uv_in_sync=False)

    assert code == 0, output
    assert ["uv", "sync", "--locked"] in fake.calls
    assert ["npm", "ci"] in fake.calls
    pulls = [c[2] for c in fake.calls if c[:2] == ["ollama", "pull"]]
    assert pulls == ["nomic-embed-text", "qwen3.5:9b"]
    # The download list is printed before the first pull starts.
    assert "Will download" in fake.output_at_pull[0]
    assert "qwen3.5:9b (~7.6 GB)" in fake.output_at_pull[0]
    assert output.rstrip().splitlines()[-1].strip() == "Next: make compose-up"


def test_second_setup_run_changes_nothing_and_says_so(repo: Path) -> None:
    out = io.StringIO()
    fake = FakeSystem(repo, out, models=[], uv_in_sync=False)
    assert setup_local.main([], system=fake, root=repo, out=out) == 0
    env_after_first = (repo / LOCAL_ENV_NAME).read_bytes()
    first_calls = len(fake.calls)

    out2 = io.StringIO()
    fake.out = out2
    code = setup_local.main([], system=fake, root=repo, out=out2)

    assert code == 0, out2.getvalue()
    assert (repo / LOCAL_ENV_NAME).read_bytes() == env_after_first
    second = FakeSystem(repo, out2)
    second.calls = fake.calls[first_calls:]
    assert _mutating_calls(second) == []
    assert "Nothing changed" in out2.getvalue()


def test_existing_env_file_is_left_untouched(repo: Path) -> None:
    _make_ready(repo)
    custom = "LLM_MODEL=my-model:1b\nLLM_NUM_CTX=4096\n"
    (repo / LOCAL_ENV_NAME).write_text(custom)

    code, output, fake = _run(repo, models=["nomic-embed-text:latest", "my-model:1b"])

    assert code == 0, output
    assert (repo / LOCAL_ENV_NAME).read_text() == custom
    # The configured model, not the tier's, is the one that must be present.
    assert not [c for c in fake.calls if c[:2] == ["ollama", "pull"]]
    assert "left unchanged" in output
    assert "LLM_MODEL=qwen3.5:9b" in output  # the tier recommendation is shown


def test_new_env_file_gets_the_recommended_tier_settings(repo: Path) -> None:
    code, output, _ = _run(
        repo, memory_gb=16, models=["nomic-embed-text:latest", "qwen3:8b"]
    )

    assert code == 0, output
    created = (repo / LOCAL_ENV_NAME).read_text()
    assert "LLM_MODEL=qwen3:8b\n" in created
    assert re.search(r"^LLM_NUM_CTX=8192\b", created, re.MULTILINE)
    assert "LLM_PROVIDER=ollama" in created  # everything else copied verbatim
    assert (repo / LOCAL_ENV_NAME).stat().st_mode & 0o077 == 0  # owner-only


def test_unknown_memory_warns_and_uses_the_measured_default(repo: Path) -> None:
    _make_ready(repo)

    code, output, _ = _run(repo, "--check", memory_gb=None)

    assert code == 0, output
    assert "[warn] Memory" in output
    assert "LLM_MODEL=qwen3.5:9b" in output


def test_recommendation_prints_both_settings_and_measured_status(repo: Path) -> None:
    _make_ready(repo)

    _, output, _ = _run(repo, "--check", memory_gb=16)

    assert "LLM_MODEL=qwen3:8b" in output and "LLM_NUM_CTX=8192" in output
    assert "recommended, not yet measured" in output


# -- tier selection at the memory boundaries -------------------------------


@pytest.mark.parametrize(
    ("memory_gb", "model"),
    [
        (64, "qwen3.5:9b"),
        (24, "qwen3.5:9b"),
        (23.0, "qwen3.5:9b"),  # Linux reports a little under the nominal size
        (22.9, "qwen3:8b"),
        (16, "qwen3:8b"),
        (15.0, "qwen3:8b"),
        (14.9, "qwen3:4b"),
        (8, "qwen3:4b"),
        (7.0, "qwen3:4b"),
        (4, "qwen3:4b"),  # below every tier: smallest, with a warning
        (None, "qwen3.5:9b"),  # unknown: the measured default
    ],
)
def test_select_tier_boundaries(memory_gb: float | None, model: str) -> None:
    tiers = json.loads(TIERS_FILE.read_text())["tiers"]
    assert setup_local.select_tier(tiers, memory_gb)["llm_model"] == model


def test_below_smallest_tier_warns(repo: Path) -> None:
    _make_ready(repo)

    code, output, _ = _run(
        repo, "--check", memory_gb=4, models=["nomic-embed-text:latest", "qwen3.5:9b"]
    )

    assert "[warn] Memory" in output and "below" in output
    assert code == 0


# -- the tier table as data -------------------------------------------------


def test_tier_data_is_consistent_with_config_defaults() -> None:
    from app.core.config import Settings

    data = json.loads(TIERS_FILE.read_text())
    assert data["embedding_model"] == Settings.model_fields["embed_model"].default
    measured = [t for t in data["tiers"] if t["status"] == "measured"]
    assert len(measured) == 1
    assert measured[0]["llm_model"] == Settings.model_fields["llm_model"].default
    assert measured[0]["llm_num_ctx"] == Settings.model_fields["llm_num_ctx"].default
    for tier in data["tiers"]:
        assert tier["status"] in {"measured", "recommended, not yet measured"}
        assert tier["llm_num_ctx"] >= 2048  # config.py's lower bound
    mins = [t["min_memory_gb"] for t in data["tiers"]]
    assert mins == sorted(mins, reverse=True), "tiers must be largest first"


def test_default_chat_model_is_the_measured_24gb_choice() -> None:
    """#304: qwen3.5:9b is the default after the #291 comparison.

    The config default, the 24 GB tier, the dev script's first-run hint and the
    CI environment must all name the same model, so a fresh clone pulls the
    model the app asks for.
    """
    from app.core.config import Settings

    default = Settings.model_fields["llm_model"].default
    assert default == "qwen3.5:9b"
    tiers = json.loads(TIERS_FILE.read_text())["tiers"]
    assert tiers[0]["llm_model"] == default
    assert tiers[0]["download_gb"] == 7.6
    dev_script = (REPO_ROOT / "scripts" / "dev-backend.sh").read_text()
    assert f"ollama pull {default}" in dev_script
    ci = (REPO_ROOT / ".github" / "workflows" / "ci-backend.yml").read_text()
    assert f"LLM_MODEL: {default}" in ci


def test_smaller_tiers_keep_their_unmeasured_recommendations() -> None:
    """#304 changes the 24 GB tier only; nothing is claimed for unmeasured hardware."""
    tiers = json.loads(TIERS_FILE.read_text())["tiers"]
    assert [(t["llm_model"], t["status"]) for t in tiers[1:]] == [
        ("qwen3:8b", "recommended, not yet measured"),
        ("qwen3:4b", "recommended, not yet measured"),
    ]


def _assert_tier_table(doc: Path) -> None:
    """Every tier in the JSON has a table row in ``doc`` with its settings."""
    text = doc.read_text()
    for tier in json.loads(TIERS_FILE.read_text())["tiers"]:
        row = next(
            (
                line
                for line in text.splitlines()
                if line.startswith("|")
                and f"`{tier['llm_model']}`" in line
                and f"| {tier['status']} |" in line  # skips e.g. tech-stack rows
            ),
            None,
        )
        assert row, f"no tier row for {tier['llm_model']} in {doc.name}"
        assert f"`{tier['llm_num_ctx']}`" in row
        assert f"~{tier['download_gb']} GB" in row
    assert "make setup" in text


def test_docs_tier_table_matches_the_data() -> None:
    """The tier table lives in the development guide.

    The README carried a copy until #280; the front page now links to the
    guide instead, so the one remaining table is checked here.
    """
    _assert_tier_table(DEV_GUIDE)


def _section(text: str, heading: str) -> str:
    """One ``## `` section of a Markdown document, heading included."""
    start = text.index(heading)
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def test_readme_quickstart_leads_with_make_setup() -> None:
    """#208: the README's quick path runs ``make setup`` before Compose."""
    try_it = _section(README.read_text(), "## Try it")
    assert try_it.index("make setup") < try_it.index("make compose-up")


def test_dev_guide_quick_start_leads_with_make_setup() -> None:
    """#208, moved in #280: the detailed quick start splits both run paths."""
    quickstart = _section(DEV_GUIDE.read_text(), "## Quick start in detail")
    assert quickstart.index("make setup") < quickstart.index("make compose-up")
    assert "make dev-be" in quickstart and "make dev-fe" in quickstart
    assert "Troubleshooting" in quickstart


@pytest.mark.parametrize("doc", [DEV_GUIDE, README], ids=lambda p: p.name)
def test_onboarding_docs_name_no_external_viewer(doc: Path) -> None:
    """Onboarding stays in the app: no external DB or trace viewer (#183, #208)."""
    text = doc.read_text().lower()
    for viewer in ("supabase", "adminer", "langfuse", "pgadmin"):
        assert viewer not in text, f"{doc.name} mentions {viewer}"


# -- wiring -----------------------------------------------------------------


def test_makefile_exposes_setup_and_check_targets() -> None:
    makefile = MAKEFILE.read_text()
    assert re.search(r"^setup:\n\tpython3 scripts/setup_local.py\n", makefile, re.M)
    assert re.search(
        r"^setup-check:\n\tpython3 scripts/setup_local.py --check\n", makefile, re.M
    )


def test_script_parses_as_python_3_9() -> None:
    """``make setup`` runs the system ``python3``: macOS ships 3.9."""
    ast.parse(SCRIPT.read_text(), feature_version=(3, 9))
