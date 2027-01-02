"""Action profiler for analyzing performance of qontinui automation actions.

This module provides comprehensive performance profiling capabilities for
analyzing action execution, including timing, CPU usage, memory tracking,
and flame graph generation.
"""

import contextlib
import inspect
import itertools
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import FrameType
from typing import Any

import psutil

from .stack_sampler import StackSampler


@dataclass
class ActionProfile:
    """Profile data for a single action execution."""

    action_type: str
    action_id: str
    start_time: float
    end_time: float
    duration: float
    cpu_time: float
    memory_before: int  # bytes
    memory_after: int
    memory_delta: int
    peak_memory: int
    phases: dict[str, float] = field(default_factory=dict)  # Phase name → duration
    stack_samples: list[tuple[float, list[str]]] = field(
        default_factory=list
    )  # For flame graph
    success: bool = True
    error: str | None = None
    # Ran within another sampled action, whose stack samples cover this one too
    nested: bool = False

    def __post_init__(self) -> None:
        """Validate profile data."""
        if self.duration < 0:
            raise ValueError("Duration cannot be negative")
        if self.cpu_time < 0:
            raise ValueError("CPU time cannot be negative")


_ENTERS = ("__enter__", "__aenter__")


def _statement_frame(frame: FrameType) -> FrameType:
    """Find the frame whose block is being entered, from the caller of __enter__ on.

    Context managers, and ``__enter__`` or ``__aenter__`` methods, that wrap the
    profiler are not on the stack while the block runs, so they are skipped. An action
    in the setup of a context manager is taken for such a wrapper too. Its stacks then
    start one function further out.
    """
    while frame.f_back:
        code, back = frame.f_code, frame.f_back.f_code
        wraps = code.co_filename == contextlib.__file__ or code.co_name in _ENTERS
        # The generator of a function decorated with contextmanager
        generator = code.co_flags & (inspect.CO_GENERATOR | inspect.CO_ASYNC_GENERATOR)
        entered = back.co_filename == contextlib.__file__ and back.co_name in _ENTERS
        if not (wraps or (generator and entered)):
            break
        frame = frame.f_back
    return frame


@dataclass
class ProfilingSession:
    """A complete profiling session."""

    session_id: str
    start_time: float
    end_time: float
    profiles: list[ActionProfile]
    summary: dict[str, Any] = field(default_factory=dict)

    def get_total_duration(self) -> float:
        """Get total session duration."""
        return self.end_time - self.start_time

    def get_action_count(self) -> int:
        """Get number of actions profiled."""
        return len(self.profiles)


class ActionProfiler:
    """Profile action execution performance.

    This profiler measures:
    - High-resolution timing (microsecond precision)
    - CPU time and utilization
    - Memory usage (before/after/delta/peak)
    - Optional stack sampling for flame graphs

    The peak memory is the larger of the memory before and after the action. With stack
    sampling it is also read with every sample, so a rise within the action is seen.

    Example:
        profiler = ActionProfiler()
        profiler.start_session()

        with profiler.profile_action("click", "btn_submit") as profile:
            # Execute action
            do_something()
            # Track phase
            profile.phases["find"] = 0.01

        session = profiler.end_session()
    """

    def __init__(
        self,
        sample_interval: float = 0.001,  # 1ms
        enable_memory: bool = True,
        enable_cpu: bool = True,
        enable_stack_sampling: bool = False,
    ) -> None:
        """Initialize the profiler.

        Args:
            sample_interval: Interval for stack sampling in seconds (if enabled)
            enable_memory: Track memory usage
            enable_cpu: Track CPU time
            enable_stack_sampling: Sample call stacks for flame graphs (expensive)
        """
        if not 0 < sample_interval <= threading.TIMEOUT_MAX:
            raise ValueError("sample_interval must be a positive number of seconds")

        self.sample_interval = sample_interval
        self.enable_memory = enable_memory
        self.enable_cpu = enable_cpu
        self.enable_stack_sampling = enable_stack_sampling

        self._session_id: str | None = None
        self._session_start: float | None = None
        self._profiles: list[ActionProfile] = []
        self._action_numbers = itertools.count()
        self._process = psutil.Process()
        # The frames of the sampled actions that are open in each thread
        self._open = threading.local()
        # The CPU time of the samplers is the process's, but not the actions'
        self._samplers: set[StackSampler] = set()
        self._ended_sampler_cpu = 0.0
        # Reentrant: garbage collection can end an action while the lock is held
        self._sampler_lock = threading.RLock()

    def _sampler_cpu(self) -> float:
        """Get the CPU time that the samplers have used so far."""
        with self._sampler_lock:
            # A copy, which an action that ends meanwhile cannot change
            running = sum(sampler.cpu_time for sampler in list(self._samplers))
            return self._ended_sampler_cpu + running

    def start_session(self) -> str:
        """Start a new profiling session.

        Returns:
            Session ID
        """
        if self._session_id is not None:
            raise RuntimeError("Session already started. End current session first.")

        self._session_id = str(uuid.uuid4())
        self._session_start = time.perf_counter()
        self._profiles = []
        self._action_numbers = itertools.count()
        return self._session_id

    @contextmanager
    def profile_action(
        self, action_type: str, action_id: str | None = None
    ) -> Iterator[ActionProfile]:
        """Profile a single action execution.

        Usage:
            with profiler.profile_action("click", "btn_submit") as profile:
                # Execute action
                element.click()
                # Optionally add phase timing
                profile.phases["find"] = 0.01
                profile.phases["move"] = 0.02

        Args:
            action_type: Type of action (e.g., "click", "type", "scroll")
            action_id: Optional identifier for the specific action

        Yields:
            ActionProfile that can be updated during execution
        """
        if self._session_id is None:
            raise RuntimeError("No active session. Call start_session() first.")

        # The reports and the JSON file need text
        action_type = str(action_type)
        # Count the started actions: several can run at once, in threads or nested
        number = next(self._action_numbers)
        if action_id is None:
            action_id = f"{action_type}_{number}"
        action_id = str(action_id)

        # Initial measurements
        start_time = time.perf_counter()
        start_cpu = time.process_time() if self.enable_cpu else 0.0

        memory_before = 0
        peak_memory = 0

        if self.enable_memory:
            mem_info = self._process.memory_info()
            memory_before = mem_info.rss
            peak_memory = memory_before

        # Create profile object
        profile = ActionProfile(
            action_type=action_type,
            action_id=action_id,
            start_time=start_time,
            end_time=0.0,  # Will be set later
            duration=0.0,  # Will be calculated
            cpu_time=0.0,  # Will be calculated
            memory_before=memory_before,
            memory_after=0,  # Will be set later
            memory_delta=0,  # Will be calculated
            peak_memory=peak_memory,
            phases={},
            stack_samples=[],
        )

        sampler = None
        anchor = None
        open_frames: list[FrameType] = []
        sampler_cpu = self._sampler_cpu()
        if self.enable_stack_sampling:
            anchor = _statement_frame(sys._getframe(1))
            if not hasattr(self._open, "frames"):
                self._open.frames = []
            # Kept: the action may end in another thread
            open_frames = self._open.frames
            # Nested if the frame of an open action is on the stack. It is not for the
            # action of another coroutine, which is suspended.
            outer: FrameType | None = anchor
            while outer and outer not in open_frames:
                outer = outer.f_back
            profile.nested = outer is not None
            sampler = StackSampler(
                anchor,
                action_type,
                self.sample_interval,
                self._process if self.enable_memory else None,
                # This function, which runs while the block is entered and left
                ignore=sys._getframe().f_code,
            )
            with self._sampler_lock:
                self._samplers.add(sampler)
            open_frames.append(anchor)

        try:
            # Yield profile for user code
            yield profile

            profile.success = True

        except BaseException as e:  # An exit or an interrupt ends the action too
            profile.success = False
            profile.error = str(e) or type(e).__name__
            raise

        finally:
            if sampler:
                sampler.request_stop()

            # Final measurements
            end_time = time.perf_counter()
            if sampler and anchor:
                sampler.stop()
                with self._sampler_lock:
                    self._samplers.discard(sampler)
                    self._ended_sampler_cpu += sampler.cpu_time
                open_frames.remove(anchor)
            end_cpu = time.process_time() if self.enable_cpu else 0.0

            profile.end_time = end_time
            profile.duration = end_time - start_time
            if self.enable_cpu:
                used = end_cpu - start_cpu - (self._sampler_cpu() - sampler_cpu)
                profile.cpu_time = max(used, 0.0)

            # A failed action used memory too
            if self.enable_memory:
                memory_after = self._process.memory_info().rss
                profile.memory_after = memory_after
                profile.memory_delta = memory_after - memory_before
                profile.peak_memory = max(memory_before, memory_after)

            if sampler:
                profile.stack_samples = sampler.samples
                profile.peak_memory = max(profile.peak_memory, sampler.peak_memory)

            # Store profile
            self._profiles.append(profile)

    def end_session(self) -> ProfilingSession:
        """End the current session and get results.

        Returns:
            ProfilingSession with all collected profiles and summary
        """
        if self._session_id is None:
            raise RuntimeError("No active session to end.")

        if self._session_start is None:
            raise RuntimeError("Session start time not recorded.")

        session_end = time.perf_counter()

        profiles = self._profiles.copy()
        session = ProfilingSession(
            session_id=self._session_id,
            start_time=self._session_start,
            end_time=session_end,
            profiles=profiles,
            summary=self._summarize(profiles),
        )

        # Reset state
        self._session_id = None
        self._session_start = None
        self._profiles = []

        return session

    def get_summary(self) -> dict[str, Any]:
        """Get summary statistics for current session.

        Returns:
            Dictionary with summary metrics
        """
        # A copy, because other threads may add actions in the meantime
        return self._summarize(self._profiles.copy())

    @staticmethod
    def _summarize(profiles: list[ActionProfile]) -> dict[str, Any]:
        """Calculate the summary of a list that no longer changes."""
        if not profiles:
            return {
                "total_actions": 0,
                "total_duration": 0.0,
                "total_cpu_time": 0.0,
                "total_memory_delta": 0,
                "successful_actions": 0,
                "failed_actions": 0,
            }

        total_duration = sum(p.duration for p in profiles)
        total_cpu_time = sum(p.cpu_time for p in profiles)
        total_memory_delta = sum(p.memory_delta for p in profiles)
        successful = sum(1 for p in profiles if p.success)
        failed = sum(1 for p in profiles if not p.success)

        durations = [p.duration for p in profiles]
        avg_duration = total_duration / len(profiles)
        min_duration = min(durations)
        max_duration = max(durations)

        return {
            "total_actions": len(profiles),
            "total_duration": total_duration,
            "total_cpu_time": total_cpu_time,
            "total_memory_delta": total_memory_delta,
            "avg_duration": avg_duration,
            "min_duration": min_duration,
            "max_duration": max_duration,
            "successful_actions": successful,
            "failed_actions": failed,
        }

    def generate_flame_graph(self, output_path: str, format: str = "svg") -> None:
        """Generate flame graph visualization.

        Args:
            output_path: Path to save the flame graph
            format: Output format ("svg" or "json" for speedscope)

        Raises:
            ValueError: If no stack samples available
            ImportError: If flame graph generation dependencies not available
        """
        all_samples = self.get_stack_samples()

        if not all_samples:
            raise ValueError(
                "No stack samples available. Enable stack sampling when creating profiler."
            )

        # Import flame graph generator
        from .flame_graph import generate_flame_graph

        generate_flame_graph(all_samples, output_path, format=format)

    def get_stack_samples(self) -> list[tuple[float, list[str]]]:
        """Get the stack samples of the current session, each moment once.

        Returns:
            (seconds, stack) of the actions that ran in no other action
        """
        return [
            sample
            for profile in self._profiles
            if not profile.nested
            for sample in profile.stack_samples
        ]

    def to_dict(self) -> dict[str, Any]:
        """Convert the current session to plain data, without the stack samples."""
        profiles = self._profiles.copy()
        return {
            "session_id": self._session_id,
            "session_start": self._session_start,
            "profiles": [
                {
                    "action_type": p.action_type,
                    "action_id": p.action_id,
                    "start_time": p.start_time,
                    "end_time": p.end_time,
                    "duration": p.duration,
                    "cpu_time": p.cpu_time,
                    "memory_before": p.memory_before,
                    "memory_after": p.memory_after,
                    "memory_delta": p.memory_delta,
                    "peak_memory": p.peak_memory,
                    "phases": {str(name): time for name, time in p.phases.items()},
                    "success": p.success,
                    "error": p.error,
                }
                for p in profiles
            ],
            "summary": self._summarize(profiles),
        }

    def export_to_json(self, output_path: str) -> None:
        """Export current profiles to JSON.

        Args:
            output_path: Path to save JSON file
        """
        import json

        with open(output_path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)
