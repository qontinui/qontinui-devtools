"""
Assertion fix suggestion strategies for JUnit to pytest migration.
"""

import ast
import re
from pathlib import Path
from typing import Any

from ...core.models import TestFile
from ...translation.assertion_converter import AssertionConverter
from ..fix_models import FixComplexity, FixSuggestion, FixType


class AssertionSuggestionStrategy:
    """Strategy for generating assertion-related fix suggestions."""

    def __init__(self) -> None:
        """Initialize the assertion suggestion strategy."""
        self._assertion_mappings = self._initialize_assertion_mappings()
        self._converter = AssertionConverter()

    def _initialize_assertion_mappings(self) -> dict[str, str]:
        """Initialize JUnit to pytest assertion mappings."""
        return {
            "assertEquals": "assert {1} == {0}",
            "assertTrue": "assert {0}",
            "assertFalse": "assert not {0}",
            "assertNull": "assert {0} is None",
            "assertNotNull": "assert {0} is not None",
            "assertThrows": "with pytest.raises({0}):",
            "assertThat": "assert {0}",  # Simplified mapping
        }

    def generate_junit_assertion_fix(
        self,
        error_message: str,
        stack_trace: str,
        test_file: TestFile | None,
        python_file_path: Path | None,
    ) -> list[FixSuggestion]:
        """Generate fixes for JUnit assertion errors."""
        suggestions: list[Any] = []

        # Find JUnit assertion methods
        assertion_pattern = r"(assertEquals|assertTrue|assertFalse|assertNull|assertNotNull|assertThrows)\s*\("
        assertion_matches = re.findall(
            assertion_pattern, error_message + stack_trace, re.IGNORECASE
        )

        for assertion_method in dict.fromkeys(assertion_matches):
            assertion_template = self._assertion_mappings.get(assertion_method, "")

            if assertion_template:
                suggestions.append(
                    FixSuggestion(
                        fix_type=FixType.ASSERTION_FIX,
                        complexity=FixComplexity.SIMPLE,
                        description=f"Convert {assertion_method} to pytest assertion",
                        original_code=f"{assertion_method}(expected, actual)",
                        suggested_code=assertion_template.format("expected", "actual"),
                        confidence=0.8,
                        file_path=python_file_path,
                        additional_context={"assertion_method": assertion_method},
                    )
                )

        return suggestions

    def apply_assertion_fix(self, fix: FixSuggestion, content: str) -> str:
        """Apply assertion-related fixes."""
        # Each call keeps its own arguments; the suggestion's are only an example
        assertion_method = fix.additional_context.get("assertion_method", "")
        if assertion_method:
            return self._convert_calls(assertion_method, content)

        return content.replace(fix.original_code, fix.suggested_code)

    def _convert_calls(self, assertion_method: str, content: str) -> str:
        """Convert each statement that is a call of the JUnit method."""
        calls = [
            node
            for node in ast.walk(ast.parse(content))
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == assertion_method
        ]
        # ast counts the columns in UTF-8 bytes
        lines = content.encode().split(b"\n")

        for call in sorted(
            calls, key=lambda node: (node.lineno, node.col_offset), reverse=True
        ):
            first, last = call.lineno - 1, (call.end_lineno or call.lineno) - 1
            before, after = lines[first][: call.col_offset], lines[last][call.end_col_offset :]
            if first == last:
                source = lines[first][call.col_offset : call.end_col_offset].decode()
            else:
                source = ast.unparse(call)

            converted = self._converter.convert_assertion(source)
            if converted == source:
                continue
            if "\n" in converted:
                # A with statement cannot share its line with other statements
                if before.strip() or after.strip().strip(b";"):
                    continue
                converted = converted.replace("\n", f"\n{before.decode()}")
            lines[first : last + 1] = [before + converted.encode() + after]

        return b"\n".join(lines).decode()
