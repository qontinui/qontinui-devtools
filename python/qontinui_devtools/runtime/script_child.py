"""Runs the script given to a profile or trace command, in a process of its own.

    python script_child.py REQUEST SCRIPT [ARGS...]

REQUEST is JSON: the ``tool`` to record with, its ``options``, and the ``result`` file.

The script runs as ``__main__`` of this process, and Python ends it as usual: it prints
the error, waits for the threads, and calls the exit handlers. The last exit handler
saves what was recorded. Without a result, the process ended before that: the script
called ``os._exit``, or a signal ended it.

This file is run by path and imports the package only if the tool needs it, so that a
CPU profile shows the script and not the imports of the package.
"""

import atexit
import builtins
import json
import os
import sys
import time
import types
from collections.abc import Callable
from importlib.machinery import SourceFileLoader
from typing import Any

# Gets what a tool recorded, given the time at which the code of the script ended
Collect = Callable[[float], Any]


def _start_trace() -> Collect:
    from qontinui_devtools.runtime.script_tools import get_tracer
    from qontinui_devtools.runtime.trace_file import trace_to_dict

    tracer = get_tracer()
    return lambda _ended: [trace_to_dict(trace) for trace in tracer.get_all_traces()]


def _start_action(sample_stacks: bool = False) -> Collect:
    from qontinui_devtools.runtime.script_tools import get_profiler

    profiler = get_profiler()
    profiler.enable_stack_sampling = sample_stacks

    def collect(_ended: float) -> Any:
        data = profiler.to_dict()
        if sample_stacks:
            data["stack_samples"] = profiler.get_stack_samples()
        return data

    return collect


def _start_memory(
    interval: float, min_samples: int, growth_threshold: float
) -> Collect:
    from qontinui_devtools.runtime import MemoryProfiler

    # The stored snapshots of tracemalloc would themselves look like a leak of tuples
    profiler = MemoryProfiler(enable_tracemalloc=False, snapshot_interval=interval)
    profiler.start()

    def collect(ended: float) -> Any:
        # The variables of a function such as main() are gone when the code ends, and
        # threads can go on after it. So both parts are judged alone too. The snapshots
        # before and after the script would show what it creates once as growth.
        running = profiler.snapshots[1:]
        before = [snapshot for snapshot in running if snapshot.timestamp <= ended]
        try:
            profiler.take_snapshot()
        finally:
            profiler.stop()
        leaks: dict[str, dict[str, Any]] = {}
        for series in (running, before, running[len(before) :]):
            for leak in profiler.detect_leaks(
                min_samples, growth_threshold, snapshots=series
            ):
                leaks[leak.object_type] = vars(leak)
        return {
            "snapshots": [vars(snapshot) for snapshot in profiler.snapshots],
            "leaks": sorted(
                leaks.values(),
                key=lambda leak: (leak["confidence"], leak["growth_rate"]),
                reverse=True,
            ),
            # To rule a leak out takes enough snapshots before the code ended, or after
            # it while threads went on
            "samples": max(len(before), len(running) - len(before)),
            "errors": profiler.sampling_errors,
        }

    return collect


def _start_nothing() -> Collect:
    return lambda _ended: None


_TOOLS: dict[str, Callable[..., Collect]] = {
    "trace": _start_trace,
    "action": _start_action,
    "memory": _start_memory,
    "none": _start_nothing,
}


def _exit_code(error: BaseException) -> int:
    """Get the exit code with which Python ends after an error.

    Only for py-spy, which hides the exit code of this process.
    """
    if isinstance(error, KeyboardInterrupt):
        return 130
    if not isinstance(error, SystemExit):
        return 1
    if error.code is None:
        return 0
    return error.code & 0xFF if isinstance(error.code, int) else 1


def _save(result: str, process: int, outcome: dict[str, Any]) -> None:
    """Write the result file. It appears complete or not at all."""
    if os.getpid() != process:
        return  # A process that the script forked has the exit handlers too
    data = outcome["collect"](outcome["ended"])
    content = {"exit_code": outcome["exit_code"], "data": data}
    with open(result + ".part", "w", encoding="utf-8") as f:
        json.dump(content, f, default=str)
    os.replace(result + ".part", result)


def _prepare() -> tuple[SourceFileLoader, types.ModuleType, dict[str, Any]]:
    """Start the tool, and make this process look as if Python had started the script."""
    request = json.loads(sys.argv[1])
    for stream, original in request["streams"]:
        # py-spy writes to files that the command reads. The script does not.
        os.dup2(original, stream)
        os.close(original)
        if stream == 1:
            # Python chose the buffering for the file
            sys.stdout.reconfigure(line_buffering=sys.stdout.isatty())  # type: ignore[union-attr]

    # Python put the directory of this file first. The script needs its own there,
    # but only after the tool is imported, so that its modules cannot replace ours.
    if not sys.flags.safe_path:
        sys.path.pop(0)
    outcome = {
        "exit_code": 0,
        "ended": 0.0,
        "collect": _TOOLS[request["tool"]](**request["options"]),
    }
    atexit.register(_save, request["result"], os.getpid(), outcome)

    sys.argv = sys.argv[2:]
    path = os.path.abspath(sys.argv[0])
    if not sys.flags.safe_path:
        sys.path.insert(0, os.path.dirname(os.path.realpath(path)))
    loader = SourceFileLoader("__main__", path)
    module = types.ModuleType("__main__")
    vars(module).update(
        __file__=path, __loader__=loader, __cached__=None, __builtins__=builtins
    )
    if sys.version_info < (3, 14):
        vars(module)["__annotations__"] = {}
    sys.modules["__main__"] = module
    return loader, module, outcome


if __name__ == "__main__":
    _loader, _module, _outcome = _prepare()
    try:
        # At the top level, to add a single line to the tracebacks of the script
        exec(
            _loader.source_to_code(_loader.get_data(_loader.path), _loader.path),
            vars(_module),
        )
    except BaseException as _error:
        _outcome["exit_code"] = _exit_code(_error)
        raise
    finally:
        _outcome["ended"] = time.time()
