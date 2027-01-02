"""Samples the call stack and the memory of a thread while it runs a block of code."""

import os
import sys
import threading
import time
from types import CodeType, FrameType

import psutil


def _label(frame: FrameType) -> str:
    """Name a frame by its function and the file that holds it."""
    code = frame.f_code
    return f"{code.co_qualname} ({os.path.basename(code.co_filename)})"


class StackSampler:
    """Record what one thread is doing below one of its frames.

    A thread that computes lets another one run only every ``sys.getswitchinterval()``
    seconds (5 ms by default), so a shorter interval gives no more samples then.
    """

    def __init__(
        self,
        anchor: FrameType,
        root: str,
        interval: float,
        process: psutil.Process | None = None,
        ignore: CodeType | None = None,
    ) -> None:
        """Start sampling the calling thread.

        Args:
            anchor: The frame of this thread that the recorded stacks start from
            root: The first entry of every recorded stack, above the anchor
            interval: Seconds between two samples
            process: The process whose resident memory to read with each sample
            ignore: Take no stack while this code runs below the anchor
        """
        # Samples as (seconds, stack), the outermost entry of a stack first. The seconds
        # are those since the sample before: a sleeping thread is sampled more often
        # than a computing one, so the number of samples does not measure time.
        self.samples: list[tuple[float, list[str]]] = []
        # The CPU time that the sampler itself used, up to its latest sample
        self.cpu_time = 0.0
        # Every distinct stack once, to keep long actions small
        self._stacks: dict[tuple[str, ...], list[str]] = {}
        # The largest resident memory seen, in bytes
        self.peak_memory = 0
        self._anchor: FrameType | None = anchor
        self._root = root
        self._interval = interval
        self._process = process
        self._ignore = ignore
        self._thread_id = threading.get_ident()
        self._stopped = threading.Event()
        self._last = time.perf_counter()
        self._thread = threading.Thread(
            target=self._run, name="stack-sampler", daemon=True
        )
        self._thread.start()

    def request_stop(self) -> None:
        """Record no further samples. Does not wait, so it can be timed around."""
        self._stopped.set()

    def stop(self) -> None:
        """Stop sampling and wait for the sampler to end.

        Garbage collection can close a generator that holds an action at any time: when
        the interpreter shuts down, which freezes the sampler, or in the sampler
        itself. There is nothing to wait for then.
        """
        self._stopped.set()
        if not sys.is_finalizing() and threading.current_thread() is not self._thread:
            self._thread.join()
        # The frame would keep its local variables alive
        self._anchor = None

    def _run(self) -> None:
        """Take samples until stopped. Runs in the sampler thread."""
        while not self._stopped.wait(self._interval):
            stack = self._stack()
            memory = self._process.memory_info().rss if self._process else 0
            if self._stopped.is_set():
                break  # The block ended while this sample was taken
            self.peak_memory = max(self.peak_memory, memory)
            now = time.perf_counter()
            if stack:
                stack = self._stacks.setdefault(tuple(stack), stack)
                self.samples.append((now - self._last, stack))
            # Also without a stack: that time belongs to no later sample
            self._last = now
            self.cpu_time = time.thread_time()
        self.cpu_time = time.thread_time()

    def _stack(self) -> list[str] | None:
        """Get the stack of the sampled thread from the anchor inwards.

        Returns None if the thread is not below the anchor, as when a coroutine that
        holds the anchor is suspended, or if the ignored code is running.
        """
        frame = sys._current_frames().get(self._thread_id)
        stack: list[str] = []
        while frame is not None:
            if frame.f_code is self._ignore:
                return None
            stack.append(_label(frame))
            if frame is self._anchor:
                stack.append(self._root)
                stack.reverse()
                return stack
            frame = frame.f_back
        return None
