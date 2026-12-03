"""The test suite itself must honour the project's "no data leaves the
machine" rule (#17).

DeepEval (golden-set judge, dev-only) sends anonymous usage telemetry by
default, and 4.3 added OpenTelemetry exporters. ``tests/conftest.py`` opts
out before any DeepEval import; these tests fail if that ever regresses.
"""

import os


def test_deepeval_telemetry_opt_out_is_set_for_test_runs() -> None:
    """conftest sets the documented opt-out flag before DeepEval is imported."""
    assert os.environ.get("DEEPEVAL_TELEMETRY_OPT_OUT", "").upper() in {
        "1",
        "YES",
        "TRUE",
    }


def test_deepeval_settings_report_telemetry_disabled() -> None:
    """DeepEval's own resolved settings agree that telemetry is off."""
    from deepeval.config.settings import get_settings

    assert get_settings().DEEPEVAL_TELEMETRY_OPT_OUT is True


def test_deepeval_pytest_plugin_is_not_loaded(pytestconfig) -> None:
    """DeepEval's pytest11 plugin imports ``deepeval.telemetry`` at startup —
    *before* conftest runs — so the env opt-out alone would be too late.

    ``addopts`` disables it (``-p no:deepeval``); the golden-set eval calls
    ``metric.measure()`` directly and doesn't need the plugin.
    """
    assert not pytestconfig.pluginmanager.has_plugin("deepeval")
