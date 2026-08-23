"""Import reference resolution.

Turns raw import strings ("./utils/auth", "app.services.auth",
"github.com/org/repo/internal/store", "com.acme.user.User") into
repository-relative file paths so the dependency graph reflects how the
code actually connects instead of storing opaque strings.

Unresolvable references become typed external nodes (npm packages, stdlib,
third-party modules) which still feed technology analysis.
"""

import os
import re
from dataclasses import dataclass, field

JS_EXTENSIONS = [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte", ".json"]
JS_INDEX_CANDIDATES = [
    stem + "/index" + extension
    for stem in [""]
    for extension in [".ts", ".tsx", ".js", ".jsx", ".mjs"]
]

# Callee names too generic to be worth resolving into call edges.
GENERIC_CALLEES = {
    "get", "set", "push", "pop", "map", "filter", "reduce", "join", "split",
    "trim", "replace", "append", "add", "remove", "find", "index", "keys",
    "values", "items", "items", "print", "format", "str", "int", "float",
    "list", "dict", "len", "open", "close", "read", "write", "update",
    "delete", "create", "save", "then", "catch", "toString", "includes",
    "forEach", "slice", "splice", "concat", "bind", "call", "apply",
}


@dataclass
class RepoModuleIndex:
    """Lookup structures built once per repository."""

    # normalized path set for O(1) existence checks
    paths: set[str] = field(default_factory=set)

    # "src/utils/auth" -> "src/utils/auth.ts"
    js_by_stem: dict[str, str] = field(default_factory=dict)

    # python dotted suffix -> path ("services.auth" -> "app/services/auth.py")
    py_by_suffix: dict[str, str] = field(default_factory=dict)

    # java-style suffix -> path ("com/x/y/User.java")
    java_by_suffix: dict[str, str] = field(default_factory=dict)

    # go: directory prefix -> representative file
    go_by_dir: dict[str, str] = field(default_factory=dict)


def build_module_index(records: list[dict]) -> RepoModuleIndex:
    index = RepoModuleIndex()

    for record in records:
        path = record["path"].replace("\\", "/")
        language = record.get("language", "")
        index.paths.add(path)

        if record.get("category") != "source":
            continue

        if language in {"JavaScript", "TypeScript"} or record["extension"] in {
            ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"
        }:
            stem = os.path.splitext(path)[0]
            index.js_by_stem.setdefault(stem, path)

        elif language == "Python" or record["extension"] == ".py":
            stem = path[:-3] if path.endswith(".py") else os.path.splitext(path)[0]
            dotted = stem.replace("/", ".")
            parts = dotted.split(".")
            # Register every dotted suffix so both src-layouts and flat
            # layouts resolve.
            for offset in range(len(parts)):
                suffix = ".".join(parts[offset:])
                index.py_by_suffix.setdefault(suffix, path)

        elif language == "Java":
            slashed = path.replace("/", "/")
            index.java_by_suffix.setdefault(slashed, path)

        elif language == "Go":
            directory = os.path.dirname(path)
            index.go_by_dir.setdefault(directory, path)

    return index


def _resolve_js(reference: str, importer_path: str, index: RepoModuleIndex,
                tsconfig_paths: dict[str, str] | None = None) -> str | None:
    if not reference:
        return None

    if reference.startswith("."):
        base_dir = os.path.dirname(importer_path)
        joined = os.path.normpath(os.path.join(base_dir, reference)).replace("\\", "/")

        candidates = [joined]
        stem, extension = os.path.splitext(joined)
        if extension and extension in {".js", ".jsx", ".mjs"}:
            # TypeScript convention: import "./x.js" may mean "./x.ts"
            for replacement in (".ts", ".tsx"):
                candidates.append(stem + replacement)
        else:
            candidates.extend(stem + ext for ext in JS_EXTENSIONS)
        candidates.extend(stem + "/index" + ext for ext in [".ts", ".tsx", ".js", ".jsx"])

        for candidate in candidates:
            if candidate in index.paths:
                return candidate
        return None

    # Alias support: "@/components/Button" or "~/lib/x" -> configured roots,
    # falling back to the conventional "src/" mapping used by most tooling.
    alias_match = re.match(r"^([@~])/?(.*)$", reference)
    if alias_match:
        alias, rest = alias_match.groups()
        roots: list[str] = []
        if tsconfig_paths:
            for pattern_root in tsconfig_paths.values():
                roots.append(pattern_root)
        roots.extend(["src", "lib", "app", ""])
        for root in roots:
            candidate_base = f"{root}/{rest}" if root else rest
            stem = candidate_base
            candidates = [stem] + [stem + ext for ext in JS_EXTENSIONS]
            candidates += [stem + "/index" + ext for ext in [".ts", ".tsx", ".js", ".jsx"]]
            for candidate in candidates:
                if candidate in index.paths:
                    return candidate
    return None


def _resolve_python(reference: str, importer_path: str, index: RepoModuleIndex) -> str | None:
    relative_match = re.match(r"^(\.+)(.*)$", reference)
    if relative_match:
        dots, module_part = relative_match.groups()
        level = len(dots)
        importer_parts = importer_path[:-3].split("/") if importer_path.endswith(".py") else (
            os.path.splitext(importer_path)[0].split("/")
        )
        # Directory of the importing module:
        base_parts = importer_parts[:-1]
        # Each dot beyond the first moves up one more package.
        up = level - 1
        if up > len(base_parts):
            return None
        target_parts = base_parts[: len(base_parts) - up] if up else base_parts
        if module_part:
            target_parts = target_parts + module_part.split(".")
        candidate_file = "/".join(target_parts) + ".py"
        candidate_package = "/".join(target_parts) + "/__init__.py"
        if candidate_file in index.paths:
            return candidate_file
        if candidate_package in index.paths:
            return candidate_package
        return None

    # Absolute import: dotted-suffix lookup handles both flat and src layouts.
    cleaned = reference.strip(".")
    return index.py_by_suffix.get(cleaned)


def _resolve_go(reference: str, go_module: str | None, index: RepoModuleIndex) -> str | None:
    if not go_module:
        return None
    if not reference.startswith(go_module):
        return None
    sub_path = reference[len(go_module):].strip("/")
    if not sub_path:
        return None
    direct = index.go_by_dir.get(sub_path)
    if direct:
        return direct
    # Any Go file below that directory.
    prefix = sub_path + "/"
    for directory, file_path in sorted(index.go_by_dir.items()):
        if directory.startswith(prefix):
            return file_path
    return None


def _resolve_java(reference: str, index: RepoModuleIndex) -> str | None:
    if reference.endswith(".*"):
        return None
    candidate = reference.replace(".", "/") + ".java"
    if candidate in index.paths:
        return candidate
    suffix = "/" + candidate
    for path in index.java_by_suffix:
        if path.endswith(suffix):
            return path
    return None


def external_id_for(reference: str, language: str) -> str:
    ref = reference.strip(".")
    if language in {"JavaScript", "TypeScript"} and ref.startswith("@"):
        segments = ref.split("/")
        return "external:" + "/".join(segments[:2])
    if language == "Python":
        return "external:" + ref.split(".")[0]
    if language == "Go":
        segments = ref.split("/")
        # e.g. github.com/gin-gonic/gin -> keep last two segments
        return "external:" + "/".join(segments[-2:]) if len(segments) >= 2 else f"external:{ref}"
    if language == "Java":
        return "external:" + ".".join(ref.split(".")[:3]) if "." in ref else f"external:{ref}"
    return f"external:{ref}"


def resolve_imports(
    file_path: str,
    language: str,
    imports: list[dict],
    index: RepoModuleIndex,
    go_module: str | None = None,
    tsconfig_paths: dict[str, str] | None = None,
) -> list[dict]:
    """Returns edges: {from_path, to_path|None, to_reference, type, external_id|None}."""
    edges: list[dict] = []
    seen: set[str] = set()

    for imported in imports:
        reference = str(imported.get("source") or "").strip()
        if not reference:
            continue

        resolved: str | None = None
        if language in {"JavaScript", "TypeScript"}:
            resolved = _resolve_js(reference, file_path, index, tsconfig_paths)
        elif language == "Python":
            resolved = _resolve_python(reference, importer_path=file_path, index=index)
        elif language == "Go":
            resolved = _resolve_go(reference, go_module, index)
        elif language == "Java":
            resolved = _resolve_java(reference, index)

        dedupe_key = f"{file_path}->{resolved or reference}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        edge = {
            "from_path": file_path,
            "to_reference": reference,
            "type": "imports",
        }
        if resolved and resolved != file_path:
            edge["to_path"] = resolved
            edge["external"] = False
        else:
            edge["to_path"] = None
            edge["external"] = True
            edge["external_id"] = external_id_for(reference, language)
        edges.append(edge)

    return edges


def resolve_calls(
    file_path: str,
    calls: list[dict],
    symbols_by_name: dict[str, list[tuple[str, dict]]],
    max_per_file: int = 200,
) -> list[dict]:
    """Resolve call expressions into symbol call edges using a name index."""
    edges: list[dict] = []

    for call in calls[:max_per_file]:
        raw_callee = str(call.get("callee") or "").strip()
        if not raw_callee or raw_callee.lower() in GENERIC_CALLEES:
            continue

        candidates = [raw_callee]
        last_segment = raw_callee.rsplit(".", 1)[-1]
        if last_segment != raw_callee:
            candidates.append(last_segment)

        target = None
        for candidate in candidates:
            definitions = symbols_by_name.get(candidate)
            if definitions:
                target = definitions[0]
                break

        if not target:
            continue

        target_path, target_symbol = target
        if target_path == file_path and (
            not call.get("caller") or call["caller"].rsplit(".", 1)[-1] == target_symbol["name"]
        ):
            continue

        caller_symbol = (call.get("caller") or "").rsplit(".", 1)[-1] or "<module>"

        edges.append(
            {
                "from_path": file_path,
                "to_path": target_path,
                "to_reference": f"{caller_symbol}() -> {target_symbol['name']}()",
                "symbol_from": caller_symbol,
                "symbol_to": target_symbol["name"],
                "type": "calls",
            }
        )

    seen: set = set()
    unique_edges: list[dict] = []
    for edge in edges:
        key = (edge["from_path"], edge["to_path"], edge["symbol_from"], edge["symbol_to"])
        if key in seen:
            continue
        seen.add(key)
        unique_edges.append(edge)
    return unique_edges
