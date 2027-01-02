"""
Python names of Java test classes and methods.
"""

import re


def camel_to_snake(name: str) -> str:
    """Convert camelCase to snake_case."""
    name = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def python_class_name(java_class_name: str) -> str:
    """Convert a Java class name to one that pytest collects."""
    return f"Test{java_class_name.removesuffix('Test')}"


def python_test_name(java_method_name: str) -> str:
    """Convert a Java method name to one that pytest collects."""
    # JUnit 3 style "testCreateUser"; python_functions = "test_*" would miss it
    prefix = re.match(r"test(?![a-z])_*", java_method_name)
    if prefix:
        return f"test_{camel_to_snake(java_method_name[prefix.end() :])}"

    return f"test_{re.sub(r'(?<=.)Test$', '_test', java_method_name)}"
