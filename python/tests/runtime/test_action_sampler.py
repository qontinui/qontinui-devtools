"""Tests for the stack sampling of the action profiler and for the flame graphs."""

import asyncio
import contextlib
import json
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner
from qontinui_devtools import runtime_commands
from qontinui_devtools.devtools_cli import main
from qontinui_devtools.runtime import ActionProfiler
from qontinui_devtools.runtime.flame_graph import samples_to_speedscope, samples_to_svg
from rich.console import Console

_SVG = "{http://www.w3.org/2000/svg}"


def _busy(seconds: float = 0.2) -> None:
    """Compute for a while, so that there is something to sample."""
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        sum(range(100))


def _sampling_profiler(**options: float) -> ActionProfiler:
    profiler = ActionProfiler(enable_stack_sampling=True, **options)
    profiler.start_session()
    return profiler


def test_samples_start_at_the_action_and_reach_what_it_calls() -> None:
    profiler = _sampling_profiler()

    with profiler.profile_action("click", "submit") as profile:
        _busy()

    assert profile.stack_samples
    for _, stack in profile.stack_samples:
        assert stack[0] == "click"
        assert stack[1].startswith("test_samples_start_at_the_action")
    assert any(
        stack[2:3] == ["_busy (test_action_sampler.py)"]
        for _, stack in profile.stack_samples
    )
    assert "stack-sampler" not in [thread.name for thread in threading.enumerate()]


def test_the_profiler_used_as_a_decorator_is_sampled() -> None:
    profiler = _sampling_profiler()

    @profiler.profile_action("type")
    def act() -> None:
        _busy()

    act()

    stacks = [stack for _, stack in profiler.get_stack_samples()]
    assert any("_busy (test_action_sampler.py)" in stack for stack in stacks)


def test_no_samples_without_stack_sampling() -> None:
    profiler = ActionProfiler()
    profiler.start_session()

    with profiler.profile_action("click") as profile:
        _busy(0.05)

    assert profile.stack_samples == []


def test_a_failing_action_keeps_its_samples() -> None:
    profiler = _sampling_profiler()

    with pytest.raises(KeyError), profiler.profile_action("click"):
        _busy()
        raise KeyError("boom")

    assert profiler.get_stack_samples()


def test_a_suspended_coroutine_does_not_collect_the_work_of_others() -> None:
    profiler = _sampling_profiler()

    async def act() -> None:
        with profiler.profile_action("wait"):
            await asyncio.sleep(0.2)

    async def other() -> None:
        await asyncio.sleep(0.02)
        _busy(0.1)

    async def both() -> None:
        await asyncio.gather(act(), other())

    asyncio.run(both())

    stacks = [stack for _, stack in profiler.get_stack_samples()]
    assert not any("_busy (test_action_sampler.py)" in stack for stack in stacks)


@pytest.mark.parametrize("error", [None, ValueError("the action failed")])
def test_peak_memory_includes_what_the_action_freed(error: Exception | None) -> None:
    profiler = _sampling_profiler()

    with (
        contextlib.suppress(ValueError),
        profiler.profile_action("load") as profile,
    ):
        data = b"x" * 200_000_000
        _busy()
        del data
        if error:
            raise error

    assert profile.success is (error is None)
    assert min(profile.memory_before, profile.memory_after) > 0
    assert profile.memory_delta == profile.memory_after - profile.memory_before
    assert profile.peak_memory - max(profile.memory_before, profile.memory_after) > (
        100_000_000
    )


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf")])
def test_sample_interval_must_be_positive(interval: float) -> None:
    with pytest.raises(ValueError):
        ActionProfiler(sample_interval=interval)


def test_svg_draws_each_call_above_its_caller_and_escapes_names() -> None:
    samples = [
        (1.0, ["a", "<module>", "x"]),
        (1.0, ["b", "f & g", "y"]),
    ]

    root = ET.fromstring(samples_to_svg(samples, title="<t>"))

    boxes = {}
    for rect in root.iter(f"{_SVG}rect"):
        name = rect[0].text.rsplit(" (", 1)[0]
        boxes[name] = float(rect.get("x"))
    assert boxes == {
        "a": 0.0,
        "<module>": 0.0,
        "x": 0.0,
        "b": 600.0,
        "f & g": 600.0,
        "y": 600.0,
    }


def test_speedscope_lists_the_outermost_frame_first() -> None:
    data = samples_to_speedscope([(1.0, ["root", "leaf"])])

    frames = [frame["name"] for frame in data["shared"]["frames"]]
    (sample,) = data["profiles"][0]["samples"]
    assert [frames[index] for index in sample] == ["root", "leaf"]


def _times(profiler: ActionProfiler) -> dict[str, float]:
    """Sum the sampled seconds of each innermost function."""
    times: dict[str, float] = {}
    for seconds, stack in profiler.get_stack_samples():
        name = stack[-1].split(" ")[0]
        times[name] = times.get(name, 0.0) + seconds
    return times


def test_sleeping_and_computing_get_their_share_of_the_time() -> None:
    profiler = _sampling_profiler()

    def sleep() -> None:
        time.sleep(0.5)

    with profiler.profile_action("click"):
        sleep()
        _busy(0.5)

    times = _times(profiler)
    asleep = times[sleep.__qualname__]
    computing = times["_busy"]
    assert 0.35 < asleep / (asleep + computing) < 0.65


@contextlib.contextmanager
def _step(profiler: ActionProfiler) -> Iterator[None]:
    with profiler.profile_action("click"):
        yield


class _Step:
    def __init__(self, profiler: ActionProfiler) -> None:
        self._action = profiler.profile_action("click")

    def __enter__(self) -> None:
        self._action.__enter__()

    def __exit__(self, *error: object) -> None:
        self._action.__exit__(None, None, None)


@pytest.mark.parametrize("wrapper", [_step, _Step])
def test_an_action_behind_a_wrapper_is_sampled(wrapper: type) -> None:
    profiler = _sampling_profiler()

    with wrapper(profiler):
        _busy()

    assert _times(profiler)["_busy"] > 0


def test_an_action_in_the_setup_of_a_context_manager_is_sampled() -> None:
    profiler = _sampling_profiler()

    @contextlib.contextmanager
    def connected() -> Iterator[None]:
        with profiler.profile_action("setup"):
            _busy()
        yield

    with connected():
        pass

    assert _times(profiler)["_busy"] > 0


@contextlib.asynccontextmanager
async def _async_step(profiler: ActionProfiler) -> AsyncIterator[None]:
    with profiler.profile_action("click"):
        yield


class _AsyncStep(_Step):
    async def __aenter__(self) -> None:
        self.__enter__()

    async def __aexit__(self, *error: object) -> None:
        self.__exit__(*error)


@pytest.mark.parametrize("wrapper", [_async_step, _AsyncStep])
def test_an_action_behind_an_async_wrapper_is_sampled(wrapper: type) -> None:
    profiler = _sampling_profiler()

    async def act() -> None:
        async with wrapper(profiler):
            _busy()

    asyncio.run(act())

    assert _times(profiler)["_busy"] > 0


def test_an_action_can_end_in_another_thread() -> None:
    profiler = _sampling_profiler()

    def act() -> Iterator[None]:
        with profiler.profile_action("x"):
            yield

    running = act()
    next(running)
    thread = threading.Thread(target=lambda: next(running, None))
    thread.start()
    thread.join()

    assert [profile.success for profile in profiler.end_session().profiles] == [True]


def test_nested_actions_are_counted_once() -> None:
    profiler = _sampling_profiler()

    with profiler.profile_action("outer") as outer:
        with profiler.profile_action("inner") as inner:
            _busy()

    assert inner.stack_samples and inner.nested and not outer.nested
    assert profiler.get_stack_samples() == outer.stack_samples


def test_actions_of_two_coroutines_are_not_nested() -> None:
    profiler = _sampling_profiler()

    async def act() -> None:
        with profiler.profile_action("wait"):
            await asyncio.sleep(0.05)

    async def both() -> None:
        await asyncio.gather(act(), act())

    asyncio.run(both())

    session = profiler.end_session()
    assert [profile.nested for profile in session.profiles] == [False, False]


def test_the_cpu_time_of_the_sampler_is_not_the_actions() -> None:
    profiler = _sampling_profiler()

    with profiler.profile_action("wait") as profile:
        time.sleep(2)

    assert profile.cpu_time < 0.03


def test_the_outer_sampler_is_not_charged_to_an_inner_action() -> None:
    profiler = _sampling_profiler()

    with profiler.profile_action("outer"), profiler.profile_action("inner") as inner:
        time.sleep(2)

    assert inner.cpu_time < 0.06


def _run_to_the_end(code: str) -> None:
    """Run code in a process of its own, which a deadlock would keep alive."""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_an_action_still_open_at_exit_does_not_hang_the_process() -> None:
    _run_to_the_end("""
from qontinui_devtools.runtime import ActionProfiler

profiler = ActionProfiler(enable_stack_sampling=True)
profiler.start_session()

def rows():
    with profiler.profile_action("read"):
        yield 1

open_rows = rows()
next(open_rows)
""")


def test_garbage_collection_can_end_an_action_while_another_starts() -> None:
    # The thresholds move the collections through every allocation of the profiler,
    # also those it makes while it holds its lock
    _run_to_the_end("""
import gc

from qontinui_devtools.runtime import ActionProfiler

profiler = ActionProfiler()
profiler.start_session()

def rows():
    with profiler.profile_action("read"):
        yield 1

class Box:
    def __init__(self):
        self.me = self
        self.rows = rows()
        next(self.rows)

gc.freeze()
for threshold in range(1, 60):
    gc.set_threshold(threshold, 1, 1)
    for _ in range(200):
        Box()
        with profiler.profile_action("click"):
            pass
""")


_SCRIPT = """
import sys
import time

from qontinui_devtools.runtime import get_profiler


def work(seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        sum(range(100))


with get_profiler().profile_action("click", "submit"):
    work(float(sys.argv[1]))
"""


def _profile_action(tmp_path: Path, seconds: str, graph: str) -> tuple[int, str, Path]:
    script = tmp_path / "script.py"
    script.write_text(_SCRIPT)
    path = tmp_path / graph
    result = CliRunner().invoke(
        main, ["profile", "action", str(script), "--flame-graph", str(path), seconds]
    )
    return result.exit_code, result.output, path


@pytest.mark.parametrize("graph", ["actions.svg", "actions.json"])
def test_profile_action_draws_a_flame_graph(tmp_path: Path, graph: str) -> None:
    code, output, path = _profile_action(tmp_path, "0.3", graph)

    assert code == 0, output
    assert "Hot Paths" in output
    text = path.read_text(encoding="utf-8")
    assert "work (script.py)" in text
    if graph.endswith(".json"):
        assert json.loads(text)["profiles"][0]["samples"]
    else:
        ET.fromstring(text)


@pytest.mark.skipif(sys.platform == "win32", reason="timer resolution")
def test_profile_action_says_when_there_is_nothing_to_draw(tmp_path: Path) -> None:
    code, output, path = _profile_action(tmp_path, "0", "actions.svg")

    assert code == 1, output
    assert "There is no flame graph" in output
    assert "Hot Paths" not in output
    assert not path.exists()


def test_hot_paths_show_the_innermost_calls_of_the_longest_stacks(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Wide enough that no cell is wrapped
    monkeypatch.setattr(runtime_commands, "console", Console(width=200, emoji=False))
    deep = ["click", "outer (a.py)", "two (a.py)", "three (a.py)", "[red] (a.py)"]

    runtime_commands._print_hot_paths(
        [(0.25, ["type", "<module> (b.py)"]), (0.5, deep), (0.25, deep)]
    )

    output = capsys.readouterr().out
    assert "click > ... > two (a.py) > three (a.py) > [red] (a.py)" in output
    assert "outer (a.py)" not in output
    assert "type > <module> (b.py)" in output
    assert output.index("75.0%") < output.index("25.0%")


def test_hot_paths_are_five_rows_of_distinct_paths_with_whole_names(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_commands, "console", Console(width=60, emoji=False))
    name = "x" * 100 + "_end"
    # Two stacks that differ only in the calls that are left out, and six more
    samples = [
        (3.0, ["click", middle, "b", "c", name]) for middle in ("one", "two")
    ] + [(1.0, [f"type{number}", "a", "b", "c"]) for number in range(6)]

    runtime_commands._print_hot_paths(samples)

    output = capsys.readouterr().out
    assert "6.00" in output and "50.0%" in output
    assert "_end" in "".join(char for char in output if char.isalnum() or char == "_")
    assert output.count("type") == 4
    assert "type0 > a > b > c" in output
