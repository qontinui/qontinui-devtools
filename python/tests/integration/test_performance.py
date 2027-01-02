"""Performance, volume and leak tests of the runtime tools.

Costs are CPU time, which other programs on the machine do not change much, or the
elapsed time of the fastest of several batches, which shows a tool that waits. The
limits are far above what was measured, to fail on a wrong algorithm and not on a
slow machine.
"""

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from qontinui_devtools.runtime import (
    ActionProfiler,
    DashboardServer,
    EventTracer,
    MemoryProfiler,
    MetricsCollector,
    analyze_latencies,
    detect_anomalies,
    get_object_size_deep,
    load_traces,
    save_traces,
)

from .helpers import (
    profiler_in_session,
    report_action,
    run_together,
    running,
    trace_operation,
    view,
    wait_until,
)

pytestmark = [pytest.mark.integration, pytest.mark.performance]

# Seconds that a tool may add to an action or an event
MAX_COST = 0.001


def measure(work: Callable[[], Any], batches: int = 10, calls: int = 10) -> list[float]:
    """Get the CPU time of a call, and the elapsed time of a call. Seconds.

    Both come from the fastest batch, which was disturbed least.
    """
    cpu: list[float] = []
    elapsed: list[float] = []
    for _ in range(batches):
        cpu_start, start = time.process_time(), time.perf_counter()
        for _ in range(calls):
            work()
        elapsed.append((time.perf_counter() - start) / calls)
        cpu.append((time.process_time() - cpu_start) / calls)
    return [min(cpu), min(elapsed)]


class TestProfilerPerformance:
    """Performance tests for ActionProfiler."""

    def test_profiler_overhead(self, quick_action: Any) -> None:
        """Test what profiling adds to an action."""
        profiler = profiler_in_session()

        def profiled() -> None:
            with profiler.profile_action("sample"):
                quick_action.execute(iterations=10)

        bare = measure(lambda: quick_action.execute(iterations=10))
        # Measured: 0.1 ms
        for with_tool, without in zip(measure(profiled), bare, strict=True):
            assert with_tool - without < MAX_COST
        assert profiler.get_summary()["total_actions"] == 100

    def test_profiler_scalability(self, quick_action: Any) -> None:
        """Test that the cost of an action does not grow with their number."""
        profiler = profiler_in_session()

        def profiled() -> None:
            with profiler.profile_action("sample"):
                quick_action.execute(iterations=5)

        costs = [measure(profiled, batches=10, calls=n // 10)[0] for n in (10, 100, 1000)]
        last = measure(profiled)[0]

        assert last < 3 * min(costs)
        session = profiler.end_session()
        assert session.summary["total_actions"] == 10 + 100 + 1000 + 100
        assert session.summary["successful_actions"] == len(session.profiles)

    @pytest.mark.usefixtures("light_heap")
    def test_profiler_memory_usage(self, quick_action: Any) -> None:
        """Test what a session of 1000 actions holds, and that it can be released."""
        profiler = profiler_in_session()
        memory = MemoryProfiler(enable_tracemalloc=False)
        for _ in range(1000):
            with profiler.profile_action("sample"):
                quick_action.execute(iterations=10)
        session: Any = profiler.end_session()

        # Measured: 0.6 KB for each action
        assert get_object_size_deep(session) < 1000 * 4096
        assert memory.take_snapshot().objects_by_type["ActionProfile"] == 1000
        del session
        assert "ActionProfile" not in memory.take_snapshot().objects_by_type


class TestEventTracerPerformance:
    """Performance tests for EventTracer."""

    def test_event_tracer_overhead(self, quick_action: Any) -> None:
        """Test what tracing adds to an operation."""
        tracer = EventTracer()
        bare = measure(lambda: quick_action._process_iteration(0))
        traced = measure(lambda: trace_operation(tracer, "event", quick_action, 0))
        # Measured: 0.004 ms
        for with_tool, without in zip(traced, bare, strict=True):
            assert with_tool - without < MAX_COST

    def test_event_tracer_latency(self) -> None:
        """Test that an event takes no longer when the tracer is full."""
        event = iter(range(1_000_000))

        def trace(tracer: EventTracer) -> None:
            number = next(event)
            tracer.start_trace(str(number), "event")
            tracer.complete_trace(str(number))

        empty = EventTracer()
        full = EventTracer()
        for _ in range(10_000):  # The default capacity
            trace(full)
        before = measure(lambda: trace(empty), calls=100)
        after = measure(lambda: trace(full), calls=100)

        assert len(full.get_all_traces()) == 10_000
        assert len(empty.get_all_traces()) == 1000
        for when_full, when_empty in zip(after, before, strict=True):
            assert when_full < MAX_COST
            assert when_full < 10 * when_empty

    @pytest.mark.usefixtures("light_heap")
    def test_event_tracer_memory_growth(self) -> None:
        """Test that the memory of the tracer stays within its capacity."""
        tracer = EventTracer(max_traces=1000)
        memory = MemoryProfiler(enable_tracemalloc=False)
        for number in range(10_000):
            tracer.start_trace(str(number), "event", {"index": number, "data": "x" * 100})
            tracer.complete_trace(str(number))

        # The newest remain
        assert [t.event_id for t in tracer.get_all_traces()] == [
            str(number) for number in range(9000, 10_000)
        ]
        assert memory.take_snapshot().objects_by_type["EventTrace"] == 1000
        # Measured: 0.8 KB for each event
        assert get_object_size_deep(tracer.get_all_traces()) < 1000 * 4096


@pytest.mark.usefixtures("light_heap")
class TestMemoryProfilerPerformance:
    """Performance tests for MemoryProfiler."""

    def test_memory_profiler_overhead(self, memory_intensive_action: Any) -> None:
        """Test that a program does not pay between the snapshots.

        With tracemalloc it pays for every allocation, several times the normal price.
        """

        def allocate() -> None:
            memory_intensive_action.execute(size_mb=0)
            memory_intensive_action.cleanup()

        bare = measure(allocate, calls=1)[0]
        memory = MemoryProfiler(enable_tracemalloc=False)
        memory.start()
        profiled = measure(allocate, calls=1)[0]
        memory.stop()
        # Measured: at most 1.6, and at least 10 with tracemalloc
        assert profiled < 5 * bare

    def test_memory_profiler_sampling_performance(
        self, sample_action_instance: Any
    ) -> None:
        """Test that a shorter interval gives more snapshots of the same action."""
        profiler = profiler_in_session()
        # A snapshot of a light heap takes a few milliseconds
        samplers = [
            MemoryProfiler(enable_tracemalloc=False, snapshot_interval=interval)
            for interval in (0.02, 0.1, 0.5)
        ]
        with profiler.profile_action("sampled") as profile:
            for sampler in samplers:
                sampler.start()
            wait_until(
                lambda: sample_action_instance.execute(iterations=3)
                and len(samplers[2].snapshots) >= 4,
                "snapshots at the longest interval",
            )
            for sampler in samplers:
                sampler.stop()

        fast, medium, slow = (len(sampler.snapshots) for sampler in samplers)
        assert fast > medium > slow
        # Three pauses of 0.5 s
        assert profile.duration >= 1.5
        assert [sampler.sampling_errors for sampler in samplers] == [[], [], []]


class TestStressTests:
    """Stress tests for the runtime tools."""

    @pytest.mark.stress
    def test_event_tracer_stress_high_volume(self, temp_test_dir: Path) -> None:
        """Test the analysis of 10,000 events, before and after the trace file."""
        tracer = EventTracer()
        for number in range(10_000):
            trace = tracer.start_trace(str(number), "stress")
            # Given latencies of 0 to 99 times 1/128 s, which a float holds exactly
            began = trace.checkpoints[0].timestamp
            trace.add_checkpoint("handled", began + (number % 100) / 128)
            if number % 10:
                tracer.complete_trace(str(number))

        path = str(temp_test_dir / "events.json")
        save_traces(tracer.get_all_traces(), path)
        loaded = load_traces(path)
        assert loaded == tracer.get_all_traces()

        flow = EventTracer.from_traces(loaded).analyze_flow()
        assert (flow.completed_events, flow.lost_events) == (9000, 1000)
        stage = analyze_latencies(loaded)["trace_start -> handled"]
        assert stage["count"] == 10_000
        assert stage["mean"] == pytest.approx(49.5 / 128)
        assert (stage["p50"], stage["p95"], stage["p99"]) == (50 / 128, 95 / 128, 99 / 128)
        # More than 1.9 times the average: 95 to 99
        assert len(detect_anomalies(loaded, threshold=1.9)) == 500

    @pytest.mark.usefixtures("light_heap")
    def test_concurrent_stress_all_tools(self, concurrent_action: Any) -> None:
        """Test that 10 threads can record with, and read from, all tools at once.

        This is the only test for a deadlock between the tools, so it is not marked as a
        stress test, which a quick run leaves out.
        """
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.2)
        collector = MetricsCollector(sample_interval=0.2)

        def work(thread: int) -> None:
            with profiler.profile_action("thread", str(thread)) as profile:
                for iteration in range(100):
                    event_id = f"{thread}:{iteration}"
                    tracer.start_trace(event_id, "iteration")
                    concurrent_action.execute_threaded(thread, iterations=10)
                    latency = tracer.complete_trace(event_id).total_latency
                    collector.record_event(latency)
                    if iteration % 20 == 0:
                        tracer.analyze_flow()
                        profiler.get_summary()
                        memory.take_snapshot()
                        collector.get_latest_metrics()
            report_action(collector, profile)

        memory.start()
        with running(DashboardServer("127.0.0.1", 0, collector)) as url:
            run_together(work, 10)
            shown = view(url)
        memory.stop()

        assert concurrent_action.shared_counter == 10 * 100 * 10
        session = profiler.end_session()
        assert sorted(p.action_id for p in session.profiles) == [str(i) for i in range(10)]
        assert session.summary["min_duration"] >= 100 * 10 * 0.001
        flow = tracer.analyze_flow()
        assert (flow.total_events, flow.completed_events) == (1000, 1000)
        assert shown["actions"]["total_actions"] == 10
        assert shown["events"]["events_processed"] == 1000
        # The baseline, 5 of each thread, and those of the background
        assert len(memory.snapshots) > 1 + 10 * 5
        assert memory.sampling_errors == []

    @pytest.mark.stress
    def test_long_running_monitoring(self, quick_action: Any) -> None:
        """Test that the totals stay right when the histories are full."""
        profiler = profiler_in_session()
        tracer = EventTracer(max_traces=100)
        collector = MetricsCollector(sample_interval=0.01, history_size=50)

        with running(DashboardServer("127.0.0.1", 0, collector)) as url:
            for number in range(1000):
                try:
                    with profiler.profile_action("sample") as profile:
                        trace_operation(tracer, str(number), quick_action, number)
                        if number % 10 == 0:
                            raise RuntimeError("every tenth action fails")
                except RuntimeError:
                    pass
                report_action(collector, profile)
            shown = view(url)

        assert shown["actions"]["total_actions"] == 1000
        assert shown["actions"]["error_count"] == 100
        assert shown["actions"]["success_rate"] == 90
        summary = profiler.end_session().summary
        assert (summary["total_actions"], summary["failed_actions"]) == (1000, 100)
        assert [t.event_id for t in tracer.get_all_traces()] == [
            str(number) for number in range(900, 1000)
        ]


@pytest.mark.usefixtures("light_heap")
class TestMemoryLeakDetection:
    """Use the memory profiler to find leaks in the other tools."""

    @staticmethod
    def _growth(cycle: Callable[[], None], type_name: str) -> int:
        """Repeat a cycle of 1000 records 5 times.

        Returns the growth in the number of objects from the second time to the last.
        The first snapshot creates a few hundred objects that remain.
        """
        memory = MemoryProfiler(enable_tracemalloc=False)
        totals: list[int] = []
        for _ in range(5):
            cycle()
            counts = memory.take_snapshot().objects_by_type
            assert type_name not in counts
            totals.append(sum(counts.values()))
        return totals[-1] - totals[1]

    def test_profiler_no_memory_leak(self, quick_action: Any) -> None:
        """Test that the profiler keeps nothing of a session that has ended."""
        profiler = ActionProfiler()

        def session(actions: int = 1000) -> None:
            profiler.start_session()
            for _ in range(actions):
                with profiler.profile_action("sample"):
                    quick_action.execute(iterations=5)
            assert profiler.end_session().get_action_count() == actions

        session(100)  # Warm up
        # Measured: 27. A leak of one object in ten actions would exceed this.
        assert self._growth(session, "ActionProfile") < 300

    def test_event_tracer_no_memory_leak(self) -> None:
        """Test that the tracer keeps nothing of the events it was told to clear."""
        tracer = EventTracer()

        def fill_and_clear() -> None:
            for number in range(1000):
                tracer.start_trace(str(number), "event", {"index": number})
                tracer.complete_trace(str(number))
            assert tracer.analyze_flow().completed_events == 1000
            tracer.clear()

        assert self._growth(fill_and_clear, "EventTrace") < 300


class TestOverallPerformanceMetrics:
    """Test overall performance metrics for the monitoring suite."""

    @pytest.mark.usefixtures("light_heap")
    def test_combined_overhead_threshold(self, quick_action: Any) -> None:
        """Test what all tools together add to an action."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False)
        collector = MetricsCollector()

        def monitored() -> None:
            with profiler.profile_action("sample") as profile:
                trace = tracer.start_trace(profile.action_id, "action")
                quick_action.execute(iterations=10)
                tracer.complete_trace(trace.event_id)
            report_action(collector, profile)

        bare = measure(lambda: quick_action.execute(iterations=10))
        memory.start()
        with_tools = measure(monitored)
        memory.stop()

        # Measured: 0.12 ms
        for with_all, without in zip(with_tools, bare, strict=True):
            assert with_all - without < MAX_COST
        assert profiler.get_summary()["total_actions"] == 100
        assert tracer.analyze_flow().completed_events == 100
        assert collector.collect_action_metrics().total_actions == 100
