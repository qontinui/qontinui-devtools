"""Tests that the Python source held in the strings of tests and examples is valid.

Analyzers skip a file they cannot parse, so a test whose snippet is damaged can pass
without testing anything. Tools that rewrite code also reach into strings.
"""

import ast
import re
import sys
import textwrap
import typing
from collections.abc import Iterator
from pathlib import Path

import pytest

TESTS = Path(__file__).parent
REPOSITORY = TESTS.parent.parent

# A string is taken for Python if one of its lines begins like a definition or an
# import, or, in a string of several lines, like any common statement.
DEFINITION = re.compile(
    r"^\s*(?:(?:async\s+)?def\s+\w+.*\(|class\s+\w+.*[:(]"
    r"|import\s+\w|from\s+[\w.]+\s+import\b)",
    re.MULTILINE,
)
STATEMENT = re.compile(
    r"^\s*(?:@\w|(?:return|raise|del|await|assert)\b"
    r"|(?:if|elif|for|while|with|async\s+with|async\s+for|except)\b.*:"
    r"|(?:try|else|finally)\s*:|[\w.]+(?:\[.*\])?\s*[-+]?=[^=]|[\w.]+\(.*\)\s*$)",
    re.MULTILINE,
)

# Names that stand for a module wherever a snippet uses them as one
MODULES = sys.stdlib_module_names | {"Crypto", "ET", "requests", "yaml"}

# Their snippets are parts of scripts that the tests run, which shows most missing imports
RUN_BY_THE_TEST = {"test_runtime_commands.py"}

# (file, text with f-string fields as "_") -> why the snippet is faulty
FAULTY_ON_PURPOSE = {
    (
        "concurrency/test_race_detector_locks.py",
        "_\ndef update(key):\n_\n",
    ): "a template: the module and the function's body are inserted",
    (
        "concurrency/test_race_detector_locks.py",
        "def f(self, key)) -> None:\n    pass\n",
    ): "the race detector must list a file with a syntax error",
    (
        "concurrency/test_race_detector_locks.py",
        "\n        mutex = threading.Lock()\n        def write():\n"
        "            with mutex:\n                _data[key] = 1\n"
        "        return write\n    ",
    ): "a part: the module it is inserted into imports threading",
    (
        "concurrency/test_race_detector_locks.py",
        "\n        with threading.Lock():\n            _data[key] = 1\n    ",
    ): "a part: the module it is inserted into imports threading",
    (
        "concurrency/test_race_detector_locks.py",
        "\n        lock = threading.Lock()\n        with lock:\n"
        "            _data[key] = 1\n    ",
    ): "a part: the module it is inserted into imports threading",
    (
        "concurrency/test_race_detector_locks.py",
        "\nclass Stranger:\n    def __init__(self):\n"
        "        self._lock = threading.Lock()\n\n    def write(self, key):\n"
        "        with self._lock:\n            _data[key] = 3\n",
    ): "a part: the module it is added to imports threading",
    (
        "documentation/test_doc_generator.py",
        "def foo(",
    ): "the documentation generator must survive a syntax error",
    (
        "import_analysis/test_circular_detector.py",
        "def broken(\n",
    ): "the circular import detector must survive a syntax error",
    (
        "regression/test_regression_detector.py",
        "def bad_syntax( invalid python",
    ): "the API snapshot must name a file with a syntax error",
    (
        "reporting/test_aggregator.py",
        "def broken(:\n",
    ): "the report must say that a file was not analyzed",
    (
        "security/test_security_analyzer.py",
        "\ndef broken_function(\n    # Missing closing parenthesis\n"
        '    print("This won\'t parse")\n',
    ): "the security analyzer must survive a syntax error",
    (
        "test_dead_code_detector.py",
        "\ndef broken function():\n    this is not valid python\n",
    ): "the dead code detector must survive a syntax error",
    (
        "test_devtools_cli.py",
        "def f(:\n",
    ): "the concurrency check must name a file with a syntax error",
    (
        "test_pre_commit_race_hook.py",
        "def f(:\n",
    ): "the hook must fail on a file with a syntax error",
    (
        "type_analysis/test_type_analyzer.py",
        "\ndef broken(\n    # Missing closing paren\n",
    ): "the type analyzer must survive a syntax error",
}


def find_snippets(source: str) -> Iterator[tuple[int, str]]:
    """Yield the line and the text of each string that looks like Python source."""
    tree = ast.parse(source)
    skipped: set[int] = set()  # Docstrings, and the parts of f-strings
    for node in ast.walk(tree):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            if ast.get_docstring(node, clean=False) is not None:
                skipped.add(id(typing.cast(ast.Expr, node.body[0]).value))
        elif isinstance(node, ast.JoinedStr):
            skipped.update(id(part) for part in node.values)

    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        if isinstance(node, ast.JoinedStr):
            text = "".join(
                str(part.value) if isinstance(part, ast.Constant) else "_"
                for part in node.values
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        else:
            continue
        if DEFINITION.search(text) or ("\n" in text and STATEMENT.search(text)):
            yield node.lineno, text


def find_fault(snippet: str, check_imports: bool = True) -> str | None:
    """Return what is wrong with a snippet, or None.

    That is a syntax error, a stray comma after an assigned value, or a name from
    typing or a well-known module that the snippet uses without importing it.
    """
    source = textwrap.dedent(snippet)
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return f"syntax error: {error.msg}"

    used: set[str] = set()
    bound: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(
            node.value, ast.Tuple
        ):
            value = ast.get_source_segment(source, node.value) or ""
            if len(node.value.elts) == 1 and value.endswith(","):  # No parentheses
                return f"stray comma: {ast.get_source_segment(source, node)}"
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            modules.add(node.value.id)

        if isinstance(node, ast.Name):
            (used if isinstance(node.ctx, ast.Load) else bound).add(node.id)
        elif isinstance(node, ast.alias):
            bound.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
    known = set(typing.__all__) | (modules & MODULES)
    unbound = (used & known) - bound if check_imports else set()
    return f"not imported: {', '.join(sorted(unbound))}" if unbound else None


def test_embedded_snippets_are_valid() -> None:
    """Test every snippet in this directory except those faulty on purpose."""
    checked = 0
    faults: list[str] = []
    broken: set[tuple[str, str]] = set()
    for path in sorted(TESTS.rglob("*.py")):
        if path == Path(__file__):  # Its strings are faulty samples
            continue
        name = path.relative_to(TESTS).as_posix()
        for line, text in find_snippets(path.read_text(encoding="utf-8")):
            checked += 1
            fault = find_fault(text, check_imports=name not in RUN_BY_THE_TEST)
            if fault and (name, text) in FAULTY_ON_PURPOSE:
                broken.add((name, text))
            elif fault:
                faults.append(f"{name}:{line}: {fault}")

    assert faults == []
    assert FAULTY_ON_PURPOSE.keys() - broken == set(), "listed but not found or valid"
    # Far below the real number: a check that finds no snippets must not pass
    assert checked > 200


@pytest.mark.parametrize(
    ("folder", "least", "allowed"),
    [
        # A line that is printed
        ("examples", 8, "syntax error: expected an indented block after function"),
        ("python/examples", 2, None),
        # These also hold Java, and templates of parts of a file
        ("python/qontinui_devtools/brobot_migration/tests", 100, "syntax error"),
        ("python/qontinui_devtools/brobot_migration/translation", 50, "syntax error"),
    ],
)
def test_snippets_outside_of_this_directory(
    folder: str, least: int, allowed: str | None
) -> None:
    """Test that snippets of examples and of brobot_migration import what they use."""
    checked = 0
    faults: list[str] = []
    for path in sorted((REPOSITORY / folder).rglob("*.py")):
        for line, text in find_snippets(path.read_text(encoding="utf-8")):
            checked += 1
            fault = find_fault(text)
            if fault and not (allowed and fault.startswith(allowed)):
                faults.append(f"{path.relative_to(REPOSITORY)}:{line}: {fault}")

    assert faults == []
    assert checked >= least


@pytest.mark.parametrize(
    ("snippet", "fault"),
    [
        ("class C:\n    def get(self, key)) -> Any:\n        pass\n", "unmatched ')'"),
        ("def add(x, y) -> Any:\n    return x + y\n", "not imported: Any"),
        ("items: List[Dict] = []\nprint(items)\n", "not imported: Dict, List"),
        ("from typing import Any\n\ndef add(x) -> Any:\n    return x\n", None),
        ("import typing\n\ndef add(x) -> typing.Any:\n    return x\n", None),
        ("class Any:\n    pass\n\nvalue: Any = None\n", None),
        ("class C:\n    _data={},\n", "stray comma: _data={},"),
        ("class C:\n    def f(self):\n        self.x: dict = {},\n", "stray comma"),
        ("x = ({},)\ny = 1, 2\n(z,) = x\n", None),
        (
            "def f():\n    threading.Thread(target=f).start()\n",
            "not imported: threading",
        ),
        ("def f(s):\n    return yaml.safe_load(s)\n", "not imported: yaml"),
        ("import time\nimport os.path\n\nos.stat(time.ctime())\n", None),
        ("def put(queue):\n    queue.put(1)\n", None),
        ("    with lock:\n        return\n", None),
    ],
)
def test_faults_are_found(snippet: str, fault: str | None) -> None:
    """Test that a damaged snippet is found in a file, and a valid one is not."""
    source = (
        f"def test_it():\n    '''def prose(: in a docstring'''\n    x = {snippet!r}\n"
    )

    assert list(find_snippets(source)) == [(3, snippet)]
    found = find_fault(snippet)
    assert found == fault if fault is None else fault in (found or "")


def test_imports_are_not_checked_in_a_part_of_a_script() -> None:
    """Test that only the other faults are reported where the test runs the snippet."""
    assert find_fault("def f():\n    os.abort()\n", check_imports=False) is None
    assert find_fault("x = {},\n", check_imports=False) == "stray comma: x = {},"
    assert "syntax error" in (find_fault("def f(:\n", check_imports=False) or "")
