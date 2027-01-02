"""Finds the cycles of a dependency graph."""

from collections import deque

import networkx as nx


def find_shortest_cycles(graph: nx.DiGraph) -> list[list[str]]:
    """Return the shortest cycle through each edge that is part of a cycle.

    The number of all cycles grows exponentially with the edges, so a large package
    could not be analyzed. These cycles cover every edge that has to be looked at.

    Args:
        graph: A graph whose nodes are strings. Edges from a node to itself are ignored.

    Returns:
        Cycles without repeated nodes, each starting at its first node in alphabetical
        order. Shorter cycles come first.
    """
    cycles: set[tuple[str, ...]] = set()
    for component in nx.strongly_connected_components(graph):
        if len(component) == 1:
            continue
        # Sorted, so that the choice between cycles of equal length is stable
        ordered: nx.DiGraph = nx.DiGraph()
        ordered.add_nodes_from(sorted(component))
        ordered.add_edges_from(sorted(graph.subgraph(component).edges()))
        for node in ordered:
            # Only the predecessors: a path for each node would be slow for long cycles
            previous = {node: node}
            queue = deque([node])
            while queue:
                current = queue.popleft()
                for following in ordered.successors(current):
                    if following not in previous:
                        previous[following] = current
                        queue.append(following)
            for last in ordered.predecessors(node):
                if last != node:
                    path = [last]
                    while path[-1] != node:
                        path.append(previous[path[-1]])
                    path.reverse()
                    start = path.index(min(path))
                    cycles.add((*path[start:], *path[:start]))
    return [list(cycle) for cycle in sorted(cycles, key=lambda c: (len(c), c))]
