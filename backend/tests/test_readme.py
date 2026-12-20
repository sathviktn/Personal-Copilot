"""Shape checks for the front-page README (#280).

The README is written for someone skimming for a minute, technical or not,
with the detail moved into ``docs/``. Prose quality cannot be asserted, but
the promises that keep it that way can:

* it stays short (a length band, so it cannot quietly grow back to 400 lines);
* every image and relative link points at a file the repository tracks, and
  every image has alt text (and a width, so the clips sit well on GitHub);
* the part above "For engineers" uses none of the jargon a non-technical
  reader would trip over;
* platform support is stated honestly on a "Works on" line;
* the quick path ends with the hero clip's question against the sample
  documents, so a visitor can reproduce what the clip shows;
* every demo clip is on the page, and the "stays current" caption names the
  edit the clip cannot show;
* the plain results table (mode, correct answers, typical wait) carries the
  same numbers as the generated Experiments table in ``docs/evaluation.md``,
  in the rows of the default chat model with thinking off (#304: it followed
  the live-API table of ``qwen3:14b`` until the default changed), and the
  README names that model.

Consistency checks that span the README and other documents (test counts,
absolute claims) live in ``test_docs_consistency.py``.
"""

from __future__ import annotations

import json
import re
import subprocess
from functools import cache
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "README.md"
CLIPS_JSON = REPO_ROOT / "docs" / "media" / "clips.json"
EVALUATION = REPO_ROOT / "docs" / "evaluation.md"

ENGINEERS_HEADING = "## For engineers"
HERO_QUESTION = "How much is my car insurance premium?"

# Words a non-technical reader should not meet before "For engineers".
# Whole words, any case; plurals included.
JARGON = re.compile(
    r"\b(RAG|embeddings?|vectors?|pgvector|LLMs?|MCP|FastAPI|Postgres(?:QL)?|chunks?)\b",
    re.IGNORECASE,
)

MD_LINK = re.compile(r"(!?)\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HTML_IMG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
HTML_HREF = re.compile(r"<a\b[^>]*\bhref=\"([^\"]+)\"", re.IGNORECASE)


def _attr(tag: str, name: str) -> str | None:
    """The value of one attribute of an HTML tag, or None if it is absent."""
    match = re.search(rf"\b{name}=\"([^\"]*)\"", tag, re.IGNORECASE)
    return match[1] if match else None


def _readme() -> str:
    """The README's text."""
    return README.read_text()


@cache
def _tracked() -> frozenset[str]:
    """Every path git tracks in the repository, relative to its root."""
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return frozenset(out.stdout.splitlines())


def _is_relative(target: str) -> bool:
    """True for a link into the repository (not a URL, mail link or anchor)."""
    return not re.match(r"^([a-z][a-z0-9+.-]*:|#|//)", target, re.IGNORECASE)


def _resolves(target: str) -> bool:
    """True if a relative link names a tracked file or a folder holding one."""
    path = target.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    tracked = _tracked()
    return path in tracked or any(name.startswith(path + "/") for name in tracked)


def _images(text: str) -> list[tuple[str, str]]:
    """Every image as (source, alt text), Markdown and HTML alike."""
    found = [(m[3], m[2]) for m in MD_LINK.finditer(text) if m[1] == "!"]
    for tag in HTML_IMG.findall(text):
        found.append((_attr(tag, "src") or "", _attr(tag, "alt") or ""))
    return found


def _above_engineers(text: str) -> str:
    """The README up to the "For engineers" heading."""
    return text[: text.index(ENGINEERS_HEADING)]


def _section(text: str, heading: str) -> str:
    """One ``## `` section of the README, heading included."""
    start = text.index(heading)
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def test_readme_length_is_a_one_minute_read() -> None:
    """Between 100 and 170 lines: room for the clips, no room for a manual."""
    lines = len(_readme().splitlines())
    assert 100 <= lines <= 170, f"README is {lines} lines"


def test_readme_images_and_relative_links_resolve_to_tracked_files() -> None:
    """No broken picture or link on the front page."""
    text = _readme()
    targets = [m[3] for m in MD_LINK.finditer(text)]
    targets += [src for src, _ in _images(text)] + HTML_HREF.findall(text)
    relative = [t for t in targets if t and _is_relative(t)]
    assert relative, "README links to nothing in the repository"
    broken = sorted({t for t in relative if not _resolves(t)})
    assert not broken, f"README links to untracked paths: {broken}"


def test_readme_images_have_alt_text() -> None:
    """Every image says what it shows, for screen readers and broken loads."""
    images = _images(_readme())
    assert images
    missing = [src for src, alt in images if not alt.strip()]
    assert not missing, f"images without alt text: {missing}"


def test_readme_local_images_have_an_explicit_width() -> None:
    """Clips and stills are HTML images with a width, so GitHub sizes them."""
    tags = HTML_IMG.findall(_readme())
    local = [t for t in tags if _is_relative(_attr(t, "src") or "")]
    assert local, "README shows no local image"
    unsized = [_attr(t, "src") for t in local if not _attr(t, "width")]
    assert not unsized, f"images without a width: {unsized}"
    # Markdown image syntax cannot carry a width, so local images use <img>.
    markdown_local = [
        m[3] for m in MD_LINK.finditer(_readme()) if m[1] == "!" and _is_relative(m[3])
    ]
    assert not markdown_local, f"local images must be <img> tags: {markdown_local}"


def test_readme_has_no_jargon_above_for_engineers() -> None:
    """The plain-language part stays plain (badge URLs included)."""
    text = _readme()
    assert ENGINEERS_HEADING in text
    found = sorted({m[0] for m in JARGON.finditer(_above_engineers(text))})
    assert not found, f"jargon above {ENGINEERS_HEADING!r}: {found}"


def test_readme_states_where_it_works() -> None:
    """Platform support is honest: Mac today, Linux and Windows planned (#282)."""
    line = next(
        (ln for ln in _readme().splitlines() if ln.startswith("**Works on:**")), None
    )
    assert line, "README has no **Works on:** line"
    for needed in ("Apple Silicon", "Linux", "Windows", "issues/282"):
        assert needed in line, f"Works on line lacks {needed!r}"


def test_readme_try_it_ends_with_the_hero_question_on_the_samples() -> None:
    """The quick path reproduces the hero clip with the shipped samples."""
    try_it = _section(_readme(), "## Try it")
    assert "examples/sample-documents" in try_it
    assert HERO_QUESTION in try_it
    assert try_it.index("make setup") < try_it.index("make compose-up")
    assert try_it.index("make compose-up") < try_it.index(HERO_QUESTION)


def _table_rows(text: str, first_cell: str) -> list[list[str]]:
    """Cells of every Markdown table row whose first cell matches the regex."""
    rows = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and re.fullmatch(first_cell, cells[0]):
            rows.append(cells)
    return rows


def _default_chat_model() -> str:
    """The chat model a fresh install runs: the ``llm_model`` field default."""
    from app.core.config import Settings

    return str(Settings.model_fields["llm_model"].default)


def test_readme_results_match_the_default_models_experiment_rows() -> None:
    """Each plain row equals the default model's row in the Experiments table.

    README: ``| Fast | 41 of 42 | 3.2 s |``. Source, the generated table:
    ``| qwen35-9b | qwen3.5:9b | off | nomic-embed-text | 400 / 50 | Fast |
    41/42 | ... |`` (config, chat model, thinking, embedding, chunk, mode,
    correct; median is column 18). Rows are picked by the chat model the
    settings default to, so changing the default without the README fails
    here (#304). Correct answers and the typical wait (median) must be the
    same numbers, for all three modes.
    """
    model = _default_chat_model()
    source = {
        row[5]: (row[6].replace("/", " of "), row[17])
        for row in _table_rows(EVALUATION.read_text(), r"[a-z0-9-]+")
        if len(row) > 17 and row[1] == model and row[2] == "off"
    }
    assert set(source) == {"Fast", "Medium", "High"}, f"no full row set for {model}"
    readme = _table_rows(_readme(), "Fast|Medium|High")
    assert [row[0] for row in readme] == ["Fast", "Medium", "High"]
    for mode, correct, wait in readme:
        assert (correct, wait) == source[mode], f"{mode} row drifted"


def test_readme_names_the_default_chat_model_only() -> None:
    """The README names the default model and never calls another one the default."""
    text = _readme()
    assert f"`{_default_chat_model()}`" in text
    assert "`qwen3:14b` (the default)" not in text
    assert "qwen3:14b via Ollama" not in text


@pytest.mark.parametrize("clip", sorted(json.loads(CLIPS_JSON.read_text())["clips"]))
def test_readme_shows_every_clip(clip: str) -> None:
    """Every recorded clip appears on the front page."""
    assert f"docs/media/{clip}.gif" in _readme()


def test_stays_current_caption_names_the_off_screen_edit() -> None:
    """The edit is not on screen, so the caption must say what changed."""
    text = _readme()
    start = text.index("docs/media/stays-current.gif")
    caption = text[start : start + 800]
    assert "Wednesday" in caption and "Friday" in caption


def test_readme_says_how_the_clips_were_shortened() -> None:
    """Clips cut waiting time; the README says so and gives the real wait."""
    text = _above_engineers(_readme())
    assert "shortened" in text
    assert "5 to 10 seconds" in text


def test_readme_privacy_sentence_keeps_its_qualifier() -> None:
    """A "nothing leaves" sentence holds only with the integrations off."""
    lines = [ln for ln in _readme().splitlines() if "leaves your computer" in ln]
    assert lines, "README states no privacy sentence"
    assert all("unless" in ln for ln in lines), lines


def test_readme_ends_with_built_by() -> None:
    """The author line is last and links the GitHub and LinkedIn profiles."""
    text = _readme()
    built_by = _section(text, "## Built by")
    assert "https://github.com/sathviktn" in built_by
    assert "https://www.linkedin.com/in/sathviktn/" in built_by
    assert "test-first" in built_by
    assert text.rstrip().endswith(built_by.rstrip())
