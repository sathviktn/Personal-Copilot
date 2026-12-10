"""Run one named experiment configuration end to end (#290).

``make experiment CONFIG=<name>`` runs this. It looks the configuration up
in ``docs/experiments/configurations.json``, turns it into process
environment (never a dotenv file), and starts the live run,
``pytest -m eval tests/eval/test_experiment_run.py``, in a child process.
The child is needed because the app reads its settings once, at import:
the configuration must be in the environment before anything imports
``app``. When the run succeeds, the "Experiments" table in
``docs/evaluation.md`` is regenerated from the result files.

Usage, from ``backend/``::

    uv run python -m tests.eval.experiment baseline
    uv run python -m tests.eval.experiment baseline --modes fast --judge off
    uv run python -m tests.eval.experiment baseline --quiet-load 6 --quiet-wait 300

``--quiet-load`` / ``--quiet-wait`` override the quiet-machine gate that
runs before each timed answer phase (``quiet_gate.py``, #291).
"""

import argparse
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from tests.eval.experiment_config import (
    ExperimentConfig,
    get_config,
    settings_env,
)
from tests.eval.experiment_table import update_doc
from tests.eval.golden_set import ANSWER_MODES
from tests.eval.quiet_gate import ENV_MAX_LOAD, ENV_MAX_WAIT

BACKEND_DIR = Path(__file__).resolve().parents[2]

LIVE_RUN = "tests/eval/test_experiment_run.py"


def parse_modes(text: str, config: ExperimentConfig) -> tuple[str, ...]:
    """The modes to ask in: ``text`` (comma-separated) or all of the config's.

    Raises:
        ValueError: A mode the configuration does not list.
    """
    wanted = {part.strip().lower() for part in text.split(",") if part.strip()}
    if not wanted:
        return config.modes
    unknown = wanted - set(config.modes)
    if unknown:
        raise ValueError(f"{config.name} does not list modes {sorted(unknown)}")
    return tuple(mode for mode in ANSWER_MODES if mode in wanted)


def run_env(
    config: ExperimentConfig,
    modes: Sequence[str],
    *,
    judge: bool,
    base_env: Mapping[str, str],
    quiet_load: float | None = None,
    quiet_wait: float | None = None,
) -> dict[str, str]:
    """The child's environment: the caller's, then the configuration on top.

    ``EXPERIMENT_*`` tell the live run which configuration and modes to run
    and whether to judge; the configuration's settings override anything the
    caller had set for the same names. The quiet-gate overrides are set only
    when given, so a caller's own ``EXPERIMENT_QUIET_*`` still applies.
    """
    gate = {
        name: str(value)
        for name, value in ((ENV_MAX_LOAD, quiet_load), (ENV_MAX_WAIT, quiet_wait))
        if value is not None
    }
    return {
        **base_env,
        **settings_env(config),
        "EXPERIMENT_CONFIG": config.name,
        "EXPERIMENT_MODES": ",".join(modes),
        "EXPERIMENT_JUDGE": "on" if judge else "off",
        **gate,
    }


def pytest_command() -> list[str]:
    """The live run, alone, with output shown and no coverage gate."""
    return [
        sys.executable,
        "-m",
        "pytest",
        "-m",
        "eval",
        LIVE_RUN,
        "-s",
        "-q",
        "--no-cov",
    ]


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m tests.eval.experiment")
    parser.add_argument("config", help="name in docs/experiments/configurations.json")
    parser.add_argument("--modes", default="", help="comma-separated subset")
    parser.add_argument("--judge", choices=("on", "off"), default="on")
    parser.add_argument(
        "--quiet-load", type=float, help="load average to wait for (default 4)"
    )
    parser.add_argument(
        "--quiet-wait", type=float, help="longest wait for it, seconds (default 900)"
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    """Run the configuration; rebuild the table on success. Returns exit code."""
    args = _parse_args(argv)
    try:
        config = get_config(args.config)
        modes = parse_modes(args.modes, config)
    except (KeyError, ValueError) as exc:
        print(f"experiment: {exc}", file=sys.stderr)
        return 2
    env = run_env(
        config,
        modes,
        judge=args.judge == "on",
        base_env=os.environ,
        quiet_load=args.quiet_load,
        quiet_wait=args.quiet_wait,
    )
    completed = subprocess.run(pytest_command(), env=env, cwd=BACKEND_DIR, check=False)
    if completed.returncode != 0:
        return completed.returncode
    update_doc()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
