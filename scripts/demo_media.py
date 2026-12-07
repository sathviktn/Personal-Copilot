"""Record the front-page demo clips and stills against the real app (#279).

``make demo-media`` runs this. It starts a throwaway stack, drives the real
app in a browser, and writes GIFs and PNGs to ``docs/media/``:

1. Copies ``examples/sample-documents`` to a neutral temporary folder (the
   folder path is visible in one clip, so it must say nothing about the
   machine), starts a throwaway pgvector container, the FastAPI backend and
   the Vite dev server on their own ports.
2. Runs the Playwright demo spec (``frontend/demo/clips.demo.ts``,
   ``frontend/playwright.demo.config.ts``). It captures each clip as
   back-to-back screenshots at a 1.5x device scale (Playwright's video and
   Chrome's screencast give CSS pixels, so text came out soft), lists when
   each frame was taken, and notes when it was only waiting (for the model
   to answer or the folder to index).
3. Turns each clip's frames into a GIF with ``ffmpeg`` (concat list at a
   fixed rate, one shared palette), cutting the waits down to a short
   glimpse, and writes
   ``docs/media/clips.json``: per clip, how long it was recorded, how long
   the GIF is and how many seconds of waiting were cut. Text is never sped
   up: kept frames play at their recorded speed.

Load-bearing decisions:

* **Real stack, no fakes.** Real backend, real local model through the
  host's Ollama, real database. Nothing is canned.
* **No dotenv file.** Every setting is passed as process environment. The
  backend runs with a temporary working directory, so the relative env
  files its settings class looks for do not exist there and a developer's
  own settings (Gmail, Drive, model choice) never leak into a clip.
* **A fresh admin value per run** (needed only for the answer-trace still).
  It lives in process environment only: never printed, logged or written.
* **Standard library only**, like ``setup_local.py``; run with the backend's
  ``uv`` Python. The pure helpers are tested in
  ``backend/tests/test_demo_media.py``; the rest needs the real stack.

Every port, name and path below can be overridden with a ``DEMO_*``
environment variable (see :class:`Config`).
"""

from __future__ import annotations

import bisect
import json
import os
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = REPO_ROOT / "examples" / "sample-documents"
MEDIA_DIR = REPO_ROOT / "docs" / "media"
CLIPS_NOTE = MEDIA_DIR / "clips.json"
FRONTEND_DIR = REPO_ROOT / "frontend"
BACKEND_DIR = REPO_ROOT / "backend"

# Clip name -> longest allowed GIF, in seconds (issue #279). stays-current
# shows two answers and a sync, each held long enough to read: 12 s.
CLIP_BUDGETS_S: dict[str, float] = {
    "hero": 15.0,
    "refusal": 10.0,
    "add-and-inspect": 10.0,
    "stays-current": 12.0,
}
ANSWER_TRACE = "answer-trace.png"
SOCIAL_PREVIEW = "social-preview.png"
STILLS = (ANSWER_TRACE, SOCIAL_PREVIEW)
SOCIAL_SIZE = (1280, 640)
MAX_GIF_BYTES = 4 * 1024 * 1024
MAX_MEDIA_BYTES = 20 * 1024 * 1024
GIF_FPS = 12
ADMIN_VALUE_BYTES = 32  # token_urlsafe(32) -> 43 characters, well over the 24 minimum


# --- pure helpers (tested) ---------------------------------------------------


@dataclass(frozen=True)
class GifInfo:
    """What the tests need to know about a GIF: frame size, frames, length."""

    width: int
    height: int
    frames: int
    duration_s: float


def _skip_sub_blocks(data: bytes, pos: int) -> int:
    """Return the offset just past a chain of GIF data sub-blocks."""
    while data[pos] != 0:
        pos += data[pos] + 1
    return pos + 1


def parse_gif(data: bytes) -> GifInfo:
    """Walk a GIF's blocks and sum the frame delays; pixels are never decoded.

    Raises:
        ValueError: ``data`` is not a GIF.
    """
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("not a GIF")
    width, height, flags = struct.unpack("<HHB", data[6:11])
    pos = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
    frames, delay_cs = 0, 0
    while data[pos] != 0x3B:  # trailer
        if data[pos] == 0x21:  # extension: graphic control holds the delay
            if data[pos + 1] == 0xF9:
                delay_cs += struct.unpack("<H", data[pos + 4 : pos + 6])[0]
            pos = _skip_sub_blocks(data, pos + 2)
        elif data[pos] == 0x2C:  # image descriptor, optional local table, data
            frames += 1
            local = data[pos + 9]
            pos += 10 + (3 * 2 ** ((local & 7) + 1) if local & 0x80 else 0)
            pos = _skip_sub_blocks(data, pos + 1)  # +1: LZW minimum code size
        else:
            raise ValueError(f"unexpected GIF block 0x{data[pos]:02x}")
    return GifInfo(width, height, frames, delay_cs / 100)


def png_size(data: bytes) -> tuple[int, int]:
    """Width and height from a PNG's IHDR chunk.

    Raises:
        ValueError: ``data`` is not a PNG.
    """
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return width, height


@dataclass(frozen=True)
class Cut:
    """A stretch of a recording to cut.

    ``reason`` is ``"wait"`` for waiting on the model or on indexing (the
    part the README may call "waiting shortened") and anything else for
    set-up such as the page loading. The first ``keep_s`` seconds stay, so a
    viewer still sees that the app was working.
    """

    start_s: float
    end_s: float
    reason: str
    keep_s: float = 0.0


def _removed(cut: Cut, duration_s: float) -> tuple[float, float] | None:
    """The part of ``cut`` actually removed, clamped to the recording."""
    start = max(0.0, cut.start_s + cut.keep_s)
    end = min(duration_s, cut.end_s)
    return (start, end) if end > start else None


def keep_segments(duration_s: float, cuts: list[Cut]) -> list[tuple[float, float]]:
    """The ``(start, end)`` seconds of a recording that stay, in order."""
    removed = sorted(r for c in cuts if (r := _removed(c, duration_s)))
    kept, cursor = [], 0.0
    for start, end in removed:
        if start > cursor:
            kept.append((round(cursor, 3), round(start, 3)))
        cursor = max(cursor, end)
    if cursor < duration_s:
        kept.append((round(cursor, 3), round(duration_s, 3)))
    return kept


def clip_note(recorded_s: float, cuts: list[Cut]) -> dict[str, float]:
    """Seconds recorded, kept, and cut (model/indexing waits vs set-up)."""
    wait = other = 0.0
    for cut in cuts:
        removed = _removed(cut, recorded_s)
        if removed:
            span = removed[1] - removed[0]
            if cut.reason == "wait":
                wait += span
            else:
                other += span
    return {
        "recorded_s": round(recorded_s, 2),
        "duration_s": round(recorded_s - wait - other, 2),
        "trimmed_wait_s": round(wait, 2),
        "trimmed_other_s": round(other, 2),
    }


def frame_schedule(
    frame_times_s: list[float], segments: list[tuple[float, float]], fps: int
) -> list[int]:
    """Which captured frame each output tick shows, over the kept segments.

    Screenshots arrive at uneven times, so each tick shows the latest
    frame captured at or before its time (the first frame
    before any arrived). Ticks are ``1/fps`` apart in recorded time: kept
    stretches play at their recorded speed and cut stretches are skipped.
    """
    schedule = []
    for start, end in segments:
        for tick in range(round((end - start) * fps)):
            at = round(start + tick / fps, 6)  # avoid 4.9 + 0.1 = 4.999...
            schedule.append(max(bisect.bisect_right(frame_times_s, at) - 1, 0))
    return schedule


def gif_filter(fps: int) -> str:
    """An ffmpeg filter graph: a constant ``fps`` and one shared palette.

    ``stats_mode=diff`` and ``diff_mode=rectangle`` spend colours and bytes
    on what changes between frames, which keeps a mostly static UI small.
    """
    return (
        f"fps={fps},split[a][b];"
        "[a]palettegen=max_colors=128:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
    )


def backend_env(
    base: Mapping[str, str],
    *,
    database_url: str,
    admin_value: str,
    docs_folder: Path,
    frontend_origin: str,
) -> dict[str, str]:
    """The backend's environment for a recording, on top of ``base``.

    Admin API on (for the trace still), the sample folder as the only
    allowed ingest root, the recorder's frontend as the only origin, and
    every integration or experiment off whatever ``base`` says.
    """
    env = dict(base)
    env.update(
        DATABASE_URL=database_url,
        ADMIN_API_ENABLED="true",
        ADMIN_API_TOKEN=admin_value,
        DOCS_FOLDER=str(docs_folder),
        ALLOWED_INGEST_ROOTS=json.dumps([str(docs_folder)]),
        CORS_ORIGINS=json.dumps([frontend_origin]),
        GMAIL_ENABLED="false",
        GOOGLE_DRIVE_ENABLED="false",
        WIKI_AUTO_COMPILE_ENABLED="false",
        AGENTIC_RETRIEVAL_ENABLED="false",
        HYDE_ENABLED="false",
        CONTEXTUAL_RETRIEVAL_ENABLED="false",
        MCP_SERVER_ENABLED="false",
    )
    return env


def make_admin_value() -> str:
    """A fresh throwaway admin value for one run (never stored or shown)."""
    return secrets.token_urlsafe(ADMIN_VALUE_BYTES)


# --- configuration -----------------------------------------------------------


@dataclass(frozen=True)
class Config:
    """Ports, names and paths for one run; each has a ``DEMO_*`` override."""

    backend_port: int
    frontend_port: int
    postgres_port: int
    postgres_container: str
    postgres_image: str
    work_dir: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        """Read the overrides; defaults avoid the app's usual ports."""
        return cls(
            backend_port=int(env.get("DEMO_BACKEND_PORT", "8790")),
            frontend_port=int(env.get("DEMO_FRONTEND_PORT", "5790")),
            postgres_port=int(env.get("DEMO_POSTGRES_PORT", "55790")),
            postgres_container=env.get(
                "DEMO_POSTGRES_CONTAINER", "personal-copilot-demo-pg"
            ),
            postgres_image=env.get("DEMO_POSTGRES_IMAGE", "pgvector/pgvector:pg16"),
            # Shown in the "add a folder" clip, so it must be neutral.
            work_dir=Path(env.get("DEMO_WORK_DIR", "/tmp/copilot-demo")),
        )

    @property
    def docs_folder(self) -> Path:
        """Where the sample documents are copied for the run (and edited)."""
        return self.work_dir / "sample-documents"

    @property
    def server_dir(self) -> Path:
        """Empty working directory for the backend.

        The settings class looks for env files at ``../`` and ``./`` relative
        to the working directory; one level inside the fresh work folder,
        neither can exist.
        """
        return self.work_dir / "server"

    @property
    def backend_url(self) -> str:
        """Base URL of the throwaway backend."""
        return f"http://127.0.0.1:{self.backend_port}"

    @property
    def frontend_url(self) -> str:
        """Base URL (and CORS origin) of the throwaway frontend."""
        return f"http://127.0.0.1:{self.frontend_port}"

    @property
    def database_url(self) -> str:
        """DSN of the throwaway database (fixed local-only credentials)."""
        return f"postgresql://copilot:copilot@127.0.0.1:{self.postgres_port}/copilot"


# --- the stack ---------------------------------------------------------------


def log(message: str) -> None:
    """Progress line on stderr (stdout stays free for nothing in particular)."""
    print(f"[demo-media] {message}", file=sys.stderr, flush=True)


def wait_for_http(url: str, timeout_s: float, name: str) -> None:
    """Poll ``url`` until it answers 200, or fail after ``timeout_s``."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(1)
    raise RuntimeError(f"{name} did not come up at {url} within {timeout_s:.0f} s")


def check_prerequisites() -> None:
    """Fail early, with a plain message, if a tool the run needs is missing."""
    for tool in ("ffmpeg", "docker", "uv", "npx"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} not found on PATH")
    base = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    wait_for_http(f"{base}/api/tags", 5, "Ollama")


# The recorder deletes its work folder, and DEMO_WORK_DIR can point it
# anywhere. So it only ever deletes a folder it created itself: one holding
# this marker file. Anything else is left alone.
WORK_MARKER = ".copilot-demo-work-dir"


def _refuse_unsafe_target(path: Path, home: Path, repo_root: Path) -> None:
    """Refuse the filesystem root, home, the repository and their ancestors.

    Raises:
        RuntimeError: before anything is created or removed.
    """
    resolved = path.resolve()
    for protected in (home.resolve(), repo_root.resolve()):
        # An ancestor (or the folder itself) would take the protected one with it.
        if protected == resolved or resolved in protected.parents:
            raise RuntimeError(
                f"refusing to use {resolved} as the work folder: it is or contains "
                f"{protected}. Set DEMO_WORK_DIR to an empty or new folder."
            )
    if resolved == Path(resolved.anchor):
        raise RuntimeError(
            f"refusing to use the filesystem root {resolved} as the work folder"
        )


def claim_work_dir(path: Path, *, home: Path, repo_root: Path) -> None:
    """Make ``path`` an empty work folder that carries the recorder's marker.

    A folder left by an earlier run (marker present) is replaced. Any other
    existing folder is refused and left untouched.

    Args:
        path: The work folder (``DEMO_WORK_DIR``).
        home: The user's home directory; never used, nor any ancestor.
        repo_root: The repository root; never used, nor any ancestor.

    Raises:
        RuntimeError: for an unsafe target or an existing unmarked folder.
    """
    _refuse_unsafe_target(path, home, repo_root)
    if path.exists():
        if not (path / WORK_MARKER).is_file():
            raise RuntimeError(
                f"{path} already exists and was not created by this recorder; "
                "nothing was deleted. Set DEMO_WORK_DIR to an empty or new folder."
            )
        shutil.rmtree(path)
    path.mkdir(parents=True)
    (path / WORK_MARKER).write_text(
        "Created by scripts/demo_media.py; deleted after each run.\n"
    )


def remove_work_dir(path: Path) -> None:
    """Delete the work folder, but only if it carries the recorder's marker."""
    if (path / WORK_MARKER).is_file():
        shutil.rmtree(path, ignore_errors=True)


def prepare_work_dir(cfg: Config) -> None:
    """A fresh copy of the samples; the tracked files are never edited."""
    claim_work_dir(cfg.work_dir, home=Path.home(), repo_root=REPO_ROOT)
    shutil.copytree(SAMPLE_DIR, cfg.docs_folder)
    cfg.server_dir.mkdir()


def _remove_container(name: str) -> None:
    """Remove a container if it exists (no error when it does not)."""
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


def _wait_for_postgres(name: str, timeout_s: float = 60) -> None:
    """Poll ``pg_isready`` inside the container until it accepts connections."""
    deadline = time.monotonic() + timeout_s
    ready = ["docker", "exec", name, "pg_isready", "-U", "copilot", "-h", "127.0.0.1"]
    while subprocess.run(ready, capture_output=True, check=False).returncode != 0:
        if time.monotonic() > deadline:
            raise RuntimeError(
                f"Postgres did not become ready within {timeout_s:.0f} s"
            )
        time.sleep(1)


@contextmanager
def postgres(cfg: Config) -> Iterator[None]:
    """A throwaway pgvector container (``--rm``, data in the container only)."""
    _remove_container(cfg.postgres_container)
    credentials = [
        "POSTGRES_USER=copilot",
        "POSTGRES_PASSWORD=copilot",
        "POSTGRES_DB=copilot",
    ]
    args = ["docker", "run", "-d", "--rm", "--name", cfg.postgres_container]
    args += ["--platform", "linux/arm64"]
    for pair in credentials:
        args += ["-e", pair]
    args += ["-p", f"127.0.0.1:{cfg.postgres_port}:5432", cfg.postgres_image]
    subprocess.run(args, check=True, capture_output=True)
    try:
        _wait_for_postgres(cfg.postgres_container)
        yield
    finally:
        _remove_container(cfg.postgres_container)


@contextmanager
def process(
    args: list[str], *, cwd: Path, env: Mapping[str, str], log_path: Path
) -> Iterator[None]:
    """Run a server in the background, its output to ``log_path``; stop it after."""
    with log_path.open("w") as out:
        proc = subprocess.Popen(
            args, cwd=cwd, env=dict(env), stdout=out, stderr=subprocess.STDOUT
        )
        try:
            yield
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


def start_backend(stack: ExitStack, cfg: Config, admin_value: str) -> None:
    """uvicorn from an empty working directory (no env files reachable)."""
    env = backend_env(
        os.environ,
        database_url=cfg.database_url,
        admin_value=admin_value,
        docs_folder=cfg.docs_folder.resolve(),
        frontend_origin=cfg.frontend_url,
    )
    args = [
        "uv",
        "run",
        "--project",
        str(BACKEND_DIR),
        "uvicorn",
        "--app-dir",
        str(BACKEND_DIR),
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(cfg.backend_port),
    ]
    stack.enter_context(
        process(
            args, cwd=cfg.server_dir, env=env, log_path=cfg.work_dir / "backend.log"
        )
    )
    wait_for_http(f"{cfg.backend_url}/health", 120, "backend")


def start_frontend(stack: ExitStack, cfg: Config) -> None:
    """The Vite dev server, pointed at the throwaway backend."""
    env = {**os.environ, "VITE_API_URL": cfg.backend_url}
    args = [
        "npx",
        "vite",
        "--port",
        str(cfg.frontend_port),
        "--strictPort",
        "--host",
        "127.0.0.1",
    ]
    stack.enter_context(
        process(args, cwd=FRONTEND_DIR, env=env, log_path=cfg.work_dir / "frontend.log")
    )
    wait_for_http(cfg.frontend_url, 60, "frontend")


def run_recording(cfg: Config, admin_value: str, raw_dir: Path) -> None:
    """Run the Playwright demo spec; it writes frames, marks and stills."""
    env = {
        **os.environ,
        "DEMO_BASE_URL": cfg.frontend_url,
        "DEMO_RAW_DIR": str(raw_dir),
        "DEMO_DOCS_FOLDER": str(cfg.docs_folder),
        "DEMO_ADMIN_VALUE": admin_value,
    }
    args = ["npx", "playwright", "test", "--config", "playwright.demo.config.ts"]
    subprocess.run(args, cwd=FRONTEND_DIR, env=env, check=True)


# --- conversion --------------------------------------------------------------


def read_marks(marks_path: Path) -> tuple[float, list[Cut], list[dict[str, float]]]:
    """The recorded length, the cuts and the captured frames of one clip."""
    marks = json.loads(marks_path.read_text(encoding="utf-8"))
    cuts = [
        Cut(
            c["start_ms"] / 1000,
            c["end_ms"] / 1000,
            c["reason"],
            c.get("keep_ms", 0) / 1000,
        )
        for c in marks["cuts"]
    ]
    return marks["end_ms"] / 1000, cuts, marks["frames"]


def write_concat_list(
    raw_dir: Path, frames: list[dict[str, float]], schedule: list[int]
) -> Path:
    """An ffmpeg concat list: one scheduled frame per output tick."""
    tick = 1 / GIF_FPS
    lines = []
    for index in schedule:
        lines += [
            f"file '{raw_dir / str(frames[index]['file'])}'",
            f"duration {tick:.6f}",
        ]
    # The concat demuxer ignores the last entry's duration unless it is repeated.
    lines.append(f"file '{raw_dir / str(frames[schedule[-1]]['file'])}'")
    target = raw_dir / "concat.txt"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def convert_clip(name: str, raw_dir: Path) -> dict[str, float]:
    """One clip's captured frames -> one GIF in ``docs/media``; its trim note."""
    recorded_s, cuts, frames = read_marks(raw_dir / f"{name}.json")
    times = [frame["t_ms"] / 1000 for frame in frames]
    schedule = frame_schedule(times, keep_segments(recorded_s, cuts), GIF_FPS)
    concat = write_concat_list(raw_dir, frames, schedule)
    target = MEDIA_DIR / f"{name}.gif"
    args = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0"]
    args += ["-i", str(concat), "-filter_complex", gif_filter(GIF_FPS)]
    subprocess.run([*args, "-loop", "0", str(target)], check=True)
    note = clip_note(recorded_s, cuts)
    log(f"{target.name}: {note['duration_s']} s, {target.stat().st_size / 1e6:.2f} MB")
    return note


def write_media(raw_dir: Path) -> None:
    """Every clip to GIF, both stills copied, and the trim note written."""
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    notes = {name: convert_clip(name, raw_dir) for name in CLIP_BUDGETS_S}
    for still in STILLS:
        shutil.copyfile(raw_dir / still, MEDIA_DIR / still)
    payload = {
        "about": (
            "Written by scripts/demo_media.py. Seconds per clip: recorded, "
            "kept in the GIF, cut while waiting for the local model or for "
            "indexing (trimmed_wait_s), and cut as set-up such as the page "
            "loading (trimmed_other_s). Kept frames play at the speed they "
            "were recorded."
        ),
        "clips": notes,
    }
    CLIPS_NOTE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


# --- entry point -------------------------------------------------------------


def main() -> int:
    """Start the throwaway stack, record, convert, and always clean up."""
    cfg = Config.from_env(os.environ)
    check_prerequisites()
    admin_value = make_admin_value()
    try:
        prepare_work_dir(cfg)
    except RuntimeError as error:
        log(f"failed: {error}")
        return 1
    try:
        with (
            tempfile.TemporaryDirectory(prefix="demo-media-") as raw,
            ExitStack() as stack,
        ):
            stack.enter_context(postgres(cfg))
            log("postgres ready; starting backend and frontend")
            start_backend(stack, cfg, admin_value)
            start_frontend(stack, cfg)
            log("recording (real model; this takes a few minutes)")
            run_recording(cfg, admin_value, Path(raw))
            write_media(Path(raw))
    except (RuntimeError, subprocess.CalledProcessError) as error:
        log(f"failed: {error}. Server logs: {cfg.work_dir}/backend.log, frontend.log")
        return 1
    remove_work_dir(cfg.work_dir)
    log(f"done: media in {MEDIA_DIR.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
