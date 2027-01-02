"""
Tests for the command-line interface.
"""

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from ..cli import TestMigrationCLI, main
from ..cli_utils.config_loader import ConfigLoader

JAVA_TESTS = {
    "CalculatorTest.java": """
package com.example.calculator;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Assertions;

public class CalculatorTest {

    @Test
    public void testAddition() {
        Assertions.assertEquals(5, 2 + 3);
    }
}
""",
    "DatabaseIntegrationTest.java": """
package com.example.integration;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;

@SpringBootTest
public class DatabaseIntegrationTest {

    @Test
    public void testDatabaseConnection() {
    }
}
""",
    "BrobotGuiTest.java": """
package com.example.gui;

import org.junit.jupiter.api.Test;
import io.github.jspinak.brobot.mock.Mock;

public class BrobotGuiTest {

    @Test
    public void testLoginFlow() {
    }
}
""",
}


@pytest.fixture
def java_tests(tmp_path: Path) -> Path:
    """A source directory with a unit, an integration and a Brobot test."""
    source = tmp_path / "brobot_tests"
    source.mkdir()
    for name, content in JAVA_TESTS.items():
        (source / name).write_text(content)
    return source


@pytest.fixture
def cli() -> TestMigrationCLI:
    return TestMigrationCLI()


def test_discover_saves_every_test_file(
    cli: TestMigrationCLI, java_tests: Path, tmp_path: Path
) -> None:
    output_file = tmp_path / "discovered.json"

    exit_code = cli.run(["discover", str(java_tests), "--output-file", str(output_file)])

    assert exit_code == 0
    discovered = json.loads(output_file.read_text())
    assert {test["name"]: test["type"] for test in discovered["test_files"]} == {
        "CalculatorTest.java": "unit",
        "DatabaseIntegrationTest.java": "integration",
        "BrobotGuiTest.java": "unit",
    }


def test_dry_run_lists_targets_and_writes_no_test(
    cli: TestMigrationCLI,
    java_tests: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "output"

    exit_code = cli.run(["migrate", str(java_tests), str(target), "--dry-run"])

    assert exit_code == 0
    assert str(target / "Calculator_test.py") in capsys.readouterr().out
    assert not target.exists()


def test_migrate_fails_while_nothing_is_translated(
    cli: TestMigrationCLI,
    java_tests: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = tmp_path / "output"

    assert cli.run(["migrate", str(java_tests), str(target)]) == 1

    assert "nothing will be translated" in capsys.readouterr().out
    assert "3 files not migrated" in caplog.text
    assert "CalculatorTest.java" in caplog.text
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("dry_run", [[], ["--dry-run"]], ids=["run", "dry run"])
def test_migrate_fails_without_java_tests(
    cli: TestMigrationCLI, tmp_path: Path, dry_run: list[str]
) -> None:
    source = tmp_path / "source"
    source.mkdir()

    assert cli.run(["migrate", str(source), str(tmp_path / "out"), *dry_run]) == 1


def test_validate_fails_without_test_files(cli: TestMigrationCLI, tmp_path: Path) -> None:
    assert cli.run(["validate", str(tmp_path)]) == 1


def test_validate_names_the_failed_test(
    cli: TestMigrationCLI, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "test_sample.py").write_text("def test_wrong():\n    assert 1 == 2\n")

    cli.run(["validate", str(tmp_path)])

    assert "  - test_wrong: assert 1 == 2" in capsys.readouterr().out


def test_missing_config_file_is_an_error(
    cli: TestMigrationCLI, java_tests: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert cli.run(["--config", "nosuch.json", "discover", str(java_tests)]) == 1
    assert "nosuch.json" in caplog.text


@pytest.mark.parametrize(("verbosity", "shown"), [("-vv", False), ("-vvv", True)])
def test_traceback_of_a_command_error(
    java_tests: Path, tmp_path: Path, verbosity: str, shown: bool
) -> None:
    config_file = tmp_path / "bad.json"
    config_file.write_text("{")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "qontinui_devtools.brobot_migration.cli",
            verbosity,
            "--config",
            str(config_file),
            "discover",
            str(java_tests),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 1
    assert ("Traceback" in result.stderr) is shown


@pytest.mark.parametrize(
    ("body", "exit_code", "passed", "failed"),
    [
        ("def test_sample():\n    assert 1 == 1\n", 0, 1, 0),
        ("def test_sample():\n    assert 1 == 2\n", 1, 0, 1),
        ("import no_such_module\n", 1, 0, 1),
        ("# no test\n", 1, 0, 1),
        ("import pytest\n\ndef test_sample():\n    pytest.skip('x')\n", 1, 0, 0),
    ],
    ids=["passing", "failing", "import error", "no test", "only skipped"],
)
def test_validate_runs_the_tests_of_a_relative_directory(
    cli: TestMigrationCLI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    exit_code: int,
    passed: int,
    failed: int,
) -> None:
    (tmp_path / "migrated").mkdir()
    (tmp_path / "migrated" / "test_sample.py").write_text(body)
    report_file = tmp_path / "report.json"
    monkeypatch.chdir(tmp_path)

    assert cli.run(["validate", "migrated", "--report-file", str(report_file)]) == exit_code

    results = json.loads(report_file.read_text())["validation_results"]
    assert (results["passed_tests"], results["failed_tests"]) == (passed, failed)


def test_no_command_prints_help(
    cli: TestMigrationCLI, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.run([]) == 1
    help_text = capsys.readouterr().out
    for command in ("discover", "migrate", "validate", "report", "config"):
        assert command in help_text


def test_runs_as_a_module(tmp_path: Path) -> None:
    config_file = tmp_path / "config.json"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "qontinui_devtools.brobot_migration.cli",
            "config",
            "--create",
            "--output",
            str(config_file),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert config_file.exists()


def test_configured_patterns_reach_the_commands(
    cli: TestMigrationCLI,
    java_tests: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "source_directories": [str(java_tests)],
                "target_directory": str(tmp_path / "out"),
                "exclude_patterns": ["*/Calculator*"],
            }
        )
    )
    config = ["--config", str(config_file)]

    for command in (
        ["discover", str(java_tests)],
        ["migrate", str(java_tests), str(tmp_path / "out"), "--dry-run"],
    ):
        assert cli.run([*config, *command]) == 0
        output = capsys.readouterr().out
        assert "DatabaseIntegrationTest" in output
        assert "CalculatorTest" not in output


@pytest.mark.parametrize(
    ("configured", "flags", "nested"),
    [
        (True, [], True),
        (True, ["--no-preserve-structure"], False),
        (False, [], False),
        (False, ["--preserve-structure"], True),
    ],
)
def test_structure_flag_overrides_the_configuration_file(
    cli: TestMigrationCLI,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    configured: bool,
    flags: list[str],
    nested: bool,
) -> None:
    source = tmp_path / "java"
    (source / "math").mkdir(parents=True)
    (source / "math" / "CalculatorTest.java").write_text(
        "import org.junit.jupiter.api.Test;\nclass CalculatorTest { @Test void adds() {} }\n"
    )
    target = tmp_path / "out"
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "source_directories": [str(source)],
                "target_directory": str(target),
                "preserve_structure": configured,
            }
        )
    )

    command = ["migrate", str(source), str(target), "--dry-run", *flags]
    assert cli.run(["--config", str(config_file), *command]) == 0

    expected = target / "math" if nested else target
    assert f"-> {expected / 'Calculator_test.py'}" in capsys.readouterr().out


@pytest.mark.parametrize("configured", [[], ["elsewhere"], ["java/math"]])
def test_command_line_source_overrides_the_configuration_file(
    cli: TestMigrationCLI,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    configured: list[str],
) -> None:
    source = tmp_path / "java"
    (source / "math").mkdir(parents=True)
    (source / "math" / "CalculatorTest.java").write_text(
        "import org.junit.jupiter.api.Test;\nclass CalculatorTest { @Test void adds() {} }\n"
    )
    target = tmp_path / "out"
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "source_directories": [str(tmp_path / name) for name in configured],
                "target_directory": str(tmp_path / "configured_out"),
            }
        )
    )

    command = ["migrate", str(source), str(target), "--dry-run"]
    assert cli.run(["--config", str(config_file), *command]) == 0

    assert f"-> {target / 'math' / 'Calculator_test.py'}" in capsys.readouterr().out


def test_command_line_directories_replace_the_configured_ones(
    cli: TestMigrationCLI, tmp_path: Path
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps({"source_directories": ["a"], "target_directory": "b"})
    )
    args = cli.parser.parse_args(
        ["--config", str(config_file), "migrate", "source", "target"]
    )

    config = ConfigLoader.load_or_create(args)

    assert config.source_directories == [Path("source")]
    assert config.target_directory == Path("target")


def test_unreadable_file_is_reported(
    cli: TestMigrationCLI,
    java_tests: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    unreadable = java_tests / "CafeTest.java"
    unreadable.write_bytes("// caf\u00e9\nimport org.junit.Test;".encode("latin-1"))
    migrate = ["migrate", str(java_tests), str(tmp_path / "out")]

    for command in (["discover", str(java_tests)], [*migrate, "--dry-run"]):
        assert cli.run(command) == 1
        assert f"Warning: Could not read {unreadable}" in capsys.readouterr().out
        assert "1 files could not be read" in caplog.text
        caplog.clear()

    assert cli.run(migrate) == 1
    assert "4 files not migrated" in caplog.text
    assert f"Failed to migrate {unreadable}: cannot be read" in caplog.text


def test_only_unreadable_files_are_reported(
    cli: TestMigrationCLI, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "CafeTest.java").write_bytes(b"// caf\xe9")

    assert cli.run(["migrate", str(tmp_path), str(tmp_path / "out")]) == 1

    assert "1 files not migrated" in caplog.text


def test_migrate_does_not_overwrite(
    cli: TestMigrationCLI,
    java_tests: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    migrate = ["migrate", str(java_tests), str(tmp_path / "out")]
    (tmp_path / "out").mkdir()
    finished = tmp_path / "out" / "Calculator_test.py"
    finished.write_text("def test_mine():\n    pass\n")
    caplog.clear()

    assert cli.run(migrate) == 1

    assert finished.read_text() == "def test_mine():\n    pass\n"
    assert f"{finished} already exists and was not overwritten" in caplog.text


TRANSLATION = '''"""Migrated."""


class TestMigrated:
    def test_sum(self):
        open({marker!r}, "w")
'''


@pytest.fixture
def llm_script(tmp_path: Path) -> Path:
    """A command that saves its arguments and prints a translation."""
    translation = TRANSLATION.format(marker=str(tmp_path / "executed"))
    script = tmp_path / "llm.py"
    script.write_text(
        "import os, pathlib, sys\n"
        f"calls = pathlib.Path({str(tmp_path / 'calls')!r})\n"
        "calls.mkdir(exist_ok=True)\n"
        "assert os.listdir() == []\n"
        "number = len(list(calls.iterdir()))\n"
        "(calls / str(number)).write_text('\\0'.join(sys.argv[1:]))\n"
        f"print({translation!r})\n"
    )
    return script


def llm_command(script: Path) -> list[str]:
    template = f"{shlex.join([sys.executable, str(script)])} --ask {{prompt}}"
    return ["--llm-command", template]


def test_llm_command_translates_and_does_not_run(
    cli: TestMigrationCLI,
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = tmp_path / "out"
    report_file = tmp_path / "report.json"
    migrate = ["migrate", str(java_tests), str(target), *llm_command(llm_script)]

    assert cli.run([*migrate, "--report-file", str(report_file)]) == 0

    translated = (target / "Calculator_test.py").read_text()
    assert translated.startswith('"""Migrated."""\nimport pytest\n')
    assert len(list(target.iterdir())) == 3
    output = capsys.readouterr().out
    assert "Sending the Java source of 3 files" in output
    assert "3 files translated. Their tests were not run" in output
    assert f"validate {target}" in output
    assert "Passed:" not in output
    assert not (tmp_path / "executed").exists()
    assert json.loads(report_file.read_text())["migration_results"] is None

    # A report cannot show results that were never measured
    report = tmp_path / "report.html"
    options = ["--results", str(report_file), "--output", str(report)]
    assert cli.run(["report", str(target), *options]) == 1
    assert "migrate ran no tests" in caplog.text
    assert not report.exists()

    # Each call got the whole Java code in one argument
    calls = [path.read_text().split("\0") for path in (tmp_path / "calls").iterdir()]
    assert [len(arguments) for arguments in calls] == [2, 2, 2]
    for java_code in JAVA_TESTS.values():
        assert any(java_code in prompt for _, prompt in calls)


def test_failed_llm_command_is_explained_and_can_be_retried(
    cli: TestMigrationCLI,
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = tmp_path / "out"
    migrate = ["migrate", str(java_tests), str(target), *llm_command(llm_script)]
    working = llm_script.read_text()
    llm_script.write_text("import sys\nsys.exit('quota exceeded')\n")

    assert cli.run(migrate) == 1

    assert "3 files not migrated" in caplog.text
    assert "CalculatorTest.java: not translated: " in caplog.text
    assert "quota exceeded" in caplog.text
    assert "files translated" not in capsys.readouterr().out
    assert list(target.iterdir()) == []

    llm_script.write_text(working)
    assert cli.run(migrate) == 0
    assert len(list(target.iterdir())) == 3


def test_incomplete_llm_translation_is_not_written(
    cli: TestMigrationCLI,
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    answer = "Imports:\n```python\nimport pytest\n```\nCode:\n```python\nclass TestA: pass\n```"
    llm_script.write_text(f"print({answer!r})\n")
    target = tmp_path / "out"
    command = ["migrate", str(java_tests), str(target), *llm_command(llm_script)]
    assert cli.run(command) == 1

    assert "Only 0 of 1 tests are translated" in caplog.text
    rejected = target / "Calculator_test.py.1.rejected"
    assert f"The answer is in {rejected}" in caplog.text
    assert rejected.read_text().strip() == answer
    assert list(target.glob("*.py")) == []

    # A user may have started to repair it
    rejected.write_text("repaired")
    assert cli.run(command) == 1
    assert rejected.read_text() == "repaired"
    assert (target / "Calculator_test.py.2.rejected").exists()


def test_answer_that_cannot_be_saved_does_not_stop_the_run(
    cli: TestMigrationCLI,
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm_script.write_text("print('no code')\n")

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    migrate = ["migrate", str(java_tests), str(tmp_path / "out"), *llm_command(llm_script)]
    monkeypatch.setattr(Path, "write_text", fail)

    assert cli.run(migrate) == 1

    assert "3 files not migrated" in caplog.text
    assert "could not be saved: disk full" in caplog.text


def test_translated_tests_are_not_run_by_a_later_migrate(
    cli: TestMigrationCLI, java_tests: Path, llm_script: Path, tmp_path: Path
) -> None:
    migrate = ["migrate", str(java_tests), str(tmp_path / "out")]
    assert cli.run([*migrate, *llm_command(llm_script)]) == 0

    # The translation would create a file
    assert cli.run(migrate) == 1

    assert not (tmp_path / "executed").exists()


def test_llm_output_in_another_encoding_is_not_written(
    cli: TestMigrationCLI,
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm_script.write_text("import sys\nsys.stdout.buffer.write(b'gr\\xf6\\xdfer')\n")
    target = tmp_path / "out"

    assert cli.run(["migrate", str(java_tests), str(target), *llm_command(llm_script)]) == 1

    assert "not in the system's encoding" in caplog.text
    assert list(target.iterdir()) == []


@pytest.mark.parametrize(
    ("template", "error"),
    [
        ("python --ask prompt", "does not contain {prompt}"),
        ("", "does not contain {prompt}"),
        ("python '{prompt}", "cannot be split"),
        ("no-such-program {prompt}", "not found: no-such-program"),
    ],
    ids=["no placeholder", "empty", "open quote", "no program"],
)
def test_unusable_llm_command_writes_nothing(
    cli: TestMigrationCLI,
    java_tests: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    template: str,
    error: str,
) -> None:
    target = tmp_path / "out"

    command = ["migrate", str(java_tests), str(target), "--llm-command", template]
    assert cli.run(command) == 1

    assert error in caplog.text
    assert not target.exists()


def test_llm_command_found_by_a_relative_path(
    cli: TestMigrationCLI,
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm_script.write_text(f"#!{sys.executable}\n{llm_script.read_text()}")
    llm_script.chmod(0o755)
    monkeypatch.chdir(tmp_path)

    command = ["migrate", "brobot_tests", "out", "--llm-command", "./llm.py {prompt}"]
    assert cli.run(command) == 0


def test_dry_run_does_not_call_the_llm(
    cli: TestMigrationCLI, java_tests: Path, llm_script: Path, tmp_path: Path
) -> None:
    command = ["migrate", str(java_tests), str(tmp_path / "out"), "--dry-run"]

    assert cli.run([*command, *llm_command(llm_script)]) == 0

    assert not (tmp_path / "calls").exists()
    assert not (tmp_path / "out").exists()


def test_llm_command_does_not_appear_in_the_log(
    cli: TestMigrationCLI,
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    option, template = llm_command(llm_script)
    command = ["migrate", str(java_tests), str(tmp_path / "out"), option]

    assert cli.run(["-vvv", *command, f"{template} --key=s3cret"]) == 0

    assert caplog.text
    assert "s3cret" not in caplog.text


def test_main_translates_and_reports_only_measured_results(
    java_tests: Path,
    llm_script: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target, results = str(tmp_path / "out"), str(tmp_path / "results.json")
    report = tmp_path / "report.json"

    def run(*args: str) -> object:
        monkeypatch.setattr(sys, "argv", ["cli", *args])
        with pytest.raises(SystemExit) as error:
            main()
        return error.value.code

    migrate = ["migrate", str(java_tests), target, *llm_command(llm_script)]
    assert run(*migrate, "--report-file", results) == 0
    assert json.loads(Path(results).read_text())["migration_results"] is None

    assert run("validate", target, "--report-file", results) == 0
    options = ["--results", results, "--format", "json", "--output", str(report)]
    assert run("report", target, *options) == 0
    assert json.loads(report.read_text())["test_results"]["passed_tests"] == 3
