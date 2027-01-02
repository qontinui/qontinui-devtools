"""Tests of the analysis commands through the command line entry point."""

import json
import re
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from qontinui_devtools.ci.pr_comment import generate_race_conditions_section
from qontinui_devtools.devtools_cli import main

CACHE = """
import threading

guarded = {}
exposed = {}
_lock = threading.Lock()


def put(key, value):
    with _lock:
        guarded[key] = value
    exposed[key] = value
"""

ACCOUNTS = """
from hashlib import md5


def store(password):
    return md5(password.encode()).hexdigest()
"""

CARDS = """
from Crypto.Cipher import DES


def seal(key, number):
    return DES.new(key, 1).encrypt(number)
"""


def run(
    command: list[str],
    source: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> str:
    """Run a command on a project with one module. Return what it prints."""
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "module.py").write_text(source)
    # A relative path, so that the name of the temporary directory has no effect
    monkeypatch.chdir(tmp_path)
    main([*command, "project"], standalone_mode=False)
    return capsys.readouterr().out


def test_concurrency_check_reports_only_the_unlocked_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = ["concurrency", "check", "--severity", "low"]
    output = run(command, CACHE, tmp_path, monkeypatch, capsys)

    assert "Race Condition in exposed" in output
    assert "Race Condition in guarded" not in output


def test_security_scan_reports_a_password_hashed_with_md5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = ["security", "scan", "--severity", "low"]
    output = run(command, ACCOUNTS, tmp_path, monkeypatch, capsys)

    assert "Weak Crypto" in output


def test_security_scan_reports_a_card_number_sealed_with_des(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = ["security", "scan", "--severity", "high"]
    output = run(command, CARDS, tmp_path, monkeypatch, capsys)

    assert "Weak Crypto" in output


TARGETS = """
import threading

calls = iter(range(100))
never = threading.Event()


def fine():
    pass


def deadlock_once():
    if next(calls) == 0:
        never.wait(10)  # Less than the default timeout


def leave():
    raise SystemExit("[bold] left")
"""


@pytest.mark.parametrize(
    ("function", "exit_code", "message"),
    [
        ("fine", 0, "[OK]"),
        ("deadlock_once", 1, "[FAIL] Timed out after 1s with 3 of 6 iterations"),
        ("leave", 1, "SystemExit: [bold] left"),
    ],
)
def test_race_test_passes_only_if_every_iteration_did(
    function: str,
    exit_code: int,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "race_targets.py").write_text(TARGETS)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "race_targets", raising=False)
    command = ["test", "race", "--threads", "2", "--iterations", "3", "--timeout", "1"]
    code: str | int | None = 0
    try:
        main([*command, "--target", f"race_targets:{function}"], standalone_mode=False)
    except SystemExit as error:
        code = error.code
    output = " ".join(capsys.readouterr().out.split())

    assert code == exit_code
    assert message in output
    assert ("[OK]" in output) is (exit_code == 0)


@pytest.mark.parametrize(
    ("files", "exit_code", "message"),
    [
        ({"fine.py": "x = 1\n"}, 0, "[OK] No race conditions detected in the analyzed"),
        ({"fine.py": "x = 1\n", "broken.py": "def f(:\n"}, 0, "Not analyzed: "),
        ({"broken.py": "def f(:\n"}, 1, "[FAIL] No Python file could be analyzed"),
        (
            {"broken.py": "def f(:\n", "test_a.py": "x = 1\n"},
            1,
            "[FAIL] No Python file could be analyzed",
        ),
        ({"notes.txt": "x"}, 1, "[FAIL] No Python file could be analyzed"),
    ],
    ids=[
        "all analyzed",
        "one of two",
        "only a broken file",
        "broken and excluded",
        "no Python file",
    ],
)
def test_concurrency_check_is_ok_only_if_a_file_was_analyzed(
    files: dict[str, str],
    exit_code: int,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "project").mkdir()
    for name, source in files.items():
        (tmp_path / "project" / name).write_text(source)
    monkeypatch.chdir(tmp_path)
    code: str | int | None = 0
    try:
        main(["concurrency", "check", "project"], standalone_mode=False)
    except SystemExit as error:
        code = error.code
    output = " ".join(capsys.readouterr().out.split())

    assert code == exit_code
    assert message in output
    assert ("[OK]" in output) is (exit_code == 0)


def test_concurrency_check_says_that_every_file_is_excluded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "test_module.py").write_text("x = 1\n")
    monkeypatch.chdir(tmp_path)
    main(["concurrency", "check", "project"], standalone_mode=False)
    output = " ".join(capsys.readouterr().out.split())

    assert "Nothing was analyzed: all 1 Python files match an exclude" in output
    assert "test_" in output
    assert "[OK]" not in output

    command = ["concurrency", "check", "project", "--strict", "--output", "report"]
    assert CliRunner().invoke(main, command).exit_code == 1
    assert Path("report").read_text() == "Nothing was analyzed."


@pytest.mark.parametrize(
    ("use", "message", "code"),
    [
        ("from trace_b import VALUE", "Failed to import module", 1),
        ("import trace_b; trace_b.VALUE", "Error during trace", 1),
        ("import trace_b", "Imported 2 modules", 0),
    ],
)
def test_import_trace_reports_the_cycle(
    use: str,
    message: str,
    code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "trace_a.py").write_text(f"{use}\n")
    (tmp_path / "trace_b.py").write_text("import trace_a\nVALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        main(["import", "trace", "trace_b"], standalone_mode=False)
        status: object = 0
    except SystemExit as error:
        status = error.code
    finally:
        for name in ("trace_a", "trace_b"):
            sys.modules.pop(name, None)
    output = capsys.readouterr().out

    assert status == code
    assert message in output
    assert "Circular dependencies detected" in output
    assert "trace_b → trace_a → trace_b" in output


RACES = """
import threading

count = 0
limit = 1


def add():
    global count
    count += 1
    return count


def set_limit():
    global limit
    limit = 2
"""


@pytest.fixture
def racy_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "racy.py").write_text(RACES)
    (tmp_path / "fine.py").write_text("x = 1\n")
    monkeypatch.chdir(tmp_path)


@pytest.mark.usefixtures("racy_project")
@pytest.mark.parametrize(
    ("arguments", "exit_code"),
    [(["project"], 0), (["project", "--strict"], 1), (["fine.py", "--strict"], 0)],
    ids=["races", "races, strict", "no races, strict"],
)
def test_strict_concurrency_check_fails_if_it_finds_races(
    arguments: list[str], exit_code: int
) -> None:
    result = CliRunner().invoke(main, ["concurrency", "check", *arguments])
    assert result.exit_code == exit_code, result.output
    assert ("race conditions:" in result.output) == ("project" in arguments)


@pytest.mark.usefixtures("racy_project")
def test_concurrency_check_saves_what_it_shows() -> None:
    command = ["concurrency", "check", "project", "--strict", "--output", "report"]
    shown = []
    for severity in ("low", "critical"):
        result = CliRunner().invoke(
            main, [*command, "--severity", severity, "--format", "json"]
        )
        assert result.exit_code == 1, result.output
        report = json.loads(Path("report").read_text())
        names = [race["name"] for race in report["races"]]
        assert names == re.findall(r"Race Condition in (\w+)", result.output)
        assert report["statistics"]["race_conditions_found"] == len(names)
        shown.append(names)
    assert set(shown[1]) < set(shown[0])

    # What the comment on a pull request reads
    race = report["races"][0]
    section = generate_race_conditions_section(report)
    assert f"1. `{race['location']}`: {race['description']}" in section
    assert race["location"] == f"{Path('project', 'racy.py')}:4"
    assert {"file": "project/racy.py", "line": 10, "type": "read_write"} in race["accesses"]

    CliRunner().invoke(main, [*command, "--severity", "low"])
    text = Path("report").read_text()
    assert all(f"] {name}\n" in text for name in shown[0])
