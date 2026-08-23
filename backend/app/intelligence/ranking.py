"""File importance ranking v2.

Same weighted-signal philosophy as the original scorer, but now fed by the
RESOLVED dependency graph (real in-degrees and PageRank centrality) instead
of unresolvable raw import strings — which previously made those signals
effectively zero.
"""

from app.intelligence.graph import RepositoryGraph

WEIGHTS = {
    "entry_point": 0.18,
    "dependent_count": 0.15,
    "centrality": 0.12,
    "api_involvement": 0.14,
    "database_involvement": 0.10,
    "complexity": 0.06,
    "path_relevance": 0.10,
    "config_importance": 0.05,
    "documentation": 0.05,
    "dependency_count": 0.05,
}

ROLE_RELEVANCE = {
    "entry_point": 1.0,
    "route": 1.0,
    "controller": 1.0,
    "service": 0.95,
    "model": 0.9,
    "middleware": 0.85,
    "component": 0.6,
    "config": 0.5,
    "cicd": 0.4,
    "documentation": 0.3,
    "util": 0.35,
    "source": 0.45,
}

CRITICAL_CONFIG_FILES = {
    "package.json", "requirements.txt", "pyproject.toml", "go.mod",
    "pom.xml", "build.gradle", "cargo.toml",
}
SECONDARY_CONFIG_FILES = {
    "tsconfig.json", "webpack.config.js", "vite.config.js", "vite.config.ts",
    "next.config.js", ".env.example",
}


def rank_files(
    records: list[dict],
    graph: RepositoryGraph,
) -> list[dict]:
    """records: normalized file records enriched with parsed facts:
    symbol_count, has_endpoints, defines_db_models, line_count."""
    if not records:
        return []

    max_pagerank = max(graph.pagerank.values()) or 1.0
    max_dependents = max(graph.in_degree.values()) or 1
    max_dependencies = max(graph.out_degree.values()) or 1
    max_symbols = max((r.get("symbol_count") or 0) for r in records) or 1

    scored: list[dict] = []

    for record in records:
        path = record["path"]
        role = record.get("role", "source")
        filename = path.rsplit("/", 1)[-1].lower()

        is_test = bool(record.get("is_test"))
        is_generated = bool(record.get("is_generated"))

        entry_point = 1.0 if role == "entry_point" else 0.0
        dependents = graph.in_degree.get(path, 0) / max_dependents
        dependencies = graph.out_degree.get(path, 0) / max_dependencies
        centrality = graph.pagerank.get(path, 0.0) * len(records) / max_pagerank
        centrality = min(1.0, centrality)
        api_involvement = (
            1.0 if record.get("has_endpoints")
            else 0.5 if role in {"route", "controller"}
            else 0.0
        )
        database_involvement = (
            1.0 if record.get("defines_db_models")
            else 0.7 if role in {"model", "schema"}
            else 0.3 if any(
                keyword in path.lower()
                for keyword in ("schema", "migration", "entity")
            )
            else 0.0
        )
        complexity = min(1.0, (record.get("symbol_count") or 0) / max_symbols)
        path_relevance = ROLE_RELEVANCE.get(role, 0.4)

        config_importance = 0.0
        if filename in CRITICAL_CONFIG_FILES:
            config_importance = 1.0
        elif filename in SECONDARY_CONFIG_FILES:
            config_importance = 0.5

        documentation = 0.8 if filename.startswith("readme") else 0.0

        score = (
            WEIGHTS["entry_point"] * entry_point
            + WEIGHTS["dependent_count"] * dependents
            + WEIGHTS["centrality"] * centrality
            + WEIGHTS["api_involvement"] * api_involvement
            + WEIGHTS["database_involvement"] * database_involvement
            + WEIGHTS["complexity"] * complexity
            + WEIGHTS["path_relevance"] * path_relevance
            + WEIGHTS["config_importance"] * config_importance
            + WEIGHTS["documentation"] * documentation
            + WEIGHTS["dependency_count"] * dependencies
        )

        # Demotions
        if is_test:
            score *= 0.35
        if is_generated:
            score *= 0.25

        score = round(max(0.0, min(1.0, score)), 4)

        scored.append(
            {
                "path": path,
                "importance_score": score,
                "importance_signals": {
                    "entry_point": entry_point,
                    "dependent_count": round(dependents, 4),
                    "centrality": round(centrality, 4),
                    "api_involvement": api_involvement,
                    "database_involvement": database_involvement,
                    "complexity": round(complexity, 4),
                    "path_relevance": path_relevance,
                    "config_importance": config_importance,
                    "is_test": 1.0 if is_test else 0.0,
                    "is_generated": 1.0 if is_generated else 0.0,
                },
            }
        )

    scored.sort(key=lambda item: -item["importance_score"])
    return scored


def select_files_for_llm(scored_files: list[dict]) -> list[dict]:
    """Budget policy deciding which files earn an LLM summary.

    Small repos get broad coverage; large repos concentrate on the
    architecturally important subset. Entry points, API files and high
    scorers are always included; tests/generated files are skipped.
    """
    eligible = [
        item for item in scored_files
        if not item["importance_signals"].get("is_test")
        and not item["importance_signals"].get("is_generated")
        and item["importance_score"] >= 0.08
    ]
    total = len(eligible)

    if total < 50:
        fraction = 0.60
    elif total < 200:
        fraction = 0.35
    elif total < 1000:
        fraction = 0.20
    else:
        fraction = 0.10

    hard_cap = 40
    count = min(hard_cap, max(6, int(total * fraction)))

    selected: dict[str, dict] = {}

    for item in eligible[:count]:
        selected[item["path"]] = item

    for item in eligible:
        if len(selected) >= hard_cap:
            break
        path = item["path"]
        signals = item["importance_signals"]
        must_include = (
            signals.get("entry_point") == 1.0
            or signals.get("api_involvement") == 1.0
            or item["importance_score"] > 0.55
        )
        if must_include:
            selected.setdefault(path, item)

    ordered = [item for item in eligible if item["path"] in selected]
    return ordered[:hard_cap]
