"""
Unit tests for PytestRunner.
"""

import itertools
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from qontinui_devtools.brobot_migration.core.models import TestResult, TestResults
from qontinui_devtools.brobot_migration.execution.pytest_runner import PytestRunner


class TestPytestRunner:
    """Test cases for PytestRunner."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.runner = PytestRunner()

    def test_initialization(self) -> None:
        """Test that runner initializes correctly."""
        assert self.runner is not None
        assert self.runner.python_executable == sys.executable
        assert len(self.runner.default_pytest_args) > 0
        assert "-v" in self.runner.default_pytest_args

    def test_initialization_with_custom_python(self) -> None:
        """Test initialization with custom Python executable."""
        custom_python = "/usr/bin/python3"
        runner = PytestRunner(python_executable=custom_python)
        assert runner.python_executable == custom_python

    def test_configure_test_environment_verbose(self) -> None:
        """Test configuring test environment with verbose output."""
        config = {"verbose": True, "capture_output": False}
        self.runner.configure_test_environment(config)

        assert self.runner.test_config == config
        assert "-v" in self.runner.default_pytest_args
        assert "-s" in self.runner.default_pytest_args

    def test_configure_test_environment_quiet(self) -> None:
        """Test configuring test environment without verbose output."""
        config = {"verbose": False, "capture_output": True}
        self.runner.configure_test_environment(config)

        assert "-v" not in self.runner.default_pytest_args
        assert "-s" not in self.runner.default_pytest_args

    def test_configure_test_environment_coverage(self) -> None:
        """Test configuring test environment with coverage."""
        config = {"collect_coverage": True}
        self.runner.configure_test_environment(config)

        assert "--cov" in self.runner.default_pytest_args
        assert "--cov-report=term-missing" in self.runner.default_pytest_args

    def test_discover_test_files(self) -> None:
        """Test test file discovery."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)

            # Create test files
            (temp_path / "test_example.py").touch()
            (temp_path / "example_test.py").touch()
            (temp_path / "conftest_helpers.py").touch()

            # Create subdirectory with test
            sub_dir = temp_path / "subdir"
            sub_dir.mkdir()
            (sub_dir / "test_sub.py").touch()

            test_files = self.runner._discover_test_files(temp_path)

            # Should find test files but not regular files
            test_names = [f.name for f in test_files]
            assert "test_example.py" in test_names
            assert "example_test.py" in test_names
            assert "test_sub.py" in test_names
            assert "conftest_helpers.py" not in test_names

    def test_run_single_test_file_not_found(self) -> None:
        """Test running a single test when file doesn't exist."""
        non_existent_file = Path("/non/existent/test.py")
        result = self.runner.run_single_test(non_existent_file)

        assert isinstance(result, TestResult)
        assert not result.passed
        assert (
            result.error_message is not None
            and "Test file not found" in result.error_message
        )
        assert result.test_name == "test.py"

    @patch("subprocess.run")
    def test_run_single_test_success(self, mock_subprocess: Any) -> None:
        """Test successful single test execution."""
        # Mock successful subprocess result
        mock_result = Mock()
        mock_result.returncode = 0
        mock_result.stdout = "test_example.py::test_function PASSED"
        mock_result.stderr = ""
        mock_subprocess.return_value = mock_result

        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as temp_file:
            test_file = Path(temp_file.name)

            try:
                result = self.runner.run_single_test(test_file)

                assert isinstance(result, TestResult)
                assert result.passed
                assert result.error_message == ""
                assert result.execution_time > 0

                # Verify subprocess was called correctly
                mock_subprocess.assert_called_once()
                call_args = mock_subprocess.call_args[0][0]
                assert self.runner.python_executable in call_args
                assert call_args[1].endswith("brobot_migration_import_path.py")
                assert str(test_file) in call_args

            finally:
                test_file.unlink()

    @patch("subprocess.run")
    def test_run_single_test_failure(self, mock_subprocess: Any) -> None:
        """Test single test execution with failure."""
        # Mock failed subprocess result
        mock_result = Mock()
        mock_result.returncode = 1
        mock_result.stdout = "test_example.py::test_function FAILED"
        mock_result.stderr = "AssertionError: Test failed"
        mock_subprocess.return_value = mock_result

        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as temp_file:
            test_file = Path(temp_file.name)

            try:
                result = self.runner.run_single_test(test_file)

                assert isinstance(result, TestResult)
                assert not result.passed
                assert result.error_message != ""
                assert result.execution_time > 0

            finally:
                test_file.unlink()

    @patch("subprocess.run")
    def test_run_single_test_timeout(self, mock_subprocess: Any) -> None:
        """Test single test execution with timeout."""
        # Mock timeout exception
        mock_subprocess.side_effect = subprocess.TimeoutExpired("pytest", 300)

        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as temp_file:
            test_file = Path(temp_file.name)

            try:
                result = self.runner.run_single_test(test_file)

                assert isinstance(result, TestResult)
                assert not result.passed
                assert (
                    result.error_message is not None
                    and "timed out" in result.error_message
                )

            finally:
                test_file.unlink()

    def test_run_test_suite_empty_directory(self) -> None:
        """Test running test suite on empty directory."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)

            result = self.runner.run_test_suite(temp_path)

            assert isinstance(result, TestResults)
            assert result.passed_tests == 0
            assert result.failed_tests == 1
            assert result.individual_results[0].error_message == "No test files found"

    def test_run_test_suite_nonexistent_directory(self) -> None:
        """Test running test suite on non-existent directory."""
        non_existent_dir = Path("/non/existent/directory")

        result = self.runner.run_test_suite(non_existent_dir)

        assert isinstance(result, TestResults)
        assert result.failed_tests == 1
        assert result.individual_results[0].error_message == "Test directory not found"

    @patch("subprocess.run")
    def test_run_test_suite_success(self, mock_subprocess: Any) -> None:
        """Test successful test suite execution."""
        # Mock successful subprocess result
        mock_result = Mock()
        mock_result.returncode = 0
        mock_result.stdout = """
test_example.py::test_function1 PASSED
test_example.py::test_function2 PASSED
2 passed
"""
        mock_result.stderr = ""
        mock_subprocess.return_value = mock_result

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)

            # Create test files
            (temp_path / "test_example.py").touch()

            result = self.runner.run_test_suite(temp_path)

            assert isinstance(result, TestResults)
            assert result.execution_time > 0

            # Verify subprocess was called
            mock_subprocess.assert_called_once()

    @patch("subprocess.run")
    def test_run_test_suite_timeout(self, mock_subprocess: Any) -> None:
        """Test test suite execution with timeout."""
        # Mock timeout exception
        mock_subprocess.side_effect = subprocess.TimeoutExpired("pytest", 1800)

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            (temp_path / "test_example.py").touch()

            result = self.runner.run_test_suite(temp_path)

            assert isinstance(result, TestResults)
            assert result.total_tests > 0
            assert result.passed_tests == 0
            assert result.failed_tests > 0
            assert all(
                r.error_message is not None and "timed out" in r.error_message
                for r in result.individual_results
            )

    def test_parse_test_counts_simple(self) -> None:
        """Test parsing test counts from pytest output."""
        output = "5 passed, 2 failed, 1 skipped in 0.5s"

        total, passed, failed, skipped = self.runner._parse_test_counts(output)

        assert total == 8  # 5 + 2 + 1
        assert passed == 5
        assert failed == 2
        assert skipped == 1

    def test_parse_test_counts_adds_errors_to_failures(self) -> None:
        """Test that errors count as failures in whatever order they are printed."""
        for output in ("2 failed, 1 error in 0.5s", "1 error, 2 failed in 0.5s"):
            assert self.runner._parse_test_counts(output) == (3, 0, 3, 0)

    def test_parse_test_counts_no_matches(self) -> None:
        """Test parsing test counts when no matches found."""
        output = "No tests found"

        total, passed, failed, skipped = self.runner._parse_test_counts(output)

        assert total == 0
        assert passed == 0
        assert failed == 0
        assert skipped == 0

    def test_extract_error_message(self) -> None:
        """Test extracting error message from pytest output."""
        output = """
test_example.py::test_function FAILED
AssertionError: Expected 5 but got 3
    assert 5 == 3
E   assert 5 == 3
"""

        error_message = self.runner._extract_error_message(output)

        assert "AssertionError" in error_message
        assert "Expected 5 but got 3" in error_message

    def test_extract_stack_trace(self) -> None:
        """Test extracting stack trace from pytest output."""
        output = """
Traceback (most recent call last):
  File "test_example.py", line 10, in test_function
    assert False
AssertionError
"""

        stack_trace = self.runner._extract_stack_trace(output)

        assert "Traceback" in stack_trace
        assert "test_example.py" in stack_trace
        assert "AssertionError" in stack_trace

    @patch("subprocess.run")
    def test_get_test_environment_info(self, mock_subprocess: Any) -> None:
        """Test getting test environment information."""
        # Mock subprocess calls for version info
        mock_subprocess.side_effect = [
            Mock(stdout="Python 3.10.0", stderr="", returncode=0),
            Mock(stdout="pytest 7.0.0", stderr="", returncode=0),
        ]

        env_info = self.runner.get_test_environment_info()

        assert "python_version" in env_info
        assert "pytest_version" in env_info
        assert "python_executable" in env_info
        assert "Python 3.10.0" in env_info["python_version"]
        assert "pytest 7.0.0" in env_info["pytest_version"]

    @patch("subprocess.run")
    def test_get_test_environment_info_error(self, mock_subprocess: Any) -> None:
        """Test getting test environment info when commands fail."""
        mock_subprocess.side_effect = OSError("Command failed")

        env_info = self.runner.get_test_environment_info()

        assert "error" in env_info
        assert "Failed to get environment info" in env_info["error"]

    @patch("subprocess.run")
    def test_validate_test_environment_success(self, mock_subprocess: Any) -> None:
        """Test successful test environment validation."""
        # Mock successful subprocess calls
        mock_subprocess.return_value = Mock(returncode=0, stdout="", stderr="")

        errors = self.runner.validate_test_environment()

        assert len(errors) == 0
        assert mock_subprocess.call_count == 2  # Python version + pytest version

    @patch("subprocess.run")
    def test_validate_test_environment_python_error(self, mock_subprocess: Any) -> None:
        """Test test environment validation with Python error."""
        # Mock failed Python call
        mock_subprocess.side_effect = [
            Mock(returncode=1, stdout="", stderr=""),  # Python fails
            Mock(returncode=0, stdout="", stderr=""),  # pytest succeeds
        ]

        errors = self.runner.validate_test_environment()

        assert len(errors) > 0
        assert any("Python executable not working" in error for error in errors)

    @patch("subprocess.run")
    def test_validate_test_environment_pytest_error(self, mock_subprocess: Any) -> None:
        """Test test environment validation with pytest error."""
        # Mock successful Python but failed pytest
        mock_subprocess.side_effect = [
            Mock(returncode=0, stdout="", stderr=""),  # Python succeeds
            Mock(returncode=1, stdout="", stderr=""),  # pytest fails
        ]

        errors = self.runner.validate_test_environment()

        assert len(errors) > 0
        assert any("pytest is not available" in error for error in errors)

    @patch("subprocess.run")
    def test_validate_test_environment_exception(self, mock_subprocess: Any) -> None:
        """Test test environment validation with exception."""
        mock_subprocess.side_effect = OSError("Command not found")

        errors = self.runner.validate_test_environment()

        assert len(errors) > 0
        assert any("Cannot execute Python" in error for error in errors)

    @patch("subprocess.run")
    def test_validate_test_environment_timeout(self, mock_subprocess: Any) -> None:
        """Test that a hanging interpreter is reported, not raised."""
        mock_subprocess.side_effect = subprocess.TimeoutExpired("python", 10)

        errors = self.runner.validate_test_environment()

        assert any("Cannot execute Python" in error for error in errors)
        assert any("Cannot execute pytest" in error for error in errors)

    @patch("subprocess.run")
    def test_run_specific_tests(self, mock_subprocess: Any) -> None:
        """Test running specific tests with patterns."""
        # Mock successful subprocess result
        mock_result = Mock()
        mock_result.returncode = 0
        mock_result.stdout = "test_specific.py::test_method PASSED\n1 passed"
        mock_result.stderr = ""
        mock_subprocess.return_value = mock_result

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)

            patterns = ["test_specific.py::test_method"]
            result = self.runner.run_specific_tests(patterns, temp_path)

            assert isinstance(result, TestResults)

            # Verify subprocess was called with patterns
            mock_subprocess.assert_called_once()
            call_args = mock_subprocess.call_args[0][0]
            assert "test_specific.py::test_method" in call_args

    def test_run_specific_tests_counts_the_tests_that_ran(
        self, tmp_path: Path
    ) -> None:
        """Test a real run with a pattern."""
        (tmp_path / "test_sample.py").write_text(
            "def test_wanted():\n    pass\n\n\ndef test_other():\n    assert False\n"
        )

        results = self.runner.run_specific_tests(
            ["test_sample.py::test_wanted"], tmp_path
        )

        assert (results.total_tests, results.passed_tests) == (1, 1)

    @patch("subprocess.run")
    def test_run_specific_tests_timeout(
        self, mock_subprocess: Any, tmp_path: Path
    ) -> None:
        """Test that a hanging run is reported as a failure."""
        mock_subprocess.side_effect = subprocess.TimeoutExpired("pytest", 300)

        results = self.runner.run_specific_tests(["test_sample.py"], tmp_path)

        assert results.failed_tests == 1
        assert "timed out" in (results.individual_results[0].error_message or "")

    def test_run_single_test_with_a_relative_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that the path is not looked up again below its own directory."""
        (tmp_path / "migrated").mkdir()
        (tmp_path / "migrated" / "test_sample.py").write_text(
            "def test_sample():\n    pass\n"
        )
        monkeypatch.chdir(tmp_path)

        result = self.runner.run_single_test(Path("migrated/test_sample.py"))

        assert result.passed, result.output

    def test_parse_individual_results(self) -> None:
        """Test parsing individual test results from output."""
        output = """
test_example.py::test_function1 PASSED
test_example.py::test_function2 FAILED
test_other.py::test_function3 PASSED
"""

        results = self.runner._parse_individual_results(output, [])

        assert len(results) == 3
        assert results[0].test_name == "test_function1"
        assert results[0].passed is True
        assert results[1].test_name == "test_function2"
        assert results[1].passed is False
        assert results[2].test_name == "test_function3"
        assert results[2].passed is True

    def test_parse_test_counts_ignores_earlier_lines(self) -> None:
        """Test that a printed text does not count."""
        output = "worker: 7 failed\n=== 1 failed, 2 passed in 0.01s ==="

        assert self.runner._parse_test_counts(output) == (3, 2, 1, 0)

    @pytest.mark.parametrize("verbose", [True, False])
    def test_failures_and_collection_errors_are_named(
        self, tmp_path: Path, verbose: bool
    ) -> None:
        """Test that each failure has its name and its reason."""
        (tmp_path / "test_broken.py").write_text("import no_such_module\n")
        (tmp_path / "test_sample.py").write_text(
            "def test_wrong():\n    assert 1 == 2\n"
        )
        self.runner.configure_test_environment({"verbose": verbose})
        self.runner.default_pytest_args.append("--continue-on-collection-errors")

        results = self.runner.run_test_suite(tmp_path)

        assert results.failed_tests == 2
        errors = {r.test_name: r.error_message or "" for r in results.individual_results}
        assert set(errors) == {"test_wrong", "test_broken.py"}
        assert "assert 1 == 2" in errors["test_wrong"]

    def test_failed_run_without_a_failed_test(self, tmp_path: Path) -> None:
        """Test that the exit code of pytest counts, not only its summary."""
        (tmp_path / "test_sample.py").write_text(
            "import pytest\n\n\n"
            "def test_first():\n    pass\n\n\n"
            "def test_second():\n    pytest.exit('fatal', returncode=3)\n"
        )

        results = self.runner.run_test_suite(tmp_path)

        assert (results.passed_tests, results.failed_tests) == (1, 1)
        assert "exit code 3" in (results.individual_results[-1].error_message or "")

    def test_counts_come_from_stdout_only(self, tmp_path: Path) -> None:
        """Test that a process of the tests cannot change the counts."""
        (tmp_path / "test_sample.py").write_text(
            "import atexit\nimport os\n\n"
            "atexit.register(os.write, 2, b'worker: 0 failed\\n')\n\n\n"
            "def test_wrong():\n    assert False\n\n\n"
            "def test_right():\n    pass\n"
        )

        results = self.runner.run_test_suite(tmp_path)

        assert (results.passed_tests, results.failed_tests) == (1, 1)
        assert "test_wrong" in {r.test_name for r in results.individual_results}

    @pytest.mark.parametrize("pattern", ["test_missing.py", "--no-such-option"])
    def test_run_specific_tests_reports_a_usage_error(
        self, tmp_path: Path, pattern: str
    ) -> None:
        """Test that a run without tests is not a success."""
        for name in ("test_first.py", "test_second.py"):
            (tmp_path / name).write_text("def test_one():\n    pass\n")

        results = self.runner.run_specific_tests([pattern], tmp_path)

        assert results.failed_tests == 1
        assert "exit code 4" in (results.individual_results[0].error_message or "")

    def test_files_of_the_same_name_both_run(self, tmp_path: Path) -> None:
        """Test that equal file names in two directories do not stop the run."""
        for directory, body in (("a", "pass"), ("b", "assert False")):
            (tmp_path / directory).mkdir()
            (tmp_path / directory / "test_user.py").write_text(
                f"def test_user():\n    {body}\n"
            )

        results = self.runner.run_test_suite(tmp_path)

        assert (results.passed_tests, results.failed_tests) == (1, 1)

    def _write(self, root: Path, files: dict[str, str]) -> None:
        for name, code in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(code)

    def test_helper_beside_a_test_is_found(self, tmp_path: Path) -> None:
        """Test that each way to run a test finds the module in its directory."""
        self._write(
            tmp_path,
            {
                "sub/helper_mod.py": "V = 1\n",
                "sub/test_user.py": "from helper_mod import V\n\n\n"
                "def test_user():\n    assert V == 1\n",
            },
        )

        for results in (
            self.runner.run_test_suite(tmp_path),
            self.runner.run_specific_tests(["sub/test_user.py::test_user"], tmp_path),
            self.runner.run_specific_tests(["-k", "user"], tmp_path),
        ):
            assert (results.total_tests, results.passed_tests) == (1, 1)
        assert self.runner.run_single_test(tmp_path / "sub" / "test_user.py").passed

    @pytest.mark.parametrize("directories", [("a", "b"), (".", "b"), ("a", "a/b")])
    def test_each_test_gets_its_own_helper(
        self, tmp_path: Path, directories: tuple[str, str]
    ) -> None:
        """Test that a helper is not replaced by one of the same name elsewhere."""
        names = []
        for number, directory in enumerate(directories):
            names.append(f"{directory}/test_user{number}.py")
            self._write(
                tmp_path,
                {
                    f"{directory}/helper_mod.py": f"V = {number}\n",
                    names[-1]: "from helper_mod import V\n\n\n"
                    f"def test_user():\n    assert V == {number}\n",
                },
            )

        for results in (
            self.runner.run_test_suite(tmp_path),
            self.runner.run_specific_tests(names, tmp_path),
        ):
            assert (results.total_tests, results.passed_tests) == (2, 2), results
            assert len(results.individual_results) == 2

    def test_helper_in_the_root_is_not_replaced(self, tmp_path: Path) -> None:
        """Test that a helper beside one test does not reach another directory."""
        for directory, number in (("a", 1), ("b", 0)):
            self._write(
                tmp_path,
                {
                    f"{directory}/test_user.py": "from helper_mod import V\n\n\n"
                    f"def test_user():\n    assert V == {number}\n"
                },
            )
        self._write(tmp_path, {"helper_mod.py": "V = 0\n", "a/helper_mod.py": "V = 1\n"})

        results = self.runner.run_test_suite(tmp_path)

        assert (results.total_tests, results.passed_tests) == (2, 2), results

    def test_directory_without_a_test_does_not_fail_the_suite(
        self, tmp_path: Path
    ) -> None:
        """Test that only a suite without any test is a failure."""
        self._write(
            tmp_path,
            {
                "a/helper_mod.py": "",
                "a/test_data.py": "import helper_mod\n",
                "b/helper_mod.py": "",
            },
        )
        assert self.runner.run_test_suite(tmp_path).failed_tests == 1

        self._write(
            tmp_path,
            {"b/test_user.py": "import helper_mod\n\n\ndef test_user():\n    pass\n"},
        )
        results = self.runner.run_test_suite(tmp_path)
        assert (results.passed_tests, results.failed_tests) == (1, 0)

    @pytest.mark.parametrize(
        "file",
        [
            "types.py",
            "coverage.py",
            "sub/types.py",
            "sub/calendar.py",
            "sub/pluggy.py",
            "sub/coverage.py",
        ],
    )
    def test_module_named_like_one_that_pytest_needs(
        self, tmp_path: Path, file: str
    ) -> None:
        """Test that a file beside a test breaks neither pytest nor a helper."""
        self._write(
            tmp_path,
            {
                file: "",
                "sub/helper_mod.py": "",
                "sub/test_user.py": "import helper_mod\n\n\ndef test_user():\n    pass\n",
            },
        )
        self.runner.configure_test_environment({"collect_coverage": True})

        results = self.runner.run_test_suite(tmp_path)

        assert (results.total_tests, results.passed_tests) == (1, 1), results

    _PLUGIN = (
        "import pytest\nimport common\n\n\n@pytest.fixture\ndef value():\n    return 1\n"
    )
    _USES_PLUGIN = "def test_user(value):\n    assert value == 1\n"

    @pytest.mark.parametrize(
        ("files", "environment"),
        [
            ({"conftest.py": "import common\n"}, None),
            ({"conftest.py": "from package.module import V\n"}, None),
            ({"tests/conftest.py": "import beside\n"}, None),
            ({"conftest.py": "from wave import V\n", "wave.py": "V = 1\n"}, None),
            (
                {
                    "conftest.py": "pytest_plugins = ['my_plugin']\n",
                    "tests/test_user.py": _USES_PLUGIN,
                },
                None,
            ),
            (
                {
                    "pytest.ini": "[pytest]\naddopts = -p my_plugin\n",
                    "tests/test_user.py": _USES_PLUGIN,
                },
                None,
            ),
            ({"tests/test_user.py": _USES_PLUGIN}, "my_plugin"),
            (
                {
                    "pytest.ini": "[pytest]\naddopts = -p my_plugin\n",
                    "coverage.py": "",
                    "tests/test_user.py": _USES_PLUGIN,
                },
                None,
            ),
        ],
    )
    def test_modules_that_pytest_loads_before_the_tests(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: dict[str, str],
        environment: str | None,
    ) -> None:
        """Test what a conftest.py imports, and plugins of the project."""
        if environment:
            monkeypatch.setenv("PYTEST_PLUGINS", environment)
        self._write(
            tmp_path,
            {
                "common.py": "",
                "my_plugin.py": self._PLUGIN,
                "package/__init__.py": "",
                "package/module.py": "V = 1\n",
                "tests/beside.py": "",
                "tests/test_user.py": "def test_user():\n    pass\n",
                **files,
            },
        )
        self.runner.configure_test_environment({"collect_coverage": True})

        results = self.runner.run_test_suite(tmp_path)

        assert (results.total_tests, results.passed_tests) == (1, 1), results

    def test_single_test_with_a_conftest_that_imports(self, tmp_path: Path) -> None:
        """Test that one file runs like a suite."""
        self._write(
            tmp_path,
            {
                "conftest.py": "import common\n",
                "common.py": "",
                "test_user.py": "def test_user():\n    pass\n",
            },
        )

        assert self.runner.run_single_test(tmp_path / "test_user.py").passed

    @pytest.mark.parametrize("package", ["io/github/jspinak/brobot", "queue/a"])
    @pytest.mark.parametrize("init", [False, True])
    def test_java_package_named_like_a_standard_module(
        self, tmp_path: Path, package: str, init: bool
    ) -> None:
        """Test that the directory io of io.github does not hide the module io."""
        module = package.partition("/")[0]
        files = {
            f"{package}/helper_mod.py": "",
            f"{package}/test_user.py": f"import {module}\nimport helper_mod\n\n\n"
            f"def test_user():\n    assert {module}.__all__\n",
            f"{package}/test_other.py": "def test_other():\n    pass\n",
        }
        if init:
            for directory in (Path(package), *Path(package).parents[:-1]):
                files[f"{directory}/__init__.py"] = ""
        self._write(tmp_path, files)

        results = self.runner.run_test_suite(tmp_path)

        assert (results.total_tests, results.passed_tests) == (2, 2), results

    def test_conftest_in_a_parent_directory_gets_its_own_helper(
        self, tmp_path: Path
    ) -> None:
        """Test a conftest.py without a test beside it."""
        conftest = (
            "import pytest\nfrom helper_mod import {0}\n\n\n"
            "@pytest.fixture\ndef value():\n    return {0}\n"
        )
        self._write(
            tmp_path,
            {
                "a/helper_mod.py": "A = 1\n",
                "a/conftest.py": conftest.format("A"),
                "a/test_a.py": "def test_a(value):\n    assert value == 1\n",
                "b/helper_mod.py": "B = 2\n",
                "b/conftest.py": conftest.format("B"),
                "b/c/test_b.py": "def test_b(value):\n    assert value == 2\n",
                "b/d/test_d.py": "def test_d(value):\n    assert value == 2\n",
            },
        )

        results = self.runner.run_test_suite(tmp_path)

        assert (results.total_tests, results.passed_tests) == (3, 3), results

    @pytest.mark.parametrize("helper", ["helper_a", "helper_b"])
    def test_coverage_holds_every_directory(self, tmp_path: Path, helper: str) -> None:
        """Test one and two runs of pytest, after a suite that is not there any more."""
        coverage = pytest.importorskip("coverage")
        self._write(
            tmp_path,
            {
                "old/test_old.py": "def test_old():\n    pass\n",
                "a/helper_a.py": "",
                "a/test_a.py": "import helper_a\n\n\ndef test_a():\n    pass\n",
                f"b/{helper}.py": "",
                "b/test_b.py": f"import {helper}\n\n\ndef test_b():\n    pass\n",
            },
        )
        self.runner.configure_test_environment({"collect_coverage": True})
        self.runner.run_test_suite(tmp_path / "old")
        (tmp_path / "old" / ".coverage").rename(tmp_path / ".coverage")
        (tmp_path / "old" / "test_old.py").unlink()

        results = self.runner.run_test_suite(tmp_path)

        assert results.passed_tests == 2
        data = coverage.CoverageData(str(tmp_path / ".coverage"))
        data.read()
        assert {Path(f).relative_to(tmp_path).as_posix() for f in data.measured_files()} == {
            "a/helper_a.py",
            "a/test_a.py",
            f"b/{helper}.py",
            "b/test_b.py",
        }

    def _write_two_groups(self, root: Path, code: str = "pass") -> None:
        for directory in ("a", "b"):
            self._write(
                root,
                {
                    f"{directory}/helper_mod.py": "",
                    f"{directory}/test_{directory}.py": "import time\nimport helper_mod\n"
                    f"\n\ndef test_user():\n    {code}\n",
                },
            )

    def test_one_failure_if_no_test_matches(self, tmp_path: Path) -> None:
        """Test that the number of pytest runs does not change the result."""
        self._write_two_groups(tmp_path)

        results = self.runner.run_specific_tests(["-k", "nothing"], tmp_path)

        assert (results.total_tests, results.failed_tests) == (1, 1)
        assert len(results.individual_results) == 1

    def test_all_runs_share_the_time_limit(self, tmp_path: Path) -> None:
        """Test that a second run gets only the time that is left."""
        self._write_two_groups(tmp_path)
        self.runner.configure_test_environment({"suite_timeout": 100})

        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("", 0)) as run:
            with patch("time.time", side_effect=itertools.count(0, 10)):
                self.runner.run_test_suite(tmp_path)

        first, second = (call.kwargs["timeout"] for call in run.call_args_list)
        assert 0 < second < first < 100

    def test_inherited_import_path_stays(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that the user's PYTHONPATH works and comes after the test's directory."""
        self._write(
            tmp_path,
            {
                "lib/user_lib.py": "",
                "lib/helper_mod.py": "V = 0\n",
                "tests/sub/helper_mod.py": "V = 1\n",
                "tests/sub/test_user.py": "import user_lib\nfrom helper_mod import V\n"
                "\n\ndef test_user():\n    assert V == 1\n",
            },
        )
        monkeypatch.setenv("PYTHONPATH", str(tmp_path / "lib"), prepend=os.pathsep)

        results = self.runner.run_test_suite(tmp_path / "tests")

        assert (results.total_tests, results.passed_tests) == (1, 1), results

    def test_directories_that_pytest_skips_are_not_used(self, tmp_path: Path) -> None:
        """Test that an installed package's tests do not count as tests of the suite."""
        for directory in ("venv/lib", ".hidden", "node_modules/x", "build", "dist"):
            self._write(tmp_path, {f"{directory}/test_other.py": ""})

        results = self.runner.run_test_suite(tmp_path)

        assert results.individual_results[0].error_message == "No test files found"
