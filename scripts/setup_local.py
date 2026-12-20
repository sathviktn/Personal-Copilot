#!/usr/bin/env python3
"""``make setup``: check this machine, then get it ready where it safely can (#205).

Run from the repo root as ``python3 scripts/setup_local.py`` (``make setup``)
or with ``--check`` (``make setup-check``), which only reports: it downloads
nothing, installs nothing and writes no file.

Load-bearing decisions:

* **Standard library only, Python 3.9+.** The script runs *before* the
  backend venv exists, on whatever ``python3`` the machine has (macOS ships
  3.9), so it cannot depend on anything ``uv sync`` installs.
  ``backend/tests/test_setup_script.py`` parses it with the 3.9 grammar.
* **Every side effect goes through** :class:`System`. The tests pass a fake
  that answers from canned state, so they need no Docker, Ollama or network.
* **Never destructive.** The local env file is created with ``O_EXCL`` (an
  existing one is never overwritten, even in a race); nothing is deleted;
  Ollama is only asked to ``pull``, never stopped. ``npm ci`` (which
  replaces ``node_modules``) is skipped when npm's own record shows the
  install already matches ``package-lock.json``, so a second run changes
  nothing and says so.
* **Hardware tiers are data** (``scripts/model_tiers.json``, #206): this
  script and the docs test both read that one file.

Exit status: 1 when a required check fails, 0 otherwise. Busy ports are
warnings, not failures: they are a run-time conflict, not a broken install.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, TextIO, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

# The local env file and its committed template, relative to the repo root.
ENV_FILE = ".env"
ENV_EXAMPLE = ".env.example"
TIERS_FILE = Path("scripts") / "model_tiers.json"
DEFAULT_OLLAMA_URL = "http://localhost:11434"

# A "16 GB" Linux box reports ~15.5 GiB (the kernel reserves some), so a tier
# is offered when memory is within this margin of its minimum.
MEMORY_TOLERANCE_GB = 1.0

# Host ports each run path publishes (see infra/docker and docs/development-guide.md).
PORT_USERS: Dict[int, str] = {
    3000: "make compose-up (frontend)",
    8000: "make compose-up and make dev-be (backend)",
    5175: "make dev-fe (Vite)",
    5432: "make dev-postgres (Postgres)",
}

NEXT_COMMAND = "make compose-up"


class System:
    """The real machine: commands, HTTP, memory and ports.

    Tests replace this with a fake that has the same five methods.
    """

    def which(self, name: str) -> Optional[str]:
        """Path of ``name`` on ``PATH``, or ``None``."""
        return shutil.which(name)

    def run(
        self, args: List[str], cwd: Optional[Path] = None, capture: bool = True
    ) -> Tuple[int, str]:
        """Run a command; ``capture=False`` streams its output to the terminal."""
        try:
            done = subprocess.run(
                args,
                cwd=cwd,
                capture_output=capture,
                text=True,
                check=False,
            )
        except OSError as exc:  # binary vanished or is not executable
            return 127, str(exc)
        return done.returncode, (done.stdout or "") + (done.stderr or "")

    def http_get(self, url: str, timeout: float = 2.0) -> Optional[str]:
        """Body of a GET, or ``None`` when the server is unreachable or errors."""
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
                return resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def memory_bytes(self) -> Optional[int]:
        """Total physical memory, or ``None`` when it cannot be read."""
        if platform.system() == "Darwin":
            code, out = self.run(["sysctl", "-n", "hw.memsize"])
            return int(out.strip()) if code == 0 and out.strip().isdigit() else None
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024  # value is in kB
        except (OSError, ValueError, IndexError):
            return None
        return None

    def port_in_use(self, port: int) -> bool:
        """Whether something already listens on ``127.0.0.1:port``."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            return sock.connect_ex(("127.0.0.1", port)) == 0


@dataclass
class Report:
    """Prints one aligned line per check and remembers the outcome."""

    out: TextIO
    failures: int = 0
    todos: int = 0
    changes: List[str] = field(default_factory=list)

    def line(self, status: str, name: str, detail: str, fix: str = "") -> None:
        """Print ``[status] Name  detail`` and, on the next line, the fix."""
        # Four characters wide so every line aligns; FAIL shouts on purpose.
        tag = {"ok": " ok ", "fail": "FAIL"}.get(status, status)
        self.out.write(f"[{tag}] {name:<10} {detail}\n")
        if fix:
            self.out.write(f"{'':18}fix: {fix}\n")
        if status == "fail":
            self.failures += 1
        elif status == "todo":
            self.todos += 1


@dataclass
class Context:
    """Everything one run needs: where, how, and with what side effects."""

    root: Path
    check_only: bool
    system: System
    report: Report


# -- tiers ------------------------------------------------------------------


def load_tiers(root: Path) -> dict:
    """The parsed ``scripts/model_tiers.json``."""
    return json.loads((root / TIERS_FILE).read_text())


def select_tier(tiers: List[dict], memory_gb: Optional[float]) -> dict:
    """Largest tier this much memory can run; tiers are listed largest first.

    Unknown memory gets the measured default (the tier the app was tuned on);
    memory below every tier gets the smallest one (the caller warns).
    """
    if memory_gb is None:
        return next(t for t in tiers if t["status"] == "measured")
    for tier in tiers:
        if memory_gb + MEMORY_TOLERANCE_GB >= tier["min_memory_gb"]:
            return tier
    return tiers[-1]


def check_memory(ctx: Context, tiers: List[dict]) -> dict:
    """Report memory and the recommended tier; return that tier."""
    raw = ctx.system.memory_bytes()
    memory_gb = raw / 1024**3 if raw else None
    tier = select_tier(tiers, memory_gb)
    settings = f"LLM_MODEL={tier['llm_model']}  LLM_NUM_CTX={tier['llm_num_ctx']}"
    if memory_gb is None:
        ctx.report.line("warn", "Memory", "could not detect; using the default tier")
    elif memory_gb + MEMORY_TOLERANCE_GB < tiers[-1]["min_memory_gb"]:
        ctx.report.line(
            "warn",
            "Memory",
            f"{memory_gb:.0f} GB is below the smallest tier "
            f"({tiers[-1]['min_memory_gb']} GB); answers may be very slow",
        )
    else:
        ctx.report.line("ok", "Memory", f"{memory_gb:.0f} GB")
    ctx.report.line("info", "Tier", f"{tier['name']}: {settings} ({tier['status']})")
    return tier


# -- prerequisites ----------------------------------------------------------


def check_docker(ctx: Context) -> None:
    """Docker installed and its daemon answering."""
    if not ctx.system.which("docker"):
        ctx.report.line(
            "fail",
            "Docker",
            "not installed",
            "Install Docker Desktop: https://docs.docker.com/get-docker/",
        )
        return
    code, out = ctx.system.run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if code != 0:
        ctx.report.line(
            "fail",
            "Docker",
            "installed, but the daemon is not running",
            "Start Docker Desktop (Linux: sudo systemctl start docker), then rerun",
        )
        return
    ctx.report.line("ok", "Docker", f"running (server {out.strip()})")


def check_uv(ctx: Context) -> bool:
    """``uv`` on PATH (the backend's package manager)."""
    if not ctx.system.which("uv"):
        ctx.report.line(
            "fail",
            "uv",
            "not installed",
            "curl -LsSf https://astral.sh/uv/install.sh | sh",
        )
        return False
    _, out = ctx.system.run(["uv", "--version"])
    ctx.report.line("ok", "uv", out.strip())
    return True


def nvmrc_major(root: Path) -> int:
    """Node major pinned in ``frontend/.nvmrc`` (``26``, ``v26`` or ``26.1.0``)."""
    text = (root / "frontend" / ".nvmrc").read_text().strip()
    match = re.match(r"v?(\d+)", text)
    if not match:
        raise ValueError(f"unreadable frontend/.nvmrc: {text!r}")
    return int(match.group(1))


def check_node(ctx: Context) -> bool:
    """Node with the major from ``.nvmrc``, plus npm."""
    major = nvmrc_major(ctx.root)
    fix = f"nvm install {major} && nvm use {major} (https://github.com/nvm-sh/nvm)"
    if not ctx.system.which("node"):
        ctx.report.line("fail", "Node", f"not installed; need Node {major}", fix)
        return False
    _, out = ctx.system.run(["node", "--version"])
    found = out.strip()
    match = re.match(r"v?(\d+)", found)
    if not match or int(match.group(1)) != major:
        ctx.report.line("fail", "Node", f"found {found}, need {major}", fix)
        return False
    ctx.report.line("ok", "Node", f"{found} (frontend/.nvmrc pins {major})")
    if not ctx.system.which("npm"):
        ctx.report.line(
            "fail", "npm", "not found", f"reinstall Node {major}; npm ships with it"
        )
        return False
    return True


def check_ollama(ctx: Context, base_url: str) -> Optional[List[str]]:
    """Ollama installed and answering; return the pulled model names."""
    if not ctx.system.which("ollama"):
        ctx.report.line(
            "fail", "Ollama", "not installed", "Install it: https://ollama.com/download"
        )
        return None
    body = ctx.system.http_get(base_url.rstrip("/") + "/api/tags")
    if body is None:
        ctx.report.line(
            "fail",
            "Ollama",
            f"not reachable at {base_url}",
            "start it: ollama serve (or open the Ollama app)",
        )
        return None
    try:
        names = [m["name"] for m in json.loads(body).get("models", [])]
    except (ValueError, KeyError, TypeError, AttributeError):
        names = []
    ctx.report.line("ok", "Ollama", f"reachable at {base_url}")
    return names


def check_ports(ctx: Context) -> None:
    """Warn (never fail) about host ports another process already holds."""
    busy = [p for p in sorted(PORT_USERS) if ctx.system.port_in_use(p)]
    if not busy:
        listed = ", ".join(str(p) for p in sorted(PORT_USERS))
        ctx.report.line("ok", "Ports", f"{listed} free")
        return
    for port in busy:
        ctx.report.line(
            "warn",
            "Ports",
            f"{port} in use; needed by {PORT_USERS[port]}",
            f"see what holds it: lsof -nP -iTCP:{port} -sTCP:LISTEN "
            "(a stack you already started? docker compose ls)",
        )


# -- env file ---------------------------------------------------------------


def read_env(path: Path) -> Dict[str, str]:
    """``KEY=value`` pairs from an env file on disk."""
    return read_env_text(path.read_text())


def read_env_text(text: str) -> Dict[str, str]:
    """``KEY=value`` pairs from env-file text (comments and quotes stripped)."""
    values: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        # ``LLM_NUM_CTX=8192   # note`` -> ``8192``; a bare ``#`` inside a
        # value (no whitespace before it) is kept.
        value = re.split(r"\s+#", value, maxsplit=1)[0].strip().strip("'\"")
        values[key.strip()] = value
    return values


def env_with_tier(example: str, tier: dict) -> str:
    """The example file's text with the tier's two settings filled in."""
    for key, value in (
        ("LLM_MODEL", tier["llm_model"]),
        ("LLM_NUM_CTX", str(tier["llm_num_ctx"])),
    ):
        example = re.sub(
            rf"^{key}=\S*", f"{key}={value}", example, count=1, flags=re.MULTILINE
        )
    return example


def ensure_env_file(ctx: Context, tier: dict) -> Dict[str, str]:
    """Create the env file from the example if missing; return its settings.

    In check mode, or when the file exists, nothing is written. A new file
    gets the recommended tier's settings and owner-only permissions (users
    later add OAuth client credentials to it).
    """
    target, example = ctx.root / ENV_FILE, ctx.root / ENV_EXAMPLE
    if target.exists():
        env = read_env(target)
        report_existing_env(ctx, env, tier)
        return env
    if not example.exists():
        ctx.report.line("fail", "Env file", f"{ENV_EXAMPLE} is missing", "git pull")
        return {}
    text = env_with_tier(example.read_text(), tier)
    if ctx.check_only:
        ctx.report.line(
            "todo", "Env file", f"would create {ENV_FILE} from {ENV_EXAMPLE}"
        )
        return read_env_text(text)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    ctx.report.changes.append(f"created {ENV_FILE}")
    ctx.report.line(
        "ok",
        "Env file",
        f"created {ENV_FILE} from {ENV_EXAMPLE} with the tier settings",
    )
    return read_env_text(text)


def report_existing_env(ctx: Context, env: Dict[str, str], tier: dict) -> None:
    """Say the file is kept and, if it differs, what the tier would set."""
    ctx.report.line("ok", "Env file", f"{ENV_FILE} exists; left unchanged")
    configured = env.get("LLM_MODEL", tier["llm_model"])
    if configured != tier["llm_model"]:
        ctx.report.line(
            "info",
            "Env file",
            f"it sets LLM_MODEL={configured}; for this machine the tier suggests "
            f"LLM_MODEL={tier['llm_model']} and LLM_NUM_CTX={tier['llm_num_ctx']}"
            " (keep yours if you prefer)",
        )


# -- models -----------------------------------------------------------------


def has_model(pulled: Sequence[str], wanted: str) -> bool:
    """Ollama lists an untagged model as ``name:latest``."""
    return wanted in pulled or (":" not in wanted and f"{wanted}:latest" in pulled)


def model_sizes(data: dict) -> Dict[str, float]:
    """Approximate download size (GB) of every model the tier file knows."""
    sizes = {t["llm_model"]: t["download_gb"] for t in data["tiers"]}
    sizes[data["embedding_model"]] = data["embedding_download_gb"]
    return sizes


def describe(model: str, sizes: Dict[str, float]) -> str:
    """``qwen3.5:9b (~7.6 GB)``, or just the name when the size is unknown."""
    return f"{model} (~{sizes[model]} GB)" if model in sizes else model


def ensure_models(
    ctx: Context, pulled: List[str], wanted: List[str], sizes: Dict[str, float]
) -> None:
    """Report missing models; outside check mode, say what downloads, then pull."""
    missing = [m for m in wanted if not has_model(pulled, m)]
    if not missing:
        ctx.report.line("ok", "Models", ", ".join(wanted) + " present")
        return
    listed = ", ".join(describe(m, sizes) for m in missing)
    if ctx.check_only:
        pulls = " && ".join(f"ollama pull {m}" for m in missing)
        ctx.report.line(
            "fail", "Models", f"missing: {listed}", f"make setup, or {pulls}"
        )
        return
    ctx.report.out.write(f"Will download: {listed}\n")
    ctx.report.out.flush()
    for model in missing:
        code, _ = ctx.system.run(["ollama", "pull", model], capture=False)
        if code != 0:
            ctx.report.line(
                "fail", "Models", f"pull of {model} failed", f"ollama pull {model}"
            )
            return
        ctx.report.changes.append(f"pulled {model}")
    ctx.report.line("ok", "Models", ", ".join(wanted) + " present")


# -- dependencies -----------------------------------------------------------


def ensure_backend_deps(ctx: Context) -> None:
    """``uv sync --locked`` unless uv says the venv already matches uv.lock."""
    backend = ctx.root / "backend"
    code, _ = ctx.system.run(["uv", "sync", "--locked", "--check"], cwd=backend)
    if code == 0:
        ctx.report.line("ok", "Backend", "Python dependencies in sync with uv.lock")
        return
    if ctx.check_only:
        ctx.report.line("todo", "Backend", "would run uv sync --locked")
        return
    code, _ = ctx.system.run(["uv", "sync", "--locked"], cwd=backend, capture=False)
    if code != 0:
        ctx.report.line("fail", "Backend", "uv sync failed", "cd backend && uv sync")
        return
    ctx.report.changes.append("installed backend dependencies")
    ctx.report.line("ok", "Backend", "Python dependencies installed (uv sync)")


def frontend_installed(root: Path) -> bool:
    """npm's hidden lockfile is at least as new as ``package-lock.json``."""
    lock = root / "frontend" / "package-lock.json"
    record = root / "frontend" / "node_modules" / ".package-lock.json"
    return record.exists() and record.stat().st_mtime >= lock.stat().st_mtime


def ensure_frontend_deps(ctx: Context) -> None:
    """``npm ci`` unless ``node_modules`` already matches the lockfile."""
    if frontend_installed(ctx.root):
        ctx.report.line("ok", "Frontend", "node_modules matches package-lock.json")
        return
    if ctx.check_only:
        ctx.report.line("todo", "Frontend", "would run npm ci")
        return
    frontend = ctx.root / "frontend"
    code, _ = ctx.system.run(["npm", "ci"], cwd=frontend, capture=False)
    if code != 0:
        ctx.report.line("fail", "Frontend", "npm ci failed", "cd frontend && npm ci")
        return
    ctx.report.changes.append("installed frontend dependencies")
    ctx.report.line("ok", "Frontend", "node_modules installed (npm ci)")


# -- driver -----------------------------------------------------------------


def finish(ctx: Context) -> int:
    """Summarise, print the exact next command, and return the exit code."""
    out = ctx.report.out
    again = "make setup-check" if ctx.check_only else "make setup"
    if not ctx.check_only:
        changed = "; ".join(ctx.report.changes)
        out.write(
            f"\nChanged: {changed}.\n"
            if changed
            else "\nNothing changed: this machine was already set up.\n"
        )
    if ctx.report.failures:
        out.write(f"\nNext: fix the [FAIL] items above, then run: {again}\n")
        return 1
    if ctx.report.todos:
        out.write("\nNext: make setup\n")
        return 0
    out.write(
        "\nReady. Open http://localhost:3000 once the stack is up."
        "\nDev servers instead: make dev-postgres, then make dev-be and make dev-fe."
        f"\nNext: {NEXT_COMMAND}\n"
    )
    return 0


def run_checks(ctx: Context) -> None:
    """Every check and setup step, in the order a new user hits them."""
    data = load_tiers(ctx.root)
    check_docker(ctx)
    uv_ok = check_uv(ctx)
    node_ok = check_node(ctx)
    tier = check_memory(ctx, data["tiers"])
    env = ensure_env_file(ctx, tier)
    base_url = os.environ.get("OLLAMA_BASE_URL") or env.get(
        "OLLAMA_BASE_URL", DEFAULT_OLLAMA_URL
    )
    pulled = check_ollama(ctx, base_url)
    wanted = [data["embedding_model"], env.get("LLM_MODEL") or tier["llm_model"]]
    if pulled is not None:
        ensure_models(ctx, pulled, wanted, model_sizes(data))
    else:
        ctx.report.line("skip", "Models", "needs Ollama running")
    if uv_ok:
        ensure_backend_deps(ctx)
    if node_ok:
        ensure_frontend_deps(ctx)
    check_ports(ctx)


def main(
    argv: Optional[List[str]] = None,
    system: Optional[System] = None,
    root: Path = REPO_ROOT,
    out: TextIO = sys.stdout,
) -> int:
    """Parse arguments, run every check, return the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="only report; download, install and write nothing",
    )
    args = parser.parse_args(argv)
    mode = "check only, nothing will change" if args.check else "setup"
    out.write(f"Personal Copilot setup ({mode})\n\n")
    ctx = Context(root, args.check, system or System(), Report(out))
    run_checks(ctx)
    return finish(ctx)


if __name__ == "__main__":
    sys.exit(main())
