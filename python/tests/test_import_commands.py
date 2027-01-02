"""Tests of 'import trace' and the graph commands, run as the installed command."""

import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

# What an installer writes for the entry point in pyproject.toml
LAUNCHER = """
import sys
from qontinui_devtools.devtools_cli import main

if __name__ == "__main__":
    sys.exit(main())
"""

# Stands in for the program of Graphviz. The image is what it was asked to draw.
DOT = f"""#!{sys.executable}
import sys

print(" ".join(sys.argv[1:]))
print(sys.stdin.read())
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Create a package with a chain of imports and a cycle, and a 'dot' program."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "launcher.py").write_text(LAUNCHER)
    (tmp_path / "bin" / "dot").write_text(DOT)
    (tmp_path / "bin" / "dot").chmod(0o755)
    package = tmp_path / "work" / "chain"
    (package / "sub").mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "first.py").write_text("import chain.second\n")
    (package / "second.py").write_text("import reports\nimport chain.sub.test_third\n")
    (package / "sub" / "__init__.py").write_text("")
    (package / "sub" / "test_third.py").write_text("import antigravity_\n")
    # Names that begin like modules of the standard library
    (tmp_path / "work" / "reports.py").write_text("")
    (tmp_path / "work" / "antigravity_.py").write_text("import chain.second\n")
    return tmp_path / "work"


def run(
    project: Path, *arguments: str, path: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the command in the project directory."""
    programs = project.parent / "bin"
    environment = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}" if path is None else path,
        "COLUMNS": "200",
    }
    environment.pop("PYTHONSAFEPATH", None)
    return subprocess.run(
        [sys.executable, str(programs / "launcher.py"), *arguments],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def get_edges(source: str) -> set[tuple[str, str]]:
    """Return the edges of a graph in DOT format, without those of the legend."""
    edges = re.findall(r'^\s*"?([\w.]+)"? -> "?([\w.]+)"?', source, re.MULTILINE)
    return {edge for edge in edges if not edge[0].startswith("legend")}


CYCLE = {
    ("chain.second", "chain.sub.test_third"),
    ("chain.sub.test_third", "antigravity_"),
    ("antigravity_", "chain.second"),
}
ALL = {("chain.first", "chain.second"), ("chain.second", "reports"), *CYCLE}
# Python loads the package of a submodule as well
TRACED = {*ALL, ("chain.second", "chain.sub")}


def test_trace_finds_modules_in_the_current_directory(project: Path) -> None:
    result = run(project, "import", "trace", "chain.first")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Imported 7 modules" in result.stdout
    assert "Left out" not in result.stdout
    assert "chain.second → chain.sub.test_third → antigravity_" in result.stdout
    assert list(project.glob("*.png")) == []


@pytest.mark.parametrize(
    ("options", "left_out", "edges", "hidden_cycles"),
    [
        ([], 0, TRACED, 0),
        (["--depth", "0"], 5, set(), 1),
        (["--depth", "1"], 4, {("chain.first", "chain.second")}, 1),
        (["--depth", "3"], 0, TRACED, 0),
        (["--exclude", "test_*"], 1, TRACED - {*CYCLE} | {("antigravity_", "chain.second")}, 1),
        (["--exclude", "chain.sub", "--exclude", "rep*"], 3, {("chain.first", "chain.second"), ("antigravity_", "chain.second")}, 1),
    ],
)  # fmt: skip
def test_trace_leaves_modules_out(
    options: list[str],
    left_out: int,
    edges: set[tuple[str, str]],
    hidden_cycles: int,
    project: Path,
) -> None:
    result = run(
        project, "import", "trace", "chain.first", "--output", "g.dot", *options
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert get_edges((project / "g.dot").read_text()) == edges
    assert (f"Left out: {left_out}\n" in result.stdout) == (left_out > 0)
    assert ("through modules that are left out: 1" in result.stdout) == hidden_cycles
    assert ("Circular dependencies detected" in result.stdout) != hidden_cycles
    assert "No circular dependencies" not in result.stdout


def test_depth_is_the_distance_from_the_module(project: Path) -> None:
    # Loaded by 'near' first, but also imported by the module itself
    (project / "start.py").write_text("import near\nimport pack.direct\n")
    (project / "near.py").write_text("import pack.direct\nimport far\n")
    (project / "far.py").write_text("")
    (project / "pack").mkdir()
    (project / "pack" / "__init__.py").write_text("")
    (project / "pack" / "direct.py").write_text("")
    result = run(
        project, "import", "trace", "start", "--output", "g.dot", "--depth", "1"
    )

    assert "Left out: 1\n" in result.stdout
    drawn = (project / "g.dot").read_text()
    assert "pack [label=pack]" in drawn
    assert "far" not in drawn
    assert ("start", "pack.direct") in get_edges(drawn)


def test_trace_counts_only_what_was_imported(project: Path) -> None:
    (project / "start.py").write_text(
        "try:\n    import missing_\nexcept ImportError:\n    pass\n"
    )
    result = run(project, "import", "trace", "start")

    assert "Imported 1 modules" in result.stdout
    assert "Not found or failed: 1" in result.stdout


def test_trace_draws_the_graph(project: Path) -> None:
    # A file without the extension is not touched
    (project / "import_graph").write_text("mine")
    result = run(project, "import", "trace", "chain.first", "--visualize")

    assert result.returncode == 0, result.stdout + result.stderr
    drawn = (project / "import_graph.png").read_text()
    assert drawn.startswith("-Kdot -Tpng")
    assert get_edges(drawn) == TRACED
    assert re.search(r"antigravity_ -> \S*second\S* \[color=red", drawn)
    assert "devtools_cli" not in drawn
    assert (project / "import_graph").read_text() == "mine"


def test_trace_draws_no_cycle_if_there_is_none(project: Path) -> None:
    """Test a module that is imported again after it has finished loading."""
    (project / "start.py").write_text("import late\n\nlate.load()\n")
    (project / "late.py").write_text("def load():\n    import part\n")
    (project / "part.py").write_text("import late\n")

    result = run(project, "import", "trace", "start", "--output", "g.dot")

    assert "[OK] No circular dependencies" in result.stdout
    drawn = (project / "g.dot").read_text()
    assert {("late", "part"), ("part", "late")} <= get_edges(drawn)
    assert "red" not in drawn


@pytest.mark.parametrize("statement", ["import half", "from half import VALUE"])
def test_trace_draws_a_cycle_through_a_loaded_module(
    statement: str, project: Path
) -> None:
    """Test that the text and the drawing show the same cycle."""
    (project / "start.py").write_text("import loader\nimport half\n")
    (project / "loader.py").write_text("def load():\n    import part\n")
    (project / "half.py").write_text("import loader\nloader.load()\nVALUE = 1\n")
    (project / "part.py").write_text(f"{statement}\n")

    result = run(project, "import", "trace", "start", "--output", "g.dot")

    assert "  half → loader → part → half\n" in result.stdout
    drawn = (project / "g.dot").read_text()
    red = set(re.findall(r"(\w+) -> (\w+) \[color=red", drawn))
    assert red == {("half", "loader"), ("loader", "part"), ("part", "half")}


def test_trace_draws_the_standard_library_if_asked_for_it(project: Path) -> None:
    result = run(project, "import", "trace", "wsgiref.handlers", "--output", "g.dot")

    assert result.returncode == 0, result.stdout + result.stderr
    drawn = (project / "g.dot").read_text()
    assert ("wsgiref.handlers", "wsgiref.util") in get_edges(drawn)


@pytest.mark.parametrize("command", ["trace chain.first --output", "graph . --output"])
def test_failure_to_draw_is_an_error(command: str, project: Path) -> None:
    result = run(project, "import", *command.split(), "g.svg", path="")

    assert result.returncode == 1
    assert "Graphviz" in result.stdout
    assert "saved to" not in result.stdout


def test_trace_rejects_a_module_that_is_loaded_already(project: Path) -> None:
    result = run(project, "import", "trace", "networkx", "--visualize")

    assert result.returncode == 1
    assert "Not traced: this tool uses networkx itself" in result.stdout
    assert "[OK]" not in result.stdout
    assert list(project.glob("*.png")) == []


def test_trace_says_what_it_does_not_see(project: Path) -> None:
    text = " ".join(run(project, "import", "trace", "--help").stdout.split())

    assert "not calls of importlib.import_module()" in text


@pytest.mark.parametrize(
    ("options", "file", "format"),
    [
        ([], "dependency_graph.png", "png"),
        (["--format", "pdf"], "dependency_graph.pdf", "pdf"),
        (["--output", "out/deps.svg"], "out/deps.svg", "svg"),
        (["--output", "out/deps", "--format", "svg"], "out/deps", "svg"),
    ],
)
def test_import_graph(
    options: list[str], file: str, format: str, project: Path
) -> None:
    (project / "out").mkdir()
    result = run(project, "import", "graph", ".", *options)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "7 nodes, 5 edges" in result.stdout
    files = [path for path in project.rglob("*") if path.suffix not in (".py", ".pyc")]
    assert [str(path.relative_to(project)) for path in files if path.is_file()] == [
        file
    ]
    drawn = (project / file).read_text()
    assert drawn.startswith(f"-Kdot -T{format}")
    assert get_edges(drawn) == ALL
    red = {line.split("[")[0] for line in drawn.splitlines() if "ff0000" in line}
    assert get_edges("\n".join(red)) == CYCLE


def test_import_graph_groups_by_package(project: Path) -> None:
    run(project, "import", "graph", ".", "--output", "yes.svg")
    run(project, "import", "graph", ".", "--output", "no.svg", "--no-clusters")

    drawn = (project / "yes.svg").read_text()
    groups = {
        label: set(re.findall(r'^\s*"([\w.]+)" \[', body, re.MULTILINE))
        for label, body in re.findall(
            r'subgraph cluster_\d+ \{\s*label="([\w.]+)";(.*?)^    \}',
            drawn,
            re.DOTALL | re.MULTILINE,
        )
    }
    assert groups == {
        "chain": {"chain", "chain.first", "chain.second"},
        "chain.sub": {"chain.sub", "chain.sub.test_third"},
    }
    assert '[label="test_third",' in drawn
    # Without the boxes, only the full name tells modules apart
    assert '[label="chain.sub.test_third",' in (project / "no.svg").read_text()
    assert "cluster_0" not in (project / "no.svg").read_text()
    assert get_edges((project / "no.svg").read_text()) == ALL


@pytest.mark.parametrize("is_on", [True, False])
def test_architecture_graph_highlights_cycles_in_html(
    is_on: bool, project: Path
) -> None:
    option = "--highlight-cycles" if is_on else "--no-highlight-cycles"
    result = run(project, "architecture", "graph", ".", option)

    assert result.returncode == 0, result.stdout + result.stderr
    page = (project / "dependency_graph.html").read_text(encoding="utf-8")
    found = re.search(r"const edgesData = (\[.*?\]);", page, re.DOTALL)
    assert found
    red = {
        (edge["source"], edge["target"])
        for edge in json.loads(found[1])
        if edge["in_cycle"]
    }
    assert red == (CYCLE if is_on else set())
    assert "d => d.in_cycle ? 'link cycle' : 'link'" in page
    assert re.search(r"\.link\.cycle \{\s*stroke: #ff0000;", page)


@pytest.mark.parametrize("group", ["import", "architecture"])
def test_graph_of_an_unknown_format_is_an_error(group: str, project: Path) -> None:
    result = run(project, group, "graph", ".", "--output", "odd.jpg")

    assert result.returncode == 2
    assert "Unknown format '.jpg'" in result.stderr
    assert not (project / "odd.jpg").exists()


@pytest.mark.skipif(
    shutil.which("dot") is None,
    reason="needs Graphviz: its program 'dot' is not installed",
)
@pytest.mark.parametrize("suffix", ["png", "svg", "pdf"])
@pytest.mark.parametrize(
    ("command", "edges", "red"),
    [
        ("graph .", ALL, CYCLE),
        ("graph . --no-clusters", ALL, CYCLE),
        ("trace chain.first", TRACED, CYCLE),
        (
            "graph . --level class",
            {("shapes.B", "shapes.A")},
            set(),
        ),
        (
            "graph . --level function --layout neato",
            {("shapes.A.f", "shapes.A.g")},
            {("shapes.A.f", "shapes.A.g"), ("shapes.A.g", "shapes.A.f")},
        ),
    ],
)
def test_graphviz_draws_the_graph(
    command: str,
    edges: set[tuple[str, str]],
    red: set[tuple[str, str]],
    suffix: str,
    project: Path,
) -> None:
    (project / "shapes.py").write_text(
        "class A:\n    def f(self): self.g()\n    def g(self): self.f()\n"
        "class B(A): pass\n"
    )
    file = project / f"graph.{suffix}"
    result = run(
        project,
        "architecture" if "--level" in command else "import",
        *command.split(),
        "--output",
        file.name,
        path=os.environ["PATH"],
    )

    assert result.returncode == 0, result.stdout + result.stderr
    start = {"png": b"\x89PNG", "svg": b"<?xml", "pdf": b"%PDF"}[suffix]
    assert file.read_bytes().startswith(start)
    if suffix == "svg":
        space = {"s": "http://www.w3.org/2000/svg"}
        drawn: dict[str, set[str | None]] = {}
        for group in ElementTree.parse(file).iterfind(".//s:g[@class]", space):
            title = group.findtext("s:title", namespaces=space) or ""
            path = group.find("s:path", space)
            stroke = path.get("stroke") if path is not None else None
            drawn.setdefault(str(group.get("class")), set()).add(title)
            if stroke in ("red", "#ff0000") and group.get("class") == "edge":
                drawn.setdefault("red", set()).add(title)
        assert {f"{source}->{target}" for source, target in edges} <= drawn["edge"]
        # The legend has a red edge too
        assert {
            title for title in drawn.get("red", set()) if "legend" not in str(title)
        } == {f"{source}->{target}" for source, target in red}
        assert ("cluster_1" in drawn.get("cluster", set())) == (command == "graph .")


def test_architecture_graph_takes_the_format_from_the_file(project: Path) -> None:
    (project / "out").mkdir()
    result = run(project, "architecture", "graph", ".", "--output", "out/deps.png")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (project / "out" / "deps.png").read_text().startswith("-Kdot -Tpng")


def test_check_warns_about_annotations_read_at_run_time(project: Path) -> None:
    (project / "a.py").write_text("from b import B\n\n\ndef f(x: B) -> None: ...\n")
    (project / "b.py").write_text("import a\n\n\nclass B:\n    f = a.f\n")
    result = run(project, "import", "check", ".")

    text = " ".join(result.stdout.split())
    assert "Fix type: type_checking" in text
    assert "reads these annotations at run time" in text


def test_check_fails_if_the_report_cannot_be_saved(project: Path) -> None:
    result = run(project, "import", "check", ".", "--output", "missing/report.txt")

    assert result.returncode == 1
    assert "Error during analysis" in result.stdout
