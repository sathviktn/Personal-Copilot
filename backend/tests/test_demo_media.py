"""Tests for the demo recorder (``scripts/demo_media.py``) and its output (#279).

The recorder drives the real app and the real local model, so it never runs
in the test suite. What runs here:

* its pure helpers (GIF and PNG header parsing, which seconds of a recording
  to keep, the ffmpeg filter, the trim note, the backend's environment), with
  hand-built inputs;
* the committed media under ``docs/media/``: every clip and still exists, the
  clips share one frame size and stay inside their length and size budgets,
  and the trim note matches the GIFs it describes, so the README can quote it
  truthfully.

The script lives outside ``backend/`` (it orchestrates the backend, the
frontend and Docker), so it is loaded by path, like ``setup_local.py``.
"""

from __future__ import annotations

import importlib.util
import json
import struct
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "demo_media.py"


def _load_script() -> ModuleType:
    """Import ``scripts/demo_media.py`` as a module (it is not a package)."""
    spec = importlib.util.spec_from_file_location("demo_media", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["demo_media"] = module  # dataclasses resolve types via sys.modules
    spec.loader.exec_module(module)
    return module


demo = _load_script()


# --- hand-built images -------------------------------------------------------


def _gif(width: int, height: int, delays_cs: list[int]) -> bytes:
    """A structurally valid GIF: loop extension, then one frame per delay.

    The image data is a single dummy sub-block: the parser walks blocks and
    never decodes pixels, so the bytes only need the right framing.
    """
    out = b"GIF89a" + struct.pack("<HHBBB", width, height, 0, 0, 0)
    out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"  # application extension
    for delay in delays_cs:
        out += b"\x21\xf9\x04\x00" + struct.pack("<H", delay) + b"\x00\x00"
        out += b"\x2c" + struct.pack("<HHHHB", 0, 0, width, height, 0)
        out += b"\x02\x03\x3b\x21\x2c\x00"  # LZW min size, 3 data bytes, terminator
    return out + b"\x3b"


def _png(width: int, height: int) -> bytes:
    """The first bytes of a PNG: signature and an IHDR chunk."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00" * 4


# --- pure helpers ------------------------------------------------------------


def test_parse_gif_reads_size_frames_and_duration() -> None:
    """Frame delays are summed (centiseconds); extensions are skipped."""
    info = demo.parse_gif(_gif(640, 400, [10, 10, 35]))
    assert (info.width, info.height, info.frames) == (640, 400, 3)
    assert info.duration_s == pytest.approx(0.55)


def test_parse_gif_rejects_other_files() -> None:
    """A file that is not a GIF fails loudly instead of reading as empty."""
    with pytest.raises(ValueError):
        demo.parse_gif(_png(10, 10))


def test_png_size_reads_the_header() -> None:
    """Width and height come from IHDR; anything else is refused."""
    assert demo.png_size(_png(1280, 640)) == (1280, 640)
    with pytest.raises(ValueError):
        demo.png_size(b"GIF89a")


def test_keep_segments_trims_waits_but_keeps_a_glimpse() -> None:
    """A wait keeps its first ``keep_s`` seconds; lead-in and tail go entirely."""
    cuts = [
        demo.Cut(0.0, 1.2, "lead-in", keep_s=0.0),
        demo.Cut(3.0, 9.0, "wait", keep_s=0.8),
        demo.Cut(14.0, 20.0, "tail", keep_s=0.0),
    ]
    assert demo.keep_segments(20.0, cuts) == [(1.2, 3.8), (9.0, 14.0)]


def test_keep_segments_clamps_and_ignores_empty_cuts() -> None:
    """Cuts past the end are clamped; a wait shorter than its glimpse cuts nothing."""
    cuts = [
        demo.Cut(2.0, 2.5, "wait", keep_s=0.8),
        demo.Cut(8.0, 30.0, "tail", keep_s=0.0),
    ]
    assert demo.keep_segments(10.0, cuts) == [(0.0, 8.0)]


def test_clip_note_separates_model_waits_from_setup() -> None:
    """The note says how much was waiting (quotable) and how much was setup."""
    cuts = [
        demo.Cut(0.0, 1.0, "lead-in", keep_s=0.0),
        demo.Cut(3.0, 9.0, "wait", keep_s=0.5),
    ]
    note = demo.clip_note(recorded_s=12.0, cuts=cuts)
    assert note == {
        "recorded_s": 12.0,
        "duration_s": 5.5,
        "trimmed_wait_s": 5.5,
        "trimmed_other_s": 1.0,
    }


def test_frame_schedule_maps_kept_time_onto_captured_frames() -> None:
    """Each output tick shows the latest frame captured at or before its time.

    Screenshots arrive at uneven times, so a frame is repeated until the
    next one; cut time is skipped, never sped up.
    """
    frames = [0.0, 0.25, 1.0, 5.0]
    schedule = demo.frame_schedule(frames, [(0.0, 0.5), (4.9, 5.2)], fps=10)
    assert schedule == [0, 0, 0, 1, 1, 2, 3, 3]


def test_frame_schedule_uses_the_first_frame_before_any_arrives() -> None:
    """Time before the first captured frame shows that first frame."""
    assert demo.frame_schedule([0.4, 0.9], [(0.0, 0.3)], fps=10) == [0, 0, 0]


def test_gif_filter_builds_one_palette_at_a_fixed_rate() -> None:
    """Constant frame rate, one palette from the frames that change."""
    text = demo.gif_filter(fps=12)
    assert text.startswith("fps=12,")
    assert "palettegen" in text and "stats_mode=diff" in text
    assert "paletteuse" in text and "diff_mode=rectangle" in text


def test_backend_env_turns_on_only_what_the_recording_needs() -> None:
    """Admin on with the generated value; sample folder allowed; integrations off."""
    env = demo.backend_env(
        {"PATH": "/usr/bin", "GMAIL_ENABLED": "true"},
        database_url="postgresql://u:p@127.0.0.1:1/db",
        admin_value="x" * 32,
        docs_folder=Path("/tmp/demo/sample-documents"),
        frontend_origin="http://127.0.0.1:5279",
    )
    assert env["PATH"] == "/usr/bin"
    assert env["ADMIN_API_ENABLED"] == "true"
    assert env["ADMIN_API_TOKEN"] == "x" * 32
    assert json.loads(env["ALLOWED_INGEST_ROOTS"]) == ["/tmp/demo/sample-documents"]
    assert json.loads(env["CORS_ORIGINS"]) == ["http://127.0.0.1:5279"]
    assert env["DATABASE_URL"].endswith("/db")
    assert env["GMAIL_ENABLED"] == "false"  # a developer's own setting never leaks in
    assert env["GOOGLE_DRIVE_ENABLED"] == "false"


def test_admin_value_is_long_and_fresh_each_run() -> None:
    """24+ characters (the admin API's minimum) and never repeated."""
    first, second = demo.make_admin_value(), demo.make_admin_value()
    assert len(first) >= 24 and first != second


# --- committed media ---------------------------------------------------------


def _clip_paths() -> dict[str, Path]:
    """Each clip name mapped to its GIF under ``docs/media``."""
    return {name: demo.MEDIA_DIR / f"{name}.gif" for name in demo.CLIP_BUDGETS_S}


def test_every_clip_exists_within_its_budgets_and_shares_one_frame() -> None:
    """Four GIFs, each at most 4 MB and its length budget, one frame size."""
    sizes = set()
    for name, path in _clip_paths().items():
        assert path.is_file(), f"missing clip {path.name}"
        assert path.stat().st_size <= demo.MAX_GIF_BYTES, path.name
        info = demo.parse_gif(path.read_bytes())
        assert info.duration_s <= demo.CLIP_BUDGETS_S[name], (name, info.duration_s)
        sizes.add((info.width, info.height))
    assert len(sizes) == 1, f"clips differ in frame size: {sizes}"


def test_stills_exist_and_the_social_preview_is_1280_by_640() -> None:
    """The answer-trace still and the social preview image are both there."""
    for name in demo.STILLS:
        assert (demo.MEDIA_DIR / name).is_file(), f"missing still {name}"
    social = (demo.MEDIA_DIR / demo.SOCIAL_PREVIEW).read_bytes()
    assert demo.png_size(social) == demo.SOCIAL_SIZE


def test_all_media_together_stay_under_twenty_megabytes() -> None:
    """The whole ``docs/media`` folder, note included, fits the budget."""
    total = sum(p.stat().st_size for p in demo.MEDIA_DIR.rglob("*") if p.is_file())
    assert total <= demo.MAX_MEDIA_BYTES


def test_trim_note_matches_the_clips() -> None:
    """``clips.json`` covers every clip and its durations match the GIFs."""
    note = json.loads(demo.CLIPS_NOTE.read_text(encoding="utf-8"))
    assert set(note["clips"]) == set(demo.CLIP_BUDGETS_S)
    for name, path in _clip_paths().items():
        entry = note["clips"][name]
        gif_s = demo.parse_gif(path.read_bytes()).duration_s
        assert entry["duration_s"] == pytest.approx(gif_s, abs=0.3), name
        assert entry["trimmed_wait_s"] >= 0
        assert entry["recorded_s"] >= entry["duration_s"]


# --- work folder safety --------------------------------------------------------
#
# The work folder can be overridden (DEMO_WORK_DIR), and the recorder deletes
# it. It may only ever delete a folder it created itself (one holding its
# marker file), and it refuses the filesystem root, home, the repository and
# their ancestors outright. Every path here is under tmp_path.


@pytest.fixture
def places(tmp_path: Path) -> dict[str, Path]:
    """A fake home with the repository inside it, both under tmp_path."""
    home = tmp_path / "home"
    repo = home / "repo"
    repo.mkdir(parents=True)
    return {"home": home, "repo": repo}


def test_claim_work_dir_creates_a_fresh_folder_with_the_marker(
    tmp_path: Path, places: dict[str, Path]
) -> None:
    work = tmp_path / "demo-work"
    demo.claim_work_dir(work, home=places["home"], repo_root=places["repo"])
    assert work.is_dir()
    assert (work / demo.WORK_MARKER).is_file()


def test_claim_work_dir_replaces_a_folder_it_marked_before(
    tmp_path: Path, places: dict[str, Path]
) -> None:
    work = tmp_path / "demo-work"
    demo.claim_work_dir(work, home=places["home"], repo_root=places["repo"])
    (work / "left-over.txt").write_text("from the last run")
    demo.claim_work_dir(work, home=places["home"], repo_root=places["repo"])
    assert not (work / "left-over.txt").exists()
    assert (work / demo.WORK_MARKER).is_file()


def test_claim_work_dir_refuses_an_unmarked_folder_and_leaves_it_alone(
    tmp_path: Path, places: dict[str, Path]
) -> None:
    work = tmp_path / "someones-documents"
    work.mkdir()
    (work / "precious.txt").write_text("keep me")
    with pytest.raises(RuntimeError, match="someones-documents") as error:
        demo.claim_work_dir(work, home=places["home"], repo_root=places["repo"])
    assert "empty or new folder" in str(error.value)
    assert (work / "precious.txt").read_text() == "keep me"
    assert not (work / demo.WORK_MARKER).exists()


@pytest.mark.parametrize("target", ["home", "repo", "ancestor", "root"])
def test_claim_work_dir_refuses_root_home_repo_and_their_ancestors(
    tmp_path: Path, places: dict[str, Path], target: str
) -> None:
    path = {
        "home": places["home"],
        "repo": places["repo"],
        "ancestor": tmp_path,  # holds both home and the repository
        "root": Path(tmp_path.anchor),
    }[target]
    before = sorted(p.name for p in path.iterdir())
    with pytest.raises(RuntimeError, match="refusing"):
        demo.claim_work_dir(path, home=places["home"], repo_root=places["repo"])
    assert sorted(p.name for p in path.iterdir()) == before
    assert not (path / demo.WORK_MARKER).exists()


def test_remove_work_dir_deletes_only_a_marked_folder(
    tmp_path: Path, places: dict[str, Path]
) -> None:
    marked = tmp_path / "demo-work"
    demo.claim_work_dir(marked, home=places["home"], repo_root=places["repo"])
    unmarked = tmp_path / "other"
    unmarked.mkdir()
    demo.remove_work_dir(marked)
    demo.remove_work_dir(unmarked)
    assert not marked.exists()
    assert unmarked.is_dir()
