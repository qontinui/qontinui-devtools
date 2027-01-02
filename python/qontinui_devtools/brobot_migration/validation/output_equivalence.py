"""
Equivalence of the texts that a Java test and a Python test print.
"""

import re
from decimal import Decimal, InvalidOperation
from typing import Any

_NUMBER = r"(?:\d+(?:\.\d+)?|(?<![\w.])\.\d+)(?:[eE][+-]?\d+(?!\w))?"
# Every other character that is not white space counts. ! and ? are an operator or a part
# of an address unless they end a word.
_IGNORED = r"[\s.,;:\"'`“”‘’…]|[!?]+(?![\w=])"
# Zero with a sign is zero. A minus after an operand is an operator.
_ZERO_SIGN = r"(?<![^\s\"'(\[{=:,])-(?=0\.0+(?!\w|\.\d))"
# An address, a date or a version, where 1.10 is not 1.1
_DOTTED = r"\w*(?<=\d)(?:\.\d+){2,}"
_TOKEN = re.compile(
    rf"(?P<dotted>{_DOTTED})|(?P<number>{_NUMBER})|{_IGNORED}|{_ZERO_SIGN}|(?P<text>\w+|.)",
    re.DOTALL,
)
_PYTHON_LITERALS = {
    "True": "true",
    "False": "false",
    "None": "null",
    "nan": "NaN",
    "inf": "Infinity",
}


def same_words_and_numbers(java_output: str, python_output: str) -> bool:
    """
    Check if two outputs have the same words, numbers and operators in the same order.

    Punctuation, quotes and white space make no difference, nor does the spelling of
    a number (1, 1.0, 1e0) or of a literal (true and True, null and None, NaN and nan).
    Digits with two or more dots between them are a word.
    """
    return _tokens(java_output) == _tokens(python_output)


def same_values(java_value: Any, python_value: Any) -> bool:
    """Check if two parsed values are equal; to Python alone, 1 and True are too."""
    return bool(_typed(java_value) == _typed(python_value))


def _typed(value: Any) -> Any:
    """Replace what Python compares in another way than the value's text."""
    if isinstance(value, dict):
        return {_typed(key): _typed(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return (type(value), type(value)(_typed(item) for item in value))
    if isinstance(value, bool) or value != value:  # NaN
        return (type(value), str(value))
    return value


def _tokens(output: str) -> list[str | Decimal]:
    """Get what counts of an output."""
    tokens: list[str | Decimal] = []
    for match in _TOKEN.finditer(output):
        if match["number"]:
            try:
                tokens.append(Decimal(match["number"]))
            except InvalidOperation:  # The exponent is too large, as in a hash
                tokens.append(match["number"])
        elif match["dotted"]:
            tokens.append(match["dotted"])
        elif match["text"]:
            tokens.append(_PYTHON_LITERALS.get(match["text"], match["text"]))
    return tokens
