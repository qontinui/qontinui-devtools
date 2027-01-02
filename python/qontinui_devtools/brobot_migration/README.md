# Brobot Migration Tool

## Overview

This module provides a comprehensive suite of tools for migrating Java unit and integration tests from the Brobot library to equivalent Python tests in the Qontinui project.

**`migrate` needs an LLM to translate anything.** Without [`--llm-command`](#translation-with-an-llm) it writes nothing, lists each Java file as not migrated and exits with 1.

## Migration from qontinui Core Library

**Status:** Migrated from `qontinui.test_migration` to `qontinui_devtools.brobot_migration` (Phase 2: Core Library Cleanup)

This migration tool was originally part of the qontinui core library but has been moved to qontinui-devtools since it's a one-time migration utility for users transitioning from Brobot, not core automation functionality.

## Features

- **Test Discovery**: Scan Java test files and classify them by type
- **Code Translation**: Convert Java test code to Python using hybrid LLM + rule-based approach
- **Mock Generation**: Automatically generate Qontinui mocks for Brobot APIs
- **Validation**: Run the migrated Python tests and name each failure. The Java tests are not run: the Java side of the behavior comparator is a fixed result
- **Coverage Analysis**: Track migration progress and test coverage
- **Reporting**: Generate detailed migration reports

## Usage

### Command Line Interface

```bash
# Discover tests
python -m qontinui_devtools.brobot_migration.cli discover /path/to/brobot/tests

# Preview the target files without writing them
python -m qontinui_devtools.brobot_migration.cli migrate /path/to/brobot/tests /path/to/qontinui/tests --dry-run

# Translate the tests with an LLM
python -m qontinui_devtools.brobot_migration.cli migrate /path/to/brobot/tests /path/to/qontinui/tests --llm-command 'my-llm --ask {prompt}'

# Run previously migrated tests and save the results
python -m qontinui_devtools.brobot_migration.cli validate /path/to/qontinui/tests --report-file results.json

# Generate report with these results
python -m qontinui_devtools.brobot_migration.cli report /path/to/qontinui/tests --results results.json --output migration-report.html

# Create and check a configuration file
python -m qontinui_devtools.brobot_migration.cli config --create --output migration_config.json
python -m qontinui_devtools.brobot_migration.cli config --validate --input migration_config.json
```

The command line overrides the configuration file: the source directory of `discover` and `migrate` replaces `source_directories`, the target directory of `migrate` replaces `target_directory`, and `--preserve-structure` and `--no-preserve-structure` replace `preserve_structure`.

`-h` after a command lists its options. `-v`, `-vv` and `-vvv`, before the command, raise the log level; `-vvv` also prints the traceback of a command that fails.

`discover` and `migrate` read the files that match `java_test_patterns` and not `exclude_patterns` in the configuration. A file that is not UTF-8 gives a warning and exit code 1.

`migrate` never overwrites a file: if the target exists, it reports the Java file as not migrated. It exits with 1 if it finds no Java test or if a file is not translated. `validate` exits with 1 if a test fails or none passes.

`report` describes the test files: their number, size and pytest patterns. It does not run them. `--results` adds the counts and each failed test from a file that `validate` saved with `--report-file`. If it cannot read that file, it exits with 1 and writes no report. `--template` takes an HTML file in which `{{REPORT_DATA}}` and `{{GENERATED_AT}}` are replaced; the data is escaped for HTML.

### Translation with an LLM

`migrate --llm-command TEMPLATE` runs your own command once for each Java file and writes the Python code that it prints. Replace `my-llm --ask` in the example with the command line of any LLM:

- **The Java source is sent to this command.** `{prompt}` becomes one argument, which holds the instructions and the whole Java file. `--dry-run` lists the files and sends nothing. A file whose target exists is not sent.
- **The API key belongs in the environment of the command**, not in the template. The tool neither reads nor stores a key.
- **Size limit:** the system limits how long an argument can be, and a file above the limit is not translated. On Linux the prompt can have 128 KiB, of which the instructions take about 3. On Windows the whole command can have 32,767 characters.
- The command runs without a shell in an empty temporary directory, so write the paths in its arguments as absolute paths. It has 10 minutes for each file, must not read its standard input, and must print text in the encoding of the system. On Windows, name a program, not a batch file.
- The template is read only from the command line, not from the configuration file.

`migrate` does not run the translated tests, because unreviewed code could use the real mouse and keyboard, so its `--report-file` has no test counts. Review the files, then run `validate`.

If a file is not translated, `migrate` shows the reason, writes no test for it and exits with 1. A rejected answer of the LLM is kept whole in a new file that ends in `.rejected`, which pytest ignores. Run `migrate` again to retry: it then lists the files that were already translated as not migrated, because they exist.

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
orchestrator.migrate_test_suite(source, target)
print(orchestrator.get_migration_progress())
```

`TestMigrationOrchestrator(config, llm_client)` translates with any object that has a method `complete(prompt)`, such as `CommandLLMClient(template)` from `execution/command_llm_client.py`. Without a client, `migrate_test_suite` only translates what the rule-based translator can, and then runs all tests in the target directory.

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
├── execution/                # Translation for `migrate`, and the test run
│   ├── hybrid_test_translator.py
│   ├── llm_test_translator.py
│   ├── command_llm_client.py
│   └── pytest_runner.py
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
  "diagnostic_level": "detailed",
  "java_test_patterns": ["*Test.java", "*Tests.java", "Test*.java"],
  "exclude_patterns": ["*/target/*", "*/build/*", "*/.git/*", "*/node_modules/*"]
}
```

## Dependencies

- qontinui (core library)
- pytest (for running migrated tests)

## Known Limitations

- The rule-based translator gets no test methods from the scanner. Without an LLM, no file is translated
- A Java assertion or mock setup whose meaning is not certain stays as it is in the Python code, where it fails
- Complex Java generics may require manual review
- Some Brobot-specific patterns may not have direct Qontinui equivalents
- Integration tests with external dependencies need manual configuration

## Support

This is a one-time migration tool. For issues, please refer to:
- Qontinui documentation: https://qontinui.github.io
- GitHub issues: https://github.com/qontinui/qontinui-devtools/issues
