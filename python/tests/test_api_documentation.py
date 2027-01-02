"""Tests that what the documentation says about the API and the commands is true."""

import ast
import inspect
import re
import shlex
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import click
import pytest
import qontinui_devtools
from click.testing import CliRunner
from qontinui_devtools import concurrency, import_analysis, runtime
from qontinui_devtools.devtools_cli import main, quality
from qontinui_devtools.import_analysis import circular_detector

DOCS = Path(__file__).parents[2] / "docs"
REFERENCE = (DOCS / "api-reference.md").read_text()
GUIDE = (DOCS / "user-guide.md").read_text()
ARCHITECTURE = (DOCS / "architecture.md").read_text()
PACKAGE = Path(qontinui_devtools.__file__).parent
MODULES = (qontinui_devtools, import_analysis, circular_detector, concurrency, runtime)

Function = ast.FunctionDef | ast.AsyncFunctionDef


def find(name: str) -> Any:
    """Get an object of the API by its name."""
    for module in MODULES:
        if hasattr(module, name):
            return getattr(module, name)
    raise AssertionError(f"{name} is documented, but does not exist")


def source(thing: Any) -> Any:
    """Get the syntax tree of a class or function."""
    return ast.parse(textwrap.dedent(inspect.getsource(thing))).body[0]


def sections(text: str) -> list[tuple[list[str], str]]:
    """Get the names in each heading of the third level, and the text below it."""
    parts = re.split(r"(?m)^(#{1,3}) (.+)\n", text)
    return [
        (heading.split(" and "), body)
        for level, heading, body in zip(parts[1::3], parts[2::3], parts[3::3], strict=True)
        if level == "###" and " " not in heading.replace(" and ", "")
    ]


def signatures() -> list[Any]:
    """Get each documented signature, with the names of the classes of its section."""
    found = []
    for classes, body in sections(REFERENCE):
        prose = re.sub(r"(?ms)^```.*?^```$", "", body)
        for code in re.findall(r"`([^`]+)`", prose):
            if re.fullmatch(r"\w+\(.*\)( -> .+)?", code, re.DOTALL):
                name = code.partition("(")[0]
                found.append(pytest.param(classes, code, id=f"{classes[0]}-{name}"))
    return found


def parameters(function: Function) -> dict[str, tuple[str | None, str | None]]:
    """Get the annotation and the default of each parameter."""
    arguments = function.args
    names = [*arguments.posonlyargs, *arguments.args]
    missing = [None] * (len(names) - len(arguments.defaults))
    pairs: list[tuple[ast.arg, ast.expr | None]] = [
        *zip(names, [*missing, *arguments.defaults], strict=True)
    ]
    pairs += zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True)
    pairs += [(a, None) for a in (arguments.vararg, arguments.kwarg) if a]
    return {
        a.arg: (
            ast.unparse(a.annotation) if a.annotation else None,
            ast.unparse(default) if default else None,
        )
        for a, default in pairs
        if a.arg != "self"
    }


@pytest.mark.parametrize(("classes", "code"), signatures())
def test_documented_signature(classes: list[str], code: str) -> None:
    documented = ast.parse(f"def {code}: pass").body[0]
    assert isinstance(documented, ast.FunctionDef)
    name = documented.name
    owners = [find(c) for c in classes if hasattr(find(c), name)]
    if name in classes:
        function = find(name).__init__
    else:
        function = getattr(owners[0], name) if owners else find(name)
    actual = source(function)

    expected = parameters(actual)
    given = parameters(documented)
    assert [*given] == [*expected]
    for parameter, (annotation, default) in given.items():
        assert default == expected[parameter][1], parameter
        assert annotation in (None, expected[parameter][0]), parameter
    if documented.returns is not None:
        assert ast.unparse(documented.returns) == ast.unparse(actual.returns)


def dataclasses_documented() -> list[Any]:
    """Get each class whose fields are documented."""
    blocks = re.findall(r"(?ms)^```python\n(@dataclass\n.*?)^```$", REFERENCE)
    return [pytest.param(ast.parse(b).body[0], id=b.split()[2][:-1]) for b in blocks]


def fields(definition: ast.ClassDef) -> dict[str, str]:
    """Get the annotation of each field."""
    return {
        ast.unparse(line.target): ast.unparse(line.annotation)
        for line in definition.body
        if isinstance(line, ast.AnnAssign)
    }


@pytest.mark.parametrize("documented", dataclasses_documented())
def test_documented_fields(documented: ast.ClassDef) -> None:
    actual = fields(source(find(documented.name)))
    public = {name: kind for name, kind in actual.items() if not name.startswith("_")}
    assert fields(documented) == public


def test_every_class_of_the_reference_exists() -> None:
    names = [name for classes, _ in sections(REFERENCE) for name in classes]
    assert len(names) > 10
    for name in names:
        assert inspect.isclass(find(name))


def test_every_name_in_the_text_of_the_reference_exists() -> None:
    code = re.findall(r"`([^`\n]+)`", re.sub(r"(?ms)^```.*?^```$", "", REFERENCE))
    names = {name for part in code for name in re.findall(r"[A-Za-z_]\w+", part)}
    assert len(names) > 50
    source_code = "\n".join(path.read_text() for path in PACKAGE.rglob("*.py"))
    assert names - {*re.findall(r"\w+", source_code)} == set()


def documented_commands() -> list[Any]:
    """Get the arguments of each command line in the documentation."""
    found = []
    for document, text in (("guide", GUIDE), ("architecture", ARCHITECTURE)):
        lines = re.sub(r'"command": "(.*)"', r"\1", text.replace("\\\n", " "))
        for line in re.findall(r"(?m)(?:^ *|`)qontinui-devtools ([^`\n]+)", lines):
            # Without what the shell does with the output
            arguments = shlex.split(re.split(r" 2>| \|", line)[0], comments=True)
            found.append(pytest.param(arguments, id=f"{document}-{' '.join(arguments)}"))
    return found


@pytest.mark.parametrize("arguments", documented_commands())
def test_documented_command(arguments: list[str]) -> None:
    command: click.Command = main
    rest = [*arguments]
    while isinstance(command, click.Group) and not rest[0].startswith("-"):
        assert rest[0] in command.commands
        command = command.commands[rest.pop(0)]
    # Checks the options and what they take, but not whether files exist
    command.make_parser(click.Context(command)).parse_args(rest)
    assert command.callback is not None
    assert "coming soon" not in inspect.getsource(command.callback)


def test_names_in_the_architecture_exist() -> None:
    prose = re.sub(r"(?ms)^ *```.*?^ *```$", "", ARCHITECTURE)
    names = set(re.findall(r"`([A-Z]\w+|\w+\(\))`", prose))
    paths = set(re.findall(r"`([\w/]+(?:/|\.py))`", prose)) - {"__init__.py"}
    assert len(names) > 20 and len(paths) > 20
    source = "\n".join(path.read_text() for path in PACKAGE.rglob("*.py"))
    for name in names:
        assert re.search(rf"(?:class|def) {name.rstrip('()')}\b", source), name
    for path in paths:
        assert (PACKAGE / path).exists() or (DOCS.parent / path).exists(), path


def test_analyzer_of_the_architecture_can_be_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quality, "commands", {**quality.commands})
    blocks = re.findall(r"(?ms)^ *```python\n(.*?)^ *```$", ARCHITECTURE)
    scope: dict[str, Any] = {"__name__": "example"}
    monkeypatch.setitem(sys.modules, "example", ModuleType("example"))
    for block in blocks:
        exec(compile(textwrap.dedent(block), "example", "exec"), scope)
    (tmp_path / "bare.py").write_text("try:\n    pass\nexcept:\n    pass\n")
    (tmp_path / "typed.py").write_text("try:\n    pass\nexcept OSError:\n    pass\n")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(main, ["quality", "bare-except", "."])
    assert (result.exit_code, result.output) == (0, "bare.py:3\n")


def examples() -> list[Any]:
    """Get the Python code of the reference and the guide."""
    found = []
    for document, text in (("reference", REFERENCE), ("guide", GUIDE)):
        for match in re.finditer(r"(?ms)^```python\n(.*?)^```$", text):
            if not match[1].startswith("@dataclass"):
                name = re.findall(r"(?m)^##+ (.+)$", text[: match.start()])[-1]
                found.append(pytest.param(match[1], id=f"{document}-{name}"))
    return found


@pytest.mark.usefixtures("light_heap")
@pytest.mark.parametrize("example", examples())
def test_documented_example_runs(
    example: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "first.py").write_text("import second\n\nTOTAL = second.ONE\n")
    (tmp_path / "src" / "second.py").write_text(
        "import first\nimport threading\n\nONE = 1\ncounts = {}\n\n\n"
        "def count(name):\n    counts[name] = counts.get(name, 0) + first.TOTAL\n\n\n"
        "def start():\n    threading.Thread(target=count, args=('a',)).start()\n"
    )
    (tmp_path / "mymodule.py").write_text("")
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "mymodule", raising=False)

    class Receipt:
        pass

    receipts: list[Receipt] = []

    def task() -> None:
        receipts.extend(Receipt() for _ in range(5000))

    scope: dict[str, Any] = {
        "submit": SimpleNamespace(click=lambda: time.sleep(0.05)),
        "tasks": [task] * 3,
    }
    before = {*threading.enumerate()}
    # Any free port, as the one of the example may be in use
    exec(compile(example.replace("port=8765", "port=0"), "example", "exec"), scope)
    if "server" in scope:
        server = scope["server"]
        deadline = time.monotonic() + 30
        while server._runner is None or not server._runner.addresses:
            assert time.monotonic() < deadline, "the dashboard did not start"
            time.sleep(0.01)
        shown = scope["collector"].get_latest_metrics()
        assert shown["actions"]["total_actions"] == 1
        server.stop()
        for thread in {*threading.enumerate()} - before:
            thread.join(30)
            assert not thread.is_alive()

    monkeypatch.delitem(sys.modules, "mymodule", raising=False)
    printed = capsys.readouterr().out
    # Each loop over the results has one to show, but for the cycles of one empty module
    for text in re.findall(r'print\(f"([\w ]+)', example):
        if text != "Circular":
            assert text in printed
    if "MemoryProfiler" in example:
        assert "Receipt: +" in printed
