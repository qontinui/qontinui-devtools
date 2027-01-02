"""
Command-line interface for the Brobot test migration tool.

Refactored to use Command Pattern for better separation of concerns.
All command logic is delegated to specialized command handlers.
"""

import argparse
import logging
import sys
import traceback
from pathlib import Path

from .cli_commands import (
    BaseCommand,
    ConfigCommand,
    DiscoverCommand,
    MigrateCommand,
    ReportCommand,
    ValidateCommand,
)


class TestMigrationCLI:
    """
    Command-line interface for the Brobot to Qontinui test migration tool.

    Uses Command Pattern to delegate to specialized command handlers:
    - DiscoverCommand: Test discovery
    - MigrateCommand: Migration workflow
    - ValidateCommand: Validation workflow
    - ReportCommand: Report generation
    - ConfigCommand: Configuration management
    """

    def __init__(self) -> None:
        """Initialize the CLI with command handlers."""
        self.commands: dict[str, BaseCommand] = {
            "discover": DiscoverCommand(),
            "migrate": MigrateCommand(),
            "validate": ValidateCommand(),
            "report": ReportCommand(),
            "config": ConfigCommand(),
        }
        self.parser = self._create_parser()

    def run(self, args: list[str] | None = None) -> int:
        """
        Run the CLI with the given arguments.

        Args:
            args: Command line arguments (uses sys.argv if None)

        Returns:
            Exit code (0 for success, non-zero for error)
        """
        parsed_args = self.parser.parse_args(args)

        try:
            # Set up logging level based on verbosity
            self._configure_logging(parsed_args.verbose)

            # Execute the appropriate command
            if parsed_args.command in self.commands:
                command = self.commands[parsed_args.command]
                result = command.execute(parsed_args)

                if result.message:
                    if result.exit_code == 0:
                        print(result.message)
                    else:
                        logging.error(result.message)

                return result.exit_code
            else:
                self.parser.print_help()
                return 1

        except KeyboardInterrupt:
            print("\nOperation cancelled by user.")
            return 130
        except Exception as e:
            logging.error(f"Error: {str(e)}")
            if parsed_args.verbose > 2:
                traceback.print_exc()
            return 1

    def _create_parser(self) -> argparse.ArgumentParser:
        """Create the argument parser with all subcommands."""
        parser = argparse.ArgumentParser(
            prog="python -m qontinui_devtools.brobot_migration.cli",
            description="Migrate Brobot Java tests to Qontinui Python tests",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="""
Examples:
  # Discover tests in a Brobot directory
  python -m qontinui_devtools.brobot_migration.cli discover /path/to/brobot/tests

  # Preview a migration (dry run)
  python -m qontinui_devtools.brobot_migration.cli migrate /path/to/brobot/tests /path/to/qontinui/tests --dry-run

  # Migrate tests from Brobot to Qontinui. The Java source is sent to the command
  python -m qontinui_devtools.brobot_migration.cli migrate /path/to/brobot/tests /path/to/qontinui/tests --llm-command 'my-llm --ask {prompt}'

  # Validate previously migrated tests
  python -m qontinui_devtools.brobot_migration.cli validate /path/to/qontinui/tests

  # Generate migration report
  python -m qontinui_devtools.brobot_migration.cli report /path/to/qontinui/tests --format html

  # Create configuration file
  python -m qontinui_devtools.brobot_migration.cli config --create --output migration.json
            """,
        )

        # Global options
        parser.add_argument(
            "-v",
            "--verbose",
            action="count",
            default=0,
            help="Increase verbosity (use -v, -vv, or -vvv)",
        )

        parser.add_argument("--config", type=Path, help="Path to configuration file")

        # Subcommands
        subparsers = parser.add_subparsers(dest="command", help="Available commands")

        help_texts = {
            "discover": "Discover Java tests",
            "migrate": "Migrate Java tests to Python",
            "validate": "Validate migrated tests",
            "report": "Generate migration reports",
            "config": "Manage configuration",
        }
        for name, command in self.commands.items():
            command.add_arguments(subparsers.add_parser(name, help=help_texts[name]))

        return parser

    def _configure_logging(self, verbose_level: int) -> None:
        """Configure logging based on verbosity level."""
        if verbose_level >= 3:
            level = logging.DEBUG
        elif verbose_level >= 2:
            level = logging.INFO
        elif verbose_level >= 1:
            level = logging.WARNING
        else:
            level = logging.ERROR

        logging.basicConfig(
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )
        # An import has already configured logging, which makes basicConfig do nothing
        logging.getLogger().setLevel(level)


def main() -> None:
    """Main entry point for the CLI."""
    cli = TestMigrationCLI()
    exit_code = cli.run()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
