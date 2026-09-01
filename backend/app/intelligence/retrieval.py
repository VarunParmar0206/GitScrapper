"""Hybrid retrieval.

Combines four signals instead of relying on any single one:

    keyword match (indexed $text / regex over chunk search text)
  + symbol match   (exact symbol-name hits)
  + importance     (precomputed PageRank-based file score, stored per chunk)
  + graph context  (chunks from direct dependents of top hits)

Then packs evidence under a strict character budget for the LLM.
"""

import re
from collections import defaultdict
from typing import Any

from bson import ObjectId

from app.database.mongodb import (
    repositories_collection,
    repository_chunks_collection,
    repository_files_collection,
    repository_summaries_collection,
)
from app.intelligence.context_budget import allocate_context_budget

MAX_INITIAL_CHUNKS = 10
MAX_GRAPH_CHUNKS = 4
MAX_CHUNKS_PER_FILE = 2
DEFAULT_BUDGET_CHARS = 14_000
MAX_CHARS_PER_CHUNK = 2_400

STOP_WORDS = {
    "a", "about", "all", "an", "and", "are", "can", "could", "describe",
    "does", "explain", "for", "from", "give", "how", "i", "in", "is", "it",
    "me", "of", "on", "please", "project", "repository", "repo", "show",
    "tell", "the", "this", "to", "what", "where", "which", "with", "work",
    "works", "when", "who", "whom", "code", "codebase", "file", "files",
}

CONCEPT_EXPANSIONS = {
    "auth": ["authentication", "login", "register", "jwt", "token", "password", "session", "middleware"],
    "authentication": ["auth", "login", "jwt", "token", "password", "session"],
    "login": ["auth", "authentication", "signin", "session", "token"],
    "jwt": ["token", "bearer", "decode", "encode", "auth"],
    "database": ["db", "model", "schema", "collection", "repository", "mongo", "postgres", "prisma"],
    "db": ["database", "model", "schema"],
    "model": ["schema", "entity", "database"],
    "api": ["router", "route", "endpoint", "controller", "rest"],
    "endpoint": ["route", "router", "controller", "api"],
    "payment": ["stripe", "checkout", "order", "billing", "webhook", "transaction"],
    "payments": ["payment", "stripe", "checkout", "billing"],
    "upload": ["file", "image", "multer", "storage", "multipart"],
    "cache": ["redis", "memo", "ttl"],
    "queue": ["kafka", "rabbitmq", "bull", "celery", "worker"],
    "email": ["mail", "smtp", "sendgrid", "notification"],
    "search": ["query", "filter", "index", "elastic"],
    "config": ["settings", "environment", "env", "configuration"],
    "test": ["tests", "spec", "jest", "pytest"],
    "frontend": ["component", "page", "view", "react", "ui"],
    "backend": ["server", "api", "controller", "service"],
    "user": ["account", "profile", "auth"],
    "users": ["user", "account"],
    "deploy": ["docker", "ci", "cd", "pipeline", "kubernetes"],
}


def extract_terms(question: str) -> list[str]:
    raw_terms = re.findall(r"[A-Za-z_][A-Za-z0-9_.-]{1,40}", question.lower())
    terms: list[str] = []
    seen: set[str] = set()

    for term in raw_terms:
        term = term.strip(".-")
        if len(term) < 2 or term in STOP_WORDS or term in seen:
            continue
        seen.add(term)
        terms.append(term)
        for expanded in CONCEPT_EXPANSIONS.get(term, []):
            if expanded not in seen:
                seen.add(expanded)
                terms.append(expanded)

    return terms[:24]


def score_chunk(chunk: dict, terms: list[str]) -> float:
    path = str(chunk.get("path", "")).lower()
    filename = str(chunk.get("filename", "")).lower()
    content = str(chunk.get("content", "")).lower()
    symbols = [str(name).lower() for name in chunk.get("symbol_names", [])]
    kind = str(chunk.get("kind", ""))

    score = 0.0
    direct_hits = 0

    for term in terms:
        base = term.split(".")[-1].split("-")[-1]
        for variant in {term, base}:
            if not variant:
                continue
            if variant in filename:
                score += 22
                direct_hits += 1
            if variant in path:
                score += 12
                direct_hits += 1
            if variant in symbols:
                score += 34
                direct_hits += 1
            occurrences = content.count(variant)
            if occurrences:
                score += min(14, 3 + occurrences)
                direct_hits += 1

    kind_boost = {
        "route": 7, "controller": 7, "service": 6, "model": 5,
        "middleware": 5, "entry_point": 6, "config": 3, "documentation": 2,
    }
    score += kind_boost.get(kind, 0)
    score += float(chunk.get("importance_score") or 0) * 20

    if direct_hits == 0:
        score -= 25

    return score


async def retrieve_context(
    repository_id: ObjectId,
    user_id: ObjectId,
    question: str,
    budget_chars: int | None = None,
) -> dict[str, Any]:
    # Evidence budget comes from the central allocator by default so the
    # total prompt can never exceed the model's real context window.
    if budget_chars is None:
        budget_chars = allocate_context_budget().evidence

    terms = extract_terms(question)
    if not terms:
        terms = [question.lower().strip()[:30]]

    regex_conditions = []
    for term in terms[:12]:
        escaped = re.escape(term)
        regex_conditions.extend(
            [
                {"path": {"$regex": escaped, "$options": "i"}},
                {"filename": {"$regex": escaped, "$options": "i"}},
                {"symbol_names": {"$regex": escaped, "$options": "i"}},
            ]
        )

    cursor = repository_chunks_collection.find(
        {
            "repository_id": repository_id,
            "user_id": user_id,
            "$or": regex_conditions,
        }
    ).limit(400)
    candidates = await cursor.to_list(length=400)

    # $text candidates as a second signal when a text index exists.
    try:
        text_cursor = repository_chunks_collection.find(
            {
                "repository_id": repository_id,
                "user_id": user_id,
                "$text": {"$search": " ".join(terms[:8])},
            },
            {"score": {"$meta": "textScore"}},
        ).sort([("score", {"$meta": "textScore"})]).limit(120)
        candidates.extend(await text_cursor.to_list(length=120))
    except Exception:
        pass

    unique: dict[str, dict] = {}
    for chunk in candidates:
        unique[str(chunk["_id"])] = chunk

    ranked = sorted(
        unique.values(),
        key=lambda chunk: score_chunk(chunk, terms),
        reverse=True,
    )
    ranked = [chunk for chunk in ranked if score_chunk(chunk, terms) > 0]

    used_fallback = False

    # Fallback: generic questions ("explain this repo") can produce zero
    # lexical matches. Never fail — serve the most architecturally
    # important chunks instead so the LLM still has real evidence.
    if not ranked:
        ranked = await _fallback_by_importance(repository_id, user_id)
        used_fallback = bool(ranked)
        if ranked:
            terms = terms or ["repository overview"]

    # Per-file cap.
    per_file_count: dict[str, int] = defaultdict(int)
    selected: list[dict] = []
    for chunk in ranked:
        path = chunk.get("path", "")
        if per_file_count[path] >= MAX_CHUNKS_PER_FILE:
            continue
        per_file_count[path] += 1
        selected.append(chunk)
        if len(selected) >= MAX_INITIAL_CHUNKS:
            break

    # Graph expansion: chunks from files that depend on the top-hit files.
    top_paths = [chunk["path"] for chunk in selected[:3]]
    if top_paths:
        dependents_cursor = repository_files_collection.find(
            {"repository_id": repository_id, "path": {"$in": top_paths}},
            {"dependents": 1},
        )
        dependent_paths: list[str] = []
        async for doc in dependents_cursor:
            dependent_paths.extend((doc.get("dependents") or [])[:3])
        dependent_paths = list(dict.fromkeys(dependent_paths))[:6]

        if dependent_paths:
            graph_cursor = repository_chunks_collection.find(
                {
                    "repository_id": repository_id,
                    "user_id": user_id,
                    "path": {"$in": dependent_paths},
                }
            ).sort("importance_score", -1).limit(12)
            graph_candidates = await graph_cursor.to_list(length=12)

            existing_ids = {str(chunk["_id"]) for chunk in selected}
            existing_files = {chunk["path"] for chunk in selected}
            for chunk in graph_candidates:
                if str(chunk["_id"]) in existing_ids:
                    continue
                if chunk["path"] in existing_files:
                    continue
                selected.append(chunk)
                existing_files.add(chunk["path"])
                if len(selected) >= MAX_INITIAL_CHUNKS + MAX_GRAPH_CHUNKS:
                    break

    evidence, sources = _pack_evidence(selected, budget_chars)

    overview_excerpt = await _latest_repo_summary(repository_id)
    module_excerpt = await _relevant_module_summaries(
        repository_id, {chunk.get("path") for chunk in selected}
    )

    return {
        "evidence": evidence,
        "sources": sources,
        "overview_excerpt": overview_excerpt,
        "module_excerpt": module_excerpt,
        "terms": terms,
        # True when no lexical match existed and importance-ranked chunks
        # were served instead — the answer layer must disclose this.
        "used_fallback": used_fallback,
    }


async def _fallback_by_importance(
    repository_id: ObjectId,
    user_id: ObjectId,
) -> list[dict]:
    """Importance-ranked chunks when lexical search finds nothing.

    Priority order mirrors architectural relevance: entry points and routes
    first, then services, models, config, documentation.
    """
    kind_priority = [
        "entry_point", "route", "controller", "service", "model",
        "middleware", "config", "documentation", "source",
    ]
    results: list[dict] = []
    seen_ids: set[str] = set()

    for kind in kind_priority:
        cursor = (
            repository_chunks_collection.find(
                {
                    "repository_id": repository_id,
                    "user_id": user_id,
                    "kind": kind,
                }
            )
            .sort("importance_score", -1)
            .limit(2)
        )
        for chunk in await cursor.to_list(length=2):
            key = str(chunk.get("_id"))
            if key not in seen_ids:
                seen_ids.add(key)
                results.append(chunk)
        if len(results) >= 8:
            break

    # Last resort: highest-importance chunks of any kind.
    if not results:
        cursor = (
            repository_chunks_collection.find(
                {"repository_id": repository_id, "user_id": user_id}
            )
            .sort("importance_score", -1)
            .limit(8)
        )
        results = await cursor.to_list(length=8)

    return results


def _pack_evidence(chunks: list[dict], budget_chars: int) -> tuple[str, list[dict]]:
    """Pack chunks into a citation-keyed evidence block.

    Every source gets a stable SRC-### id that the model MUST cite in its
    answer; the answer layer verifies cited ids against this set, so a
    fabricated id or path is detectable deterministically.

    Guarantee: whenever at least one chunk with content exists, AT LEAST ONE
    source is packed — the first chunk is truncated to fit the budget rather
    than dropped. (A budget smaller than one chunk previously broke out of
    the loop before packing anything, which made perfectly indexed repos
    answer "no indexed source code".)
    """
    blocks: list[str] = []
    sources: list[dict] = []
    total = 0

    def build_block(source_id, content, truncated_note, symbol_names):
        header = (
            f"[{source_id}]{truncated_note}\n"
            f"FILE: {chunk.get('path', 'unknown')}\n"
            f"LINES: {chunk.get('start_line', 1)}-{chunk.get('end_line', 1)}\n"
        )
        symbol_line = ""
        if symbol_names:
            symbol_line = f"SYMBOLS: {', '.join(symbol_names[:6])}\n"
        return f"{header}{symbol_line}```text\n{content}\n```"

    for index, chunk in enumerate(chunks, start=1):
        content = str(chunk.get("content", "")).strip()
        if not content:
            continue

        source_id = f"SRC-{index:03d}"
        symbol_names = [
            str(name) for name in chunk.get("symbol_names", [])
            if str(name) != "<module>"
        ]

        truncated_note = ""
        if len(content) > MAX_CHARS_PER_CHUNK:
            content = content[:MAX_CHARS_PER_CHUNK]
            truncated_note = " (excerpt)"

        block = build_block(source_id, content, truncated_note, symbol_names)

        if total + len(block) > budget_chars and index == 1:
            # First chunk must ALWAYS make it in: truncate to whatever fits.
            overhead = len(block) - len(content)
            allowance = max(200, budget_chars - overhead - 20)
            content = content[:allowance]
            truncated_note = " (excerpt)"
            block = build_block(source_id, content, truncated_note, symbol_names)

        if total + len(block) > budget_chars:
            break
        total += len(block)
        blocks.append(block)

        sources.append(
            {
                "id": source_id,
                "path": chunk.get("path", "unknown"),
                "start_line": int(chunk.get("start_line", 1)),
                "end_line": int(chunk.get("end_line", 1)),
                "reason": (
                    "Matched symbols: " + ", ".join(symbol_names[:4]) + "."
                    if symbol_names
                    else f"Relevant code from {chunk.get('path', '')}."
                ),
            }
        )

    return "\n\n".join(blocks), sources


async def _latest_repo_summary(repository_id: ObjectId) -> str:
    doc = await repository_summaries_collection.find_one(
        {"repository_id": repository_id, "level": "repository", "target": "/"},
        sort=[("updated_at", -1)],
    )
    if not doc:
        return ""
    summary = doc.get("summary")
    if isinstance(summary, dict):
        return json_compact(summary)[:900]
    return str(summary)[:900]


async def _relevant_module_summaries(
    repository_id: ObjectId, file_paths: set[str | None]
) -> str:
    module_prefixes: set[str] = set()
    for path in file_paths:
        if not path:
            continue
        parts = path.split("/")
        if len(parts) > 1:
            module_prefixes.add(parts[0])

    if not module_prefixes:
        return ""

    docs = await repository_summaries_collection.find(
        {
            "repository_id": repository_id,
            "level": "module",
            "target": {"$in": list(module_prefixes)},
        }
    ).to_list(length=6)

    parts: list[str] = []
    for doc in docs[:3]:
        summary = doc.get("summary")
        if isinstance(summary, dict):
            text = summary.get("purpose") or json_compact(summary)
        else:
            text = str(summary)
        parts.append(f"{doc.get('target')}: {text[:350]}")

    return "\n".join(parts)


def json_compact(value: Any) -> str:
    try:
        import json

        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return str(value)
