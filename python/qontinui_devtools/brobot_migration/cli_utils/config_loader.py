"""Configuration loading utilities."""

import json
from argparse import Namespace
from pathlib import Path

from ..core.models import (
    DEFAULT_EXCLUDE_PATTERNS,
    DEFAULT_JAVA_TEST_PATTERNS,
    MigrationConfig,
)

# The level that -v and -vv ask for, from the least detailed
DIAGNOSTIC_LEVELS = ("minimal", "normal", "detailed")


class ConfigLoader:
    """
    Handles loading and creating migration configurations.

    Supports loading from:
    - Configuration files (JSON)
    - Command line arguments
    """

    @staticmethod
    def load_or_create(args: Namespace) -> MigrationConfig:
        """
        Load configuration from file or create from command line arguments.

        Args:
            args: Parsed command line arguments

        Returns:
            MigrationConfig instance
        """
        if getattr(args, "config", None):
            # A missing file raises: the defaults are not what was asked for
            config = ConfigLoader._load_from_file(args.config)
        else:
            config = ConfigLoader._create_default()

        # The command line overrides the file. The target paths keep the structure
        # below the source directory, so it has to be the one that is read
        source = getattr(args, "source", None)
        if source is not None:
            config.source_directories = [source]
        target = getattr(args, "target", None)
        if target is not None:
            config.target_directory = target
        preserve_structure = getattr(args, "preserve_structure", None)
        if preserve_structure is not None:
            config.preserve_structure = preserve_structure
        # -v only adds detail: it does not lower the level of the file. A level that
        # is not known counts as the lowest, as it does for the orchestrators
        requested = min(args.verbose, len(DIAGNOSTIC_LEVELS) - 1)
        configured = (
            DIAGNOSTIC_LEVELS.index(config.diagnostic_level)
            if config.diagnostic_level in DIAGNOSTIC_LEVELS
            else 0
        )
        if requested > configured:
            config.diagnostic_level = DIAGNOSTIC_LEVELS[requested]
        return config

    @staticmethod
    def _load_from_file(config_file: Path) -> MigrationConfig:
        """Load configuration from a JSON file."""
        with open(config_file) as f:
            config_data = json.load(f)

        return MigrationConfig(
            source_directories=[Path(d) for d in config_data["source_directories"]],
            target_directory=Path(config_data["target_directory"]),
            preserve_structure=config_data.get("preserve_structure", True),
            diagnostic_level=config_data.get("diagnostic_level", "detailed"),
            java_test_patterns=config_data.get(
                "java_test_patterns", DEFAULT_JAVA_TEST_PATTERNS
            ),
            exclude_patterns=config_data.get(
                "exclude_patterns", DEFAULT_EXCLUDE_PATTERNS
            ),
        )

    @staticmethod
    def _create_default() -> MigrationConfig:
        """Create the defaults to which the command line is applied."""
        return MigrationConfig(
            source_directories=[],
            target_directory=Path("tests/migrated"),
            diagnostic_level=DIAGNOSTIC_LEVELS[0],
        )

    @staticmethod
    def validate_config_file(config_file: Path) -> tuple[bool, str | None]:
        """
        Validate an existing configuration file.

        Args:
            config_file: Path to configuration file

        Returns:
            Tuple of (is_valid, error_message)
        """
        if not config_file.exists():
            return False, "Configuration file not found"

        try:
            with open(config_file) as f:
                config_data = json.load(f)

            required_fields = [
                "source_directories",
                "target_directory",
                "preserve_structure",
                "diagnostic_level",
            ]

            missing_fields = [
                field for field in required_fields if field not in config_data
            ]

            if missing_fields:
                return False, f"Missing required fields: {missing_fields}"

            return True, None

        except json.JSONDecodeError as e:
            return False, f"Invalid JSON in configuration file: {str(e)}"
        except Exception as e:
            return False, f"Error validating configuration: {str(e)}"
