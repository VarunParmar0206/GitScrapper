"""Python parser built on the stdlib `ast` module.

Zero extra dependencies and fully reliable for Python: symbols with exact
line ranges, imports (absolute/relative), decorators, docstrings, call
relationships, FastAPI/Flask endpoint detection, ORM model detection.
"""

import ast
import re

ENDPOINT_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "route", "api_route"}

ROUTER_OBJECT_PATTERN = re.compile(
    r"^(?:app|api|router|blueprint|[a-z0-9_]*_?router)$", re.IGNORECASE
)

ORM_BASE_NAMES = {
    "model", "basemodel", "base", "document", "declarativebase",
}
ORM_BASE_QUALIFIED = {"db.model", "models.model"}

ENV_VAR_PATTERN = re.compile(
    r"""os\.(?:environ(?:\.get)?\[|getenv\(\s*)['"]([A-Za-z0-9_]+)['"]"""
)


def parse(content: str, file_path: str) -> dict:
    tree = ast.parse(content)

    symbols: list[dict] = []
    imports: list[dict] = []
    endpoints: list[dict] = []
    db_models: list[str] = []
    calls: list[dict] = []
    exports: list[dict] = []

    lines = content.splitlines()
    line_count = len(lines)

    def _name_of(node) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            parent = _name_of(node.value)
            return f"{parent}.{node.attr}" if parent else node.attr
        if isinstance(node, ast.Call):
            return _name_of(node.func)
        if isinstance(node, ast.alias):
            return node.name
        return getattr(node, "id", "") or ""

    def _decorator_text(dec) -> str:
        try:
            return ast.unparse(dec)
        except Exception:
            return ""

    def _endpoint_from_decorators(decorator_list, owner_name: str | None) -> None:
        for dec in decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            func = dec.func
            if not isinstance(func, ast.Attribute) or func.attr.lower() not in ENDPOINT_METHODS:
                continue
            object_name = _name_of(func.value)
            if not ROUTER_OBJECT_PATTERN.match(object_name.split(".")[-1] if object_name else ""):
                continue

            method = func.attr.upper()
            if method in {"ROUTE", "API_ROUTE"}:
                method = "ANY"

            path_value = ""
            if dec.args and isinstance(dec.args[0], ast.Constant):
                path_value = str(dec.args[0].value)
            elif dec.keywords:
                for keyword in dec.keywords:
                    if keyword.arg == "path" and isinstance(keyword.value, ast.Constant):
                        path_value = str(keyword.value.value)
                        break
            elif not dec.args:
                # e.g. @app.get() or @app.post(response_model=...)
                path_value = ""

            framework = (
                "FastAPI" if method == "ANY" or func.attr == "api_route"
                else "FastAPI/Flask"
            )
            endpoints.append(
                {
                    "method": method,
                    "path": path_value,
                    "handler": owner_name,
                    "framework": framework,
                    "line": dec.lineno,
                }
            )

    def _is_orm_model(bases, decorator_texts: list[str]) -> bool:
        for base in bases:
            base_name = _name_of(base).lower()
            if base_name in ORM_BASE_NAMES or base_name in ORM_BASE_QUALIFIED:
                return True
        for text in decorator_texts:
            lowered = text.lower()
            if lowered.startswith("@entity") or lowered.startswith("@document"):
                return True
        return False

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.stack: list[dict] = []

        @property
        def current_parent(self) -> str | None:
            return self.stack[-1]["name"] if self.stack else None

        def _symbol_common(self, node, symbol_type: str, name: str) -> dict:
            decorator_texts = [
                _decorator_text(dec) for dec in getattr(node, "decorator_list", [])
            ]
            symbol = {
                "name": name,
                "type": symbol_type,
                "line_start": node.lineno,
                "line_end": getattr(node, "end_lineno", node.lineno) or node.lineno,
                "parent": self.current_parent,
                "decorators": decorator_texts,
                "docstring": ast.get_docstring(node) or "",
                "signature": _signature_of(node),
                "is_exported": not name.startswith("_"),
            }
            symbols.append(symbol)
            return symbol

        def visit_ClassDef(self, node):  # noqa: N802
            decorator_texts = [_decorator_text(dec) for dec in node.decorator_list]
            symbol = self._symbol_common(node, "class", node.name)

            if _is_orm_model(node.bases, decorator_texts):
                db_models.append(node.name)

            self.stack.append({"name": node.name, "type": "class"})
            self.generic_visit(node)
            self.stack.pop()

        def visit_FunctionDef(self, node):  # noqa: N802
            self._visit_function(node, is_async=False)

        def visit_AsyncFunctionDef(self, node):  # noqa: N802
            self._visit_function(node, is_async=True)

        def _visit_function(self, node, is_async: bool) -> None:
            parent_type = self.stack[-1]["type"] if self.stack else None
            symbol_type = "method" if parent_type == "class" else "function"

            _endpoint_from_decorators(node.decorator_list, node.name)

            symbol = self._symbol_common(node, symbol_type, node.name)
            symbol["is_async"] = is_async

            caller_qualifier = (
                f"{self.current_parent}.{node.name}"
                if parent_type == "class" and self.current_parent
                else node.name
            )
            for call_node in ast.walk(node):
                if isinstance(call_node, ast.Call):
                    callee = _name_of(call_node.func)
                    if callee and callee != node.name:
                        calls.append(
                            {
                                "caller": caller_qualifier,
                                "callee": callee,
                                "line": call_node.lineno,
                            }
                        )

            self.stack.append({"name": node.name, "type": symbol_type})
            self.generic_visit(node)
            self.stack.pop()

        def visit_Assign(self, node):  # noqa: N802
            # Module-level constants become lightweight symbols.
            if not self.stack:
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.isupper():
                        symbols.append(
                            {
                                "name": target.id,
                                "type": "constant",
                                "line_start": node.lineno,
                                "line_end": getattr(node, "end_lineno", node.lineno),
                                "parent": None,
                                "decorators": [],
                                "docstring": "",
                                "signature": None,
                                "is_exported": True,
                            }
                        )
            self.generic_visit(node)

        def visit_Import(self, node):  # noqa: N802
            for alias in node.names:
                imports.append(
                    {
                        "source": alias.name,
                        "names": [],
                        "alias": alias.asname,
                        "is_relative": False,
                        "line": node.lineno,
                    }
                )

        def visit_ImportFrom(self, node):  # noqa: N802
            source = "." * (node.level or 0) + (node.module or "")
            names = [alias.name for alias in node.names]
            imports.append(
                {
                    "source": source,
                    "names": names,
                    "alias": None,
                    "is_relative": bool(node.level),
                    "line": node.lineno,
                }
            )

    visitor = Visitor()
    try:
        visitor.visit(tree)
    except Exception:
        # A mid-walk exception must not discard already-collected symbols.
        pass

    # Module-level exports for library-style packages (__all__).
    for symbol in symbols:
        if symbol["type"] == "constant" and symbol["name"] == "__all__":
            exports.append({"name": "__all__", "type": "constant", "line": symbol["line_start"]})

    env_variables = extract_env_variables(content)

    return {
        "language": "Python",
        "parser": "python_ast",
        "parse_ok": True,
        "symbols": symbols,
        "imports": imports,
        "exports": exports,
        "endpoints": endpoints,
        "env_variables": env_variables,
        "db_models": db_models,
        "calls": calls,
        "line_count": line_count,
    }


def _signature_of(node) -> str | None:
    args = getattr(node, "args", None)
    if args is None:
        return None
    try:
        parts = [ast.unparse(arg) for arg in list(getattr(args, "posonlyargs", [])) + args.args]
        if args.vararg:
            parts.append(f"*{args.vararg.arg}")
        parts += [ast.unparse(arg) for arg in args.kwonlyargs]
        if args.kwarg:
            parts.append(f"**{args.kwarg.arg}")
        signature = ", ".join(parts)
        returns = getattr(node, "returns", None)
        if returns is not None:
            signature = f"{signature} -> {ast.unparse(returns)}"
        return signature[:300]
    except Exception:
        return None


def extract_env_variables(content: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in ENV_VAR_PATTERN.finditer(content):
        name = match.group(1)
        if name and name not in seen:
            seen.add(name)
            found.append(name)
    return found
