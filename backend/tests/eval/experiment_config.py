"""Named experiment configurations for the golden-set runner (#290).

An experiment is one configuration run end to end on the 42 golden
questions: which chat model answers, which embedding model indexes, how the
corpus is chunked, which answer modes are asked in, and the boolean
retrieval flags that are already settings. The configurations live in
``docs/experiments/configurations.json`` (committed, so a result file's
``config`` name always points at what was run); a later comparison adds an
entry there and runs ``make experiment CONFIG=<name>``.

Load-bearing decisions:

* **A configuration is applied as process environment**, never through a
  dotenv file (:func:`settings_env`). The runner sets these variables before
  the app is imported, and the live run checks that the app's settings took
  them (:func:`settings_mismatches`), so a stray env file cannot change a
  row without failing the run.
* **One configuration, several modes.** The corpus is indexed once per
  configuration and every listed mode is asked against that index; each
  mode becomes its own row and result file. Retrieval metrics and the ingest
  time are per configuration and repeated in each row.
* **Background work and outside integrations stay off** during a run
  (wiki auto-compile, Gmail, Drive), so nothing but the questions competes
  for the model.

Pure and import-light: the fast tests run it without Ollama or Postgres.
"""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tests.eval.golden_set import ANSWER_MODES

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPERIMENTS_DIR = REPO_ROOT / "docs" / "experiments"
CONFIG_PATH = EXPERIMENTS_DIR / "configurations.json"

Mode = Literal["fast", "medium", "high"]

# Settings every run pins regardless of configuration: no background model
# work and no outside data source while the questions are being timed, and
# quiet logs.
FIXED_ENV: dict[str, str] = {
    "WIKI_AUTO_COMPILE_ENABLED": "false",
    "GMAIL_ENABLED": "false",
    "GOOGLE_DRIVE_ENABLED": "false",
    # The backend's per-request INFO lines would bury the runner's progress.
    "LOG_LEVEL": "WARNING",
}

# Configuration field -> (environment variable, ``Settings`` attribute).
_FIELDS: dict[str, tuple[str, str]] = {
    "chat_model": ("LLM_MODEL", "llm_model"),
    "embedding_model": ("EMBEDDING_MODEL", "embed_model"),
    "chunk_size": ("CHUNK_SIZE", "chunk_size"),
    "chunk_overlap": ("CHUNK_OVERLAP", "chunk_overlap"),
    "hybrid_search": ("HYBRID_SEARCH_ENABLED", "hybrid_search_enabled"),
    "hyde": ("HYDE_ENABLED", "hyde_enabled"),
    "contextual_retrieval": (
        "CONTEXTUAL_RETRIEVAL_ENABLED",
        "contextual_retrieval_enabled",
    ),
    "agentic_retrieval": ("AGENTIC_RETRIEVAL_ENABLED", "agentic_retrieval_enabled"),
    "thinking": ("LLM_THINKING", "llm_thinking"),
}


class ExperimentConfig(BaseModel):
    """One named configuration; unknown fields are refused (no silent typos)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Lower-case words and hyphens: it becomes part of a result file name.
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    chat_model: str = Field(min_length=1)
    embedding_model: str = Field(min_length=1)
    # Characters, like CHUNK_SIZE / CHUNK_OVERLAP in the app.
    chunk_size: int = Field(gt=0)
    chunk_overlap: int = Field(ge=0)
    modes: tuple[Mode, ...] = Field(min_length=1)
    hybrid_search: bool = True
    hyde: bool = False
    contextual_retrieval: bool = False
    agentic_retrieval: bool = False
    # Hidden model thinking for chat answers (#291); off as the app ships.
    thinking: bool = False
    # Why this configuration exists; shown nowhere but the file itself.
    note: str = ""

    @field_validator("modes")
    @classmethod
    def _modes_once_each(cls, modes: tuple[str, ...]) -> tuple[str, ...]:
        """Each mode once, kept in the golden set's fast → high order."""
        if len(set(modes)) != len(modes):
            raise ValueError(f"modes repeat: {modes}")
        return tuple(mode for mode in ANSWER_MODES if mode in modes)

    @model_validator(mode="after")
    def _overlap_below_size(self) -> "ExperimentConfig":
        """An overlap as large as the chunk would never advance the splitter."""
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return self


def load_configs(path: Path = CONFIG_PATH) -> dict[str, ExperimentConfig]:
    """Read every configuration, in file order, keyed by name.

    Raises:
        ValueError: When two configurations share a name.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))["configurations"]
    configs: dict[str, ExperimentConfig] = {}
    for entry in raw:
        config = ExperimentConfig(**entry)
        if config.name in configs:
            raise ValueError(f"configuration {config.name!r} appears twice")
        configs[config.name] = config
    return configs


def get_config(name: str, path: Path = CONFIG_PATH) -> ExperimentConfig:
    """The configuration called ``name``.

    Raises:
        KeyError: Unknown name; the message lists the known ones.
    """
    configs = load_configs(path)
    if name not in configs:
        raise KeyError(f"no configuration {name!r}; known: {', '.join(configs)}")
    return configs[name]


def _env_value(value: Any) -> str:
    """Booleans as the lower-case words the settings parser reads."""
    return str(value).lower() if isinstance(value, bool) else str(value)


def settings_env(config: ExperimentConfig) -> dict[str, str]:
    """Process environment that makes the app run ``config``.

    Args:
        config: The configuration to apply.

    Returns:
        Variable name -> value, including :data:`FIXED_ENV`.
    """
    env = {
        variable: _env_value(getattr(config, field))
        for field, (variable, _) in _FIELDS.items()
    }
    return env | FIXED_ENV


def settings_mismatches(config: ExperimentConfig, settings: Any) -> list[str]:
    """Where the app's loaded settings differ from ``config``; empty when none.

    Args:
        config: The configuration the run was started with.
        settings: The app's ``Settings`` object (or anything with its fields).

    Returns:
        One ``"<field>: wanted X, got Y"`` line per difference.
    """
    lines = []
    for field, (_, attribute) in _FIELDS.items():
        wanted, got = getattr(config, field), getattr(settings, attribute)
        if wanted != got:
            lines.append(f"{field}: wanted {wanted}, got {got}")
    return lines
