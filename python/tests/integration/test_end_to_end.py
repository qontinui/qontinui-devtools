"""End-to-end tests: from the code or the script of a user to the report.

This module tests complete workflows:
- analyze a project, run it under the runtime tools, and report both
- the commands of qontinui-devtools, run on one sample script
- the reports that the tools write
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import psutil
import pytest
from click.testing import CliRunner, Result
from qontinui_devtools.devtools_cli import main
from qontinui_devtools.reporting import (
    HTMLReportGenerator,
    ReportAggregator,
    ReportData,
    ReportSection,
    create_bar_chart,
)
from qontinui_devtools.runtime import (
    ActionProfiler,
    EventTracer,
    MemoryProfiler,
    calculate_action_type_metrics,
    export_timeline_html,
    generate_html_report,
    generate_latency_report,
    load_traces,
)

from .helpers import (
    PATIENCE,
    operations,
    profiler_in_session,
    trace_operation,
    view,
    wait_until,
)

pytestmark = [pytest.mark.integration, pytest.mark.e2e]


class _Texts(HTMLParser):
    """Collects what a reader of a page sees, without scripts and styles."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []
        self._hidden = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self._hidden = tag in ("script", "style")

    def handle_endtag(self, tag: str) -> None:
        self._hidden = False

    def handle_data(self, data: str) -> None:
        if data.strip() and not self._hidden:
            self.found.append(data.strip())


def shown_in(page: Path) -> dict[str, str]:
    """Get the text that follows each text of a page, so a label gives its value."""
    parser = _Texts()
    parser.feed(page.read_text(encoding="utf-8"))
    following: dict[str, str] = {}
    for text, after in zip(parser.found, parser.found[1:], strict=False):
        following.setdefault(text, after)
    return following


def runtime_section(
    profiler: ActionProfiler, tracer: EventTracer, memory: MemoryProfiler | None = None
) -> ReportSection:
    """Put the figures of the runtime tools into a section of the report."""
    actions = profiler.get_summary()
    flow = tracer.analyze_flow()
    metrics = {
        "profiled_actions": actions["total_actions"],
        "failed_actions": actions["failed_actions"],
        "traced_events": flow.total_events,
        "completed_events": flow.completed_events,
    }
    if memory is not None:
        metrics["peak_memory_mb"] = memory.get_memory_usage()["peak_mb"]
    return ReportSection(
        id="runtime",
        title="Runtime Monitoring",
        content="<p>Measured while the project ran.</p>",
        severity="error" if actions["failed_actions"] else "info",
        metrics=metrics,
    )


class TestFullMonitoringWorkflow:
    """Test complete monitoring workflows from start to finish."""

    @pytest.mark.usefixtures("light_heap")
    def test_analyze_profile_report_workflow(
        self,
        sample_qontinui_project: Path,
        temp_test_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Test that one report holds the analysis of a project and its run."""
        report = ReportAggregator(str(sample_qontinui_project)).run_all_analyses()

        profiler = profiler_in_session()
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False)
        monkeypatch.syspath_prepend(str(sample_qontinui_project))
        modules = ("main", "actions", "actions.action_a", "actions.action_b")
        for name in (*modules, "utils", "utils.helper"):
            # Restores what was there, and removes what the project imports
            monkeypatch.setitem(sys.modules, name, None)
            del sys.modules[name]

        memory.start()
        from main import main as run_project  # type: ignore[import-not-found]

        with profiler.profile_action("project", "main") as profile:
            tracer.start_trace("main", "project")
            results = run_project()
            tracer.checkpoint("main", "done", {"actions": len(results)})
            tracer.complete_trace("main")
        memory.stop()
        assert [result["action"] for result in results] == ["A", "B"]
        assert profile.duration >= 0.01 + 0.02

        report.add_section(runtime_section(profiler, tracer, memory))
        page = temp_test_dir / "reports" / "workflow.html"
        HTMLReportGenerator().generate(report, str(page))

        shown = shown_in(page)
        # main, two actions, the helper, and two __init__ files
        assert shown["Files Analyzed"] == "6"
        assert shown["Circular Dependencies"] == "0"
        assert shown["Race Conditions"] == "0"
        assert shown["Profiled Actions"] == "1"
        assert shown["Completed Events"] == "1"
        assert shown["Peak Memory Mb"] == str(memory.get_memory_usage()["peak_mb"])

    def test_incremental_monitoring_workflow(
        self, sample_action_instance: Any, temp_test_dir: Path
    ) -> None:
        """Test that exports during a session hold what was recorded until then."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        tracer.start_trace("session", "workflow")
        counts = {"warmup": 2, "main": 10, "cooldown": 2}

        exports: list[Any] = []
        for phase, iterations in counts.items():
            with profiler.profile_action(phase):
                sample_action_instance.execute(iterations)
            tracer.checkpoint("session", phase, {"done": sample_action_instance.counter})
            file = temp_test_dir / f"after_{phase}.json"
            profiler.export_to_json(str(file))
            exports.append(json.loads(file.read_text()))

        types = [[p["action_type"] for p in export["profiles"]] for export in exports]
        assert types == [["warmup"], ["warmup", "main"], ["warmup", "main", "cooldown"]]
        assert [e["summary"]["total_actions"] for e in exports] == [1, 2, 3]
        assert len({export["session_id"] for export in exports}) == 1
        # What was exported does not change afterwards
        assert exports[2]["profiles"][:2] == exports[1]["profiles"]
        trace = tracer.complete_trace("session")
        done = [cp.metadata["done"] for cp in trace.checkpoints[1:]]
        assert done == [2, 12, 14]

    def test_multi_action_monitoring_workflow(
        self,
        sample_action_instance: Any,
        memory_intensive_action: Any,
        concurrent_action: Any,
        temp_test_dir: Path,
    ) -> None:
        """Test that the report compares the types of actions of a run."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        actions = {
            "normal": lambda: sample_action_instance.execute(iterations=5),
            "memory": lambda: memory_intensive_action.execute(),
            "concurrent": lambda: concurrent_action.execute_threaded(0, iterations=5),
        }
        for repetition in range(2):
            for name, execute in actions.items():
                event_id = f"{name}_{repetition}"
                with profiler.profile_action(name, event_id):
                    tracer.start_trace(event_id, name)
                    execute()
                    tracer.complete_trace(event_id)

        types = calculate_action_type_metrics(profiler.end_session().profiles)
        assert {name: m.total_actions for name, m in types.items()} == dict.fromkeys(
            actions, 2
        )
        assert types["normal"].min_duration >= 0.029 + 5 * 0.01
        # The first list is released only when the second one exists
        assert types["memory"].total_memory_delta > 32 * 1024 * 1024
        assert types["memory"].total_memory_delta > types["normal"].total_memory_delta

        durations = [m.avg_duration for m in types.values()]
        report = ReportData("sample", datetime.now(UTC))
        report.add_section(
            ReportSection(
                id="actions",
                title="Action Types",
                content="",
                severity="info",
                metrics={f"{name}_actions": m.total_actions for name, m in types.items()},
                chart_data=create_bar_chart(list(types), durations, "Seconds"),
            )
        )
        page = temp_test_dir / "actions.html"
        HTMLReportGenerator().generate(report, str(page))

        shown = shown_in(page)
        assert shown["Normal Actions"] == "2"
        assert shown["Memory Actions"] == "2"
        assert shown["Concurrent Actions"] == "2"
        chart = re.search(r"new Chart\(actionsCtx, (.*)\);", page.read_text("utf-8"))
        assert chart is not None
        data = json.loads(chart[1])["data"]
        assert data["labels"] == ["normal", "memory", "concurrent"]
        assert data["datasets"][0]["data"] == durations


# A script runs in a new process that imports the package. That takes 5 s of CPU, which
# is more than the usual limit allows for on a busy machine.
@pytest.mark.timeout(400)
class TestCLIEndToEnd:
    """Test the commands on the sample script, which performs the sample action."""

    @staticmethod
    def _run(*command: str) -> Result:
        return CliRunner().invoke(main, command, catch_exceptions=False)

    def test_profile_action_command(
        self, sample_workflow: Path, temp_test_dir: Path
    ) -> None:
        """Test that 'profile action' saves and shows the operations of a script."""
        output = temp_test_dir / "profile.json"
        script = str(sample_workflow)
        result = self._run("profile", "action", script, "--output", str(output), "7")

        assert result.exit_code == 0, result.output
        profiles = json.loads(output.read_text())["profiles"]
        assert [p["action_id"] for p in profiles] == [f"operation_{i}" for i in range(7)]
        assert [list(p["phases"]) for p in profiles] == [[k] for k in operations(7)]
        # The rows of the table of phases: the count, then the given duration
        rows = re.findall(r"(\w+) +│ +(\d+) +│ +([\d.]+m?s)", result.output)
        assert ("screen_capture", "3", "500.0ms") in rows
        assert ("pattern_match", "2", "1.500s") in rows
        assert ("input", "2", "250.0ms") in rows

    def test_trace_events_command(
        self, sample_workflow: Path, temp_test_dir: Path
    ) -> None:
        """Test that 'trace events' saves the events of a script, and their order."""
        output = temp_test_dir / "events.json"
        script = str(sample_workflow)
        result = self._run("trace", "events", script, "--output", str(output), "6")

        assert result.exit_code == 0, result.output
        traces = load_traces(str(output))
        assert [t.event_id for t in traces] == [f"operation_{i}" for i in range(6)]
        assert [t.checkpoints[1].name for t in traces] == operations(6)
        assert all(t.completed for t in traces)
        assert "Completed: 6" in result.output
        assert "Bottleneck: trace_start -> pattern_match" in result.output

    def test_trace_report_command(
        self, sample_workflow: Path, temp_test_dir: Path
    ) -> None:
        """Test that 'trace report' reads what 'trace events' wrote."""
        events = str(temp_test_dir / "events.json")
        report = temp_test_dir / "report.txt"
        traced = self._run(
            "trace", "events", str(sample_workflow), "--output", events, "4"
        )
        assert traced.exit_code == 0, traced.output
        result = self._run("trace", "report", events, "--output", str(report))

        assert result.exit_code == 0, result.output
        text = report.read_text(encoding="utf-8")
        assert "Total Events: 4" in text
        assert "Bottleneck Stage: trace_start -> pattern_match" in text
        stages = re.findall(
            r"^trace_start -> (\w+)\n-+\n  Count:  (\d+)\n  Mean:   ([\d.]+)ms",
            text,
            re.MULTILINE,
        )
        assert stages == [
            ("pattern_match", "1", "1500.00"),
            ("screen_capture", "2", "500.00"),
            ("input", "1", "250.00"),
        ]

    @pytest.mark.skipif(os.name != "posix", reason="Ctrl+C is sent as a signal")
    def test_dashboard_command(self) -> None:
        """Test that 'dashboard' shows this process until Ctrl+C."""
        process = psutil.Process()

        def listening() -> set[int]:
            return {
                connection.laddr.port
                for connection in process.connections("tcp")
                if connection.status == psutil.CONN_LISTEN
            }

        before = listening()
        seen: list[dict[str, Any]] = []
        urls: list[str] = []
        errors: list[BaseException] = []
        ended = threading.Event()

        def watch() -> None:
            try:
                wait_until(lambda: listening() - before, "open port")
                url = f"http://127.0.0.1:{(listening() - before).pop()}"
                urls.append(url)
                seen.append(view(url))
                with subprocess.Popen(
                    [sys.executable, "-c", "input()"], stdin=subprocess.PIPE
                ) as child:
                    seen.append(view(url))
                    child.communicate()
            except BaseException as e:
                errors.append(e)
            if not ended.is_set():  # The signal is for the command, not for pytest
                os.kill(os.getpid(), signal.SIGINT)

        # A shell starts a background command with Ctrl+C ignored, and pytest may be one
        handler = signal.signal(signal.SIGINT, signal.default_int_handler)
        viewer = threading.Thread(target=watch, daemon=True)
        viewer.start()
        arguments = ("--host", "127.0.0.1", "--port", "0", "--interval", "0.01")
        try:
            result = self._run("dashboard", *arguments)
            ended.set()
        finally:
            signal.signal(signal.SIGINT, handler)
        viewer.join(PATIENCE)

        assert errors == []
        assert result.exit_code == 0, result.output
        running = f"[OK] Dashboard running at {urls[0]}\n"
        assert result.output.index(running) < result.output.index("[OK] Dashboard stopped")
        assert listening() == before
        alone, with_child = (metrics["system"] for metrics in seen)
        assert with_child["process_count"] == alone["process_count"] + 1
        assert alone["thread_count"] >= 3  # This one, the viewer, and the collector


class TestReportGeneration:
    """Test the HTML reports of the runtime data."""

    @pytest.mark.usefixtures("light_heap")
    def test_generate_html_report(
        self, sample_action_instance: Any, temp_test_dir: Path
    ) -> None:
        """Test that the pages of the tracer and the memory profiler show one run."""
        tracer = EventTracer()
        memory = MemoryProfiler(enable_tracemalloc=False)
        memory.start()
        for number in range(6):
            trace_operation(tracer, f"event_{number}", sample_action_instance, number)
        memory.take_snapshot()
        memory.stop()

        timeline = temp_test_dir / "timeline.html"
        usage = temp_test_dir / "memory.html"
        export_timeline_html(tracer.get_all_traces(), str(timeline))
        generate_html_report(memory.snapshots, memory.detect_leaks(), str(usage))

        events = embedded_events(timeline)
        assert [e["event_id"] for e in events] == [f"event_{i}" for i in range(6)]
        assert [e["checkpoints"][1]["name"] for e in events] == operations(6)
        shown = shown_in(usage)
        assert shown["Snapshots"] == "2"
        assert shown["Final Memory"] == f"{memory.snapshots[1].total_mb:.1f} MB"
        # The change in the number of objects that the tracer created
        row = re.search(
            r"<td>EventTrace</td>\s*<td>0</td>\s*<td>(\d+)</td>", usage.read_text("utf-8")
        )
        assert row is not None and row[1] == "6"

    def test_report_with_empty_data(self, temp_test_dir: Path) -> None:
        """Test that a run in which nothing was recorded is reported as such."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        report = ReportData("empty", datetime.now(UTC))
        report.add_section(runtime_section(profiler, tracer))
        page = temp_test_dir / "empty.html"
        timeline = temp_test_dir / "timeline.html"
        HTMLReportGenerator().generate(report, str(page))
        export_timeline_html(tracer.get_all_traces(), str(timeline))

        shown = shown_in(page)
        assert shown["Profiled Actions"] == "0"
        assert shown["Traced Events"] == "0"
        assert shown["Total Issues"] == "0"
        assert embedded_events(timeline) == []
        assert generate_latency_report(tracer.get_all_traces()) == "No traces to analyze."

    def test_report_with_large_dataset(
        self, quick_action: Any, temp_test_dir: Path
    ) -> None:
        """Test that no event or action is missing from the reports of a large run."""
        profiler = profiler_in_session()
        tracer = EventTracer()
        for number in range(1000):
            with profiler.profile_action("operation", str(number)):
                trace_operation(tracer, str(number), quick_action, number)
        with pytest.raises(RuntimeError):
            with profiler.profile_action("operation", "failing"):
                quick_action.execute_with_error()

        report = ReportData("large", datetime.now(UTC))
        report.add_section(runtime_section(profiler, tracer))
        page = temp_test_dir / "large.html"
        timeline = temp_test_dir / "timeline.html"
        HTMLReportGenerator().generate(report, str(page))
        export_timeline_html(tracer.get_all_traces(), str(timeline))

        shown = shown_in(page)
        assert shown["Profiled Actions"] == "1001"
        assert shown["Failed Actions"] == "1"
        assert shown["Traced Events"] == "1000"
        assert shown["Total Issues"] == "1"
        assert [e["event_id"] for e in embedded_events(timeline)] == [
            str(number) for number in range(1000)
        ]
        text = generate_latency_report(tracer.get_all_traces())
        counts = re.findall(r"-> (\w+)\n-+\n  Count:  (\d+)", text)
        assert dict(counts) == {
            "screen_capture": "334",
            "pattern_match": "333",
            "input": "333",
        }


def embedded_events(timeline: Path) -> list[dict[str, Any]]:
    """Get the events that the script of a timeline page draws."""
    page = timeline.read_text(encoding="utf-8")
    start = re.search(r"const traces = ", page)
    assert start is not None
    events: list[dict[str, Any]] = json.JSONDecoder().raw_decode(page, start.end())[0]
    return events
