"""Direct unit tests for the shared background-job primitives (#33).

``app/core/jobs.py`` backs ingest status, wiki compiles, and the watcher
loop, but was previously only exercised indirectly through the API tests.
These tests pin its contract on its own:

* :class:`StatusStore` — every read/write goes through one lock, snapshots
  and resets are isolated deep copies, and it still behaves like the dict
  it replaced (``Model(**store)``).
* :class:`SingletonTask` — ``ensure`` never double-starts, ``reschedule``
  cancels the pending run before starting a new one, ``cancel`` is safe
  when idle.

No database or Ollama needed; everything is deterministic (events, not
sleeps, decide ordering).
"""

import asyncio
import threading

from app.core.jobs import SingletonTask, StatusStore

# ---------------------------------------------------------------- StatusStore


def _blocks_while_lock_held(store: StatusStore, op) -> bool:
    """Return True if ``op(store)`` waits for a lock held by another thread.

    The main thread holds the store's lock, runs ``op`` in a worker, and
    checks the worker has NOT finished; then releases and checks it does.
    """
    done = threading.Event()

    def worker() -> None:
        op(store)
        done.set()

    with store._lock:
        t = threading.Thread(target=worker)
        t.start()
        blocked = not done.wait(timeout=0.2)
    t.join(timeout=2)
    return blocked and done.is_set()


def test_every_status_store_access_takes_the_lock() -> None:
    """Writes, reads, resets and snapshots all serialise on the store lock."""
    ops = {
        "update": lambda s: s.update({"a": 1}, b=2),
        "setitem": lambda s: s.__setitem__("state", "x"),
        "getitem": lambda s: s["state"],
        "reset": lambda s: s.reset(),
        "snapshot": lambda s: s.snapshot(),
        "keys": lambda s: list(s.keys()),
    }
    for name, op in ops.items():
        store = StatusStore({"state": "idle"})
        assert _blocks_while_lock_held(store, op), name


def test_concurrent_updates_from_threads_are_not_lost() -> None:
    """Read-modify-write under the (re-entrant) lock never drops increments."""
    store = StatusStore({"n": 0})

    def bump() -> None:
        for _ in range(500):
            with store._lock:  # RLock: nested __getitem__/__setitem__ re-enter
                store["n"] = store["n"] + 1

    threads = [threading.Thread(target=bump) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert store["n"] == 4000


def test_update_merges_mapping_then_keywords() -> None:
    """Keyword fields win over the mapping when both set the same key."""
    store = StatusStore({"state": "idle", "done": 0})

    store.update({"state": "running", "done": 1}, done=2)

    assert store.snapshot() == {"state": "running", "done": 2}


def test_snapshot_is_isolated_from_later_mutation() -> None:
    """Mutating a snapshot (or nested values) never leaks back into the store."""
    store = StatusStore({"files": []})
    snap = store.snapshot()
    snap["files"].append("leak.md")

    assert store["files"] == []


def test_reset_restores_initial_and_applies_overrides() -> None:
    """reset() returns to a pristine copy of the initial dict, plus overrides."""
    initial = {"state": "idle", "files": []}
    store = StatusStore(initial)
    store["files"].append("a.md")  # mutate nested state in place
    store.update(state="error")
    initial["state"] = "mutated-after-construction"

    store.reset(message="restarted")

    assert store.snapshot() == {"state": "idle", "files": [], "message": "restarted"}


def test_status_store_unpacks_like_a_dict() -> None:
    """``dict(**store)`` works, which is how routes build response models."""
    store = StatusStore({"state": "idle", "count": 3})

    assert dict(**store) == {"state": "idle", "count": 3}
    assert sorted(store.keys()) == ["count", "state"]


def test_try_claim_marks_an_idle_store_and_refuses_a_busy_one() -> None:
    """``try_claim`` is check-and-mark in one step (#259)."""
    store = StatusStore({"state": "idle", "progress": 7})

    assert store.try_claim("running", busy={"running", "deleting"}) is True
    assert store.snapshot() == {"state": "running", "progress": 7}
    assert store.try_claim("deleting", busy={"running", "deleting"}) is False
    assert store["state"] == "running"
    store.reset(state="done")
    assert store.try_claim("deleting", busy=("running",)) is True
    assert store["state"] == "deleting"


# -------------------------------------------------------------- SingletonTask


async def test_is_running_is_false_before_start_and_after_finish() -> None:
    """is_running tracks the owned task's lifecycle."""
    owner = SingletonTask()
    assert owner.is_running() is False

    async def quick() -> None:
        return None

    owner.ensure(quick)
    assert owner.is_running() is True
    await owner._task  # type: ignore[misc]
    assert owner.is_running() is False


async def test_ensure_does_not_start_a_second_task_while_running() -> None:
    """ensure() is a no-op while the current task is alive (watcher loop)."""
    owner = SingletonTask()
    release = asyncio.Event()
    starts: list[int] = []

    async def loop() -> None:
        starts.append(1)
        await release.wait()

    owner.ensure(loop)
    first = owner._task
    owner.ensure(loop)
    await asyncio.sleep(0)  # let the task body run

    assert owner._task is first
    assert starts == [1]
    release.set()
    await first  # type: ignore[misc]


async def test_ensure_restarts_after_previous_task_finished() -> None:
    """Once the task is done, ensure() starts a fresh one."""
    owner = SingletonTask()
    runs: list[int] = []

    async def once() -> None:
        runs.append(1)

    owner.ensure(once)
    await owner._task  # type: ignore[misc]
    owner.ensure(once)
    await owner._task  # type: ignore[misc]

    assert runs == [1, 1]


async def test_reschedule_cancels_pending_run_and_starts_new_one() -> None:
    """reschedule() = debounce: the pending run is cancelled, the new one runs."""
    owner = SingletonTask()
    outcomes: list[str] = []

    def make(label: str):
        async def delayed() -> None:
            try:
                await asyncio.sleep(10)  # never finishes unless cancelled
                outcomes.append(f"{label}:ran")
            except asyncio.CancelledError:
                outcomes.append(f"{label}:cancelled")
                raise

        return delayed

    async def immediate() -> None:
        outcomes.append("second:ran")

    owner.reschedule(make("first"))
    first = owner._task
    await asyncio.sleep(0)  # first is now waiting in sleep(10)
    owner.reschedule(immediate)
    second = owner._task
    await asyncio.gather(first, second, return_exceptions=True)  # type: ignore[arg-type]

    assert first is not second
    assert first.cancelled()  # type: ignore[union-attr]
    assert outcomes == ["first:cancelled", "second:ran"]


async def test_cancel_stops_running_task_and_is_safe_when_idle() -> None:
    """cancel() cancels a live task; on an idle or finished owner it's a no-op."""
    owner = SingletonTask()
    owner.cancel()  # nothing owned yet: must not raise

    async def forever() -> None:
        await asyncio.Event().wait()

    owner.ensure(forever)
    task = owner._task
    await asyncio.sleep(0)
    owner.cancel()
    await asyncio.gather(task, return_exceptions=True)  # type: ignore[arg-type]

    assert task.cancelled()  # type: ignore[union-attr]
    assert owner.is_running() is False
    owner.cancel()  # already finished: still a no-op


async def test_cancel_and_wait_returns_only_after_the_task_unwound() -> None:
    """cancel_and_wait() awaits the cancelled task so its cleanup has run.

    ``DELETE /gmail`` (#82) relies on this: a sync cancelled mid-message
    must have finished unwinding before the Gmail rows are purged, or a
    late commit could re-insert a fact after the delete.
    """
    owner = SingletonTask()
    await owner.cancel_and_wait()  # idle: no-op, must not raise
    events: list[str] = []

    async def forever() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)  # cleanup that itself awaits
            events.append("unwound")

    owner.ensure(forever)
    await asyncio.sleep(0)
    await owner.cancel_and_wait()

    assert events == ["unwound"]
    assert owner.is_running() is False
