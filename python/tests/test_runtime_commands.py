"""Tests of the profile and trace commands through the command line entry point."""

import json
import os
import py_compile
import re
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil
import pytest
from qontinui_devtools import runtime_commands
from qontinui_devtools.devtools_cli import main

# The script runs in a new process that imports the package. That takes 5 s of CPU,
# which is more than the usual limit allows for on a busy machine.
pytestmark = pytest.mark.timeout(400)

Run = Callable[..., tuple[int, str]]


@pytest.fixture
def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> Run:
    """Run a command in an empty directory. Return its exit code and all it printed."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")

    def run_command(*command: str) -> tuple[int, str]:
        with pytest.raises(SystemExit) as end:
            main(list(command))
        printed = capfd.readouterr()
        return int(end.value.code or 0), printed.out + printed.err

    return run_command


# ---- trace -------------------------------------------------------------------------

# The timestamps are given, so that the latencies do not depend on the machine
EVENTS = """
import sys

from neighbour import STAGE
from qontinui_devtools.runtime import get_tracer

tracer = get_tracer()
for number in range(5):
    event = tracer.start_trace(f"{sys.argv[1]}_{number}", "click")
    began = event.checkpoints[0].timestamp
    latency = 2.0 if number == 3 else 0.25
    event.add_checkpoint("executor_start", began + 0.125)
    event.add_checkpoint(STAGE, began + 0.125 + latency)
    if number != 4:
        tracer.complete_trace(event.event_id)
"""


def write_events_script(folder: Path, end: str = "") -> None:
    (folder / "neighbour.py").write_text("STAGE = 'hal_call'\n")
    (folder / "app.py").write_text(EVENTS + end)


def test_trace_events_are_saved_and_analyzed(run: Run, tmp_path: Path) -> None:
    write_events_script(tmp_path)
    code, printed = run(
        *["trace", "events", "app.py", "--output", "events.json"],
        *["--timeline", "chrome.json", "--html", "timeline.html", "--", "submit"],
    )
    assert code == 0, printed
    assert "Total events: 5" in printed
    assert "Completed: 4" in printed
    assert "Bottleneck: executor_start -> hal_call" in printed
    assert "submit_4" in (tmp_path / "chrome.json").read_text()
    assert "submit_4" in (tmp_path / "timeline.html").read_text()

    code, printed = run("trace", "analyze", "events.json")
    assert code == 0, printed
    assert "Total events: 5" in printed
    assert "Lost: 1" in printed
    # (4 * 250 ms + 2000 ms) / 5
    assert "executor_start -> hal_call: 600.00ms" in printed
    assert "Slow events: 1" in printed
    assert "submit_3: executor_start -> hal_call took 2000.00ms" in printed
    code, printed = run("trace", "analyze", "events.json", "--threshold", "4")
    assert "Slow events: 0" in printed

    code, printed = run("trace", "report", "events.json")
    assert code == 0, printed
    assert "Completed Events: 4" in printed
    assert "Mean:   600.00ms" in printed
    assert run("trace", "report", "events.json", "--output", "report.txt")[0] == 0
    assert (tmp_path / "report.txt").read_text() in printed


def test_trace_analyze_shows_the_slowest_pass_through_a_stage(
    run: Run, tmp_path: Path
) -> None:
    write_events_script(
        tmp_path,
        end="""
for seconds in (3.0, 0.25):
    last = event.checkpoints[-1].timestamp
    event.add_checkpoint("executor_start", last)
    event.add_checkpoint(STAGE, last + seconds)
""",
    )
    command = ["trace", "events", "app.py", "--output", "events.json", "--", "submit"]
    assert run(*command)[0] == 0
    code, printed = run("trace", "analyze", "events.json")
    assert code == 0, printed
    # (5 * 250 ms + 2000 ms + 3000 ms) / 7
    assert "executor_start -> hal_call: 892.86ms" in printed
    assert "submit_4: executor_start -> hal_call took 3000.00ms" in printed


def test_trace_events_of_a_failing_script(run: Run, tmp_path: Path) -> None:
    write_events_script(tmp_path, end="sys.exit(7)\n")
    code, printed = run(
        "trace", "events", "app.py", "--output", "events.json", "--", "submit"
    )
    assert code == 7
    assert "app.py failed with exit code 7" in printed
    assert len(json.loads((tmp_path / "events.json").read_text())["events"]) == 5


def test_events_of_a_thread_that_outlives_the_main_program(
    run: Run, tmp_path: Path
) -> None:
    (tmp_path / "app.py").write_text(
        "import threading, time\n"
        "from qontinui_devtools.runtime import get_tracer\n"
        "def work():\n"
        "    time.sleep(3)\n"
        "    get_tracer().start_trace('late', 'click')\n"
        "threading.Thread(target=work).start()\n"
    )
    code, printed = run("trace", "events", "app.py")
    assert code == 0, printed
    assert "Total events: 1" in printed


@pytest.mark.parametrize(
    ("command", "message"),
    [(["trace", "events"], "no event"), (["profile", "action"], "no action")],
)
def test_script_that_records_nothing(
    run: Run, tmp_path: Path, command: list[str], message: str
) -> None:
    (tmp_path / "app.py").write_text("print('ran')\n")
    (tmp_path / "old.json").write_text("old")
    code, printed = run(*command, "app.py", "--output", "old.json")
    assert code == 1
    assert "ran" in printed
    assert message in printed
    assert (tmp_path / "old.json").read_text() == "old"


@pytest.mark.parametrize(
    ("end", "expected"),
    [
        ("os._exit(0)", 1),
        ("os.kill(os.getpid(), signal.SIGTERM)", 143),
        ("import atexit; atexit.register(os._exit, 5)", 5),
    ],
)
def test_script_whose_process_ends_early(
    run: Run, tmp_path: Path, end: str, expected: int
) -> None:
    write_events_script(tmp_path, end=f"import os, signal\n{end}\n")
    code, printed = run(
        "trace", "events", "app.py", "--output", "events.json", "--", "submit"
    )
    assert code == expected
    assert "ended early" in printed
    assert not (tmp_path / "events.json").exists()


def test_script_that_fails_after_its_events_are_saved(run: Run, tmp_path: Path) -> None:
    # Python flushes the output last, and ends with 120 if that fails
    end = "sys.stdout = open('/dev/full', 'w')\nprint('lost')\n"
    write_events_script(tmp_path, end)
    code, printed = run(
        "trace", "events", "app.py", "--output", "events.json", "--", "submit"
    )
    assert code == 120, printed
    assert "app.py failed with exit code 120" in printed
    assert len(json.loads((tmp_path / "events.json").read_text())["events"]) == 5


# Each of these holds in "python app.py"
AS_UNDER_PYTHON = """
import atexit, os, pickle, sys
from concurrent.futures import ThreadPoolExecutor
from qontinui_devtools.runtime import get_tracer

class Order:
    pass

def at_exit():
    # Python has stopped the pool, and the module is still there
    if type(pickle.loads(pickle.dumps(Order()))) is Order:
        get_tracer().start_trace("at_exit", "click")

os.chdir("/")
assert os.path.exists(__file__)
assert __package__ is None and __spec__ is None
assert __builtins__.len is len
if sys.version_info < (3, 14):
    assert __annotations__ == {}
assert sys.argv == ["app.py", "--fast"]
assert sys.modules["__main__"].Order is Order
atexit.register(at_exit)
executor = ThreadPoolExecutor(2)
executor.submit(print, "worked").result()
"""


def test_script_runs_as_under_python(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app.py").write_text(AS_UNDER_PYTHON)
    package = Path(runtime_commands.__file__).parents[1]
    monkeypatch.setenv("PYTHONPATH", str(package), prepend=os.pathsep)
    subprocess.run([sys.executable, "app.py", "--fast"], cwd=tmp_path, check=True)
    code, printed = run("trace", "events", "app.py", "--", "--fast")
    assert code == 0, printed
    assert printed.count("worked") == 2
    assert "Total events: 1" in printed


@pytest.mark.parametrize("name", ["app.pyz", "app.pyc"])
@pytest.mark.parametrize("command", ["trace events", "profile action", "profile cpu"])
@pytest.mark.usefixtures("py_spy")
def test_script_that_is_not_source_code(
    run: Run, tmp_path: Path, name: str, command: str
) -> None:
    (tmp_path / "__main__.py").write_text("print('ran')\n")
    if name == "app.pyz":
        with zipfile.ZipFile(name, "w") as application:
            application.write("__main__.py")
    else:
        py_compile.compile("__main__.py", name)
    code, printed = run(*command.split(), name, "--output", "out")
    assert code == 1
    assert f"{name} is a zip application or compiled code" in printed
    assert "ran" not in printed.split()
    assert not (tmp_path / "out").exists()


def test_script_has_its_own_excepthook(run: Run, tmp_path: Path) -> None:
    write_events_script(
        tmp_path, end="sys.excepthook = lambda *e: print('hook got', e[1])\n1 / 0\n"
    )
    code, printed = run("trace", "events", "app.py", "--", "submit")
    assert code == 1
    assert "hook got division by zero" in printed
    assert "Traceback" not in printed


def test_termination_ends_the_script_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app.py").write_text(
        "import os, time\ntime.sleep(0)\n"
        "print('pid', os.getpid(), flush=True)\ntime.sleep(390)\n"
    )
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setenv("TMPDIR", str(temporary))
    command = ["-m", "qontinui_devtools.devtools_cli", "trace", "events", "app.py"]
    with subprocess.Popen(
        [sys.executable, *command], cwd=tmp_path, stdout=subprocess.PIPE, text=True
    ) as process:
        assert process.stdout is not None
        pid = next(int(x.split()[1]) for x in process.stdout if x.startswith("pid "))
        script = psutil.Process(pid)
        try:
            assert list(temporary.glob("qontinui-devtools-*"))
            process.terminate()
            assert process.wait(60) == 143
            assert not script.is_running()
        finally:
            if script.is_running():
                script.kill()
    assert not list(temporary.glob("qontinui-devtools-*"))


def test_interrupt_keeps_the_events(tmp_path: Path) -> None:
    write_events_script(
        tmp_path, end="import time\nprint('ready', flush=True)\ntime.sleep(390)\n"
    )
    command = ["trace", "events", "app.py", "--output", "events.json", "--", "submit"]
    with subprocess.Popen(
        [sys.executable, "-m", "qontinui_devtools.devtools_cli", *command],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        assert process.stdout is not None
        assert any(line.strip() == "ready" for line in process.stdout)
        # As a terminal does for Ctrl+C: to the command and to the script
        os.killpg(process.pid, signal.SIGINT)
        process.stdout.read()
    assert process.returncode == 130
    assert len(json.loads((tmp_path / "events.json").read_text())["events"]) == 5


ODD_EVENTS = """
import sys
from qontinui_devtools.runtime import get_tracer

tracer = get_tracer()
for name in (1, "click:100:submit", "\\x1b[2J", "</script><b>"):
    tracer.start_trace(name, name)
    tracer.checkpoint(name, name, {(1, 2): "a key that JSON does not have"})
    tracer.checkpoint(name, "end")
    assert tracer.complete_trace(name)
sys.exit(7)
"""


def test_events_with_odd_names(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(ODD_EVENTS)
    command = ["trace", "events", "app.py", "--output", "events.json"]
    code, printed = run(*command, "--html", "timeline.html")
    assert code == 7, printed
    assert "Total events: 4" in printed
    page = (tmp_path / "timeline.html").read_text(encoding="utf-8")
    assert "</script><b>" not in page
    assert "\\u003c/script>\\u003cb>" in page
    # The names reach the page through the tooltips, and there only as text
    tooltips = page.split(".style('opacity', 1)")[1:]
    assert len(tooltips) == 2
    assert all(tooltip.lstrip().startswith(".text(") for tooltip in tooltips)

    code, analyzed = run("trace", "analyze", "events.json", "--threshold", "0.001")
    assert code == 0, analyzed
    code, reported = run("trace", "report", "events.json")
    assert code == 0, reported
    for text in (analyzed, reported):
        assert "click:100:submit" in text
        assert "\x1b[2J" not in text
        assert "\\x1b[2J" in text


CHECKPOINT = {"name": "a", "timestamp": 1.0, "thread_id": 1, "metadata": {}}
EVENT = {
    "event_id": "submit",
    "event_type": "click",
    "created_at": 1.0,
    "completed": True,
    "total_latency": 0.5,
    "checkpoints": [CHECKPOINT],
}


def trace_file(*events: Any, **changes: Any) -> bytes:
    content = {"format": "qontinui-devtools-trace", "version": 1, "events": events}
    return json.dumps(content | changes).encode()


@pytest.mark.parametrize("command", ["analyze", "report"])
@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "not valid JSON"),
        (b"\xff\xfe\x00\x01", "not valid JSON"),
        (b"[" * 100_000, "not valid JSON"),
        (b'{"traceEvents": []}', "not written by"),
        (b"[1]", "not written by"),
        (trace_file(EVENT, version=2), "version"),
        (trace_file(), "no events"),
        (trace_file(events=None), "'events'"),
        (trace_file(EVENT, "text"), "event 2 is damaged: 'event_id'"),
        (trace_file(EVENT, EVENT), "repeats the id 'submit'"),
        (trace_file(EVENT | {"completed": "yes"}), "'completed'"),
        (trace_file(EVENT | {"total_latency": float("nan")}), "'total_latency'"),
        (trace_file(EVENT | {"created_at": 10**400}), "event 1 is damaged"),
        (trace_file(EVENT | {"checkpoints": [{"name": "a"}]}), "'timestamp'"),
    ],
    ids=[
        *["empty", "binary", "deep", "chrome", "list", "version", "no-events"],
        *["null-events", "text-event", "repeated", "text-completed", "nan-latency"],
        *["huge-time", "incomplete-checkpoint"],
    ],
)
def test_trace_file_that_cannot_be_used(
    run: Run, tmp_path: Path, command: str, content: bytes, message: str
) -> None:
    (tmp_path / "events.json").write_bytes(content)
    code, printed = run("trace", command, "events.json")
    assert code == 1
    assert message in printed
    assert "Traceback" not in printed


# ---- profile action ----------------------------------------------------------------

ACTIONS = """
from qontinui_devtools.runtime import get_profiler

for button in ("open", "save", "close"):
    with get_profiler().profile_action("click", button) as action:
        action.phases["locate"] = 0.25
with get_profiler().profile_action("type", "name_field"):
    {last}
"""


def test_profile_action_reports_the_actions_of_the_script(
    run: Run, tmp_path: Path
) -> None:
    (tmp_path / "app.py").write_text(ACTIONS.format(last="pass"))
    code, printed = run("profile", "action", "app.py", "--output", "profile.json")
    assert code == 0, printed
    data = json.loads((tmp_path / "profile.json").read_text())
    names = [action["action_id"] for action in data["profiles"]]
    assert names == ["open", "save", "close", "name_field"]
    assert data["summary"]["total_actions"] == 4
    phase = next(line for line in printed.splitlines() if "locate" in line)
    assert "3" in phase and "250.0ms" in phase


@pytest.mark.parametrize(
    ("last", "expected", "error"),
    [("raise LookupError('gone')", 1, "gone"), ("raise SystemExit(5)", 5, "5")],
)
def test_profile_action_of_a_failing_action(
    run: Run, tmp_path: Path, last: str, expected: int, error: str
) -> None:
    (tmp_path / "app.py").write_text(ACTIONS.format(last=last))
    code, printed = run("profile", "action", "app.py", "--output", "profile.json")
    assert code == expected
    assert f"app.py failed with exit code {expected}" in printed
    data = json.loads((tmp_path / "profile.json").read_text())
    assert [action["error"] for action in data["profiles"]] == [None] * 3 + [error]


def test_actions_whose_names_are_not_text(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(
        "from qontinui_devtools.runtime import get_profiler\n"
        "with get_profiler().profile_action(7, 5) as action:\n"
        "    action.phases[(1, 2)] = 0.25\n"
        "with get_profiler().profile_action(None):\n"
        "    pass\n"
    )
    code, printed = run("profile", "action", "app.py", "--output", "profile.json")
    assert code == 0, printed
    actions = json.loads((tmp_path / "profile.json").read_text())["profiles"]
    names = [(action["action_type"], action["action_id"]) for action in actions]
    assert names == [("7", "5"), ("None", "None_1")]
    assert actions[0]["phases"] == {"(1, 2)": 0.25}


# ---- profile memory ----------------------------------------------------------------

# Ends when the profiler is in the awaited state, however long that takes. The deadline
# only ends a broken test.
MEMORY = """
import gc
import time

from qontinui_devtools.runtime import MemoryProfiler

(profiler,) = [o for o in gc.get_objects() if type(o) is MemoryProfiler]


began = time.monotonic()


def wait():
    if time.monotonic() > began + 180:
        raise SystemExit("the profiler does not take the awaited snapshots")
    time.sleep(0.01)


class Receipt:
    def __init__(self):
        self.lines = []


receipts = []
"""

# In proportion to the time, so that the growth is steady at any speed
LEAK = """
while len(profiler.snapshots) < 7:
    while len(receipts) < 2000 * (time.monotonic() - began):
        receipts.append(Receipt())
    wait()
"""

FAILED_SNAPSHOT = """
walk = profiler._count_objects_by_type
def fail():
    raise RuntimeError("no walk")
profiler._count_objects_by_type = fail
while not profiler.sampling_errors:
    wait()
profiler._count_objects_by_type = walk
while len(profiler.snapshots) < 3:
    wait()
"""


def test_profile_memory_names_the_leaking_class(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(MEMORY + LEAK)
    command = ["profile", "memory", "app.py", "--interval", "0.2"]
    code, printed = run(*command, "--output", "memory.html")
    assert code == 0, printed
    assert "potential memory leaks" in printed
    assert ". Receipt " in printed
    report = (tmp_path / "memory.html").read_text(encoding="utf-8")
    assert "Receipt</strong>" in report
    assert report.count("data:image/png;base64,") == 2
    # Nothing but the report is written
    assert {p.name for p in tmp_path.iterdir()} == {"app.py", "memory.html"}


def test_profile_memory_leaves_tracemalloc_to_the_script(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(
        MEMORY
        + """
import tracemalloc
print("traced before:", tracemalloc.is_tracing())
tracemalloc.start()
traced = bytearray(3_000_000)
while len(profiler.snapshots) < 5:
    wait()
print("still traced:", tracemalloc.get_object_traceback(traced) is not None)
tracemalloc.stop()
print("traced after:", tracemalloc.is_tracing())
"""
    )
    code, printed = run("profile", "memory", "app.py", "--interval", "0.1")
    assert code == 0, printed
    assert "traced before: False" in printed
    assert "still traced: True" in printed
    assert "traced after: False" in printed


IN_MAIN = """
def main():
    receipts = []
    while len(profiler.snapshots) < {snapshots}:
        while len(receipts) < 2000 * (time.monotonic() - began):
            receipts.append(Receipt())
        wait()
    {last}
"""


@pytest.mark.parametrize(
    ("last", "call"),
    [
        ("return", "main()"),
        ("sys.exit(0)", "main()"),
        ("return", "threading.Thread(target=main).start()"),
    ],
)
def test_profile_memory_finds_a_leak_in_a_function(
    run: Run, tmp_path: Path, last: str, call: str
) -> None:
    source = MEMORY + IN_MAIN.format(snapshots=7, last=last)
    (tmp_path / "app.py").write_text(f"import sys, threading\n{source}{call}\n")
    code, printed = run("profile", "memory", "app.py", "--interval", "0.2")
    assert code == 0, printed
    assert ". Receipt " in printed
    assert "No memory leaks" not in printed


def test_profile_memory_gives_no_verdict_on_a_short_leak(
    run: Run, tmp_path: Path
) -> None:
    # Two snapshots of the growth, and the two around the script, are four
    source = MEMORY + IN_MAIN.format(snapshots=3, last="return")
    (tmp_path / "app.py").write_text(source + "main()\n")
    command = ["profile", "memory", "app.py", "--interval", "0.5", "--min-samples", "4"]
    code, printed = run(*command, "--output", "memory.html")
    assert code == 1, printed
    assert "needs 4 snapshots while the script runs, and there are " in printed
    assert "No memory leaks" not in printed
    assert not (tmp_path / "memory.html").exists()


# The counts and the times are given, so the verdict does not depend on the machine. The
# snapshots are 100 s apart. The code of the script ends before number 0.
COUNTS = """
import threading
count = 0
profiler._count_objects_by_type = lambda: ({"Receipt": count}, count)
now = time.time()
def take(number, counts):
    global count
    for count in counts:
        profiler.take_snapshot().timestamp = now + 50 + 100 * number
        number += 1
"""


@pytest.mark.parametrize(
    "script",
    [
        # Gone in the snapshot after the code ended
        "take(-4, [5000, 10000, 15000, 20000])\n"
        "threading.Thread(target=take, args=(0, [0])).start()",
        # Grows only in the thread, after a long time without growth
        "take(-12, [0] * 12)\n"
        "threading.Thread(target=take, args=(0, range(5000, 35000, 5000))).start()",
    ],
    ids=["before", "after"],
)
def test_profile_memory_judges_each_part_of_the_run(
    run: Run, tmp_path: Path, script: str
) -> None:
    (tmp_path / "app.py").write_text(MEMORY + COUNTS + script)
    code, printed = run("profile", "memory", "app.py", "--interval", "100000")
    assert code == 0, printed
    assert ". Receipt " in printed


def test_profile_memory_of_objects_created_once(run: Run, tmp_path: Path) -> None:
    once = "count = 20000\nprofiler.take_snapshot()\n"
    (tmp_path / "app.py").write_text(MEMORY + COUNTS + once)
    code, printed = run("profile", "memory", "app.py", "--interval", "100000")
    assert code == 1, printed
    assert "needs 3 snapshots while the script runs, and there are 1" in printed
    assert "Receipt" not in printed
    assert "No memory leaks" not in printed


# The number of objects goes up and down. It is set just before each snapshot counts.
STEADY = """
import itertools
walk = profiler._count_objects_by_type
sizes = itertools.cycle([3000, 500])
def count():
    receipts[:] = [Receipt() for _ in range(next(sizes))]
    return walk()
profiler._count_objects_by_type = count
def work():
    while len(profiler.snapshots) < 9:
        wait()
"""


@pytest.mark.parametrize(
    "end", ["work()", "import threading; threading.Thread(target=work).start()"]
)
def test_profile_memory_of_a_script_without_a_leak(
    run: Run, tmp_path: Path, end: str
) -> None:
    (tmp_path / "app.py").write_text(MEMORY + STEADY + end)
    code, printed = run("profile", "memory", "app.py", "--interval", "0.1")
    assert code == 0, printed
    assert "No memory leaks detected" in printed


def test_profile_memory_with_too_few_snapshots(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("")
    command = ["profile", "memory", "app.py", "--interval", "100000"]
    code, printed = run(*command, "--output", "memory.html")
    assert code == 1
    assert "needs 3 snapshots while the script runs, and there are 0" in printed
    assert "No memory leaks" not in printed
    assert not (tmp_path / "memory.html").exists()


def test_profile_memory_reports_a_failed_snapshot(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(MEMORY + FAILED_SNAPSHOT)
    code, printed = run("profile", "memory", "app.py", "--interval", "0.05")
    assert code == 1
    assert "RuntimeError: no walk" in printed


def test_profile_memory_does_not_replace_plots(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("")
    (tmp_path / "timeline.png").write_text("mine")
    command = ["profile", "memory", "app.py", "--output", "memory.html"]
    code, printed = run(*command, "--plot-dir", ".")
    assert code == 1
    assert "timeline.png already exists" in printed
    assert (tmp_path / "timeline.png").read_text() == "mine"


def test_profile_memory_keeps_the_mode_of_the_plot_directory(
    run: Run, tmp_path: Path
) -> None:
    wait = "while len(profiler.snapshots) < 4: wait()\n"
    (tmp_path / "app.py").write_text(MEMORY + wait)
    plots = tmp_path / "plots"
    plots.mkdir()
    plots.chmod(0o755)
    command = ["profile", "memory", "app.py", "--interval", "0.1"]
    code, printed = run(*command, "--output", "memory.html", "--plot-dir", "plots")
    assert code == 0, printed
    assert list(plots.glob("*.png"))
    assert stat.S_IMODE(plots.stat().st_mode) == 0o755


# ---- profile cpu -------------------------------------------------------------------

BURN = """
import time

def count_the_receipts():
    end = time.process_time() + 2
    while time.process_time() < end:
        pass

count_the_receipts()
"""


def test_profile_cpu_of_a_script(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text(BURN)
    code, printed = run("profile", "cpu", "app.py", "--output", "profile.svg")
    # Only the words of py-spy itself count. Any other refusal is a failure.
    said = printed.partition("py-spy recorded no profile. It says:")[2].lower()
    if code == 1 and re.search("permission denied|operation not permitted", said):
        pytest.skip("py-spy says that it lacks the permission to trace a process here")
    assert code == 0, printed
    assert "count_the_receipts" in (tmp_path / "profile.svg").read_text()


@pytest.mark.parametrize("version", ["0.2.2", "0.3.14", "0.4.1"])
def test_profile_cpu_with_an_old_py_spy_on_the_path(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    (tmp_path / "app.py").write_text("print('ran')\n")
    old = tmp_path / "bin" / "py-spy"
    old.parent.mkdir()
    old.write_text(f"#!/bin/sh\necho 'py-spy {version}'\n")
    old.chmod(0o755)
    # The environment of this package has none, so the one on PATH is used
    monkeypatch.setattr(sysconfig, "get_path", lambda _name: str(tmp_path))
    monkeypatch.setenv("PATH", str(old.parent), prepend=os.pathsep)
    code, printed = run("profile", "cpu", "app.py", "--output", "profile.svg")
    assert code == 1
    assert f"is py-spy {version}. " in " ".join(printed.split())
    assert "needs version 0.4.2 or newer" in printed
    assert "\nran" not in printed
    assert not (tmp_path / "profile.svg").exists()


# Starts a script and writes a graph as py-spy does, without the sampling. It succeeds
# even if the script fails, and kills a script that runs longer than the duration. Its
# version is the oldest that the command accepts.
STAND_IN = f"""#!{sys.executable}
import subprocess
import sys

arguments = sys.argv[1:]
if arguments == ["--version"]:
    sys.exit(print("py-spy 0.4.2"))
graph = arguments[arguments.index("--output") + 1]
limit = None
if "--duration" in arguments:
    limit = int(arguments[arguments.index("--duration") + 1])
if "--" in arguments:
    try:
        subprocess.run(
            arguments[arguments.index("--") + 1:], timeout=limit, close_fds=False
        )
        print("py-spy> Stopped sampling because process exited")
    except subprocess.TimeoutExpired:
        pass
with open(graph, "w") as f:
    f.write(" ".join(arguments))
"""


@pytest.fixture
def py_spy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Replace py-spy, so that the command's own part is tested with any version."""
    stand_in = tmp_path / "py-spy"
    stand_in.write_text(STAND_IN)
    stand_in.chmod(0o755)
    monkeypatch.setattr(runtime_commands, "_find_py_spy", lambda: str(stand_in))
    return stand_in


@pytest.mark.parametrize(
    ("end", "expected"),
    [
        ("sys.exit()", 0),
        ("sys.exit(3)", 3),
        ("sys.exit(-1)", 255),
        ("sys.exit(256)", 0),
        ("sys.exit('the reason')", 1),
        ("raise LookupError('the reason')", 1),
        ("os._exit(0)", 1),
        ("import atexit; atexit.register(os._exit, 5)", 1),
        ("sys.exit(0.0)", 1),
        ("from concurrent.futures import *\npool = ThreadPoolExecutor()\npool.submit(int)", 0),
    ],
)
@pytest.mark.usefixtures("py_spy")
def test_profile_cpu_ends_as_the_script_does(
    run: Run, tmp_path: Path, end: str, expected: int
) -> None:
    (tmp_path / "app.py").write_text(f"import os, sys\nprint(sys.argv, flush=True)\n{end}\n")
    command = ["profile", "cpu", "app.py", "--output", "profile.svg"]
    code, printed = run(*command, "--", "--fast")
    assert code == expected, printed
    assert "['app.py', '--fast']" in printed
    assert ("Error:" in printed) == (expected != 0)
    assert ("the reason" in printed) == ("the reason" in end)
    assert "NameError" not in printed  # It would end with exit code 1 too


@pytest.mark.usefixtures("py_spy")
def test_profile_cpu_stops_at_the_duration(run: Run, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("import time\ntime.sleep(390)\n")
    command = ["profile", "cpu", "app.py", "--output", "profile.svg"]
    code, printed = run(*command, "--duration", "2")
    assert code == 0, printed
    assert "Stopped the script after 2 seconds" in printed
    assert "--duration 2" in (tmp_path / "profile.svg").read_text()


def test_profile_cpu_of_a_script_that_is_killed_near_the_duration(
    run: Run, tmp_path: Path, py_spy: Path
) -> None:
    # py-spy needs longer than the duration, but did not stop the script
    slow = STAND_IN.replace("timeout=limit", "timeout=None")
    py_spy.write_text(
        slow + "import time\ntime.sleep(limit + 1)\nopen('slept', 'w').close()\n"
    )
    (tmp_path / "app.py").write_text("import os\nos.kill(os.getpid(), 9)\n")
    command = ["profile", "cpu", "app.py", "--output", "profile.svg"]
    code, printed = run(*command, "--duration", "1")
    assert code == 1, printed
    assert (tmp_path / "slept").exists()
    assert "ended early" in printed
    assert "Stopped the script" not in printed


@pytest.mark.parametrize(
    ("script", "expected", "message"),
    [
        ("raise SystemExit(3)", 3, "app.py failed with exit code 3"),
        ("print('ran')", 1, "app.py succeeded, but there is no profile"),
        ("print('ran')", 1, "or py-spy may not trace it"),
        ("import os; os._exit(4)", 1, "app.py ended early"),
    ],
)
def test_profile_cpu_without_samples(
    run: Run, tmp_path: Path, py_spy: Path, script: str, expected: int, message: str
) -> None:
    fail = 'sys.exit("Error: No stack counts found")\n'
    py_spy.write_text(STAND_IN.partition("with open(graph")[0] + fail)
    (tmp_path / "app.py").write_text(script)
    code, printed = run("profile", "cpu", "app.py", "--output", "profile.svg")
    assert code == expected, printed
    assert message in printed
    assert "No stack counts" not in printed
    assert not (tmp_path / "profile.svg").exists()


@pytest.mark.usefixtures("py_spy")
def test_profile_cpu_of_a_process(run: Run, tmp_path: Path) -> None:
    pid = os.getpid()
    assert run("profile", "cpu", f"pid:{pid}", "--output", "profile.svg")[0] == 0
    passed = (tmp_path / "profile.svg").read_text()
    assert f"--duration 10 --pid {pid}" in passed


def test_profile_cpu_when_py_spy_fails(
    run: Run, tmp_path: Path, py_spy: Path
) -> None:
    py_spy.write_text("#!/bin/sh\necho 'Permission Denied' >&2\nexit 1\n")
    (tmp_path / "profile.svg").write_text("old")
    command = ["profile", "cpu", f"pid:{os.getpid()}", "--output", "profile.svg"]
    code, printed = run(*command)
    assert code == 1
    assert "Permission Denied" in printed
    assert "See the permissions in" in printed
    assert (tmp_path / "profile.svg").read_text() == "old"


def test_profile_cpu_without_py_spy(
    run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app.py").write_text("")
    monkeypatch.setattr(shutil, "which", lambda *_args, **_options: None)
    code, printed = run("profile", "cpu", "app.py", "--output", "profile.svg")
    assert code == 1
    assert "py-spy is not installed" in printed


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("absent.py", "There is no script absent.py"),
        ("pid:", "is not a process id"),
        ("pid:-1", "is not a process id"),
        ("pid:99999999", "There is no process with id 99999999"),
        ("pid:" + "9" * 30, "There is no process"),
    ],
)
def test_profile_cpu_of_an_absent_target(
    run: Run, tmp_path: Path, target: str, message: str
) -> None:
    code, printed = run("profile", "cpu", target, "--output", "profile.svg")
    assert code == 1
    assert message in printed
    assert list(tmp_path.iterdir()) == []


# ---- all commands ------------------------------------------------------------------

COMMANDS = [
    ["trace", "events"],
    ["trace", "report"],
    ["profile", "action"],
    ["profile", "memory"],
    ["profile", "cpu"],
]


@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
@pytest.mark.parametrize(
    ("output", "message"),
    [("app.py", "already used"), ("absent/out", "does not exist")],
)
def test_output_is_checked_before_the_work(
    run: Run, tmp_path: Path, command: list[str], output: str, message: str
) -> None:
    (tmp_path / "app.py").write_text("print('ran')\n")
    code, printed = run(*command, "app.py", "--output", output)
    assert code == 1
    assert message in printed
    assert "\nran" not in printed
    assert (tmp_path / "app.py").read_text() == "print('ran')\n"


@pytest.mark.parametrize("command", [*COMMANDS[:4], ["trace", "analyze"]], ids=" ".join)
def test_absent_file(run: Run, command: list[str]) -> None:
    code, printed = run(*command, "absent.py")
    assert code == 2
    assert "does not exist" in printed
