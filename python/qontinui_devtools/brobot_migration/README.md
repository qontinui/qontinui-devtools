# Brobot Migration Tool

## Overview

This module provides a comprehensive suite of tools for migrating Java unit and integration tests from the Brobot library to equivalent Python tests in the Qontinui project.

## Migration from qontinui Core Library

**Status:** Migrated from `qontinui.test_migration` to `qontinui_devtools.brobot_migration` (Phase 2: Core Library Cleanup)

This migration tool was originally part of the qontinui core library but has been moved to qontinui-devtools since it's a one-time migration utility for users transitioning from Brobot, not core automation functionality.

## Features

- **Test Discovery**: Scan Java test files and classify them by type
- **Code Translation**: Convert Java test code to Python using hybrid LLM + rule-based approach
- **Mock Generation**: Automatically generate Qontinui mocks for Brobot APIs
- **Validation**: Verify translated tests match original behavior
- **Coverage Analysis**: Track migration progress and test coverage
- **Reporting**: Generate detailed migration reports

## Usage

### Command Line Interface

```bash
# Discover tests
python -m qontinui_devtools.brobot_migration.cli discover /path/to/brobot/tests

# Preview the target files without writing them
python -m qontinui_devtools.brobot_migration.cli migrate /path/to/brobot/tests /path/to/qontinui/tests --dry-run

# Migrate tests, then run them
python -m qontinui_devtools.brobot_migration.cli migrate /path/to/brobot/tests /path/to/qontinui/tests

# Run previously migrated tests
python -m qontinui_devtools.brobot_migration.cli validate /path/to/qontinui/tests

# Generate report
python -m qontinui_devtools.brobot_migration.cli report /path/to/qontinui/tests --output migration-report.html

# Create and check a configuration file
python -m qontinui_devtools.brobot_migration.cli config --create --output migration_config.json
python -m qontinui_devtools.brobot_migration.cli config --validate --input migration_config.json
```

`-h` after a command lists its options. `-v`, `-vv` and `-vvv`, before the command, raise the log level; `-vvv` also prints the traceback of an unexpected error.

### Programmatic API

```python
from pathlib import Path

from qontinui_devtools.brobot_migration.core.models import MigrationConfig
from qontinui_devtools.brobot_migration.orchestrator import TestMigrationOrchestrator

source = Path("/path/to/brobot/tests")
target = Path("/path/to/qontinui/tests")
orchestrator = TestMigrationOrchestrator(
    MigrationConfig(source_directories=[source], target_directory=target)
)
results = orchestrator.migrate_test_suite(source, target)
print(results.passed_tests, results.failed_tests)
```

## Tests

`poetry run pytest` at the repository root runs them together with `python/tests`. To run only these:

```bash
poetry run pytest python/qontinui_devtools/brobot_migration/tests
```

## Architecture

```
brobot_migration/
├── cli.py                    # Command-line interface
├── cli_commands/             # One module per command
├── orchestrator.py           # Main migration orchestrator
├── minimal_orchestrator.py   # Discovery and validation only
├── discovery/                # Test discovery and classification
│   ├── scanner.py
│   └── classifier.py
├── translation/              # Code translation engines
│   ├── llm_test_translator.py
│   ├── hybrid_test_translator.py
│   └── assertion_converter.py
├── mocks/                    # Mock generation
│   ├── brobot_mock_analyzer.py
│   └── qontinui_mock_generator.py
├── validation/               # Test validation
│   ├── behavior_comparator.py
│   └── coverage_tracker.py
├── reporting/                # Report generation
│   └── dashboard.py
└── tests/
```

## Configuration

`config --create` writes a file with the defaults. Pass it before the command: `--config migration_config.json`.

```json
{
  "source_directories": ["/path/to/brobot/tests"],
  "target_directory": "/path/to/qontinui/tests",
  "preserve_structure": true,
  "enable_mock_migration": true,
  "diagnostic_level": "detailed",
  "parallel_execution": true
}
```

## Dependencies

- qontinui (core library)
- pytest (for running migrated tests)

## Known Limitations

- The command line has no option for an LLM client. Without one, a test class is migrated to a placeholder: pass a client to `HybridTestTranslator` for a real translation
- Complex Java generics may require manual review
- Some Brobot-specific patterns may not have direct Qontinui equivalents
- Integration tests with external dependencies need manual configuration

## Support

This is a one-time migration tool. For issues, please refer to:
- Qontinui documentation: https://qontinui.github.io
- GitHub issues: https://github.com/qontinui/qontinui-devtools/issues
