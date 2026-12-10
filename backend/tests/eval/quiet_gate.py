"""Quiet-machine gate before each timed answer phase of an experiment (#291).

The experiment runner (``test_experiment_run.py``) times every answer, and
those times are only comparable between rows taken on a similarly idle
machine. The #290 baseline was timed at a load average of 9 to 23 while the
owner used the laptop, and Fast came out slower than Medium. So before each
mode's 42 questions the runner calls :func:`wait_for_quiet`: it waits until
the 1-minute load average is under a threshold, for at most a bounded time,
then lets the run go on either way and reports whether the machine got
quiet. The result file keeps that report and the table marks rows that
started on a busy machine (``experiment_table.py``).

Load-bearing decisions:

* **Never blocks forever.** A long run must finish even on a machine that
  never settles; an unmet gate is recorded, not raised.
* **Strictly under the threshold.** ``load < threshold``, so a threshold of
  4 on this 10-core machine means fewer than four runnable processes on
  average over the last minute.
* **Settings come from the environment** (``EXPERIMENT_QUIET_LOAD``,
  ``EXPERIMENT_QUIET_WAIT_SECONDS``), set by ``make experiment QUIET_LOAD=…``
  or ``--quiet-load``, because the live run is a child ``pytest`` process.
* Lives in ``tests/eval/``: an evaluation concern, never app code.
"""

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

#: 1-minute load average the machine must be under before timing starts.
DEFAULT_MAX_LOAD = 4.0
#: Longest wait for that, in seconds; ingest and the previous mode leave the
#: 1-minute average high for a few minutes after they finish.
DEFAULT_MAX_WAIT_SECONDS = 900.0
#: Seconds between two readings while waiting.
POLL_SECONDS = 15.0

ENV_MAX_LOAD = "EXPERIMENT_QUIET_LOAD"
ENV_MAX_WAIT = "EXPERIMENT_QUIET_WAIT_SECONDS"


@dataclass(frozen=True)
class GateOutcome:
    """What the gate saw before one timed answer phase.

    Attributes:
        threshold: The load the machine had to be under.
        max_wait_seconds: How long the gate was allowed to wait.
        met: Whether the load fell under ``threshold`` in time.
        waited_seconds: How long the gate actually waited.
        load: The last 1-minute load average it read.
    """

    threshold: float
    max_wait_seconds: float
    met: bool
    waited_seconds: float
    load: float

    def as_dict(self) -> dict[str, Any]:
        """The ``run.quiet_gate`` object of a result file."""
        return {
            "threshold": self.threshold,
            "max_wait_seconds": self.max_wait_seconds,
            "met": self.met,
            "waited_seconds": round(self.waited_seconds, 1),
            "load": round(self.load, 2),  # 2 places: 3.97 passes a gate of 4
        }


def _one_minute_load() -> float:
    return os.getloadavg()[0]


def wait_for_quiet(
    threshold: float,
    max_wait_seconds: float,
    *,
    load: Callable[[], float] = _one_minute_load,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    poll_seconds: float = POLL_SECONDS,
) -> GateOutcome:
    """Wait until ``load() < threshold`` or ``max_wait_seconds`` have passed.

    Reads once at once; while the machine is busy and time is left, sleeps
    ``poll_seconds`` (never past the bound) and reads again.
    """
    started = clock()
    current = load()
    while current >= threshold:
        left = max_wait_seconds - (clock() - started)
        if left <= 0:
            break
        sleep(min(poll_seconds, left))
        current = load()
    return GateOutcome(
        threshold=threshold,
        max_wait_seconds=max_wait_seconds,
        met=current < threshold,
        waited_seconds=clock() - started,
        load=current,
    )


def _positive(
    env: Mapping[str, str], name: str, default: float, *, zero_ok: bool
) -> float:
    """``env[name]`` as a float above zero (or at zero), else ``default``.

    Raises:
        ValueError: The value is not a number or is out of range.
    """
    text = env.get(name, "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {text!r}") from None
    if value < 0 or (value == 0 and not zero_ok):
        raise ValueError(f"{name} must be {'>= 0' if zero_ok else '> 0'}: {value}")
    return value


def gate_settings(env: Mapping[str, str]) -> tuple[float, float]:
    """``(threshold, max wait seconds)`` from ``env``, else the defaults.

    A wait of 0 reads the load once and never waits.

    Raises:
        ValueError: Either setting is not a number or is out of range.
    """
    threshold = _positive(env, ENV_MAX_LOAD, DEFAULT_MAX_LOAD, zero_ok=False)
    max_wait = _positive(env, ENV_MAX_WAIT, DEFAULT_MAX_WAIT_SECONDS, zero_ok=True)
    return threshold, max_wait
