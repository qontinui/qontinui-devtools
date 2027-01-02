"""Real-time metrics collection for performance monitoring.

This module provides classes for collecting system, action, and event metrics
in real-time with minimal overhead (<1%).
"""

import logging
import queue
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from .reentrant import ReentrantEvent, interrupts_a_tool

logger = logging.getLogger(__name__)

# Seconds that stop() waits for the thread
_STOP_LIMIT = 5.0

# Samples that are kept for get_metrics_from_queue(). The oldest are dropped.
_MAX_SAMPLES = 1000

# Seconds that the rates and averages of actions cover
_WINDOW_SECONDS = 60

# psutil finds the children of a process by reading every process of the system, which
# takes 0.5 s of CPU if there are 10,000. Linux can list them.
_LISTS_CHILDREN = any(Path("/proc/self/task").glob("*/children"))


def _count_descendants(pid: int, cancelled: Callable[[], bool]) -> int:
    """Count the children of a process, their children, and so on. Linux only.

    Reads a file per thread, and may wait for the other threads of this process at each.
    Stops early, with a number that is too low, when ``cancelled()`` is true.
    """
    children: list[str] = []
    with suppress(OSError):  # The process has ended. Listing its threads fails too.
        for listing in Path(f"/proc/{pid}/task").glob("*/children"):
            if cancelled():
                break
            with suppress(OSError):  # The thread has ended
                children += listing.read_text().split()
    return len(children) + sum(
        _count_descendants(int(child), cancelled) for child in children
    )


@dataclass
class SystemMetrics:
    """Current system metrics snapshot."""

    timestamp: float
    cpu_percent: float
    memory_mb: int
    memory_percent: float
    thread_count: int
    process_count: int


@dataclass
class ActionMetrics:
    """Action execution metrics."""

    timestamp: float
    total_actions: int
    actions_per_minute: float
    avg_duration: float
    current_action: str | None
    queue_depth: int
    success_rate: float
    error_count: int


@dataclass
class EventMetrics:
    """Event processing metrics."""

    timestamp: float
    events_queued: int
    events_processed: int
    events_failed: int
    avg_processing_time: float
    queue_depth: int


@dataclass
class _Second:
    """The actions that ended within one second."""

    number: int  # Of the second, on the monotonic clock
    # The actions, the failed ones, and the duration of all together. Replaced as a whole,
    # because a signal handler may record an action while they are read.
    totals: tuple[int, int, float] = (0, 0, 0.0)


class MetricsCollector:
    """Collect real-time system and application metrics.

    This collector runs in a background thread and samples metrics at regular
    intervals. The system metrics are those of its own process, and it knows only of the
    actions and events that this process records with it. The rate, the average duration
    and the success rate of actions cover the last 60 seconds, including the current one.

    Example:
        >>> collector = MetricsCollector(sample_interval=1.0)
        >>> collector.start()
        >>> # ... application runs ...
        >>> metrics = collector.get_latest_metrics()
        >>> collector.stop()

    Args:
        sample_interval: Time between metric samples in seconds (default: 1.0)
        history_size: Number of events whose processing time is averaged (default: 300)
    """

    # Kept here because the interpreter clears the modules before the last finalizers run
    _is_finalizing = staticmethod(sys.is_finalizing)

    def __init__(self, sample_interval: float = 1.0, history_size: int = 300) -> None:
        """Initialize the metrics collector.

        Args:
            sample_interval: Time between samples in seconds
            history_size: Number of events whose processing time is averaged
        """
        self._interval = sample_interval
        self._history_size = history_size
        self._thread: threading.Thread | None = None
        # That of the last run. Each has its own, and runs until it is set.
        self._stop_requested = ReentrantEvent()
        self._stop_requested.set()
        # The locks are reentrant because a signal handler may stop the collector or
        # record something while the thread that it interrupts holds one.
        self._state_lock = threading.RLock()  # Not held while waiting
        # Unlike Queue, it can be read by a handler that interrupts a read
        self._samples: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()

        # Process handle for system metrics
        self._process = psutil.Process()

        # Action tracking
        # One entry for each second in which actions ended
        self._recent_actions: deque[_Second] = deque(maxlen=_WINDOW_SECONDS)
        self._total_actions = 0
        self._failed_actions = 0
        self._current_action: str | None = None
        self._action_queue_depth = 0
        self._action_lock = threading.RLock()

        # Event tracking
        self._events_queued = 0
        self._events_processed = 0
        self._events_failed = 0
        self._event_durations: deque[float] = deque(maxlen=history_size)
        self._event_queue_depth = 0
        self._event_lock = threading.RLock()

        # System metrics cache
        self._last_cpu_percent = 0.0

    @property
    def _running(self) -> bool:
        return not self._stop_requested.is_set()

    def start(self) -> None:
        """Start collecting metrics in a background thread.

        A stop() from a signal handler that interrupts this ends the run that begins,
        unless it comes before the run has been set up.
        """
        with self._state_lock:
            if self._running:
                return

            stop_requested = ReentrantEvent()
            self._thread = threading.Thread(
                target=self._collection_loop, args=(stop_requested,), daemon=True
            )
            # From here on, stop() ends this run, also before its thread has started
            self._stop_requested = stop_requested
            try:
                self._thread.start()
            except BaseException:  # For example, the system allows no more threads
                stop_requested.set()
                self._thread = None
                raise

    def stop(self) -> None:
        """Stop collecting metrics and wait for its thread, which drops a sample in progress.

        Gives up after 5 s with a warning if the sample takes longer. The collector's
        thread then ends after that sample. Another stop() waits again, and a start()
        begins a new run beside it.

        Any number of threads may call this. In a signal handler or a finalizer that
        interrupts a call to a MetricsCollector or a MemoryProfiler, and in the thread of
        the collector, it returns at once. The thread ends soon after.
        """
        if self._is_finalizing():  # The other threads are frozen, perhaps with a lock
            return
        with self._state_lock:
            self._stop_requested.set()
            thread = self._thread
        if thread is not None and not interrupts_a_tool():
            thread.join(_STOP_LIMIT)
            if thread.is_alive():
                logger.warning(
                    "The metrics collector still takes a sample after %s s. "
                    "Its thread ends after that.",
                    _STOP_LIMIT,
                )

    def _collection_loop(self, stop_requested: ReentrantEvent) -> None:
        """Main collection loop running in background thread."""
        while not stop_requested.is_set():
            try:
                metrics = self.get_latest_metrics()
                if stop_requested.is_set():  # The sample may be incomplete
                    break

                if self._samples.qsize() >= _MAX_SAMPLES:
                    with suppress(queue.Empty):  # A consumer was faster
                        self._samples.get_nowait()
                self._samples.put(metrics)
            except Exception:
                # Continue even if collection fails
                pass
            stop_requested.wait(self._interval)

    def collect_system_metrics(self) -> SystemMetrics:
        """Collect current system resource metrics.

        Returns:
            SystemMetrics with current CPU, memory, thread, and process counts
        """
        # Get CPU percent (non-blocking)
        try:
            cpu_percent = self._process.cpu_percent()
            if cpu_percent > 0:
                self._last_cpu_percent = cpu_percent
        except Exception:
            cpu_percent = self._last_cpu_percent

        # Get memory info
        try:
            mem_info = self._process.memory_info()
            memory_mb = mem_info.rss // (1024 * 1024)
            memory_percent = self._process.memory_percent()
        except Exception:
            memory_mb = 0
            memory_percent = 0.0

        # Get thread count
        try:
            thread_count = self._process.num_threads()
        except Exception:
            thread_count = 0

        # Get process count (children)
        try:
            process_count = self._count_processes()
        except Exception:
            process_count = 1

        return SystemMetrics(
            timestamp=time.time(),
            cpu_percent=cpu_percent,
            memory_mb=memory_mb,
            memory_percent=memory_percent,
            thread_count=thread_count,
            process_count=process_count,
        )

    def _is_ending(self) -> bool:
        """Whether this is the thread of the collector and stop() waits for it."""
        return (
            self._stop_requested.is_set() and threading.current_thread() is self._thread
        )

    def _count_processes(self) -> int:
        """Count this process and its descendants."""
        if _LISTS_CHILDREN:
            return 1 + _count_descendants(self._process.pid, self._is_ending)
        return 1 + len(self._process.children(recursive=True))

    def collect_action_metrics(self) -> ActionMetrics:
        """Collect action execution metrics.

        Returns:
            ActionMetrics with current action statistics
        """
        with self._action_lock:
            # Copies, because a signal handler may record an action meanwhile
            seconds = list(self._recent_actions)
            oldest = int(time.monotonic()) - _WINDOW_SECONDS + 1
            recent = [s.totals for s in seconds if s.number >= oldest]
            actions = sum(number for number, _, _ in recent)
            avg_duration = 0.0
            success_rate = 100.0
            if actions:
                avg_duration = sum(duration for _, _, duration in recent) / actions
                failures = sum(failed for _, failed, _ in recent)
                success_rate = (actions - failures) / actions * 100.0

            return ActionMetrics(
                timestamp=time.time(),
                total_actions=self._total_actions,
                actions_per_minute=float(actions),
                avg_duration=avg_duration,
                current_action=self._current_action,
                queue_depth=self._action_queue_depth,
                success_rate=success_rate,
                error_count=self._failed_actions,
            )

    def collect_event_metrics(self) -> EventMetrics:
        """Collect event processing metrics.

        Returns:
            EventMetrics with current event statistics
        """
        with self._event_lock:
            # Calculate average processing time
            if self._event_durations:
                avg_time = sum(self._event_durations) / len(self._event_durations)
            else:
                avg_time = 0.0

            return EventMetrics(
                timestamp=time.time(),
                events_queued=self._events_queued,
                events_processed=self._events_processed,
                events_failed=self._events_failed,
                avg_processing_time=avg_time,
                queue_depth=self._event_queue_depth,
            )

    def get_latest_metrics(self) -> dict[str, Any]:
        """Get latest metrics of all types.

        Returns:
            Dictionary containing system, action, and event metrics
        """
        system = self.collect_system_metrics()
        actions = self.collect_action_metrics()
        events = self.collect_event_metrics()

        return {
            "system": {
                "timestamp": system.timestamp,
                "cpu_percent": system.cpu_percent,
                "memory_mb": system.memory_mb,
                "memory_percent": system.memory_percent,
                "thread_count": system.thread_count,
                "process_count": system.process_count,
            },
            "actions": {
                "timestamp": actions.timestamp,
                "total_actions": actions.total_actions,
                "actions_per_minute": actions.actions_per_minute,
                "avg_duration": actions.avg_duration,
                "current_action": actions.current_action,
                "queue_depth": actions.queue_depth,
                "success_rate": actions.success_rate,
                "error_count": actions.error_count,
            },
            "events": {
                "timestamp": events.timestamp,
                "events_queued": events.events_queued,
                "events_processed": events.events_processed,
                "events_failed": events.events_failed,
                "avg_processing_time": events.avg_processing_time,
                "queue_depth": events.queue_depth,
            },
        }

    def record_action(self, name: str, duration: float, success: bool = True) -> None:
        """Record an action execution.

        Args:
            name: Name of the action
            duration: Execution duration in seconds
            success: Whether the action succeeded
        """
        with self._action_lock:
            self._total_actions += 1
            if not success:
                self._failed_actions += 1
            now = int(time.monotonic())
            if not self._recent_actions or self._recent_actions[-1].number != now:
                self._recent_actions.append(_Second(now))
            second = self._recent_actions[-1]
            # Without a call in between, at which a handler could record an action too
            actions, failures, total = second.totals
            second.totals = actions + 1, failures + (not success), total + duration

    def set_current_action(self, name: str | None) -> None:
        """Set the currently executing action.

        Args:
            name: Name of the action, or None if no action is running
        """
        with self._action_lock:
            self._current_action = name

    def set_action_queue_depth(self, depth: int) -> None:
        """Set the current action queue depth.

        Args:
            depth: Number of actions in queue
        """
        with self._action_lock:
            self._action_queue_depth = depth

    def record_event(self, processing_time: float, success: bool = True) -> None:
        """Record an event processing.

        Args:
            processing_time: Time taken to process event in seconds
            success: Whether processing succeeded
        """
        with self._event_lock:
            self._events_queued += 1
            if success:
                self._events_processed += 1
                self._event_durations.append(processing_time)
            else:
                self._events_failed += 1

    def set_event_queue_depth(self, depth: int) -> None:
        """Set the current event queue depth.

        Args:
            depth: Number of events in queue
        """
        with self._event_lock:
            self._event_queue_depth = depth

    def get_metrics_from_queue(self, timeout: float = 0.1) -> dict[str, Any] | None:
        """Get next metrics from queue.

        Args:
            timeout: Maximum time to wait for metrics

        Returns:
            Metrics dictionary or None if queue is empty
        """
        try:
            return self._samples.get(timeout=timeout)
        except queue.Empty:
            return None
