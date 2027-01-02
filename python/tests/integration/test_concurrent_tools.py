"""Tests of the runtime tools used from several threads, or several coroutines.

Where a test needs actions that overlap, a barrier makes them, and not a sleep.
"""

import asyncio
import sys
import threading
from collections.abc import Iterator
from contextlib import ExitStack
from typing import Any

import pytest
from qontinui_devtools.runtime import (
    ActionProfiler,
    DashboardServer,
    EventTracer,
    MemoryProfiler,
    MetricsCollector,
)

from .helpers import (
    PATIENCE,
    Viewer,
    operations,
    profiler_in_session,
    report_action,
    run_together,
    running,
    trace_operation,
    view,
    wait_until,
)

pytestmark = [pytest.mark.integration, pytest.mark.concurrent]


@pytest.fixture
def frequent_switches() -> Iterator[None]:
    """Let threads take turns so often that they meet within a critical section."""
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(interval)


class TestConcurrentToolAccess:
    """Test one tool that several threads use."""

    def test_profiler_thread_safety(self, quick_action: Any) -> None:
        """Test that actions which overlap are all recorded, under different ids."""
        profiler = profiler_in_session()
        all_running = threading.Barrier(10)

        def profile(_thread: int) -> None:
            for number in range(20):
                with profiler.profile_action("sample"):
                    quick_action._process_iteration(number)
                    all_running.wait(PATIENCE)

        run_together(profile, 10)

        session = profiler.end_session()
        assert session.summary["successful_actions"] == 200
        assert {p.action_id for p in session.profiles} == {
            f"sample_{number}" for number in range(200)
        }

    @pytest.mark.usefixtures("frequent_switches")
    def test_event_tracer_thread_safety(self, quick_action: Any) -> None:
        """Test that no event of a thread is lost or mixed with another."""
        tracer = EventTracer(max_traces=1000)
        for number in range(1000):  # Each new event replaces one of these
            tracer.start_trace(f"old:{number}", "old")

        def trace(thread: int) -> int:
            for number in range(100):
                trace_operation(tracer, f"{thread}:{number}", quick_action, number)
            return threading.get_ident()

        threads = run_together(trace, 10)

        flow = tracer.analyze_flow()
        assert (flow.total_events, flow.completed_events) == (1000, 1000)
        kinds = operations(100)
        for thread, ident in enumerate(threads):
            for number, kind in enumerate(kinds):
                event = tracer.get_trace(f"{thread}:{number}")
                assert event is not None
                assert [(cp.name, cp.thread_id) for cp in event.checkpoints] == [
                    ("trace_start", ident),
                    (kind, ident),
                ]

    @pytest.mark.usefixtures("light_heap")
    def test_memory_profiler_thread_safety(self) -> None:
        """Test that threads, and the background, can take snapshots of busy tools."""
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
        memory.start()

        def take(thread: int) -> list[Any]:
            taken: list[Any] = []
            for number in range(10):
                tracer.start_trace(f"{thread}:{number}", "event")
                taken.append(memory.take_snapshot())
            return taken

        taken = run_together(take, 5)
        wait_until(lambda: len(memory.snapshots) > 51, "background snapshot")
        memory.stop()

        snapshots = memory.snapshots
        positions = [[snapshots.index(s) for s in of_thread] for of_thread in taken]
        assert len({p for of_thread in positions for p in of_thread}) == 50
        assert positions == [sorted(of_thread) for of_thread in positions]
        assert memory.sampling_errors == []
        # Each thread sees its own events at least, and the events of none are gone
        counts = [s.objects_by_type.get("EventTrace", 0) for s in snapshots]
        assert counts == sorted(counts)
        assert (counts[0], counts[-1]) == (0, 50)
        for of_thread in positions:
            assert all(counts[p] > n for n, p in enumerate(of_thread))

    def test_dashboard_concurrent_updates(self) -> None:
        """Test that all viewers see the updates of all threads."""
        collector = MetricsCollector(sample_interval=0.1)

        def update(thread: int) -> None:
            for number in range(20):
                collector.record_action(f"{thread}:{number}", 0.25, success=thread != 0)
                collector.record_event(0.5, success=thread != 0)

        with (
            running(DashboardServer("127.0.0.1", 0, collector)) as url,
            Viewer(url) as first,
            Viewer(url) as second,
        ):
            run_together(update, 5)
            shown = [
                viewer.receive_until(lambda m: m["actions"]["total_actions"] == 100)
                for viewer in (first, second)
            ]

        for metrics in shown:
            assert metrics["actions"]["error_count"] == 20
            assert metrics["actions"]["success_rate"] == 80
            assert metrics["actions"]["avg_duration"] == 0.25
            assert metrics["events"]["events_queued"] == 100
            assert metrics["events"]["events_processed"] == 80
            assert metrics["events"]["events_failed"] == 20
            assert metrics["events"]["avg_processing_time"] == 0.5


@pytest.mark.usefixtures("light_heap")
class TestConcurrentToolLifecycle:
    """Test tools that start and stop at the same time."""

    def test_concurrent_tool_initialization(self, quick_action: Any) -> None:
        """Test that tools started at once all record the action that follows."""
        profiler = ActionProfiler()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
        collector = MetricsCollector(sample_interval=0.01)
        server = DashboardServer("127.0.0.1", 0, collector)

        with ExitStack() as started:

            def start_memory() -> None:
                memory.start()
                started.callback(memory.stop)

            starts = [
                profiler.start_session,
                start_memory,
                lambda: started.enter_context(running(server)),
            ]
            session_id, _, url = run_together(lambda tool: starts[tool](), 3)

            with profiler.profile_action("sample") as profile:
                trace_operation(tracer, "first", quick_action, 0)
            report_action(collector, profile)
            wait_until(lambda: len(memory.snapshots) >= 2, "background snapshot")
            assert memory.is_running
            assert view(url)["actions"]["total_actions"] == 1
            assert collector.get_metrics_from_queue(timeout=PATIENCE) is not None

        session = profiler.end_session()
        assert session.session_id == session_id
        assert [p.action_type for p in session.profiles] == ["sample"]
        assert tracer.analyze_flow().completed_events == 1

    def test_concurrent_tool_shutdown(self, quick_action: Any) -> None:
        """Test that tools stopped at once all end their work and keep their data."""
        before = set(threading.enumerate())
        profiler = profiler_in_session()
        memory = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
        collector = MetricsCollector(sample_interval=0.01)
        server = DashboardServer("127.0.0.1", 0, collector)

        memory.start()
        with running(server):
            with profiler.profile_action("sample") as profile:
                quick_action.execute(iterations=3)
            report_action(collector, profile)
            wait_until(lambda: len(memory.snapshots) >= 2, "background snapshot")
            stops = [profiler.end_session, memory.stop, server.stop]
            session = run_together(lambda tool: stops[tool](), 3)[0]

        assert set(threading.enumerate()) <= before
        assert server._runner is not None and server._runner.addresses == []
        assert not memory.is_running
        assert session.profiles == [profile]
        assert collector.collect_action_metrics().total_actions == 1
        with pytest.raises(RuntimeError, match="No active session"):
            profiler.end_session()

    def test_rapid_start_stop_cycles(self) -> None:
        """Test that each cycle has its own data and leaves no thread behind."""
        before = set(threading.enumerate())

        def cycle(thread: int) -> list[list[str]]:
            profiler = ActionProfiler()
            memory = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.001)
            collector = MetricsCollector(sample_interval=0.001)
            recorded: list[list[str]] = []
            for number in range(10):
                profiler.start_session()
                memory.start()
                collector.start()
                with profiler.profile_action("cycle", f"{thread}:{number}"):
                    pass
                collector.stop()
                memory.stop()
                recorded.append([p.action_id for p in profiler.end_session().profiles])
            assert len(memory.snapshots) >= 10  # A baseline in each cycle
            assert memory.sampling_errors == []
            return recorded

        recorded = run_together(cycle, 5)

        assert recorded == [[[f"{t}:{n}"] for n in range(10)] for t in range(5)]
        assert set(threading.enumerate()) <= before


class TestConcurrentDataCollection:
    """Test several tools that several threads use together."""

    def test_concurrent_profiling_and_tracing(self, sample_action_instance: Any) -> None:
        """Test that profile and trace agree for each of several workers."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        all_running = threading.Barrier(8)

        def work(worker: int) -> int:
            name = f"worker_{worker}"
            with profiler.profile_action("worker", name):
                tracer.start_trace(name, "worker")
                all_running.wait(PATIENCE)
                for number in range(10):
                    result = sample_action_instance._process_iteration(number)
                    tracer.checkpoint(name, result["type"], {"number": number})
                tracer.complete_trace(name)
            return threading.get_ident()

        threads = run_together(work, 8)

        session = profiler.end_session()
        names = [f"worker_{worker}" for worker in range(8)]
        assert sorted(p.action_id for p in session.profiles) == names
        # All were running at one moment
        assert max(p.start_time for p in session.profiles) < min(
            p.end_time for p in session.profiles
        )
        assert session.summary["min_duration"] >= 4 * 0.005 + 3 * 0.008 + 3 * 0.003
        for name, thread in zip(names, threads, strict=True):
            trace = tracer.get_trace(name)
            assert trace is not None and trace.completed
            assert [cp.name for cp in trace.checkpoints[1:]] == operations(10)
            assert [cp.metadata["number"] for cp in trace.checkpoints[1:]] == [*range(10)]
            assert {cp.thread_id for cp in trace.checkpoints} == {thread}

    @pytest.mark.usefixtures("light_heap")
    def test_dashboard_with_concurrent_data_sources(self, concurrent_action: Any) -> None:
        """Test that the dashboard adds up what threads measure with all tools."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False)
        collector = MetricsCollector(sample_interval=0.1)

        def collect(source: int) -> None:
            for number in range(20):
                event_id = f"{source}:{number}"
                with profiler.profile_action("collection", event_id) as profile:
                    tracer.start_trace(event_id, "collection")
                    concurrent_action.execute_threaded(source, iterations=1)
                    latency = tracer.complete_trace(event_id).total_latency
                report_action(collector, profile)
                collector.record_event(latency)
            memory.take_snapshot()

        with running(DashboardServer("127.0.0.1", 0, collector)) as url:
            run_together(collect, 4)
            shown = view(url)

        assert concurrent_action.shared_counter == 80
        summary = profiler.end_session().summary
        assert shown["actions"]["total_actions"] == summary["total_actions"] == 80
        assert shown["actions"]["avg_duration"] == pytest.approx(summary["avg_duration"])
        assert shown["events"]["events_processed"] == 80
        assert shown["events"]["avg_processing_time"] == pytest.approx(
            tracer.analyze_flow().avg_latency
        )
        assert len(memory.snapshots) == 4
        assert memory.snapshots[-1].objects_by_type["ActionProfile"] == 80


class TestRaceConditions:
    """Test data that several threads change while others read it."""

    @pytest.mark.usefixtures("frequent_switches")
    def test_no_race_in_event_ordering(self) -> None:
        """Test that the checkpoints of one event stay in the order of time."""
        tracer = EventTracer()
        tracer.start_trace("shared", "event")

        def add(thread: int) -> None:
            for number in range(200):
                tracer.checkpoint("shared", f"{thread}", {"number": number})

        run_together(add, 5)

        event = tracer.complete_trace("shared")
        assert len(event.checkpoints) == 1 + 5 * 200
        for thread in range(5):
            numbers = [
                cp.metadata["number"] for cp in event.checkpoints if cp.name == str(thread)
            ]
            assert numbers == list(range(200))
        times = [cp.timestamp for cp in event.checkpoints]
        assert times == sorted(times)

    def test_no_race_in_profile_data(self, quick_action: Any) -> None:
        """Test that each summary read during the work is consistent."""
        profiler = profiler_in_session()

        def work(thread: int) -> list[dict[str, Any]]:
            read: list[dict[str, Any]] = []
            for number in range(50):
                try:
                    with profiler.profile_action("sample", f"{thread}:{number}"):
                        quick_action._process_iteration(number)
                        if number % 5 == 0:
                            raise RuntimeError("every fifth action fails")
                except RuntimeError:
                    read.append(profiler.to_dict())
            return read

        for read in run_together(work, 5):
            totals = [data["summary"]["total_actions"] for data in read]
            assert totals == sorted(totals)
            assert totals[0] >= 1
            for data in read:
                summary = data["summary"]
                results = [p["success"] for p in data["profiles"]]
                assert summary["total_actions"] == len(results)
                assert summary["successful_actions"] == results.count(True)
                assert summary["failed_actions"] == results.count(False)

        summary = profiler.end_session().summary
        assert (summary["successful_actions"], summary["failed_actions"]) == (200, 50)


class TestAsyncConcurrency:
    """Test tools used by coroutines that take turns in one thread."""

    def test_profiler_with_async_await(self, quick_action: Any) -> None:
        """Test that an action is profiled across its awaits, and fails alone."""
        profiler = profiler_in_session()

        async def work(worker: int, all_running: asyncio.Barrier) -> None:
            for number in range(10):
                with profiler.profile_action(f"worker_{worker}"):
                    quick_action._process_iteration(number)
                    await all_running.wait()
                    if worker == 0:
                        raise RuntimeError("the first worker fails")

        async def run() -> list[Any]:
            all_running = asyncio.Barrier(5)

            async def first() -> None:
                for _ in range(10):
                    with pytest.raises(RuntimeError, match="first worker"):
                        await work(0, all_running)

            workers = (work(worker, all_running) for worker in range(1, 5))
            return await asyncio.wait_for(asyncio.gather(first(), *workers), PATIENCE)

        asyncio.run(run())

        profiles = profiler.end_session().profiles
        assert len({p.action_id for p in profiles}) == 50
        results = {
            worker: [p.success for p in profiles if p.action_type == f"worker_{worker}"]
            for worker in range(5)
        }
        assert results == {0: [False] * 10} | dict.fromkeys(range(1, 5), [True] * 10)
        # In each round all five were running at one moment
        for number in range(10):
            together = profiles[number * 5 : number * 5 + 5]
            assert max(p.start_time for p in together) < min(p.end_time for p in together)

    def test_event_tracer_with_async_await(self, quick_action: Any) -> None:
        """Test that the events of coroutines do not mix."""
        tracer = EventTracer()

        async def trace(number: int, all_running: asyncio.Barrier) -> None:
            tracer.start_trace(str(number), "async")
            for step in range(10):
                result = quick_action._process_iteration(number + step)
                tracer.checkpoint(str(number), result["type"], {"step": step})
                await all_running.wait()
            tracer.complete_trace(str(number))

        async def run() -> None:
            all_running = asyncio.Barrier(5)
            await asyncio.wait_for(
                asyncio.gather(*(trace(number, all_running) for number in range(5))),
                PATIENCE,
            )

        asyncio.run(run())

        events = tracer.get_all_traces()
        assert [event.event_id for event in events] == ["0", "1", "2", "3", "4"]
        for number, event in enumerate(events):
            assert event.completed
            steps = event.checkpoints[1:]
            assert [cp.name for cp in steps] == operations(15)[number : number + 10]
            assert [cp.metadata["step"] for cp in steps] == list(range(10))
        # Each step of one event lies between two steps of every other
        for step in range(1, 10):
            latest = max(event.checkpoints[step].timestamp for event in events)
            assert latest <= min(event.checkpoints[step + 1].timestamp for event in events)
