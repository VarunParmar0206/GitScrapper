"""New repository intelligence endpoints.

Exposes the indexed knowledge: intelligence report, dependency graph,
indexed files, symbols, modules, and traced execution flows.
"""

import re
from typing import Any

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, status

from app.database.mongodb import (
    repositories_collection,
    repository_analyses_collection,
    repository_chunks_collection,
    repository_edges_collection,
    repository_files_collection,
    repository_modules_collection,
    repository_symbols_collection,
)
from app.dependencies.auth import get_current_user

router = APIRouter(
    prefix="/api/repositories",
    tags=["Repository Intelligence"],
)


async def _get_repository(repository_id: str, user_id) -> dict[str, Any]:
    try:
        object_id = ObjectId(repository_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid repository ID.",
        )

    repository = await repositories_collection.find_one(
        {"_id": object_id, "user_id": user_id}
    )
    if not repository:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found.",
        )
    return repository


def _safe(document: Any) -> Any:
    if isinstance(document, ObjectId):
        return str(document)
    if isinstance(document, list):
        return [_safe(item) for item in document]
    if isinstance(document, dict):
        return {key: _safe(value) for key, value in document.items()}
    return document


@router.get("/{repository_id}/intelligence")
async def get_repository_intelligence(
    repository_id: str,
    current_user=Depends(get_current_user),
):
    repository = await _get_repository(repository_id, current_user["_id"])

    analysis = await repository_analyses_collection.find_one(
        {"user_id": current_user["_id"], "github_id": repository["github_id"]},
        sort=[("completed_at", -1)],
    )

    return {
        "repository": {
            "id": str(repository["_id"]),
            "name": repository.get("name"),
            "full_name": repository.get("full_name"),
            "owner": repository.get("owner"),
            "description": repository.get("description"),
            "language": repository.get("language"),
            "stars": repository.get("stars", 0),
            "architecture_type": repository.get("architecture_type"),
            "architecture_evidence": repository.get("architecture_evidence", []),
            "entry_points": repository.get("entry_points", []),
            "tech_stack": _safe(repository.get("tech_stack")),
            "index": _safe(repository.get("index")),
            "intelligence": _safe(repository.get("intelligence")),
        },
        "analysis": _safe(analysis.get("analysis")) if analysis else None,
        "statistics": _safe(analysis.get("statistics")) if analysis else None,
        # Honest analysis quality: coverage, failures, validation results.
        "quality": _safe(analysis.get("quality")) if analysis else None,
        "validation_report": _safe(analysis.get("validation_report")) if analysis else None,
        "status": analysis.get("status") if analysis else None,
        "module_summaries": _safe(analysis.get("module_summaries")) if analysis else {},
        "analyzed_at": analysis.get("completed_at") if analysis else None,
    }


@router.get("/{repository_id}/graph")
async def get_repository_graph(
    repository_id: str,
    max_nodes: int = 220,
    scope: str = "files",
    current_user=Depends(get_current_user),
):
    """Dependency graph for visualization.

    scope=files: file-level import graph (default).
    scope=modules: module-level connectivity.
    """
    repository = await _get_repository(repository_id, current_user["_id"])
    object_id = repository["_id"]

    if scope == "modules":
        connections = (repository.get("intelligence") or {}).get(
            "module_connectivity", []
        )
        modules_cursor = repository_modules_collection.find(
            {"repository_id": object_id},
            {"path": 1, "file_count": 1},
        )
        modules = [doc async for doc in modules_cursor]
        counts = {doc["path"]: doc.get("file_count", 0) for doc in modules}

        nodes = [
            {"id": path, "label": path, "kind": "module", "size": counts.get(path, 0)}
            for path in counts
        ]
        edges = [
            {
                "source": connection["from"],
                "target": connection["to"],
                "type": "imports",
                "weight": connection["weight"],
            }
            for connection in connections
        ]
        return {"scope": "modules", "nodes": nodes, "edges": edges}

    cursor = repository_files_collection.find(
        {"repository_id": object_id},
        {
            "path": 1, "role": 1, "language": 1, "importance_score": 1,
            "dependencies": 1,
        },
    )
    files = [doc async for doc in cursor]

    # Keep the most important N files as explicit nodes; the rest are hidden
    # but their edges still anchor topological context.
    files.sort(key=lambda item: -(item.get("importance_score") or 0))
    visible = {doc["path"] for doc in files[: max(10, min(max_nodes, len(files)))]}

    nodes = [
        {
            "id": doc["path"],
            "label": doc["path"].rsplit("/", 1)[-1],
            "path": doc["path"],
            "role": doc.get("role"),
            "language": doc.get("language"),
            "score": round(doc.get("importance_score") or 0, 3),
        }
        for doc in files[: max(10, min(max_nodes, len(files)))]
    ]

    edge_cursor = repository_edges_collection.find(
        {"repository_id": object_id, "type": "imports"},
        {"from_path": 1, "to_path": 1},
    )
    seen_edges: set[tuple[str, str]] = set()
    edges: list[dict] = []
    async for edge in edge_cursor:
        source, target = edge.get("from_path"), edge.get("to_path")
        if not target or source == target:
            continue
        key = (source, target)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        # Include an edge when at least one endpoint is visible; hide edges
        # between two invisible low-importance files to reduce noise.
        if source not in visible and target not in visible:
            continue
        edges.append({"source": source, "target": target, "type": "imports"})

    return {"scope": "files", "nodes": nodes, "edges": edges}


@router.get("/{repository_id}/files")
async def list_repository_files(
    repository_id: str,
    sort: str = "importance",
    limit: int = 300,
    role: str | None = None,
    current_user=Depends(get_current_user),
):
    repository = await _get_repository(repository_id, current_user["_id"])
    object_id = repository["_id"]

    query: dict[str, Any] = {"repository_id": object_id}
    if role:
        query["role"] = role

    sort_field = (
        "importance_score" if sort == "importance"
        else "path" if sort == "path"
        else "size" if sort == "size"
        else "importance_score"
    )
    direction = -1 if sort_field != "path" else 1

    cursor = (
        repository_files_collection.find(
            query,
            {
                "path": 1, "filename": 1, "language": 1, "category": 1, "role": 1,
                "size": 1, "line_count": 1, "symbol_count": 1, "chunk_count": 1,
                "importance_score": 1, "has_endpoints": 1, "defines_db_models": 1,
                "parse_status": 1, "is_test": 1, "is_generated": 1,
            },
        )
        .sort(sort_field, direction)
        .limit(max(1, min(limit, 1000)))
    )

    return {
        "files": _safe([doc async for doc in cursor]),
        "total_indexed": await repository_files_collection.count_documents(
            {"repository_id": object_id}
        ),
    }


@router.get("/{repository_id}/symbols")
async def search_repository_symbols(
    repository_id: str,
    q: str = "",
    type: str | None = None,
    limit: int = 60,
    current_user=Depends(get_current_user),
):
    repository = await _get_repository(repository_id, current_user["_id"])
    object_id = repository["_id"]

    query: dict[str, Any] = {"repository_id": object_id}
    if type:
        query["type"] = type
    cleaned = (q or "").strip()
    if cleaned:
        query["name_lower"] = {
            "$regex": re.escape(cleaned.lower()),
            "$options": "i",
        }

    cursor = (
        repository_symbols_collection.find(
            query,
            {
                "path": 1, "name": 1, "type": 1, "parent": 1, "signature": 1,
                "line_start": 1, "line_end": 1, "method": 1, "route_path": 1,
                "handler": 1, "framework": 1,
            },
        )
        .sort("line_start", 1)
        .limit(max(1, min(limit, 300)))
    )

    return {"symbols": _safe([doc async for doc in cursor])}


@router.get("/{repository_id}/flows")
async def get_repository_flows(
    repository_id: str,
    current_user=Depends(get_current_user),
):
    repository = await _get_repository(repository_id, current_user["_id"])
    intelligence = repository.get("intelligence") or {}
    return {
        "flows": intelligence.get("flows", []),
        "frontend_routes": intelligence.get("frontend_routes", []),
    }


@router.post("/{repository_id}/reindex")
async def trigger_reindex(
    repository_id: str,
    force: bool = False,
    current_user=Depends(get_current_user),
):
    repository = await _get_repository(repository_id, current_user["_id"])

    from app.intelligence.jobs import start_repository_index_job

    job = await start_repository_index_job(
        repository_id=repository["_id"],
        user_id=current_user["_id"],
        force=force,
    )
    return {
        "message": "Re-indexing started.",
        "repository_id": str(repository["_id"]),
        **job,
    }


@router.get("/{repository_id}/chunks")
async def get_file_chunks(
    repository_id: str,
    path: str,
    current_user=Depends(get_current_user),
):
    repository = await _get_repository(repository_id, current_user["_id"])

    cursor = repository_chunks_collection.find(
        {
            "repository_id": repository["_id"],
            "path": path,
        }
    ).sort("start_line", 1)

    return {"path": path, "chunks": _safe([doc async for doc in cursor])}
