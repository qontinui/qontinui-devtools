"""The ``profile`` and ``trace`` command groups.

Each command that takes a script runs it in a process of its own, started by
``runtime/script_child.py``. The exit code is 0 only if the script succeeded and the
tool recorded something. It is the script's own exit code if the script failed, and 1
if the tool failed.
"""

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NoReturn

import click
import psutil
from rich.console import Console
from rich.markup import escape
from rich.table import Column, Table

from .runtime import (
    ActionProfile,
    EventTracer,
    MemoryLeak,
    MemorySnapshot,
    PerformanceMetrics,
    calculate_action_type_metrics,
    calculate_metrics,
    calculate_phase_metrics,
    classify_leak_severity,
    detect_anomalies,
    export_chrome_trace,
    export_timeline_html,
    format_duration,
    format_memory,
    generate_html_report,
    generate_latency_report,
    load_traces,
    save_traces,
    suggest_fixes,
)
from .runtime.flame_graph import generate_flame_graph, get_hot_paths
from .runtime.memory_viz import REPORT_PLOTS
from .runtime.trace_file import trace_from_dict

# The names in a trace may contain ":100:", which is not an emoji
console = Console(emoji=False)

_CHILD = Path(__file__).parent / "runtime" / "script_child.py"

# The first version that can read Python 3.14. Keep it equal to that in pyproject.toml.
_MIN_PY_SPY = (0, 4, 2)


def _printable(text: str) -> str:
    """Replace control characters, which could change the terminal, but keep the lines."""
    return re.sub(
        r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", lambda found: repr(found[0])[1:-1], text
    )


def _text(text: str) -> str:
    """Make text from a script or a file safe to print in a styled line."""
    return escape(_printable(text))


def _fail(message: str, exit_code: int = 1) -> NoReturn:
    """Print an error and end the command."""
    console.print(f"[red]Error:[/red] {_text(message)}", soft_wrap=True)
    sys.exit(exit_code)


def _fail_if_script_failed(script: str, exit_code: int) -> None:
    """End the command with the script's exit code, unless the script succeeded."""
    if exit_code:
        _fail(f"{script} failed with exit code {exit_code}", exit_code)


def _positive(
    _context: click.Context, parameter: click.Parameter, value: float | None
) -> float | None:
    """Check that an option is a positive, finite number."""
    if value is not None and not (value > 0 and math.isfinite(value)):
        raise click.BadParameter("must be a positive number", param=parameter)
    return value


def _check_outputs(source: str | None, *outputs: str | None) -> None:
    """Check the files to write before doing the work, and protect the source file."""
    used = [Path(source).resolve()] if source else []
    for output in filter(None, outputs):
        path = Path(output).resolve()
        if path in used:
            _fail(f"{output} is already used as another file of this command")
        if not path.parent.is_dir():
            _fail(f"The directory of {output} does not exist")
        used.append(path)


def _save(label: str, output: str, write: Callable[[str], object]) -> None:
    """Write an output file and say so."""
    try:
        write(output)
    except Exception as e:  # The libraries that draw a report raise many types
        _fail(f"Could not write {output}: {e}")
    console.print(
        f"[green][OK][/green] {label} saved to: {_text(output)}", soft_wrap=True
    )


@contextmanager
def _terminable() -> Iterator[None]:
    """Turn SIGTERM into an exit, so that the script and the temporary files go too."""

    def end(_number: int, _frame: Any) -> NoReturn:
        sys.exit(128 + signal.SIGTERM)

    previous = signal.signal(signal.SIGTERM, end)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _kill(process: subprocess.Popen[bytes]) -> None:
    """Kill a process and all it started. py-spy alone would leave the script behind."""
    with suppress(psutil.NoSuchProcess):
        for descendant in psutil.Process(process.pid).children(recursive=True):
            with suppress(psutil.NoSuchProcess):
                descendant.kill()
    process.kill()


def _execute(command: list[str], **options: Any) -> tuple[int, bool]:
    """Run a command to its end.

    Returns:
        Its exit code, or 128 + N after signal N, and whether Ctrl+C was pressed
    """
    sys.stdout.flush()
    interrupted = False
    with _terminable(), subprocess.Popen(command, **options) as process:
        try:
            try:
                code = process.wait()
            except KeyboardInterrupt:
                # Ctrl+C reached the command too. Let it save what it recorded.
                interrupted = True
                code = process.wait()
        except BaseException:
            _kill(process)
            raise
    return 128 - code if code < 0 else code, interrupted


def _child_command(
    tool: str,
    result: Path,
    script: str,
    script_args: tuple[str, ...],
    options: dict[str, Any],
    streams: list[tuple[int, int]],
) -> list[str]:
    """Build the command that runs a script under a tool.

    ``streams`` pairs a standard stream with the file descriptor to restore it from.
    """
    request = {
        "tool": tool,
        "options": options,
        "result": str(result),
        "streams": streams,
    }
    return [sys.executable, str(_CHILD), json.dumps(request), script, *script_args]


def _check_source(script: str) -> None:
    """Refuse a script that is not source code, which is all that the child can run."""
    if zipfile.is_zipfile(script) or script.endswith(".pyc"):
        _fail(
            f"{script} is a zip application or compiled code. "
            "Only the source code of a script can be profiled"
        )


def _run_script(
    tool: str, script: str, script_args: tuple[str, ...], **options: Any
) -> tuple[int, Any]:
    """Run a script under a tool. Return its exit code and what the tool recorded."""
    _check_source(script)
    console.print(f"[bold cyan]Running[/bold cyan] {_text(script)}", soft_wrap=True)
    with TemporaryDirectory(prefix="qontinui-devtools-") as folder:
        result = Path(folder) / "result.json"
        # The exit code is that of the process: a script can fail as late as in an
        # exit handler, after the tool saved the result
        code, _ = _execute(
            _child_command(tool, result, script, script_args, options, streams=[])
        )
        if not result.exists():
            _fail(
                f"The process of {script} ended early, with exit code {code}. "
                "Nothing was recorded.",
                code or 1,
            )
        return code, json.loads(result.read_bytes())["data"]


def _script_arguments(command: Callable[..., None]) -> Callable[..., None]:
    """Add the script and its arguments to a command."""
    command = click.argument("script_args", nargs=-1)(command)
    return click.argument("script", type=click.Path(exists=True, dir_okay=False))(
        command
    )


_OUTPUT = click.Path(dir_okay=False, writable=True)


@click.group()
def profile() -> None:
    """Performance profiling commands.

    Each command runs a Python script to its end and profiles it. Put the script's own
    options after "--". Press Ctrl+C to stop the script and keep what was recorded.

    The exit code is the script's own if the script fails, and 1 if nothing could be
    profiled. What was recorded before the script failed is still shown and saved.
    """


def _find_py_spy() -> str:
    """Find py-spy, first in the environment that runs this command."""
    places = [sysconfig.get_path("scripts"), os.environ.get("PATH", os.defpath)]
    py_spy = shutil.which("py-spy", path=os.pathsep.join(places))
    if py_spy is None:
        _fail("py-spy is not installed. Install it with: pip install 'py-spy>=0.4.2'")
    return py_spy


@profile.command("cpu")
@click.argument("target")
@click.argument("script_args", nargs=-1)
@click.option(
    "--duration",
    type=click.IntRange(min=1),
    help="Seconds to profile. A script that runs longer is stopped. "
    "Default: until the script ends, or 10 for a process.",
)
@click.option(
    "--output", type=_OUTPUT, required=True, help="SVG flame graph to write"
)
def profile_cpu(
    target: str, script_args: tuple[str, ...], duration: int | None, output: str
) -> None:
    """Draw a flame graph of a script, or of a running process given as pid:NUMBER.

    Uses py-spy, which starts the script and needs the permission to trace it. Linux
    gives that by default, unless a container or kernel.yama.ptrace_scope 2 or 3 forbids
    it. macOS gives it only to root. For a running process, Linux also needs root, or
    ptrace_scope 0 and a process of your own.

    py-spy hides how the process of the script ended. The exit code is the one the
    script asked for, or 1 after an uncaught error. A later failure, such as a crash
    while Python shuts down, is not seen.

    Examples:

        qontinui-devtools profile cpu script.py --output profile.svg

        qontinui-devtools profile cpu pid:1234 --duration 30 --output profile.svg
    """
    py_spy = _find_py_spy()
    if target.startswith("pid:"):
        if script_args:
            raise click.UsageError("A process takes no script arguments")
        _profile_process(py_spy, target.removeprefix("pid:"), duration or 10, output)
    else:
        _profile_script(py_spy, target, script_args, duration, output)


def _check_py_spy_version(py_spy: str) -> None:
    """Refuse a py-spy that cannot read every Python that this package supports.

    The one this package installs can, but another one may be found on PATH. The error of
    an old one depends on when the script ends, and can claim that no process is running.
    """
    try:
        answer = subprocess.run([py_spy, "--version"], capture_output=True, text=True)
    except OSError as e:
        _fail(f"Could not start py-spy: {e}")
    version = re.match(r"py-spy (\d+)\.(\d+)\.(\d+)", answer.stdout)
    if version and tuple(map(int, version.groups())) < _MIN_PY_SPY:
        needed = ".".join(map(str, _MIN_PY_SPY))
        _fail(
            f"{py_spy} is {answer.stdout.strip()}. "
            f"Profiling a script needs version {needed} or newer"
        )


@dataclass
class _Recording:
    """What py-spy did."""

    succeeded: bool
    said: str
    interrupted: bool

    @property
    def denied(self) -> bool:
        """Tell if py-spy may not trace. The words depend on when it finds out."""
        denial = r"permission denied|operation not permitted"
        return re.search(denial, self.said, re.IGNORECASE) is not None


def _record(
    py_spy: str, duration: int | None, graph: Path, target: list[str], **options: Any
) -> _Recording:
    """Run py-spy. It writes to a file, because what it says decides what happened."""
    limit = ["--duration", str(duration)] if duration else []
    command = [py_spy, "record", "--output", str(graph), *limit, *target]
    log = graph.with_suffix(".log")
    with log.open("wb") as output:
        try:
            code, interrupted = _execute(
                command, stdout=output, stderr=subprocess.STDOUT, **options
            )
        except OSError as e:
            _fail(f"Could not start py-spy: {e}")
    said = log.read_text(encoding="utf-8", errors="replace")
    return _Recording(code == 0 and graph.exists(), said, interrupted)


def _fail_as_py_spy(recording: _Recording) -> NoReturn:
    """End the command with the error of py-spy."""
    hint = (
        " See the permissions in: qontinui-devtools profile cpu --help"
        if recording.denied
        else ""
    )
    error = recording.said.partition("Stack backtrace:")[0].strip()
    _fail(f"py-spy recorded no profile. It says: {error}{hint}")


def _profile_process(py_spy: str, pid: str, duration: int, output: str) -> None:
    """Profile a running process for a number of seconds."""
    if not (pid.isascii() and pid.isdigit()):
        _fail(f"'{pid}' is not a process id")
    try:
        exists = psutil.pid_exists(int(pid))
    except (OverflowError, ValueError):  # Too large for a process id
        exists = False
    if not exists:
        _fail(f"There is no process with id {pid}")
    _check_outputs(None, output)
    console.print(f"[bold cyan]Profiling[/bold cyan] process {pid}")
    with TemporaryDirectory(prefix="qontinui-devtools-") as folder:
        graph = Path(folder) / "profile.svg"
        recording = _record(py_spy, duration, graph, ["--pid", pid])
        if not recording.succeeded:
            _fail_as_py_spy(recording)
        _save("Flame graph", output, lambda path: shutil.copyfile(graph, path))


def _profile_script(
    py_spy: str,
    script: str,
    script_args: tuple[str, ...],
    duration: int | None,
    output: str,
) -> None:
    """Profile a script until it ends or the duration is over."""
    if not Path(script).is_file():
        _fail(f"There is no script {script}. Write a process as pid:NUMBER")
    _check_outputs(script, output)
    _check_source(script)
    _check_py_spy_version(py_spy)
    console.print(f"[bold cyan]Profiling[/bold cyan] {_text(script)}", soft_wrap=True)
    with TemporaryDirectory(prefix="qontinui-devtools-") as folder:
        graph = Path(folder) / "profile.svg"
        result = Path(folder) / "result.json"
        with _own_streams() as streams:
            child = _child_command("none", result, script, script_args, {}, streams)
            recording = _record(
                py_spy,
                duration,
                graph,
                ["--", *child],
                pass_fds=[original for _, original in streams],
            )
        if not streams:
            click.echo(recording.said)
        if recording.succeeded:
            _save("Flame graph", output, lambda path: shutil.copyfile(graph, path))

        # py-spy succeeds even if the script fails, so the child reports the exit code
        if result.exists():
            _fail_if_script_failed(script, json.loads(result.read_bytes())["exit_code"])
        if recording.interrupted:
            # After Ctrl+C, py-spy does not wait for the child
            _fail(f"{script} was stopped with Ctrl+C", 130)
        ended = "process exited" in recording.said
        if not result.exists() and (ended or (recording.succeeded and not duration)):
            _fail(f"The process of {script} ended early. py-spy hides its exit code")
        if not recording.succeeded:
            if result.exists() and not recording.denied:
                _fail(
                    f"{script} succeeded, but there is no profile. It ended too soon, "
                    "or used the CPU too little, for py-spy to see it at work, or py-spy "
                    "may not trace it. See: qontinui-devtools profile cpu --help"
                )
            _fail_as_py_spy(recording)
        if not result.exists():
            console.print(f"Stopped the script after {duration} seconds")


@contextmanager
def _own_streams() -> Iterator[list[tuple[int, int]]]:
    """Duplicate the output streams of this command, for the script under py-spy.

    Windows cannot hand them over. The command shows the output at the end there.
    """
    if os.name != "posix":
        yield []
        return
    sys.stdout.flush()
    streams = [(stream, os.dup(stream)) for stream in (1, 2)]
    try:
        yield streams
    finally:
        for _, original in streams:
            os.close(original)


@profile.command("memory")
@_script_arguments
@click.option(
    "--interval",
    default=5.0,
    callback=_positive,
    help="Seconds between snapshots (default: 5)",
)
@click.option("--output", type=_OUTPUT, help="HTML report to write")
@click.option(
    "--plot-dir",
    type=click.Path(file_okay=False),
    help="Directory to save the plots of the report in as PNG files",
)
@click.option(
    "--min-samples",
    default=3,
    type=click.IntRange(min=2),
    help="Snapshots of the running script that leak detection needs (default: 3)",
)
@click.option(
    "--growth-threshold",
    default=10.0,
    callback=_positive,
    help="Growth in objects per second that counts as a leak (default: 10)",
)
def profile_memory(
    script: str,
    script_args: tuple[str, ...],
    interval: float,
    output: str | None,
    plot_dir: str | None,
    min_samples: int,
    growth_threshold: float,
) -> None:
    """Profile the memory of a script and detect leaks.

    Takes a snapshot before the script, at every interval while it runs, and after it.
    Reports the types whose number of objects keeps growing. A detected leak does not
    change the exit code. A failed snapshot does, and so does a script that runs for
    fewer intervals than leak detection needs snapshots.

    Examples:

        qontinui-devtools profile memory script.py

        qontinui-devtools profile memory script.py --interval 1 --output memory.html
    """
    _check_outputs(script, output)
    if plot_dir:
        if not output:
            raise click.UsageError("--plot-dir needs --output")
        for _, name, _ in REPORT_PLOTS:
            if (Path(plot_dir) / name).exists():
                _fail(f"{Path(plot_dir) / name} already exists")

    exit_code, data = _run_script(
        "memory",
        script,
        script_args,
        interval=interval,
        min_samples=min_samples,
        growth_threshold=growth_threshold,
    )
    snapshots = [MemorySnapshot(**snapshot) for snapshot in data["snapshots"]]
    leaks = [MemoryLeak(**leak) for leak in data["leaks"]]
    enough = bool(leaks) or data["samples"] >= min_samples

    first, last = snapshots[0], snapshots[-1]
    console.print(f"Snapshots: {len(snapshots)}")
    console.print(
        f"Memory: {first.total_mb:.1f} MB -> {last.total_mb:.1f} MB "
        f"({last.total_mb - first.total_mb:+.1f} MB)"
    )
    if leaks:
        _print_leaks(leaks)
    elif enough:
        console.print("[green][OK][/green] No memory leaks detected")

    if output and enough:
        _save(
            "Report",
            output,
            lambda path: generate_html_report(snapshots, leaks, path, plot_dir),
        )

    _fail_if_script_failed(script, exit_code)
    if data["errors"]:
        _fail(f"{len(data['errors'])} snapshots failed, the last with: {data['errors'][-1]}")
    if not enough:
        _fail(
            f"Leak detection needs {min_samples} snapshots while the script runs, and "
            f"there are {data['samples']}. Use a shorter --interval"
        )


def _print_leaks(leaks: list[MemoryLeak]) -> None:
    """Print the detected leaks, with suggestions."""
    console.print(f"[red][WARN][/red] Detected {len(leaks)} potential memory leaks:")
    colors = {"critical": "red", "high": "orange1", "medium": "yellow", "low": "blue"}
    for i, leak in enumerate(leaks[:10], 1):
        severity = classify_leak_severity(
            leak.count_increase, leak.size_increase_mb, leak.growth_rate
        )
        color = colors.get(severity, "white")
        console.print(f"  [{color}]{i}. {_text(leak.object_type)}[/{color}] ({severity})")
        console.print(f"     Growth: +{leak.count_increase:,} objects")
        console.print(f"     Size: +{leak.size_increase_mb:.2f} MB (estimate)")
        console.print(f"     Rate: {leak.growth_rate:.1f} obj/s")
        console.print(f"     Confidence: {leak.confidence:.1%}")
        for fix in suggest_fixes(leak.object_type)[:2]:
            console.print(f"       • {_text(fix)}")


@profile.command("action")
@_script_arguments
@click.option("--output", type=_OUTPUT, help="JSON file to write")
@click.option(
    "--flame-graph",
    type=_OUTPUT,
    help="Flame graph of the call stacks within the actions. A name that ends in "
    ".json gives a file for speedscope, any other an SVG",
)
def profile_actions(
    script: str,
    script_args: tuple[str, ...],
    output: str | None,
    flame_graph: str | None,
) -> None:
    """Measure the time, CPU and memory of the actions a script performs.

    The script marks its actions with the profiler of this command:

    \b
        from qontinui_devtools.runtime import get_profiler
        with get_profiler().profile_action("click", "submit") as action:
            submit.click()
            action.phases["find"] = 0.01  # optional, in seconds

    It is an error if the script marks none. Actions in processes that the script
    starts are not seen.

    With --flame-graph, the thread of each action is sampled while the action runs,
    about every 5 ms if it computes, and the peak memory is read with every sample. An
    action shorter than that may get no sample. The call paths that took the most time
    are printed too.

    Examples:

        qontinui-devtools profile action workflow.py --output profile.json

        qontinui-devtools profile action workflow.py --flame-graph actions.svg
    """
    _check_outputs(script, output, flame_graph)
    exit_code, data = _run_script(
        "action", script, script_args, sample_stacks=flame_graph is not None
    )
    samples = data.pop("stack_samples", [])
    profiles = [ActionProfile(**action) for action in data["profiles"]]
    if not profiles:
        _fail_if_script_failed(script, exit_code)
        _fail(
            f"{script} performed no action. Mark actions with "
            "qontinui_devtools.runtime.get_profiler().profile_action()"
        )

    _print_action_metrics(profiles)
    if samples:
        _print_hot_paths(samples)
    if output:
        text = json.dumps(data, indent=2)
        _save("Profile", output, lambda path: Path(path).write_text(text))
    if flame_graph and samples:
        form = "json" if flame_graph.endswith(".json") else "svg"
        _save(
            "Flame graph",
            flame_graph,
            lambda path: generate_flame_graph(samples, path, format=form),
        )
    _fail_if_script_failed(script, exit_code)
    if flame_graph and not samples:
        _fail(
            "There is no flame graph. No action ran long enough to be sampled "
            "outside a suspended coroutine or generator"
        )


def _print_action_metrics(profiles: list[ActionProfile]) -> None:
    """Print the summary, the phases and the action types of a profile."""
    metrics = calculate_metrics(profiles)
    console.print(_summary_table(metrics))

    console.print("[bold]Slowest Actions:[/bold]")
    for action_id, duration in metrics.slowest_actions[:5]:
        console.print(f"  • {_text(action_id)}: {format_duration(duration)}")

    phases = calculate_phase_metrics(profiles)
    if phases:
        table = Table("Phase", "Count", "Avg", "Min", "Max", "P95", title="Phases")
        for name, phase in phases.items():
            times = [format_duration(phase[key]) for key in ("avg", "min", "max", "p95")]
            table.add_row(_text(name), str(int(phase["count"])), *times)
        console.print(table)

    types = calculate_action_type_metrics(profiles)
    if len(types) > 1:
        table = Table("Type", "Count", "Avg", "Total", title="Action Types")
        for name, of_type in types.items():
            table.add_row(
                _text(name),
                str(of_type.total_actions),
                format_duration(of_type.avg_duration),
                format_duration(of_type.total_duration),
            )
        console.print(table)


def _print_hot_paths(samples: list[tuple[float, list[str]]]) -> None:
    """Print the call paths within the actions that took the most time."""
    # The type of the action and the innermost calls say where the time goes. Cut before
    # adding up, so that no two rows look the same.
    short = [
        (seconds, [stack[0], "...", *stack[-3:]] if len(stack) > 4 else stack)
        for seconds, stack in samples
    ]
    # A long name goes on to the next line: its end says which function it is
    path = Column("Call Path", overflow="fold")
    table = Table("Time", "Share", path, title="Hot Paths")
    for stack, seconds, percentage in get_hot_paths(short, top_n=5):
        table.add_row(
            format_duration(seconds), f"{percentage:.1f}%", _text(" > ".join(stack))
        )
    console.print(table)


def _summary_table(metrics: PerformanceMetrics) -> Table:
    """Build the summary table of an action profile."""
    table = Table("Metric", "Value", title="Performance Summary")
    table.add_row("Total Actions", str(metrics.total_actions))
    table.add_row("Failed Actions", str(metrics.failed_actions))
    table.add_row("Total Duration", format_duration(metrics.total_duration))
    table.add_row("Avg Duration", format_duration(metrics.avg_duration))
    table.add_row("Min Duration", format_duration(metrics.min_duration))
    table.add_row("Max Duration", format_duration(metrics.max_duration))
    table.add_row("P50 (Median)", format_duration(metrics.p50_duration))
    table.add_row("P95", format_duration(metrics.p95_duration))
    table.add_row("P99", format_duration(metrics.p99_duration))
    table.add_row("Total CPU Time", format_duration(metrics.total_cpu_time))
    table.add_row("CPU Utilization", f"{metrics.cpu_utilization * 100:.1f}%")
    table.add_row("Total Memory Delta", format_memory(metrics.total_memory_delta))
    table.add_row("Peak Memory", format_memory(metrics.peak_memory))
    table.add_row("Actions/sec", f"{metrics.actions_per_second:.2f}")
    table.add_row("Success Rate", f"{metrics.success_rate * 100:.1f}%")
    return table


@click.group()
def trace() -> None:
    """Event tracing commands.

    "trace events" records the events of a script in a file. "trace analyze" and
    "trace report" read that file.
    """


@trace.command("events")
@_script_arguments
@click.option(
    "--output", type=_OUTPUT, help='File for "trace analyze" and "trace report"'
)
@click.option("--timeline", type=_OUTPUT, help="Chrome trace file to write")
@click.option("--html", type=_OUTPUT, help="HTML timeline to write")
def trace_events(
    script: str,
    script_args: tuple[str, ...],
    output: str | None,
    timeline: str | None,
    html: str | None,
) -> None:
    """Run a script and trace the events it reports.

    The script reports its events to the tracer of this command:

    \b
        from qontinui_devtools.runtime import get_tracer
        tracer = get_tracer()
        tracer.start_trace("evt_1", "click")
        tracer.checkpoint("evt_1", "executor_start")
        tracer.complete_trace("evt_1")

    It is an error if the script reports none. Events in processes that the script
    starts are not seen.

    The script runs to its end. Put its own options after "--". Press Ctrl+C to stop it
    and keep what was traced. If the script fails, its exit code is the exit code of
    this command, and what was traced before is still shown and saved.

    Examples:

        qontinui-devtools trace events workflow.py --output events.json

        qontinui-devtools trace events workflow.py --html timeline.html
    """
    _check_outputs(script, output, timeline, html)
    exit_code, data = _run_script("trace", script, script_args)
    if not data:
        _fail_if_script_failed(script, exit_code)
        _fail(
            f"{script} reported no event. Report events to "
            "qontinui_devtools.runtime.get_tracer()"
        )
    try:
        traces = [trace_from_dict(event) for event in data]
    except ValueError as e:
        _fail_if_script_failed(script, exit_code)
        _fail(f"{script} reported an invalid event: {e}")

    _print_flow(EventTracer.from_traces(traces))
    if output:
        _save("Trace", output, lambda path: save_traces(traces, path))
    if timeline:
        _save("Chrome trace", timeline, lambda path: export_chrome_trace(traces, path))
    if html:
        _save("HTML timeline", html, lambda path: export_timeline_html(traces, path))
    _fail_if_script_failed(script, exit_code)


def _print_flow(tracer: EventTracer) -> None:
    """Print the flow analysis of the traced events."""
    flow = tracer.analyze_flow()
    console.print("[bold]Event Flow Analysis:[/bold]")
    console.print(f"  Total events: {flow.total_events}")
    console.print(f"  Completed: {flow.completed_events}")
    console.print(f"  Lost: {flow.lost_events}")
    if flow.completed_events:
        console.print(f"  Avg latency: {flow.avg_latency * 1000:.2f}ms")
        console.print(f"  P95 latency: {flow.p95_latency * 1000:.2f}ms")
        console.print(f"  P99 latency: {flow.p99_latency * 1000:.2f}ms")
    console.print(f"  Bottleneck: {_text(flow.bottleneck_stage)}", soft_wrap=True)
    if flow.stage_latencies:
        console.print("[bold]Slowest Stages (average):[/bold]")
        stages = sorted(flow.stage_latencies.items(), key=lambda x: x[1], reverse=True)
        for stage, latency in stages[:5]:
            console.print(f"  {_text(stage)}: {latency * 1000:.2f}ms", soft_wrap=True)


def _load(trace_file: str) -> EventTracer:
    """Load a trace file, or end the command."""
    try:
        return EventTracer.from_traces(load_traces(trace_file))
    except (OSError, ValueError) as e:
        _fail(f"Could not read {trace_file}: {e}")


_TRACE_FILE = click.Path(exists=True, dir_okay=False)


@trace.command("analyze")
@click.argument("trace_file", type=_TRACE_FILE)
@click.option(
    "--threshold",
    default=2.0,
    callback=_positive,
    help="How many times slower than average a stage must be to be listed (default: 2)",
)
def analyze_trace(trace_file: str, threshold: float) -> None:
    """Analyze the event flow in a file written by "trace events --output".

    Examples:

        qontinui-devtools trace analyze events.json --threshold 3.0
    """
    tracer = _load(trace_file)
    _print_flow(tracer)

    anomalies = detect_anomalies(tracer.get_all_traces(), threshold)
    console.print(f"[bold]Slow events:[/bold] {len(anomalies)}")
    for event_id, event, stage in anomalies:
        latency = max(event.get_stage_latencies()[stage])
        console.print(
            f"  {_text(event_id)}: {_text(stage)} took {latency * 1000:.2f}ms",
            soft_wrap=True,
        )


@trace.command("report")
@click.argument("trace_file", type=_TRACE_FILE)
@click.option("--output", type=_OUTPUT, help="File to write (default: print it)")
def trace_report(trace_file: str, output: str | None) -> None:
    """Report the latency of each stage in a file written by "trace events --output".

    Examples:

        qontinui-devtools trace report events.json --output report.txt
    """
    _check_outputs(trace_file, output)
    report = _printable(generate_latency_report(_load(trace_file).get_all_traces()))
    if output:
        _save("Report", output, lambda p: Path(p).write_text(report, encoding="utf-8"))
    else:
        click.echo(report)
