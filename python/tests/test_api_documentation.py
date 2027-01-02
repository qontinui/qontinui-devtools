"""Tests that what the documentation says about the Python API is true."""

import ast
import inspect
import re
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import qontinui_devtools
from qontinui_devtools import concurrency, import_analysis, runtime
from qontinui_devtools.import_analysis import circular_detector

DOCS = Path(__file__).parents[2] / "docs"
REFERENCE = (DOCS / "api-reference.md").read_text()
GUIDE = (DOCS / "user-guide.md").read_text()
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
    package = Path(qontinui_devtools.__file__).parent
    source_code = "\n".join(path.read_text() for path in package.rglob("*.py"))
    assert names - {*re.findall(r"\w+", source_code)} == set()


def examples() -> list[Any]:
    """Get the Python code of the reference, and of the parts of the guide on the API."""
    parts = [("reference", REFERENCE)]
    for heading in ("## Performance Profiling", "### API Usage"):
        body = GUIDE.split(f"\n{heading}\n")[1]
        level = heading.split()[0]
        parts.append(("guide", re.split(rf"(?m)^#{{2,{len(level)}}} ", body)[0]))
    found = []
    for document, text in parts:
        for match in re.finditer(r"(?ms)^```python\n(.*?)^```$", text):
            if not match[1].startswith("@dataclass"):
                headings = re.findall(r"(?m)^### (.+)$", text[: match.start()])
                name = headings[-1] if headings else "API Usage"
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
