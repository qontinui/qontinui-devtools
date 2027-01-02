"""Tests of the background snapshots of the memory profiler.

They wait for a state and not for a time. The deadline only ends a broken test.
"""

import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from qontinui_devtools.runtime import MemoryProfiler

# A snapshot walks every object of the process, which is slow on a busy machine
pytestmark = pytest.mark.timeout(300)


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 180
    while not condition():
        assert time.monotonic() < deadline, "the awaited state was not reached"
        time.sleep(0.01)


def sampler_of(profiler: MemoryProfiler) -> threading.Thread:
    assert profiler._sampler is not None
    return profiler._sampler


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
    assert profiler._sampler is None
    profiler.stop()
    assert len(profiler.snapshots) == 1


def test_stop_waits_for_the_snapshot_in_progress() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
    in_progress, finish = threading.Event(), threading.Event()
    profiler.start()
    sampler = sampler_of(profiler)

    def walk() -> None:
        in_progress.set()
        finish.wait()

    replace_walk(profiler, walk)
    in_progress.wait()
    before = len(profiler.snapshots)
    stopper = threading.Thread(target=profiler.stop)
    stopper.start()
    wait_until(profiler._stop_sampling.is_set)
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


def test_program_gets_as_much_time_as_a_slow_snapshot() -> None:
    pauses: list[float] = []

    class Recorder(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            assert timeout is not None
            pauses.append(timeout)
            return super().wait(timeout)

    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.001)
    profiler._stop_sampling = Recorder()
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
