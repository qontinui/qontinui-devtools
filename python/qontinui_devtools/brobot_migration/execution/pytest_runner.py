"""
Pytest test execution engine for running migrated Python tests.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ..core.interfaces import TestRunner
from ..core.models import TestResult, TestResults

# pytest --version took about 1 s at a load average of 350, and over 30 s at 590
_VERSION_CHECK_TIMEOUT_S = 120

# pytest enters none of these, nor a hidden directory
_SKIPPED_DIRECTORIES = {"build", "dist", "node_modules", "venv"}
_NO_TESTS_COLLECTED = 5
_PLUGIN = Path(__file__).parent / "pytest_plugin" / "brobot_migration_import_path.py"


class PytestRunner(TestRunner):
    """
    Test execution engine using pytest to run migrated Python tests.

    This class handles:
    - Running individual test files or complete test suites
    - Collecting test results and execution metrics
    - Managing test environment configuration
    - Providing detailed error reporting and stack traces
    """

    def __init__(self, python_executable: str | None = None) -> None:
        """
        Initialize the pytest runner.

        Args:
            python_executable: Path to Python executable to use (defaults to sys.executable)
        """
        self.python_executable = python_executable or sys.executable
        self.test_config: dict[str, Any] = {}
        self.default_pytest_args = [
            "-v",  # Verbose output
            "--tb=short",  # Short traceback format
            "--no-header",  # No pytest header
            "--import-mode=importlib",  # Two directories can hold files of one name
            "-rfE",  # Name failures and errors whatever the verbosity
        ]

    def configure_test_environment(self, config: dict[str, Any]) -> None:
        """
        Configure the test execution environment.

        Args:
            config: Configuration dictionary with test settings
        """
        self.test_config = config.copy()

        # Update pytest arguments based on config
        if config.get("verbose", True):
            if "-v" not in self.default_pytest_args:
                self.default_pytest_args.append("-v")
        else:
            if "-v" in self.default_pytest_args:
                self.default_pytest_args.remove("-v")

        if config.get("capture_output", True):
            if "-s" in self.default_pytest_args:
                self.default_pytest_args.remove("-s")
        else:
            if "-s" not in self.default_pytest_args:
                self.default_pytest_args.append("-s")

        # Add coverage if requested
        if config.get("collect_coverage", False):
            coverage_args = ["--cov", "--cov-report=term-missing"]
            for arg in coverage_args:
                if arg not in self.default_pytest_args:
                    self.default_pytest_args.append(arg)

    def run_single_test(self, test_file: Path) -> TestResult:
        """
        Run a single test file and return the result.

        Args:
            test_file: Path to the test file to run

        Returns:
            TestResult object with execution details
        """
        if not test_file.exists():
            return TestResult(
                test_name=test_file.name,
                test_file=str(test_file),
                passed=False,
                execution_time=0.0,
                error_message=f"Test file not found: {test_file}",
                stack_trace="",
                output="",
            )

        start_time = time.time()

        try:
            result = self._run_pytest(
                [str(test_file.resolve())],  # pytest runs in the file's directory
                test_file.parent,
                [test_file.parent],
                self.test_config.get("timeout", 300),  # 5 minute default timeout
            )

            execution_time = time.time() - start_time

            # Parse results
            return self._parse_single_test_result(test_file, result, execution_time)

        except subprocess.TimeoutExpired:
            execution_time = time.time() - start_time
            return TestResult(
                test_name=test_file.name,
                test_file=str(test_file),
                passed=False,
                execution_time=execution_time,
                error_message="Test execution timed out",
                stack_trace="",
                output="",
            )
        except (OSError, RuntimeError, ValueError) as e:
            # OSError: File system errors, process execution failures
            # RuntimeError: Pytest execution errors
            # ValueError: Invalid command arguments or configuration
            execution_time = time.time() - start_time
            return TestResult(
                test_name=test_file.name,
                test_file=str(test_file),
                passed=False,
                execution_time=execution_time,
                error_message=f"Test execution failed: {str(e)}",
                stack_trace="",
                output="",
            )

    def run_test_suite(self, test_directory: Path) -> TestResults:
        """
        Run a complete test suite in the given directory.

        Args:
            test_directory: Directory containing test files

        Returns:
            TestResults object with aggregated results
        """
        if not test_directory.exists():
            return self._create_failed_suite(
                [test_directory], 0.0, "Test directory not found"
            )

        start_time = time.time()

        # Find all test files
        test_files = self._discover_test_files(test_directory)

        if not test_files:
            return self._create_failed_suite(
                [test_directory], time.time() - start_time, "No test files found"
            )

        return self._run_groups(
            [str(test_directory.resolve())],  # pytest runs in that directory
            test_directory,
            test_files,
            self.test_config.get("suite_timeout", 1800),  # 30 minute default
        )

    def _run_groups(
        self,
        targets: list[str],
        cwd: Path,
        test_files: list[Path],
        timeout: float,
        reported: Path | None = None,
    ) -> TestResults:
        """
        Run pytest once for each group of directories and add up the results.

        If pytest runs no test, each test file fails, or only reported if it is given.
        """
        start_time = time.time()
        results: list[TestResults] = []
        empty_runs: list[TestResults] = []
        append_coverage: list[str] = []

        for group in self._group_directories(sorted({f.parent for f in test_files}), cwd):
            group_files = [f for f in test_files if f.parent in group]
            failed_files = [reported] if reported else group_files
            group_targets = self._group_targets(targets, cwd, test_files, group)
            remaining = max(0.0, timeout - (time.time() - start_time))
            try:
                run = self._run_pytest(
                    group_targets + append_coverage, cwd, group, remaining
                )
            except subprocess.TimeoutExpired:
                results.append(
                    self._create_failed_suite(
                        failed_files, 0.0, "Test execution timed out"
                    )
                )
            except (OSError, RuntimeError, ValueError) as e:
                # OSError: File system errors, process execution failures
                # RuntimeError: Pytest execution errors
                # ValueError: Invalid command arguments or configuration
                results.append(
                    self._create_failed_suite(
                        failed_files, 0.0, f"Test execution failed: {str(e)}"
                    )
                )
            else:
                empty = run.returncode == _NO_TESTS_COLLECTED
                (empty_runs if empty else results).append(
                    self._parse_suite_results(cwd, run, 0.0, failed_files)
                )

            # The first run erases the data of an earlier suite, the others must not
            if "--cov" in self.default_pytest_args:
                append_coverage = ["--cov-append"]

        # That a group has no test matters only if no group has one
        results = results or empty_runs
        if reported:
            results = self._without_repeated_failure(results, reported)
        return TestResults(
            total_tests=sum(r.total_tests for r in results),
            passed_tests=sum(r.passed_tests for r in results),
            failed_tests=sum(r.failed_tests for r in results),
            skipped_tests=sum(r.skipped_tests for r in results),
            execution_time=time.time() - start_time,
            individual_results=[i for r in results for i in r.individual_results],
        )

    def _without_repeated_failure(
        self, results: list[TestResults], reported: Path
    ) -> list[TestResults]:
        """Keep one of the runs that failed before any test for the same reason."""
        kept: list[TestResults] = []
        reasons: set[str | None] = set()
        for result in results:
            failures = result.individual_results
            if result.total_tests == 1 and [f.test_file for f in failures] == [
                str(reported)
            ]:
                if failures[0].error_message in reasons:
                    continue
                reasons.add(failures[0].error_message)
            kept.append(result)
        return kept

    def _group_targets(
        self, targets: list[str], cwd: Path, test_files: list[Path], group: list[Path]
    ) -> list[str]:
        """Limit the targets of pytest to the test files of a group."""
        in_group: list[str] = []
        for target in targets:
            path = cwd / target.partition("::")[0]
            files = [f for f in test_files if f == path or path in f.parents]
            # What is no path is an option, and a path without tests is for pytest to judge
            if not files or any(f.parent in group for f in files):
                in_group.append(target)

        # pytest loads the conftest.py of every directory that it enters
        entered = {*group, *(parent for member in group for parent in member.parents)}
        ignored: set[Path] = set()
        for directory in {f.parent for f in test_files}.difference(group):
            outside = [
                path
                for path in (directory, *directory.parents)
                if cwd in path.parents and path not in entered
            ]
            ignored.update(outside[-1:] or directory.glob("*.py"))

        return in_group + [f"--ignore={path.resolve()}" for path in sorted(ignored)]

    def _run_pytest(
        self, targets: list[str], cwd: Path, directories: list[Path], timeout: float
    ) -> subprocess.CompletedProcess[str]:
        """Run pytest with the directories, then cwd, first on the import path."""
        providers = {
            provider
            for directory in directories
            for provider in self._conftest_directories(directory, cwd)
        } - {cwd}
        # A module hides one of its name in a directory further up
        import_path = [
            *sorted(providers, key=lambda path: len(path.parts), reverse=True),
            cwd,
        ]

        return subprocess.run(
            [
                self.python_executable,
                str(_PLUGIN),
                *targets,
                *self.default_pytest_args,
                "-p",
                _PLUGIN.stem,
            ],
            capture_output=True,
            text=True,
            cwd=cwd,
            env={
                **os.environ,
                "BROBOT_MIGRATION_IMPORT_PATH": os.pathsep.join(
                    str(path.resolve()) for path in import_path
                ),
            },
            timeout=timeout,
        )

    def _conftest_directories(self, directory: Path, cwd: Path) -> list[Path]:
        """Get the directory and those above it, below cwd, that have a conftest.py."""
        parents = [
            parent
            for parent in directory.parents
            if cwd in parent.parents and (parent / "conftest.py").exists()
        ]
        return [directory, *parents]

    def _module_names(self, directory: Path) -> set[str]:
        """Get the names that can be imported when the directory is on the path."""
        names = {path.stem for path in directory.glob("*.py")} - {"__init__"}
        return names | {path.parent.name for path in directory.glob("*/*.py")}

    def _group_directories(
        self, directories: list[Path], cwd: Path
    ) -> list[list[Path]]:
        """
        Group the directories so that each test finds the module beside it.

        The directories of a group are on one import path, with cwd last. A name that
        something imports must not stand for different modules there.
        """
        providers = {d: self._conftest_directories(d, cwd) for d in directories}
        imported: set[str] = set()
        for module in {
            module
            for directory in {cwd}.union(*providers.values())
            for module in directory.glob("*.py")
        }:
            code = module.read_text(encoding="utf-8", errors="replace")
            for line in re.findall(
                r"^.*\b(?:import\w*|pytest_plugins)\b.*$", code, re.MULTILINE
            ):
                imported.update(re.findall(r"\w+", line))

        # A test that has no such module beside it expects the one in cwd
        in_cwd = dict.fromkeys(self._module_names(cwd) & imported, cwd)
        groups: list[tuple[list[Path], dict[str, Path]]] = []
        for directory in directories:
            found = dict(in_cwd)
            for provider in reversed(providers[directory]):
                if provider != cwd:
                    names = self._module_names(provider) & imported
                    found.update(dict.fromkeys(names, provider))
            for group, group_found in groups:
                if all(
                    group_found.get(name, provider) == provider
                    for name, provider in found.items()
                ):
                    group.append(directory)
                    group_found.update(found)
                    break
            else:
                groups.append(([directory], found))

        return [group for group, _ in groups] or [[]]

    def _create_failed_suite(
        self,
        test_files: list[Path],
        execution_time: float,
        error_message: str,
        output: str = "",
    ) -> TestResults:
        """Create the results of a suite in which no test could run."""
        return TestResults(
            total_tests=len(test_files),
            passed_tests=0,
            failed_tests=len(test_files),
            skipped_tests=0,
            execution_time=execution_time,
            individual_results=[
                TestResult(
                    test_name=f.name,
                    test_file=str(f),
                    passed=False,
                    execution_time=0.0,
                    error_message=error_message,
                    stack_trace="",
                    output=output,
                )
                for f in test_files
            ],
        )

    def run_specific_tests(
        self, test_patterns: list[str], base_directory: Path
    ) -> TestResults:
        """
        Run specific tests matching the given patterns.

        Args:
            test_patterns: List of test patterns (file names, class names, or method names)
            base_directory: Base directory to search for tests

        Returns:
            TestResults object with results for matching tests
        """
        test_files: set[Path] = set()
        for pattern in test_patterns:
            path = base_directory / pattern.partition("::")[0]
            if path.is_file():
                test_files.add(path)
            elif path.is_dir():
                test_files.update(self._discover_test_files(path))

        return self._run_groups(
            test_patterns,
            base_directory,
            sorted(test_files or self._discover_test_files(base_directory)),
            self.test_config.get("timeout", 300),
            reported=base_directory,
        )

    def _discover_test_files(self, directory: Path) -> list[Path]:
        """Discover test files in the given directory."""
        test_files: list[Path] = []

        # Common test file patterns
        patterns = ["test_*.py", "*_test.py"]

        for pattern in patterns:
            test_files.extend(
                directory.glob(pattern)
            )  # Use glob instead of rglob for exact pattern matching
            # Also search subdirectories
            test_files.extend(directory.rglob(pattern))

        # Remove duplicates and sort
        return sorted(
            {
                test_file
                for test_file in test_files
                if not any(
                    part.startswith(".") or part in _SKIPPED_DIRECTORIES
                    for part in test_file.relative_to(directory).parts[:-1]
                )
            }
        )

    def _parse_single_test_result(
        self,
        test_file: Path,
        subprocess_result: subprocess.CompletedProcess[str],
        execution_time: float,
    ) -> TestResult:
        """Parse the result of a single test execution."""

        # Basic result parsing from pytest output
        passed = subprocess_result.returncode == 0
        output = subprocess_result.stdout + subprocess_result.stderr

        error_message = ""
        stack_trace = ""

        if not passed:
            error_message = self._extract_error_message(output)
            stack_trace = self._extract_stack_trace(output)

        return TestResult(
            test_name=test_file.name,
            test_file=str(test_file),
            passed=passed,
            execution_time=execution_time,
            error_message=error_message,
            stack_trace=stack_trace,
            output=output,
        )

    def _parse_suite_results(
        self,
        test_directory: Path,
        subprocess_result: subprocess.CompletedProcess[str],
        execution_time: float,
        test_files: list[Path],
    ) -> TestResults:
        """Parse the results of a test suite execution."""

        output = subprocess_result.stdout + subprocess_result.stderr

        # A test can write anything to stderr
        total_tests, passed_tests, failed_tests, skipped_tests = (
            self._parse_test_counts(subprocess_result.stdout)
        )

        # pytest exits with an error before any test on a usage or internal error
        if total_tests == 0 and subprocess_result.returncode != 0:
            return self._create_failed_suite(
                test_files,
                execution_time,
                f"pytest ran no test (exit code {subprocess_result.returncode})",
                output,
            )

        # Create individual results from output
        individual_results = self._parse_individual_results(
            subprocess_result.stdout, test_files
        )

        # For example a plugin that fails the run, or pytest.exit() in a test
        if failed_tests == 0 and subprocess_result.returncode != 0:
            failed_run = self._create_failed_suite(
                [test_directory],
                execution_time,
                f"pytest failed without a failed test "
                f"(exit code {subprocess_result.returncode})",
                output,
            )
            total_tests += 1
            failed_tests = 1
            individual_results += failed_run.individual_results

        return TestResults(
            total_tests=total_tests,
            passed_tests=passed_tests,
            failed_tests=failed_tests,
            skipped_tests=skipped_tests,
            execution_time=execution_time,
            individual_results=individual_results,
        )

    def _parse_test_counts(self, output: str) -> tuple[Any, ...]:
        """Parse test counts from pytest output."""
        # The last line with counts, such as "5 passed, 2 failed, 1 skipped in 0.10s":
        # a test can print the like
        count_pattern = r"(\d+)\s+(passed|failed|skipped|error)"
        counts: dict[str, int] = {}
        for line in reversed(output.splitlines()):
            if matches := re.findall(count_pattern, line):
                counts = {outcome: int(number) for number, outcome in matches}
                break

        passed = counts.get("passed", 0)
        failed = counts.get("failed", 0) + counts.get("error", 0)
        skipped = counts.get("skipped", 0)
        return passed + failed + skipped, passed, failed, skipped

    def _parse_individual_results(
        self, output: str, test_files: list[Path]
    ) -> list[TestResult]:
        """Parse individual test results from pytest output."""
        # "path::test PASSED [ 50%]" with -v; "FAILED path::test - message" with -rfE,
        # where a collection error names only the path
        progress, _, summary = output.rpartition("= short test summary info =")
        if not progress:
            progress, summary = summary, ""
        found = [
            (match.group(1), match.group(2), "Test failed")
            for match in re.finditer(
                r"^(\S[^\n]*?::[^\n]+?) (PASSED|FAILED)\b", progress, re.MULTILINE
            )
        ] + [
            (match.group(2), match.group(1), match.group(3) or "Test failed")
            for match in re.finditer(
                r"^(FAILED|ERROR) (\S.*?)(?: - (.*))?$", summary, re.MULTILINE
            )
        ]

        results: dict[str, TestResult] = {}
        for node_id, outcome, message in found:
            test_file, _, test_name = node_id.partition("::")
            passed = outcome == "PASSED"
            results[node_id] = TestResult(
                test_name=test_name.rpartition("::")[2] or test_file,
                test_file=test_file,
                passed=passed,
                execution_time=0.0,  # Would need more detailed parsing
                error_message="" if passed else message,
                stack_trace="",
                output=f"{node_id} {outcome}",
            )

        return list(results.values())

    def _extract_error_message(self, output: str) -> str:
        """Extract error message from pytest output."""
        lines = output.split("\n")

        for i, line in enumerate(lines):
            if "FAILED" in line or "ERROR" in line:
                # Look for the next few lines for error details
                error_lines: list[Any] = []
                for j in range(i + 1, min(i + 10, len(lines))):
                    if lines[j].strip() and not lines[j].startswith("="):
                        error_lines.append(lines[j].strip())
                    else:
                        break

                if error_lines:
                    return " ".join(error_lines)

        return "Test failed - see output for details"

    def _extract_stack_trace(self, output: str) -> str:
        """Extract stack trace from pytest output."""
        lines = output.split("\n")
        stack_trace_lines: list[Any] = []
        in_traceback = False

        for line in lines:
            if "Traceback" in line:
                in_traceback = True

            if in_traceback:
                stack_trace_lines.append(line)

                # Stop at the end of traceback (when we hit an exception name)
                if (
                    line.strip()
                    and not line.startswith(" ")
                    and not line.startswith("Traceback")
                    and 'File "' not in line
                    and line.strip().endswith("Error")
                ):
                    break

        return "\n".join(stack_trace_lines)

    def get_test_environment_info(self) -> dict[str, str]:
        """Get information about the test environment."""
        try:
            # Get Python version
            python_version = subprocess.run(
                [self.python_executable, "--version"], capture_output=True, text=True
            ).stdout.strip()

            # Get pytest version
            pytest_version = subprocess.run(
                [self.python_executable, "-m", "pytest", "--version"],
                capture_output=True,
                text=True,
            ).stdout.strip()

            return {
                "python_version": python_version,
                "pytest_version": pytest_version,
                "python_executable": self.python_executable,
                "config": str(self.test_config),
            }

        except (OSError, RuntimeError) as e:
            # OSError: Process execution failures
            # RuntimeError: Unexpected execution errors
            return {"error": f"Failed to get environment info: {str(e)}"}

    def validate_test_environment(self) -> list[str]:
        """
        Validate that the test environment is properly configured.

        Returns:
            List of validation errors (empty if valid)
        """
        errors = []

        # Check Python executable
        try:
            result = subprocess.run(
                [self.python_executable, "--version"],
                capture_output=True,
                text=True,
                timeout=_VERSION_CHECK_TIMEOUT_S,
            )
            if result.returncode != 0:
                errors.append(
                    f"Python executable not working: {self.python_executable}"
                )
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            # OSError: Process execution failures
            # SubprocessError: Timeout
            # RuntimeError: Unexpected execution errors
            errors.append(f"Cannot execute Python: {str(e)}")

        # Check pytest availability
        try:
            result = subprocess.run(
                [self.python_executable, "-m", "pytest", "--version"],
                capture_output=True,
                text=True,
                timeout=_VERSION_CHECK_TIMEOUT_S,
            )
            if result.returncode != 0:
                errors.append("pytest is not available")
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            # OSError: Process execution failures
            # SubprocessError: Timeout
            # RuntimeError: Unexpected execution errors
            errors.append(f"Cannot execute pytest: {str(e)}")

        return errors
