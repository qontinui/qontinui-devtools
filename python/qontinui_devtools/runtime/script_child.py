"""Runs the script given to a profile or trace command, in a process of its own.

    python script_child.py REQUEST SCRIPT [ARGS...]

REQUEST is JSON: the ``tool`` to record with, its ``options``, and the ``result`` file.
The result holds what was recorded and the exit code of the script, which is the exit
code of this process too. Without a result, the process ended early: the script called
``os._exit``, or a signal ended it.

This file is run by path and imports the package only if the tool needs it, so that a
CPU profile shows the script and not the imports of the package.
"""

import json
import os
import runpy
import sys
import threading
import traceback
from collections.abc import Callable
from typing import Any


def _start_trace() -> Callable[[], Any]:
    from qontinui_devtools.runtime.script_tools import get_tracer
    from qontinui_devtools.runtime.trace_file import trace_to_dict

    tracer = get_tracer()
    return lambda: [trace_to_dict(trace) for trace in tracer.get_all_traces()]


def _start_action() -> Callable[[], Any]:
    from qontinui_devtools.runtime.script_tools import get_profiler

    return get_profiler().to_dict


def _start_memory(
    interval: float, min_samples: int, growth_threshold: float
) -> Callable[[], Any]:
    from qontinui_devtools.runtime import MemoryProfiler

    # The stored snapshots of tracemalloc would themselves look like a leak of tuples
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=interval)
    profiler.start()

    def collect() -> Any:
        try:
            profiler.take_snapshot()
        finally:
            profiler.stop()
        leaks = profiler.detect_leaks(min_samples, growth_threshold)
        return {
            "snapshots": [vars(snapshot) for snapshot in profiler.snapshots],
            "leaks": [vars(leak) for leak in leaks],
            "errors": profiler.sampling_errors,
        }

    return collect


def _start_nothing() -> Callable[[], Any]:
    return lambda: None


_TOOLS: dict[str, Callable[..., Callable[[], Any]]] = {
    "trace": _start_trace,
    "action": _start_action,
    "memory": _start_memory,
    "none": _start_nothing,
}


def _run(function: Callable[[], object]) -> tuple[int, object]:
    """Run a function of the script.

    Returns:
        The exit code Python would give a script that does this, and what the function
        leaves behind: its result, or the exception that ended it, which refers to the
        local variables of the script
    """
    try:
        return 0, function()
    except SystemExit as e:
        if e.code is None or e.code == 0:
            return 0, e
        if isinstance(e.code, int):
            # The system keeps 8 bits, which would turn 256 into a success
            return e.code & 0xFF or 1, e
        print(e.code, file=sys.stderr)
        return 1, e
    except BaseException as e:
        traceback.print_exc()
        return 130 if isinstance(e, KeyboardInterrupt) else 1, e


def _join_threads() -> None:
    """Wait for the threads that Python waits for before it exits."""
    while threads := [
        thread
        for thread in threading.enumerate()
        if thread is not threading.current_thread() and not thread.daemon
    ]:
        threads[0].join()


def main() -> None:
    """Run the script and save the result."""
    request = json.loads(sys.argv[1])
    script = sys.argv[2]

    # Python put the directory of this file first. The script needs its own there,
    # but only after the tool is imported, so that its modules cannot replace ours.
    if not sys.flags.safe_path:
        sys.path.pop(0)
    collect = _TOOLS[request["tool"]](**request["options"])
    if not sys.flags.safe_path:
        sys.path.insert(0, os.path.dirname(os.path.realpath(script)))
    sys.argv = sys.argv[2:]

    process = os.getpid()
    # Held until the end, because the last memory snapshot must still find the objects
    outcome = _run(lambda: runpy.run_path(script, run_name="__main__"))
    code = outcome[0]
    if os.getpid() != process:
        # A process the script forked reaches this point too
        sys.exit(code)
    code = _run(_join_threads)[0] or code

    content = json.dumps({"exit_code": code, "data": collect()}, default=str)
    partial = request["result"] + ".part"
    with open(partial, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(partial, request["result"])
    sys.exit(code)


if __name__ == "__main__":
    main()
