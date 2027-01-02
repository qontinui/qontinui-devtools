"""
Placeholders for Java tests that are not translated.
"""

import textwrap
from collections.abc import Iterable

from .models import TestFile, TestMethod
from .python_names import python_test_name
from .unique_names import unique_names


def skipped_tests(test_file: TestFile, used_names: Iterable[str] = ()) -> str:
    """
    Generate a skipped test method for each Java test, indented for a class body.

    Args:
        test_file: The Java test file
        used_names: Names that the class already has

    Returns:
        Python code of at least one method
    """
    # A file without any test would not show up as skipped
    test_methods = test_file.test_methods or [TestMethod(name="notTranslated")]
    used_names = list(used_names)
    method_names = unique_names(
        [*used_names, *(python_test_name(method.name) for method in test_methods)]
    )[len(used_names) :]

    content = ""
    for test_method, method_name in zip(test_methods, method_names, strict=True):
        java_body = test_method.body or "No body available"
        if len(java_body) > 200:
            java_body = java_body[:200] + "..."
        commented_body = textwrap.indent(
            textwrap.dedent(java_body).strip(), "        # ", lambda _: True
        )
        content += f'''
    def {method_name}(self):
        """TODO: Implement test for {test_method.name}."""
        # Original Java method: {test_method.name}
        # TODO: Translate the following Java code:
{commented_body}
        pytest.skip("Not translated from {test_file.path.name} - manual review required")

'''
    return content
