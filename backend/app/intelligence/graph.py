"""Repository dependency graph.

Builds an in-memory graph from resolved edges, computes file-level
importance (PageRank centrality), module-level connectivity, and traces
endpoint execution flows (route -> handler -> service -> model).
"""

from collections import defaultdict, deque
from dataclasses import dataclass

DAMPING = 0.85
PAGERANK_ITERATIONS = 30
MAX_FLOW_DEPTH = 5


@dataclass
class RepositoryGraph:
    file_nodes: list[str]
    import_adjacency: dict[str, set[str]]          # file -> files it imports (resolved)
    reverse_adjacency: dict[str, set[str]]         # file -> files importing it
    external_imports: dict[str, set[str]]          # file -> external ids
    call_edges: list[dict]
    route_edges: list[dict]                        # endpoint -> handler symbol
    pagerank: dict[str, float]
    in_degree: dict[str, int]
    out_degree: dict[str, int]
    module_edges: dict[tuple[str, str], int]       # (module_a, module_b) -> weight

    def dependents_of(self, path: str) -> list[str]:
        return sorted(self.reverse_adjacency.get(path, set()))

    def dependencies_of(self, path: str) -> list[str]:
        return sorted(self.import_adjacency.get(path, set()))


def _module_of(path: str) -> str:
    parts = path.split("/")
    return parts[0] if len(parts) > 1 else "__root__"


def compute_pagerank(nodes: list[str], adjacency: dict[str, set[str]]) -> dict[str, float]:
    if not nodes:
        return {}

    ranks = {node: 1.0 / len(nodes) for node in nodes}
    outbound_count = {
        node: max(1, len(adjacency.get(node, set()))) for node in nodes
    }
    reverse: dict[str, set[str]] = defaultdict(set)
    for source, targets in adjacency.items():
        for target in targets:
            if target != source and target in ranks:
                reverse[target].add(source)

    for _ in range(PAGERANK_ITERATIONS):
        next_ranks = {}
        dangling_mass = sum(
            ranks[node] for node in nodes if not adjacency.get(node)
        ) / len(nodes)
        for node in nodes:
            inbound = sum(ranks[src] / outbound_count[src] for src in reverse[node])
            next_ranks[node] = (
                (1 - DAMPING) / len(nodes)
                + DAMPING * (inbound + dangling_mass)
            )
        ranks = next_ranks

    return ranks


def build_graph(
    file_paths: list[str],
    resolved_edges: list[dict],
    endpoints: list[dict],
) -> RepositoryGraph:
    path_set = set(file_paths)

    import_adjacency: dict[str, set[str]] = defaultdict(set)
    reverse_adjacency: dict[str, set[str]] = defaultdict(set)
    external_imports: dict[str, set[str]] = defaultdict(set)
    call_edges: list[dict] = []
    route_edges: list[dict] = []
    module_edges: dict[tuple[str, str], int] = defaultdict(int)

    for edge in resolved_edges:
        from_path = edge["from_path"]
        to_path = edge.get("to_path")

        if edge["type"] == "calls":
            if to_path and to_path != from_path:
                call_edges.append(edge)
            continue

        if to_path and to_path in path_set and to_path != from_path:
            import_adjacency[from_path].add(to_path)
            reverse_adjacency[to_path].add(from_path)
            module_edges[(_module_of(from_path), _module_of(to_path))] += 1
        elif edge.get("external_id"):
            external_imports[from_path].add(edge["external_id"])

    # Route -> handler edges: the endpoint's handler symbol lives in the same
    # file by construction; record it as a typed relationship.
    for endpoint in endpoints:
        handler = endpoint.get("handler")
        if not handler:
            continue
        route_edges.append(
            {
                "method": endpoint.get("method", "ANY"),
                "path": endpoint.get("path", ""),
                "file": endpoint.get("file"),
                "handler": handler,
                "framework": endpoint.get("framework"),
                "line": endpoint.get("line"),
            }
        )

    pagerank = compute_pagerank(list(path_set), import_adjacency)

    in_degree = {path: len(reverse_adjacency.get(path, set())) for path in file_paths}
    out_degree = {path: len(import_adjacency.get(path, set())) for path in file_paths}

    return RepositoryGraph(
        file_nodes=sorted(path_set),
        import_adjacency=dict(import_adjacency),
        reverse_adjacency=dict(reverse_adjacency),
        external_imports=dict(external_imports),
        call_edges=call_edges,
        route_edges=route_edges,
        pagerank=pagerank,
        in_degree=in_degree,
        out_degree=out_degree,
        module_edges=dict(module_edges),
    )


# =====================================================
# FLOW TRACING
# =====================================================

def trace_endpoint_flows(
    graph: RepositoryGraph,
    symbols_by_file: dict[str, list[dict]],
    model_files: set[str],
    max_flows: int = 40,
) -> list[dict]:
    """Reconstruct execution chains starting at each API endpoint.

    Example output step chain:
      routes/auth.py::login  ->  services/auth_service.py::login_user
      ->  models/user.py::User
    """
    calls_by_file_caller: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for edge in graph.call_edges:
        caller_symbol = (edge.get("symbol_from") or "").rsplit(".", 1)[-1]
        calls_by_file_caller[(edge["from_path"], caller_symbol)].append(edge)

    flows: list[dict] = []

    for route in graph.route_edges:
        entry_file = route["file"]
        handler = route["handler"]
        if not entry_file or not handler:
            continue

        steps: list[str] = [
            f"{entry_file}::{handler}"
        ]
        visited: set[tuple[str, str]] = {(entry_file, handler)}
        queue: deque[tuple[str, str, int]] = deque([(entry_file, handler, 0)])
        touched_model_files: set[str] = set()

        while queue:
            current_file, current_symbol, depth = queue.popleft()
            if depth >= MAX_FLOW_DEPTH:
                continue

            for edge in calls_by_file_caller.get((current_file, current_symbol), []):
                target_path = edge["to_path"]
                target_symbol = edge.get("symbol_to") or ""
                key = (target_path, target_symbol)
                if key in visited:
                    continue
                visited.add(key)
                steps.append(f"{target_path}::{target_symbol}")
                if target_path in model_files:
                    touched_model_files.add(target_path)
                queue.append((target_path, target_symbol, depth + 1))

        flows.append(
            {
                "method": route["method"],
                "path": route["path"],
                "entry_file": entry_file,
                "handler": handler,
                "framework": route.get("framework"),
                "steps": steps,
                "touches_models": sorted(touched_model_files),
            }
        )

    flows.sort(key=lambda flow: -len(flow["steps"]))
    return flows[:max_flows]


def build_module_connectivity(graph: RepositoryGraph) -> list[dict]:
    connections: list[dict] = []
    for (source_module, target_module), weight in graph.module_edges.items():
        if source_module == target_module:
            continue
        connections.append(
            {
                "from": source_module,
                "to": target_module,
                "weight": weight,
            }
        )
    connections.sort(key=lambda item: -item["weight"])
    return connections
