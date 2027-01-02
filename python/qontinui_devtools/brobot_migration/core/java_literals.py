"""
Conversion of Java literals and comments to Python.
"""

import re
from collections.abc import Callable

_LITERALS = {"true": "True", "false": "False", "null": "None"}
_TOKEN = re.compile(
    r'"""(?:\\[\s\S]|[^\\])*?"""|//(?P<comment>[^\n]*)|#[^\n]*|/\*[\s\S]*?\*/'
    r'|"(?:\\.|[^"\\])*"'
    r"|'(?:\\(?:u+[\da-fA-F]{4}|[0-7]{1,3}|.)|[^'\\\n])'"
    r"|(?<=\w)(?P<class>\s*\.\s*class)\b"
    r"|(?<![\w.])(?:(?P<prefixed>0[xX][\da-fA-F_]+|0[bB][01_]+)[lL]?"
    r"|(?P<number>(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d+)?)"
    r"(?P<suffix>[lLfFdD]?))(?!\w)"
    r"|\b(?P<name>[a-z]\w*)\b"
)


def convert_java_literals(
    code: str, convert_name: Callable[[str], str] = lambda name: name
) -> str:
    """
    Convert true, false, null, numbers and class literals, but not in strings and comments.

    Args:
        code: Java code, or Python code with Java literals in it
        convert_name: Converts each other name that starts with a lowercase letter

    Returns:
        The converted code
    """

    def convert(match: re.Match[str]) -> str:
        if match["class"]:
            return ""
        if match["prefixed"]:
            return match["prefixed"]
        if match["number"]:
            return _convert_number(match["number"], match["suffix"])
        if match["name"]:
            return _LITERALS.get(match["name"]) or convert_name(match["name"])
        return match.group()

    return _TOKEN.sub(convert, code)


def convert_comments(code: str, start: str = "#") -> str:
    """Replace the // of each comment, but not one in a string."""
    return _TOKEN.sub(
        lambda match: (
            match.group()
            if match["comment"] is None
            else f"{start}{match['comment']}"
        ),
        code,
    )


def split_comments(java_body: str) -> list[tuple[str, str]]:
    """Split a method body into lines: the code, and the // comment after it with #."""
    lines = convert_comments(java_body, "\0#").split("\n")
    return [
        (code.strip(), comment.rstrip())
        for code, _, comment in (line.partition("\0") for line in lines)
    ]


def append_comment(python_code: str, comment: str) -> list[str]:
    """Split converted code into lines, with the comment after the first."""
    first, *rest = python_code.split("\n")
    return [f"{first}  {comment}" if comment else first, *rest]


def _convert_number(number: str, suffix: str) -> str:
    """Convert a decimal or octal number without its type suffix."""
    if not number.replace("_", "").isdigit():
        return number
    if suffix and suffix in "fFdD":
        return f"{number}.0"
    # 017 is octal in Java and a syntax error in Python
    return re.sub(r"^0(?=[\d_])", "0o", number)
