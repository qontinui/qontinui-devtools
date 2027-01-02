"""Configuration loading utilities."""

import json
from argparse import Namespace
from pathlib import Path

from ..core.models import (
    DEFAULT_EXCLUDE_PATTERNS,
    DEFAULT_JAVA_TEST_PATTERNS,
    MigrationConfig,
)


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
            config = ConfigLoader._create_from_args(args)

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
    def _create_from_args(args: Namespace) -> MigrationConfig:
        """Create configuration from command line arguments."""
        source_dirs = [args.source] if hasattr(args, "source") else []
        target_dir = args.target if hasattr(args, "target") else Path("tests/migrated")

        return MigrationConfig(
            source_directories=source_dirs,
            target_directory=target_dir,
            diagnostic_level=(
                "detailed"
                if args.verbose > 1
                else "normal" if args.verbose > 0 else "minimal"
            ),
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
