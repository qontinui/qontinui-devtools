"""Performance benchmarks for memory profiler.

Tests profiler overhead and performance characteristics.
"""

import time
from typing import Any

import pytest
from qontinui_devtools.runtime import MemoryProfiler


def test_snapshot_overhead(benchmark: Any) -> Any:
    """Benchmark snapshot creation overhead."""
    profiler = MemoryProfiler(enable_tracemalloc=False)
    profiler.start()

    def take_snapshot() -> Any:
        return profiler.take_snapshot()

    result = benchmark(take_snapshot)
    profiler.stop()

    assert result.timestamp > 0


def test_snapshot_with_tracemalloc_overhead(benchmark: Any) -> Any:
    """Benchmark snapshot creation with tracemalloc."""
    import importlib.util

    if importlib.util.find_spec("tracemalloc") is None:
        pytest.skip("tracemalloc not available")

    profiler = MemoryProfiler(enable_tracemalloc=True)
    profiler.start()

    def take_snapshot() -> Any:
        return profiler.take_snapshot()

    result = benchmark(take_snapshot)
    profiler.stop()

    assert result.timestamp > 0


def test_leak_detection_overhead(benchmark: Any) -> Any:
    """Benchmark leak detection overhead."""
    profiler = MemoryProfiler(enable_tracemalloc=False)
    profiler.start()

    # Create some snapshots
    for _ in range(10):
        profiler.take_snapshot()
        time.sleep(0.01)

    profiler.stop()

    def detect_leaks() -> Any:
        return profiler.detect_leaks()

    leaks = benchmark(detect_leaks)
    assert isinstance(leaks, list)


# Each of the 21 snapshots walks every object in the process, which can take longer
# than the usual time limit on a busy machine. A small process would be quicker, but
# there a snapshot that keeps memory of its walk does not show.
@pytest.mark.timeout(200)
def test_profiler_memory_overhead() -> None:
    """Test memory overhead of the profiler itself."""
    import gc

    import psutil

    gc.collect()
    process = psutil.Process()
    baseline_mb = process.memory_info().rss / (1024 * 1024)

    # Create profiler and take snapshots
    profiler = MemoryProfiler(enable_tracemalloc=False)
    profiler.start()

    for _ in range(20):
        profiler.take_snapshot()

    profiler.stop()

    gc.collect()
    final_mb = process.memory_info().rss / (1024 * 1024)

    overhead_mb = final_mb - baseline_mb

    # Measured: 3.8 MB, and 10 MB if each snapshot keeps the integers of its walk
    assert overhead_mb < 6, f"Profiler overhead too high: {overhead_mb:.1f} MB"

    print(f"\nProfiler overhead: {overhead_mb:.2f} MB for 20 snapshots")


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--benchmark-only"])
