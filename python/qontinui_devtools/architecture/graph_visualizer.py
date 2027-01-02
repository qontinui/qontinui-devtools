"""Interactive dependency graph visualizer for code architecture."""

import ast
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import networkx as nx

from ..import_analysis.ast_utils import ProjectIndex, Symbol
from ..import_analysis.cycles import find_shortest_cycles


@dataclass
class GraphNode:
    """A node in the dependency graph."""

    id: str
    label: str
    node_type: str  # "module", "class", "function"
    metrics: dict[str, Any]  # Coupling, complexity, etc.
    color: str | None = None
    size: int | None = None
    package: str = ""  # For filtering by package

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return asdict(self)


@dataclass
class GraphEdge:
    """An edge in the dependency graph."""

    source: str
    target: str
    edge_type: str  # "imports", "inherits", "calls"
    weight: int = 1

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return asdict(self)


_Graph = tuple[dict[str, GraphNode], dict[tuple[str, str], GraphEdge]]


class DependencyGraphVisualizer:
    """Create visualizations of dependency graphs."""

    def __init__(self, verbose: bool = False) -> None:
        """Initialize the visualizer.

        Args:
            verbose: Whether to print progress messages
        """
        self.verbose = verbose
        self.graph = nx.DiGraph()

    def _log(self, message: str) -> None:
        """Log a message if verbose mode is enabled."""
        if self.verbose:
            print(f"[GraphVisualizer] {message}")

    def build_graph(
        self, path: str, level: str = "module"
    ) -> tuple[list[GraphNode], list[GraphEdge]]:
        """Build a dependency graph from a Python codebase.

        Args:
            path: Path to the codebase
            level: Level of detail - "module", "class", or "function"

        Returns:
            Tuple of (nodes, edges)
        """
        self._log(f"Building {level}-level graph from {path}")

        if not Path(path).exists():
            raise FileNotFoundError(f"Path not found: {path}")

        builders = {
            "module": self._build_module_graph,
            "class": self._build_class_graph,
            "function": self._build_function_graph,
        }
        if level not in builders:
            raise ValueError(
                f"Invalid level: {level}. Choose 'module', 'class', or 'function'"
            )

        index = ProjectIndex(path)
        self._log(f"Parsed {len(index.modules)} Python files")
        for error in index.errors.values():
            self._log(f"Not analyzed: {error}")

        node_map, edge_map = builders[level](index)
        # An edge from a node to itself, such as recursion, is no dependency
        nodes = list(node_map.values())
        edges = [
            edge for (source, target), edge in edge_map.items() if source != target
        ]
        self._calculate_node_metrics(nodes, edges)

        self._log(f"Built graph with {len(nodes)} nodes and {len(edges)} edges")
        return nodes, edges

    def _build_module_graph(self, index: ProjectIndex) -> _Graph:
        """Build a graph of the modules that import each other."""
        nodes: dict[str, GraphNode] = {}
        edges: dict[tuple[str, str], GraphEdge] = {}

        for module in index.modules.values():
            nodes[module.name] = GraphNode(
                id=module.name,
                label=module.name.split(".")[-1],
                node_type="module",
                metrics={"imports": len({item.module for item in module.imports})},
                package=module.name.rpartition(".")[0],
            )
            for target in index.get_dependencies(module):
                edges[module.name, target.name] = GraphEdge(
                    source=module.name, target=target.name, edge_type="imports"
                )

        return nodes, edges

    def _build_class_graph(self, index: ProjectIndex) -> _Graph:
        """Build a graph of the classes that extend each other."""
        nodes: dict[str, GraphNode] = {}
        edges: dict[tuple[str, str], GraphEdge] = {}

        for module in index.modules.values():
            for qualname, scope in module.code.classes.items():
                symbol = Symbol("class", module, qualname)
                class_id = self._get_id(symbol)
                methods = sum(
                    1
                    for item in ast.iter_child_nodes(scope.node)
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                )
                nodes[class_id] = GraphNode(
                    id=class_id,
                    label=qualname.split(".")[-1],
                    node_type="class",
                    metrics={"methods": methods},
                    package=module.name,
                )
                for base in index.get_base_classes(symbol):
                    if isinstance(base, Symbol):
                        base_id = self._get_id(base)
                        edges[class_id, base_id] = GraphEdge(
                            source=class_id, target=base_id, edge_type="inherits"
                        )

        return nodes, edges

    def _build_function_graph(self, index: ProjectIndex) -> _Graph:
        """Build a graph of the functions and methods that call each other.

        A call is known if its target is a function, a class (whose __init__ runs), or
        a method of self. Calls of other objects get no edge, since their type is not
        known.
        """
        nodes: dict[str, GraphNode] = {}
        edges: dict[tuple[str, str], GraphEdge] = {}

        for module in index.modules.values():
            called: dict[str, set[str]] = {}
            for call in module.code.calls:
                functions = call.scope.get_functions()
                if not functions:
                    continue
                caller_id = self._get_id(
                    Symbol("function", module, functions[0].qualname)
                )
                called.setdefault(caller_id, set()).add(ast.unparse(call.function))
                target = index.resolve_call(call)
                if target:
                    target_id = self._get_id(target)
                    edges[caller_id, target_id] = GraphEdge(
                        source=caller_id, target=target_id, edge_type="calls"
                    )
            for scope in module.code.functions:
                node = scope.node
                assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                function_id = self._get_id(Symbol("function", module, scope.qualname))
                nodes[function_id] = GraphNode(
                    id=function_id,
                    label=node.name,
                    node_type="function",
                    metrics={
                        "lines": (node.end_lineno or node.lineno) - node.lineno + 1,
                        "calls": len(called.get(function_id, ())),
                    },
                    package=module.name,
                )

        return nodes, edges

    @staticmethod
    def _get_id(symbol: Symbol) -> str:
        """Return the node ID of a class or function."""
        assert symbol.module
        return f"{symbol.module.name}.{symbol.qualname}"

    def _calculate_node_metrics(
        self, nodes: list[GraphNode], edges: list[GraphEdge]
    ) -> None:
        """Calculate metrics for nodes based on the graph structure."""
        # Build a networkx graph for analysis
        G = nx.DiGraph()
        for node in nodes:
            G.add_node(node.id)
        for edge in edges:
            G.add_edge(edge.source, edge.target)

        # Calculate metrics
        in_degrees = dict(G.in_degree())
        out_degrees = dict(G.out_degree())

        for node in nodes:
            node.metrics["in_degree"] = in_degrees.get(node.id, 0)
            node.metrics["out_degree"] = out_degrees.get(node.id, 0)
            node.metrics["total_degree"] = (
                node.metrics["in_degree"] + node.metrics["out_degree"]
            )

            # Set size based on importance (total degree)
            node.size = max(10, min(50, node.metrics["total_degree"] * 5))

    def detect_cycles(
        self, nodes: list[GraphNode], edges: list[GraphEdge]
    ) -> list[list[str]]:
        """Detect circular dependencies in the graph.

        Args:
            nodes: List of graph nodes
            edges: List of graph edges

        Returns:
            The shortest cycle through each edge that is part of a cycle, as a list of
            node IDs
        """
        G = nx.DiGraph()
        for node in nodes:
            G.add_node(node.id)
        for edge in edges:
            G.add_edge(edge.source, edge.target)

        return find_shortest_cycles(G)

    def visualize(
        self,
        nodes: list[GraphNode],
        edges: list[GraphEdge],
        output_path: str,
        format: str = "png",
        layout: str = "dot",
        highlight_cycles: bool = True,
        clusters: bool = False,
    ) -> None:
        """Create a visualization of the dependency graph.

        Args:
            nodes: List of graph nodes
            edges: List of graph edges
            output_path: Path to save the visualization
            format: Output format - "png", "svg", "pdf", or "html"
            layout: Layout algorithm - "dot", "neato", "fdp", "circo"
            highlight_cycles: Whether to highlight circular dependencies
            clusters: Whether to draw a box around each package, except in "html"
        """
        cycles = self.detect_cycles(nodes, edges) if highlight_cycles else []
        if format == "html":
            self.generate_html_interactive(nodes, edges, output_path, cycles)
        else:
            self._generate_static(
                nodes, edges, output_path, format, layout, cycles, clusters
            )

    def _generate_static(
        self,
        nodes: list[GraphNode],
        edges: list[GraphEdge],
        output_path: str,
        format: str,
        layout: str,
        cycles: list[list[str]],
        clusters: bool,
    ) -> None:
        """Generate a static visualization using graphviz."""
        try:
            import graphviz
        except ImportError as e:
            raise ImportError(
                "graphviz is required for static visualizations. "
                "Install it with: pip install graphviz"
            ) from e

        from .graphviz_gen import generate_dot

        # Generate DOT format
        dot_string = generate_dot(
            nodes,
            edges,
            title="Dependency Graph",
            rankdir="TB",
            cycles=cycles,
            clusters=clusters,
        )

        # Render using graphviz
        dot = graphviz.Source(dot_string, engine=layout)
        Path(output_path).write_bytes(dot.pipe(format=format))

        self._log(f"Saved {format} visualization to {output_path}")

    def generate_html_interactive(
        self,
        nodes: list[GraphNode],
        edges: list[GraphEdge],
        output_path: str,
        cycles: list[list[str]] | None = None,
    ) -> None:
        """Generate an interactive HTML visualization.

        Args:
            nodes: List of graph nodes
            edges: List of graph edges
            output_path: Path to save the HTML file
            cycles: Cycles to highlight in red
        """
        from .html_graph import generate_html_graph

        html_content = generate_html_graph(
            nodes, edges, title="Interactive Dependency Graph", cycles=cycles
        )

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)

        self._log(f"Saved interactive HTML to {output_path}")

    def apply_layout(
        self, nodes: list[GraphNode], edges: list[GraphEdge], layout: str
    ) -> dict[str, tuple[float, float]]:
        """Apply a layout algorithm to position nodes.

        Args:
            nodes: List of graph nodes
            edges: List of graph edges
            layout: Layout algorithm - "force", "hierarchical", "circular"

        Returns:
            Dictionary mapping node IDs to (x, y) positions
        """
        from .layouts import circular_layout, force_directed_layout, hierarchical_layout

        if layout == "force":
            return force_directed_layout(nodes, edges)
        elif layout == "hierarchical":
            return hierarchical_layout(nodes, edges)
        elif layout == "circular":
            return circular_layout(nodes, edges)
        else:
            raise ValueError(f"Unknown layout: {layout}")

    def export_json(
        self, nodes: list[GraphNode], edges: list[GraphEdge], output_path: str
    ) -> None:
        """Export the graph to JSON format.

        Args:
            nodes: List of graph nodes
            edges: List of graph edges
            output_path: Path to save the JSON file
        """
        data = {
            "nodes": [node.to_dict() for node in nodes],
            "edges": [edge.to_dict() for edge in edges],
        }

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

        self._log(f"Exported graph to {output_path}")
