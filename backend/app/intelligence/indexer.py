"""Incremental repository indexer.

Replaces the old delete-everything-then-rebuild indexer. Key properties:

- Zero-cost change detection: unchanged files are skipped via GitHub blob
  SHAs (API mode) or content hashes (zipball mode) — no re-fetch, no
  re-parse, no re-chunk.
- Scoped writes: chunks/symbols/edges are replaced per changed file only;
  nothing is deleted upfront, so a crash mid-run never destroys the
  previous index.
- Resolved graph: imports are resolved to real repo paths, calls are
  resolved through the symbol table, and route->handler edges are stored.
- Importance scores come from the real graph (PageRank + in-degree).
- Deterministic intelligence artifacts (flows, module connectivity,
  frontend routes, tech stack) are persisted for the LLM stages and API.
"""

import asyncio
import json
import re
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from bson import ObjectId
from pymongo import ReplaceOne, UpdateOne

from app.config.settings import (
    ANALYSIS_SCHEMA_VERSION,
    INDEX_SCHEMA_VERSION,
)
from app.core.logging import get_logger
from app.database.mongodb import (
    repositories_collection,
    repository_chunks_collection,
    repository_edges_collection,
    repository_files_collection,
    repository_modules_collection,
    repository_symbols_collection,
)
from app.intelligence.chunking import build_chunks, build_search_text
from app.intelligence.graph import (
    build_graph,
    build_module_connectivity,
    trace_endpoint_flows,
)
from app.intelligence.github_client import (
    GitHubError,
    NotFoundError,
    RateLimitError,
)
from app.intelligence.ingestion import (
    ApiContentProvider,
    DiskContentProvider,
    build_file_records_from_disk,
    build_file_records_from_tree,
    decide_ingestion_strategy,
    download_repository_zipball,
    fetch_repository_metadata,
    fetch_repository_tree,
    group_into_modules,
    parse_repo_url,
    summarize_excluded_from_tree,
)
from app.intelligence.parsing import parse_file
from app.intelligence.parsing.heuristics import (
    extract_frontend_routes,
    extract_go_module,
)
from app.intelligence.parsing.languages import get_extension
from app.intelligence.quality import (
    compute_quality,
    decide_index_status,
)
from app.intelligence.resolver import (
    build_module_index,
    resolve_calls,
    resolve_imports,
)
from app.intelligence.ranking import rank_files
from app.intelligence.security_scan import scan_content, summarize_findings
from app.services.cache_manager import (
    compute_content_hash,
    compute_aggregate_hash,
    invalidate_summaries,
    update_tree_sha,
)
from app.services.technology_detector import detect_technologies

MAX_CONCURRENT_FETCHES = 8
MAX_PARSE_CHARS = 300_000
BULK_BATCH = 500

ProgressCB = Callable[[str, float, str | None], Awaitable[None]]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _chunks_of(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


async def _set_index_state(repository_id: ObjectId, **fields) -> None:
    await repositories_collection.update_one(
        {"_id": repository_id},
        {"$set": {f"index.{key}": value for key, value in fields.items()}},
    )


async def run_repository_index(
    repository_id: ObjectId,
    user_id: ObjectId,
    force: bool = False,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    async def report(phase: str, pct: float, detail: str | None = None) -> None:
        await _set_index_state(
            repository_id,
            phase=phase,
            progress=round(pct, 1),
            current_operation=detail,
        )
        if progress_cb:
            try:
                await progress_cb(phase, pct, detail)
            except Exception:
                pass

    repository = await repositories_collection.find_one({"_id": repository_id})
    if not repository:
        raise ValueError("Repository was not found.")

    repo_url = repository.get("repo_url")
    if not repo_url:
        raise ValueError("Repository URL is missing.")

    provider: ApiContentProvider | DiskContentProvider | None = None

    try:
        await _set_index_state(
            repository_id,
            status="indexing",
            started_at=_now(),
            completed_at=None,
            error=None,
            progress=0,
            phase="fetching repository",
        )
        await report("fetching repository", 2)

        repo = parse_repo_url(repo_url)
        metadata = await fetch_repository_metadata(repo)
        tree_result = await fetch_repository_tree(repo)
        tree_items: list[dict] = tree_result["items"]
        tree_sha = tree_result["tree_sha"]

        if (
            not force
            and tree_sha
            and repository.get("index", {}).get("status") in {"ready", "partial"}
            and repository.get("index", {}).get("tree_sha") == tree_sha
            and repository.get("index", {}).get("schema_version") == INDEX_SCHEMA_VERSION
        ):
            # Unchanged source + compatible index schema: report the REAL
            # persisted repository-wide statistics, never zeros.
            stats = await get_index_statistics(repository_id)
            await _set_index_state(
                repository_id,
                status="ready",
                completed_at=_now(),
                progress=100,
                phase="up to date",
            )
            return {
                "status": "unchanged",
                "reason": "tree_sha_matches",
                "index_reused": True,
                "files": stats["files"],
                "chunks": stats["chunks"],
                "symbols": stats["symbols"],
                "edges": stats["edges"],
                "endpoints": stats["endpoints"],
                "coverage_pct": stats.get("coverage_pct"),
                "quality": repository.get("index", {}).get("quality"),
            }

        strategy = decide_ingestion_strategy(
            metadata, tree_items, tree_result["truncated"]
        )
        await report(
            "building inventory", 6,
            f"strategy={strategy}, files_in_tree={len(tree_items)}",
        )

        if strategy == "zipball":
            extract_dir = await download_repository_zipball(repo, metadata.get("default_branch") or "main")
            provider = DiskContentProvider(extract_dir)
            records, inventory_excluded = build_file_records_from_disk(extract_dir)
        else:
            provider = ApiContentProvider(repo, max_concurrency=MAX_CONCURRENT_FETCHES)
            records = build_file_records_from_tree(tree_items)
            inventory_excluded = summarize_excluded_from_tree(tree_items)

        await report("inventory ready", 10, f"{len(records)} candidate files")

        # ------------------------------------------------------------
        # Change detection
        # ------------------------------------------------------------
        existing_cursor = repository_files_collection.find(
            {"repository_id": repository_id},
            {"path": 1, "content_hash": 1, "github_sha": 1, "parse_status": 1},
        )
        existing: dict[str, dict] = {}
        async for doc in existing_cursor:
            existing[doc["path"]] = doc

        current_paths = {record["path"] for record in records}
        removed_paths = [path for path in existing if path not in current_paths]

        unchanged_paths: set[str] = set()
        to_process: list[dict] = []

        # Outcome ledger for THIS run — initialized before any use below.
        parsed_results: dict[str, dict] = {}
        run_outcomes: dict[str, str] = {}

        for record in records:
            stored = existing.get(record["path"])
            if stored and not force:
                if record.get("sha") and stored.get("github_sha") == record["sha"]:
                    unchanged_paths.add(record["path"])
                    continue
                if strategy == "zipball":
                    content = await provider.get_content(record["path"])
                    if content is not None and stored.get("content_hash") == compute_content_hash(content):
                        unchanged_paths.add(record["path"])
                        continue
            to_process.append(record)

        run_outcomes.update(
            _seed_unchanged_outcomes(
                {path: existing[path] for path in unchanged_paths}
            )
        )

        # ------------------------------------------------------------
        # Remove deleted files' artifacts
        # ------------------------------------------------------------
        for batch in _chunks_of(removed_paths, BULK_BATCH):
            path_filter = {"repository_id": repository_id, "path": {"$in": batch}}
            await repository_files_collection.delete_many(path_filter)
            await repository_chunks_collection.delete_many(path_filter)
            await repository_symbols_collection.delete_many(path_filter)
            await repository_edges_collection.delete_many(path_filter)

        # ------------------------------------------------------------
        # Fetch + parse changed/new files (per-file failure isolation).
        # Every file gets an explicit outcome — nothing disappears silently.
        # ------------------------------------------------------------
        await report("parsing files", 15, f"{len(to_process)} files to parse")

        async def process_file(record: dict) -> None:
            path = record["path"]

            # Explicit skips: never fetch, never parse, always recorded.
            if not record.get("parse_eligible", True):
                reason = record.get("skip_reason") or "not analyzable"
                outcome = {
                    "binary_asset": "skipped_binary",
                    "generated_code": "skipped_generated",
                    "too_large": "skipped_too_large",
                    "minified": "skipped_minified",
                }.get(reason, "skipped_not_source")
                run_outcomes[path] = outcome
                parsed_results[path] = {
                    "record": record,
                    "content": "",
                    "parsed": None,
                    "content_hash": "",
                    "skip_reason": reason,
                }
                return

            try:
                content = await provider.get_content(path, max_chars=MAX_PARSE_CHARS)
                if content is None:
                    # Distinguish fetch failure from empty content.
                    run_outcomes[path] = "fetch_failed"
                    parsed_results[path] = {
                        "record": record,
                        "content": "",
                        "parsed": None,
                        "content_hash": "",
                        "error": "Content unavailable from repository source.",
                    }
                    return
                if not content.strip():
                    run_outcomes[path] = "empty"
                    parsed_results[path] = {
                        "record": record,
                        "content": "",
                        "parsed": None,
                        "content_hash": "",
                    }
                    return

                # CPU-heavy work (AST/tree-sitter parse, hashing, security
                # regexes) runs in the thread pool so batches parallelize
                # instead of serializing on the event loop.
                parsed, content_hash, security_findings = await asyncio.to_thread(
                    _parse_and_scan,
                    content,
                    record.get("language"),
                    path,
                    record.get("category"),
                )
                run_outcomes[path] = (
                    "parsed" if parsed.get("parse_ok") else "parse_failed"
                )
                parsed_results[path] = {
                    "record": record,
                    "content": content,
                    "parsed": parsed,
                    "content_hash": content_hash,
                    "security_findings": security_findings,
                }
            except GitHubError as error:
                # Structured GitHub failure: classified, never silent, and
                # never destructive (old children are retained).
                run_outcomes[path] = "fetch_failed"
                parsed_results[path] = {
                    "record": record,
                    "content": "",
                    "parsed": None,
                    "content_hash": "",
                    "error": f"GitHub fetch failed ({error.status_code}): {error.message}"[:500],
                    "error_category": (
                        "rate_limited" if isinstance(error, RateLimitError)
                        else "not_found" if isinstance(error, NotFoundError)
                        else "github_error"
                    ),
                }
            except Exception as error:  # noqa: BLE001 — one bad file must not stop the run
                run_outcomes[path] = "parse_failed"
                parsed_results[path] = {
                    "record": record,
                    "content": "",
                    "parsed": None,
                    "content_hash": "",
                    "error": str(error)[:500],
                }

        batch_size = 64
        for start in range(0, len(to_process), batch_size):
            batch = to_process[start : start + batch_size]
            await asyncio.gather(*(process_file(record) for record in batch))
            done = min(start + batch_size, len(to_process))
            await report(
                "parsing files",
                15 + 35 * done / max(1, len(to_process)),
                f"{done}/{len(to_process)} parsed",
            )

        # ------------------------------------------------------------
        # Configuration context: tech detection, go module, tsconfig paths
        # ------------------------------------------------------------
        config_contents: dict[str, str] = {}
        for path, result in parsed_results.items():
            if result["record"].get("category") == "config" and result["content"]:
                config_contents[path] = result["content"][:20_000]
        # Config files that did not change still matter for tech detection.
        if len(config_contents) < 40:
            for path in existing:
                if path in config_contents or path not in current_paths:
                    continue
                if _is_root_config(path):
                    content = await provider.get_content(path, max_chars=20_000)
                    if content:
                        config_contents[path] = content
                if len(config_contents) >= 40:
                    break

        synthetic_tree_items = [
            {"type": "blob", "path": record["path"], "size": record["size"]}
            for record in records
        ] if strategy == "zipball" else tree_items

        # Multi-signal technology detection: manifests + source imports
        # (changed files this run, plus stored external edges for unchanged).
        external_ids: set[str] = set()
        raw_imports: set[str] = set()
        for result in parsed_results.values():
            parsed = result.get("parsed")
            if not parsed:
                continue
            for item in parsed.get("imports", []):
                source = str(item.get("source") or "").strip()
                if source:
                    raw_imports.add(source)
        if unchanged_paths:
            external_cursor = repository_edges_collection.find(
                {
                    "repository_id": repository_id,
                    "external": True,
                    "from_path": {"$in": list(unchanged_paths)[:2000]},
                },
                {"external_id": 1},
            )
            async for edge in external_cursor:
                if edge.get("external_id"):
                    external_ids.add(edge["external_id"])

        tech_info = detect_technologies(
            synthetic_tree_items,
            config_contents,
            import_signals={
                "external_ids": sorted(external_ids),
                "raw_imports": sorted(raw_imports),
            },
            # Deterministic client-side/platform evidence: full path list
            # plus a bounded slice of fetched source for Worker/engine scans.
            platform_hints={
                "paths": [record["path"] for record in records][:3000],
                "content_sample": "\n".join(
                    result["content"][:1500]
                    for result in parsed_results.values()
                    if result.get("content")
                )[:200_000],
            },
        )

        go_module = None
        for path, content in config_contents.items():
            if path.endswith("go.mod"):
                go_module = extract_go_module(content)
                break

        tsconfig_paths = _extract_tsconfig_paths(config_contents)

        # ------------------------------------------------------------
        # Frontend routes (deterministic, stored — LLM never regenerates)
        # ------------------------------------------------------------
        frontend_routes: list[dict] = []
        for record in records:
            if record["filename"].lower() in FRONTEND_ROUTE_FILES:
                content = parsed_results.get(record["path"], {}).get("content")
                if content is None:
                    content = await provider.get_content(record["path"], max_chars=40_000)
                if content:
                    frontend_routes.extend(
                        extract_frontend_routes(content, record["path"])
                    )
            if len(frontend_routes) > 150:
                break

        # ------------------------------------------------------------
        # Import resolution + symbol table
        # ------------------------------------------------------------
        module_index = build_module_index(records)

        file_documents: list[dict] = []
        symbol_documents: list[dict] = []
        chunk_documents: list[dict] = []
        edge_documents: list[dict] = []
        changed_paths: list[str] = []

        for path, result in parsed_results.items():
            record = result["record"]
            parsed = result["parsed"]
            changed_paths.append(path)
            outcome = run_outcomes.get(path, "")

            # Security findings were computed once during processing.
            file_security_findings = result.get("security_findings") or []

            symbols = (parsed or {}).get("symbols", [])
            endpoints = (parsed or {}).get("endpoints", [])
            imports = (parsed or {}).get("imports", [])
            calls = (parsed or {}).get("calls", [])

            import_refs = [str(item.get("source") or "") for item in imports if item.get("source")]
            resolved_import_edges = resolve_imports(
                file_path=path,
                language=record.get("language", ""),
                imports=imports,
                index=module_index,
                go_module=go_module,
                tsconfig_paths=tsconfig_paths,
            ) if parsed else []

            chunks = build_chunks(result["content"], parsed) if parsed and result["content"] else []

            file_documents.append(
                {
                    "repository_id": repository_id,
                    "user_id": user_id,
                    "path": path,
                    "filename": record["filename"],
                    "extension": record["extension"],
                    "language": record.get("language", "Other"),
                    "category": record.get("category", "other"),
                    "role": record.get("role", "source"),
                    "size": record.get("size", 0),
                    "github_sha": record.get("sha"),
                    "content_hash": result["content_hash"],
                    "content_chars": len(result["content"]),
                    "line_count": (parsed or {}).get("line_count", 0),
                    "symbol_count": len(symbols),
                    "chunk_count": len(chunks),
                    "has_endpoints": bool(endpoints),
                    "defines_db_models": bool((parsed or {}).get("db_models")),
                    "is_test": record.get("is_test", False),
                    "is_generated": record.get("is_generated", False),
                    "is_binary": record.get("is_binary", False),
                    "parse_eligible": record.get("parse_eligible", False),
                    "skip_reason": result.get("skip_reason"),
                    "parse_status": (
                        "ok" if outcome == "parsed"
                        else "failed" if outcome in {"parse_failed", "fetch_failed"}
                        else "skipped"
                    ),
                    "outcome": outcome or None,
                    # True when this run failed but previous valid children
                    # were intentionally retained (failure-safe indexing).
                    "stale_children_retained": (
                        outcome in {"parse_failed", "fetch_failed"}
                        and path in existing
                    ),
                    "parse_error": result.get("error"),
                    "parser": (parsed or {}).get("parser"),
                    "imports": import_refs[:100],
                    "env_variables": (parsed or {}).get("env_variables", [])[:50],
                    "db_models": (parsed or {}).get("db_models", []),
                    "security_findings": file_security_findings,
                    "indexed_at": _now(),
                }
            )

            if parsed is None:
                continue

            for symbol in symbols:
                symbol_documents.append(
                    {
                        "repository_id": repository_id,
                        "user_id": user_id,
                        "path": path,
                        "name": symbol["name"],
                        "name_lower": symbol["name"].lower(),
                        "type": symbol["type"],
                        "parent": symbol.get("parent"),
                        "signature": symbol.get("signature"),
                        "docstring": (symbol.get("docstring") or "")[:500],
                        "line_start": symbol.get("line_start", 1),
                        "line_end": symbol.get("line_end", symbol.get("line_start", 1)),
                        "is_exported": symbol.get("is_exported", True),
                        "indexed_at": _now(),
                    }
                )

            for endpoint in endpoints:
                symbol_documents.append(
                    {
                        "repository_id": repository_id,
                        "user_id": user_id,
                        "path": path,
                        "name": f"{endpoint.get('method', 'ANY')} {endpoint.get('path', '')}".strip(),
                        "name_lower": f"{endpoint.get('method', 'any')} {endpoint.get('path', '')}".strip().lower(),
                        "type": "endpoint",
                        "parent": None,
                        "signature": None,
                        "docstring": "",
                        "method": endpoint.get("method", "ANY"),
                        "route_path": endpoint.get("path", ""),
                        "handler": endpoint.get("handler"),
                        "framework": endpoint.get("framework"),
                        "line_start": endpoint.get("line", 1),
                        "line_end": endpoint.get("line", 1),
                        "is_exported": True,
                        "indexed_at": _now(),
                    }
                )

            search_text = build_search_text(
                path=path,
                imports=import_refs,
                symbols=symbols,
                endpoints=endpoints,
                content_excerpt=result["content"],
            )

            for chunk in chunks:
                chunk_documents.append(
                    {
                        "repository_id": repository_id,
                        "user_id": user_id,
                        "path": path,
                        "filename": record["filename"],
                        "language": record.get("language", "Other"),
                        "category": record.get("category", "other"),
                        "kind": record.get("role", "source"),
                        "start_line": chunk["start_line"],
                        "end_line": chunk["end_line"],
                        "content": chunk["content"],
                        "symbol_names": chunk["symbol_names"],
                        "parent_symbol": chunk.get("parent_symbol"),
                        "truncated": chunk.get("truncated", False),
                        "imports": import_refs[:50],
                        "importance_score": 0.0,
                        "search_text": search_text,
                        "indexed_at": _now(),
                    }
                )

            edge_documents.extend(resolved_import_edges)

        # ------------------------------------------------------------
        # Persist: files upsert, scoped replacement of child artifacts
        # ------------------------------------------------------------
        await report("persisting index", 55)

        for batch in _chunks_of(file_documents, BULK_BATCH):
            await repository_files_collection.bulk_write(
                [
                    ReplaceOne(
                        {"repository_id": repository_id, "path": doc["path"]},
                        doc,
                        upsert=True,
                    )
                    for doc in batch
                ],
                ordered=False,
            )

        # FAILURE-SAFE REPLACEMENT: only files with a VALID new parse may
        # have their old children deleted — and ONLY files actually
        # re-processed in THIS run qualify. Unchanged files (whose outcomes
        # are seeded from stored state) keep their existing chunks/symbols/
        # edges: this run does not re-create them, so deleting them would
        # silently empty the index while coverage still reported 100%.
        replaceable_paths = partition_replaceable_paths(
            run_outcomes,
            processed_paths=frozenset(parsed_results),
        )
        for batch in _chunks_of(replaceable_paths, BULK_BATCH):
            path_filter = {"repository_id": repository_id, "path": {"$in": batch}}
            await repository_chunks_collection.delete_many(path_filter)
            await repository_symbols_collection.delete_many(path_filter)
            await repository_edges_collection.delete_many(path_filter)

        for collection, docs in (
            (repository_symbols_collection, symbol_documents),
            (repository_chunks_collection, chunk_documents),
        ):
            for batch in _chunks_of(docs, BULK_BATCH):
                await collection.insert_many(batch, ordered=False)

        # ------------------------------------------------------------
        # Call resolution needs the FULL symbol table (changed + unchanged)
        # ------------------------------------------------------------
        symbols_by_name: dict[str, list[tuple[str, dict]]] = {}
        projection = {"path": 1, "name": 1, "type": 1, "parent": 1}
        cursor = repository_symbols_collection.find(
            {"repository_id": repository_id, "type": {"$in": ["function", "method", "class"]}},
            projection,
        )
        async for symbol in cursor:
            symbols_by_name.setdefault(symbol["name"], []).append((symbol["path"], symbol))

        for path in changed_paths:
            result = parsed_results.get(path)
            if not result or not result.get("parsed"):
                continue
            call_edges = resolve_calls(
                file_path=path,
                calls=result["parsed"].get("calls", []),
                symbols_by_name=symbols_by_name,
            )
            edge_documents.extend(call_edges)

        # Resolvers return bare edges — stamp repository ownership here.
        stamped_edges = [
            {
                **edge,
                "repository_id": repository_id,
                "user_id": user_id,
                "indexed_at": _now(),
            }
            for edge in edge_documents
        ]
        for batch in _chunks_of(stamped_edges, BULK_BATCH):
            await repository_edges_collection.insert_many(batch, ordered=False)

        # ------------------------------------------------------------
        # Graph, ranking, flows
        # ------------------------------------------------------------
        await report("building dependency graph", 70)

        all_edges_cursor = repository_edges_collection.find(
            {"repository_id": repository_id},
            {"from_path": 1, "to_path": 1, "to_reference": 1, "type": 1,
             "symbol_from": 1, "symbol_to": 1, "external_id": 1},
        )
        all_edges = [edge async for edge in all_edges_cursor]

        all_paths = sorted(current_paths)
        graph = build_graph(all_paths, all_edges, endpoints=[])

        # Endpoint records for flows come from the symbol collection.
        endpoint_cursor = repository_symbols_collection.find(
            {"repository_id": repository_id, "type": "endpoint"},
            {"path": 1, "method": 1, "route_path": 1, "handler": 1, "framework": 1, "line_start": 1},
        )
        endpoint_docs = [doc async for doc in endpoint_cursor]
        endpoints_for_graph = [
            {
                "method": doc.get("method") or "ANY",
                "path": doc.get("route_path") or "",
                "handler": doc.get("handler"),
                "framework": doc.get("framework"),
                "line": doc.get("line_start", 1),
                "file": doc["path"],
            }
            for doc in endpoint_docs
        ]

        graph = build_graph(all_paths, all_edges, endpoints_for_graph)

        # Enrich records with parsed facts for ranking (all files).
        facts_by_path: dict[str, dict] = {}
        files_cursor = repository_files_collection.find(
            {"repository_id": repository_id},
            {"path": 1, "role": 1, "symbol_count": 1, "has_endpoints": 1,
             "defines_db_models": 1, "is_test": 1, "is_generated": 1},
        )
        files_for_ranking: list[dict] = []
        async for doc in files_cursor:
            facts_by_path[doc["path"]] = doc
            files_for_ranking.append(
                {
                    "path": doc["path"],
                    "role": doc.get("role", "source"),
                    "symbol_count": doc.get("symbol_count") or 0,
                    "has_endpoints": doc.get("has_endpoints"),
                    "defines_db_models": doc.get("defines_db_models"),
                    "is_test": doc.get("is_test"),
                    "is_generated": doc.get("is_generated"),
                }
            )

        scored = rank_files(files_for_ranking, graph)

        for batch in _chunks_of(scored, BULK_BATCH):
            await repository_files_collection.bulk_write(
                [
                    UpdateOne(
                        {"repository_id": repository_id, "path": item["path"]},
                        {
                            "$set": {
                                "importance_score": item["importance_score"],
                                "importance_signals": item["importance_signals"],
                                "dependents": graph.dependents_of(item["path"])[:50],
                                "dependencies": graph.dependencies_of(item["path"])[:50],
                            }
                        },
                    )
                    for item in batch
                ],
                ordered=False,
            )

        # Propagate file scores onto that file's chunks for retrieval.
        score_by_path = {item["path"]: item["importance_score"] for item in scored}
        for batch in _chunks_of(list(score_by_path.items()), BULK_BATCH):
            await repository_chunks_collection.bulk_write(
                [
                    UpdateOne(
                        {"repository_id": repository_id, "path": path},
                        {"$set": {"importance_score": score}},
                    )
                    for path, score in batch
                ],
                ordered=False,
            )

        model_files = {
            doc["path"]
            for doc in files_for_ranking
            if doc.get("defines_db_models") or doc.get("role") in {"model"}
        }
        symbols_by_file: dict[str, list[dict]] = {}
        for name, definitions in symbols_by_name.items():
            for path, symbol in definitions:
                symbols_by_file.setdefault(path, []).append(symbol)

        flows = trace_endpoint_flows(graph, symbols_by_file, model_files)
        module_connectivity = build_module_connectivity(graph)

        # ------------------------------------------------------------
        # Modules + summary invalidation
        # ------------------------------------------------------------
        module_groups = group_into_modules(records)
        module_docs = []
        for module_name, paths in module_groups.items():
            member_hashes = [
                facts_by_path.get(path, {}).get("content_hash") or ""
                for path in paths
            ]
            module_docs.append(
                {
                    "repository_id": repository_id,
                    "user_id": user_id,
                    "path": module_name,
                    "file_count": len(paths),
                    "files": paths[:200],
                    "aggregate_hash": compute_aggregate_hash(member_hashes),
                    "updated_at": _now(),
                }
            )

        if module_docs:
            await repository_modules_collection.bulk_write(
                [
                    ReplaceOne(
                        {"repository_id": repository_id, "path": doc["path"]},
                        doc,
                        upsert=True,
                    )
                    for doc in module_docs
                ],
                ordered=False,
            )
            await _invalidate_stale_summaries(repository_id, module_docs)

        # ------------------------------------------------------------
        # README excerpt + aggregate security findings + honest final state
        # ------------------------------------------------------------
        readme_excerpt = ""
        for record in records:
            if record["filename"].lower().startswith("readme"):
                content = parsed_results.get(record["path"], {}).get("content")
                if content is None:
                    content = await provider.get_content(record["path"], max_chars=4_000)
                if content:
                    readme_excerpt = content[:4_000]
                break

        # Security findings across ALL indexed files (changed + unchanged),
        # so incremental runs never lose prior scan coverage.
        aggregate_security_findings: list[dict] = []
        findings_cursor = repository_files_collection.find(
            {
                "repository_id": repository_id,
                "security_findings.0": {"$exists": True},
            },
            {"path": 1, "security_findings": 1},
        )
        async for doc in findings_cursor:
            for finding in doc.get("security_findings", []):
                aggregate_security_findings.append(
                    {"path": doc["path"], **finding}
                )
        severity_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        aggregate_security_findings.sort(
            key=lambda item: (
                severity_rank.get(item.get("severity"), 9),
                -item.get("confidence", 0),
                item["path"],
                item.get("line", 0),
            )
        )
        aggregate_security_findings = aggregate_security_findings[:200]
        security_summary = summarize_findings(aggregate_security_findings)

        # Repository-wide truth: counters MUST come from persisted data,
        # never from the current run's batch (incremental runs would
        # otherwise report only the changed subset).
        repo_totals = await get_index_statistics(repository_id)

        quality = compute_quality(
            outcomes=run_outcomes,
            inventory_summary=inventory_excluded,
            chunk_count=repo_totals["chunks"],
            symbol_count=repo_totals["symbols"],
            edge_count=repo_totals["edges"],
            endpoint_count=len(endpoints_for_graph),
            security_findings_count=security_summary["total"],
        )
        index_status, index_warnings = decide_index_status(quality)
        quality["status"] = index_status
        quality["warnings"] = index_warnings

        if tree_sha:
            await update_tree_sha(repository_id, tree_sha)
        await repositories_collection.update_one(
            {"_id": repository_id},
            {
                "$set": {
                    "tech_stack": tech_info,
                    "repo_size": len(records),
                    "architecture_type": tech_info.get("architecture_type", "monolith"),
                    "architecture_evidence": tech_info.get("architecture_evidence", []),
                    "entry_points": tech_info.get("entry_points", []),
                    "intelligence": {
                        "flows": flows[:40],
                        "module_connectivity": module_connectivity[:60],
                        "frontend_routes": frontend_routes[:150],
                        "readme_excerpt": readme_excerpt,
                        "security_findings": aggregate_security_findings[:100],
                        "security_summary": security_summary,
                    },
                    "source_revision": {
                        "tree_sha": tree_sha,
                        "default_branch": metadata.get("default_branch"),
                        "captured_at": _now(),
                    },
                    "index.status": index_status,
                    "index.schema_version": INDEX_SCHEMA_VERSION,
                    "index.completed_at": _now(),
                    "index.error": None,
                    "index.progress": 100,
                    "index.phase": index_status,
                    "index.file_count": repo_totals["files"],
                    "index.chunk_count": repo_totals["chunks"],
                    "index.symbol_count": repo_totals["symbols"],
                    "index.edge_count": repo_totals["edges"],
                    "index.changed_files": len(changed_paths),
                    "index.removed_files": len(removed_paths),
                    "index.quality": quality,
                }
            },
        )

        await report(index_status, 100)

        return {
            "status": index_status,
            "strategy": strategy,
            "index_reused": False,
            "files": repo_totals["files"],
            "changed": len(changed_paths),
            "removed": len(removed_paths),
            "chunks": repo_totals["chunks"],
            "symbols": repo_totals["symbols"],
            "edges": repo_totals["edges"],
            "endpoints": len(endpoints_for_graph),
            "flows": len(flows),
            "coverage_pct": quality["coverage_pct"],
            "quality": quality,
        }

    except Exception as error:
        await _set_index_state(
            repository_id,
            status="failed",
            completed_at=_now(),
            error=str(error)[:1000],
        )
        raise
    finally:
        if provider:
            try:
                await provider.cleanup()
            except Exception:
                pass


async def get_index_statistics(repository_id: ObjectId) -> dict[str, Any]:
    """Repository-wide persisted index counts.

    Single source of truth for 'how big is this index' — used by the
    unchanged fast-path, finalize counters, job diagnostics, and the API.
    """
    files = await repository_files_collection.count_documents(
        {"repository_id": repository_id}
    )
    chunks = await repository_chunks_collection.count_documents(
        {"repository_id": repository_id}
    )
    symbols = await repository_symbols_collection.count_documents(
        {"repository_id": repository_id}
    )
    edges = await repository_edges_collection.count_documents(
        {"repository_id": repository_id}
    )
    endpoints = await repository_symbols_collection.count_documents(
        {"repository_id": repository_id, "type": "endpoint"}
    )

    repo_doc = await repositories_collection.find_one(
        {"_id": repository_id},
        {"index.quality.coverage_pct": 1},
    )
    coverage = (
        ((repo_doc or {}).get("index") or {}).get("quality", {}).get("coverage_pct")
        if repo_doc
        else None
    )

    return {
        "files": files,
        "chunks": chunks,
        "symbols": symbols,
        "edges": edges,
        "endpoints": endpoints,
        "coverage_pct": coverage,
    }


def partition_replaceable_paths(
    run_outcomes: dict[str, str],
    processed_paths: frozenset[str] | set[str],
) -> list[str]:
    """Paths whose previously indexed children may be replaced.

    Two conditions must BOTH hold for deletion to be safe:
    - the file was actually RE-PROCESSED in this run (`processed_paths` —
      unchanged files are absent because nothing will re-insert their
      artifacts), and
    - this run produced a VALID outcome for it ("parsed" or "empty").

    Failed/skipped/unchanged files retain their previous (stale-but-valid)
    artifacts. Pure function so the failure-safety contract is unit-testable.
    """
    return [
        path
        for path in processed_paths
        if run_outcomes.get(path, "") in {"parsed", "empty"}
    ]


FRONTEND_ROUTE_FILES = {
    "app.jsx", "app.tsx", "app.js", "app.ts",
    "routes.jsx", "routes.tsx", "routes.js", "routes.ts",
    "router.jsx", "router.tsx", "router.js", "router.ts",
}

_ROOT_CONFIG_NAMES = {
    "package.json", "requirements.txt", "pyproject.toml", "go.mod",
    "pom.xml", "build.gradle", "cargo.toml", "composer.json",
}


def _is_root_config(path: str) -> bool:
    return "/" not in path and path.lower() in _ROOT_CONFIG_NAMES


def _extract_tsconfig_paths(config_contents: dict[str, str]) -> dict[str, str]:
    """Minimal compilerOptions.paths extraction: {"@/*": ["src/*"]} -> {"@/": "src/"}."""
    for path, content in config_contents.items():
        filename = path.rsplit("/", 1)[-1].lower()
        if filename not in {"tsconfig.json", "jsconfig.json"}:
            continue
        try:
            data = json.loads(re.sub(r"//.*", "", content))
        except Exception:
            continue
        compiler_options = data.get("compilerOptions") or {}
        paths = compiler_options.get("paths") or {}
        mapping: dict[str, str] = {}
        for alias, targets in paths.items():
            if not targets:
                continue
            target = targets[0]
            alias_prefix = alias.split("*")[0]
            target_dir = target.split("*")[0].rstrip("/")
            if alias_prefix and target_dir:
                mapping[alias_prefix] = target_dir
        return mapping
    return {}


# Security scanning budget: secrets/vulns live near the top of files in
# practice; scanning beyond this per file is wasted CPU on huge inputs.
SECURITY_SCAN_MAX_CHARS = 120_000

_SCAN_CATEGORIES = {"source", "test", "config"}


def _parse_and_scan(
    content: str,
    language: str | None,
    path: str,
    category: str | None,
) -> tuple[dict, str, list[dict]]:
    """CPU-bound per-file work, executed in a worker thread."""
    parsed = parse_file(content, language, path)
    content_hash = compute_content_hash(content)

    security_findings: list[dict] = []
    if (category or "source") in _SCAN_CATEGORIES:
        scan_input = content[:SECURITY_SCAN_MAX_CHARS]
        security_findings = scan_content(scan_input)

    return parsed, content_hash, security_findings


def _seed_unchanged_outcomes(stored_docs: dict[str, dict]) -> dict[str, str]:
    """Carry previous run outcomes for unchanged files into this run's ledger
    so coverage reflects the whole repository, not just touched files."""
    seeded: dict[str, str] = {}
    for path, doc in stored_docs.items():
        status = (doc.get("parse_status") or "").lower()
        if status == "ok":
            seeded[path] = "parsed"
        elif status == "failed":
            seeded[path] = "parse_failed"
        elif status == "skipped":
            seeded[path] = "skipped_not_source"
        else:
            # Legacy documents predate parse_status.
            seeded[path] = "parsed" if doc.get("content_hash") else "empty"
    return seeded


async def _invalidate_stale_summaries(repository_id: ObjectId, module_docs: list[dict]) -> None:
    """Delete cached module summaries whose aggregate hash no longer matches.

    The repository-level summary is invalidated only when any module hash or
    the file set changed — detected via the aggregate of module hashes.
    """
    from app.database.mongodb import repository_summaries_collection

    for doc in module_docs:
        await repository_summaries_collection.delete_many(
            {
                "repository_id": repository_id,
                "level": "module",
                "target": doc["path"],
                "content_hash": {"$ne": doc["aggregate_hash"]},
            }
        )

    module_hashes = sorted(doc["aggregate_hash"] for doc in module_docs)
    repo_hash = compute_aggregate_hash(module_hashes)
    await repository_summaries_collection.delete_many(
        {
            "repository_id": repository_id,
            "level": "repository",
            "target": "/",
            "content_hash": {"$ne": repo_hash},
        }
    )
