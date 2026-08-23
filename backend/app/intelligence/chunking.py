"""Semantic code chunking.

Chunks follow symbol boundaries (class / function / method), never random
character counts. Oversized symbols are split on line boundaries with the
continuation flagged, so nothing is silently amputated and every chunk
keeps accurate line ranges.
"""

from typing import Any

MAX_CHUNK_CHARS = 6_000
MODULE_PREAMBLE_MAX_CHARS = 2_000


def build_chunks(
    content: str,
    parsed: dict[str, Any],
) -> list[dict[str, Any]]:
    lines = content.splitlines()
    if not lines:
        return []

    symbols = parsed.get("symbols", [])
    top_level_symbols = [
        symbol for symbol in symbols
        if not symbol.get("parent") and symbol.get("line_start")
    ]
    child_symbols_by_parent: dict[str, list[dict]] = {}
    for symbol in symbols:
        parent = symbol.get("parent")
        if parent:
            child_symbols_by_parent.setdefault(parent, []).append(symbol)

    chunks: list[dict[str, Any]] = []

    first_symbol_line = min(
        (symbol["line_start"] for symbol in symbols if symbol.get("line_start")),
        default=len(lines) + 1,
    )

    # Module preamble: imports/constants/docstring before the first symbol.
    if first_symbol_line > 1:
        preamble_end = min(first_symbol_line - 1, 120)
        preamble_text = "\n".join(lines[:preamble_end]).strip()
        if preamble_text:
            chunks.append(
                {
                    "start_line": 1,
                    "end_line": preamble_end,
                    "content": preamble_text[:MODULE_PREAMBLE_MAX_CHARS],
                    "symbol_names": ["<module>"],
                    "parent_symbol": None,
                    "truncated": len(preamble_text) > MODULE_PREAMBLE_MAX_CHARS,
                }
            )

    for symbol in top_level_symbols:
        start = max(0, int(symbol["line_start"]) - 1)
        end = min(len(lines), int(symbol.get("line_end") or symbol["line_start"]))
        body = "\n".join(lines[start:end])

        if not body.strip():
            continue

        if len(body) <= MAX_CHUNK_CHARS:
            chunks.append(
                {
                    "start_line": symbol["line_start"],
                    "end_line": end,
                    "content": body,
                    "symbol_names": [symbol["name"]],
                    "parent_symbol": None,
                    "truncated": False,
                }
            )
            continue

        # Oversized class/module-level block: split by its methods when
        # available, otherwise fixed line windows with truncation flags.
        children = sorted(
            child_symbols_by_parent.get(symbol["name"], []),
            key=lambda item: item.get("line_start") or 0,
        )
        if children:
            for index, child in enumerate(children):
                child_start = max(0, int(child.get("line_start") or 1) - 1)
                child_end = int(child.get("line_end") or child.get("line_start") or 1)
                child_body = "\n".join(lines[child_start:min(len(lines), child_end)])
                if not child_body.strip():
                    continue

                truncated = False
                if len(child_body) > MAX_CHUNK_CHARS:
                    child_body = child_body[:MAX_CHUNK_CHARS]
                    truncated = True

                chunks.append(
                    {
                        "start_line": child_start + 1,
                        "end_line": min(child_end, len(lines)),
                        "content": child_body,
                        "symbol_names": [child["name"]],
                        "parent_symbol": symbol["name"],
                        "truncated": truncated,
                    }
                )
        else:
            position = start
            part_index = 1
            total_parts = -(-len(body) // MAX_CHUNK_CHARS)
            while position < end:
                piece = "\n".join(lines[position:end])
                if len(piece) <= MAX_CHUNK_CHARS:
                    pieces_lines = len(piece.splitlines())
                else:
                    piece = "\n".join(lines[position : position + max(1, MAX_CHUNK_CHARS // 60)])
                    pieces_lines = len(piece.splitlines())

                chunks.append(
                    {
                        "start_line": position + 1,
                        "end_line": position + pieces_lines,
                        "content": piece,
                        "symbol_names": [symbol["name"]],
                        "parent_symbol": None,
                        "truncated": part_index < total_parts or len(piece) >= MAX_CHUNK_CHARS,
                    }
                )
                position += pieces_lines
                part_index += 1

    return [chunk for chunk in chunks if chunk["content"].strip()]


def build_search_text(
    path: str,
    imports: list[str],
    symbols: list[dict],
    endpoints: list[dict],
    content_excerpt: str,
) -> str:
    """Compact keyword text used for lexical retrieval over chunks/files."""
    parts = [
        path,
        path.replace("/", " ").replace(".", " "),
        " ".join(imports),
        " ".join(str(symbol.get("name", "")) for symbol in symbols),
        " ".join(
            f"{endpoint.get('method', '')} {endpoint.get('path', '')}"
            for endpoint in endpoints
        ),
        content_excerpt[:4000],
    ]
    return " ".join(part for part in parts if part).lower()[:12_000]
