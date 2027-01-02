# Brobot Migration Tool

## Overview

This module provides a comprehensive suite of tools for migrating Java unit and integration tests from the Brobot library to equivalent Python tests in the Qontinui project.

**`migrate` does not produce a runnable translation yet.** From the command line it translates nothing: it writes a skipped test for each Java class, lists the class as not migrated and exits with 1. See [Known Limitations](#known-limitations).

## Migration from qontinui Core Library

**Status:** Migrated from `qontinui.test_migration` to `qontinui_devtools.brobot_migration` (Phase 2: Core Library Cleanup)

This migration tool was originally part of the qontinui core library but has been moved to qontinui-devtools since it's a one-time migration utility for users transitioning from Brobot, not core automation functionality.

## Features

- **Test Discovery**: Scan Java test files and classify them by type
- **Code Translation**: Convert Java test code to Python using hybrid LLM + rule-based approach
- **Mock Generation**: Automatically generate Qontinui mocks for Brobot APIs
- **Validation**: Run the migrated Python tests and name each failure. The Java tests are not run: the Java side of the behavior comparator is a fixed result. Two outputs are equal if their words, numbers and operators are the same; punctuation, quotes, white space, times such as `2026-01-31 10:00:00`, numbers such as `0x1F` and the first directory of an absolute path make no difference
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

The command line overrides the configuration file: the source directory of `discover` and `migrate` replaces `source_directories`, the target directory of `migrate` replaces `target_directory`, and `--preserve-structure` and `--no-preserve-structure` replace `preserve_structure`. `-v` raises a lower `diagnostic_level` to `normal`, `-vv` and `-vvv` to `detailed`.

`-h` after a command lists its options. `-v`, `-vv` and `-vvv`, before the command, raise the log level; `-vvv` also prints the traceback of a command that fails.

`discover` and `migrate` read the files that match `java_test_patterns` and not `exclude_patterns` in the configuration. A file that is not UTF-8 gives a warning and exit code 1.

`migrate` never overwrites a file: if the target exists, it reports the Java file as not migrated. It exits with 1 if it finds no Java test, if a file is not translated or if a migrated test fails. `validate` exits with 1 if a test fails or none passes.

The tests can import the modules in their own directory. Directories that have different modules of one name run one after the other, each in its own pytest. A report that your pytest configuration writes, such as `--junitxml` in `addopts`, then holds only the last of these runs. If a module of yours has the name of one that Python or pytest has already loaded, such as `calendar.py`, a test that imports it gets the other one. The directory of the tests also comes before the `pythonpath` of your pytest configuration: of two modules with one name, the one there wins over the one in `src`.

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

`config --create` writes a file with the defaults. If the file exists, it changes nothing and exits with 1. Pass it before the command: `--config migration_config.json`.

```json
{
  "source_directories": ["/path/to/brobot/tests"],
  "target_directory": "/path/to/qontinui/tests",
  "preserve_structure": true,
  "diagnostic_level": "detailed",
  "java_test_patterns": ["*Test.java", "*Tests.java", "Test*.java"],
  "exclude_patterns": ["*/target/*", "*/build/*", "*/.git/*", "*/node_modules/*"]
}
```

## Dependencies

- qontinui (core library)
- pytest (for running migrated tests)

## Known Limitations

- The command line has no option for an LLM client, and the rule-based translator gets no test methods from the scanner. Without a client, every test class becomes a placeholder that calls `pytest.skip`
- In Python, a client can be set with `orchestrator.translator = HybridTestTranslator(llm_client)`. It gets the Java code of each class
- The mock mappings name modules and classes that do not exist, for example in `mocks/brobot_mock_analyzer.py`
- A Java assertion or mock setup whose meaning is not certain stays as it is in the Python code, where it fails
- Complex Java generics may require manual review
- Some Brobot-specific patterns may not have direct Qontinui equivalents
- Integration tests with external dependencies need manual configuration

## Support

This is a one-time migration tool. For issues, please refer to:
- Qontinui documentation: https://qontinui.github.io
- GitHub issues: https://github.com/qontinui/qontinui-devtools/issues
