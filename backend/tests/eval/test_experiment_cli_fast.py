"""Fast tests for ``python -m tests.eval.experiment`` (#290).

The command turns a configuration name into process environment and one
``pytest -m eval`` call, then regenerates the table. Only the pure parts
are tested here; the live run itself is ``test_experiment_run.py``.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.eval import experiment as cli
from tests.eval.experiment_config import ExperimentConfig
from tests.eval.quiet_gate import ENV_MAX_LOAD, ENV_MAX_WAIT

CONFIG = ExperimentConfig(
    name="baseline",
    chat_model="qwen3:14b",
    embedding_model="nomic-embed-text",
    chunk_size=400,
    chunk_overlap=50,
    modes=("fast", "medium", "high"),
)


def test_modes_default_to_the_configuration() -> None:
    assert cli.parse_modes("", CONFIG) == ("fast", "medium", "high")


def test_modes_subset_keeps_golden_order() -> None:
    assert cli.parse_modes("high, fast", CONFIG) == ("fast", "high")


def test_modes_outside_the_configuration_are_refused() -> None:
    narrow = CONFIG.model_copy(update={"modes": ("fast",)})

    with pytest.raises(ValueError, match="medium"):
        cli.parse_modes("medium", narrow)


def test_run_env_layers_config_over_the_caller_environment() -> None:
    base = {"PATH": "/bin", "LLM_MODEL": "something-else", "CHUNK_SIZE": "999"}

    env = cli.run_env(CONFIG, ("fast",), judge=False, base_env=base)

    assert env["PATH"] == "/bin"
    assert env["LLM_MODEL"] == "qwen3:14b"
    assert env["CHUNK_SIZE"] == "400"
    assert env["EXPERIMENT_CONFIG"] == "baseline"
    assert env["EXPERIMENT_MODES"] == "fast"
    assert env["EXPERIMENT_JUDGE"] == "off"


def test_run_env_passes_the_quiet_gate_overrides() -> None:
    env = cli.run_env(
        CONFIG, ("fast",), judge=True, base_env={}, quiet_load=6.0, quiet_wait=60.0
    )

    assert env[ENV_MAX_LOAD] == "6.0"
    assert env[ENV_MAX_WAIT] == "60.0"


def test_run_env_leaves_the_gate_to_the_caller_by_default() -> None:
    base = {ENV_MAX_LOAD: "5"}

    env = cli.run_env(CONFIG, ("fast",), judge=True, base_env=base)

    assert env[ENV_MAX_LOAD] == "5"
    assert ENV_MAX_WAIT not in env


def test_pytest_command_selects_only_the_live_run() -> None:
    command = cli.pytest_command()

    assert command[:3] == [sys.executable, "-m", "pytest"]
    assert "tests/eval/test_experiment_run.py" in command
    assert command[command.index("-m", 3) + 1] == "eval"
    assert "--no-cov" in command


def test_unknown_configuration_exits_2_without_running(monkeypatch, capsys) -> None:
    def refuse(*args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("pytest must not start")

    monkeypatch.setattr(subprocess, "run", refuse)

    assert cli.main(["no-such-config"]) == 2
    assert "no configuration" in capsys.readouterr().err


def test_success_regenerates_the_table(monkeypatch, tmp_path: Path) -> None:
    calls = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kwargs: (
            calls.append((command, kwargs)) or subprocess.CompletedProcess(command, 0)
        ),
    )
    monkeypatch.setattr(cli, "update_doc", lambda: calls.append("table") or True)

    argv = ["baseline", "--modes", "fast", "--judge", "off", "--quiet-load", "5.5"]
    assert cli.main(argv) == 0
    command, kwargs = calls[0]
    assert kwargs["env"]["EXPERIMENT_MODES"] == "fast"
    assert kwargs["env"][ENV_MAX_LOAD] == "5.5"
    assert kwargs["cwd"] == cli.BACKEND_DIR
    assert calls[-1] == "table"


def test_failed_run_leaves_the_table_alone(monkeypatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1),
    )
    monkeypatch.setattr(
        cli, "update_doc", lambda: pytest.fail("table must not be rebuilt")
    )

    assert cli.main(["baseline"]) == 1
