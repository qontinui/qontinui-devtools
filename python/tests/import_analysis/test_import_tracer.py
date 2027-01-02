"""Comprehensive tests for the ImportTracer module.

This test suite verifies:
- Basic import tracking functionality
- Circular dependency detection
- Thread safety
- Import graph construction
- Report generation
"""

import builtins
import contextlib
import importlib
import importlib.util
import sys
import threading
import time
import types
import unittest
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

# Add tests directory to path to allow imports of fixtures
test_dir = Path(__file__).parent.parent
if str(test_dir) not in sys.path:
    sys.path.insert(0, str(test_dir))

# Also ensure we can import from fixtures
fixtures_dir = test_dir / "fixtures"
if str(fixtures_dir) not in sys.path:
    sys.path.insert(0, str(fixtures_dir))

from qontinui_devtools.import_analysis import (  # noqa: E402
    ImportEvent,
    ImportGraph,
    ImportTracer,
    import_tracer,
)


def forget(*modules: str) -> None:
    """Make the next import of these modules load them again."""
    for name in modules:
        sys.modules.pop(name, None)
        # "from . import module" takes this attribute before it looks for a module
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            vars(sys.modules[parent]).pop(child, None)


class TestImportEvent(unittest.TestCase):
    """Test the ImportEvent dataclass."""

    def test_create_import_event(self) -> None:
        """Test creating an ImportEvent."""
        event = ImportEvent(
            module_name="test_module",
            importer="main",
            timestamp=time.time(),
            thread_id=threading.get_ident(),
            stack_trace=["frame1", "frame2"],
        )

        self.assertEqual(event.module_name, "test_module")
        self.assertEqual(event.importer, "main")
        self.assertIsInstance(event.timestamp, float)
        self.assertIsInstance(event.thread_id, int)
        self.assertEqual(len(event.stack_trace), 2)

    def test_to_dict(self) -> None:
        """Test converting ImportEvent to dictionary."""
        event = ImportEvent(
            module_name="test_module",
            importer="main",
            timestamp=12345.67,
            thread_id=999,
            stack_trace=["frame"],
        )

        event_dict = event.to_dict()

        self.assertIsInstance(event_dict, dict)
        self.assertEqual(event_dict["module_name"], "test_module")
        self.assertEqual(event_dict["importer"], "main")
        self.assertEqual(event_dict["timestamp"], 12345.67)
        self.assertEqual(event_dict["thread_id"], 999)


class TestImportGraph(unittest.TestCase):
    """Test the ImportGraph class."""

    def setUp(self) -> None:
        """Set up test fixtures."""
        self.graph = ImportGraph()

    def test_add_import(self) -> None:
        """Test adding imports to the graph."""
        self.graph.add_import("module_a", "module_b")
        deps = self.graph.get_dependencies("module_a")
        self.assertIn("module_b", deps)

    def test_get_dependencies(self) -> None:
        """Test retrieving module dependencies."""
        self.graph.add_import("A", "B")
        self.graph.add_import("A", "C")

        deps = self.graph.get_dependencies("A")
        self.assertEqual(len(deps), 2)
        self.assertIn("B", deps)
        self.assertIn("C", deps)

    def test_get_dependencies_nonexistent(self) -> None:
        """Test getting dependencies of non-existent module."""
        deps = self.graph.get_dependencies("nonexistent")
        self.assertEqual(len(deps), 0)

    def test_simple_circular_dependency(self) -> None:
        """Test detecting simple A -> B -> A cycle."""
        self.graph.add_import("A", "B")
        self.graph.add_import("B", "A")

        cycles = self.graph.find_circular_paths()

        self.assertGreater(len(cycles), 0, "Should detect circular dependency")

        # Verify cycle contains both A and B
        found_cycle = False
        for cycle in cycles:
            if "A" in cycle and "B" in cycle:
                found_cycle = True
                break

        self.assertTrue(found_cycle, "Cycle should contain A and B")

    def test_three_node_cycle(self) -> None:
        """Test detecting A -> B -> C -> A cycle."""
        self.graph.add_import("A", "B")
        self.graph.add_import("B", "C")
        self.graph.add_import("C", "A")

        cycles = self.graph.find_circular_paths()

        self.assertGreater(len(cycles), 0, "Should detect circular dependency")

        # Verify cycle contains A, B, and C
        found_cycle = False
        for cycle in cycles:
            if "A" in cycle and "B" in cycle and "C" in cycle:
                found_cycle = True
                break

        self.assertTrue(found_cycle, "Cycle should contain A, B, and C")

    def test_no_circular_dependency(self) -> None:
        """Test that linear imports don't create false positives."""
        self.graph.add_import("A", "B")
        self.graph.add_import("B", "C")
        self.graph.add_import("C", "D")

        cycles = self.graph.find_circular_paths()

        self.assertEqual(len(cycles), 0, "Should not detect cycles in linear graph")

    def test_to_dict(self) -> None:
        """Test converting graph to dictionary."""
        self.graph.add_import("A", "B")
        self.graph.add_import("B", "C")

        graph_dict = self.graph.to_dict()

        self.assertIn("nodes", graph_dict)
        self.assertIn("edges", graph_dict)
        self.assertGreater(len(graph_dict["nodes"]), 0)
        self.assertGreater(len(graph_dict["edges"]), 0)

    def test_get_all_modules(self) -> None:
        """Test getting all modules in the graph."""
        self.graph.add_import("A", "B")
        self.graph.add_import("B", "C")

        modules = self.graph.get_all_modules()

        self.assertEqual(len(modules), 3)
        self.assertIn("A", modules)
        self.assertIn("B", modules)
        self.assertIn("C", modules)

    def test_thread_safety(self) -> None:
        """Test that graph is thread-safe."""

        def add_imports(start_idx: int) -> None:
            for i in range(start_idx, start_idx + 100):
                self.graph.add_import(f"module_{i}", f"module_{i + 1}")

        threads: list[Any] = []
        for i in range(5):
            thread = threading.Thread(target=add_imports, args=(i * 100,))
            threads.append(thread)
            thread.start()

        for thread in threads:
            thread.join()

        # Verify we got all modules
        modules = self.graph.get_all_modules()
        self.assertGreater(len(modules), 400)


class TestImportTracer(unittest.TestCase):
    """Test the ImportTracer context manager."""

    def test_context_manager(self) -> None:
        """Test that ImportTracer works as a context manager."""
        with ImportTracer() as tracer:
            self.assertIsInstance(tracer, ImportTracer)

        # Hook should be removed after exiting context
        self.assertFalse(tracer._installed)

    def test_track_simple_import(self) -> None:
        """Test tracking a simple module import."""
        # Remove module from sys.modules if it exists
        if "fixtures.simple_module" in sys.modules:
            del sys.modules["fixtures.simple_module"]

        with ImportTracer() as tracer:
            import fixtures.simple_module  # type: ignore[import-not-found]  # noqa: F401

        events = tracer.get_events()

        # Should have tracked the import
        module_names = [e.module_name for e in events]
        self.assertTrue(
            any("simple_module" in name for name in module_names),
            f"simple_module not found in: {module_names}",
        )

    def test_detect_circular_import_simple(self) -> None:
        """Test detecting simple circular dependency A <-> B."""
        forget("fixtures.circular_a", "fixtures.circular_b")

        with ImportTracer() as tracer:
            import fixtures.circular_a  # type: ignore[import-not-found]  # noqa: F401

        cycles = tracer.find_circular_dependencies()

        a, b = "fixtures.circular_a", "fixtures.circular_b"
        self.assertEqual(cycles, [[a, b, a]])

    def test_detect_circular_import_complex(self) -> None:
        """Test detecting complex three-way circular dependency C -> D -> E -> C."""
        forget("fixtures.circular_c", "fixtures.circular_d", "fixtures.circular_e")

        with ImportTracer() as tracer:
            import fixtures.circular_c  # type: ignore[import-not-found]  # noqa: F401

        cycles = tracer.find_circular_dependencies()

        c, d, e = (f"fixtures.circular_{name}" for name in "cde")
        self.assertEqual(cycles, [[c, d, e, c]])

    def test_generate_report(self) -> None:
        """Test generating a text report."""
        forget("fixtures.simple_module")

        with ImportTracer() as tracer:
            import fixtures.simple_module  # noqa: F401

        report = tracer.generate_report()

        self.assertIsInstance(report, str)
        self.assertIn("IMPORT TRACER REPORT", report)
        self.assertIn("Total imports tracked", report)

    def test_to_dict(self) -> None:
        """Test exporting tracer data to dictionary."""
        with ImportTracer() as tracer:
            pass  # Track some imports

        data = tracer.to_dict()

        self.assertIsInstance(data, dict)
        self.assertIn("events", data)
        self.assertIn("graph", data)
        self.assertIn("circular_dependencies", data)
        self.assertIn("start_time", data)

    def test_get_graph(self) -> None:
        """Test getting the import graph."""
        with ImportTracer() as tracer:
            pass

        graph = tracer.get_graph()

        self.assertIsInstance(graph, ImportGraph)

    def test_multiple_threads(self) -> None:
        """Test that import tracking works across multiple threads."""
        forget("fixtures.simple_module")

        events_collected: list[Any] = []

        def import_in_thread(tracer: Any) -> None:
            import fixtures.simple_module  # noqa: F401

            events_collected.extend(tracer.get_events())

        with ImportTracer() as tracer:
            threads: list[Any] = []
            for _ in range(3):
                thread = threading.Thread(target=import_in_thread, args=(tracer,))
                threads.append(thread)
                thread.start()

            for thread in threads:
                thread.join()

        # Should have tracked imports from multiple threads
        # One of the threads loads the module. The others find it loaded.
        names = [e.module_name for e in tracer.get_events()]
        self.assertEqual(names.count("fixtures.simple_module"), 1)
        self.assertNotIn(
            threading.get_ident(), {e.thread_id for e in tracer.get_events()}
        )

    def test_no_false_positives(self) -> None:
        """Test that linear imports don't trigger false circular dependency warnings."""
        forget("fixtures.simple_module")

        with ImportTracer() as tracer:
            import fixtures.simple_module  # noqa: F401

        cycles = tracer.find_circular_dependencies()

        # There should be no cycles for a simple module
        # (Note: There might be cycles in stdlib or other dependencies,
        # but not in our simple_module itself)
        simple_cycles = [
            c for c in cycles if any("simple_module" in node for node in c)
        ]

        self.assertEqual(
            len(simple_cycles),
            0,
            f"simple_module should not have circular dependencies: {simple_cycles}",
        )


class TestIntegration(unittest.TestCase):
    """Integration tests for the complete import analysis workflow."""

    def test_full_workflow(self) -> None:
        """Test the complete workflow: trace -> analyze -> report."""
        forget("fixtures.circular_a", "fixtures.circular_b")

        # Step 1: Trace imports
        with ImportTracer() as tracer:
            import fixtures.circular_a  # noqa: F401

        # Step 2: Analyze
        cycles = tracer.find_circular_dependencies()
        events = tracer.get_events()
        graph = tracer.get_graph()

        # Step 3: Generate report
        report = tracer.generate_report()
        data = tracer.to_dict()

        # Verify we got useful data
        a, b = "fixtures.circular_a", "fixtures.circular_b"
        self.assertEqual(
            # The package itself can be loaded already
            [
                (e.importer, e.module_name)
                for e in events
                if e.module_name != "fixtures"
            ],
            [(__name__, a), (a, b)],
        )
        self.assertEqual(graph.get_dependencies(b), {a})
        self.assertEqual(data["circular_dependencies"], cycles)
        self.assertIn(a, report)

    def test_report_shows_circular_dependencies(self) -> None:
        """Test that report clearly shows circular dependencies."""
        forget("fixtures.circular_a", "fixtures.circular_b")

        with ImportTracer() as tracer:
            import fixtures.circular_a  # noqa: F401

        report = tracer.generate_report()

        self.assertIn("CIRCULAR DEPENDENCIES DETECTED!", report)
        self.assertIn(
            "1. fixtures.circular_a -> fixtures.circular_b -> fixtures.circular_a",
            report,
        )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Return a function that writes modules, which are forgotten after the test."""
    monkeypatch.syspath_prepend(str(tmp_path))
    before = set(sys.modules)

    def write(**files: str) -> None:
        for name, source in files.items():
            path = tmp_path / (name.replace("__", "/", 1) + ".py")
            path.parent.mkdir(exist_ok=True)
            path.write_text(source)
        importlib.invalidate_caches()

    yield write
    for name in set(sys.modules) - before:
        if getattr(sys.modules[name], "__file__", "").startswith(str(tmp_path)):
            del sys.modules[name]


def edges(tracer: ImportTracer, prefix: str) -> set[tuple[str, str]]:
    """Return the edges between modules whose name has a prefix."""
    return {
        (edge["source"], edge["target"])
        for edge in tracer.get_graph().to_dict()["edges"]
        if edge["source"].startswith(prefix) and edge["target"].startswith(prefix)
    }


def test_cycle_that_makes_the_import_fail() -> None:
    """Test that the import closing the cycle is recorded although it fails."""
    a, b, c = (f"fixtures.circular.module_{name}" for name in "abc")
    forget(a, b, c)

    with ImportTracer() as tracer, pytest.raises(ImportError, match="partially"):
        importlib.import_module(a)

    assert tracer.find_circular_dependencies() == [[a, b, c, a]]


@pytest.mark.parametrize(
    "statement",
    [
        "from . import VALUE",
        "from trpkg import VALUE",
        "import trpkg",
        "from .missing import x",
    ],
)
def test_import_of_the_unfinished_parent_package(project: Any, statement: str) -> None:
    """Test that only an explicit import of the parent package closes a cycle."""
    project(
        trpkg____init__="VALUE = 1\nfrom . import first\n",
        trpkg__first="from . import second\nfrom trpkg.second import X\n",
        trpkg__second=f"X = 1\ntry:\n    {statement}\nexcept ImportError:\n    pass\n",
    )
    with ImportTracer() as tracer:
        importlib.import_module("trpkg")

    expected = {("trpkg", "trpkg.first"), ("trpkg.first", "trpkg.second")}
    if "missing" in statement:
        expected.add(("trpkg.second", "trpkg.missing"))
    else:
        expected.add(("trpkg.second", "trpkg"))
    assert edges(tracer, "trpkg") == expected
    assert bool(tracer.find_circular_dependencies()) == ("missing" not in statement)


def test_attribute_of_a_package_precedes_its_submodule(project: Any) -> None:
    """Test that a function is not taken for the unfinished submodule of its name."""
    project(
        trattr____init__="def run(): pass\nfrom . import first\n",
        trattr__first="from . import run\n",
    )
    with ImportTracer() as tracer:
        importlib.import_module("trattr")

    assert ("trattr.first", "trattr") in edges(tracer, "trattr")


def test_finished_module_closes_no_cycle(project: Any) -> None:
    """Test that a later import inside a function is not reported as a cycle."""
    project(
        trlate_a="def load():\n    import trlate_b\n",
        trlate_b="import trlate_a\n",
    )
    with ImportTracer() as tracer:
        importlib.import_module("trlate_a").load()

    assert edges(tracer, "trlate") == {("trlate_a", "trlate_b")}
    assert tracer.find_circular_dependencies() == []


@pytest.mark.parametrize("statement", ["import trlink_y", "from trlink_y import V"])
def test_cycle_through_a_module_that_was_loaded_before(
    project: Any, statement: str
) -> None:
    """Test that a function of a loaded module can be part of a cycle."""
    project(
        trlink_r="import trlink_h\nimport trlink_y\n",
        trlink_h="def load():\n    import trlink_x\n",
        trlink_y="import trlink_h\ntrlink_h.load()\nV = 1\n",
        trlink_x=f"{statement}\n",
    )
    fails = "from" in statement
    with (
        ImportTracer() as tracer,
        pytest.raises(ImportError) if fails else contextlib.nullcontext(),
    ):
        importlib.import_module("trlink_r")

    y, h, x = "trlink_y", "trlink_h", "trlink_x"
    assert tracer.find_circular_dependencies() == [[y, h, x, y]]
    assert {(y, h), (h, x), (x, y)} <= {
        (edge["source"], edge["target"])
        for edge in tracer.get_all_imports().to_dict()["edges"]
    }


def test_later_import_does_not_lead_to_an_earlier_one(
    project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test a chain back to the importer that did not exist at the import."""
    project(
        trhook_y="import sys\nsys.trhook()\nimport trhook_x\n",
        trhook_x="import trhook_y\n",
    )
    monkeypatch.setattr(sys, "trhook", lambda: __import__("trhook_x"), raising=False)
    with ImportTracer() as tracer:
        importlib.import_module("trhook_y")

    y, x = "trhook_y", "trhook_x"
    assert tracer.get_all_imports().find_path(y, x) == [y, x]
    assert edges(tracer, "trhook") == {(x, y)}
    assert tracer.find_circular_dependencies() == []


def test_module_that_another_thread_removes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that the traced import does not fail if a module vanishes meanwhile."""

    class Modules(dict[str, object]):
        def __contains__(self, name: object) -> bool:
            return self.pop(name, None) is not None  # type: ignore[call-overload]

    modules = Modules(late=types.ModuleType("late"))
    monkeypatch.setattr(import_tracer, "sys", types.SimpleNamespace(modules=modules))

    found = import_tracer._find_imports("late", {"__name__": "first"}, (), 0)

    assert list(found) == []


def test_looking_for_a_module_is_not_an_import(project: Any) -> None:
    """Test that importlib.util.find_spec() records nothing."""
    project(trprobe="")
    with ImportTracer() as tracer:
        assert importlib.util.find_spec("trprobe")

    assert tracer.get_events() == []


def test_import_is_restored_after_an_exception() -> None:
    """Test that a failing import inside the tracer leaves nothing behind."""
    original, finders = builtins.__import__, list(sys.meta_path)

    with pytest.raises(ModuleNotFoundError), ImportTracer():
        assert builtins.__import__ is not original
        import no_such_module_at_all  # type: ignore[import-not-found]  # noqa: F401

    assert builtins.__import__ is original
    assert sys.meta_path == finders


@pytest.mark.parametrize("first_to_end", [0, 1])
def test_import_is_restored_by_the_last_tracer(first_to_end: int, project: Any) -> None:
    """Test two tracers at a time that end in either order."""
    project(trtwo_a="import trtwo_b\n", trtwo_b="import trtwo_a\n")
    original = builtins.__import__
    tracers = [ImportTracer(), ImportTracer()]
    for tracer in tracers:
        tracer.__enter__()
    tracers.pop(first_to_end).__exit__(None, None, None)
    importlib.import_module("trtwo_a")
    (last,) = tracers
    last.__exit__(None, None, None)

    assert last.find_circular_dependencies() == [["trtwo_a", "trtwo_b", "trtwo_a"]]
    assert builtins.__import__ is original


def test_replacement_by_other_code_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test a second tool that replaces __import__ and ends after the tracer."""
    original = builtins.__import__
    with ImportTracer() as first:
        traced = builtins.__import__

        def other(*args: Any, **kwargs: Any) -> Any:
            return traced(*args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", other)
    assert builtins.__import__ is other
    monkeypatch.undo()  # The other tool puts the tracer's function back

    with ImportTracer():
        import json  # noqa: F401
    assert builtins.__import__ is original
    assert first._installed is False


def test_threads_keep_their_own_importers(project: Any) -> None:
    """Test that a module loaded by another thread is not added to the traced one."""
    project(
        trthread_main="import trthread_sync\ntrthread_sync.meet()\n",
        trthread_other="import trthread_sync\ntrthread_sync.meet()\nimport trthread_leaf\n",
        trthread_sync="import threading\nmeet = threading.Barrier(2, timeout=30).wait\n",
        trthread_leaf="",
    )
    importlib.import_module("trthread_sync")
    with ImportTracer() as tracer:
        other = threading.Thread(target=lambda: __import__("trthread_other"))
        other.start()
        importlib.import_module("trthread_main")
        other.join()

    assert edges(tracer, "trthread") == {("trthread_other", "trthread_leaf")}
    threads = {e.module_name: e.thread_id for e in tracer.get_events()}
    assert threads["trthread_main"] == threading.get_ident()
    assert threads["trthread_leaf"] == threads["trthread_other"] == other.ident


def test_warning_names_the_importing_line(project: Any) -> None:
    """Test that the stack level of a warning is the same as without a tracer."""
    project(
        trwarn="import warnings\nwarnings.warn('old', DeprecationWarning, stacklevel=2)\n",
        trwarned="import sys\n\nimport trwarn\n",
    )
    with ImportTracer(), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        user = importlib.import_module("trwarned")

    found = [(w.filename, w.lineno) for w in caught if str(w.message) == "old"]
    assert found == [(user.__file__, 3)]


def test_names_of_a_lazy_module_are_not_asked_for(project: Any) -> None:
    """Test that a module that creates names on demand is asked for the same names."""
    project(
        trlazy="asked = []\n\n\ndef __getattr__(name):\n"
        "    asked.append(name)\n    raise AttributeError(name)\n",
        truser="import trlazy\nfrom trlazy import asked\n"
        "try:\n    from trlazy import value\nexcept ImportError:\n    pass\n",
    )
    asked = []
    for context in (contextlib.nullcontext(), ImportTracer()):
        forget("trlazy", "truser")
        with context:
            asked.append(importlib.import_module("truser").asked)

    assert "value" in asked[0]
    assert asked[0] == asked[1]


def run_tests() -> Any:
    """Run all tests and return results."""
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return result


if __name__ == "__main__":
    unittest.main()
