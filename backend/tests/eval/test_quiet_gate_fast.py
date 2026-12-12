"""Fast tests for the quiet-machine gate of the experiment runner (#291).

The gate waits, before each timed answer phase, until the 1-minute load
average falls under a threshold, for at most a bounded time, then reports
whether it got there. The load reader, the sleep and the clock are
injected, so nothing here waits for real.
"""

import pytest

from tests.eval import quiet_gate as qg


class FakeMachine:
    """A load average that follows a script; time moves only when slept."""

    def __init__(self, loads: list[float]) -> None:
        self.loads = list(loads)
        self.now = 0.0
        self.slept: list[float] = []

    def load(self) -> float:
        # The last reading repeats once the script runs out.
        return self.loads.pop(0) if len(self.loads) > 1 else self.loads[0]

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def _wait(machine: FakeMachine, threshold: float = 4.0, max_wait: float = 60.0):
    return qg.wait_for_quiet(
        threshold,
        max_wait,
        load=machine.load,
        sleep=machine.sleep,
        clock=machine.clock,
        poll_seconds=15.0,
    )


def test_quiet_machine_passes_at_once_without_sleeping() -> None:
    machine = FakeMachine([2.5])

    outcome = _wait(machine)

    assert outcome.met is True
    assert outcome.waited_seconds == 0.0
    assert outcome.load == 2.5
    assert machine.slept == []


def test_busy_machine_waits_until_the_load_falls() -> None:
    machine = FakeMachine([7.0, 5.2, 3.9])

    outcome = _wait(machine)

    assert outcome.met is True
    assert outcome.waited_seconds == 30.0
    assert outcome.load == 3.9


def test_gate_gives_up_after_the_bounded_wait() -> None:
    machine = FakeMachine([9.0])

    outcome = _wait(machine, max_wait=40.0)

    assert outcome.met is False
    # Never sleeps past the bound: 15 + 15 + the 10 s that are left.
    assert machine.slept == [15.0, 15.0, 10.0]
    assert outcome.waited_seconds == 40.0
    assert outcome.load == 9.0


def test_threshold_is_strict() -> None:
    outcome = _wait(FakeMachine([4.0]), max_wait=0.0)

    assert outcome.met is False


def test_outcome_serialises_for_the_result_file() -> None:
    outcome = _wait(FakeMachine([3.14159]), threshold=4.0, max_wait=900.0)

    assert outcome.as_dict() == {
        "threshold": 4.0,
        "max_wait_seconds": 900.0,
        "met": True,
        "waited_seconds": 0.0,
        "load": 3.14,
    }


def test_settings_default_when_the_environment_is_silent() -> None:
    assert qg.gate_settings({}) == (qg.DEFAULT_MAX_LOAD, qg.DEFAULT_MAX_WAIT_SECONDS)


def test_settings_read_the_environment() -> None:
    env = {qg.ENV_MAX_LOAD: "6.5", qg.ENV_MAX_WAIT: "120"}

    assert qg.gate_settings(env) == (6.5, 120.0)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        (qg.ENV_MAX_LOAD, "0"),
        (qg.ENV_MAX_LOAD, "busy"),
        (qg.ENV_MAX_WAIT, "-1"),
    ],
)
def test_settings_refuse_nonsense(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        qg.gate_settings({name: value})
