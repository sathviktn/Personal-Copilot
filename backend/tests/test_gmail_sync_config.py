"""Settings added for the Gmail sync loop (#73): defaults and env aliases."""

from app.core.config import Settings


def test_gmail_sync_defaults_match_design_decisions() -> None:
    """Decision 3: 60-day first sync; §2: 15-minute poll, ≤ 90 gets/min."""
    settings = Settings(_env_file=None)

    assert settings.gmail_initial_lookback_days == 60
    assert settings.gmail_poll_interval_minutes == 15
    assert settings.gmail_max_gets_per_minute == 90


def test_gmail_sync_settings_bind_from_env_names(monkeypatch) -> None:
    monkeypatch.setenv("GMAIL_INITIAL_LOOKBACK_DAYS", "7")
    monkeypatch.setenv("GMAIL_POLL_INTERVAL_MINUTES", "1")
    monkeypatch.setenv("GMAIL_MAX_GETS_PER_MINUTE", "10")

    settings = Settings(_env_file=None)

    assert settings.gmail_initial_lookback_days == 7
    assert settings.gmail_poll_interval_minutes == 1
    assert settings.gmail_max_gets_per_minute == 10
