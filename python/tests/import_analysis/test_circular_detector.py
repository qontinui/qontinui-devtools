"""Tests for the circular dependency detector."""

import ast
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import networkx as nx
import pytest
from qontinui_devtools.import_analysis import CircularDependencyDetector
from qontinui_devtools.import_analysis.ast_utils import (
    ProjectIndex,
    extract_imports,
    find_python_files,
    module_path_from_file,
)
from qontinui_devtools.import_analysis.cycles import find_shortest_cycles


def write_files(root: Path, files: dict[str, str]) -> None:
    """Write Python files, given by their path without the extension."""
    for name, source in files.items():
        path = root / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)


class TestImportExtraction:
    """Tests for import extraction from Python files."""

    def test_extract_imports_from_simple_file(self, tmp_path: Path) -> None:
        """Test extracting imports from a simple Python file."""
        test_file = tmp_path / "test_module.py"
        test_file.write_text("""
import os
import sys
from pathlib import Path
from typing import List, Dict
""")

        imports = extract_imports(str(test_file))

        assert len(imports) == 4
        assert any(imp.module == "os" and not imp.is_from_import for imp in imports)
        assert any(imp.module == "sys" and not imp.is_from_import for imp in imports)
        assert any(imp.module == "pathlib" and imp.is_from_import for imp in imports)
        assert any(imp.module == "typing" and imp.is_from_import for imp in imports)

    def test_extract_from_import_with_multiple_names(self, tmp_path: Path) -> None:
        """Test extracting 'from X import Y, Z' statements."""
        test_file = tmp_path / "test_module.py"
        test_file.write_text("""
from collections import Counter, defaultdict, OrderedDict
""")

        imports = extract_imports(str(test_file))

        assert len(imports) == 1
        assert imports[0].module == "collections"
        assert imports[0].is_from_import
        assert len(imports[0].imported_names) == 3
        assert "Counter" in imports[0].imported_names
        assert "defaultdict" in imports[0].imported_names
        assert "OrderedDict" in imports[0].imported_names

    def test_extract_wildcard_import(self, tmp_path: Path) -> None:
        """Test extracting 'from X import *' statements."""
        test_file = tmp_path / "test_module.py"
        test_file.write_text("""
from os.path import *
""")

        imports = extract_imports(str(test_file))

        assert len(imports) == 1
        assert imports[0].module == "os.path"
        assert imports[0].is_from_import
        assert imports[0].imported_names == ["*"]

    def test_extract_imports_with_line_numbers(self, tmp_path: Path) -> None:
        """Test that line numbers are correctly recorded."""
        test_file = tmp_path / "test_module.py"
        test_file.write_text("""import os

def foo():
    pass

from pathlib import Path
""")

        imports = extract_imports(str(test_file))

        assert len(imports) == 2
        os_import = next(imp for imp in imports if imp.module == "os")
        path_import = next(imp for imp in imports if imp.module == "pathlib")

        assert os_import.line_number == 1
        assert path_import.line_number == 6

    def test_relative_imports_keep_their_dots(self, tmp_path: Path) -> None:
        """Test that a relative import is extracted as it is written."""
        statements = [
            "from . import sibling",
            "from .module import name as other",
            "from ..package.module import *",
            "import numpy as np",
        ]
        write_files(tmp_path, {"module": "\n".join(statements)})

        imports = extract_imports(str(tmp_path / "module.py"))

        assert [str(imp) for imp in imports] == statements
        modules = [imp.module for imp in imports]
        assert modules == [".", ".module", "..package.module", "numpy"]
        assert [imp.bound_names for imp in imports] == [
            ["sibling"],
            ["other"],
            ["*"],
            ["np"],
        ]

    def test_module_path_from_file(self, tmp_path: Path) -> None:
        """Test converting file paths to module paths."""
        root = tmp_path / "myproject"
        root.mkdir()

        # Test simple module
        file_path = root / "mymodule.py"
        module_path = module_path_from_file(str(file_path), str(root))
        assert module_path == "mymodule"

        # Test nested module
        subdir = root / "package" / "subpackage"
        subdir.mkdir(parents=True)
        file_path = subdir / "module.py"
        module_path = module_path_from_file(str(file_path), str(root))
        assert module_path == "package.subpackage.module"

        # Test __init__.py
        file_path = subdir / "__init__.py"
        module_path = module_path_from_file(str(file_path), str(root))
        assert module_path == "package.subpackage"

    def test_find_python_files(self, tmp_path: Path) -> None:
        """Test finding Python files in a directory tree."""
        # Create structure
        (tmp_path / "module1.py").write_text("# Module 1")
        (tmp_path / "module2.py").write_text("# Module 2")

        subdir = tmp_path / "package"
        subdir.mkdir()
        (subdir / "__init__.py").write_text("")
        (subdir / "submodule.py").write_text("# Submodule")

        # Should skip __pycache__
        pycache = tmp_path / "__pycache__"
        pycache.mkdir()
        (pycache / "module1.pyc").write_text("")

        files = find_python_files(str(tmp_path))

        assert len(files) == 4
        assert any("module1.py" in f for f in files)
        assert any("module2.py" in f for f in files)
        assert any("__init__.py" in f for f in files)
        assert any("submodule.py" in f for f in files)
        assert not any("__pycache__" in f for f in files)


class TestCircularDetector:
    """Tests for the circular dependency detector."""

    def test_detect_no_circular_deps(self) -> None:
        """Test detection when there are no circular dependencies."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "no_circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        assert len(cycles) == 0

    def test_detect_circular_deps(self) -> None:
        """Test detection of circular dependencies."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        # Should detect the a->b->c->a cycle
        assert len(cycles) > 0

        # Verify the cycle contains our modules
        cycle_modules = set()
        for cycle in cycles:
            cycle_modules.update(cycle.cycle)

        # The cycle should involve module_a, module_b, and module_c
        assert any("module_a" in str(m) for m in cycle_modules)
        assert any("module_b" in str(m) for m in cycle_modules)
        assert any("module_c" in str(m) for m in cycle_modules)

    def test_relative_imports_below_the_root(self) -> None:
        """Test cycles of relative imports in packages below the analyzed directory."""
        fixtures_path = Path(__file__).parent.parent / "fixtures"

        cycles = CircularDependencyDetector(str(fixtures_path)).analyze()

        assert [cycle.cycle for cycle in cycles] == [
            ["circular_a", "circular_b", "circular_a"],
            [
                "circular.module_a",
                "circular.module_b",
                "circular.module_c",
                "circular.module_a",
            ],
            ["circular_c", "circular_d", "circular_e", "circular_c"],
        ]

    @pytest.mark.parametrize(
        ("statement", "is_cycle"),
        [
            ("from b import B", True),
            ("try:\n    from b import B\nexcept ImportError:\n    B = None", True),
            ("class A:\n    from b import B", True),
            ("def f():\n    from b import B", False),
            ("async def f():\n    import b", False),
            (
                "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from b import B",
                False,
            ),
            ("import typing\nif typing.TYPE_CHECKING:\n    from b import B", False),
            (
                "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    B = int\nelse:\n    from b import B",
                True,
            ),
            (
                "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    from b import B",
                True,
            ),
            (
                "from typing import TYPE_CHECKING\nif not TYPE_CHECKING:\n    B = int\nelse:\n    import b",
                False,
            ),
            ("if __name__ == '__main__':\n    import b", False),
        ],
    )
    def test_only_imports_at_load_time_form_a_cycle(
        self, statement: str, is_cycle: bool, tmp_path: Path
    ) -> None:
        """Test that an import which was deferred already is not reported."""
        write_files(tmp_path, {"a": statement, "b": "import a\nclass B: pass\n"})

        cycles = CircularDependencyDetector(str(tmp_path)).analyze()

        assert [c.cycle for c in cycles] == ([["a", "b", "a"]] if is_cycle else [])

    def test_cycle_through_the_root_package(self, tmp_path: Path) -> None:
        """Test that the __init__ of the analyzed package is part of the graph."""
        files = {
            "pkg/__init__": "from .a import A\nVALUE = 1\n",
            "pkg/a": "from pkg import VALUE\nfrom pkg.b import B\nclass A: pass\n",
            "pkg/b": "from . import c\nclass B: pass\n",
            "pkg/c": "",
        }
        write_files(tmp_path, files)

        detector = CircularDependencyDetector(str(tmp_path / "pkg"))
        cycles = detector.analyze()

        assert [c.cycle for c in cycles] == [["__init__", "a", "__init__"]]
        # The package of an imported submodule is not taken for a dependency
        assert set(detector.graph.edges()) == {
            ("__init__", "a"),
            ("a", "__init__"),
            ("a", "b"),
            ("b", "c"),
        }

    def test_exported_graph_has_the_edges(self, tmp_path: Path) -> None:
        """Test that a graph with edges can be exported."""
        write_files(tmp_path, {"a": "import b\n", "b": ""})
        detector = CircularDependencyDetector(str(tmp_path))
        detector.analyze()

        for suffix in ("gml", "graphml", "json"):
            detector.export_graph(str(tmp_path / f"graph.{suffix}"))
            assert (tmp_path / f"graph.{suffix}").is_file()
        data = json.loads((tmp_path / "graph.json").read_text())
        (edge,) = data.get("edges", data.get("links"))
        assert (edge["source"], edge["target"]) == ("a", "b")

    def test_cycle_severity(self) -> None:
        """Test that cycle severity is correctly determined."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        # 3-module cycle should be medium severity
        assert any(cycle.severity == "medium" for cycle in cycles)

    def test_fix_suggestions_generated(self) -> None:
        """Test that fix suggestions are generated for cycles."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        for cycle in cycles:
            assert cycle.suggestion is not None
            assert cycle.suggestion.fix_type in [
                "lazy_import",
                "type_checking",
                "restructure",
            ]
            assert cycle.suggestion.description
            assert len(cycle.suggestion.affected_files) > 0

    def test_import_chain_extracted(self) -> None:
        """Test that import chains are correctly extracted."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        for cycle in cycles:
            # Should have import statements
            assert len(cycle.import_chain) > 0

            # Each import should have valid information
            for imp in cycle.import_chain:
                assert imp.file_path
                assert imp.line_number > 0
                assert imp.module

    def test_statistics(self) -> None:
        """Test that statistics are correctly computed."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        detector.analyze()

        stats = detector.get_statistics()

        assert stats["total_files"] > 0
        assert stats["total_imports"] > 0
        assert stats["total_modules"] > 0
        assert stats["total_dependencies"] > 0
        assert stats["cycles_found"] > 0

    def test_generate_text_report(self) -> None:
        """Test generating a text report."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        report = detector.generate_report(cycles)

        assert "CIRCULAR DEPENDENCY REPORT" in report
        assert "module_a" in report or "module_b" in report or "module_c" in report
        assert "Fix type:" in report

    def test_empty_directory(self, tmp_path: Path) -> None:
        """Test analyzing an empty directory."""
        detector = CircularDependencyDetector(str(tmp_path), verbose=False)
        cycles = detector.analyze()

        assert len(cycles) == 0

    def test_invalid_python_syntax(self, tmp_path: Path) -> None:
        """Test handling files with invalid Python syntax."""
        bad_file = tmp_path / "bad.py"
        bad_file.write_text("def broken(\n")  # Invalid syntax

        good_file = tmp_path / "good.py"
        good_file.write_text("import os\n")

        # Should handle the error gracefully and process the good file
        detector = CircularDependencyDetector(str(tmp_path), verbose=False)
        cycles = detector.analyze()

        # Should not crash
        assert isinstance(cycles, list)


class TestFixSuggester:
    """Tests for fix suggestion generation."""

    def test_type_checking_suggestion(self, tmp_path: Path) -> None:
        """Test a name that is used only in annotations."""
        files = {
            "first": "from second import B\n\n\ndef f(x: list[B]) -> None:\n    pass\n",
            "second": "from first import f\n\nUSED = [f]\n\n\nclass B:\n    pass\n",
        }
        write_files(tmp_path, files)

        cycles = CircularDependencyDetector(str(tmp_path)).analyze()

        assert [c.suggestion.fix_type for c in cycles] == ["type_checking"]
        assert cycles[0].suggestion.affected_files == [str(tmp_path / "first.py")]
        code_example = cycles[0].suggestion.code_example or ""
        assert (
            "from typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n    from second import B\n"
        ) in code_example
        assert "# Line 4: quote the annotation\n'list[B]'" in code_example

    def test_lazy_import_suggestion(self) -> None:
        """Test names that are used only inside functions and in annotations."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        assert [c.suggestion.fix_type for c in cycles] == ["lazy_import"]
        code_example = cycles[0].suggestion.code_example or ""
        assert (
            "# ClassA.use_b, line 18: add before the first statement\n"
            "from .module_b import FunctionB\n"
        ) in code_example
        # The class is in an annotation as well
        assert (
            "from typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n    from .module_b import ClassB\n"
        ) in code_example
        report = detector.generate_report(cycles)
        assert "breaking the cycle at 'module_a', where it imports 'module_b'" in report

    def test_restructure_suggestion(self, tmp_path: Path) -> None:
        """Test that restructure suggestions provide guidance."""
        # The names are not used, so the imports can be there for their effects
        (tmp_path / "first.py").write_text("from second import run\n")
        (tmp_path / "second.py").write_text("from first import stop\n")

        detector = CircularDependencyDetector(str(tmp_path), verbose=False)
        cycles = detector.analyze()

        assert [c.suggestion.fix_type for c in cycles] == ["restructure"]
        assert "common module" in cycles[0].suggestion.description

    @pytest.mark.parametrize(
        "source",
        [
            "class A(run): pass",
            "@run\ndef f(): pass",
            "def f(x=run): pass",
            "x = [run for _ in range(3)]",
            "f = lambda: run()",
            "def f(): return run()\nf()",
            "def f(): return run()\ndef g(): return f()\nx = {1: g()}",
            "def f(): return run()\n@f\ndef g(): pass",
            "class A:\n    def __init__(self): run()\nA()",
            "class A:\n    def __init__(self): run()\nclass B(A): pass\nB()",
            "def f(): return run()\n__all__ = ['f', 'run']",
            "def f():\n    global run\n    run = run()",
            "def f(): return run()\nrun = None",
            # Called by the other module
            "def called(): return run()",
            # Evaluated by something else than a type checker
            "class A(Model):\n    x: run",
            "@app.command()\ndef f(x: run): pass",
            "import typing\ndef f(x: run): pass\nHINTS = typing.get_type_hints(f)",
            # Taken by name, or possibly so
            "def f(): return run(), globals()['run']",
            "def f(): return run()\n__all__ = ['f']\n__all__ += other.__all__",
            "def f(): return run()\ndef g():\n    global run\n    run = None",
        ],
    )
    def test_import_needed_at_load_time_is_not_deferred(
        self, source: str, tmp_path: Path
    ) -> None:
        """Test that no fix is suggested that would break the module."""
        files = {
            "first": f"from second import run\nVALUE = 1\n{source}\n",
            "second": "from first import VALUE, called\nX = VALUE, called()\ndef run(): pass\n",
        }
        write_files(tmp_path, files)

        cycles = CircularDependencyDetector(str(tmp_path)).analyze()

        assert [c.suggestion.fix_type for c in cycles] == ["restructure"]

    @pytest.mark.parametrize(
        "user",
        [
            "from first import run",
            "from first import *",
            "import first\nfirst.run()",
            "import holder\nholder.first.run()",
            "def f(module): module.run()",
            "import importlib\nimportlib.import_module('first').run()",
            "import first\ngetattr(first, 'run')",
            "from unittest import mock\nmock.patch('first.run')",
            "HOOK = 'first:run'",
        ],
    )
    def test_import_that_other_modules_use_is_not_deferred(
        self, user: str, tmp_path: Path
    ) -> None:
        """Test that a name stays in a module from which others take it."""
        files = {
            "first": "from second import run\nVALUE = 1\ndef f(): run()\n",
            "second": "from first import VALUE\nX = VALUE\ndef run(): pass\n",
            # None of these takes it from the module
            "other": "import second, numpy\nsecond.run()\nnumpy.run()\nX = 'run'\n",
            "holder": "import first\n",
        }
        write_files(tmp_path, files)
        detector = CircularDependencyDetector(str(tmp_path))
        assert [c.suggestion.fix_type for c in detector.analyze()] == ["lazy_import"]

        write_files(tmp_path, {"user": user})
        cycles = CircularDependencyDetector(str(tmp_path)).analyze()
        assert [c.suggestion.fix_type for c in cycles] == ["restructure"]

    @pytest.mark.parametrize(
        ("second", "fix_type"),
        [
            ("TABLE = {}\nTABLE['x'] = 1", "lazy_import"),
            ("import functools\n@functools.cache\ndef g(): pass", "lazy_import"),
            ("if __name__ == '__main__':\n    first.add(1)", "lazy_import"),
            ("first.add(1)", "restructure"),
            ("first.TABLE['run'] = 1", "restructure"),
            ("first.run_count = 1", "restructure"),
            ("@first.add\ndef g(): pass", "restructure"),
        ],
    )
    def test_import_of_a_module_with_effects_is_not_deferred(
        self, second: str, fix_type: str, tmp_path: Path
    ) -> None:
        """Test a module that changes another one while it is loaded."""
        files = {
            "first": "from second import run\nTABLE = {}\ndef add(x): return x\n"
            "def f(): run()\n",
            "second": f"import first\nUSED = first\ndef run(): pass\n{second}\n",
        }
        write_files(tmp_path, files)

        cycles = CircularDependencyDetector(str(tmp_path)).analyze()

        assert [c.suggestion.fix_type for c in cycles] == [fix_type]
        if fix_type == "restructure":
            assert "'second' seems to change" in cycles[0].suggestion.description
        else:
            assert "cannot see uses of a computed" in cycles[0].suggestion.description

    def test_import_of_a_package_or_under_a_condition_is_not_deferred(
        self, tmp_path: Path
    ) -> None:
        """Test imports whose place has a reason."""
        use = "VALUE = 1\ndef f(): run()\n"
        files = {
            "pkg/__init__": f"from .b import run\n{use}",
            "pkg/b": "from pkg import VALUE\nX = VALUE\ndef run(): pass\n",
            "first": f"import sys\nif sys.platform:\n    from second import run\n{use}",
            "second": "from first import VALUE\nX = VALUE\ndef run(): pass\n",
        }
        write_files(tmp_path, files)

        cycles = CircularDependencyDetector(str(tmp_path)).analyze()

        assert [c.suggestion.fix_type for c in cycles] == ["restructure"] * 2
        descriptions = " ".join(c.suggestion.description for c in cycles)
        assert "'pkg' is a package, whose imports" in descriptions
        assert "line 3 imports it only under a condition" in descriptions

    @pytest.mark.parametrize(
        ("user", "fix_type"),
        [
            ("import p.a\np.b.B()", "restructure"),
            ("import p.a as x, p\ndef f(): return p.b.B()", "restructure"),
            ("import p.a, p.b\np.b.B()", "lazy_import"),
            ("import p.a, p.b.c\np.b.B()", "lazy_import"),
            ("import p.a\nprint(p.a)", "lazy_import"),
        ],
    )
    def test_import_that_loads_a_module_for_others_is_not_deferred(
        self, user: str, fix_type: str, tmp_path: Path
    ) -> None:
        """Test a file that uses p.b although only p.a imports it."""
        files = {
            "p/__init__": "",
            "p/a": "from .b import B\ndef f(): return B()\n",
            "p/b/__init__": "from p import a\nUSED = a\nclass B: pass\n",
            "p/b/c": "",
            "m": f"{user}\n",
        }
        write_files(tmp_path, files)

        (cycle,) = CircularDependencyDetector(str(tmp_path)).analyze()

        assert cycle.suggestion.fix_type == fix_type
        if fix_type == "restructure":
            assert "'m' can use 'p.b' without" in cycle.suggestion.description

    def test_module_that_the_importer_uses_in_two_ways(self, tmp_path: Path) -> None:
        """Test that an import stays if another name needs it as well."""
        files = {
            "p/__init__": "",
            "p/a": "import p\nfrom .b import B\ndef f(): return B(), p.b.B()\n",
            "p/b": "from p import a\nUSED = a\nclass B: pass\n",
        }
        write_files(tmp_path, files)

        (cycle,) = CircularDependencyDetector(str(tmp_path)).analyze()

        assert cycle.suggestion.fix_type == "restructure"
        assert "'p.a' can use 'p.b' without" in cycle.suggestion.description

    @pytest.mark.parametrize(
        ("source", "fix", "reason"),
        [
            (
                "def f(): run()\n__all__ = ['run']",
                "A lazy import of",
                "other code may take 'run' from 'first'",
            ),
            (
                "def called(): run()",
                "A lazy import of",
                "'called', which uses 'run', may run while",
            ),
            (
                "from typing import get_type_hints\ndef f(x: run): pass",
                "An import under TYPE_CHECKING of",
                "'first' reads annotations",
            ),
            ("", "Removing the import of", "'first' does not use 'run'"),
            (
                "def f(): run()\nfrom second import register\nx = register",
                None,
                None,
            ),
        ],
    )
    def test_fix_that_is_only_in_doubt_is_named(
        self, source: str, fix: str | None, reason: str | None, tmp_path: Path
    ) -> None:
        """Test that the description says what to check before a simpler fix."""
        files = {
            "first": f"from second import run\nVALUE = 1\n{source}\n",
            "second": "from first import VALUE, called\nX = VALUE, called()\n"
            "def run(): pass\n",
        }
        write_files(tmp_path, files)

        (cycle,) = CircularDependencyDetector(str(tmp_path)).analyze()

        description = cycle.suggestion.description
        assert cycle.suggestion.fix_type == "restructure"
        if fix and reason:
            assert description.startswith(f"{fix} 'second' in 'first' may be enough")
            assert reason in description
            assert "requires architectural" not in description
            assert "'first', where it imports" in cycle.suggestion.break_point
        else:
            assert "requires architectural restructuring" in description


class TestProjectIndex:
    """Tests of how files and imports are matched."""

    def test_long_elif_chain(self, tmp_path: Path) -> None:
        """Test a chain that is nested more deeply than Python can recurse."""
        source = "if x:\n    import b\n"
        write_files(tmp_path, {"a": f"x = 1\n{source}" + f"el{source}" * 1500, "b": ""})

        detector = CircularDependencyDetector(str(tmp_path))
        detector.analyze()

        assert list(detector.graph.edges()) == [("a", "b")]
        assert len(detector.import_map["a"]) == 1501

    def test_file_that_is_nested_too_deeply(self, tmp_path: Path) -> None:
        """Test that only this file is left out."""
        write_files(
            tmp_path, {"a": "x = y" + ".z()" * 1500, "b": "import c\n", "c": ""}
        )

        index = ProjectIndex(str(tmp_path))

        assert [module.name for module in index.modules.values()] == ["b", "c"]
        assert list(index.errors) == [str(tmp_path / "a.py")]
        assert "nested too deeply" in index.errors[str(tmp_path / "a.py")]

    def test_module_that_a_package_hides(self, tmp_path: Path) -> None:
        """Test that a module which Python never loads has no imports."""
        write_files(tmp_path, {"a": "import b\n", "a/__init__": "", "b": "import a\n"})

        detector = CircularDependencyDetector(str(tmp_path))

        assert detector.analyze() == []
        assert list(detector.graph.edges()) == [("b", "a")]
        assert detector.file_map["a"] == str(tmp_path / "a" / "__init__.py")

    def test_package_of_the_same_name_elsewhere(self, tmp_path: Path) -> None:
        """Test which packages can be imported from another directory."""
        files = {
            "src/app/__init__": "",
            "src/app/main": "import requests\n",
            "tests/data/requests/__init__": "",
            "tests/test_app": "import app.main\nimport requests\n",
            "examples/demo/show": "from app import main\n",
        }
        write_files(tmp_path, files)

        detector = CircularDependencyDetector(str(tmp_path))
        detector.analyze()

        assert set(detector.graph.edges()) == {
            ("tests.test_app", "src.app.main"),
            ("examples.demo.show", "src.app.main"),
        }

    @pytest.mark.parametrize(
        ("first", "second", "marker"),
        [
            ("packages/foo/foo", "packages/bar/bar", "packages/{}/pyproject.toml"),
            ("libs/foo/src/foo", "services/bar/src/bar", "{1}/{0}/setup.py"),
            # The directories of the projects have the names of the packages
            ("foo/foo", "bar/bar", "{}/pyproject.toml"),
            ("libs/foo/src/foo", "libs/bar/src/bar", None),
            ("libs/foo/foo", "data/bar/bar", None),
        ],
    )
    def test_packages_of_several_projects(
        self, first: str, second: str, marker: str | None, tmp_path: Path
    ) -> None:
        """Test that the projects of one repository import each other."""
        files = {
            f"{first}/__init__": "",
            f"{first}/a": "from bar import b\n",
            f"{second}/__init__": "",
            f"{second}/b": "import foo.a\n",
        }
        write_files(tmp_path, files)
        for path in (first, second):
            if marker:
                name = marker.format(Path(path).name, path.split("/")[0])
                (tmp_path / name).write_text("")

        cycles = CircularDependencyDetector(str(tmp_path)).analyze()

        assert len(cycles) == (1 if marker else 0)

    @pytest.mark.parametrize("directory", ["tests/data", "fixtures", "data/more"])
    def test_projects_that_are_samples(self, directory: str, tmp_path: Path) -> None:
        """Test that only the files beside a sample project import it."""
        files = {
            "src/app/m": "import requests\n",
            "tests/test_app": "import requests\n",
            f"{directory}/p/requests/__init__": "",
            f"{directory}/use": "import requests\n",
            # A project can have such a name itself
            "libs/data/data/__init__": "",
            "src/app/n": "import data\n",
        }
        write_files(tmp_path, files)
        for project in (f"{directory}/p", "libs/data"):
            (tmp_path / project / "setup.py").write_text("")

        detector = CircularDependencyDetector(str(tmp_path))
        detector.analyze()

        name = directory.replace("/", ".")
        assert set(detector.graph.edges()) == {
            (f"{name}.use", f"{name}.p.requests"),
            ("src.app.n", "libs.data.data"),
        }

    def test_package_that_several_projects_have(self, tmp_path: Path) -> None:
        """Test that the nearest one is taken, and none if no one is near."""
        files: dict[str, str] = {"tool/run": "import common.x\n"}
        for name in ("one", "two"):
            files[f"{name}/common/__init__"] = ""
            files[f"{name}/common/x"] = ""
            files[f"{name}/tests/test_x"] = "import common.x\n"
        write_files(tmp_path, files)
        for name in ("one", "two"):
            (tmp_path / name / "setup.cfg").write_text("")

        detector = CircularDependencyDetector(str(tmp_path))
        detector.analyze()

        assert set(detector.graph.edges()) == {
            ("one.tests.test_x", "one.common.x"),
            ("two.tests.test_x", "two.common.x"),
        }

    def test_packages_without_init_below_src(self, tmp_path: Path) -> None:
        """Test namespace packages if the whole repository is analyzed."""
        files = {
            "src/space/a": "import space.part.b\n",
            "src/space/part/b": "from space import a\n",
            "tests/test_a": "from space.part.b import a\n",
            "other/src/more/c": "import space.a\n",
        }
        write_files(tmp_path, files)
        (tmp_path / "pyproject.toml").write_text("")

        detector = CircularDependencyDetector(str(tmp_path))

        assert len(detector.analyze()) == 1
        assert set(detector.graph.edges()) == {
            ("src.space.a", "src.space.part.b"),
            ("src.space.part.b", "src.space.a"),
            ("tests.test_a", "src.space.part.b"),
            ("other.src.more.c", "src.space.a"),
        }


def test_cycle_through_many_modules() -> None:
    """Test that the time does not grow with the cube of the length."""
    length = 1500
    graph = nx.DiGraph((str(n), str((n + 1) % length)) for n in range(length))

    start = time.thread_time()
    (cycle,) = find_shortest_cycles(graph)

    assert time.thread_time() - start < 15
    assert cycle == [str(n) for n in range(length)]


def apply_suggestion(path: Path, code_example: str) -> None:
    """Change a module as a suggestion says."""
    lines = path.read_text().splitlines()
    tree = ast.parse("\n".join(lines))
    first_statements = {
        node.lineno: node.body[1 if ast.get_docstring(node) and node.body[1:] else 0]
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    import_ends = {
        node.lineno: node.end_lineno or node.lineno
        for node in tree.body
        if isinstance(node, ast.Import | ast.ImportFrom)
    }
    added: dict[int, list[str]] = {}  # Lines to add before a line
    quoted: set[tuple[int, int, int, str]] = set()
    for step in code_example.rstrip().split("\n\n# "):
        title, _, code = step.removeprefix("# ").partition("\n")
        number = int(match[1]) if (match := re.search(r"[Ll]ine (\d+):", title)) else 0
        if title.endswith("remove"):
            removed, _, kept = code.partition("\n# and keep\n")
            assert removed
            lines[number - 1] = kept
            for index in range(number, import_ends[number]):
                lines[index] = ""
        elif title.endswith("quote the annotation"):
            places = {
                (number, part.col_offset, part.end_col_offset, code)
                for node in ast.walk(tree)
                for part in (
                    getattr(node, "annotation", None),
                    getattr(node, "returns", None),
                )
                if part
                and part.lineno == number
                and ast.unparse(part) == ast.literal_eval(code)
            }
            assert places
            quoted |= places
        elif title.startswith("After the other imports"):
            added.setdefault(max(import_ends.values()) + 1, []).extend(code.split("\n"))
        else:
            assert title.endswith("add before the first statement")
            first = first_statements[number]
            added.setdefault(first.lineno, []).append(" " * first.col_offset + code)
    for number, start, end, code in sorted(quoted, reverse=True):
        line = lines[number - 1]
        lines[number - 1] = line[:start] + code + line[end:]
    for number in sorted(added, reverse=True):
        lines[number - 1 : number - 1] = added[number]
    path.write_text("\n".join(lines) + "\n")


@pytest.mark.parametrize(
    ("files", "fix_types", "check"),
    [
        (
            {
                "pkg/a": "from .b import B, run\n\n\nclass A:\n"
                "    def f(self, x: B | None) -> list[B]:\n        'Text.'\n"
                "        return [run(B)]\n",
                "pkg/b": "from .a import A\n\n\nclass B(A):\n    pass\n\n\n"
                "def run(x):\n    return x()\n",
            },
            ["lazy_import"],
            "type(pkg.a.A().f(None)[0]) is pkg.b.B",
        ),
        (
            {
                "pkg/a": "from pkg.b import (\n    B,\n)\n\n\nclass A:\n    x: B\n\n"
                "    def f(self, x: 'B', y: B) -> int:\n        z: B = y\n"
                "        return z\n",
                "pkg/b": "from pkg.a import A\n\n\nclass B(A):\n    pass\n",
            },
            ["type_checking"],
            "pkg.a.A().f(1, 2) == 2",
        ),
        (
            {
                "pkg/a": "from . import b, c as other\n\nX = other.Y\n\n\n"
                "def f():\n    return b.X + other.Y\n",
                "pkg/b": "import pkg.a\nfrom .a import X\n\nX = X + 1\n",
                "pkg/c": "Y = 1\n",
            },
            ["lazy_import"],
            "pkg.a.f() == 3",
        ),
        (
            {
                "pkg/a": "import pkg.b\nVALUE = 1\n\n\ndef f():\n    return pkg.b.X\n",
                "pkg/b": "from pkg.c import VALUE\n\nX = VALUE\n",
                "pkg/c": "from pkg.a import VALUE\n\nCOPY = VALUE\n",
            },
            ["lazy_import"],
            "pkg.a.f() == 1",
        ),
    ],
)
def test_suggested_fix_makes_the_modules_importable(
    files: dict[str, str], fix_types: list[str], check: str, tmp_path: Path
) -> None:
    """Test that a package works, whichever module is first, after the suggested fix."""
    write_files(tmp_path, {"pkg/__init__": "", **files})
    modules = [name.replace("/", ".") for name in files]

    def try_imports() -> list[int]:
        commands = [
            f"import {', '.join([first, *modules])}\nassert {check}"
            for first in modules
        ]
        return [
            subprocess.run(
                [sys.executable, "-c", command], cwd=tmp_path, capture_output=True
            ).returncode
            for command in commands
        ]

    assert any(try_imports()), "the cycle does no harm"
    cycles = CircularDependencyDetector(str(tmp_path)).analyze()
    assert [c.suggestion.fix_type for c in cycles] == fix_types

    (changed,) = cycles[0].suggestion.affected_files
    apply_suggestion(Path(changed), cycles[0].suggestion.code_example or "")

    assert try_imports() == [0] * len(modules)
    assert CircularDependencyDetector(str(tmp_path)).analyze() == []


def test_shortest_cycles_cover_every_edge() -> None:
    """Test a graph with far too many cycles to list all of them."""
    names = [f"n{i:02}" for i in range(25)]
    graph = nx.DiGraph((a, b) for a in names for b in names)
    graph.add_edge("n00", "outside")

    cycles = find_shortest_cycles(graph)

    assert len(cycles) == 25 * 24 / 2
    assert cycles[0] == ["n00", "n01"]
    ring = nx.DiGraph([("c", "a"), ("a", "b"), ("b", "c"), ("b", "a")])
    assert find_shortest_cycles(ring) == [["a", "b"], ["a", "b", "c"]]


class TestIntegration:
    """Integration tests for the full analysis workflow."""

    def test_full_workflow_with_circular_deps(self) -> None:
        """Test the complete workflow from scan to report."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "circular"

        # Create detector
        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)

        # Run analysis
        cycles = detector.analyze()

        # Verify results
        assert len(cycles) > 0

        # Generate reports
        text_report = detector.generate_report(cycles)
        assert text_report
        assert len(text_report) > 100

        # Check statistics
        stats = detector.get_statistics()
        assert stats["cycles_found"] == len(cycles)

    def test_full_workflow_without_circular_deps(self) -> None:
        """Test the complete workflow with clean code."""
        fixtures_path = Path(__file__).parent.parent / "fixtures" / "no_circular"

        detector = CircularDependencyDetector(str(fixtures_path), verbose=False)
        cycles = detector.analyze()

        assert len(cycles) == 0

        report = detector.generate_report(cycles)
        assert "No circular dependencies found" in report


@pytest.mark.unit
class TestModulePathConversion:
    """Unit tests for module path conversion utilities."""

    def test_module_path_with_nested_packages(self, tmp_path: Path) -> None:
        """Test module path conversion with deeply nested packages."""
        root = tmp_path / "src"
        root.mkdir()

        file_path = root / "a" / "b" / "c" / "module.py"
        file_path.parent.mkdir(parents=True)

        result = module_path_from_file(str(file_path), str(root))
        assert result == "a.b.c.module"

    def test_module_path_with_special_characters(self, tmp_path: Path) -> None:
        """Test handling of special characters in paths."""
        root = tmp_path
        file_path = root / "my_module.py"

        result = module_path_from_file(str(file_path), str(root))
        assert result == "my_module"
