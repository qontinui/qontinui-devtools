"""Tests of the analysis commands through the command line entry point."""

from pathlib import Path

import pytest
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
