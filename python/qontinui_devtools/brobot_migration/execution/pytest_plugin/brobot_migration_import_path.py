"""
Pytest with the directories of the tests on the import path.

PytestRunner runs this file instead of pytest, and loads it as a plugin too. It stands
alone in its directory and imports nothing of this package, which the Python that runs
the tests may not have.
"""

import importlib
import os
import sys

import pytest


@pytest.hookimpl
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    """Put the directories before everything else, now that the plugins are loaded."""
    directories = _directories()
    others = []
    for entry in sys.path:
        if os.path.realpath(entry) not in directories:
            others.append(entry)
    sys.path[:] = directories + others

    # pytest names io/github/test_a.py io.github.test_a. It would replace the module io,
    # unless that looks like a package.
    for path in early_config.rootpath.iterdir():
        if path.name in sys.stdlib_module_names and path.is_dir():
            if path.name in sys.modules or not (path / "__init__.py").exists():
                module = importlib.import_module(path.name)
                if not hasattr(module, "__path__"):
                    module.__path__ = []


def _directories() -> list[str]:
    return os.environ["BROBOT_MIGRATION_IMPORT_PATH"].split(os.pathsep)


# Coverage is measuring already, and takes a name in angle brackets for no file
for _function in (pytest_load_initial_conftests, _directories):
    _function.__code__ = _function.__code__.replace(
        co_filename="<brobot_migration_import_path>"
    )

if __name__ == "__main__":
    # At the end, a plugin of the project is found, and a coverage.py of the project does
    # not take the place of the module that pytest needs
    sys.path += [os.path.dirname(os.path.realpath(__file__)), *_directories()]
    sys.exit(pytest.main())
