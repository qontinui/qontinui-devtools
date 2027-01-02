"""
Tests for what the report command writes.
"""

import html
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ..cli import TestMigrationCLI
from ..cli_utils.output_formatter import OutputFormatter
from ..core.models import TestResult, TestResults

MESSAGE = "NameError in <module>: größer & kleiner"
VALID_COUNTS = {
    "total_tests": 1,
    "passed_tests": 1,
    "failed_tests": 0,
    "skipped_tests": 0,
    "execution_time": 0.5,
}


@pytest.fixture
def test_directory(tmp_path: Path) -> Path:
    directory = tmp_path / "migrated"
    directory.mkdir()
    return directory


@pytest.fixture
def results_file(tmp_path: Path) -> Path:
    """The file of a run with two passed, one failed and one skipped test."""
    path = tmp_path / "results.json"
    OutputFormatter.save_validation_report(_results(), path)
    return path


def _results() -> TestResults:
    return TestResults(
        total_tests=4,
        passed_tests=2,
        failed_tests=1,
        skipped_tests=1,
        execution_time=1.25,
        individual_results=[
            TestResult("test_good", "test_a.py", True, 0.0, ""),
            TestResult("test_fine", "test_a.py", True, 0.0, ""),
            TestResult("test_bad", "test_b.py", False, 0.0, MESSAGE),
        ],
    )


def _report(directory: Path, output: Path, report_format: str, *options: str) -> tuple[int, str]:
    exit_code = TestMigrationCLI().run(
        [
            "report",
            str(directory),
            "--format",
            report_format,
            "--output",
            str(output),
            *options,
        ]
    )
    return exit_code, output.read_bytes().decode("utf-8", "replace")


def _json_report(directory: Path, output: Path, *options: str) -> Any:
    exit_code, content = _report(directory, output, "json", *options)
    assert exit_code == 0
    return json.loads(content)


def test_report_shows_the_results_of_validate(test_directory: Path, tmp_path: Path) -> None:
    (test_directory / "test_sample.py").write_text(
        "import pytest\n\n"
        "def test_good():\n    assert True\n\n"
        "def test_bad():\n    raise ValueError('wrong <value>')\n\n"
        "def test_later():\n    pytest.skip('later')\n"
    )
    results_file = tmp_path / "results.json"
    assert (
        TestMigrationCLI().run(
            ["validate", str(test_directory), "--report-file", str(results_file)]
        )
        == 1
    )

    results = _json_report(
        test_directory, tmp_path / "report.json", "--results", str(results_file)
    )["test_results"]

    assert results.pop("execution_time") > 0
    assert results == {
        "total_tests": 3,
        "passed_tests": 1,
        "failed_tests": 1,
        "skipped_tests": 1,
        "failures": [
            {
                "test_name": "test_bad",
                "test_file": "test_sample.py",
                "error_message": "ValueError: wrong <value>",
            }
        ],
    }


def test_report_accepts_the_results_of_migrate(test_directory: Path, tmp_path: Path) -> None:
    results_file = tmp_path / "results.json"
    OutputFormatter.save_migration_report(
        _results(), results_file, SimpleNamespace(migration_state={}, config={})
    )

    results = _json_report(
        test_directory, tmp_path / "report.json", "--results", str(results_file)
    )["test_results"]

    assert results["total_tests"] == 4
    assert [failure["test_name"] for failure in results["failures"]] == ["test_bad"]


def test_yaml_report_shows_the_results(
    test_directory: Path, results_file: Path, tmp_path: Path
) -> None:
    yaml = pytest.importorskip("yaml")

    exit_code, content = _report(
        test_directory, tmp_path / "r.yaml", "yaml", "--results", str(results_file)
    )

    assert exit_code == 0
    results = yaml.safe_load(content)["test_results"]
    assert results["skipped_tests"] == 1
    assert results["failures"] == [
        {"test_name": "test_bad", "test_file": "test_b.py", "error_message": MESSAGE}
    ]


def test_text_report_shows_the_results(
    test_directory: Path, results_file: Path, tmp_path: Path
) -> None:
    exit_code, content = _report(
        test_directory, tmp_path / "r.txt", "text", "--results", str(results_file)
    )

    assert exit_code == 0
    assert (
        f"""
Test Results:
  Total: 4
  Passed: 2
  Failed: 1
  Skipped: 1
  Execution Time: 1.25s
  Failed Tests:
    test_bad (test_b.py): {MESSAGE}
"""
        in content
    )


@pytest.mark.parametrize("custom_template", [False, True])
def test_html_report_escapes_the_results(
    test_directory: Path, results_file: Path, tmp_path: Path, custom_template: bool
) -> None:
    options = ["--results", str(results_file)]
    if custom_template:
        template = tmp_path / "template.html"
        template.write_text("<pre>{{REPORT_DATA}}</pre>", encoding="utf-8")
        options += ["--template", str(template)]

    exit_code, content = _report(test_directory, tmp_path / "r.html", "html", *options)

    assert exit_code == 0
    assert "<module>" not in content
    data = content.partition("<pre>")[2].partition("</pre>")[0]
    results = json.loads(html.unescape(data))["test_results"]
    assert results["total_tests"] == 4
    assert results["failures"] == [
        {"test_name": "test_bad", "test_file": "test_b.py", "error_message": MESSAGE}
    ]


def test_pdf_report_escapes_the_results(
    test_directory: Path,
    results_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rl_config = pytest.importorskip("reportlab.rl_config")
    monkeypatch.setattr(rl_config, "pageCompression", 0)

    exit_code, content = _report(
        test_directory, tmp_path / "r.pdf", "pdf", "--results", str(results_file)
    )

    assert exit_code == 0
    assert "Failed: 1" in content
    assert "test_bad" in content
    # reportlab splits the text at each escaped character
    assert "NameError in <module>" in content.replace(") Tj (", "")


@pytest.mark.parametrize(
    "content",
    [
        None,
        b"{not json",
        b"\xff\xfe",
        b"[]",
        b"{}",
        json.dumps({"validation_results": VALID_COUNTS}).encode(),
        json.dumps(
            {
                "validation_results": {**VALID_COUNTS, "failed_tests": "0"},
                "individual_results": [],
            }
        ).encode(),
        json.dumps(
            {
                "validation_results": VALID_COUNTS,
                "individual_results": [{"test_name": "test_a"}],
            }
        ).encode(),
    ],
    ids=[
        "missing",
        "not JSON",
        "not UTF-8",
        "a list",
        "empty",
        "no individual results",
        "count is text",
        "incomplete result",
    ],
)
def test_bad_results_file_writes_no_report(
    test_directory: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    content: bytes | None,
) -> None:
    results_file = tmp_path / "results.json"
    if content is not None:
        results_file.write_bytes(content)
    existing = tmp_path / "existing.html"
    existing.write_text("earlier report")
    options = ["--results", str(results_file)]

    assert _report(test_directory, existing, "html", *options) == (1, "earlier report")
    assert str(results_file) in caplog.text

    new = tmp_path / "new.html"
    assert (
        TestMigrationCLI().run(["report", str(test_directory), "--output", str(new), *options]) == 1
    )
    assert not new.exists()


@pytest.mark.parametrize("report_format", ["html", "json", "yaml", "text"])
def test_report_without_results_names_none(
    test_directory: Path, tmp_path: Path, report_format: str
) -> None:
    if report_format == "yaml":
        pytest.importorskip("yaml")

    exit_code, content = _report(test_directory, tmp_path / "report", report_format)

    assert exit_code == 0
    for text in ("test_results", "Test Results", "not_executed", "coverage"):
        assert text not in content


@pytest.mark.parametrize("option", ["--include-coverage", "--include-diagnostics"])
def test_removed_options_are_usage_errors(
    test_directory: Path, tmp_path: Path, option: str
) -> None:
    with pytest.raises(SystemExit) as error:
        TestMigrationCLI().run(
            ["report", str(test_directory), "--output", str(tmp_path / "r.html"), option]
        )

    assert error.value.code == 2


@pytest.mark.parametrize("sizes", [(10, 50, 20), (50, 10, 20)])
def test_report_names_the_largest_and_smallest_file(
    test_directory: Path, tmp_path: Path, sizes: tuple[int, ...]
) -> None:
    for index, lines in enumerate(sizes):
        (test_directory / f"test_{index}.py").write_text("# größer\n" * lines, encoding="utf-8")

    report = _json_report(test_directory, tmp_path / "report.json")

    assert report["migration_statistics"]["complexity_analysis"] == {
        "total_lines": 80,
        "average_file_size": pytest.approx(80 / 3),
        "largest_file": {
            "file": str(test_directory / f"test_{sizes.index(50)}.py"),
            "lines": 50,
        },
        "smallest_file": {
            "file": str(test_directory / f"test_{sizes.index(10)}.py"),
            "lines": 10,
        },
    }


def test_file_that_matches_both_patterns_is_counted_once(
    test_directory: Path, tmp_path: Path
) -> None:
    (test_directory / "test_x_test.py").write_text("assert True\n")

    report = _json_report(test_directory, tmp_path / "report.json")

    assert report["summary"]["total_test_files"] == 1
    assert report["summary"]["test_file_list"] == ["test_x_test.py"]
    assert report["migration_statistics"]["total_migrated_files"] == 1
    assert report["migration_statistics"]["complexity_analysis"]["total_lines"] == 1
