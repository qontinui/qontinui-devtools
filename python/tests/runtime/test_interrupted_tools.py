"""Tests of the runtime tools in signal handlers and finalizers.

These run in the middle of a thread's work, so they must not wait for that thread, and
what they ask for must not be lost.
"""

import gc
import queue
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Callable
from types import FrameType, SimpleNamespace
from typing import Any

import pytest
from qontinui_devtools.runtime import MemoryProfiler, MetricsCollector, memory_profiler, reentrant
from qontinui_devtools.runtime import metrics_collector as collector_module

# Seconds after which a test gives up on a thread
LIMIT = 40

INTERRUPTED_FILES = {
    module.__file__
    for module in (memory_profiler, collector_module, reentrant, threading, queue)
}


Arm = Callable[[Callable[[], object]], None]


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + LIMIT
    while not condition():
        assert time.monotonic() < deadline, "the awaited state was not reached"
        time.sleep(0.001)


def interrupt_a_snapshot(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[], object]
) -> Callable[[], None]:
    """Get a function that takes a snapshot, in the middle of which the handler runs."""
    count_types = MemoryProfiler._count_types
    profiler = MemoryProfiler(enable_tracemalloc=False)
    takers: list[int] = []

    def count() -> Any:
        if threading.get_ident() in takers:
            takers.clear()
            handler()
        return count_types()

    def take() -> None:
        takers.append(threading.get_ident())
        profiler.take_snapshot()

    monkeypatch.setattr(MemoryProfiler, "_count_types", staticmethod(count))
    return take


def interrupt_everywhere(check: Callable[[Arm], None], at_least: int) -> None:
    """Call a check again and again, each time with an interruption one line later.

    The check gets a function that arms the interruption: it calls the handler that it is
    given before the next line of the tools whose turn it is. This ends when the check has
    no such line.
    """
    handler: Callable[[], object] | None = None
    target = countdown = 0
    errors: list[BaseException] = []

    def trace(frame: FrameType, event: str, _arg: Any) -> Any:
        nonlocal countdown, handler
        if frame.f_code.co_filename not in INTERRUPTED_FILES:
            return None
        if event == "line" and handler is not None:
            countdown -= 1
            if countdown == 0:
                interruption, handler = handler, None
                interruption()
        return trace

    def arm(new_handler: Callable[[], object]) -> None:
        nonlocal countdown, handler
        countdown, handler = target, new_handler

    def run() -> None:
        nonlocal target, handler
        # Once for all lines: each call changes the code that other threads are running
        sys.settrace(trace)
        try:
            while handler is None:
                target += 1
                check(arm)
        except BaseException as e:
            errors.append(e)
        finally:
            sys.settrace(None)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    last = 0
    while thread.is_alive():
        thread.join(LIMIT)
        assert target > last, f"waits for ever when interrupted at line {target}"
        last = target
    if errors:
        raise AssertionError(f"failed when interrupted at line {target}") from errors[0]
    assert target > at_least, "the work was not interrupted"


@pytest.mark.timeout(300)
@pytest.mark.parametrize("interval", [None, 0.001])
def test_stop_at_any_line_of_a_memory_profile(
    interval: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gc, "collect", lambda: 0)  # It is slow, and has no lines
    monkeypatch.setattr(
        MemoryProfiler, "_count_objects_by_type", lambda _self: ({"dict": 1}, 1)
    )
    before = {*threading.enumerate()}

    def check(arm: Arm) -> None:
        profiler = MemoryProfiler(snapshot_interval=interval)
        stopped: list[bool] = []

        def stop() -> None:
            running = profiler.is_running
            profiler.stop()
            stopped.append(running)

        arm(stop)
        profiler.start()
        if stopped == [True]:  # The start() that it interrupted does not undo it
            wait_until(lambda: not profiler.is_running)
        profiler.stop()
        assert not profiler.is_running
        profiler.start()
        assert profiler.is_running or stopped
        profiler.stop()
        assert not tracemalloc.is_tracing()
        wait_until(lambda: {*threading.enumerate()} <= {*before, threading.current_thread()})

    interrupt_everywhere(check, at_least=40)


@pytest.mark.timeout(300)
@pytest.mark.parametrize("by", ["sampler", "thread"])
def test_stop_of_another_profiler_at_any_line_of_a_memory_profile(
    by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its run is ended by its sampler, or by another thread that stops it too."""
    monkeypatch.setattr(gc, "collect", lambda: 0)
    monkeypatch.setattr(
        MemoryProfiler, "_count_objects_by_type", lambda _self: ({"dict": 1}, 1)
    )
    before = {*threading.enumerate()}

    def check(arm: Arm) -> None:
        profiler = MemoryProfiler()
        other = MemoryProfiler(snapshot_interval=0.001 if by == "sampler" else None)

        def stop() -> None:
            if by == "thread":
                stopper = threading.Thread(target=other.stop, daemon=True)
                stopper.start()
                stopper.join(0.05)  # It ends, or waits for what this thread holds
            other.stop()

        other.start()
        arm(stop)
        profiler.start()
        profiler.stop()
        other.stop()
        assert not (profiler.is_running or other.is_running)
        assert not tracemalloc.is_tracing()
        wait_until(lambda: {*threading.enumerate()} <= {*before, threading.current_thread()})

    interrupt_everywhere(check, at_least=40)


@pytest.mark.timeout(300)
def test_start_of_another_profiler_at_any_line_of_a_memory_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gc, "collect", lambda: 0)
    monkeypatch.setattr(
        MemoryProfiler, "_count_objects_by_type", lambda _self: ({"dict": 1}, 1)
    )

    def check(arm: Arm) -> None:
        profiler, other = MemoryProfiler(), MemoryProfiler()
        arm(other.start)
        profiler.start()
        profiler.stop()
        if other.is_running:  # Else this was the last line
            other.stop()
        assert not tracemalloc.is_tracing()

    interrupt_everywhere(check, at_least=40)


@pytest.mark.timeout(300)
def test_stop_at_any_line_of_a_collection(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(
        MetricsCollector,
        "get_latest_metrics",
        lambda self: {"actions": self.collect_action_metrics()},
    )
    before = {*threading.enumerate()}

    def check(arm: Arm) -> None:
        collector = MetricsCollector(sample_interval=0.001)
        stopped: list[bool] = []

        def stop() -> None:
            running = collector._running
            collector.stop()
            stopped.append(running)

        arm(stop)
        collector.start()
        assert collector._running != (stopped == [True])
        collector.record_action("click", 1.0)
        collector.stop()
        assert not collector._running
        assert caplog.records == []  # No stop() has waited in vain
        wait_until(lambda: {*threading.enumerate()} <= {*before, threading.current_thread()})

    interrupt_everywhere(check, at_least=20)


@pytest.mark.timeout(300)
@pytest.mark.parametrize("samples", [0, 2])
def test_metrics_can_be_read_at_any_line_of_reading_them(samples: int) -> None:
    def check(arm: Arm) -> None:
        collector = MetricsCollector()
        for number in range(samples):
            collector._samples.put({"number": number})
        read: list[Any] = []

        def get() -> None:
            read.append(collector.get_metrics_from_queue(timeout=0.001))

        arm(get)
        get()
        expected: list[Any] = [{"number": number} for number in range(samples)]
        expected = expected or [None, None]
        assert sorted(read, key=str) == expected[: len(read)]

    interrupt_everywhere(check, at_least=2)


@pytest.mark.timeout(300)
def test_actions_can_be_recorded_at_any_line_of_the_same(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    clock = SimpleNamespace(time=time.time, monotonic=lambda: now)
    monkeypatch.setattr(collector_module, "time", clock)

    def check(arm: Arm) -> None:
        nonlocal now
        now = 0.0
        collector = MetricsCollector()
        for _ in range(3):
            collector.record_action("old", 1.0)
            now += 1
        now = 61.0  # The first two are older than a minute

        def handler() -> None:
            nonlocal now
            now += 1
            collector.record_action("click", 1.0)
            assert collector.collect_action_metrics().actions_per_minute >= 1

        arm(handler)
        collector.collect_action_metrics()
        collector.record_action("click", 1.0)
        collector.record_action("click", 1.0)
        metrics = collector.collect_action_metrics()
        interrupted = now > 61
        if interrupted:  # Perhaps in the middle of that
            metrics = collector.collect_action_metrics()
        assert metrics.total_actions == 5 + interrupted
        assert metrics.actions_per_minute == 2 + interrupted + (now == 61)
        assert metrics.avg_duration == 1.0

    interrupt_everywhere(check, at_least=15)


@pytest.mark.timeout(300)
def test_sample_has_all_or_none_of_the_actions_recorded_at_any_line_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = SimpleNamespace(time=time.time, monotonic=lambda: 0.0)
    monkeypatch.setattr(collector_module, "time", clock)
    samples: set[tuple[float, float, float]] = set()

    def check(arm: Arm) -> None:
        collector = MetricsCollector()
        collector.record_action("click", 1.0)

        def handler() -> None:
            for _ in range(3):
                collector.record_action("click", 9.0, success=False)

        arm(handler)
        metrics = collector.collect_action_metrics()
        sample = metrics.actions_per_minute, metrics.avg_duration, metrics.success_rate
        assert sample in {(1, 1.0, 100.0), (4, 7.0, 25.0)}
        samples.add(sample)

    interrupt_everywhere(check, at_least=8)
    assert len(samples) == 2


def test_unread_metrics_are_limited_to_the_latest(monkeypatch: pytest.MonkeyPatch) -> None:
    numbers = iter(range(10**9))
    monkeypatch.setattr(
        MetricsCollector, "get_latest_metrics", lambda _self: {"number": next(numbers)}
    )
    monkeypatch.setattr(collector_module, "_MAX_SAMPLES", 3)
    collector = MetricsCollector(sample_interval=0.001)
    collector.start()
    first = collector.get_metrics_from_queue(timeout=LIMIT)
    assert first is not None
    wait_until(lambda: next(numbers) > first["number"] + 10)
    collector.stop()
    kept = [collector._samples.get()["number"] for _ in range(collector._samples.qsize())]
    assert len(kept) == 3
    assert kept == sorted(kept)
    assert kept[0] > first["number"] + 1


@pytest.mark.parametrize("interval", [None, 3600])
def test_stop_in_a_snapshot_while_another_thread_starts_the_profiler(
    interval: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=interval)
    starter = threading.Thread(target=profiler.start, daemon=True)

    def stop() -> None:
        starter.start()
        wait_until(lambda: profiler.is_running)
        profiler.stop()

    # The snapshot of another profiler
    handler = threading.Thread(target=interrupt_a_snapshot(monkeypatch, stop), daemon=True)
    handler.start()
    handler.join(LIMIT)
    assert not handler.is_alive(), "stop() and the start() of the other thread wait"
    starter.join(LIMIT)
    assert not starter.is_alive()
    assert not profiler.is_running
    assert len(profiler.snapshots) == 1


def test_stop_waits_for_a_start_in_another_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False)
    go_on = threading.Event()

    def count(_self: MemoryProfiler) -> Any:
        assert go_on.wait(LIMIT)
        return {"dict": 1}, 1

    monkeypatch.setattr(MemoryProfiler, "_count_objects_by_type", count)
    starter = threading.Thread(target=profiler.start, daemon=True)
    starter.start()
    wait_until(lambda: profiler.is_running)
    stopper = threading.Thread(target=profiler.stop, daemon=True)
    stopper.start()
    stopper.join(0.2)
    assert stopper.is_alive()
    go_on.set()
    for thread in (starter, stopper):
        thread.join(LIMIT)
        assert not thread.is_alive()
    assert not profiler.is_running


def test_clear_in_a_snapshot_does_not_wait_for_the_sampler() -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.001)
    profiler.start()

    def sampling() -> bool:
        lock = profiler._snapshot_lock
        if free := lock.acquire(blocking=False):
            lock.release()
        return not free

    def interrupted() -> None:
        with MemoryProfiler._walk_lock:
            wait_until(sampling)
            profiler.clear()
            assert profiler.snapshots == []

    handler = threading.Thread(target=interrupted, daemon=True)
    handler.start()
    handler.join(LIMIT)
    assert not handler.is_alive(), "clear() waits for the sampler, which waits for the walk"
    profiler.stop()
    assert profiler.baseline is None


def test_failed_start_releases_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_self: MemoryProfiler) -> Any:
        raise OSError("no")

    profiler = MemoryProfiler()
    with monkeypatch.context() as patch:
        patch.setattr(MemoryProfiler, "_count_objects_by_type", fail)
        with pytest.raises(OSError):
            profiler.start()
    assert not profiler.is_running
    assert not tracemalloc.is_tracing()

    collector = MetricsCollector(sample_interval=3600)
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail)
        with pytest.raises(OSError):
            collector.start()
    collector.stop()
    collector.start()
    assert collector.get_metrics_from_queue(timeout=LIMIT) is not None
    collector.stop()


def test_stop_while_the_thread_of_a_start_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=3600)
    starting, go_on = threading.Event(), threading.Event()
    start_thread = threading.Thread.start
    results: list[object] = []

    def start(thread: threading.Thread) -> None:
        if thread.name != "memory-sampler":
            return start_thread(thread)
        starting.set()
        assert go_on.wait(LIMIT)
        raise RuntimeError("can't start new thread")

    def call(method: Callable[[], None]) -> None:
        try:
            method()
            results.append(None)
        except RuntimeError as e:
            results.append(str(e))

    monkeypatch.setattr(threading.Thread, "start", start)
    starter = threading.Thread(target=call, args=(profiler.start,), daemon=True)
    starter.start()
    assert starting.wait(LIMIT)
    run = profiler._run
    assert run is not None
    stopper = threading.Thread(target=call, args=(profiler.stop,), daemon=True)
    stopper.start()
    wait_until(run.stop_requested.is_set)
    go_on.set()
    for thread in (starter, stopper):
        thread.join(LIMIT)
        assert not thread.is_alive()
    assert sorted(results, key=str) == [None, "can't start new thread"]
    assert not profiler.is_running


# At the end, the interpreter clears each module that something still refers to, such as a
# snapshot in a frozen thread. It starts with the one that was imported last.
CLEARED = """
import os
import sys
os.app = App()
os.modules = list(sys.modules.values())
"""


@pytest.mark.parametrize("keep", ["app = App()", CLEARED], ids=["modules", "no modules"])
def test_stop_when_the_interpreter_has_frozen_the_threads(keep: str) -> None:
    script = """
from qontinui_devtools.runtime import MemoryProfiler, MetricsCollector

class App:
    def __init__(self):
        self.tools = [
            MemoryProfiler(enable_tracemalloc=False, snapshot_interval=3600),
            MetricsCollector(sample_interval=3600),
        ]
        for tool in self.tools:
            tool.start()

    def __del__(self):
        for tool in self.tools:
            tool.stop()
        print("stopped")

"""
    ended = subprocess.run(
        [sys.executable, "-c", script + keep], capture_output=True, text=True, timeout=LIMIT
    )
    assert (ended.returncode, ended.stdout) == (0, "stopped\n"), ended.stderr
    assert "Exception ignored" not in ended.stderr


@pytest.mark.parametrize(
    "tool",
    [
        "MemoryProfiler(enable_tracemalloc=False, snapshot_interval=3600)",
        "MetricsCollector(sample_interval=3600)",
    ],
)
def test_stop_as_the_lowest_call_of_the_stack(tool: str) -> None:
    script = f"""
import atexit
import threading
from qontinui_devtools.runtime import MemoryProfiler, MetricsCollector

tool = {tool}
atexit.register(lambda: print(threading.active_count()))
atexit.register(tool.stop)
tool.start()
print(threading.active_count())
"""
    ended = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=LIMIT
    )
    assert (ended.returncode, ended.stdout) == (0, "2\n1\n"), ended.stderr
    assert "Exception ignored" not in ended.stderr


def test_stop_while_the_program_holds_the_lock_of_threading() -> None:
    """As in a handler that interrupts threading.enumerate(). The thread cannot end then."""
    script = """
import threading
import time
from qontinui_devtools.runtime import MemoryProfiler

profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=0.001)
profiler.start()
while len(profiler._snapshots) < 3:
    time.sleep(0.01)
with threading._active_limbo_lock:
    profiler.stop()
print(profiler.is_running)
"""
    ended = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=LIMIT
    )
    assert (ended.returncode, ended.stdout) == (0, "False\n"), ended.stderr
