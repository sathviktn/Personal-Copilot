"""Ratchet for the 40-line function limit in CLAUDE.md's coding standards (#31).

Every function under ``backend/app`` (Alembic revision scripts excluded) is
measured from its ``def`` line to its last line, docstring included. The
test fails when:

* a function not listed in :data:`KNOWN_LONG` exceeds 40 lines (new debt), or
* a listed function grows past its recorded length, or
* a listed function is no longer over the limit — delete its entry so the
  ratchet only ever tightens.

:data:`KNOWN_LONG` is the remaining backlog after #31 split the five
longest functions; shrink it, never grow it.
"""

import ast
from pathlib import Path

MAX_LINES = 40
APP = Path(__file__).resolve().parents[1] / "app"

# "relative/path.py::function" -> current length. Shrink only.
KNOWN_LONG: dict[str, int] = {
    "connectors/google_drive.py::_alist_documents_with_client": 55,
    "connectors/google_drive.py::_load_file": 52,
    "services/retrieval.py::retrieve": 49,
    "services/wiki_compiler.py::generate_pages": 48,
    "services/retrieval.py::_keyword_rows": 47,
}


def _function_lengths() -> dict[str, int]:
    """Map ``path::name`` to line count for every function in ``app/``."""
    lengths: dict[str, int] = {}
    for path in sorted(APP.rglob("*.py")):
        if "migrations" in path.parts and "versions" in path.parts:
            continue
        relative = path.relative_to(APP).as_posix()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno is not None
                key = f"{relative}::{node.name}"
                length = node.end_lineno - node.lineno + 1
                lengths[key] = max(length, lengths.get(key, 0))
    return lengths


def test_no_new_functions_over_the_limit() -> None:
    """Anything over 40 lines must already be on the known-debt list."""
    too_long = {
        key: length
        for key, length in _function_lengths().items()
        if length > MAX_LINES and key not in KNOWN_LONG
    }
    assert not too_long, f"split these (max {MAX_LINES} lines): {too_long}"


def test_known_long_functions_do_not_grow() -> None:
    """Listed debt may shrink but never grow."""
    lengths = _function_lengths()
    grown = {
        key: (lengths[key], limit)
        for key, limit in KNOWN_LONG.items()
        if lengths.get(key, 0) > limit
    }
    assert not grown, f"(now, recorded): {grown}"


def test_known_long_list_has_no_stale_entries() -> None:
    """Once a listed function is split (or deleted), drop it from the list."""
    lengths = _function_lengths()
    stale = [key for key in KNOWN_LONG if lengths.get(key, 0) <= MAX_LINES]
    assert not stale, f"remove from KNOWN_LONG: {stale}"
