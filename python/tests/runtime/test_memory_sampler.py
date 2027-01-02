"""Tests of the background snapshots of the memory profiler.

They wait for a state and not for a time. The deadline only ends a broken test.
"""

import logging
import math
import os
import queue
import threading
import time
import tracemalloc
from collections.abc import Callable
from typing import Any

import pytest
from qontinui_devtools.runtime import MemoryProfiler, memory_profiler
from qontinui_devtools.runtime.reentrant import ReentrantEvent

# A snapshot walks every object of the process, which is slow on a busy machine
pytestmark = pytest.mark.timeout(300)


def wait_until(condition: Callable[[], bool], seconds: float = 180) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the awaited state was not reached"
        time.sleep(0.01)


def sampler_of(profiler: MemoryProfiler) -> threading.Thread:
    assert profiler._run is not None and profiler._run.sampler is not None
    return profiler._run.sampler


def is_sampler(profiler: MemoryProfiler) -> bool:
    run = profiler._run
    return run is not None and threading.current_thread() is run.sampler


def replace_walk(profiler: MemoryProfiler, walk: Callable[[], None]) -> None:
    """Run a function in place of the walk over all objects."""

    def count() -> tuple[dict[str, int], int]:
        walk()
        return {"dict": 1}, 1

    profiler._count_objects_by_type = count  # type: ignore[method-assign]


def test_snapshots_are_taken_from_start_to_stop() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=True, snapshot_interval=0.01)
    profiler.start()
    sampler = sampler_of(profiler)
    wait_until(lambda: len(profiler.snapshots) >= 4)
    profiler.stop()

    assert not sampler.is_alive()
    assert profiler.snapshots[0] is profiler.baseline
    assert profiler.sampling_errors == []


def test_no_snapshot_is_taken_without_an_interval() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False)
    profiler.start()
    assert profiler._run is not None and profiler._run.sampler is None
    profiler.stop()
    assert len(profiler.snapshots) == 1


def test_stop_waits_for_the_snapshot_in_progress() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
    in_progress, finish = threading.Event(), threading.Event()
    profiler.start()
    sampler = sampler_of(profiler)
    run = profiler._run
    assert run is not None

    def walk() -> None:
        in_progress.set()
        finish.wait()

    replace_walk(profiler, walk)
    in_progress.wait()
    before = len(profiler.snapshots)
    stopper = threading.Thread(target=profiler.stop)
    stopper.start()
    wait_until(run.stop_requested.is_set)
    stopper.join(0.2)
    assert stopper.is_alive()

    finish.set()
    stopper.join()
    assert not sampler.is_alive()
    assert len(profiler.snapshots) == before + 1


def test_sampler_continues_after_a_failed_snapshot(
    caplog: pytest.LogCaptureFixture,
) -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
    profiler.start()
    failures = iter(["first", "second"])

    def walk() -> None:
        for failure in failures:
            raise RuntimeError(failure)

    with caplog.at_level(logging.WARNING):
        replace_walk(profiler, walk)
        wait_until(lambda: len(profiler.sampling_errors) == 2)
        after_failures = len(profiler.snapshots)
        wait_until(lambda: len(profiler.snapshots) >= after_failures + 2)
        profiler.stop()

    assert profiler.sampling_errors == ["RuntimeError: first", "RuntimeError: second"]
    assert caplog.text.count("background memory snapshot failed") == 2


def test_starting_from_several_threads_runs_one_sampler() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=60)
    existing = set(threading.enumerate())
    together = threading.Barrier(4)
    replace_walk(profiler, lambda: time.sleep(0.2))
    refused: list[RuntimeError] = []

    def start() -> None:
        together.wait()
        try:
            profiler.start()
        except RuntimeError as e:
            refused.append(e)

    starters = [threading.Thread(target=start) for _ in range(4)]
    for starter in starters:
        starter.start()
    for starter in starters:
        starter.join()

    samplers = set(threading.enumerate()) - existing
    assert samplers == {sampler_of(profiler)}
    assert len(refused) == 3
    profiler.stop()


def test_profiler_can_start_again_after_stop() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
    replace_walk(profiler, lambda: None)
    for _ in range(2):
        profiler.start()
        before = len(profiler.snapshots)
        wait_until(lambda before=before: len(profiler.snapshots) > before)  # type: ignore[misc]
        profiler.stop()


def test_caller_and_sampler_take_turns() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.001)
    active: list[str] = []
    overlaps: list[list[str]] = []
    takers: set[str] = set()

    def walk() -> None:
        name = threading.current_thread().name
        takers.add(name)
        active.append(name)
        time.sleep(0.01)
        if len(active) > 1:
            overlaps.append(active.copy())
        active.remove(name)

    replace_walk(profiler, walk)
    profiler.start()
    for _ in range(10):
        profiler.take_snapshot()
    wait_until(lambda: "memory-sampler" in takers)
    profiler.stop()

    assert overlaps == []
    times = [snapshot.timestamp for snapshot in profiler.snapshots]
    assert times == sorted(times)


def test_program_gets_as_much_time_as_a_slow_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pauses: list[float] = []

    class Recorder(ReentrantEvent):
        def wait(self, timeout: float | None = None) -> bool:
            if timeout is not None:  # The sampler. stop() waits without a limit.
                pauses.append(timeout)
            return super().wait(timeout)

    monkeypatch.setattr(memory_profiler, "ReentrantEvent", Recorder)
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.001)
    replace_walk(profiler, lambda: time.sleep(0.05))
    profiler.start()
    wait_until(lambda: len(pauses) >= 4)
    profiler.stop()

    assert pauses[0] == 0.001
    assert all(pause >= 0.05 for pause in pauses[1:])


def test_report_of_a_profile_that_ended_after_the_baseline() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=3600)
    profiler.start()
    profiler.stop()
    report = profiler.generate_report()

    assert "Snapshots: 1" in report
    assert "Duration: 0.0 seconds" in report
    assert "Rate:" not in report


@pytest.mark.parametrize("interval", [0, -1.0, math.nan, math.inf])
def test_interval_must_be_a_time(interval: Any) -> None:
    with pytest.raises(ValueError, match="snapshot_interval"):
        MemoryProfiler(snapshot_interval=interval)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="this system has no fork")
@pytest.mark.filterwarnings("ignore:This process:DeprecationWarning")
def test_forked_process_does_not_wait_for_the_sampler() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
    parent = os.getpid()
    sampling, go_on = threading.Event(), threading.Event()

    def walk() -> None:
        if os.getpid() == parent and is_sampler(profiler):
            sampling.set()
            go_on.wait(180)

    replace_walk(profiler, walk)
    profiler.start()
    child = 0
    try:
        assert sampling.wait(180)
        child = os.fork()
        if child == 0:
            own = False
            # The sampler held the lock, and does not exist here
            try:
                profiler.take_snapshot()
                profiler.stop()
                own = profiler._process.pid == os.getpid()
            finally:
                os._exit(0 if own and not profiler.is_running else 1)
        ended: list[int] = []

        def has_ended() -> bool:
            pid, status = os.waitpid(child, os.WNOHANG)
            if pid:
                ended.append(os.waitstatus_to_exitcode(status))
            return bool(pid)

        try:
            wait_until(has_ended, seconds=60)
        finally:
            if not ended:
                os.kill(child, 9)
                os.waitpid(child, 0)
        assert ended == [0]
    finally:
        go_on.set()
        profiler.stop()


def test_profiler_can_start_after_its_thread_could_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(_thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    profiler = MemoryProfiler(enable_tracemalloc=True, snapshot_interval=100)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail)
        with pytest.raises(RuntimeError, match="can't start new thread"):
            profiler.start()
    assert not profiler.is_running
    assert not tracemalloc.is_tracing()
    profiler.stop()
    profiler.start()
    assert sampler_of(profiler).is_alive()
    profiler.stop()


@pytest.mark.parametrize("before_start_ends", [True, False])
def test_stop_from_a_snapshot_in_the_background(
    monkeypatch: pytest.MonkeyPatch, before_start_ends: bool
) -> None:
    """A finalizer that runs during a snapshot may stop the profiler."""
    profiler = MemoryProfiler(enable_tracemalloc=True, snapshot_interval=0.01)
    may_stop = threading.Event()
    samplers: queue.Queue[threading.Thread] = queue.Queue()

    def walk() -> None:
        if is_sampler(profiler):
            samplers.put(threading.current_thread())
            may_stop.wait(180)
            profiler.stop()

    replace_walk(profiler, walk)
    if before_start_ends:
        may_stop.set()
        start = threading.Thread.start

        def start_and_wait(thread: threading.Thread) -> None:
            start(thread)
            thread.join(180)

        monkeypatch.setattr(threading.Thread, "start", start_and_wait)
    for _ in range(2):  # It can start again
        profiler.start()
        assert profiler.is_running != before_start_ends
        sampler = samplers.get(timeout=180)
        may_stop.set()
        sampler.join(180)
        assert not profiler.is_running
        assert profiler.sampling_errors == []
        assert not tracemalloc.is_tracing()
        if not before_start_ends:
            may_stop.clear()
