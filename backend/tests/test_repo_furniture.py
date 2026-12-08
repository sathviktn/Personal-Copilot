"""Files a public repository is expected to carry, and notes it must not (#281).

Before the repository went public it gained the usual community files
(contributing guide, security policy, issue and pull request templates) and
lost the internal working notes of the takeover (the audit, the backlog
proposal, the agent planning folder). These checks hold both halves:

* each kind of community file exists where GitHub looks for it;
* the removed paths stay gone, and no tracked Markdown file links to them
  (a mention in plain words, such as "the takeover audit", is fine);
* every relative link in the new files points at a file the repository
  tracks, so a visitor never lands on a 404.

Link parsing and the tracked-file lookup are shared with ``test_readme.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_readme import HTML_HREF, MD_LINK, _is_relative, _tracked

REPO_ROOT = Path(__file__).resolve().parents[2]

# One entry per kind of community file GitHub recognises.
COMMUNITY_FILES = (
    "CONTRIBUTING.md",
    "SECURITY.md",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/feature_request.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/pull_request_template.md",
)

# Internal working notes removed before going public.
REMOVED_PATHS = ("docs/AUDIT.md", "docs/BACKLOG-PROPOSAL.md", "docs/superpowers")

# The new Markdown files whose relative links must all resolve.
NEW_MARKDOWN = ("CONTRIBUTING.md", "SECURITY.md", ".github/pull_request_template.md")


def _resolves_from(source: str, target: str) -> bool:
    """True if a link in ``source`` names a tracked file or folder.

    Links resolve against the linking file's folder, as GitHub renders them.
    """
    clean = target.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    if not clean:  # a same-page anchor
        return True
    path = (Path(source).parent / clean).as_posix()
    # Normalise "docs/../README.md" style paths without touching the disk.
    parts: list[str] = []
    for part in path.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    resolved = "/".join(parts)
    tracked = _tracked()
    return resolved in tracked or any(n.startswith(resolved + "/") for n in tracked)


@pytest.mark.parametrize("name", COMMUNITY_FILES)
def test_community_file_exists(name: str) -> None:
    """Each community file is present and not empty."""
    path = REPO_ROOT / name
    assert path.is_file(), f"{name} is missing"
    assert path.read_text().strip(), f"{name} is empty"


@pytest.mark.parametrize("name", REMOVED_PATHS)
def test_internal_notes_are_gone(name: str) -> None:
    """The internal working notes are not in the tree."""
    assert not (REPO_ROOT / name).exists(), f"{name} should be removed"
    assert not any(t == name or t.startswith(name + "/") for t in _tracked())


def test_no_markdown_links_to_a_removed_path() -> None:
    """No tracked Markdown file links to a removed note."""
    offenders = []
    for name in sorted(t for t in _tracked() if t.endswith(".md")):
        text = (REPO_ROOT / name).read_text()
        targets = [m[3] for m in MD_LINK.finditer(text)] + HTML_HREF.findall(text)
        for target in targets:
            for removed in REMOVED_PATHS:
                # Match the file name too, for links relative to docs/.
                if removed in target or Path(removed).name in target.split("/"):
                    offenders.append(f"{name} -> {target}")
        for removed in REMOVED_PATHS:
            if f"`{removed}`" in text:
                offenders.append(f"{name} names `{removed}`")
    assert not offenders, f"links to removed notes: {offenders}"


@pytest.mark.parametrize("name", NEW_MARKDOWN)
def test_new_files_have_no_broken_relative_links(name: str) -> None:
    """Every relative link in the new Markdown files resolves."""
    text = (REPO_ROOT / name).read_text()
    targets = [m[3] for m in MD_LINK.finditer(text)] + HTML_HREF.findall(text)
    relative = [t for t in targets if t and _is_relative(t)]
    broken = sorted({t for t in relative if not _resolves_from(name, t)})
    assert not broken, f"{name} links to untracked paths: {broken}"


def test_security_policy_reports_privately_without_an_email() -> None:
    """Reports go through private vulnerability reporting, not mail or issues."""
    text = (REPO_ROOT / "SECURITY.md").read_text()
    assert "Report a vulnerability" in text
    assert "docs/security.md" in text
    assert "@" not in text, "SECURITY.md must not name an email address"


def test_issue_template_config_points_security_reports_to_the_security_tab() -> None:
    """Blank issues stay enabled; security reports are steered away from issues."""
    text = (REPO_ROOT / ".github/ISSUE_TEMPLATE/config.yml").read_text()
    assert "blank_issues_enabled: true" in text
    assert "/security" in text
