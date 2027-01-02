"""Names, paths and messages from a scanned project are printed as they are.

Rich reads "[...]" as styling: "[id]" is dropped and an unmatched "[/x]" raises
MarkupError. ":a:" is read as an emoji.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner, Result
from qontinui_devtools import (
    architecture,
    code_quality,
    dependencies,
    devtools_cli,
    regression,
    type_analysis,
)
from qontinui_devtools.ci import pr_comment, pre_commit_hooks, quality_gates
from qontinui_devtools.cross_language.id_type_checker import (
    IDTypeChecker,
    IssueSeverity,
)
from qontinui_devtools.import_analysis import circular_detector as python_cycles
from qontinui_devtools.import_analysis.ast_utils import ImportStatement
from qontinui_devtools.import_analysis.fix_suggester import FixSuggestion
from qontinui_devtools.rust_analysis import circular_detector as rust_cycles
from qontinui_devtools.typescript_analysis import circular_detector as ts_cycles
from qontinui_devtools.typescript_analysis.ts_utils import (
    ImportStatement as TSImportStatement,
)

# "[id]" would be dropped, "[/x]" would crash and ":a:" would become an emoji
NAME = "[id]:a:[/x]"
# A directory "[id]", then a directory "a[" holding a directory "x]"
FOLDER = Path("[id]", "a[", "x]")


@pytest.fixture(autouse=True)
def wide_consoles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep rich from wrapping or cutting what the tests look for."""
    monkeypatch.setenv("COLUMNS", "2000")
    for module in (devtools_cli, pre_commit_hooks, pr_comment, quality_gates):
        monkeypatch.setattr(module.console, "_width", 2000)


def write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def invoke(*arguments: str) -> Result:
    result = CliRunner().invoke(devtools_cli.main, list(arguments))
    assert "MarkupError" not in result.output, result.output
    return result


def test_import_check_of_a_folder_named_like_markup(tmp_path: Path) -> None:
    root = tmp_path / FOLDER
    write(root, "one.py", "import two\n")
    write(root, "two.py", "import one\n")
    write(root, "broken.py", "def broken(:\n")

    result = invoke("import", "check", str(root))

    assert result.exit_code == 0, result.output
    assert str(root) in result.output
    assert str(root / "broken.py") in result.output
    assert "Found 1 circular dependencies" in result.output


@pytest.mark.parametrize("options", [[], ["--strict"]])
def test_import_check_fails_if_the_analysis_fails(
    options: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_detector: object) -> None:
        raise RuntimeError(NAME)

    monkeypatch.setattr(python_cycles.CircularDependencyDetector, "analyze", fail)

    result = invoke("import", "check", str(tmp_path), *options)

    assert result.exit_code == 1, result.output
    assert f"Error during analysis: {NAME}" in result.output


def test_python_cycle_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    detector = python_cycles.CircularDependencyDetector(str(tmp_path))
    source = tmp_path / FOLDER / "one.py"
    statement = ImportStatement(NAME, [], False, 1, str(source))
    suggestion = FixSuggestion(NAME, NAME, "items: list[str] = []", [])
    cycle = python_cycles.CircularDependency(
        ["one[", "x]two"], [statement], suggestion, "high"
    )

    detector.generate_rich_report([cycle])

    output = capsys.readouterr().out
    assert "one[ → x]two" in output
    assert f"{FOLDER / 'one.py'}:1: import {NAME}" in output
    assert f"Fix type: {NAME}" in output
    assert f"Description: {NAME}" in output
    assert "items: list[str] = []" in output


def test_typescript_analysis_of_a_dynamic_route(tmp_path: Path) -> None:
    branches = "".join(f"    if (value === {n}) {{ return {n}; }}\n" for n in range(15))
    write(
        tmp_path,
        "app/[id]/page.ts",
        f"export function unused(value: any) {{\n{branches}    return 0;\n}}\n",
    )

    result = invoke("ts", "analyze", str(tmp_path))

    assert result.exit_code == 0, result.output
    # In the dead code, type coverage and complexity tables
    assert result.output.count("app/[id]/page.ts") >= 3


def test_typescript_cycle_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    detector = ts_cycles.CircularDependencyDetector(str(tmp_path))
    statement = TSImportStatement("./[id]", [], None, None, False, 3, "")
    cycle = ts_cycles.CircularDependency(
        ["app/[id]", "b", "app/[id]"], [statement], "high"
    )

    detector.generate_rich_report([cycle])

    output = capsys.readouterr().out
    assert "   app/[id]\n" in output
    assert "imports from './[id]' (line 3)" in output


def test_rust_analysis_of_a_folder_named_like_markup(tmp_path: Path) -> None:
    root = tmp_path / FOLDER
    write(
        root,
        "[id].rs",
        "pub unsafe fn unused_thing(p: *const u8) -> u8 {\n    unsafe { *p }\n}\n",
    )
    reports = tmp_path / "[id]reports"

    result = invoke(
        "rust", "analyze", str(root), "--verbose", "--output-dir", str(reports)
    )

    assert result.exit_code == 0, result.output
    assert f"Analyzing Rust project: {root}" in result.output
    assert "[id].rs: 2 blocks" in result.output  # Top files with unsafe code
    assert str(reports / "complexity.txt") in result.output


def test_rust_cycle_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    detector = rust_cycles.CircularDependencyDetector(str(tmp_path))
    cycle = rust_cycles.RustCircularDependency(
        ["crate::a::b[", "x]"], "high", [str(tmp_path / FOLDER / "mod.rs")]
    )

    detector.generate_rich_report([cycle])

    output = capsys.readouterr().out
    assert "crate::a::b[ -> x]" in output
    assert str(FOLDER / "mod.rs") in output


def test_id_type_report(capsys: pytest.CaptureFixture[str]) -> None:
    checker = IDTypeChecker()
    field = SimpleNamespace(
        file_path=Path("[id].ts"),
        line_number=1,
        name="x]",
        struct_or_interface="a[",
    )
    checker.issues = [
        SimpleNamespace(
            severity=IssueSeverity.ERROR,
            field=field,
            message=NAME,
            suggestion="use list[str]",
        )
    ]

    checker.generate_rich_report()

    output = capsys.readouterr().out
    for text in ("[id].ts:1", "a[.x]", NAME, "use list[str]"):
        assert text in output


def test_concurrency_check(tmp_path: Path) -> None:
    root = tmp_path / FOLDER
    write(
        root,
        "worker.py",
        "import threading\n\n"
        "cache = {}\n\n\n"
        "def put(key):\n"
        "    cache[key] = cache.get(key, 0) + 1\n\n\n"
        "threading.Thread(target=put).start()\n",
    )
    write(root, "broken.py", "def broken(:\n")

    result = invoke("concurrency", "check", str(root), "--detailed")

    assert result.exit_code == 0, result.output
    assert "Race Condition in" in result.output
    assert f"Not analyzed: {root / 'broken.py'}" in result.output


def test_god_class_and_srp_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    god_class = SimpleNamespace(
        severity="high",
        name=NAME,
        line_count=1,
        method_count=1,
        file_path=FOLDER,
        line_start=1,
        lcom=1.0,
        responsibilities=["list[str]"],
    )
    extraction = SimpleNamespace(
        new_class_name="New[id]", methods_to_extract=[], estimated_lines=1
    )
    violation = SimpleNamespace(
        severity="high",
        class_name=NAME,
        file_path=FOLDER,
        line_number=1,
        clusters=[SimpleNamespace(name="c[id]", methods=["m[id]"], confidence=1.0)],
        recommendation="r[id]",
        suggested_refactorings=["s[id]"],
    )

    class GodClasses:
        def __init__(self, **_options: Any) -> None:
            pass

        def analyze_directory(self, _path: str) -> list[Any]:
            return [god_class]

        def suggest_extractions(self, _cls: Any) -> list[Any]:
            return [extraction]

    class SRP:
        stats = {"files_analyzed": 1, "classes_analyzed": 1, "violations_found": 1}

        def __init__(self, **_options: Any) -> None:
            pass

        def analyze_directory(self, _path: str, **_options: Any) -> list[Any]:
            return [violation]

    monkeypatch.setattr(architecture, "GodClassDetector", GodClasses)
    monkeypatch.setattr(architecture, "SRPAnalyzer", SRP)

    gods = invoke("architecture", "god-classes", str(tmp_path), "--detail", "high")
    srp = invoke("architecture", "srp", str(tmp_path), "--detail", "high")

    for text in (NAME, "list[str]", "New[id]"):
        assert text in gods.output
    for text in (NAME, "c[id]", "m[id]", "r[id]", "s[id]"):
        assert text in srp.output


def test_dead_code_and_cohesion_results(
    capsys: pytest.CaptureFixture[str],
) -> None:
    dead = SimpleNamespace(
        type="function",
        name=NAME,
        confidence=1.0,
        file_path=FOLDER,
        line_number=1,
        reason="r[id]",
    )
    cohesion = SimpleNamespace(
        name=f"C{NAME}",
        cohesion_score="poor",
        file_path=FOLDER,
        lcom=1.0,
        lcom4=3.0,
        tcc=0.0,
        lcc=0.0,
    )
    coupling = SimpleNamespace(
        name="app.[id]",
        efferent_coupling=1,
        afferent_coupling=1,
        instability=0.5,
        distance_from_main=0.5,
        coupling_score="good",
    )

    devtools_cli._display_dead_code_results([dead], 0.5)
    devtools_cli._display_cohesion_section([cohesion])
    devtools_cli._display_coupling_section([coupling], 10, True)

    output = capsys.readouterr().out
    for text in (f"• {NAME}", "r[id]", f"C{NAME}", "app.[id]"):
        assert text in output


def test_type_dependency_and_regression_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = SimpleNamespace(
        file_path=FOLDER,
        line_number=1,
        item_type="return",
        get_full_name=lambda: NAME,
        suggested_type="list[str]",
        confidence=1.0,
        reason="r[id]",
    )
    coverage = SimpleNamespace(
        coverage_percentage=0.0,
        fully_typed_functions=0,
        total_functions=1,
        typed_parameters=0,
        total_parameters=0,
        parameter_coverage=0.0,
        typed_returns=0,
        total_returns=1,
        return_coverage=0.0,
        any_usage_count=0,
    )
    types = SimpleNamespace(
        overall_coverage=coverage,
        files_analyzed=1,
        analysis_time=0.0,
        untyped_items=[item],
        get_sorted_untyped_items=lambda limit: [item],
    )
    dependency = SimpleNamespace(
        name="qontinui[mcp]", current_version="1", latest_version="2"
    )
    health = SimpleNamespace(
        total_dependencies=1,
        outdated_count=1,
        total_vulnerabilities=0,
        get_outdated_dependencies=lambda: [dependency],
    )
    found = SimpleNamespace(
        change_type=SimpleNamespace(value="removed"), description=NAME
    )
    monkeypatch.setattr(
        type_analysis,
        "TypeAnalyzer",
        lambda **_: SimpleNamespace(analyze_directory=lambda _path: types),
    )
    monkeypatch.setattr(
        dependencies,
        "DependencyHealthChecker",
        lambda: SimpleNamespace(check_health=lambda _path: health),
    )
    monkeypatch.setattr(
        regression,
        "RegressionDetector",
        lambda: SimpleNamespace(
            detect_regressions=lambda *_: SimpleNamespace(issues=[found])
        ),
    )
    assert code_quality  # Imported so that every patched package is loaded

    typed = invoke("types", "coverage", str(tmp_path), "--suggest")
    deps = invoke("deps", "check", str(tmp_path), "--update")
    changes = invoke("regression", "check", str(tmp_path))

    for text in (NAME, "Suggestion: list[str]", "Reason: r[id]"):
        assert text in typed.output
    assert "poetry add qontinui[mcp]@^2" in deps.output
    assert f"removed: {NAME}" in changes.output


def test_race_hook(tmp_path: Path) -> None:
    source = write(tmp_path / FOLDER, "broken.py", "def f(:\n")

    result = CliRunner().invoke(pre_commit_hooks.check_race_conditions, [str(source)])

    assert result.exit_code == 1, result.output
    assert f"Could not analyze {source}" in result.output


def test_complexity_hook(tmp_path: Path) -> None:
    pytest.importorskip("radon")
    source = write(
        tmp_path / FOLDER,
        "branch.py",
        "def pick(x):\n    if x:\n        return 1\n    return 0\n",
    )

    result = CliRunner().invoke(
        pre_commit_hooks.check_complexity, [str(source), "--max-complexity", "1"]
    )

    assert f"pick in {source}" in result.output, result.output


def test_quality_gates_name_a_missing_file(
    capsys: pytest.CaptureFixture[str],
) -> None:
    quality_gates.QualityGateChecker().check_god_classes(f"{NAME}.json", 0)

    assert f"{NAME}.json not found" in capsys.readouterr().out


def test_pr_comment_preview(tmp_path: Path) -> None:
    data = write(
        tmp_path,
        "cycles.json",
        json.dumps({"cycles": [["app.[id]", "b[/x]"]]}),
    )
    output = tmp_path / "[id].md"

    result = CliRunner().invoke(
        pr_comment.generate_comment,
        ["--circular-deps", str(data), "--output", str(output)],
    )

    assert result.exit_code == 0, result.output
    assert f"PR comment generated: {output}" in result.output
    assert "app.[id]" in result.output
    assert "b[/x]" in result.output
