"""
Every module must import through the package, without changes to sys.path.
"""

import importlib
import pkgutil

import pytest

import qontinui_devtools.brobot_migration as package

MODULES = [
    module.name
    for module in pkgutil.walk_packages(package.__path__, f"{package.__name__}.")
    if f"{package.__name__}.tests" not in module.name
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name: str) -> None:
    importlib.import_module(name)
