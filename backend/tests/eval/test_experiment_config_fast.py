"""Fast tests for experiment configurations (#290). No Ollama, no database."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from tests.eval import experiment_config as ec

BASE = {
    "name": "baseline",
    "chat_model": "qwen3:14b",
    "embedding_model": "nomic-embed-text",
    "chunk_size": 400,
    "chunk_overlap": 50,
    "modes": ["fast", "medium", "high"],
}


def _write(tmp_path: Path, configs: list[dict]) -> Path:
    path = tmp_path / "configurations.json"
    path.write_text(json.dumps({"configurations": configs}), encoding="utf-8")
    return path


def test_defaults_are_the_shipped_retrieval_flags() -> None:
    config = ec.ExperimentConfig(**BASE)

    assert config.hybrid_search is True
    assert config.hyde is False
    assert config.contextual_retrieval is False
    assert config.agentic_retrieval is False
    assert config.modes == ("fast", "medium", "high")


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Has Spaces"},
        {"chunk_size": 0},
        {"chunk_overlap": -1},
        {"chunk_overlap": 400},  # overlap must be smaller than the chunk
        {"modes": []},
        {"modes": ["fast", "fast"]},
        {"modes": ["turbo"]},
        {"chat_model": ""},
        {"unknown_field": True},
    ],
)
def test_invalid_configurations_are_refused(change: dict) -> None:
    with pytest.raises(ValidationError):
        ec.ExperimentConfig(**(BASE | change))


def test_load_configs_by_name(tmp_path: Path) -> None:
    other = BASE | {"name": "small-chunks", "chunk_size": 200, "chunk_overlap": 25}
    path = _write(tmp_path, [BASE, other])

    configs = ec.load_configs(path)

    assert list(configs) == ["baseline", "small-chunks"]
    assert configs["small-chunks"].chunk_size == 200


def test_duplicate_names_are_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, [BASE, BASE])

    with pytest.raises(ValueError, match="baseline"):
        ec.load_configs(path)


def test_unknown_name_lists_the_known_ones(tmp_path: Path) -> None:
    path = _write(tmp_path, [BASE])

    with pytest.raises(KeyError, match="baseline"):
        ec.get_config("nope", path)


def test_committed_configurations_parse_and_hold_the_baseline() -> None:
    """The file later sessions add rows to stays valid; the baseline is in it."""
    configs = ec.load_configs()

    baseline = configs["baseline"]
    assert (baseline.chat_model, baseline.embedding_model) == (
        "qwen3:14b",
        "nomic-embed-text",
    )
    assert (baseline.chunk_size, baseline.chunk_overlap) == (400, 50)
    assert baseline.modes == ("fast", "medium", "high")


def test_settings_env_maps_every_field_to_a_documented_setting() -> None:
    config = ec.ExperimentConfig(**(BASE | {"hyde": True}))

    env = ec.settings_env(config)

    assert env["LLM_MODEL"] == "qwen3:14b"
    assert env["EMBEDDING_MODEL"] == "nomic-embed-text"
    assert env["CHUNK_SIZE"] == "400"
    assert env["CHUNK_OVERLAP"] == "50"
    assert env["HYBRID_SEARCH_ENABLED"] == "true"
    assert env["HYDE_ENABLED"] == "true"
    assert env["CONTEXTUAL_RETRIEVAL_ENABLED"] == "false"
    assert env["AGENTIC_RETRIEVAL_ENABLED"] == "false"
    assert env["LLM_THINKING"] == "false"


def test_thinking_is_off_unless_the_configuration_says_so() -> None:
    assert ec.ExperimentConfig(**BASE).thinking is False

    env = ec.settings_env(ec.ExperimentConfig(**(BASE | {"thinking": True})))

    assert env["LLM_THINKING"] == "true"


def test_settings_env_switches_off_what_would_skew_a_run() -> None:
    """Background work and outside integrations stay off during a run."""
    env = ec.settings_env(ec.ExperimentConfig(**BASE))

    assert env["WIKI_AUTO_COMPILE_ENABLED"] == "false"
    assert env["GMAIL_ENABLED"] == "false"
    assert env["GOOGLE_DRIVE_ENABLED"] == "false"


def test_settings_env_names_are_real_settings() -> None:
    """Every variable binds to a field of the app's Settings (no silent typo)."""
    from app.core.config import Settings

    aliases = set()
    for field in Settings.model_fields.values():
        choices = getattr(field.validation_alias, "choices", None) or []
        aliases.update(str(choice).upper() for choice in choices)
    names = {name.upper() for name in Settings.model_fields} | aliases

    for variable in ec.settings_env(ec.ExperimentConfig(**BASE)):
        assert variable in names, variable


def _settings(**overrides) -> SimpleNamespace:
    values = {
        "llm_model": "qwen3:14b",
        "embed_model": "nomic-embed-text",
        "chunk_size": 400,
        "chunk_overlap": 50,
        "hybrid_search_enabled": True,
        "hyde_enabled": False,
        "contextual_retrieval_enabled": False,
        "agentic_retrieval_enabled": False,
        "llm_thinking": False,
    }
    return SimpleNamespace(**(values | overrides))


def test_settings_mismatches_empty_when_the_app_took_the_config() -> None:
    assert ec.settings_mismatches(ec.ExperimentConfig(**BASE), _settings()) == []


def test_settings_mismatches_name_what_a_stray_env_file_changed() -> None:
    mismatches = ec.settings_mismatches(
        ec.ExperimentConfig(**BASE), _settings(chunk_size=800, hyde_enabled=True)
    )

    assert mismatches == [
        "chunk_size: wanted 400, got 800",
        "hyde: wanted False, got True",
    ]
