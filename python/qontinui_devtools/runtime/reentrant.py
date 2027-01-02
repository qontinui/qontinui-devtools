"""Waiting in code that a signal handler or a finalizer can interrupt.

Both run in the middle of a thread's work. A handler that waits for what this thread
holds, or is about to do, waits for ever.
"""

import sys
import threading
from contextlib import suppress
from typing import Any

# The modules whose threads may wait for what a call to either of them holds
_TOOLS = {f"{__package__}.{name}" for name in ("memory_profiler", "metrics_collector")}


def interrupts_a_tool() -> bool:
    """Whether the function that calls this was called in the middle of a tool's work.

    That is so in a handler or a finalizer that interrupts the work, and in the thread of
    the tool itself. It must not wait then. The stack tells it for every lock of every
    instance, and also while the thread waits for another one.
    """
    frame = sys._getframe(1).f_back
    while frame is not None:
        if frame.f_globals.get("__name__") in _TOOLS:
            return True
        frame = frame.f_back
    return False


def is_held_here(lock: Any) -> bool:
    """Whether this thread holds a reentrant lock. Conditions ask it in the same way."""
    return bool(lock._is_owned())


class ReentrantEvent:
    """A ``threading.Event`` that cannot be cleared, and that a handler can use while it
    interrupts a use of it. The lock inside ``threading.Event`` is not reentrant.
    """

    def __init__(self) -> None:
        self._flag = False
        # Locked until the event happens. Each thread that waited then opens it again.
        self._gate = threading.Lock()
        self._gate.acquire()

    def is_set(self) -> bool:
        """Whether the event has happened."""
        return self._flag

    def set(self) -> None:
        """Let the event happen, and wake every thread that waits for it."""
        self._flag = True
        self._open()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the event, or for ``timeout`` seconds. Returns whether it happened."""
        if not self._flag:
            limit = -1 if timeout is None else max(timeout, 0)
            if self._gate.acquire(timeout=limit):
                self._open()
        return self._flag

    def _open(self) -> None:
        with suppress(RuntimeError):  # Open already
            self._gate.release()
