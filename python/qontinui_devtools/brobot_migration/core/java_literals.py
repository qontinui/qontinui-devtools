"""
Conversion of Java literals to Python.
"""

import re

_LITERALS = {"true": "True", "false": "False", "null": "None"}


def convert_java_literals(code: str) -> str:
    """Convert true, false and null, except inside string literals."""
    return re.sub(
        r'"(?:\\.|[^"\\])*"|\b(?:true|false|null)\b',
        lambda match: _LITERALS.get(match.group(), match.group()),
        code,
    )
