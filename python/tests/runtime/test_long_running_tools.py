"""Tests of the runtime tools in a long or concurrent run, each for one tool alone."""

import asyncio
import gc
import os
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest
from aiohttp import web
from qontinui_devtools.runtime import (
    ActionProfiler,
    DashboardServer,
    EventTracer,
    MemoryProfiler,
    MetricsCollector,
    metrics_collector,
)
from qontinui_devtools.runtime.reentrant import is_held_here

# Seconds after which a test gives up on a thread or a process
LIMIT = 40


def in_thread(work: Callable[[], object]) -> threading.Thread:
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def sampler_of(profiler: MemoryProfiler) -> threading.Thread:
    assert profiler._run is not None and profiler._run.sampler is not None
    return profiler._run.sampler


def wait_until_ended(threads: set[threading.Thread]) -> None:
    for thread in threads:
        thread.join(LIMIT)
        assert not thread.is_alive()


def test_generated_ids_of_overlapping_actions_differ() -> None:
    profiler = ActionProfiler(enable_memory=False)
    profiler.start_session()
    with profiler.profile_action("click") as outer:
        with profiler.profile_action("click") as inner:
            pass
    with profiler.profile_action("click") as last:
        pass
    assert [a.action_id for a in (outer, inner, last)] == ["click_0", "click_1", "click_2"]

    profiler.end_session()
    profiler.start_session()
    with profiler.profile_action("click") as next_session:
        pass
    assert next_session.action_id == "click_0"


def test_failed_action_reports_its_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    profiler = ActionProfiler()
    readings = iter([100, 250])
    process = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=next(readings)))
    monkeypatch.setattr(profiler, "_process", process)
    profiler.start_session()
    with pytest.raises(ValueError):
        with profiler.profile_action("click"):
            raise ValueError("gone")
    profile = profiler.end_session().profiles[0]
    assert (profile.memory_before, profile.memory_after) == (100, 250)
    assert (profile.memory_delta, profile.peak_memory) == (150, 250)


@pytest.mark.parametrize(
    "summary_of",
    [
        lambda profiler: profiler.get_summary(),
        lambda profiler: profiler.to_dict()["summary"],
        lambda profiler: profiler.end_session().summary,
    ],
    ids=["get_summary", "to_dict", "end_session"],
)
def test_summary_describes_one_moment(summary_of: Any) -> None:
    profiler = ActionProfiler(enable_memory=False)
    profiler.start_session()
    with profiler.profile_action("click") as first:
        pass

    class Recorded(type(first)):  # type: ignore[misc]
        """Another thread records an action whenever this one is read."""

        def __getattribute__(self, name: str) -> Any:
            if name == "success":
                profiler._profiles.append(first)
            return super().__getattribute__(name)

    profiler._profiles = [Recorded(**vars(first))]
    summary = summary_of(profiler)
    assert summary["total_actions"] == 1
    assert summary["successful_actions"] + summary["failed_actions"] == 1


def test_action_metrics_go_beyond_the_history() -> None:
    collector = MetricsCollector(history_size=5)
    for number in range(20):
        collector.record_action("click", 0.5, success=number >= 10)
    metrics = collector.collect_action_metrics()
    assert metrics.total_actions == 20
    assert metrics.error_count == 10
    assert metrics.actions_per_minute == 20
    assert metrics.success_rate == 50.0


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "searched"])
def test_process_count_includes_the_processes_of_a_child(
    listed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if listed and not metrics_collector._LISTS_CHILDREN:
        pytest.skip("only Linux lists the children of a process")
    monkeypatch.setattr(metrics_collector, "_LISTS_CHILDREN", listed)
    searched: list[bool] = []
    children = psutil.Process.children

    def search(self: psutil.Process, recursive: bool = False) -> Any:
        searched.append(recursive)
        return children(self, recursive)

    monkeypatch.setattr(psutil.Process, "children", search)
    collector = MetricsCollector()
    before = collector.collect_system_metrics().process_count
    grandchild = "print('up', flush=True); input()"
    child_code = (
        "import subprocess, sys\n"
        f"subprocess.run([sys.executable, '-c', {grandchild!r}])"
    )
    with subprocess.Popen(
        [sys.executable, "-c", child_code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as child:
        assert child.stdout is not None
        assert child.stdout.readline() == b"up\n"
        assert collector.collect_system_metrics().process_count == before + 2
        child.communicate(b"\n")
    assert searched == ([] if listed else [True, True])


def test_process_count_goes_on_when_a_process_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    children = {"1": "2 3 4", "3": "5", "4": "6"}

    def glob(self: Path, _pattern: str) -> Iterator[Path]:
        pid = self.parts[2]
        if pid == "2":
            raise ProcessLookupError("ended before its threads were listed")
        yield tmp_path / "ended"  # A thread that ends before it is read
        if pid in children:
            listing = tmp_path / pid
            listing.write_text(children[pid])
            yield listing

    monkeypatch.setattr(Path, "glob", glob)
    assert metrics_collector._count_descendants(1, lambda: False) == 5


def test_stop_ends_a_collector_between_two_samples() -> None:
    before = set(threading.enumerate())
    collector = MetricsCollector(sample_interval=3600)
    collector.start()
    assert collector.get_metrics_from_queue(timeout=LIMIT) is not None

    stopper = threading.Thread(target=collector.stop, daemon=True)
    stopper.start()
    stopper.join(LIMIT)

    assert set(threading.enumerate()) <= before


def test_every_stop_waits_for_a_slow_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    before = set(threading.enumerate())
    collector = MetricsCollector(sample_interval=0.001)
    sampling, go_on = threading.Event(), threading.Event()

    def slow_sample() -> dict[str, Any]:
        sampling.set()
        assert go_on.wait(LIMIT)
        return {}

    monkeypatch.setattr(collector, "get_latest_metrics", slow_sample)
    monkeypatch.setattr(metrics_collector, "_STOP_LIMIT", LIMIT)
    collector.start()
    assert sampling.wait(LIMIT)
    old = set(threading.enumerate()) - before
    stoppers = [threading.Thread(target=collector.stop, daemon=True) for _ in range(2)]
    for stopper in stoppers:
        stopper.start()
        stopper.join(1)
        assert stopper.is_alive()

    collector.start()  # Must not let the old thread go on
    go_on.set()
    for thread in [*stoppers, *old]:
        thread.join(LIMIT)
        assert not thread.is_alive()
    assert len(set(threading.enumerate()) - before) == 1
    collector.stop()
    collector.stop()
    assert set(threading.enumerate()) <= before


@pytest.mark.parametrize("lock", ["_action_lock", "_event_lock"])
def test_signal_handler_can_stop_a_collector(
    lock: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(metrics_collector, "_STOP_LIMIT", 0.2)
    before = set(threading.enumerate())
    collector = MetricsCollector(sample_interval=0.001)
    warnings: list[int] = []

    def interrupted() -> None:
        # A handler runs in the thread that it interrupts, here in a record call
        with getattr(collector, lock):
            collector.start()
            for _ in range(2):
                collector.stop()
                warnings.append(len(caplog.records))
            collector.record_action("handler", 1.0)
            collector.record_event(1.0)
            collector.start()

    thread = in_thread(interrupted)
    thread.join(20)
    assert not thread.is_alive(), "stop() waits for the thread that called it"
    assert warnings == [1, 2]
    assert collector.get_metrics_from_queue(timeout=LIMIT) is not None
    assert collector.collect_action_metrics().total_actions == 1
    assert collector.collect_event_metrics().events_processed == 1
    monkeypatch.setattr(metrics_collector, "_STOP_LIMIT", LIMIT)
    collector.stop()
    wait_until_ended(set(threading.enumerate()) - before)


def test_signal_handler_can_trace_an_event() -> None:
    tracer = EventTracer(max_traces=1)

    def interrupted() -> None:
        with tracer._lock:
            tracer.start_trace("a", "click")
            tracer.checkpoint("a", "handled")
            tracer.complete_trace("a")

    thread = in_thread(interrupted)
    thread.join(20)
    assert not thread.is_alive(), "the tracer waits for the thread that called it"
    assert [trace.completed for trace in tracer.get_all_traces()] == [True]


def test_collector_can_be_stopped_in_its_own_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = set(threading.enumerate())
    collector = MetricsCollector(sample_interval=0.001)
    stopped: queue.Queue[threading.Thread] = queue.Queue()

    def stopping_sample() -> dict[str, Any]:
        collector.stop()
        stopped.put(threading.current_thread())
        return {}

    monkeypatch.setattr(collector, "get_latest_metrics", stopping_sample)
    for _ in range(2):
        collector.start()
        thread = stopped.get(timeout=LIMIT)
        collector.stop()  # Waits for the thread all the same
        assert not thread.is_alive()
        assert set(threading.enumerate()) <= before
    assert stopped.empty()


def test_stop_does_not_wait_for_the_process_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "children").write_text("7")
    collector = MetricsCollector(sample_interval=0.001)
    counting = threading.Event()
    listed = 0

    def glob(self: Path, _pattern: str) -> Iterator[Path]:
        nonlocal listed
        if self.parts[2] == "7":
            return
        for _ in range(3):  # The threads of this process
            listed += 1
            yield tmp_path / "children"
            counting.set()
            while not collector._stop_requested.is_set():
                time.sleep(0.01)

    monkeypatch.setattr(metrics_collector, "_LISTS_CHILDREN", True)
    monkeypatch.setattr(Path, "glob", glob)
    collector.start()
    assert counting.wait(LIMIT)
    collector.stop()

    assert listed == 2
    assert collector.get_metrics_from_queue() is None  # Not the incomplete number
    # The caller of this one waits for the number, and no thread is to end
    assert collector.collect_system_metrics().process_count == 4


def test_full_tracer_does_not_search_for_the_oldest_event() -> None:
    reads = 0

    class Id(str):
        def __hash__(self) -> int:
            nonlocal reads
            reads += 1
            return super().__hash__()

    tracer = EventTracer(max_traces=1000)
    tracer._traces = {
        Id(number): tracer.start_trace(str(number), "click") for number in range(1000)
    }
    reads = 0
    tracer.start_trace("new", "click")
    assert reads < 10
    assert tracer.get_trace("0") is None
    assert len(tracer.get_all_traces()) == 1000


def test_event_that_starts_again_replaces_only_itself() -> None:
    tracer = EventTracer(max_traces=2)
    for event_id in ("a", "b", "b"):
        tracer.start_trace(event_id, "click")
    assert [trace.event_id for trace in tracer.get_all_traces()] == ["a", "b"]
    for event_id in ("a", "c"):  # b is the oldest now
        tracer.start_trace(event_id, "click")
    assert [trace.event_id for trace in tracer.get_all_traces()] == ["a", "c"]


class StartHook(MetricsCollector):
    """Calls a function while the dashboard starts."""

    def __init__(self, hook: Callable[[], object] = lambda: None) -> None:
        super().__init__(sample_interval=0.01)
        self.hook = hook

    def start(self) -> None:
        super().start()
        self.hook()


def wait_until_it_serves(server: DashboardServer) -> None:
    deadline = time.monotonic() + LIMIT
    while server._runner is None or not server._runner.addresses:
        assert time.monotonic() < deadline, "the dashboard did not start"
        time.sleep(0.01)


def test_stop_ends_a_dashboard_that_serves_in_another_thread() -> None:
    server = DashboardServer("127.0.0.1", 0, StartHook())
    thread = in_thread(server.start)
    wait_until_it_serves(server)
    server.stop()
    server.stop()
    thread.join(LIMIT)
    assert not thread.is_alive()
    assert not server.collector._running
    server.stop()  # Nothing is left to stop


def test_stop_before_or_while_a_dashboard_starts_is_not_lost() -> None:
    early = DashboardServer("127.0.0.1", 0, StartHook())
    early.stop()
    during = DashboardServer("127.0.0.1", 0, StartHook(lambda: during.stop()))
    for server in (early, during):
        thread = in_thread(server.start)
        thread.join(LIMIT)
        assert not thread.is_alive()
        assert not server.collector._running


def test_start_tells_when_the_dashboard_serves() -> None:
    addresses: list[Any] = []

    def started() -> None:
        assert server._runner is not None
        addresses.extend(server._runner.addresses)
        server.stop()

    server = DashboardServer("127.0.0.1", 0, StartHook())
    thread = in_thread(lambda: server.start(started))
    thread.join(LIMIT)
    assert not thread.is_alive()
    assert len(addresses) == 1

    ended_early = DashboardServer("127.0.0.1", 0, StartHook(lambda: ended_early.stop()))
    thread = in_thread(lambda: ended_early.start(lambda: addresses.append("served")))
    thread.join(LIMIT)
    assert not thread.is_alive()
    assert len(addresses) == 1


def test_second_start_leaves_the_first_run_as_it_is() -> None:
    server = DashboardServer("127.0.0.1", 0, StartHook())
    thread = in_thread(server.start)
    wait_until_it_serves(server)
    with pytest.raises(RuntimeError, match="runs already"):
        server.start()
    assert server.collector._running
    assert server._runner is not None and server._runner.addresses
    server.stop()
    thread.join(LIMIT)
    assert not thread.is_alive()


@pytest.mark.parametrize("from_thread", [True, False], ids=["thread", "loop"])
def test_stop_ends_a_dashboard_started_in_a_loop(from_thread: bool) -> None:
    async def run() -> None:
        server = DashboardServer("127.0.0.1", 0, StartHook())
        for _ in range(2):  # It can start again in the same loop
            await server.start_async()
            assert server._runner is not None and server._runner.addresses
            if from_thread:
                await asyncio.to_thread(server.stop)
            else:
                server.stop()
            await asyncio.wait_for(server._stopped.wait(), LIMIT)
            assert server._runner.addresses == []
            assert not server.collector._running
            server.stop()  # Must not end the next run

    asyncio.run(run())


class SlowStop(DashboardServer):
    """Needs a moment to stop, and counts how often it does."""

    ends = 0

    async def _end_run(self) -> None:
        self.ends += 1
        await asyncio.sleep(0.2)
        await super()._end_run()


def test_stop_async_waits_for_a_stop_in_progress() -> None:
    async def run() -> None:
        server = SlowStop("127.0.0.1", 0, StartHook())
        await server.start_async()
        server.stop()
        await asyncio.sleep(0)  # The stop has begun
        await asyncio.gather(server.stop_async(), server.stop_async())
        assert server.ends == 1
        assert not server.collector._running
        await server.start_async()  # Nothing of the first run is left to end it
        await asyncio.sleep(0.3)
        assert server._runner is not None and server._runner.addresses
        await server.stop_async()
        await server.stop_async()
        assert server.ends == 2

    asyncio.run(asyncio.wait_for(run(), LIMIT))


@pytest.mark.parametrize("ticks", range(1, 5))
def test_stop_async_ends_a_start_in_progress(ticks: int) -> None:
    async def run() -> None:
        server = DashboardServer("127.0.0.1", 0, StartHook())
        start = asyncio.create_task(server.start_async())
        for _ in range(ticks):
            await asyncio.sleep(0)
        await server.stop_async()
        await start
        assert server._state == "stopped"
        assert server._runner is None or server._runner.addresses == []
        assert not server.collector._running
        await server.start_async()  # Is not refused
        await server.stop_async()

    asyncio.run(asyncio.wait_for(run(), LIMIT))


def test_stop_async_ends_a_run_whose_loop_has_ended_during_a_stop() -> None:
    server = SlowStop("127.0.0.1", 0, StartHook())

    async def resource() -> AsyncIterator[None]:
        try:
            yield
        finally:  # The loop closes this last, and cancels no task after that
            server.stop()

    async def run() -> AsyncIterator[None]:
        await server.start_async()
        used = resource()
        await anext(used)
        return used

    _used = asyncio.run(run())
    states = [server._state]
    asyncio.run(asyncio.wait_for(server.stop_async(), LIMIT))
    states.append(server._state)
    assert states == ["stopping", "stopped"]
    assert not server.collector._running


def test_ctrl_c_waits_for_a_stop_in_progress() -> None:
    server = SlowStop("127.0.0.1", 0, StartHook())
    states: list[str] = []

    async def run() -> None:
        serving = asyncio.create_task(server._serve())
        while server._state != "running":
            await asyncio.sleep(0.01)
        server.stop()
        while not server.ends:
            await asyncio.sleep(0)
        serving.cancel()  # What Ctrl+C does to the task of start()
        with pytest.raises(asyncio.CancelledError):
            await serving
        states.append(server._state)

    asyncio.run(asyncio.wait_for(run(), LIMIT))
    assert states == ["stopped"]
    assert server.ends == 1
    assert not server.collector._running


def test_ctrl_c_during_a_stop_leaves_no_collector_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run() -> None:
        server = DashboardServer("127.0.0.1", 0, StartHook(lambda: server.stop()))
        cleaning = asyncio.Event()

        async def cleanup(_runner: web.AppRunner) -> None:
            cleaning.set()
            await asyncio.sleep(LIMIT)

        monkeypatch.setattr(web.AppRunner, "cleanup", cleanup)
        serving = asyncio.create_task(server._serve())
        await cleaning.wait()
        serving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await serving
        assert not server.collector._running
        monkeypatch.undo()
        assert server._runner is not None
        await server._runner.cleanup()

    asyncio.run(asyncio.wait_for(run(), LIMIT))


def test_dashboard_that_cannot_start_leaves_nothing_running() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        server = DashboardServer("127.0.0.1", taken.getsockname()[1], StartHook())
        with pytest.raises(OSError):
            asyncio.run(server.start_async())
    assert not server.collector._running


def test_latency_of_an_event_ends_with_its_completion() -> None:
    tracer = EventTracer()
    trace = tracer.start_trace("a", "click")
    trace.checkpoints[0].timestamp -= 5
    assert trace.total_latency == 0
    assert tracer.complete_trace("a").total_latency >= 5


def test_profilers_do_not_count_each_others_walks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    walking = threading.Lock()
    overlaps: list[bool] = []
    count_types = MemoryProfiler._count_types

    def count() -> Any:
        alone = walking.acquire(blocking=False)
        overlaps.append(not alone)
        try:
            return count_types()
        finally:
            if alone:
                # Give the other thread the time to get here
                time.sleep(0.2)
                walking.release()

    monkeypatch.setattr(MemoryProfiler, "_count_types", staticmethod(count))
    profilers = [MemoryProfiler(enable_tracemalloc=False) for _ in range(2)]
    threads = [
        threading.Thread(target=profiler.take_snapshot, daemon=True) for profiler in profilers
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(LIMIT)
    assert overlaps == [False, False]
    assert [len(profiler.snapshots) for profiler in profilers] == [1, 1]


class WatchedLock:
    """A lock that tells if the thread to watch is waiting for it."""

    def __init__(self) -> None:
        self.watched: threading.Thread | None = None
        self.waiting = threading.Event()
        self._lock = threading.RLock()

    def acquire(self, blocking: bool = True) -> bool:
        watched = threading.current_thread() is self.watched
        if watched:
            self.waiting.set()
        acquired = self._lock.acquire(blocking)
        if watched:
            self.waiting.clear()
        return acquired

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *_error: object) -> None:
        self.release()

    def _is_owned(self) -> bool:
        return is_held_here(self._lock)


@pytest.mark.parametrize("method", ["stop", "take_snapshot"])
def test_finalizer_of_a_walked_object_can_use_another_profiler(
    method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = WatchedLock()
    monkeypatch.setattr(MemoryProfiler, "_walk_lock", lock)
    walker = MemoryProfiler(enable_tracemalloc=False)
    other = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.01)
    finalized = threading.Event()

    class Owner:
        def __del__(self) -> None:
            getattr(other, method)()
            finalized.set()

    owners = [Owner()]
    get_referents = gc.get_referents

    def drop_owner(*objects: Any) -> list[Any]:
        if threading.current_thread() is thread and owners:
            # The walk of the walker has listed the owner, and keeps it alive from here
            assert lock.waiting.wait(LIMIT)
            owners.clear()
        return get_referents(*objects)

    monkeypatch.setattr(gc, "get_referents", drop_owner)
    thread = threading.Thread(target=walker.take_snapshot, daemon=True)
    other.start()
    lock.watched = sampler_of(other)
    thread.start()
    thread.join(LIMIT)
    assert not thread.is_alive(), "the finalizer and the other profiler wait for each other"
    assert finalized.wait(LIMIT)
    other.stop()
    assert len(walker.snapshots) == 1


@pytest.mark.parametrize("held", ["own", "other"])
def test_signal_handler_in_a_snapshot_does_not_wait_for_the_sampler(
    held: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = WatchedLock()
    profiler = MemoryProfiler(snapshot_interval=0.01)
    count_types = MemoryProfiler._count_types
    if held == "own":  # The handler interrupts a snapshot of the same profiler
        monkeypatch.setattr(profiler, "_snapshot_lock", lock)
    else:
        monkeypatch.setattr(MemoryProfiler, "_walk_lock", lock)
    profiler.start()
    sampler = lock.watched = sampler_of(profiler)
    refused: list[str] = []
    handled: list[bool] = []

    def count() -> Any:
        if threading.current_thread() is thread:  # The handler
            assert lock.waiting.wait(LIMIT)
            if held == "other":
                try:
                    profiler.take_snapshot()
                except RuntimeError as e:
                    refused.append(str(e))
            profiler.stop()
            handled.append(profiler.is_running)
        return count_types()

    monkeypatch.setattr(MemoryProfiler, "_count_types", staticmethod(count))
    interrupted = profiler if held == "own" else MemoryProfiler()
    thread = threading.Thread(target=interrupted.take_snapshot, daemon=True)
    thread.start()
    thread.join(20)
    assert not thread.is_alive(), "the handler and the sampler wait for each other"
    assert len(refused) == (held == "other")
    assert handled == [True]  # The background snapshot was not complete
    sampler.join(LIMIT)
    assert not sampler.is_alive()
    assert not profiler.is_running
    profiler.start()
    profiler.stop()
    assert not profiler.is_running


@pytest.mark.skipif(not hasattr(os, "fork"), reason="this system has no fork")
@pytest.mark.filterwarnings("ignore:This process:DeprecationWarning")
def test_forked_process_does_not_wait_for_a_walk_of_its_parent() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False)
    walking, forked = threading.Event(), threading.Event()

    def walk() -> None:
        with MemoryProfiler._walk_lock:
            walking.set()
            forked.wait(LIMIT)

    thread = threading.Thread(target=walk, daemon=True)
    thread.start()
    assert walking.wait(LIMIT)
    child = os.fork()
    if child == 0:
        code = 1
        try:
            profiler.take_snapshot()
            code = 0
        finally:
            os._exit(code)
    forked.set()
    thread.join(LIMIT)
    deadline = time.monotonic() + LIMIT
    while (ended := os.waitpid(child, os.WNOHANG))[0] == 0:
        if time.monotonic() > deadline:
            os.kill(child, signal.SIGKILL)
            os.waitpid(child, 0)
            pytest.fail("the forked process waits for a thread that it does not have")
        time.sleep(0.01)
    assert os.waitstatus_to_exitcode(ended[1]) == 0
