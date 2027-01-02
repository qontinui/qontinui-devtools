"""
Assertion converter for mapping JUnit assertions to pytest assertions.
"""

import builtins
import re
from collections.abc import Callable
from typing import Any

STRING_LITERAL = r'"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\''
_GENERIC = r"(?<=\w)<[\w\s,.?<>\[\]]*>(?=\s*[({\[.:])|(?<=\.)<[\w\s,.?<>\[\]]*>"
_TOKEN = re.compile(f"{STRING_LITERAL}|{_GENERIC}|.", re.DOTALL)
_CALL = re.compile(
    r"(?:(?:\w+\.)*(?:Assert|Assertions|MatcherAssert|Matchers|CoreMatchers)\.)?"
    r"(\w+)\s*\("
)
_NUMBER = r"[\d.][\d_.]*(?:[eE][+-]?\d+)?[dDfF]?"
_CONSTANT = (
    rf"(?:{STRING_LITERAL}|[-+]?{_NUMBER}[lL]?|true|false|null|True|False|None)"
)
# What binds weaker than, or as weak as, the comparison an operand is put into
_WEAK_OPERATOR = r"&&|\|\||[=!<>]=|[<>?]|->|\b(?:instanceof|and|or|not|in|is|if|lambda)\b"

# Java names that mean something else in the migrated test. An undefined name raises a
# NameError there; list.get(0), format(x) or self.run() raise another error. So does
# List.of(1), which JavaToPythonTranslator writes as list.of(1).
_PYTHON_NAMES = "|".join(
    [*(name for name in dir(builtins) if name.islower()), "self", "raised"]
)
_NAME_OF_PYTHON = re.compile(
    rf"(?<![\w.])(?:(?:{_PYTHON_NAMES})\s*\("
    rf"|(?i:{_PYTHON_NAMES})\s*(?:::|\.(?!\s*class\b)))|\bthis\s*::"
)
_COMMENT = r"//[^\n]*|/\*.*?\*/"

# JUnit method: number of arguments without a message, and the condition it checks
_CONDITIONS = {
    "assertTrue": (1, "{0}"),
    "assertFalse": (1, "not {0}"),
    "assertNull": (1, "{0} is None"),
    "assertNotNull": (1, "{0} is not None"),
    "assertEquals": (2, "{1} == {0}"),
    "assertNotEquals": (2, "{1} != {0}"),
    "assertSame": (2, "{1} is {0}"),
    "assertNotSame": (2, "{1} is not {0}"),
    "assertArrayEquals": (2, "list({1}) == list({0})"),
    "assertIterableEquals": (2, "list({1}) == list({0})"),
}
_ARITY = {
    **{name: arity for name, (arity, _) in _CONDITIONS.items()},
    "assertThat": 2,
    "assertThrows": 2,
    "assertDoesNotThrow": 1,
    "assertTimeout": 2,
    "assertTimeoutPreemptively": 2,
}
# A wrong guess about the order of these arguments passes, where others would fail
_NEGATED = {"assertNotEquals", "assertNotSame"}
_TAKES_DELTA = {"assertEquals", "assertNotEquals", "assertArrayEquals"}
_STANDARD_ASSERTIONS = {*_ARITY, "assertLinesMatch", "fail"}

# Hamcrest matcher: the condition on {0}, the actual value, and {1}, its argument
_MATCHERS = {
    "nullValue": "{0} is None",
    "notNullValue": "{0} is not None",
    "empty": "len({0}) == 0",
    "equalTo": "{0} == {1}",
    "containsString": "{1} in {0}",
    "startsWith": "{0}.startswith({1})",
    "endsWith": "{0}.endswith({1})",
    "greaterThan": "{0} > {1}",
    "lessThan": "{0} < {1}",
    "greaterThanOrEqualTo": "{0} >= {1}",
    "lessThanOrEqualTo": "{0} <= {1}",
}


def split_top_level(code: str, separator: str) -> tuple[list[str], str | None]:
    """
    Split code at the separators outside strings, brackets and type arguments.

    Stops at a bracket that closes more than was opened, and returns what follows
    it, or None if there is no such bracket.
    """
    parts = [""]
    rest = None
    depth = 0
    for match in _TOKEN.finditer(code):
        token = match.group()
        if token in {")", "]", "}"}:
            if depth == 0:
                rest = code[match.end() :].strip()
                break
            depth -= 1
        elif token in {"(", "[", "{"}:
            depth += 1
        if token == separator and depth == 0:
            parts.append("")
        else:
            parts[-1] += token

    return [part.strip() for part in parts if part.strip()], rest


def expect_error(exception: str, java_body: str, body: list[str]) -> list[str] | None:
    """
    Convert code that a Java test expects to throw an exception.

    Args:
        exception: Name of the exception class
        java_body: The Java code
        body: The same code in Python

    Returns:
        Lines of Python code, or None if they could pass where the Java test fails
    """
    lines = [f"    {line}" for line in body]
    if exception != "Exception":
        return [f"with pytest.raises({exception}):", *lines]
    code = re.sub(f"{STRING_LITERAL}|{_COMMENT}", "", java_body, flags=re.DOTALL)
    if _NAME_OF_PYTHON.search(code):
        return None
    # A block inside this one, or the code under test, may use the name
    name = "raised"
    while re.search(rf"\b{name}\b", "\n".join(body), re.IGNORECASE):
        name += "_"
    return [
        f"with pytest.raises(Exception) as {name}:",
        *lines,
        # In Java, a failed assertion is no Exception, and a test with an undefined name
        # does not compile
        f"assert not isinstance({name}.value, (AssertionError, NameError))",
    ]


class AssertionConverter:
    """
    Converts JUnit assertions to pytest assertions.

    An assertion whose meaning is not certain is returned unconverted: its JUnit name
    then fails the test, where a guess could pass.
    """

    def __init__(self) -> None:
        """Initialize the assertion converter."""
        self._statement_converters: dict[str, Callable[[list[str]], str | None]] = {
            "assertThrows": self._convert_assert_throws,
            "assertDoesNotThrow": self._convert_assert_does_not_throw,
            "assertTimeout": self._convert_assert_timeout,
            "assertTimeoutPreemptively": self._convert_assert_timeout,
        }

    def convert_assertion(self, assertion_line: str) -> str:
        """
        Convert the JUnit assertions of a line to pytest assertions.

        Args:
            assertion_line: Java assertion code line

        Returns:
            Python assertion code, or the line itself if any part of it is not an
            assertion that can be converted
        """
        code = assertion_line.strip().removesuffix(";")
        converted = [
            self._convert_call(statement)
            for statement in split_top_level(code, ";")[0]
        ]
        if None in converted:
            return code
        return "\n".join(line for line in converted if line)

    def convert_multiple_assertions(self, assertion_lines: list[str]) -> list[str]:
        """
        Convert multiple assertion lines.

        Args:
            assertion_lines: List of Java assertion lines

        Returns:
            List of Python assertion lines
        """
        return [self.convert_assertion(line) for line in assertion_lines]

    def _convert_call(self, code: str) -> str | None:
        """Convert one JUnit assertion call; None if that is not certain to be right."""
        if code.startswith("//"):
            return f"#{code[2:]}"

        call = self._parse_call(code)
        if call is None:
            return None

        name, arguments, rest = call
        if name == "assertThat" and len(arguments) == 1:
            return self._convert_assertj(arguments[0], rest)
        if rest:
            return None
        if name == "fail":
            return f"pytest.fail({''.join(arguments)})" if len(arguments) < 2 else None

        params, message = self._separate_message(name, arguments)
        if name in self._statement_converters:
            if len(params) != _ARITY[name]:
                return None
            return self._statement_converters[name](params)

        if name == "assertThat":
            condition = self._convert_assert_that(params)
        elif name in _CONDITIONS:
            condition = self._convert_condition(name, params)
        else:
            return None

        if condition is None:
            return None
        return f"assert {condition}, {message}" if message else f"assert {condition}"

    def _parse_call(self, code: str) -> tuple[str, list[str], str] | None:
        """Split a call into its name, its arguments and the code after it."""
        match = _CALL.match(code)
        if not match:
            return None

        arguments, rest = split_top_level(code[match.end() :], ",")
        if rest is None:
            return None
        return match.group(1), arguments, rest

    def _extract_assertion_params(
        self, assertion_line: str, method_name: str
    ) -> tuple[list[str], str | None]:
        """
        Extract parameters and optional message from assertion.

        Args:
            assertion_line: The assertion line
            method_name: The assertion method name

        Returns:
            Tuple of (parameters, optional_message)
        """
        call = self._parse_call(assertion_line.strip())
        if call is None or call[0] != method_name:
            return [], None
        return self._separate_message(method_name, call[1])

    def _separate_message(
        self, method_name: str, arguments: list[str]
    ) -> tuple[list[str], str | None]:
        """
        Separate the message from the other arguments.

        JUnit 4 takes the message first and JUnit 5 takes it last. An argument is the
        message only if there is one too many and only one end holds a string literal.
        For a negated comparison the other end must be a constant, so no message.
        """
        surplus = len(arguments) - _ARITY.get(method_name, len(arguments))
        if method_name in _TAKES_DELTA and surplus == 2:
            surplus = 1
        if surplus != 1:
            return arguments, None

        first, last = (
            self._is_string_literal(argument)
            for argument in (arguments[0], arguments[-1])
        )
        other_end = arguments[-1] if first else arguments[0]
        if method_name in _NEGATED and not re.fullmatch(_CONSTANT, other_end):
            return arguments, None
        if first and not last:
            return arguments[1:], arguments[0]
        if last and not first:
            return arguments[:-1], arguments[-1]
        return arguments, None

    def _split_parameters(self, params_str: str) -> list[str]:
        """Split parameter string handling nested structures."""
        return split_top_level(params_str, ",")[0]

    def _is_string_literal(self, param: str) -> bool:
        """Check if parameter is a string literal, or several joined by +."""
        literal = f"(?:{STRING_LITERAL})"
        return bool(re.fullmatch(rf"{literal}(?:\s*\+\s*{literal})*", param.strip()))

    def _operand(self, expression: str) -> str:
        """Parenthesize an expression that would not survive next to an operator."""
        outer = re.sub(f"{STRING_LITERAL}|{_GENERIC}", "", expression)
        replaced = 1
        while replaced:
            outer, replaced = re.subn(r"[(\[{][^()\[\]{}]*[)\]}]", "", outer)
        return f"({expression})" if re.search(_WEAK_OPERATOR, outer) else expression

    def _convert_condition(self, method_name: str, params: list[str]) -> str | None:
        """Convert the arguments of an assertion to the condition it checks."""
        arity, template = _CONDITIONS[method_name]
        if method_name == "assertTrue" and len(params) == arity:
            return params[0]

        operands = [self._operand(param) for param in params]
        if len(operands) == arity:
            return template.format(*operands)

        # The third argument is a tolerance only if it is a number
        if (
            method_name in _TAKES_DELTA
            and len(params) == arity + 1
            and re.fullmatch(_NUMBER, params[2])
            and (method_name not in _NEGATED or re.fullmatch(_NUMBER, params[0]))
        ):
            expected, actual = operands[:2]
            if method_name == "assertArrayEquals":
                expected, actual = f"list({expected})", f"list({actual})"
            operator = "!=" if method_name == "assertNotEquals" else "=="
            delta = params[2].rstrip("dDfF")
            return f"{actual} {operator} pytest.approx({expected}, abs={delta})"

        return None

    def _convert_assertj(self, actual: str, chain: str) -> str | None:
        """Convert the AssertJ form assertThat(actual).isEqualTo(expected)."""
        call = self._parse_call(chain.removeprefix("."))
        if call is None or call[0] != "isEqualTo" or len(call[1]) != 1 or call[2]:
            return None
        return f"assert {self._operand(actual)} == {self._operand(call[1][0])}"

    def _convert_assert_that(self, params: list[str]) -> str | None:
        """Convert the arguments of a Hamcrest assertThat to the condition it checks."""
        if len(params) != 2 or self._parse_call(params[1]) is None:
            return None
        return self._convert_hamcrest_matcher(self._operand(params[0]), params[1])

    def _convert_hamcrest_matcher(
        self, actual: str, matcher: str, negated: bool = False
    ) -> str | None:
        """Convert a Hamcrest matcher, or a value that stands for equalTo(value)."""
        call = self._parse_call(matcher)
        if call is None:
            # A variable may hold a matcher, which is never equal to the value
            if negated and not re.fullmatch(_CONSTANT, matcher):
                return None
            return f"{actual} == {self._operand(matcher)}"

        name, arguments, rest = call
        # A call such as makeUser() may return a value or a matcher
        if rest or len(arguments) > 1:
            return None
        if name in _MATCHERS:
            template = _MATCHERS[name]
            if ("{1}" in template) != bool(arguments):
                return None
            return template.format(actual, *map(self._operand, arguments))
        if not arguments:
            return None

        argument = arguments[0]
        if name == "is" and not argument.endswith(".class"):
            return self._convert_hamcrest_matcher(actual, argument, negated)
        if name == "not":
            condition = self._convert_hamcrest_matcher(actual, argument, True)
            return f"not ({condition})" if condition else None
        if name == "hasSize":
            return self._convert_hamcrest_matcher(f"len({actual})", argument, negated)
        if name == "instanceOf" and argument.endswith(".class"):
            return f"isinstance({actual}, {argument.removesuffix('.class')})"

        return None

    def _convert_assert_throws(self, params: list[str]) -> str | None:
        """Convert assertThrows to pytest.raises."""
        body = self._extract_lambda_body(params[1])
        if body is None:
            return None
        lines = expect_error(
            params[0].removesuffix(".class"), params[1], body.split("\n")
        )
        return None if lines is None else "\n".join(lines)

    def _convert_assert_does_not_throw(self, params: list[str]) -> str | None:
        """Convert assertDoesNotThrow to the code it runs."""
        return self._extract_lambda_body(params[0])

    def _convert_assert_timeout(self, params: list[str]) -> str | None:
        """Convert assertTimeout to the code it runs, below the limit as a comment."""
        body = self._extract_lambda_body(params[1])
        return None if body is None else f"# @pytest.mark.timeout({params[0]})\n{body}"

    def _extract_lambda_body(self, executable: str) -> str | None:
        """Convert the lambda or method reference JUnit runs to the code it runs."""
        # A reference alone would run nothing: JUnit calls it
        if re.fullmatch(r"\w+(?:\.\w+)*", executable):
            return f"{executable}()"

        reference = re.fullmatch(r"(\w+(?:\.\w+)*)::(\w+)", executable)
        if reference:
            owner, method = reference.groups()
            owner = re.sub(r"^this\b", "self", owner)
            return f"{owner}()" if method == "new" else f"{owner}.{method}()"

        function = re.fullmatch(
            r"(?:\([^()]*\)|\w+)\s*->\s*(.+)", executable, re.DOTALL
        )
        if not function:
            return None

        statements = [function.group(1)]
        if statements[0].startswith("{"):
            statements, rest = split_top_level(statements[0][1:], ";")
            if rest != "":
                return None

        lines: list[str] = []
        for statement in statements:
            # A return would end the test, not the lambda
            statement = re.sub(r"^return\s+", "", statement)
            converted = self._convert_call(statement)
            if converted is None and self._is_standard_assertion(statement):
                return None
            lines.append(converted or statement)
        return "\n".join(lines) or "pass"

    def _is_standard_assertion(self, code: str) -> bool:
        """Check if code starts with a call of a JUnit assertion."""
        match = _CALL.match(code)
        return bool(match and match.group(1) in _STANDARD_ASSERTIONS)

    def extract_custom_assertion_methods(self, test_code: str) -> list[str]:
        """
        Extract custom assertion method names from test code.

        Args:
            test_code: Complete test class code

        Returns:
            List of custom assertion method names
        """
        custom_assertions: list[Any] = []

        # Look for methods that start with 'assert' but aren't standard JUnit
        method_pattern = (
            r"(?:private|protected|public)?\s*(?:static)?\s*void\s+(assert\w+)\s*\("
        )
        matches = re.findall(method_pattern, test_code)

        for method_name in matches:
            if method_name not in _STANDARD_ASSERTIONS:
                custom_assertions.append(method_name)

        return custom_assertions

    def convert_custom_assertion(self, assertion_line: str, method_name: str) -> str:
        """
        Convert a custom assertion method call.

        Args:
            assertion_line: The assertion line containing the custom method
            method_name: The custom assertion method name

        Returns:
            Converted Python assertion or method call
        """
        # For custom assertions, we typically convert them to regular method calls
        # The actual assertion logic would be in the method implementation

        # Extract parameters
        params, _ = self._extract_assertion_params(assertion_line, method_name)

        # Convert method name to snake_case
        python_method_name = self._camel_to_snake(method_name)

        if params:
            params_str = ", ".join(params)
            return f"self.{python_method_name}({params_str})"
        else:
            return f"self.{python_method_name}()"

    def _camel_to_snake(self, name: str) -> str:
        """Convert camelCase to snake_case."""
        s1 = re.sub("(.)([A-Z][a-z]+)", r"\1_\2", name)
        return re.sub("([a-z0-9])([A-Z])", r"\1_\2", s1).lower()
