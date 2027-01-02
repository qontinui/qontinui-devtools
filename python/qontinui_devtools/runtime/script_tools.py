"""The tracer and the profiler that a script under a devtools command records with.

``trace events`` and ``profile action`` run a script and report what it recorded
here. Run without them, the same script works and its records are discarded with the
process.
"""

import sys
from functools import cache

from .action_profiler import ActionProfiler
from .event_tracer import EventTracer


@cache
def get_tracer() -> EventTracer:
    """Get the event tracer of this process.

    Example:
        >>> tracer = get_tracer()
        >>> tracer.start_trace("evt_001", "click")
        >>> tracer.checkpoint("evt_001", "executor_start")
        >>> tracer.complete_trace("evt_001")
    """
    # A tracer that evicts old events would make the reported totals wrong
    return EventTracer(max_traces=sys.maxsize)


@cache
def get_profiler() -> ActionProfiler:
    """Get the action profiler of this process, with its session already started.

    Do not end the session: that discards the recorded actions.

    Example:
        >>> with get_profiler().profile_action("click", "submit") as profile:
        ...     submit.click()
    """
    profiler = ActionProfiler()
    profiler.start_session()
    return profiler
