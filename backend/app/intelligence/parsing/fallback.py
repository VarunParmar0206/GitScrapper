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
                symbols.append(_symbol(indent_match.group(2), "class", index, stack, stack_indent=indent))
                stack.append((indent, indent_match.group(2)))
                continue

            indent_match = INDENTATION_FUNC_RE.match(stripped)
            if indent_match:
                indent = len(indent_match.group(1))
                while stack and stack[-1][0] >= indent:
                    stack.pop()
                name = indent_match.group(2)
                symbol_type = "method" if stack and any(True for _ in stack) else "function"
                symbols.append(_symbol(name, symbol_type, index, stack, stack_indent=indent))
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

    # Close python symbol ranges.
    for symbol in symbols:
        if not symbol.get("line_end") or symbol["line_end"] < symbol["line_start"]:
            symbol["line_end"] = line_count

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


def _symbol(name: str, symbol_type: str, line: int, stack, stack_indent: int | None = None) -> dict:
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
