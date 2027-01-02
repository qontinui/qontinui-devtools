"""scripts/check_test_run.py: the proof that a CI run ran the suite."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_test_run.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_test_run", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before executing, as @dataclass resolves its module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check = _load_script()


def case(name: str, inside: str = "") -> str:
    return f'<testcase classname="tests.a" name="{name}" time="0.1">{inside}</testcase>'


def skip(reason: str, kind: str = "pytest.skip") -> str:
    return f'<skipped type="{kind}" message="{reason}">where</skipped>'


def error(message: str) -> str:
    return f'<error message="{message}">trace</error>'


FAILURE = '<failure message="assert 0">trace</failure>'


class Checker:
    """Runs the script on a JUnit file and keeps what it wrote to the run summary."""

    def __init__(self, directory: Path) -> None:
        self.junit = directory / "junit.xml"
        self.summary = directory / "summary.md"

    def write(self, *cases: str) -> None:
        self.junit.write_text(
            '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" '
            f'time="90.0">{"".join(cases)}</testsuite></testsuites>',
            encoding="utf-8",
        )

    def run(self, *options: str, min_ran: int = 1) -> tuple[int, str]:
        needed = ["--min-ran", str(min_ran), "--budget-minutes", "5"]
        code = check.main([str(self.junit), *needed, *options])
        return code, self.summary.read_text(encoding="utf-8")


@pytest.fixture
def checker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Checker:
    made = Checker(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(made.summary))
    return made


def test_enough_tests_pass(checker: Checker, capsys: pytest.CaptureFixture[str]) -> None:
    checker.write(case("one"), case("two"), case("three"))
    code, report = checker.run(min_ran=3)
    assert code == 0
    assert "- ran: 3 (at least 3 expected)" in report
    assert "- pytest minutes: 1.5" in report
    assert "FAILED" not in report
    assert capsys.readouterr().out.strip() == report.strip()


def test_one_test_too_few_fails(checker: Checker) -> None:
    checker.write(case("one"), case("two"))
    code, report = checker.run(min_ran=3)
    assert code == 1
    assert "only 2 tests ran, at least 3 expected" in report
    assert "lower --min-ran in .github/workflows/ci.yml" in report


def test_a_failed_test_did_run(checker: Checker) -> None:
    checker.write(case("one"), case("two", FAILURE))
    code, report = checker.run(min_ran=2)
    assert code == 0  # The step that runs pytest fails the job
    assert "- failed: 1\n" in report


def test_the_process_fails_on_a_bad_file(checker: Checker) -> None:
    checker.junit.write_text("<testsuites>", encoding="utf-8")
    command = [sys.executable, str(SCRIPT), str(checker.junit)]
    options = ["--min-ran", "1", "--budget-minutes", "5"]
    done = subprocess.run([*command, *options], capture_output=True, text=True)
    assert done.returncode == 1, done.stderr
    assert "no usable test report" in done.stdout


def test_the_run_summary_keeps_what_it_had(checker: Checker) -> None:
    checker.summary.write_text("of an earlier step\n", encoding="utf-8")
    checker.write(case("one"))
    assert checker.run()[1].startswith("of an earlier step\n### Test run")


def test_an_empty_run_fails_whatever_the_minimum(checker: Checker) -> None:
    checker.write()
    code, report = checker.run(min_ran=0)
    assert code == 1
    assert "no test ran" in report


@pytest.mark.parametrize("content", [None, "", "<testsuites><testsuite>"])
def test_a_missing_empty_or_cut_off_file_fails(checker: Checker, content: str | None) -> None:
    if content is not None:
        checker.junit.write_text(content, encoding="utf-8")
    code, report = checker.run()
    assert code == 1
    assert "no usable test report" in report


@pytest.mark.parametrize(("kind", "label"), [("pytest.skip", ""), ("pytest.xfail", "xfail: ")])
def test_a_skip_that_is_not_named_fails(checker: Checker, kind: str, label: str) -> None:
    checker.write(case("one"), case("two", skip("no GPU → none", kind)))
    code, report = checker.run()
    assert code == 1
    assert "1 skipped without --allow-skip" in report
    assert f"- `tests.a::two` (NOT ALLOWED): {label}no GPU → none" in report


def test_only_the_named_skip_is_allowed(checker: Checker) -> None:
    checker.write(case("one"), case("two[x]", skip("no GPU")))
    code, report = checker.run("--allow-skip", "tests.a::two[x]")
    assert code == 0
    assert "- `tests.a::two[x]` (allowed): no GPU" in report

    checker.write(case("one"), case("two[x]", skip("no GPU")), case("two[y]", skip("no GPU")))
    assert checker.run("--allow-skip", "tests.a::two[x]")[0] == 1


def test_an_allowed_skip_does_not_count_as_run(checker: Checker) -> None:
    checker.write(case("one"), case("two", skip("no GPU")))
    code, report = checker.run("--allow-skip", "tests.a::two", min_ran=2)
    assert code == 1
    assert "only 1 tests ran, at least 2 expected" in report


@pytest.mark.parametrize(
    ("minutes_ago", "expected"),
    [(10, "budget 5: OVER BUDGET"), (1, "budget 5: within budget")],
)
def test_the_budget_is_reported_and_never_fails(
    checker: Checker, minutes_ago: int, expected: str
) -> None:
    checker.write(case("one"))
    code, report = checker.run("--started-at", str(int(time.time()) - minutes_ago * 60))
    assert code == 0
    assert expected in report


@pytest.mark.parametrize("start", [[], ["--started-at", ""], ["--started-at", " "]])
def test_an_unknown_start_is_never_within_budget(checker: Checker, start: list[str]) -> None:
    checker.write(case("one"))
    code, report = checker.run(*start)
    assert code == 0
    assert "job minutes: UNKNOWN" in report
    assert "within budget" not in report


def test_a_failure_with_a_teardown_error_counts_once(checker: Checker) -> None:
    teardown = error("failed on teardown with KeyError")
    checker.write(case("one", FAILURE), case("one", teardown), case("one"))
    code, report = checker.run(min_ran=2)
    assert code == 1
    assert "- tests: 1\n" in report
    assert "- failed: 1\n" in report


def test_a_skipped_test_with_a_teardown_error_did_not_run(checker: Checker) -> None:
    both = skip("no") + error("failed on teardown with KeyError")
    checker.write(case("one"), case("two", both))
    code, report = checker.run(min_ran=2)
    assert code == 1
    assert "- ran: 1 " in report
    assert "tests.a::two` (NOT ALLOWED)" in report


@pytest.mark.parametrize(
    "message",
    ["collection failure", "failed on setup with KeyError", "worker 'gw0' crashed"],
)
def test_a_test_that_did_not_start_or_crashed_did_not_run(checker: Checker, message: str) -> None:
    checker.write(case("one"), case("two", error(message)))
    code, report = checker.run(min_ran=2)
    assert code == 1
    assert "- ran: 1 " in report
    assert "- did not start or crashed: 1" in report
