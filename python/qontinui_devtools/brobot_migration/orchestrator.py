"""
Migration orchestrator for coordinating the complete test migration process.
"""

import itertools
import logging
import traceback
from pathlib import Path
from typing import Any

from .core.interfaces import MigrationOrchestrator
from .core.models import (
    FailureType,
    MigrationConfig,
    SuspectedCause,
    TestFailure,
    TestFile,
    TestResult,
    TestResults,
    TestType,
)
from .core.unique_names import unique_names
from .discovery.classifier import TestClassifier
from .discovery.scanner import BrobotTestScanner
from .execution.hybrid_test_translator import HybridTestTranslator, TranslationError
from .execution.pytest_runner import PytestRunner
from .validation.coverage_tracker import CoverageTracker
from .validation.reporting import DiagnosticReporterImpl
from .validation.result_validator import ResultValidator
from .validation.test_failure_analyzer import TestFailureAnalyzer


class TestMigrationOrchestrator(MigrationOrchestrator):
    """
    Orchestrates the complete test migration process from Java Brobot tests
    to Python Qontinui tests.

    This class coordinates:
    - Test discovery and classification
    - Test translation and generation
    - Test execution and validation
    - Error handling and recovery
    - Progress tracking and reporting
    """

    def __init__(
        self, config: MigrationConfig | None = None, llm_client: Any = None
    ) -> None:
        """
        Initialize the migration orchestrator.

        Args:
            config: Migration configuration (uses default if None)
            llm_client: Translates the Java code. Its translations are not run
        """
        self.config = config or MigrationConfig(
            source_directories=[], target_directory=Path("tests/migrated")
        )
        self.logger = self._setup_logging()

        # Initialize components
        self.scanner = BrobotTestScanner(self.config)
        self.classifier = TestClassifier()
        self.llm_client = llm_client
        self.translator = HybridTestTranslator(llm_client)
        self.runner = PytestRunner()
        self.failure_analyzer = TestFailureAnalyzer()
        self.result_validator = ResultValidator()

        # Type guards for config attributes
        source_dir = Path(".")
        if config is not None and config.source_directories:
            source_dir = config.source_directories[0]

        target_dir = Path(".")
        if config is not None and config.target_directory is not None:
            target_dir = config.target_directory

        self.coverage_tracker = CoverageTracker(
            java_source_dir=source_dir,
            python_target_dir=target_dir,
        )
        self.diagnostic_reporter = DiagnosticReporterImpl()

        # Migration state
        self.migration_state: dict[str, Any] = {
            "discovered_tests": [],
            "migrated_tests": [],
            "failed_migrations": [],
            "execution_results": None,
            "validation_results": None,
        }

    def migrate_test_suite(self, source_path: Path, target_path: Path) -> TestResults:
        """
        Migrate a complete test suite from Java to Python.

        Args:
            source_path: Path to Java test source directory
            target_path: Path to Python test target directory

        Returns:
            TestResults with migration and execution results
        """
        self.logger.info(f"Starting test migration from {source_path} to {target_path}")

        try:
            # Phase 1: Discovery and Classification
            self.logger.info("Phase 1: Discovering and classifying tests")
            discovered_tests = self._discover_tests(source_path)
            unreadable_files = [
                self._failed_migration(path, f"Failed to migrate {path}: cannot be read")
                for path in self.scanner.unreadable_files
            ]
            self.migration_state["failed_migrations"] = unreadable_files

            if not discovered_tests:
                self.logger.warning("No tests discovered in source directory")
                return self._create_empty_results("No tests found to migrate")

            self.migration_state["discovered_tests"] = discovered_tests
            self.logger.info(f"Discovered {len(discovered_tests)} test files")

            # Phase 2: Translation and Generation
            self.logger.info("Phase 2: Translating and generating Python tests")
            migration_results = unreadable_files + self._migrate_tests(
                discovered_tests, target_path
            )

            successful_migrations = [r for r in migration_results if r["success"]]
            failed_migrations = [r for r in migration_results if not r["success"]]

            self.migration_state["migrated_tests"] = successful_migrations
            self.migration_state["failed_migrations"] = failed_migrations

            self.logger.info(
                f"Successfully migrated {len(successful_migrations)} tests"
            )
            if failed_migrations:
                self.logger.warning(f"Failed to migrate {len(failed_migrations)} tests")

            # Code from an LLM could do anything, so somebody has to read it first.
            # The target can also hold such code from an earlier run
            if self.llm_client or not successful_migrations:
                return self._create_empty_results("Translated tests are not run")

            # Phase 3: Execution and Validation
            self.logger.info("Phase 3: Executing and validating migrated tests")
            execution_results = self._execute_migrated_tests(target_path)

            self.migration_state["execution_results"] = execution_results

            # Phase 4: Analysis and Reporting
            self.logger.info("Phase 4: Analyzing results and generating reports")
            final_results = self._analyze_and_report(
                execution_results, migration_results
            )

            self.logger.info("Migration process completed")
            return final_results

        except Exception as e:
            self.logger.error(f"Migration failed with error: {str(e)}")
            self.logger.error(traceback.format_exc())
            return self._create_error_results(str(e))

    def validate_migration(self, migrated_tests: Path) -> TestResults:
        """
        Validate a previously migrated test suite.

        Args:
            migrated_tests: Path to migrated Python tests

        Returns:
            TestResults with validation results
        """
        self.logger.info(f"Validating migrated tests at {migrated_tests}")

        try:
            # Execute tests
            execution_results = self._execute_migrated_tests(migrated_tests)

            # Validate results
            self.result_validator.validate_test_results(execution_results)

            # Generate diagnostic report
            if execution_results.failed_tests > 0:
                self._analyze_failures(execution_results)

            return execution_results

        except Exception as e:
            self.logger.error(f"Validation failed: {str(e)}")
            return self._create_error_results(str(e))

    def recover_from_failure(
        self, failed_test: str, error_info: dict[str, Any]
    ) -> bool:
        """
        Attempt to recover from a migration failure.

        Args:
            failed_test: Name of the failed test
            error_info: Error information dictionary

        Returns:
            True if recovery was successful
        """
        self.logger.info(f"Attempting recovery for failed test: {failed_test}")

        try:
            # Analyze the failure
            failure = TestFailure(
                test_name=failed_test,
                test_file=error_info.get("test_file", ""),
                error_message=error_info.get("error_message", ""),
                stack_trace=error_info.get("stack_trace", ""),
                failure_type=FailureType.UNKNOWN,
                suspected_cause=SuspectedCause.UNKNOWN,
            )

            analysis = self.failure_analyzer.analyze_failure(failure)

            # Apply suggested fixes if available
            if analysis.suggested_fixes and analysis.confidence > 0.7:
                return self._apply_automated_fixes(failed_test, analysis)

            return False

        except Exception as e:
            self.logger.error(f"Recovery attempt failed: {str(e)}")
            return False

    def get_migration_progress(self) -> dict[str, Any]:
        """
        Get current migration progress information.

        Returns:
            Dictionary with progress details
        """
        discovered = self.migration_state.get("discovered_tests", [])
        migrated = self.migration_state.get("migrated_tests", [])
        failed = self.migration_state.get("failed_migrations", [])
        return {
            "discovered_tests": len(discovered) if discovered else 0,
            "migrated_tests": len(migrated) if migrated else 0,
            "failed_migrations": len(failed) if failed else 0,
            "execution_status": (
                "completed" if self.migration_state["execution_results"] else "pending"
            ),
            "validation_status": (
                "completed" if self.migration_state["validation_results"] else "pending"
            ),
        }

    def _discover_tests(self, source_path: Path) -> list[TestFile]:
        """Discover and classify test files in the source directory."""
        try:
            # Scan for test files
            test_files = self.scanner.scan_directory(source_path)

            # Classify each test file
            for test_file in test_files:
                test_file.test_type = self.classifier.classify_test(test_file)
                test_file.mock_usage = self.classifier.analyze_mock_usage(test_file)

            return test_files

        except Exception as e:
            self.logger.error(f"Test discovery failed: {str(e)}")
            raise

    def _migrate_tests(
        self, test_files: list[TestFile], target_path: Path
    ) -> list[dict[str, Any]]:
        """Migrate test files to Python equivalents."""
        migration_results: list[Any] = []

        # Ensure target directory exists
        target_path.mkdir(parents=True, exist_ok=True)

        target_files = self._generate_target_paths(test_files, target_path)
        if self.llm_client:
            count = sum(not target_file.exists() for target_file in target_files)
            print(f"Sending the Java source of {count} files to the LLM")
        for test_file, target_file in zip(test_files, target_files, strict=True):
            try:
                self.logger.debug(f"Migrating test file: {test_file.path}")

                # It may hold work that was completed by hand
                if target_file.exists():
                    raise FileExistsError(
                        f"{target_file} already exists and was not overwritten"
                    )

                # Translate the test file
                python_code = self.translator.translate_test_file(test_file)

                # Write the migrated test
                target_file.parent.mkdir(parents=True, exist_ok=True)
                target_file.write_text(python_code, encoding="utf-8")

                migration_results.append(
                    {
                        "success": True,
                        "source_file": str(test_file.path),
                        "target_file": str(target_file),
                        "test_type": test_file.test_type.value,
                        "error": None,
                    }
                )

                self.logger.debug(
                    f"Successfully migrated: {test_file.path} -> {target_file}"
                )

            except Exception as e:
                error_msg = f"Failed to migrate {test_file.path}: {str(e)}"
                if isinstance(e, TranslationError) and e.answer:
                    error_msg += f". {self._save_rejected(target_file, e.answer)}"
                self.logger.error(error_msg)

                migration_results.append(
                    self._failed_migration(
                        test_file.path, error_msg, test_file.test_type.value
                    )
                )

        return migration_results

    def _save_rejected(self, target_file: Path, answer: str) -> str:
        """Keep a rejected answer under a new name that pytest does not collect."""
        names = (f"{target_file.name}.{n}.rejected" for n in itertools.count(1))
        rejected = next(
            path for name in names if not (path := target_file.with_name(name)).exists()
        )
        try:
            rejected.parent.mkdir(parents=True, exist_ok=True)
            rejected.write_text(answer, encoding="utf-8")
        except OSError as e:
            return f"The answer could not be saved: {e}"
        return f"The answer is in {rejected}"

    def _failed_migration(
        self, source_file: Path, error: str, test_type: str = TestType.UNKNOWN.value
    ) -> dict[str, Any]:
        """Describe a Java file that was not migrated."""
        return {
            "success": False,
            "source_file": str(source_file),
            "target_file": None,
            "test_type": test_type,
            "error": error,
        }

    def _execute_migrated_tests(self, target_path: Path) -> TestResults:
        """Execute the migrated Python tests."""
        try:
            # Configure test environment
            self.runner.configure_test_environment(
                {
                    "verbose": self.config.diagnostic_level == "detailed",
                    "capture_output": True,
                    "collect_coverage": True,
                }
            )

            # Run the test suite
            results = self.runner.run_test_suite(target_path)

            # Update coverage tracking
            self.coverage_tracker.update_coverage(
                test_name="test_suite", coverage_data=results
            )

            return results

        except Exception as e:
            self.logger.error(f"Test execution failed: {str(e)}")
            raise

    def _analyze_and_report(
        self, execution_results: TestResults, migration_results: list[dict[str, Any]]
    ) -> TestResults:
        """Analyze results and generate comprehensive reports."""
        try:
            # Analyze any test failures
            if execution_results.failed_tests > 0:
                self._analyze_failures(execution_results)

            # Generate migration summary
            migration_summary = self._generate_migration_summary(
                migration_results, execution_results
            )

            # Generate diagnostic report
            diagnostic_report = self.diagnostic_reporter.generate_migration_summary(
                execution_results
            )

            # Log summary information
            self.logger.info(f"Migration Summary: {migration_summary}")
            self.logger.info(f"Diagnostic Report: {diagnostic_report}")

            return execution_results

        except Exception as e:
            self.logger.error(f"Analysis and reporting failed: {str(e)}")
            return execution_results

    def _analyze_failures(self, execution_results: TestResults) -> None:
        """Analyze test failures to categorize and suggest fixes."""
        for result in execution_results.individual_results:
            if not result.passed and result.error_message:
                failure = TestFailure(
                    test_name=result.test_name,
                    test_file=result.test_file,
                    error_message=result.error_message,
                    stack_trace=result.stack_trace or "",
                    failure_type=FailureType.RUNTIME_ERROR,
                    suspected_cause=SuspectedCause.UNKNOWN,
                )

                analysis = self.failure_analyzer.analyze_failure(failure)

                self.logger.warning(f"Test failure analysis for {result.test_name}:")
                self.logger.warning(f"  Migration issue: {analysis.is_migration_issue}")
                self.logger.warning(f"  Code issue: {analysis.is_code_issue}")
                self.logger.warning(f"  Confidence: {analysis.confidence:.2f}")

                if analysis.suggested_fixes:
                    self.logger.info(f"  Suggested fixes: {analysis.suggested_fixes}")

    def _generate_target_paths(
        self, test_files: list[TestFile], target_path: Path
    ) -> list[Path]:
        """Generate a target path of its own for each test file."""
        suffix = "_test.py"
        paths = [self._generate_target_path(file, target_path) for file in test_files]
        return [
            Path(f"{name}{suffix}")
            for name in unique_names([str(path).removesuffix(suffix) for path in paths])
        ]

    def _generate_target_path(self, test_file: TestFile, target_path: Path) -> Path:
        """Generate the target path for a migrated test file."""
        # pytest collects "*_test.py"
        python_name = f"{test_file.path.stem.removesuffix('Test')}_test.py"

        if self.config.preserve_structure:
            return target_path / self._get_relative_directory(test_file) / python_name

        # Flat structure
        return target_path / python_name

    def _get_relative_directory(self, test_file: TestFile) -> Path:
        """Get the directory of a test below its source directory."""
        for source_directory in self.config.source_directories:
            if test_file.path.is_relative_to(source_directory):
                relative_path = test_file.path.relative_to(source_directory).parent
                # The Maven layout directories have no Python counterpart
                return Path(f"/{relative_path}/".replace("/src/test/java/", "/")[1:])

        # Outside the configured directories only the package names the structure
        return Path(*test_file.package.split("."))

    def _generate_migration_summary(
        self, migration_results: list[dict[str, Any]], execution_results: TestResults
    ) -> dict[str, Any]:
        """Generate a summary of the migration process."""
        successful_migrations = [r for r in migration_results if r["success"]]
        failed_migrations = [r for r in migration_results if not r["success"]]

        return {
            "total_discovered": len(migration_results),
            "successful_migrations": len(successful_migrations),
            "failed_migrations": len(failed_migrations),
            "migration_success_rate": (
                len(successful_migrations) / len(migration_results)
                if migration_results
                else 0
            ),
            "total_tests_executed": execution_results.total_tests,
            "tests_passed": execution_results.passed_tests,
            "tests_failed": execution_results.failed_tests,
            "test_success_rate": (
                execution_results.passed_tests / execution_results.total_tests
                if execution_results.total_tests > 0
                else 0
            ),
            "execution_time": execution_results.execution_time,
        }

    def _apply_automated_fixes(self, failed_test: str, analysis: Any) -> bool:
        """Apply automated fixes based on failure analysis."""
        # This is a placeholder for automated fix application
        # In practice, this would implement specific fix strategies
        self.logger.info(
            f"Automated fix application not yet implemented for {failed_test}"
        )
        return False

    def _create_empty_results(self, message: str) -> TestResults:
        """Create empty test results with a message."""
        return TestResults(
            total_tests=0,
            passed_tests=0,
            failed_tests=0,
            skipped_tests=0,
            execution_time=0.0,
            individual_results=[],
        )

    def _create_error_results(self, error_message: str) -> TestResults:
        """Create error test results."""
        return TestResults(
            total_tests=1,
            passed_tests=0,
            failed_tests=1,
            skipped_tests=0,
            execution_time=0.0,
            individual_results=[
                TestResult(
                    test_name="migration_error",
                    test_file="orchestrator",
                    passed=False,
                    execution_time=0.0,
                    error_message=error_message,
                    stack_trace="",
                    output="",
                )
            ],
        )

    def _setup_logging(self) -> logging.Logger:
        """Set up logging for the orchestrator."""
        logger = logging.getLogger("test_migration_orchestrator")

        if not logger.handlers:
            handler = logging.StreamHandler()
            formatter = logging.Formatter(
                "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
            )
            handler.setFormatter(formatter)
            logger.addHandler(handler)

        # Set log level based on config
        if self.config.diagnostic_level == "detailed":
            logger.setLevel(logging.DEBUG)
        elif self.config.diagnostic_level == "normal":
            logger.setLevel(logging.INFO)
        else:
            logger.setLevel(logging.WARNING)

        return logger
