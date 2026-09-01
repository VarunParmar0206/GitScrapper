"""Tree-sitter based structural parser for JavaScript, TypeScript, TSX,
Go and Java.

Produces the same normalized result as the Python parser so downstream
stages are language-agnostic. Traversal is programmatic (no query files),
which keeps symbol parent/export context accurate.
"""

import re
import sys

from app.intelligence.parsing.heuristics import (
    associate_handlers,
    extract_db_models,
    extract_endpoints,
    extract_env_variables,
)

sys.setrecursionlimit(max(sys.getrecursionlimit(), 6000))

AVAILABLE = False

try:
    from tree_sitter import Language, Parser

    import tree_sitter_javascript as _ts_javascript
    import tree_sitter_typescript as _ts_typescript
    import tree_sitter_go as _ts_go
    import tree_sitter_java as _ts_java

    LANGUAGES = {
        "javascript": Language(_ts_javascript.language()),
        "typescript": Language(_ts_typescript.language_typescript()),
        "tsx": Language(_ts_typescript.language_tsx()),
        "go": Language(_ts_go.language()),
        "java": Language(_ts_java.language()),
    }

    def _make_parser(language):
        try:
            return Parser(language)
        except TypeError:
            parser = Parser()
            try:
                parser.set_language(language)
            except AttributeError:
                parser.language = language
            return parser

    _PARSERS: dict[str, "Parser"] = {}

    def get_parser(family: str):
        if family not in _PARSERS:
            _PARSERS[family] = _make_parser(LANGUAGES[family])
        return _PARSERS[family]

    AVAILABLE = True
except Exception:
    AVAILABLE = False


_IMPORT_DEFAULT_RE = re.compile(r"import\s+([A-Za-z_$][\w$]*)\s+from")
_IMPORT_NAMESPACE_RE = re.compile(r"\*\s+as\s+([A-Za-z_$][\w$]*)")
_IMPORT_NAMED_RE = re.compile(r"\{([^}]*)\}")
_STRING_RE = re.compile(r"^['\"`](.*)['\"`]$", re.DOTALL)


def parse(family: str, content: str, file_path: str) -> dict:
    parser = get_parser(family)
    tree = parser.parse(content.encode("utf-8"))
    root = tree.root_node

    if family in ("javascript", "typescript", "tsx"):
        result = _parse_js_family(content, root, family)
    elif family == "go":
        result = _parse_go(content, root)
    elif family == "java":
        result = _parse_java(content, root)
    else:
        raise ValueError(f"Unsupported tree-sitter family: {family}")

    endpoints = extract_endpoints(content)
    # Keep structural endpoints (e.g. python-style) then merge heuristic ones.
    merged = {("endpoint", e["method"], e["path"], e["line"]): e for e in result["endpoints"]}
    for endpoint in endpoints:
        key = ("endpoint", endpoint["method"], endpoint["path"], endpoint["line"])
        merged.setdefault(key, endpoint)
    result["endpoints"] = sorted(merged.values(), key=lambda item: item["line"])
    associate_handlers(result["endpoints"], result["symbols"])

    if not result["env_variables"]:
        result["env_variables"] = extract_env_variables(content)
    if not result["db_models"]:
        result["db_models"] = extract_db_models(content)

    result["language"] = {
        "javascript": "JavaScript",
        "typescript": "TypeScript",
        "tsx": "TypeScript",
        "go": "Go",
        "java": "Java",
    }[family]

    return result


# =====================================================
# HELPERS
# =====================================================

def _text(node, source_bytes: bytes) -> str:
    """Node text via BYTE offsets against the encoded source.

    Tree-sitter node offsets are always byte offsets into the buffer that
    was parsed (`content.encode("utf-8")`). Slicing the DECODED string with
    them silently corrupted every symbol whose file contained any multi-byte
    character before it (e.g. a Unicode chess glyph), turning names into
    fragments like "ode] || ENGINE_".
    """
    return source_bytes[node.start_byte : node.end_byte].decode(
        "utf-8", errors="replace"
    )


def _unquote(value: str) -> str:
    match = _STRING_RE.match(value.strip())
    return match.group(1) if match else value


def _line(node) -> int:
    return node.start_point[0] + 1


def _end_line(node) -> int:
    return node.end_point[0] + 1


def _base_result(family: str) -> dict:
    return {
        "parser": "tree_sitter",
        "parse_ok": True,
        "symbols": [],
        "imports": [],
        "exports": [],
        "endpoints": [],
        "env_variables": [],
        "db_models": [],
        "calls": [],
        "line_count": 0,
    }


# =====================================================
# JAVASCRIPT / TYPESCRIPT / TSX
# =====================================================

_CLASS_TYPES = {"class_declaration", "abstract_class_declaration"}
_FUNCTION_TYPES = {"function_declaration", "generator_function_declaration"}
_TYPE_SYMBOL_TYPES = {
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}


def _parse_js_family(content: str, root, family: str) -> dict:
    result = _base_result(family)
    result["line_count"] = content.count("\n") + 1

    source_bytes = content.encode("utf-8")
    symbols = result["symbols"]
    calls = result["calls"]
    exports = result["exports"]

    scope_stack: list[dict] = []

    def nearest_callable() -> str | None:
        for frame in reversed(scope_stack):
            if frame["kind"] == "callable":
                return frame["qualified"]
        return None

    def nearest_class() -> str | None:
        for frame in reversed(scope_stack):
            if frame["kind"] == "class":
                return frame["name"]
        return None

    def add_call(callee_node, line: int) -> None:
        if callee_node is None:
            return
        if callee_node.type == "identifier":
            callee = _text(callee_node, source_bytes)
        elif callee_node.type == "member_expression":
            property_node = callee_node.child_by_field_name("property")
            callee = _text(property_node, source_bytes) if property_node else None
        else:
            callee = None
        if not callee:
            return
        calls.append(
            {
                "caller": nearest_callable(),
                "callee": callee,
                "line": line,
            }
        )

    def visit(node, exported: bool) -> None:
        node_type = node.type

        if node_type == "import_statement":
            source_node = node.child_by_field_name("source")
            source_text = _unquote(_text(source_node, source_bytes)) if source_node else ""
            statement = _text(node, source_bytes)
            names: list[str] = []
            default_match = _IMPORT_DEFAULT_RE.search(statement)
            if default_match:
                names.append(default_match.group(1))
            namespace_match = _IMPORT_NAMESPACE_RE.search(statement)
            if namespace_match:
                names.append(namespace_match.group(1))
            named_match = _IMPORT_NAMED_RE.search(statement)
            if named_match:
                names.extend(
                    part.split(" as ")[0].strip()
                    for part in named_match.group(1).split(",")
                    if part.strip()
                )
            result["imports"].append(
                {
                    "source": source_text,
                    "names": names,
                    "alias": None,
                    "is_relative": source_text.startswith("."),
                    "line": _line(node),
                }
            )
            return

        if node_type == "export_statement":
            declaration = node.child_by_field_name("declaration")
            if declaration is not None:
                visit(declaration, True)
            else:
                for child in node.children:
                    if child.type in {"identifier", "member_expression"}:
                        exports.append(
                            {"name": _text(child, source_bytes), "type": "symbol", "line": _line(child)}
                        )
            return

        if node_type in _CLASS_TYPES:
            name_node = node.child_by_field_name("name")
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            symbols.append(
                _symbol(name, "class", _line(node), _end_line(node), nearest_class(), exported)
            )
            scope_stack.append({"kind": "class", "name": name})
            for child in node.children:
                visit(child, exported)
            scope_stack.pop()
            return

        if node_type in _FUNCTION_TYPES:
            name_node = node.child_by_field_name("name")
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            symbols.append(
                _symbol(name, "function", _line(node), _end_line(node), nearest_class(), exported)
            )
            scope_stack.append({"kind": "callable", "qualified": name})
            for child in node.children:
                visit(child, exported)
            scope_stack.pop()
            return

        if node_type in _TYPE_SYMBOL_TYPES:
            name_node = node.child_by_field_name("name")
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            symbols.append(
                _symbol(
                    name,
                    _TYPE_SYMBOL_TYPES[node_type],
                    _line(node),
                    _end_line(node),
                    nearest_class(),
                    exported,
                )
            )
            return

        if node_type == "variable_declarator":
            name_node = node.child_by_field_name("name")
            value_node = node.child_by_field_name("value")
            if (
                name_node is not None
                and value_node is not None
                and value_node.type in {"arrow_function", "function_expression", "function"}
            ):
                name = _text(name_node, source_bytes)
                symbols.append(
                    _symbol(
                        name,
                        "function",
                        _line(node),
                        _end_line(value_node),
                        nearest_class(),
                        exported,
                    )
                )
                scope_stack.append({"kind": "callable", "qualified": name})
                visit(value_node, exported)
                scope_stack.pop()
                return

        if node_type == "method_definition":
            name_node = node.child_by_field_name("name")
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            owner = nearest_class()
            qualified = f"{owner}.{name}" if owner else name
            symbols.append(
                _symbol(name, "method", _line(node), _end_line(node), owner, exported)
            )
            scope_stack.append({"kind": "callable", "qualified": qualified})
            for child in node.children:
                visit(child, exported)
            scope_stack.pop()
            return

        if node_type == "call_expression":
            add_call(node.child_by_field_name("function"), _line(node))
            for child in node.children:
                visit(child, exported)
            return

        child_exported = exported or node_type == "export_statement"
        for child in node.children:
            visit(child, child_exported)

    visit(root, False)
    return result


# =====================================================
# GO
# =====================================================

def _parse_go(content: str, root) -> dict:
    result = _base_result("go")
    result["line_count"] = content.count("\n") + 1

    source_bytes = content.encode("utf-8")
    symbols = result["symbols"]
    calls = result["calls"]

    scope_stack: list[str] = []

    def visit(node) -> None:
        node_type = node.type

        if node_type == "function_declaration":
            name_node = node.child_by_field_name("name")
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            symbols.append(_symbol(name, "function", _line(node), _end_line(node)))
            scope_stack.append(name)
            for child in node.children:
                visit(child)
            scope_stack.pop()
            return

        if node_type == "method_declaration":
            name_node = node.child_by_field_name("name")
            receiver_node = node.child_by_field_name("receiver")
            receiver = ""
            if receiver_node is not None:
                receiver_text = _text(receiver_node, source_bytes).strip("()")
                parts = [part for part in receiver_text.replace("*", " ").split() if part]
                receiver = parts[-1] if parts else ""
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            symbols.append(
                _symbol(name, "method", _line(node), _end_line(node), parent=receiver)
            )
            scope_stack.append(f"{receiver}.{name}" if receiver else name)
            for child in node.children:
                visit(child)
            scope_stack.pop()
            return

        if node_type == "type_spec":
            name_node = node.child_by_field_name("name")
            type_node = node.child_by_field_name("type")
            if name_node is not None and type_node is not None:
                symbol_type = (
                    "struct" if type_node.type == "struct_type"
                    else "interface" if type_node.type == "interface_type"
                    else None
                )
                if symbol_type:
                    name = _text(name_node, source_bytes)
                    symbols.append(
                        _symbol(name, symbol_type, _line(node), _end_line(node))
                    )
                    if symbol_type == "struct" and "gorm.Model" in _text(type_node, source_bytes):
                        result["db_models"].append(name)
            return

        if node_type == "import_spec":
            path_node = node.child_by_field_name("path")
            alias = None
            if node.named_child_count:
                first = node.named_children[0]
                if first.type == "import_spec_list":
                    pass
            children = [c for c in node.children if c.type not in {"interpreted_string_literal"}]
            if children:
                alias_candidate = children[0]
                if alias_candidate.type == "package_identifier":
                    alias = _text(alias_candidate, source_bytes)
            if path_node is not None:
                result["imports"].append(
                    {
                        "source": _unquote(_text(path_node, source_bytes)),
                        "names": [],
                        "alias": alias,
                        "is_relative": False,
                        "line": _line(node),
                    }
                )
            return

        if node_type == "call_expression":
            function_node = node.child_by_field_name("function")
            callee = None
            if function_node is not None:
                if function_node.type == "identifier":
                    callee = _text(function_node, source_bytes)
                elif function_node.type == "selector_expression":
                    property_node = function_node.child_by_field_name("field")
                    callee = _text(property_node, source_bytes) if property_node else None
            caller = scope_stack[-1] if scope_stack else None
            if callee:
                calls.append({"caller": caller, "callee": callee, "line": _line(node)})
            for child in node.children:
                visit(child)
            return

        for child in node.children:
            visit(child)

    visit(root)
    return result


# =====================================================
# JAVA
# =====================================================

_CLASS_DECLARATION_TYPES = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
}


def _parse_java(content: str, root) -> dict:
    result = _base_result("java")
    result["line_count"] = content.count("\n") + 1

    source_bytes = content.encode("utf-8")
    symbols = result["symbols"]
    calls = result["calls"]

    class_stack: list[str] = []
    callable_stack: list[str] = []

    def visit(node) -> None:
        node_type = node.type

        if node_type in _CLASS_DECLARATION_TYPES:
            name_node = node.child_by_field_name("name")
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            symbols.append(
                _symbol(
                    name,
                    _CLASS_DECLARATION_TYPES[node_type],
                    _line(node),
                    _end_line(node),
                    parent=class_stack[-1] if class_stack else None,
                )
            )
            class_stack.append(name)
            for child in node.children:
                visit(child)
            class_stack.pop()
            return

        if node_type in {"method_declaration", "constructor_declaration"}:
            name_node = node.child_by_field_name("name")
            name = _text(name_node, source_bytes) if name_node else "<anonymous>"
            owner = class_stack[-1] if class_stack else None
            symbols.append(
                _symbol(name, "method", _line(node), _end_line(node), parent=owner)
            )
            callable_stack.append(f"{owner}.{name}" if owner else name)
            for child in node.children:
                visit(child)
            callable_stack.pop()
            return

        if node_type == "import_declaration":
            statement = _text(node, source_bytes)
            source = statement
            source = re.sub(r"^import\s+", "", source)
            source = re.sub(r"^static\s+", "", source)
            source = source.rstrip(";").strip()
            if source:
                result["imports"].append(
                    {
                        "source": source,
                        "names": [source.rsplit(".", 1)[-1]],
                        "alias": None,
                        "is_relative": False,
                        "line": _line(node),
                    }
                )
            return

        if node_type == "method_invocation":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                calls.append(
                    {
                        "caller": callable_stack[-1] if callable_stack else None,
                        "callee": _text(name_node, source_bytes),
                        "line": _line(node),
                    }
                )
            for child in node.children:
                visit(child)
            return

        for child in node.children:
            visit(child)

    visit(root)
    return result


def _symbol(
    name: str,
    symbol_type: str,
    line_start: int,
    line_end: int,
    parent: str | None = None,
    exported: bool = True,
) -> dict:
    return {
        "name": name,
        "type": symbol_type,
        "line_start": line_start,
        "line_end": max(line_end, line_start),
        "parent": parent,
        "decorators": [],
        "docstring": "",
        "signature": None,
        "is_exported": exported,
    }
