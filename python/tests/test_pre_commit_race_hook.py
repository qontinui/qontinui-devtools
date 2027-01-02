"""Tests of the race condition check that runs before a commit."""

from pathlib import Path

import pytest
from qontinui_devtools.ci.pre_commit_hooks import main


def check(
    source: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> tuple[object, str]:
    """Check one module. Return the exit code and the output."""
    module = tmp_path / "module.py"
    module.write_text(source)
    with pytest.raises(SystemExit) as exit_info:
        main(["check-race-conditions", str(module)])
    return exit_info.value.code, capsys.readouterr().out


def test_clean_file_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = check("def f():\n    return 1\n", tmp_path, capsys)

    assert code == 0
    assert "No race conditions found" in output


def test_file_that_cannot_be_parsed_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = check("def f(:\n", tmp_path, capsys)

    assert code == 1
    assert "Could not analyze" in output
