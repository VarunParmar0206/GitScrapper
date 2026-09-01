"""Regex fallback parser.

Used for languages without structural support and as a degradation target
when a structural parser crashes. Best-effort only: symbols, imports,
endpoints, env vars. Never throws.
"""

import re

from app.intelligence.parsing.heuristics import (
    associate_handlers,
    extract_db_models,
    extract_endpoints,
    extract_env_variables,
)
from app.intelligence.parsing.languages import detect_language

CLASS_RE = re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?(?:class|struct|interface|enum)\s+([A-Za-z0-9_]+)")
FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:lic|lic static)?\s+)?(?:async\s+)?(?:function|fn|def)\s+([A-Za-z0-9_]+)"
)
ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z0-9_]+)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z0-9_]+)\s*=>"
)
GO_FUNC_RE = re.compile(r"^func\s+(?:\([^)]+\)\s+)?([A-Za-z0-9_]+)\s*\(")
GO_TYPE_RE = re.compile(r"^type\s+([A-Za-z0-9_]+)\s+(struct|interface)\b")
IMPORT_JS_RE = re.compile(r"""import\s+[^'"]*?from\s+['"]([^'"]+)['"]""")
REQUIRE_RE = re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)""")
IMPORT_PY_RE = re.compile(r"^\s*import\s+([A-Za-z0-9_.]+)")
FROM_PY_RE = re.compile(r"^\s*from\s+(\.+[A-Za-z0-9_.]*|[A-Za-z0-9_.]+)\s+import\s+(.+)$")
IMPORT_GO_RE = re.compile(r"""^\s*(?:_\s+|([A-Za-z0-9_.]+)\s+)?["']([^"']+)["']""")
IMPORT_JAVA_RE = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z0-9_.]+)\s*;")
INDENTATION_FUNC_RE = re.compile(r"^(\s*)(?:async\s+)?def\s+([A-Za-z0-9_]+)")
INDENTATION_CLASS_RE = re.compile(r"^(\s*)class\s+([A-Za-z0-9_]+)")

# Brace-block search must stay bounded: pathological one-liner soup can't
# make us scan an entire huge file per symbol.
_MAX_BRACE_SCAN_LINES = 2_000


def _last_nonblank_line(lines: list[str]) -> int:
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].strip():
            return index + 1
    return len(lines)


def _brace_block_end(lines: list[str], start_index: int) -> int | None:
    """1-based end line of the {...} block opening on/after start_index.

    Depth is counted naively (string/comment contents can skew it), which
    is acceptable for a best-effort FALLBACK range: the result is always
    bounded and never overlaps the next symbol arbitrarily.
    Returns None when no balanced block is found within the scan budget.
    """
    depth = 0
    seen_open = False
    for offset in range(_MAX_BRACE_SCAN_LINES):
        index = start_index + offset
        if index >= len(lines):
            break
        line = lines[index]
        for char in line:
            if char == "{":
                depth += 1
                seen_open = True
            elif char == "}":
                depth -= 1
                if seen_open and depth <= 0:
                    return index + 1
    return None


def _assign_brace_language_ranges(symbols: list[dict], lines: list[str]) -> None:
    """Bound each symbol's range by its brace block (or the next symbol)."""
    ordered = sorted(symbols, key=lambda s: s["line_start"])
    starts = [s["line_start"] for s in ordered]
    file_end = _last_nonblank_line(lines)
    for position, symbol in enumerate(ordered):
        start_index = symbol["line_start"] - 1
        next_start = (
            starts[position + 1] - 1 if position + 1 < len(ordered) else len(lines)
        )
        end = _brace_block_end(lines, start_index)
        if end is None or end > next_start:
            # No resolvable block (single-statement funcs, heuristics miss):
            # fall back to just before the next symbol — bounded either way.
            end = max(symbol["line_start"], min(next_start, file_end))
        symbol["line_end"] = max(symbol["line_start"], end)


def _scope_end_line(lines: list[str], start_line: int, indent: int) -> int:
    """1-based last line of a scope opened at `indent` on `start_line`.

    A scope ends right before the first subsequent non-blank, non-comment
    line whose indentation is <= the opening indent — real Python block
    semantics, not just "wherever the next def happens to be".
    """
    for index in range(start_line, len(lines)):  # 0-based scan from next line
        line = lines[index]
        if not line.strip():
            continue
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        current_indent = len(line) - len(line.lstrip())
        if current_indent <= indent:
            return index  # previous 1-based line = index
    return len(lines)


def _close_python_ranges(symbols: list[dict], lines: list[str]) -> None:
    """Indentation-aware range closing for regex-parsed Python.

    Each def/class covers its real body (through nested defs and trailing
    statements at deeper indent) and closes at its true dedent point —
    never a signature-only one-liner, never an EOF explosion.
    """
    file_end = _last_nonblank_line(lines)
    for symbol in symbols:
        indent = symbol.pop("_indent", 0)
        raw_end = _scope_end_line(lines, symbol["line_start"], indent)
        end = min(raw_end, file_end)
        symbol["line_end"] = max(symbol["line_start"], end)

    # Sanity: ranges stay inside the file even if heuristics disagree.
    for symbol in symbols:
        if symbol["line_end"] < symbol["line_start"]:
            symbol["line_end"] = symbol["line_start"]
        symbol["line_end"] = min(symbol["line_end"], len(lines))


def parse(content: str, file_path: str) -> dict:
    language = detect_language(file_path)
    lines = content.splitlines()
    line_count = len(lines)

    symbols: list[dict] = []
    imports: list[dict] = []
    stack: list[tuple[int, str]] = []

    is_python = language == "Python"
    is_go = language == "Go"

    for index, line in enumerate(lines, start=1):
        stripped = line.rstrip()

        if is_python:
            indent_match = INDENTATION_CLASS_RE.match(stripped)
            if indent_match:
                indent = len(indent_match.group(1))
                while stack and stack[-1][0] >= indent:
                    stack.pop()
                symbol = _symbol(indent_match.group(2), "class", index, stack)
                symbol["_indent"] = indent
                symbols.append(symbol)
                stack.append((indent, indent_match.group(2)))
                continue

            indent_match = INDENTATION_FUNC_RE.match(stripped)
            if indent_match:
                indent = len(indent_match.group(1))
                while stack and stack[-1][0] >= indent:
                    stack.pop()
                name = indent_match.group(2)
                symbol_type = "method" if stack else "function"
                symbol = _symbol(name, symbol_type, index, stack)
                symbol["_indent"] = indent
                symbols.append(symbol)
                stack.append((indent, name))
                continue

            from_match = FROM_PY_RE.match(stripped)
            if from_match:
                names = [
                    name.strip()
                    for name in from_match.group(2).replace("(", "").replace(")", "").split(",")
                    if name.strip()
                ]
                imports.append(
                    {
                        "source": from_match.group(1),
                        "names": names,
                        "alias": None,
                        "is_relative": from_match.group(1).startswith("."),
                        "line": index,
                    }
                )
                continue

            import_match = IMPORT_PY_RE.match(stripped)
            if import_match:
                imports.append(
                    {
                        "source": import_match.group(1),
                        "names": [],
                        "alias": None,
                        "is_relative": False,
                        "line": index,
                    }
                )
                continue
        elif is_go:
            go_type = GO_TYPE_RE.match(stripped)
            if go_type:
                symbols.append(_symbol(go_type.group(1), go_type.group(2), index, []))
                continue
            go_func = GO_FUNC_RE.match(stripped)
            if go_func:
                symbols.append(_symbol(go_func.group(1), "function", index, []))
                continue
            if stripped.startswith("import ("):
                continue
            go_import = IMPORT_GO_RE.match(stripped)
            if go_import and '"' in stripped:
                imports.append(
                    {
                        "source": go_import.group(2),
                        "names": [],
                        "alias": go_import.group(1),
                        "is_relative": False,
                        "line": index,
                    }
                )
                continue
        else:
            class_match = CLASS_RE.match(stripped)
            if class_match:
                symbols.append(_symbol(class_match.group(1), "class", index, []))
                continue

            func_match = FUNC_RE.match(stripped) or ARROW_RE.match(stripped)
            if func_match:
                symbols.append(_symbol(func_match.group(1), "function", index, []))
                continue

            js_import = IMPORT_JS_RE.search(stripped)
            require_match = REQUIRE_RE.search(stripped)
            if js_import or require_match:
                source = js_import.group(1) if js_import else require_match.group(1)
                imports.append(
                    {
                        "source": source,
                        "names": [],
                        "alias": None,
                        "is_relative": source.startswith("."),
                        "line": index,
                    }
                )
                continue

            java_import = IMPORT_JAVA_RE.match(stripped)
            if java_import:
                imports.append(
                    {
                        "source": java_import.group(1),
                        "names": [],
                        "alias": None,
                        "is_relative": False,
                        "line": index,
                    }
                )
                continue

    # Realistic ranges: bounded bodies, never EOF explosions, never
    # signature-only one-liners.
    if is_python and symbols:
        _close_python_ranges(symbols, lines)
    elif symbols:
        _assign_brace_language_ranges(symbols, lines)

    endpoints = extract_endpoints(content)
    associate_handlers(endpoints, symbols)

    return {
        "language": language,
        "parser": "regex",
        "parse_ok": True,
        "symbols": symbols,
        "imports": imports,
        "exports": [],
        "endpoints": endpoints,
        "env_variables": extract_env_variables(content),
        "db_models": extract_db_models(content),
        "calls": [],
        "line_count": line_count,
    }


def _symbol(name: str, symbol_type: str, line: int, stack) -> dict:
    parent = stack[-1][1] if stack else None
    return {
        "name": name,
        "type": symbol_type,
        "line_start": line,
        "line_end": line,
        "parent": parent,
        "decorators": [],
        "docstring": "",
        "signature": None,
        "is_exported": True,
    }
