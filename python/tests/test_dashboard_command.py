"""Tests of what the dashboard command prints. test_end_to_end.py views its page."""

import socket

from click.testing import CliRunner
from qontinui_devtools.devtools_cli import main


def test_dashboard_on_a_port_that_is_in_use() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = str(taken.getsockname()[1])
        arguments = ["dashboard", "--host", "127.0.0.1", "--port", port]
        result = CliRunner().invoke(main, arguments)
    assert result.exit_code == 1
    assert f"Port {port} is already in use" in result.output
    assert "--port <port_number>" in result.output
    assert "[OK]" not in result.output


def test_dashboard_help_says_what_it_monitors() -> None:
    result = CliRunner().invoke(main, ["dashboard", "--help"])
    assert result.exit_code == 0
    assert "It monitors its own process only" in " ".join(result.output.split())


def test_dashboard_refuses_a_number_that_is_no_port() -> None:
    result = CliRunner().invoke(main, ["dashboard", "--port", "99999"])
    assert result.exit_code == 2
    assert "99999 is not in the range" in result.output
