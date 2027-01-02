"""Memory profiler for detecting leaks and analyzing memory usage patterns.

This module provides tools for:
- Taking memory snapshots at intervals
- Tracking object allocation patterns
- Detecting memory leaks through growth analysis
- Analyzing memory usage trends
- Generating detailed memory reports
"""

import gc
import logging
import os
import pickle
import sys
import threading
import time
import weakref
from array import array
from collections import Counter, defaultdict
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import chain, filterfalse, islice, pairwise
from typing import Any

from .reentrant import ReentrantEvent, interrupts_a_tool, is_held_here

try:
    import psutil
except ImportError:
    psutil = None

try:
    import tracemalloc
except ImportError:
    tracemalloc = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


# The name of a class, whatever its metaclass makes of the attribute
_type_name = type.__dict__["__name__"].__get__


@dataclass
class MemorySnapshot:
    """Snapshot of memory state at a point in time."""

    timestamp: float
    total_mb: float
    rss_mb: float  # Resident Set Size
    vms_mb: float  # Virtual Memory Size
    objects_by_type: dict[str, int]  # Type name → count
    top_objects: list[tuple[str, int]]  # (type, size_bytes)
    # A snapshot of tracemalloc, pickled: it holds a tuple for every allocation, which
    # the next memory snapshots would count as a leak
    tracemalloc_data: bytes | None = None
    gc_stats: dict[str, Any] = field(default_factory=dict)

    @property
    def tracemalloc_snapshot(self) -> Any | None:
        """The ``tracemalloc.Snapshot``, or None. Unpickled anew each time it is read."""
        if self.tracemalloc_data is None:
            return None
        return pickle.loads(self.tracemalloc_data)

    def __str__(self) -> str:
        """String representation of snapshot."""
        return (
            f"MemorySnapshot(timestamp={self.timestamp:.2f}, "
            f"total_mb={self.total_mb:.2f}, "
            f"objects={sum(self.objects_by_type.values())})"
        )


@dataclass
class MemoryLeak:
    """Detected memory leak with growth metrics."""

    object_type: str
    count_increase: int
    size_increase_mb: float
    growth_rate: float  # objects/second
    samples: list[tuple[float, int]]  # (timestamp, count)
    confidence: float = 0.0  # 0.0 to 1.0

    def __str__(self) -> str:
        """String representation of leak."""
        return (
            f"MemoryLeak({self.object_type}: +{self.count_increase} objects, "
            f"+{self.size_increase_mb:.2f} MB, {self.growth_rate:.2f} obj/s, "
            f"confidence={self.confidence:.2%})"
        )


class _Run:
    """One run of a profiler, from ``start()`` until all that it took is released."""

    def __init__(self) -> None:
        # The thread that is in start(), until that is complete
        self.starter: int | None = threading.get_ident()
        self.sampler: threading.Thread | None = None
        self.stop_requested = ReentrantEvent()
        self.ended = ReentrantEvent()


class MemoryProfiler:
    """Profile memory usage and detect leaks.

    With a ``snapshot_interval``, a background thread takes a snapshot at that
    interval from ``start()`` to ``stop()``. Without one, the only snapshots are the
    baseline and those the caller takes. The caller can take snapshots in both cases.

    With ``enable_tracemalloc``, ``start()`` starts tracemalloc unless it runs already, and
    the last profiler to stop ends it if a profiler had started it. A program that calls
    ``tracemalloc.start()`` itself while a profiler runs should go on without relying on it
    after that, because tracemalloc does not tell who uses it. Nor should one that restarts
    tracemalloc after a profiler was dropped without ``stop()``. If the program stops
    tracemalloc, the snapshots go on without its data.
    """

    # Kept here because the interpreter clears the modules before the last finalizers run
    _is_finalizing = staticmethod(sys.is_finalizing)

    # Shared by all profilers. Two walks at once would each find the lists of the other,
    # with every object in them, and grow until the memory is used up.
    _walk_lock = threading.RLock()

    # Guards the change from one run to the next, and the use of tracemalloc. One for all
    # profilers: a handler that interrupts its holder can take it again for any of them,
    # and nothing is waited for under it.
    _state_lock = threading.RLock()

    # The runs that use tracemalloc, without those whose profiler was dropped
    _tracing_runs: "weakref.WeakSet[_Run]" = weakref.WeakSet()
    _started_tracing = False

    def __init__(
        self,
        enable_tracemalloc: bool = True,
        snapshot_interval: float | None = None,
        track_top_n: int = 20,
    ) -> None:
        """Initialize memory profiler.

        Args:
            enable_tracemalloc: Enable tracemalloc for detailed tracking
            snapshot_interval: Seconds between background snapshots, or None to take
                none. The pause between two of them is at least as long as the first
                one took, so a shorter interval cannot starve the program.
            track_top_n: Number of top objects to track by size
        """
        if psutil is None:
            raise ImportError(
                "psutil is required for memory profiling. Install it with: pip install psutil"
            )

        if snapshot_interval is not None and not (
            0 < snapshot_interval <= threading.TIMEOUT_MAX
        ):
            raise ValueError("snapshot_interval must be a positive number of seconds")

        self._snapshots: list[MemorySnapshot] = []
        self._baseline: MemorySnapshot | None = None
        self._enable_tracemalloc = enable_tracemalloc and tracemalloc is not None
        self._interval = snapshot_interval
        self._track_top_n = track_top_n
        self._process = psutil.Process()
        # Reentrant, because a snapshot collects garbage, which runs finalizers
        self._snapshot_lock = threading.RLock()
        self._run: _Run | None = None
        self._sampling_errors: list[str] = []
        if hasattr(os, "register_at_fork"):
            profiler = weakref.WeakMethod(self._after_fork)
            os.register_at_fork(
                after_in_child=lambda: (method := profiler()) and method()
            )

    def _after_fork(self) -> None:
        """Make the copy in a forked process usable. No sampler runs there.

        Another thread may have held the locks, and does not exist in this process.
        """
        MemoryProfiler._walk_lock = threading.RLock()
        MemoryProfiler._state_lock = threading.RLock()
        self._snapshot_lock = threading.RLock()
        self._process = psutil.Process()
        run = self._run
        if run is not None:
            run.sampler = None
            run.stop_requested, run.ended = ReentrantEvent(), ReentrantEvent()
            if run.starter != threading.get_ident():
                run.starter = None  # Else this process is in start() too

    def start(self) -> None:
        """Take the baseline and start the background snapshots, if any.

        A stop() from a signal handler or a finalizer that interrupts this ends the run
        soon after this is complete. Before ``is_running`` is true, it has no effect.
        """
        run = _Run()
        try:
            with self._state_lock:
                if self._run is not None:
                    raise RuntimeError("Memory profiler is already running")
                self._run = run

            if self._enable_tracemalloc:
                self._use_tracing(run)

            self._sampling_errors = []
            self._baseline = self.take_snapshot()
            if self._interval is not None and not run.stop_requested.is_set():
                run.sampler = threading.Thread(
                    target=self._sample,
                    args=(run, self._interval),
                    name="memory-sampler",
                    daemon=True,
                )
                run.sampler.start()
        except BaseException:  # For example, the system allows no more threads
            run.stop_requested.set()
            if run.sampler is not None and run.sampler.ident is None:
                run.sampler = None  # A stop() in another thread cannot join it
            self._finish(run)
            raise
        run.starter = None
        # stop() sets the request before it reads the starter, so one of both sees it
        if run.stop_requested.is_set() and run.sampler is None:
            self._finish(run)

    def stop(self) -> None:
        """Stop memory profiling. Waits for a background snapshot in progress.

        Any thread may call this, and so may a finalizer or a signal handler. If that
        interrupts a call to a MemoryProfiler or a MetricsCollector, this does not wait.
        The profiler then stops soon after: when its start() or its background snapshot
        is complete.
        """
        if self._is_finalizing():  # The other threads are frozen, perhaps with a lock
            return
        run = self._run
        if run is None:
            return
        run.stop_requested.set()
        if run.starter is None and run.sampler is None:
            self._finish(run)
        if not interrupts_a_tool():
            run.ended.wait()
            if run.sampler is not None:
                # Limited: if a handler calls this, the code that it interrupts may hold a
                # lock of threading, which the thread needs to end
                run.sampler.join(1)

    def _finish(self, run: _Run) -> None:
        """Release what start() took. Several threads may call this for the same run."""
        with self._state_lock:
            if self._run is run:
                if self._enable_tracemalloc:
                    self._release_tracing(run)
                # Last: a start() in another thread may begin a new run from here on
                self._run = None
        run.ended.set()

    @classmethod
    def _use_tracing(cls, run: _Run) -> None:
        """Have tracemalloc run at least until the run releases it."""
        with cls._state_lock:
            # Before the check: a handler may stop the only other run in between
            cls._tracing_runs.add(run)
            if not tracemalloc.is_tracing():
                cls._started_tracing = True
                tracemalloc.start()

    @classmethod
    def _release_tracing(cls, run: _Run) -> None:
        """Stop tracemalloc if a run started it and this was the last one."""
        with cls._state_lock:
            cls._tracing_runs.discard(run)
            if cls._started_tracing and not cls._tracing_runs:
                # First: a handler may start tracing again right after the stop
                cls._started_tracing = False
                tracemalloc.stop()

    def _sample(self, run: _Run, interval: float) -> None:
        """Take snapshots until a stop is requested. Runs in the background thread."""
        pause = interval
        while not run.stop_requested.wait(pause):
            began = time.monotonic()
            try:
                self.take_snapshot()
            except Exception as e:
                # Kept as text: the traceback would keep every object of the walk alive
                self._sampling_errors.append(f"{type(e).__name__}: {e}")
                logger.warning("A background memory snapshot failed: %r", e)
            took = time.monotonic() - began
            pause = max(interval - took, took)
        self._finish(run)

    def take_snapshot(self) -> MemorySnapshot:
        """Take a memory snapshot. Waits for one that another thread is taking.

        Returns:
            MemorySnapshot with current memory state

        Raises:
            RuntimeError: If a finalizer or a signal handler that interrupts the snapshot
                of another profiler calls this, and this profiler takes one already,
                which cannot end before the interrupted one
        """
        can_wait = not is_held_here(MemoryProfiler._walk_lock)
        if not self._snapshot_lock.acquire(blocking=can_wait):
            raise RuntimeError("The profiler takes a snapshot, which waits for this thread")
        try:
            return self._take_snapshot_locked()
        finally:
            self._snapshot_lock.release()

    def _take_snapshot_locked(self) -> MemorySnapshot:
        """Take and store a snapshot. The caller must hold ``_snapshot_lock``."""
        # Force garbage collection for accurate measurement
        gc.collect()

        # Get process memory info
        mem_info = self._process.memory_info()

        # Count objects by type
        objects_by_type, tracked_objects = self._count_objects_by_type()

        # Get GC statistics
        gc_stats = self._get_gc_stats(tracked_objects)

        # Take tracemalloc snapshot
        tm_snapshot = None
        if self._enable_tracemalloc:
            # It raises an error if tracemalloc does not run: this profiler does not, or
            # the program has stopped it
            with suppress(RuntimeError):
                tm_snapshot = tracemalloc.take_snapshot()

        # Get top objects by estimated size
        top_objects = self._get_top_objects(tm_snapshot)

        snapshot = MemorySnapshot(
            timestamp=time.time(),
            total_mb=mem_info.rss / (1024 * 1024),
            rss_mb=mem_info.rss / (1024 * 1024),
            vms_mb=mem_info.vms / (1024 * 1024),
            objects_by_type=objects_by_type,
            top_objects=top_objects,
            tracemalloc_data=None if tm_snapshot is None else pickle.dumps(tm_snapshot, -1),
            gc_stats=gc_stats,
        )

        self._snapshots.append(snapshot)
        return snapshot

    def _count_objects_by_type(self) -> tuple[dict[str, int], int]:
        """Count all objects by their type.

        Returns:
            Dictionary mapping type names to counts, and the number of objects the
            garbage collector tracks
        """
        # An object whose last reference the walk holds is finalized with the lists. The
        # finalizer may use another profiler, whose sampler may wait for the lock, so the
        # lists must outlive the lock. An automatic garbage collection can still run a
        # finalizer in here. To prevent that, collections would have to be disabled for
        # the whole process, and would stay so in a process forked in the meantime. Only
        # an object that became garbage since the snapshot collected is finalized here,
        # and its stop() or take_snapshot() does not wait for the sampler.
        with MemoryProfiler._walk_lock:
            types, counts, walked = self._count_types()
        del walked

        objects_by_type: dict[str, int] = defaultdict(int)
        for object_type, count in zip(types, counts, strict=False):
            objects_by_type[_type_name(object_type)] += count

        return dict(objects_by_type), counts[-1]

    @staticmethod
    def _count_types() -> tuple[list[type], "array[int]", tuple[list[Any], list[Any]]]:
        """Count the objects of each type in one walk over the process.

        The garbage collector does not track strings, numbers, or containers that
        hold only such values, so the untracked objects that tracked ones refer to
        are counted too. What only an untracked object refers to, such as a string in
        a tuple of strings, is missed. The walk covers every object, so each step
        iterates in C.

        Returns:
            The types, and the count of each followed by the number of tracked
            objects. The counts are in an array because an integer object created
            here and kept in the snapshot would share its memory arena with the
            temporaries of the walk, and keep several MB from being returned.
            Last, the lists that keep the counted objects alive.
        """
        objects = gc.get_objects()
        referents = gc.get_referents(*objects)
        untracked = {id(obj): obj for obj in filterfalse(gc.is_tracked, referents)}

        types = map(type, chain(objects, untracked.values()))
        types_by_id: dict[int, type] = {}
        counts: dict[int, int] = defaultdict(int)
        # Counts up to 256 are integers that CPython caches. Larger ones are new
        # objects, and allocating one per counted object is slow under tracemalloc.
        while batch := list(islice(types, 256)):
            try:
                found = list(Counter(batch).items())
            except Exception:  # A metaclass can make its classes unhashable
                found = [(object_type, 1) for object_type in batch]
            for object_type, count in found:
                types_by_id[id(object_type)] = object_type
                counts[id(object_type)] += count

        totals = array("q", [*counts.values(), len(objects)])
        return [types_by_id[i] for i in counts], totals, (objects, referents)

    def _get_top_objects(self, snapshot: Any | None) -> list[tuple[str, int]]:
        """Get top N objects by estimated size.

        Args:
            snapshot: tracemalloc snapshot, or None if tracemalloc is disabled

        Returns:
            List of (type_name, estimated_size) tuples
        """
        if snapshot is None:
            return []

        try:
            top_stats = snapshot.statistics("lineno")

            # Group by type and sum sizes
            type_sizes: dict[str, int] = defaultdict(int)

            for stat in top_stats[: self._track_top_n * 5]:
                # This is a rough estimate - we track by line number
                type_sizes[str(stat.traceback)] += stat.size

            # Sort by size and take top N
            sorted_types = sorted(type_sizes.items(), key=lambda x: x[1], reverse=True)
            return sorted_types[: self._track_top_n]

        except Exception:
            return []

    def _get_gc_stats(self, tracked_objects: int) -> dict[str, Any]:
        """Get garbage collection statistics.

        Args:
            tracked_objects: Number of objects the collector tracks

        Returns:
            Dictionary with GC stats
        """
        return {
            "collections": gc.get_count(),
            "objects": tracked_objects,
            "garbage": len(gc.garbage),
            "is_enabled": gc.isenabled(),
        }

    def detect_leaks(
        self,
        min_samples: int = 3,
        growth_threshold: float = 10.0,  # objects/second
        min_increase: int = 100,  # minimum object count increase
        snapshots: list[MemorySnapshot] | None = None,
    ) -> list[MemoryLeak]:
        """Detect memory leaks from snapshots.

        Args:
            min_samples: Minimum number of samples required
            growth_threshold: Minimum growth rate (objects/sec)
            min_increase: Minimum absolute increase in object count
            snapshots: Snapshots to judge. Default: all that were taken.

        Returns:
            List of detected memory leaks
        """
        if snapshots is None:
            snapshots = self._snapshots
        if len(snapshots) < min_samples:
            return []

        leaks: list[MemoryLeak] = []

        # Get all object types that appear in snapshots
        all_types: set[str] = set()
        for snapshot in snapshots:
            all_types.update(snapshot.objects_by_type.keys())

        # Analyze each object type
        for obj_type in all_types:
            samples = [
                (s.timestamp, s.objects_by_type.get(obj_type, 0)) for s in snapshots
            ]

            # Check for steady growth
            is_growing, growth_rate, confidence = self._analyze_growth(
                samples, growth_threshold
            )

            if is_growing:
                # Calculate metrics
                first_count = samples[0][1]
                last_count = samples[-1][1]
                count_increase = last_count - first_count

                if count_increase >= min_increase:
                    # Estimate size increase (rough)
                    size_increase_mb = self._estimate_size_increase(
                        obj_type, count_increase
                    )

                    leak = MemoryLeak(
                        object_type=obj_type,
                        count_increase=count_increase,
                        size_increase_mb=size_increase_mb,
                        growth_rate=growth_rate,
                        samples=samples,
                        confidence=confidence,
                    )
                    leaks.append(leak)

        # Sort by confidence and growth rate
        leaks.sort(key=lambda x: (x.confidence, x.growth_rate), reverse=True)

        return leaks

    def _analyze_growth(
        self, samples: list[tuple[float, int]], threshold: float
    ) -> tuple[bool, float, float]:
        """Analyze if samples show steady growth.

        Growth is steady if it follows a straight line, or if it is faster than the
        threshold in more than 70 % of the intervals between samples and of the time.
        The line misses growth that is sampled unevenly: a few samples in quick
        succession outweigh a long interval.

        Args:
            samples: List of (timestamp, count) tuples
            threshold: Minimum growth rate threshold

        Returns:
            (is_growing, growth_rate, confidence)
        """
        if len(samples) < 2:
            return False, 0.0, 0.0

        # Extract times and counts
        times = [s[0] - samples[0][0] for s in samples]  # Normalize to start at 0
        counts = [s[1] for s in samples]

        # Simple linear regression: y = mx + b
        n = len(samples)
        sum_x = sum(times)
        sum_y = sum(counts)
        sum_xy = sum(t * c for t, c in zip(times, counts, strict=False))
        sum_xx = sum(t * t for t in times)

        # Calculate slope (growth rate)
        denominator = n * sum_xx - sum_x * sum_x
        if denominator == 0:
            return False, 0.0, 0.0

        slope = (n * sum_xy - sum_x * sum_y) / denominator
        intercept = (sum_y - slope * sum_x) / n

        # Calculate R-squared (confidence)
        mean_y = sum_y / n
        ss_tot = sum((c - mean_y) ** 2 for c in counts)
        ss_res = sum(
            (counts[i] - (slope * times[i] + intercept)) ** 2 for i in range(n)
        )

        r_squared = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0

        # Check if growth is significant
        if slope > threshold and r_squared > 0.7:
            return True, slope, r_squared

        duration = times[-1]
        rate = (counts[-1] - counts[0]) / duration if duration > 0 else 0.0
        growing = [
            t2 - t1
            for (t1, c1), (t2, c2) in pairwise(zip(times, counts, strict=True))
            if c2 - c1 > threshold * (t2 - t1)
        ]
        if rate > threshold:
            share = min(len(growing) / (n - 1), sum(growing) / duration)
            if share > 0.7:
                return True, rate, share

        return False, slope, r_squared

    def _estimate_size_increase(self, obj_type: str, count_increase: int) -> float:
        """Estimate memory size increase for object type.

        Args:
            obj_type: Type name
            count_increase: Number of new objects

        Returns:
            Estimated size increase in MB
        """
        # Rough estimates for common types
        size_estimates = {
            "dict": 240,  # bytes per dict
            "list": 64,  # bytes per list
            "tuple": 48,  # bytes per tuple
            "str": 50,  # average string
            "int": 28,  # bytes per int
            "float": 24,  # bytes per float
            "set": 224,  # bytes per set
            "object": 16,  # base object
        }

        estimated_bytes = size_estimates.get(obj_type, 32) * count_increase
        return estimated_bytes / (1024 * 1024)

    def compare_snapshots(
        self, snapshot1: MemorySnapshot, snapshot2: MemorySnapshot
    ) -> dict[str, Any]:
        """Compare two snapshots.

        Args:
            snapshot1: First snapshot
            snapshot2: Second snapshot

        Returns:
            Dictionary with comparison metrics
        """
        time_diff = snapshot2.timestamp - snapshot1.timestamp
        memory_diff = snapshot2.total_mb - snapshot1.total_mb

        # Compare object counts
        type_diffs: dict[str, int] = {}
        all_types = set(snapshot1.objects_by_type.keys()) | set(
            snapshot2.objects_by_type.keys()
        )

        for obj_type in all_types:
            count1 = snapshot1.objects_by_type.get(obj_type, 0)
            count2 = snapshot2.objects_by_type.get(obj_type, 0)
            diff = count2 - count1
            if diff != 0:
                type_diffs[obj_type] = diff

        # Sort by absolute difference
        sorted_diffs = sorted(type_diffs.items(), key=lambda x: abs(x[1]), reverse=True)

        return {
            "time_diff": time_diff,
            "memory_diff_mb": memory_diff,
            "memory_rate_mb_per_sec": memory_diff / time_diff if time_diff > 0 else 0,
            "total_objects_diff": sum(type_diffs.values()),
            "type_diffs": dict(sorted_diffs[:20]),  # Top 20
            "gc_collections_diff": [
                snapshot2.gc_stats["collections"][i]
                - snapshot1.gc_stats["collections"][i]
                for i in range(3)
            ],
        }

    def generate_report(self) -> str:
        """Generate comprehensive memory profiling report.

        Returns:
            Multi-line report string
        """
        lines: list[Any] = []
        lines.append("=" * 80)
        lines.append("MEMORY PROFILING REPORT")
        lines.append("=" * 80)
        lines.append("")

        if not self._snapshots:
            lines.append("No snapshots collected.")
            return "\n".join(lines)

        # Summary
        first = self._snapshots[0]
        last = self._snapshots[-1]
        duration = last.timestamp - first.timestamp

        lines.append("SUMMARY")
        lines.append("-" * 80)
        lines.append(f"Duration: {duration:.1f} seconds")
        lines.append(f"Snapshots: {len(self._snapshots)}")
        lines.append(
            f"Memory: {first.total_mb:.1f} MB → {last.total_mb:.1f} MB "
            f"({last.total_mb - first.total_mb:+.1f} MB)"
        )
        if duration > 0:  # A single snapshot has no rate
            lines.append(
                f"Rate: {(last.total_mb - first.total_mb) / duration:.2f} MB/second"
            )
        lines.append("")

        # Detect leaks
        leaks = self.detect_leaks()
        if leaks:
            lines.append("DETECTED MEMORY LEAKS")
            lines.append("-" * 80)
            for i, leak in enumerate(leaks[:10], 1):
                lines.append(
                    f"{i}. {leak.object_type}: +{leak.count_increase:,} objects "
                    f"(+{leak.size_increase_mb:.2f} MB, "
                    f"growth={leak.growth_rate:.1f} obj/s, "
                    f"confidence={leak.confidence:.1%})"
                )
            lines.append("")

        # Object count changes
        if len(self._snapshots) >= 2:
            comparison = self.compare_snapshots(first, last)
            lines.append("TOP OBJECT COUNT CHANGES")
            lines.append("-" * 80)
            for obj_type, diff in list(comparison["type_diffs"].items())[:15]:
                lines.append(f"  {obj_type:30s} {diff:+10,d}")
            lines.append("")

        # GC statistics
        lines.append("GARBAGE COLLECTION")
        lines.append("-" * 80)
        lines.append(
            f"Collections (gen0, gen1, gen2): {tuple(last.gc_stats['collections'])}"
        )
        lines.append(f"Total objects: {last.gc_stats['objects']:,}")
        lines.append(f"Garbage objects: {last.gc_stats['garbage']}")
        lines.append("")

        lines.append("=" * 80)

        return "\n".join(lines)

    @property
    def snapshots(self) -> list[MemorySnapshot]:
        """Get all collected snapshots."""
        return self._snapshots.copy()

    @property
    def baseline(self) -> MemorySnapshot | None:
        """Get baseline snapshot."""
        return self._baseline

    @property
    def sampling_errors(self) -> list[str]:
        """Get the errors of the background snapshots that failed since start()."""
        return self._sampling_errors.copy()

    @property
    def is_running(self) -> bool:
        """Get whether the profiler is currently running."""
        return self._run is not None

    def clear(self) -> None:
        """Clear all collected snapshots. One that is being taken is added after that."""
        # Without the lock: a signal handler may call this while the thread that it
        # interrupts holds what the snapshot in progress waits for
        self._snapshots.clear()
        self._baseline = None

    def get_memory_usage(self) -> dict[str, float]:
        """Get current memory usage (for compatibility with tests).

        Returns:
            Dictionary with current_mb, peak_mb, and snapshots count
        """
        if not self._snapshots:
            return {"current_mb": 0.0, "peak_mb": 0.0, "snapshots": 0}

        current_mb = self._snapshots[-1].total_mb
        peak_mb = max(s.total_mb for s in self._snapshots)

        return {
            "current_mb": current_mb,
            "peak_mb": peak_mb,
            "snapshots": len(self._snapshots),
        }

    def export(self, output_path: str, format: str = "json") -> None:
        """Export memory profiling data (for compatibility with tests).

        Args:
            output_path: Output file path
            format: Export format (json or text)
        """
        import json
        from pathlib import Path

        if format == "json":
            data = {
                "snapshots": [
                    {
                        "timestamp": s.timestamp,
                        "total_mb": s.total_mb,
                        "rss_mb": s.rss_mb,
                        "vms_mb": s.vms_mb,
                        "objects_by_type": s.objects_by_type,
                        "gc_stats": s.gc_stats,
                    }
                    for s in self._snapshots
                ],
                "leaks": [
                    {
                        "object_type": leak.object_type,
                        "count_increase": leak.count_increase,
                        "size_increase_mb": leak.size_increase_mb,
                        "growth_rate": leak.growth_rate,
                        "confidence": leak.confidence,
                    }
                    for leak in self.detect_leaks()
                ],
                "summary": self.get_memory_usage(),
            }

            Path(output_path).write_text(json.dumps(data, indent=2))
        else:
            # Text format
            Path(output_path).write_text(self.generate_report())
