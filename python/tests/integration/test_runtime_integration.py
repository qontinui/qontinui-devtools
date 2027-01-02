"""Integration tests of the runtime tools: each test lets several tools work on the
same action and compares what they report.
"""

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from qontinui_devtools.runtime import (
    DashboardServer,
    EventTracer,
    MemoryProfiler,
    MetricsCollector,
    calculate_phase_metrics,
    load_traces,
    save_traces,
)

from .helpers import (
    Viewer,
    operations,
    profiler_in_session,
    report_action,
    running,
    sleep_seconds,
    trace_operation,
    view,
    wait_until,
)

pytestmark = pytest.mark.integration


class TestProfilerEventTracerIntegration:
    """Test integration between ActionProfiler and EventTracer."""

    def test_profiler_and_tracer_together(self, sample_action_instance: Any) -> None:
        """Test that the stages of a trace become the phases of the profile."""
        profiler = profiler_in_session()
        tracer = EventTracer()

        with profiler.profile_action("sample", "run") as profile:
            tracer.start_trace("run", "action")
            for number in range(5):
                result = sample_action_instance._process_iteration(number)
                tracer.checkpoint("run", f"{number}:{result['type']}")
            trace = tracer.complete_trace("run")
            for stage, latencies in trace.get_stage_latencies().items():
                profile.phases[stage] = sum(latencies)

        names = [f"{i}:{kind}" for i, kind in enumerate(operations(5))]
        assert [cp.name for cp in trace.checkpoints] == ["trace_start", *names]

        session = profiler.end_session()
        phases = calculate_phase_metrics(session.profiles)
        assert list(phases) == [
            f"{before} -> {after}"
            for before, after in zip(["trace_start", *names], names, strict=False)
        ]
        traced = trace.checkpoints[-1].timestamp - trace.checkpoints[0].timestamp
        assert sum(p["total"] for p in phases.values()) == pytest.approx(traced)
        assert session.profiles[0].success
        assert session.profiles[0].duration >= 0.005 + 0.008 + 0.003 + 0.005 + 0.008
        assert tracer.analyze_flow().completed_events == 1

    def test_profiler_captures_tracer_overhead(self) -> None:
        """Test that the profiler measures what tracing costs."""
        profiler = profiler_in_session()
        tracer = EventTracer()

        outside = time.process_time()
        with profiler.profile_action("trace", "2000 events") as profile:
            inside = time.process_time()
            for number in range(2000):
                tracer.start_trace(str(number), "event")
                tracer.checkpoint(str(number), "handled")
                tracer.complete_trace(str(number))
            tracing = time.process_time() - inside
        outside = time.process_time() - outside

        assert tracer.analyze_flow().completed_events == 2000
        assert 0 < tracing <= profile.cpu_time <= outside
        # Measured: about 0.01 ms per event
        assert profile.cpu_time / 2000 < 0.001

    def test_event_tracer_during_profiled_error(
        self, sample_action_instance: Any
    ) -> None:
        """Test that both tools record an action that fails."""
        profiler = profiler_in_session()
        tracer = EventTracer()

        with pytest.raises(RuntimeError, match="Simulated action error"):
            with profiler.profile_action("sample", "failing"):
                tracer.start_trace("failing", "action", {"action": "error_test"})
                try:
                    sample_action_instance.execute_with_error()
                except RuntimeError as e:
                    tracer.checkpoint("failing", "error", {"message": str(e)})
                    raise
                tracer.complete_trace("failing")

        profile = profiler.end_session().profiles[0]
        assert not profile.success
        trace = tracer.get_trace("failing")
        assert trace is not None
        assert [cp.name for cp in trace.checkpoints] == ["trace_start", "error"]
        assert trace.checkpoints[0].metadata == {"action": "error_test"}
        assert trace.checkpoints[1].metadata == {"message": profile.error}
        flow = tracer.analyze_flow()
        assert (flow.completed_events, flow.lost_events) == (0, 1)


@pytest.mark.usefixtures("light_heap")
class TestMemoryProfilerIntegration:
    """Test integration of MemoryProfiler with other tools.

    The memory intensive action allocates 64 MB. Half of it is the limit, because the
    process may return or take other memory meanwhile.
    """

    def test_memory_profiler_with_action_profiler(
        self, memory_intensive_action: Any
    ) -> None:
        """Test that both profilers see the memory of an action, and its release."""
        profiler = profiler_in_session()
        memory = MemoryProfiler(enable_tracemalloc=False)
        memory.start()
        baseline = memory.baseline
        assert baseline is not None

        with profiler.profile_action("allocate") as allocate:
            count = memory_intensive_action.execute()
        full = memory.take_snapshot()
        with profiler.profile_action("release") as release:
            memory_intensive_action.cleanup()
        empty = memory.take_snapshot()
        memory.stop()

        assert allocate.memory_delta > 32 * 1024 * 1024
        assert release.memory_delta < -32 * 1024 * 1024
        allocated = memory.compare_snapshots(baseline, full)
        assert allocated["memory_diff_mb"] > 32
        assert allocated["type_diffs"]["int"] == pytest.approx(count, rel=0.01)
        released = memory.compare_snapshots(full, empty)
        assert released["memory_diff_mb"] < -32
        assert released["type_diffs"]["int"] == pytest.approx(-count, rel=0.01)
        usage = memory.get_memory_usage()
        assert usage["peak_mb"] == full.total_mb
        assert usage["current_mb"] == empty.total_mb

    def test_memory_profiler_with_event_tracer(
        self, memory_intensive_action: Any, temp_test_dir: Path
    ) -> None:
        """Test that events carry the memory usage into the trace file."""
        memory = MemoryProfiler(enable_tracemalloc=False)
        tracer = EventTracer()
        memory.start()

        tracer.start_trace("allocation", "memory", memory.get_memory_usage())
        memory_intensive_action.execute()
        memory.take_snapshot()
        tracer.checkpoint("allocation", "allocated", memory.get_memory_usage())
        tracer.complete_trace("allocation")
        memory.stop()

        path = str(temp_test_dir / "events.json")
        save_traces(tracer.get_all_traces(), path)
        before, after = (cp.metadata for cp in load_traces(path)[0].checkpoints)
        assert (before["snapshots"], after["snapshots"]) == (1, 2)
        assert after["current_mb"] > before["current_mb"] + 32
        assert after["current_mb"] == memory.snapshots[1].total_mb


class TestDashboardIntegration:
    """Test what a viewer of the dashboard sees of the other tools."""

    @pytest.mark.usefixtures("light_heap")
    def test_dashboard_with_all_tools(
        self, sample_action_instance: Any, memory_intensive_action: Any
    ) -> None:
        """Test that the dashboard shows the figures of all monitoring tools."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False)
        collector = MetricsCollector(sample_interval=0.01)
        memory.start()

        with running(DashboardServer("127.0.0.1", 0, collector)) as url:
            for number in range(5):
                with profiler.profile_action("sample") as profile:
                    trace_operation(
                        tracer, str(number), sample_action_instance, number
                    )
                report_action(collector, profile)
            for trace in tracer.get_all_traces():
                collector.record_event(trace.total_latency, trace.completed)
            memory_intensive_action.execute()
            shown = view(url)
        memory.stop()

        session = profiler.end_session()
        assert shown["actions"]["total_actions"] == 5
        assert shown["actions"]["success_rate"] == 100
        assert shown["actions"]["avg_duration"] == pytest.approx(
            session.summary["avg_duration"]
        )
        assert shown["events"]["events_processed"] == 5
        assert shown["events"]["avg_processing_time"] == pytest.approx(
            tracer.analyze_flow().avg_latency
        )
        assert memory.baseline is not None
        assert shown["system"]["memory_mb"] > memory.baseline.rss_mb + 32

    def test_dashboard_live_updates(self, sample_action_instance: Any) -> None:
        """Test that an open dashboard shows each action soon after it ends."""
        profiler = profiler_in_session()
        collector = MetricsCollector(sample_interval=0.01)

        with (
            running(DashboardServer("127.0.0.1", 0, collector)) as url,
            Viewer(url) as viewer,
        ):
            assert viewer.receive()["actions"]["total_actions"] == 0
            for number in range(3):
                collector.set_current_action(f"step {number}")
                with profiler.profile_action("sample") as profile:
                    sample_action_instance._process_iteration(number)
                report_action(collector, profile)
                # The viewer asks for nothing. The server sends the news by itself.
                shown = viewer.receive_until(
                    lambda metrics, done=number + 1: (  # type: ignore[misc]
                        metrics["actions"]["total_actions"] >= done
                    )
                )
                assert shown["actions"]["total_actions"] == number + 1
                assert shown["actions"]["current_action"] == f"step {number}"


@pytest.mark.usefixtures("light_heap")
class TestAllToolsConcurrently:
    """Test all runtime tools running at the same time."""

    def test_all_tools_no_interference(self, sample_action_instance: Any) -> None:
        """Test that each tool records all, and only, its own data."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
        collector = MetricsCollector(sample_interval=0.01)

        memory.start()
        with running(DashboardServer("127.0.0.1", 0, collector)) as url:
            for number in range(10):
                with profiler.profile_action("sample") as profile:
                    tracer.start_trace(str(number), "iteration")
                    sample_action_instance.execute(iterations=3)
                    tracer.complete_trace(str(number))
                report_action(collector, profile)
            shown = view(url)
            wait_until(lambda: len(memory.snapshots) >= 4, "background snapshots")
        memory.stop()
        last = memory.take_snapshot()

        assert sample_action_instance.counter == 30
        session = profiler.end_session()
        assert session.summary["successful_actions"] == 10
        assert session.summary["min_duration"] >= sleep_seconds(3)
        flow = tracer.analyze_flow()
        assert (flow.total_events, flow.completed_events) == (10, 10)
        assert shown["actions"]["total_actions"] == 10
        assert memory.sampling_errors == []
        # The memory profiler sees what the other two hold
        assert last.objects_by_type["ActionProfile"] == 10
        assert last.objects_by_type["EventTrace"] == 10
        # And each snapshot itself
        assert last.objects_by_type["MemorySnapshot"] == len(memory.snapshots) - 1

    def test_all_tools_with_async_execution(self, sample_action_instance: Any) -> None:
        """Test that all tools record an action that runs in an event loop."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)

        async def monitored() -> Any:
            with profiler.profile_action("async", "run"):
                tracer.start_trace("run", "async")
                result = await sample_action_instance.execute_async(iterations=5)
                tracer.checkpoint("run", "executed", {"results": result["results"]})
                tracer.complete_trace("run")
                return result

        memory.start()
        result = asyncio.run(monitored())
        wait_until(lambda: len(memory.snapshots) >= 3, "background snapshots")
        memory.stop()

        assert [r["iteration"] for r in result["results"]] == [0, 1, 2, 3, 4]
        profile = profiler.end_session().profiles[0]
        assert profile.success
        # asyncio may wake up earlier than asked, by the resolution of its clock
        assert profile.duration > 0.9 * 5 * (0.005 + 0.01)
        trace = tracer.get_trace("run")
        assert trace is not None and trace.completed
        assert trace.checkpoints[1].metadata == {"results": result["results"]}
        assert memory.sampling_errors == []

    def test_all_tools_error_handling(self, sample_action_instance: Any) -> None:
        """Test that all tools report a failed action and work on after it."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False)
        collector = MetricsCollector(sample_interval=0.01)

        def perform(event_id: str, action: Any) -> None:
            try:
                with profiler.profile_action("sample", event_id) as profile:
                    tracer.start_trace(event_id, "action")
                    action()
                    tracer.complete_trace(event_id)
            finally:
                report_action(collector, profile)
                memory.take_snapshot()

        memory.start()
        with running(DashboardServer("127.0.0.1", 0, collector)) as url:
            with pytest.raises(RuntimeError, match="Simulated action error"):
                perform("failing", sample_action_instance.execute_with_error)
            perform("working", lambda: sample_action_instance.execute(2))
            shown = view(url)
        memory.stop()

        failing, working = profiler.end_session().profiles
        assert (failing.success, failing.error) == (False, "Simulated action error")
        assert (working.success, working.error) == (True, None)
        assert failing.memory_after > 0
        assert failing.peak_memory >= failing.memory_after
        assert [t.event_id for t in tracer.get_all_traces() if t.completed] == [
            "working"
        ]
        assert shown["actions"]["error_count"] == 1
        assert shown["actions"]["success_rate"] == 50
        assert len(memory.snapshots) == 3

    def test_tools_export_integration(
        self, sample_action_instance: Any, temp_test_dir: Path
    ) -> None:
        """Test that the JSON files of all tools describe the same run."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False)

        memory.start()
        for number in range(3):
            with profiler.profile_action("sample", f"run_{number}"):
                trace_operation(
                    tracer, f"run_{number}", sample_action_instance, number
                )
        memory.take_snapshot()
        memory.stop()

        files = {
            name: temp_test_dir / f"{name}.json"
            for name in ("profile", "events", "timeline", "memory")
        }
        profiler.export_to_json(str(files["profile"]))
        save_traces(tracer.get_all_traces(), str(files["events"]))
        tracer.export_trace_timeline(str(files["timeline"]))
        memory.export(str(files["memory"]))
        profile, events, timeline, usage = (
            json.loads(file.read_text()) for file in files.values()
        )

        runs = ["run_0", "run_1", "run_2"]
        assert [p["action_id"] for p in profile["profiles"]] == runs
        assert profile["summary"]["total_actions"] == 3
        assert [e["event_id"] for e in events["events"]] == runs
        assert load_traces(str(files["events"])) == tracer.get_all_traces()
        stages = [e for e in timeline["traceEvents"] if e["ph"] == "X"]
        latencies = [
            int(latency * 1_000_000)
            for trace in tracer.get_all_traces()
            for stage_latencies in trace.get_stage_latencies().values()
            for latency in stage_latencies
        ]
        assert [stage["dur"] for stage in stages] == latencies
        assert len(latencies) == 3
        assert [s["total_mb"] for s in usage["snapshots"]] == [
            snapshot.total_mb for snapshot in memory.snapshots
        ]
        assert usage["snapshots"][1]["objects_by_type"]["EventTrace"] == 3
        assert usage["summary"]["snapshots"] == 2
