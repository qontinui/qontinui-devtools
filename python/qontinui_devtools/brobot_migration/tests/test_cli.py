"""
Tests for the command-line interface.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ..cli import TestMigrationCLI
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
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = tmp_path / "output"

    assert cli.run(["migrate", str(java_tests), str(target)]) == 1

    assert "3 files not migrated" in caplog.text
    assert "CalculatorTest.java" in caplog.text
    assert "pytest.skip(" in (target / "Calculator_test.py").read_text()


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


@pytest.mark.parametrize("output", [["--output", "own.json"], []])
def test_config_create_keeps_an_existing_file(
    cli: TestMigrationCLI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    output: list[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    config_file = tmp_path / (output[1] if output else "migration_config.json")
    config_file.write_text("mine")

    assert cli.run(["config", "--create", *output]) == 1

    assert config_file.read_text() == "mine"
    printed = capsys.readouterr()
    assert config_file.name in caplog.text + printed.out + printed.err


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
    cli.run(migrate)
    finished = next((tmp_path / "out").rglob("*alculator*.py"))
    finished.write_text("def test_mine():\n    pass\n")
    caplog.clear()

    assert cli.run(migrate) == 1

    assert finished.read_text() == "def test_mine():\n    pass\n"
    assert f"{finished} already exists and was not overwritten" in caplog.text


@pytest.mark.parametrize(
    ("configured", "flags", "expected"),
    [
        ("minimal", [], "minimal"),
        ("minimal", ["-v"], "normal"),
        ("minimal", ["-vv"], "detailed"),
        ("detailed", ["-v"], "detailed"),
        ("normal", [], "normal"),
        ("minimal", ["-vvv"], "detailed"),
        ("debug", ["-v"], "normal"),
    ],
)
def test_verbose_raises_the_configured_diagnostic_level(
    cli: TestMigrationCLI,
    tmp_path: Path,
    configured: str,
    flags: list[str],
    expected: str,
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(
            {
                "source_directories": [],
                "target_directory": "b",
                "diagnostic_level": configured,
            }
        )
    )
    args = cli.parser.parse_args([*flags, "--config", str(config_file), "discover", "source"])

    assert ConfigLoader.load_or_create(args).diagnostic_level == expected


@pytest.mark.parametrize(
    ("flags", "expected"),
    [([], "minimal"), (["-v"], "normal"), (["-vv"], "detailed")],
)
def test_verbose_sets_the_diagnostic_level_without_a_file(
    cli: TestMigrationCLI, flags: list[str], expected: str
) -> None:
    args = cli.parser.parse_args([*flags, "discover", "source"])

    assert ConfigLoader.load_or_create(args).diagnostic_level == expected
