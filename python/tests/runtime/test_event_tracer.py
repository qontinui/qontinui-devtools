"""Tests for event tracer functionality."""

import json
import statistics
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from qontinui_devtools.runtime import (
    EventTrace,
    EventTracer,
    analyze_latencies,
    compare_traces,
    detect_anomalies,
    export_chrome_trace,
    find_bottleneck,
    generate_latency_report,
)


def make_trace(event_id: str, names: str, factor: float = 1) -> EventTrace:
    """Make a completed trace whose stages take 1, 2, 3, ... seconds times the factor."""
    trace = EventTrace(event_id=event_id, event_type="click", created_at=0.0)
    for number, name in enumerate(names):
        trace.add_checkpoint(name, timestamp=factor * number * (number + 1) / 2)
    trace.completed = True
    return trace


class TestEventTrace:
    """Tests for EventTrace class."""

    def test_create_trace(self) -> None:
        """Test creating an event trace."""
        trace = EventTrace(
            event_id="evt_001", event_type="click", created_at=time.time()
        )

        assert trace.event_id == "evt_001"
        assert trace.event_type == "click"
        assert not trace.completed
        assert trace.total_latency == 0.0
        assert len(trace.checkpoints) == 0

    def test_add_checkpoint(self) -> None:
        """Test adding checkpoints to a trace."""
        trace = EventTrace(
            event_id="evt_001", event_type="click", created_at=time.time()
        )

        # Add checkpoints
        trace.add_checkpoint("frontend_emit")
        time.sleep(0.01)
        trace.add_checkpoint("tauri_receive")
        time.sleep(0.01)
        trace.add_checkpoint("python_receive")

        assert len(trace.checkpoints) == 3
        assert trace.checkpoints[0].name == "frontend_emit"
        assert trace.checkpoints[1].name == "tauri_receive"
        assert trace.checkpoints[2].name == "python_receive"
        assert trace.total_latency >= 0.02

    def test_add_checkpoint_with_metadata(self) -> None:
        """Test adding checkpoints with metadata."""
        trace = EventTrace(
            event_id="evt_001", event_type="click", created_at=time.time()
        )

        metadata = {"button": "submit", "x": 100, "y": 200}
        trace.add_checkpoint("frontend_emit", metadata=metadata)

        assert trace.checkpoints[0].metadata == metadata

    def test_get_latency(self) -> None:
        """Test calculating latency between checkpoints."""
        trace = EventTrace(
            event_id="evt_001", event_type="click", created_at=time.time()
        )

        trace.add_checkpoint("frontend_emit")
        time.sleep(0.01)
        trace.add_checkpoint("tauri_receive")
        time.sleep(0.02)
        trace.add_checkpoint("python_receive")

        # Get latency between checkpoints
        latency = trace.get_latency("frontend_emit", "python_receive")
        assert latency >= 0.03

        latency = trace.get_latency("tauri_receive", "python_receive")
        assert latency >= 0.02

    def test_get_latency_invalid_checkpoint(self) -> None:
        """Test error handling for invalid checkpoints."""
        trace = EventTrace(
            event_id="evt_001", event_type="click", created_at=time.time()
        )

        trace.add_checkpoint("frontend_emit")
        trace.add_checkpoint("tauri_receive")

        with pytest.raises(ValueError, match="Checkpoint not found"):
            trace.get_latency("frontend_emit", "nonexistent")

        with pytest.raises(ValueError, match="Checkpoint not found"):
            trace.get_latency("nonexistent", "tauri_receive")

    def test_get_latency_invalid_order(self) -> None:
        """Test error handling for invalid checkpoint order."""
        trace = EventTrace(
            event_id="evt_001", event_type="click", created_at=time.time()
        )

        trace.add_checkpoint("frontend_emit")
        trace.add_checkpoint("tauri_receive")

        with pytest.raises(ValueError, match="must come after"):
            trace.get_latency("tauri_receive", "frontend_emit")

    def test_get_stage_latencies(self) -> None:
        """Test getting all stage latencies."""
        trace = EventTrace(
            event_id="evt_001", event_type="click", created_at=time.time()
        )

        trace.add_checkpoint("frontend_emit")
        time.sleep(0.01)
        trace.add_checkpoint("tauri_receive")
        time.sleep(0.02)
        trace.add_checkpoint("python_receive")

        latencies = trace.get_stage_latencies()

        assert "frontend_emit -> tauri_receive" in latencies
        assert "tauri_receive -> python_receive" in latencies
        assert latencies["frontend_emit -> tauri_receive"][0] >= 0.01
        assert latencies["tauri_receive -> python_receive"][0] >= 0.02

    def test_latency_of_checkpoints_that_occur_twice(self) -> None:
        trace = make_trace("evt", "abacab")
        assert trace.get_latency("a", "b") == 1
        assert trace.get_latency("b", "a") == 2
        assert trace.get_latency("a", "a") == 3
        assert trace.get_latency("c", "b") == 9
        with pytest.raises(ValueError, match="must come after"):
            trace.get_latency("c", "c")

    def test_stage_latencies_of_a_stage_that_occurs_twice(self) -> None:
        trace = make_trace("evt", "abacab")
        assert trace.get_stage_latencies() == {
            "a -> b": [1, 5],
            "b -> a": [2],
            "a -> c": [3],
            "c -> a": [4],
        }


class TestEventTracer:
    """Tests for EventTracer class."""

    def test_create_tracer(self) -> None:
        """Test creating an event tracer."""
        tracer = EventTracer()

        stats = tracer.get_statistics()
        assert stats["total_traces"] == 0
        assert stats["max_traces"] == 10000
        assert stats["enable_metadata"] is True

    def test_start_trace(self) -> None:
        """Test starting a trace."""
        tracer = EventTracer()

        trace = tracer.start_trace("evt_001", "click")

        assert trace.event_id == "evt_001"
        assert trace.event_type == "click"
        assert not trace.completed

        retrieved = tracer.get_trace("evt_001")
        assert retrieved is not None
        assert retrieved.event_id == "evt_001"

    def test_start_trace_with_metadata(self) -> None:
        """Test starting a trace with metadata."""
        tracer = EventTracer()

        metadata = {"source": "button", "user_id": "123"}
        trace = tracer.start_trace("evt_001", "click", metadata=metadata)

        # Should have trace_start checkpoint with metadata
        assert len(trace.checkpoints) == 1
        assert trace.checkpoints[0].name == "trace_start"
        assert trace.checkpoints[0].metadata == metadata

    def test_checkpoint(self) -> None:
        """Test recording checkpoints."""
        tracer = EventTracer()

        tracer.start_trace("evt_001", "click")
        tracer.checkpoint("evt_001", "frontend_emit")
        time.sleep(0.01)
        tracer.checkpoint("evt_001", "tauri_receive")

        trace = tracer.get_trace("evt_001")
        assert trace is not None
        assert len(trace.checkpoints) >= 2  # May include trace_start

        # Find our checkpoints
        checkpoint_names = [cp.name for cp in trace.checkpoints]
        assert "frontend_emit" in checkpoint_names
        assert "tauri_receive" in checkpoint_names

    def test_checkpoint_auto_create(self) -> None:
        """Test auto-creating trace on checkpoint."""
        tracer = EventTracer()

        # Checkpoint without starting trace
        tracer.checkpoint("evt_001", "frontend_emit")

        trace = tracer.get_trace("evt_001")
        assert trace is not None
        assert trace.event_type == "unknown"

    def test_complete_trace(self) -> None:
        """Test completing a trace."""
        tracer = EventTracer()

        tracer.start_trace("evt_001", "click")
        tracer.checkpoint("evt_001", "frontend_emit")
        time.sleep(0.01)
        tracer.checkpoint("evt_001", "executor_complete")

        completed = tracer.complete_trace("evt_001")

        assert completed.completed
        assert completed.total_latency >= 0.01

    def test_complete_trace_not_found(self) -> None:
        """Test error handling for completing non-existent trace."""
        tracer = EventTracer()

        with pytest.raises(KeyError, match="Trace not found"):
            tracer.complete_trace("nonexistent")

    def test_concurrent_tracing(self) -> None:
        """Test thread-safe concurrent tracing."""
        tracer = EventTracer()
        errors = []

        def trace_event(event_id: str) -> None:
            try:
                tracer.start_trace(event_id, "click")
                tracer.checkpoint(event_id, "frontend_emit")
                time.sleep(0.001)
                tracer.checkpoint(event_id, "tauri_receive")
                time.sleep(0.001)
                tracer.checkpoint(event_id, "python_receive")
                tracer.complete_trace(event_id)
            except Exception as e:
                errors.append(e)

        # Start multiple threads
        threads: list[Any] = []
        for i in range(10):
            thread = threading.Thread(target=trace_event, args=(f"evt_{i}",))
            threads.append(thread)
            thread.start()

        # Wait for all threads
        for thread in threads:
            thread.join()

        # Check no errors
        assert len(errors) == 0

        # Check all traces created
        assert len(tracer.get_all_traces()) == 10

        # Check all completed
        for i in range(10):
            trace = tracer.get_trace(f"evt_{i}")
            assert trace is not None
            assert trace.completed

    def test_max_traces_eviction(self) -> None:
        """Test eviction of oldest traces when max is reached."""
        tracer = EventTracer(max_traces=5)

        # Create 10 traces
        for i in range(10):
            tracer.start_trace(f"evt_{i}", "click")
            time.sleep(0.001)  # Ensure different timestamps

        # Should only keep 5 most recent
        stats = tracer.get_statistics()
        assert stats["total_traces"] == 5

        # Oldest traces should be evicted
        assert tracer.get_trace("evt_0") is None
        assert tracer.get_trace("evt_1") is None
        assert tracer.get_trace("evt_5") is not None
        assert tracer.get_trace("evt_9") is not None

    def test_analyze_flow(self) -> None:
        """Test flow analysis."""
        tracer = EventTracer()

        # Create some traces
        for i in range(5):
            tracer.start_trace(f"evt_{i}", "click")
            tracer.checkpoint(f"evt_{i}", "frontend_emit")
            time.sleep(0.01)
            tracer.checkpoint(f"evt_{i}", "tauri_receive")
            time.sleep(0.02)
            tracer.checkpoint(f"evt_{i}", "python_receive")
            tracer.complete_trace(f"evt_{i}")

        # Create one incomplete trace
        tracer.start_trace("evt_lost", "click")
        tracer.checkpoint("evt_lost", "frontend_emit")

        flow = tracer.analyze_flow()

        assert flow.total_events == 6
        assert flow.completed_events == 5
        assert flow.lost_events == 1
        assert flow.avg_latency >= 0.03
        assert flow.bottleneck_stage != "N/A"

    def test_checkpoint_auto_create_respects_max_traces(self) -> None:
        """Test that an auto-created trace evicts the oldest one like any other."""
        tracer = EventTracer(max_traces=2)
        for i in range(3):
            tracer.checkpoint(f"evt_{i}", "frontend_emit")

        assert [t.event_id for t in tracer.get_all_traces()] == ["evt_1", "evt_2"]

    def test_latency_of_unfinished_events_is_ignored(self) -> None:
        """Test that only completed events enter the latency figures."""
        tracer = EventTracer(enable_metadata=False)
        for event_id, latency in (("evt_done", 1.0), ("evt_lost", 9.0)):
            trace = tracer.start_trace(event_id, "click")
            trace.add_checkpoint("emit", timestamp=100.0)
            trace.add_checkpoint("receive", timestamp=100.0 + latency)
        trace = tracer.get_trace("evt_done")
        assert trace is not None
        trace.completed = True

        flow = tracer.analyze_flow()

        assert flow.lost_events == 1
        assert flow.avg_latency == flow.p95_latency == flow.p99_latency == 1.0

    def test_find_lost_events(self) -> None:
        """Test finding lost events."""
        tracer = EventTracer()

        # Create completed trace
        tracer.start_trace("evt_complete", "click")
        tracer.checkpoint("evt_complete", "frontend_emit")
        tracer.complete_trace("evt_complete")

        # Create lost trace
        tracer.start_trace("evt_lost", "click")
        tracer.checkpoint("evt_lost", "frontend_emit")

        # Wait for timeout
        time.sleep(0.1)

        lost = tracer.find_lost_events(timeout=0.05)

        assert len(lost) == 1
        assert lost[0].event_id == "evt_lost"
        assert not lost[0].completed

    def test_clear(self) -> None:
        """Test clearing all traces."""
        tracer = EventTracer()

        tracer.start_trace("evt_001", "click")
        tracer.start_trace("evt_002", "click")

        assert len(tracer.get_all_traces()) == 2

        tracer.clear()

        assert len(tracer.get_all_traces()) == 0

    def test_export_trace_timeline(self, tmp_path: Path) -> None:
        """Test exporting trace timeline."""
        tracer = EventTracer()

        # Create some traces
        for i in range(3):
            tracer.start_trace(f"evt_{i}", "click")
            tracer.checkpoint(f"evt_{i}", "frontend_emit")
            time.sleep(0.01)
            tracer.checkpoint(f"evt_{i}", "tauri_receive")
            tracer.complete_trace(f"evt_{i}")

        output_path = tmp_path / "timeline.json"
        tracer.export_trace_timeline(str(output_path))

        assert output_path.exists()

        # Verify it's valid JSON
        with open(output_path) as f:
            data = json.load(f)
            assert "traceEvents" in data
            assert len(data["traceEvents"]) > 0


class TestLatencyAnalyzer:
    """Tests for latency analysis functions."""

    def test_analyze_latencies(self) -> None:
        """Test latency analysis."""
        tracer = EventTracer()

        # Create traces with consistent pattern
        for i in range(10):
            tracer.start_trace(f"evt_{i}", "click")
            tracer.checkpoint(f"evt_{i}", "frontend_emit")
            time.sleep(0.01)
            tracer.checkpoint(f"evt_{i}", "tauri_receive")
            time.sleep(0.02)
            tracer.checkpoint(f"evt_{i}", "python_receive")
            tracer.complete_trace(f"evt_{i}")

        traces = tracer.get_all_traces()
        latencies = analyze_latencies(traces)

        # Remove trace_start if present
        latencies = {k: v for k, v in latencies.items() if "trace_start" not in k}

        assert len(latencies) >= 2

        # Check statistics structure
        for _stage, stats in latencies.items():
            assert "mean" in stats
            assert "p50" in stats
            assert "p95" in stats
            assert "p99" in stats
            assert "min" in stats
            assert "max" in stats
            assert "count" in stats
            assert stats["count"] == 10

    def test_find_bottleneck(self) -> None:
        """Test bottleneck detection."""
        tracer = EventTracer(enable_metadata=False)

        # Create traces with slow stage
        for i in range(5):
            trace = tracer.start_trace(f"evt_{i}", "click")
            start = trace.created_at
            trace.add_checkpoint("frontend_emit", timestamp=start)
            trace.add_checkpoint("tauri_receive", timestamp=start + 0.001)
            # Slow stage
            trace.add_checkpoint("python_receive", timestamp=start + 0.051)
            trace.add_checkpoint("executor_complete", timestamp=start + 0.052)
            tracer.complete_trace(f"evt_{i}")

        traces = tracer.get_all_traces()
        bottleneck = find_bottleneck(traces)

        assert "tauri_receive -> python_receive" in bottleneck

    def test_every_latency_of_a_repeated_stage_counts(self) -> None:
        trace = make_trace("evt", "abacab")
        flow = EventTracer.from_traces([trace]).analyze_flow()
        assert flow.stage_latencies["a -> b"] == 3
        assert flow.bottleneck_stage == "c -> a"

        stage = analyze_latencies([trace])["a -> b"]
        assert (stage["count"], stage["min"], stage["max"]) == (2, 1, 5)

        half = make_trace("half", "abacab", factor=0.5)
        assert compare_traces(trace, half)["a -> b"] == {
            "trace1": 6,
            "trace2": 3,
            "diff": -3,
            "diff_pct": -50,
        }

    def test_slow_pass_through_a_repeated_stage_is_an_anomaly(self) -> None:
        # a -> b takes 1 s and 4 s, and 1 s in each of the others
        slow = make_trace("slow", "ab")
        for name, timestamp in (("a", 1.0), ("b", 5.0), ("a", 5.0), ("b", 6.0)):
            slow.add_checkpoint(name, timestamp=timestamp)
        traces = [slow, *(make_trace(f"evt_{i}", "ab") for i in range(5))]
        assert [(a[0], a[2]) for a in detect_anomalies(traces)] == [("slow", "a -> b")]
        assert "Latency: 4000.00ms (2.9x average)" in generate_latency_report(traces)

    def test_detect_anomalies(self) -> None:
        """Test anomaly detection."""
        tracer = EventTracer(enable_metadata=False)

        # Create normal traces
        for i in range(5):
            trace = tracer.start_trace(f"evt_{i}", "click")
            trace.add_checkpoint("frontend_emit", timestamp=trace.created_at)
            trace.add_checkpoint("tauri_receive", timestamp=trace.created_at + 0.01)
            tracer.complete_trace(f"evt_{i}")

        # Create anomalous trace
        trace = tracer.start_trace("evt_slow", "click")
        trace.add_checkpoint("frontend_emit", timestamp=trace.created_at)
        # 10x slower
        trace.add_checkpoint("tauri_receive", timestamp=trace.created_at + 0.1)
        tracer.complete_trace("evt_slow")

        traces = tracer.get_all_traces()
        anomalies = detect_anomalies(traces, threshold=2.0)

        # Should detect the slow trace
        assert [(event_id, stage) for event_id, _, stage in anomalies] == [
            ("evt_slow", "frontend_emit -> tauri_receive")
        ]


class TestChromeTraceExport:
    """Tests for Chrome trace export."""

    def test_export_chrome_trace(self, tmp_path: Path) -> None:
        """Test exporting to Chrome trace format."""
        tracer = EventTracer()

        # Create some traces
        for i in range(3):
            tracer.start_trace(f"evt_{i}", "click")
            tracer.checkpoint(f"evt_{i}", "frontend_emit")
            time.sleep(0.01)
            tracer.checkpoint(f"evt_{i}", "tauri_receive")
            time.sleep(0.01)
            tracer.checkpoint(f"evt_{i}", "python_receive")
            tracer.complete_trace(f"evt_{i}")

        output_path = tmp_path / "chrome_trace.json"
        export_chrome_trace(tracer.get_all_traces(), str(output_path))

        assert output_path.exists()

        # Verify format
        with open(output_path) as f:
            data = json.load(f)
            assert "traceEvents" in data
            assert "displayTimeUnit" in data
            assert len(data["traceEvents"]) > 0

            # Check event structure
            event = data["traceEvents"][0]
            assert "name" in event
            assert "ph" in event  # Phase
            assert "ts" in event  # Timestamp
            assert "pid" in event
            assert "tid" in event


# A trace with two checkpoints took 10 to 12 us of CPU time, and 21 to 26 us under
# coverage (medians on Python 3.12).
MAX_TRACE_CPU_SECONDS = 250e-6
# CPU time leaves out sleeping and waiting for a lock. Elapsed time includes them, but
# also the time other processes take, so this applies to the fastest batch only.
MAX_TRACE_SECONDS = 2.5e-3


class TestPerformance:
    """Performance tests for event tracer."""

    def test_tracer_overhead(self) -> None:
        """Test that tracer has minimal overhead."""
        tracer = EventTracer()
        costs: list[float] = []
        durations: list[float] = []

        for batch in range(50):
            start = time.perf_counter()
            cpu_start = time.thread_time()
            for i in range(20):
                event_id = f"evt_{batch}_{i}"
                tracer.start_trace(event_id, "test")
                tracer.checkpoint(event_id, "checkpoint1")
                tracer.checkpoint(event_id, "checkpoint2")
                tracer.complete_trace(event_id)
            costs.append((time.thread_time() - cpu_start) / 20)
            durations.append((time.perf_counter() - start) / 20)

        assert statistics.median(costs) < MAX_TRACE_CPU_SECONDS
        assert min(durations) < MAX_TRACE_SECONDS

    def test_concurrent_performance(self) -> None:
        """Test that threads do not make tracing more expensive."""
        num_threads = 10
        traces_per_thread = 20
        costs: list[float] = []
        durations: list[float] = []

        def worker(tracer: EventTracer, number: int) -> None:
            for i in range(traces_per_thread):
                event_id = f"evt_{number}_{i}"
                tracer.start_trace(event_id, "test")
                tracer.checkpoint(event_id, "checkpoint1")
                tracer.checkpoint(event_id, "checkpoint2")
                tracer.complete_trace(event_id)

        # Several rounds, because a single one can cost 30 times the median
        for _ in range(11):
            tracer = EventTracer()
            threads = [
                threading.Thread(target=worker, args=(tracer, number))
                for number in range(num_threads)
            ]
            start = time.perf_counter()
            cpu_start = time.process_time()
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            cpu_time = time.process_time() - cpu_start
            costs.append(cpu_time / (num_threads * traces_per_thread))
            # Per trace of one thread: the threads can sleep at the same time
            durations.append((time.perf_counter() - start) / traces_per_thread)

            assert len(tracer.get_all_traces()) == num_threads * traces_per_thread

        assert statistics.median(costs) < MAX_TRACE_CPU_SECONDS
        assert min(durations) < MAX_TRACE_SECONDS
