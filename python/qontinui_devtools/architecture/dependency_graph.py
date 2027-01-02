"""Dependency graph builder for module coupling analysis."""

import os
from pathlib import Path

from ..import_analysis.ast_utils import ProjectIndex


class DependencyGraphBuilder:
    """Build and analyze module dependency graphs."""

    def __init__(self, verbose: bool = False) -> None:
        """Initialize the dependency graph builder.

        Args:
            verbose: If True, print progress information
        """
        self.verbose = verbose
        self.module_map: dict[str, str] = {}  # module name -> file path
        self.reverse_map: dict[str, str] = {}  # file path -> module name

    def build(self, root_path: str) -> dict[str, set[str]]:
        """Build dependency graph for all modules in the given path.

        Args:
            root_path: Root directory to analyze

        Returns:
            Dictionary mapping module paths to sets of imported module paths
        """
        root = Path(root_path).resolve()

        if not root.exists():
            raise ValueError(f"Path does not exist: {root_path}")

        if self.verbose:
            print(f"Scanning Python files in {root}...")

        index = ProjectIndex(str(root))
        for path in [*index.errors, *index.modules]:  # These win
            name = index.get_module_name(path)
            self.module_map[name] = path
            self.reverse_map[path] = name

        if self.verbose:
            print(f"Found {len(index.modules) + len(index.errors)} Python files")

        graph = {
            module.path: {target.path for target in index.get_dependencies(module)}
            for module in index.modules.values()
        }
        graph = {path: targets for path, targets in graph.items() if targets}

        if self.verbose:
            total_deps = sum(len(deps) for deps in graph.values())
            print(f"Built graph with {total_deps} dependencies")

        return graph

    def calculate_afferent_coupling(
        self, module: str, graph: dict[str, set[str]]
    ) -> int:
        """Calculate afferent coupling (Ca) - how many modules depend on this module.

        Args:
            module: Module path to analyze
            graph: Dependency graph

        Returns:
            Number of modules that depend on this module
        """
        count = 0
        for source, targets in graph.items():
            if module in targets and source != module:
                count += 1
        return count

    def calculate_efferent_coupling(
        self, module: str, graph: dict[str, set[str]]
    ) -> int:
        """Calculate efferent coupling (Ce) - how many modules this module depends on.

        Args:
            module: Module path to analyze
            graph: Dependency graph

        Returns:
            Number of modules this module depends on
        """
        return len(graph.get(module, set()))

    def get_all_modules(self, graph: dict[str, set[str]]) -> set[str]:
        """Get all unique module paths from the dependency graph.

        Args:
            graph: Dependency graph

        Returns:
            Set of all module paths
        """
        modules: set[str] = set(graph.keys())
        for targets in graph.values():
            modules.update(targets)
        return modules

    def find_cycles(self, graph: dict[str, set[str]]) -> list[list[str]]:
        """Find all cycles in the dependency graph.

        Args:
            graph: Dependency graph

        Returns:
            List of cycles, where each cycle is a list of module paths
        """
        cycles: list[list[str]] = []
        visited: set[str] = set()
        rec_stack: set[str] = set()
        path: list[str] = []

        def dfs(node: str) -> bool:
            visited.add(node)
            rec_stack.add(node)
            path.append(node)

            for neighbor in graph.get(node, set()):
                if neighbor not in visited:
                    if dfs(neighbor):
                        return True
                elif neighbor in rec_stack:
                    # Found a cycle
                    cycle_start = path.index(neighbor)
                    cycle = path[cycle_start:] + [neighbor]
                    cycles.append(cycle)

            path.pop()
            rec_stack.remove(node)
            return False

        for module in graph.keys():
            if module not in visited:
                dfs(module)

        return cycles

    def get_module_name(self, file_path: str) -> str:
        """Get the module name for a file path.

        Args:
            file_path: File path

        Returns:
            Module name
        """
        return self.reverse_map.get(file_path, os.path.basename(file_path))

    def calculate_fan_in_fan_out(
        self, module: str, graph: dict[str, set[str]]
    ) -> tuple[int, int]:
        """Calculate fan-in and fan-out for a module.

        Fan-in: Number of modules that call this module
        Fan-out: Number of modules this module calls

        Args:
            module: Module path to analyze
            graph: Dependency graph

        Returns:
            Tuple of (fan_in, fan_out)
        """
        fan_out = self.calculate_efferent_coupling(module, graph)
        fan_in = self.calculate_afferent_coupling(module, graph)
        return (fan_in, fan_out)
