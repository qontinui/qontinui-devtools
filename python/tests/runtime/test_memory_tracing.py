"""Tests of how memory profilers share tracemalloc, which the whole process has once."""

import gc
import tracemalloc
from collections.abc import Iterator

import pytest
from qontinui_devtools.runtime import MemoryProfiler

# A snapshot walks every object of the process, which is slow on a busy machine
pytestmark = pytest.mark.timeout(300)


@pytest.fixture(autouse=True)
def no_tracing() -> Iterator[None]:
    assert not tracemalloc.is_tracing()
    yield
    tracing = tracemalloc.is_tracing()
    tracemalloc.stop()
    assert not tracing


@pytest.fixture
def quick_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        MemoryProfiler, "_count_objects_by_type", lambda _self: ({"dict": 1}, 1)
    )


@pytest.mark.usefixtures("quick_walk")
@pytest.mark.parametrize("first", [0, 1])
def test_overlapping_profilers_share_tracemalloc(first: int) -> None:
    profilers = [MemoryProfiler(), MemoryProfiler()]
    for profiler in profilers:
        profiler.start()
    profilers[first].stop()
    other = profilers[1 - first]
    traced = bytearray(3_000_000)
    snapshot = other.take_snapshot().tracemalloc_snapshot
    assert snapshot is not None
    assert max(trace.size for trace in snapshot.traces) >= len(traced)
    other.stop()
    other.stop()
    assert not tracemalloc.is_tracing()


@pytest.mark.usefixtures("quick_walk")
def test_profiler_leaves_the_tracing_of_the_program_on() -> None:
    tracemalloc.start()
    traced = bytearray(3_000_000)
    profiler = MemoryProfiler()
    for _ in range(2):
        profiler.start()
        profiler.stop()
    assert tracemalloc.is_tracing()
    assert tracemalloc.get_object_traceback(traced) is not None
    tracemalloc.stop()


@pytest.mark.usefixtures("quick_walk")
def test_profiler_goes_on_when_the_program_stops_tracing() -> None:
    profiler = MemoryProfiler()
    profiler.start()
    assert profiler.baseline is not None
    assert profiler.baseline.tracemalloc_snapshot is not None
    tracemalloc.stop()
    snapshot = profiler.take_snapshot()
    assert snapshot.tracemalloc_snapshot is None
    assert snapshot.top_objects == []
    profiler.stop()
    profiler.start()
    assert profiler.take_snapshot().tracemalloc_snapshot is not None
    profiler.stop()


@pytest.mark.usefixtures("quick_walk")
def test_dropped_profiler_does_not_keep_tracing_on() -> None:
    dropped = MemoryProfiler()
    dropped.start()
    del dropped
    gc.collect()
    profiler = MemoryProfiler()
    profiler.start()
    profiler.stop()
    assert not tracemalloc.is_tracing()


def test_own_snapshots_are_not_a_leak() -> None:
    profiler = MemoryProfiler()
    profiler.start()
    for _ in range(4):
        profiler.take_snapshot()
    profiler.stop()
    counts = [snapshot.objects_by_type["tuple"] for snapshot in profiler.snapshots]
    assert "tuple" not in {leak.object_type for leak in profiler.detect_leaks()}
    data = profiler.snapshots[-1].tracemalloc_snapshot
    assert data is not None
    assert counts[-1] - counts[1] < len(data.traces) / 10
