"""The integration tests once tested classes of their own, named like the product's."""

import ast
from pathlib import Path

import pytest
import qontinui_devtools

pytestmark = pytest.mark.integration


def _classes(directory: Path) -> set[str]:
    """Get the names of the classes that the Python files of a directory define."""
    return {
        node.name
        for path in directory.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ClassDef)
    }


def test_no_class_has_the_name_of_a_product_class() -> None:
    product = _classes(Path(qontinui_devtools.__file__).parent)
    tests = _classes(Path(__file__).parent)
    assert {"EventTracer", "ActionProfiler", "MemoryProfiler"} <= product
    assert {"TestCLIEndToEnd", "TestConcurrentToolAccess"} <= tests
    assert tests & product == set()
