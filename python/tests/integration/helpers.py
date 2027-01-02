"""What the integration tests share: threads, waiting, and a viewer of the dashboard."""

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import aiohttp
from qontinui_devtools.runtime import (
    ActionProfile,
    ActionProfiler,
    DashboardServer,
    EventTracer,
    MetricsCollector,
)

# Seconds after which a test gives up. Below the time limit of a test, so that the
# failure names what was awaited. No test needs more than a fraction of it.
PATIENCE = 40

# The sample action sleeps this long for each kind of operation, and after each
OPERATION_SECONDS = {"screen_capture": 0.005, "pattern_match": 0.008, "input": 0.003}
PAUSE_SECONDS = 0.01


def operations(iterations: int) -> list[str]:
    """Get the operations that the sample action performs, in their order."""
    kinds = list(OPERATION_SECONDS)
    return [kinds[number % 3] for number in range(iterations)]


def sleep_seconds(iterations: int) -> float:
    """Get how long the sample action sleeps. It cannot take less, and may take more."""
    return sum(OPERATION_SECONDS[kind] + PAUSE_SECONDS for kind in operations(iterations))


def wait_until(condition: Callable[[], Any], awaited: str) -> None:
    """Wait for another thread to bring about a state."""
    deadline = time.monotonic() + PATIENCE
    while not condition():
        assert time.monotonic() < deadline, f"no {awaited} after {PATIENCE} seconds"
        time.sleep(0.01)


def run_together(work: Callable[[int], Any], count: int) -> list[Any]:
    """Run work(0), work(1), ... in threads that all start at once.

    Returns their results. Raises the error of a thread that failed, and fails if a
    thread does not end, which is how a deadlock shows.
    """
    barrier = threading.Barrier(count)
    results: dict[int, Any] = {}
    errors: list[BaseException] = []

    def run(number: int) -> None:
        try:
            barrier.wait(PATIENCE)
            results[number] = work(number)
        except BaseException as e:
            errors.append(e)

    threads = [
        threading.Thread(target=run, args=(number,), daemon=True)
        for number in range(count)
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + PATIENCE
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
    if errors:
        raise errors[0]
    stuck = sum(thread.is_alive() for thread in threads)
    assert not stuck, f"{stuck} of {count} threads did not end: a deadlock?"
    return [results[number] for number in range(count)]


def trace_operation(
    tracer: EventTracer, event_id: str, action: Any, number: int
) -> None:
    """Perform one operation of the sample action as a traced event."""
    tracer.start_trace(event_id, "operation")
    result = action._process_iteration(number)
    tracer.checkpoint(event_id, result["type"])
    tracer.complete_trace(event_id)


def report_action(collector: MetricsCollector, profile: ActionProfile) -> None:
    """Show a profiled action on the dashboard."""
    collector.record_action(profile.action_id, profile.duration, profile.success)


def profiler_in_session() -> ActionProfiler:
    """Get a profiler that is ready to profile actions."""
    profiler = ActionProfiler()
    profiler.start_session()
    return profiler


@contextmanager
def running(server: DashboardServer) -> Iterator[str]:
    """Run a dashboard in a thread, as an application would. Yields its address."""
    thread = threading.Thread(target=server.start, daemon=True)
    thread.start()
    wait_until(
        lambda: (server._runner and server._runner.addresses) or not thread.is_alive(),
        "dashboard",
    )
    assert server._runner is not None and server._runner.addresses, "it did not start"
    host, port = server._runner.addresses[0][:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.stop()
        thread.join(PATIENCE)
    assert not thread.is_alive(), "the dashboard did not stop"


class Viewer:
    """Receives what the page of the dashboard receives, over the same connection."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._runner = asyncio.Runner()

    def __enter__(self) -> "Viewer":
        self._runner.run(self._connect())
        return self

    async def _connect(self) -> None:
        self._session = aiohttp.ClientSession()
        self._socket = await self._session.ws_connect(f"{self._url}/ws")

    def __exit__(self, *_error: object) -> None:
        self._runner.run(self._session.close())
        self._runner.close()

    def receive(self) -> dict[str, Any]:
        """Get the next metrics that the server sends by itself."""
        return self._runner.run(self._receive())

    async def _receive(self) -> dict[str, Any]:
        try:
            # The timeout of receive_json starts again at each ping of the server
            async with asyncio.timeout(PATIENCE):
                metrics: dict[str, Any] = await self._socket.receive_json()
        except TimeoutError:
            raise AssertionError(f"no metrics after {PATIENCE} seconds") from None
        return metrics

    def receive_until(self, condition: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        """Get the first metrics that meet a condition."""
        deadline = time.monotonic() + PATIENCE
        while not condition(metrics := self.receive()):
            assert time.monotonic() < deadline, f"the last metrics were {metrics}"
        return metrics


def view(url: str) -> dict[str, Any]:
    """Open the dashboard and get the first metrics it shows."""
    with Viewer(url) as viewer:
        return viewer.receive()
