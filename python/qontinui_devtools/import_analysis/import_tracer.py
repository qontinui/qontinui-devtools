"""
Import tracer to detect circular dependencies and import deadlocks.

This module provides tools to hook into Python's import system and trace
import chains in real-time, detecting circular dependencies that can cause
freezes or deadlocks.
"""

import builtins
import importlib.util
import sys
import threading
import time
import traceback
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from types import FrameType, ModuleType
from typing import Any


@dataclass
class ImportEvent:
    """Record of a single import event.

    Attributes:
        module_name: Name of the module being imported
        importer: Name of the module that triggered the import (None for top-level)
        timestamp: Unix timestamp when import occurred
        thread_id: ID of the thread that performed the import
        stack_trace: List of formatted stack frames
    """

    module_name: str
    importer: str | None
    timestamp: float
    thread_id: int
    stack_trace: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary representation."""
        return {
            "module_name": self.module_name,
            "importer": self.importer,
            "timestamp": self.timestamp,
            "thread_id": self.thread_id,
            "stack_trace": self.stack_trace,
        }


class ImportGraph:
    """Graph representing module import relationships.

    This class maintains a directed graph where edges represent import
    relationships (A imports B means A -> B edge).
    """

    def __init__(self) -> None:
        """Initialize empty import graph."""
        self._graph: dict[str, set[str]] = defaultdict(set)
        # Reentrant, since a finalizer that imports can run while the lock is held
        self._lock = threading.RLock()

    def add_import(self, importer: str, imported: str) -> None:
        """Add an import relationship to the graph.

        Args:
            importer: Module doing the importing
            imported: Module being imported
        """
        with self._lock:
            self._graph[importer].add(imported)
            # Ensure imported module exists in graph even if it imports nothing
            if imported not in self._graph:
                self._graph[imported] = set()

    def get_dependencies(self, module: str) -> set[str]:
        """Get direct dependencies of a module.

        Args:
            module: Module name to query

        Returns:
            Set of module names that this module imports
        """
        with self._lock:
            return self._graph.get(module, set()).copy()

    def restrict(self, modules: set[str]) -> "ImportGraph":
        """Return the part of the graph that lies between some modules.

        Args:
            modules: The modules to keep, also those without any import

        Returns:
            A new graph
        """
        part = ImportGraph()
        for module in modules:
            part._graph[module] = self.get_dependencies(module) & modules
        return part

    def get_distances(self, module: str) -> dict[str, int]:
        """Return how many imports lie at least between a module and each other one.

        Importing a submodule loads its packages as well, so these are as near as it.

        Args:
            module: The module to start from

        Returns:
            The number of imports for each module that can be reached
        """
        distances: dict[str, int] = {}
        nearest = {module}
        distance = 0
        while nearest:
            for name in list(nearest):
                parts = name.split(".")
                nearest.update(".".join(parts[:end]) for end in range(1, len(parts)))
            nearest -= distances.keys()
            distances.update(dict.fromkeys(nearest, distance))
            nearest = {item for name in nearest for item in self.get_dependencies(name)}
            distance += 1
        return distances

    def find_path(self, start: str, end: str) -> list[str] | None:
        """Find a shortest chain of imports from one module to another.

        Args:
            start: The module that begins the chain
            end: The module that it leads to

        Returns:
            The modules from start to end, or None if there is no chain
        """
        previous = {start: start}
        queue = deque([start])
        while queue:
            module = queue.popleft()
            if module == end:
                path = [end]
                while path[-1] != start:
                    path.append(previous[path[-1]])
                return path[::-1]
            # Sorted, so that the choice between equally short chains is stable
            for name in sorted(self.get_dependencies(module) - previous.keys()):
                previous[name] = module
                queue.append(name)
        return None

    def find_circular_paths(self) -> list[list[str]]:
        """Find all circular import paths using depth-first search.

        Returns:
            List of circular paths, where each path is a list of module names
            forming a cycle.
        """
        with self._lock:
            graph_copy = {k: v.copy() for k, v in self._graph.items()}

        cycles: list[Any] = []
        visited = set()
        rec_stack: list[Any] = []

        def dfs(node: str) -> None:
            """Depth-first search to detect cycles."""
            if node in rec_stack:
                # Found a cycle - extract it
                cycle_start = rec_stack.index(node)
                cycle = rec_stack[cycle_start:] + [node]
                cycles.append(cycle)
                return

            if node in visited:
                return

            visited.add(node)
            rec_stack.append(node)

            for neighbor in graph_copy.get(node, []):
                dfs(neighbor)

            rec_stack.pop()

        # Check all nodes as potential cycle starting points
        for node in graph_copy:
            if node not in visited:
                dfs(node)

        return cycles

    def to_dict(self) -> dict[str, Any]:
        """Convert graph to dictionary representation.

        Returns:
            Dictionary with 'nodes' and 'edges' lists
        """
        with self._lock:
            nodes = list(self._graph.keys())
            edges: list[Any] = []
            for source, targets in self._graph.items():
                for target in targets:
                    edges.append({"source": source, "target": target})

        return {
            "nodes": nodes,
            "edges": edges,
        }

    def get_all_modules(self) -> set[str]:
        """Get all modules in the graph.

        Returns:
            Set of all module names
        """
        with self._lock:
            return set(self._graph.keys())


# Frames that carry out an import on behalf of the module that asked for it
_IMPORT_MACHINERY = {
    __name__,
    "importlib",
    "importlib._bootstrap",
    "importlib._bootstrap_external",
    "importlib.util",
}


def _find_importer(frame: FrameType | None) -> str | None:
    """Return the name of the module whose code runs the import, or None for a script."""
    while frame:
        name = frame.f_globals.get("__name__")
        if name == "__main__":
            return None
        if isinstance(name, str) and name not in _IMPORT_MACHINERY:
            return name
        frame = frame.f_back
    return None


def _namespace(module: object) -> dict[str, Any] | None:
    """Return the names of a module without running code of a lazy module."""
    if not isinstance(module, ModuleType):
        return None
    namespace: dict[str, Any] = object.__getattribute__(module, "__dict__")
    return namespace


def _is_initializing(module: object) -> bool:
    """Tell whether the code of a module is still running for its import."""
    spec = (_namespace(module) or {}).get("__spec__")
    return bool(getattr(spec, "_initializing", False))


def _find_imports(
    name: object, importing: object, fromlist: object, level: object
) -> Iterator[tuple[str, str, bool]]:
    """Yield (importer, module, is_unfinished) for the modules an import statement gets.

    An unfinished module is only half-loaded, so the import closes a cycle. Python takes
    modules that it knows from sys.modules, so no finder sees these imports. Those that
    run after the importer was loaded are left out, unless the module is unfinished.

    Args:
        name: The name given to __import__
        importing: The global names of the importing module
        fromlist: The imported names, for a 'from' import
        level: The number of leading dots
    """
    if not (isinstance(name, str) and isinstance(importing, dict)):
        return
    importer = importing.get("__name__")
    if not isinstance(importer, str) or importer == "__main__":
        return
    if isinstance(level, int) and level > 0:
        package = importing.get("__package__")
        if not isinstance(package, str):
            package = (
                importer if "__path__" in importing else importer.rpartition(".")[0]
            )
        try:
            name = importlib.util.resolve_name("." * level + name, package)
        except ImportError:
            return

    targets = {name}
    if isinstance(fromlist, list | tuple) and fromlist:
        namespace = _namespace(sys.modules.get(name)) or {}
        targets.clear()
        for item in fromlist:
            # A package's attribute has precedence over its submodule
            submodule = sys.modules.get(f"{name}.{item}")
            is_submodule = submodule is not None and (
                namespace.get(item, submodule) is submodule
            )
            targets.add(f"{name}.{item}" if is_submodule else name)

    for target in targets:
        module = sys.modules.get(target)  # Another thread can remove it at any time
        if target != importer and module is not None:
            is_unfinished = _is_initializing(module)
            if is_unfinished or _is_initializing(sys.modules.get(importer)):
                yield importer, target, is_unfinished


class _ImportObserver:
    """Replaces builtins.__import__ while at least one tracer runs.

    All tracers share one replacement, so that they can end in any order.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tracers: tuple[ImportTracer, ...] = ()
        self._original: Callable[..., Any] = builtins.__import__
        self._replacement: Callable[..., Any] | None = None

    def add(self, tracer: "ImportTracer") -> None:
        """Report import statements to a tracer."""
        with self._lock:
            self._tracers += (tracer,)
            # Still installed if other code put it back after the last tracer ended
            if len(self._tracers) == 1 and builtins.__import__ is not self._replacement:
                self._original = builtins.__import__
                self._replacement = self._create_replacement(self._original)
                builtins.__import__ = self._replacement

    def remove(self, tracer: "ImportTracer") -> None:
        """Stop reporting to a tracer. Restore __import__ after the last one."""
        with self._lock:
            self._tracers = tuple(t for t in self._tracers if t is not tracer)
            # Other code may have replaced __import__ since. Ours then only passes on.
            if not self._tracers and builtins.__import__ is self._replacement:
                builtins.__import__ = self._original
                self._replacement = None

    def _create_replacement(self, original: Callable[..., Any]) -> Callable[..., Any]:
        def traced_import(
            name: Any,
            globals: Any = None,
            locals: Any = None,
            fromlist: Any = (),
            level: Any = 0,
        ) -> Any:
            try:
                return original(name, globals, locals, fromlist, level)
            finally:
                if self._tracers:
                    for importer, module, is_unfinished in _find_imports(
                        name, globals, fromlist, level
                    ):
                        for tracer in self._tracers:
                            tracer._all_imports.add_import(importer, module)
                            if is_unfinished:
                                tracer._graph.add_import(importer, module)
                                tracer._record_cycle(importer, module)

        # The warnings module leaves frames of the import system out of its stack level.
        # It knows them by the file name.
        traced_import.__code__ = traced_import.__code__.replace(
            co_filename="<importlib._bootstrap, traced>"
        )
        return traced_import


_observer = _ImportObserver()


class ImportHook:
    """Meta path finder that records the modules that are loaded.

    It is installed in sys.meta_path and never finds anything itself.
    """

    def __init__(self, tracer: "ImportTracer") -> None:
        """Initialize the import hook.

        Args:
            tracer: The ImportTracer instance to report events to
        """
        self.tracer = tracer

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> None:
        """Record the import of a module that is not loaded yet.

        Args:
            fullname: Fully qualified name of the module
            path: Import path
            target: Target module (for package reloads)

        Returns:
            None (we don't actually handle the import, just observe it)
        """
        search = sys._getframe(1)
        if (
            search.f_back
            and search.f_back.f_globals.get("__name__") == "importlib.util"
        ):
            return None  # importlib.util.find_spec() only looks for the module

        # Get stack trace
        stack = traceback.format_stack()
        # Filter out internal import machinery
        filtered_stack = [
            frame
            for frame in stack
            if "importlib" not in frame and "import_tracer.py" not in frame
        ]

        # Record the import event
        event = ImportEvent(
            module_name=fullname,
            importer=_find_importer(search),
            timestamp=time.time(),
            thread_id=threading.get_ident(),
            stack_trace=filtered_stack[-5:],  # Keep last 5 frames for context
        )

        self.tracer._record_event(event)

        # Return None so other import hooks/finders handle the actual import
        return None


class ImportTracer:
    """Context manager to trace Python imports in real-time.

    This class hooks into Python's import system to record every module that is
    loaded, build an import graph, and detect circular dependencies. Events cover the
    first import of a module. The graph also has the imports that get a module whose
    own code has not finished, which are those that close a cycle. Only import
    statements show these. A cycle that importlib.import_module() closes is not found:
    a replacement of it would stay in the modules that import it by name.

    Imports of all threads are recorded, each under the module that runs it.

    Example:
        >>> with ImportTracer() as tracer:
        ...     import some_module
        >>> cycles = tracer.find_circular_dependencies()
        >>> if cycles:
        ...     print(f"Found {len(cycles)} circular dependencies!")
    """

    def __init__(self) -> None:
        """Initialize the import tracer."""
        self._events: list[ImportEvent] = []
        self._graph = ImportGraph()
        self._all_imports = ImportGraph()
        self._cycles: dict[frozenset[tuple[str, str]], list[str]] = {}
        self._lock = threading.RLock()
        self._hook: ImportHook | None = None
        self._start_time: float | None = None
        self._installed = False

    def __enter__(self) -> "ImportTracer":
        """Install the import hook when entering context.

        Returns:
            Self for use in with statement
        """
        self._start_time = time.time()
        self._hook = ImportHook(self)
        sys.meta_path.insert(0, self._hook)
        _observer.add(self)
        self._installed = True
        return self

    def __exit__(self, *args: Any) -> None:
        """Remove the import hook when exiting context.

        Args:
            *args: Exception information (ignored)
        """
        if self._hook and self._installed:
            _observer.remove(self)
            try:
                sys.meta_path.remove(self._hook)
            except ValueError:
                # Already removed
                pass
            self._installed = False

    def _record_event(self, event: ImportEvent) -> None:
        """Record an import event (called by ImportHook).

        Args:
            event: The import event to record
        """
        with self._lock:
            self._events.append(event)

            # Update graph if we know the importer
            if event.importer:
                self._graph.add_import(event.importer, event.module_name)
                self._all_imports.add_import(event.importer, event.module_name)

    def _record_cycle(self, importer: str, module: str) -> None:
        """Record the cycle that the import of an unfinished module closes.

        Only the imports up to now can have led to this one, so later ones do not count.

        Args:
            importer: The importing module
            module: The module that is only half-loaded
        """
        path = self._all_imports.find_path(module, importer)
        if path:
            cycle = [*path, module]
            with self._lock:
                self._cycles.setdefault(frozenset(pairwise(cycle)), cycle)

    def get_events(self) -> list[ImportEvent]:
        """Get all recorded import events.

        Returns:
            List of ImportEvent objects in chronological order
        """
        with self._lock:
            return self._events.copy()

    def get_all_imports(self) -> ImportGraph:
        """Get a graph that also has the imports of modules that were loaded already.

        Imports that run after the importing module was loaded are only in it if they
        are in get_graph() too.

        Returns:
            ImportGraph instance
        """
        return self._all_imports

    def get_graph(self) -> ImportGraph:
        """Get the graph of first imports, and of those that close a cycle.

        Returns:
            ImportGraph instance
        """
        return self._graph

    def find_circular_dependencies(self) -> list[list[str]]:
        """Find the circular imports, in which a module got one that was half-loaded.

        Their imports are all in get_all_imports(), but not always in get_graph().

        Returns:
            List of circular paths, where each path is a list of module names
            forming a cycle (e.g., ['A', 'B', 'C', 'A']). It starts at the module that
            was half-loaded, and is the shortest for the import that closes it.
        """
        with self._lock:
            return [cycle.copy() for cycle in self._cycles.values()]

    def generate_report(self) -> str:
        """Generate a human-readable report of import activity.

        Returns:
            Formatted string report
        """
        lines: list[Any] = []
        lines.append("=" * 80)
        lines.append("IMPORT TRACER REPORT")
        lines.append("=" * 80)

        if self._start_time:
            duration = time.time() - self._start_time
            lines.append(f"Duration: {duration:.2f}s")

        events = self.get_events()
        lines.append(f"Total imports tracked: {len(events)}")
        lines.append("")

        # Group by thread
        thread_groups = defaultdict(list)
        for event in events:
            thread_groups[event.thread_id].append(event)

        lines.append(f"Threads involved: {len(thread_groups)}")
        lines.append("")

        # Find circular dependencies
        cycles = self.find_circular_dependencies()
        if cycles:
            lines.append("CIRCULAR DEPENDENCIES DETECTED!")
            lines.append("-" * 80)
            for i, cycle in enumerate(cycles, 1):
                cycle_str = " -> ".join(cycle)
                lines.append(f"{i}. {cycle_str}")
            lines.append("")
        else:
            lines.append("No circular dependencies detected.")
            lines.append("")

        # Top imported modules
        import_counts: defaultdict[str, int] = defaultdict(int)
        for event in events:
            import_counts[event.module_name] += 1

        if import_counts:
            lines.append("Most imported modules:")
            lines.append("-" * 80)
            top_imports = sorted(
                import_counts.items(), key=lambda x: x[1], reverse=True
            )[:10]
            for module, count in top_imports:
                lines.append(f"  {module}: {count} time(s)")
            lines.append("")

        # Import timeline (first 20 events)
        if events:
            lines.append("Import timeline (first 20):")
            lines.append("-" * 80)
            for event in events[:20]:
                importer_str = event.importer or "<top-level>"
                lines.append(f"  {importer_str} -> {event.module_name}")
            if len(events) > 20:
                lines.append(f"  ... and {len(events) - 20} more")
            lines.append("")

        lines.append("=" * 80)
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """Export all data to dictionary format.

        Returns:
            Dictionary containing events, graph, and metadata
        """
        return {
            "start_time": self._start_time,
            "duration": time.time() - self._start_time if self._start_time else None,
            "events": [event.to_dict() for event in self.get_events()],
            "graph": self._graph.to_dict(),
            "circular_dependencies": self.find_circular_dependencies(),
        }
