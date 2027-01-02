"""Migrate command handler."""

from argparse import ArgumentParser, Namespace
from pathlib import Path

from ..cli_commands.base_command import BaseCommand, CommandResult
from ..cli_utils.config_loader import ConfigLoader
from ..cli_utils.output_formatter import OutputFormatter
from ..execution.command_llm_client import CommandLLMClient
from ..orchestrator import TestMigrationOrchestrator


class MigrateCommand(BaseCommand):
    """
    Command to migrate Java tests to Python.

    Handles both dry-run mode (preview) and actual migration.
    Uses TestMigrationOrchestrator for full migration workflow.
    """

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Add migrate command arguments."""
        parser.add_argument(
            "source", type=Path, help="Source directory containing Java tests"
        )

        parser.add_argument(
            "target", type=Path, help="Target directory for Python tests"
        )

        parser.add_argument(
            "--preserve-structure",
            action="store_true",
            default=None,  # None leaves it to the configuration file
            help="Preserve directory structure (default: True)",
        )

        parser.add_argument(
            "--no-preserve-structure",
            action="store_false",
            dest="preserve_structure",
            default=None,
            help="Don't preserve directory structure",
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be migrated without actually doing it",
        )

        parser.add_argument(
            "--output-format",
            choices=["json", "yaml", "text"],
            default="text",
            help="Output format for the test results, if tests are run (default: text)",
        )

        parser.add_argument(
            "--report-file", type=Path, help="Save migration report to file"
        )

        parser.add_argument(
            "--llm-command",
            metavar="TEMPLATE",
            help="Command that translates a test, for example 'my-llm --ask {prompt}'. "
            "It is run once for each Java file, in an empty directory, so its paths "
            "must be absolute. {prompt} becomes one argument, which "
            "holds the whole Java source, so the source is sent to this command. "
            "An API key belongs in the environment of the command, not in TEMPLATE. "
            "A file is not translated if its prompt is over the size limit of the "
            "system: 128 KiB on Linux, 32767 characters for the whole command on "
            "Windows. The translated tests are not run. Without this option nothing "
            "is translated",
        )

    def execute(self, args: Namespace) -> CommandResult:
        """Execute the migrate command."""
        print(f"Migrating tests from {args.source} to {args.target}")

        # Validate source directory
        if error := self.validate_path_exists(args.source, "Source directory"):
            return error

        try:
            llm_client = None
            if args.llm_command is None:
                print("No --llm-command: nothing will be translated")
            else:
                llm_client = CommandLLMClient(args.llm_command)

            # Load or create configuration
            config = ConfigLoader.load_or_create(args)

            # Create orchestrator
            orchestrator = TestMigrationOrchestrator(config, llm_client)

            if args.dry_run:
                return self._handle_dry_run(orchestrator, args.source, args.target)

            # Create target directory if it doesn't exist
            args.target.mkdir(parents=True, exist_ok=True)

            # Execute migration
            print("Starting migration process...")
            results = orchestrator.migrate_test_suite(args.source, args.target)

            # Display results
            translated = orchestrator.migration_state["migrated_tests"]
            if results.total_tests:
                OutputFormatter.display_migration_results(results, args.output_format)
            elif translated:
                print(
                    f"{len(translated)} files translated. Their tests were not run: "
                    f"review the files, then run 'validate {args.target}'"
                )

            # Save report if requested
            if args.report_file:
                OutputFormatter.save_migration_report(
                    results, args.report_file, orchestrator
                )

            # Return appropriate exit code
            if failed := orchestrator.migration_state["failed_migrations"]:
                errors = "\n".join(f"  {migration['error']}" for migration in failed)
                return CommandResult(
                    exit_code=1, message=f"{len(failed)} files not migrated:\n{errors}"
                )
            if results.total_tests == 0 and not translated:
                return CommandResult(exit_code=1, message="No tests found to migrate")
            return CommandResult(exit_code=0 if results.failed_tests == 0 else 1)

        except Exception as e:
            self.log_traceback()
            return CommandResult(exit_code=1, message=f"Migration failed: {str(e)}")

    def _handle_dry_run(
        self, orchestrator: TestMigrationOrchestrator, source: Path, target: Path
    ) -> CommandResult:
        """Handle dry run mode."""
        print("DRY RUN MODE - No files will be modified")
        print("-" * 50)

        try:
            # Discover tests without migrating
            discovered_tests = orchestrator._discover_tests(source)

            print(f"Found {len(discovered_tests)} test files:")

            target_paths = orchestrator._generate_target_paths(discovered_tests, target)
            for test_file, target_path in zip(
                discovered_tests, target_paths, strict=True
            ):
                print(f"  {test_file.path} -> {target_path}")
                print(f"    Type: {test_file.test_type.value}")
                print(f"    Package: {test_file.package}")
                if test_file.mock_usage:
                    print(f"    Mock usage: {len(test_file.mock_usage)} mocks")
                print()

            if unreadable := len(orchestrator.scanner.unreadable_files):
                return CommandResult(
                    exit_code=1, message=f"{unreadable} files could not be read"
                )
            return CommandResult(exit_code=0 if discovered_tests else 1)

        except Exception as e:
            self.log_traceback()
            return CommandResult(exit_code=1, message=f"Dry run failed: {str(e)}")
