"""Shared heuristic extractors used by the non-Python parsers and the regex
fallback: framework endpoint patterns, handler association, env variables."""

import re

# (framework, pattern) — group 1: method, group 2: path
ENDPOINT_PATTERNS: list[tuple[str, re.Pattern]] = [
    # Express / Fastify / Koa: app.get('/x'), router.post("/x"), apiRouter.get(`/x`)
    (
        "Express",
        re.compile(
            r"""\b[a-zA-Z_$][\w$]*\.(get|post|put|patch|delete|options|head|all)\(\s*['"`]([^'"`]+)['"`]"""
        ),
    ),
    # NestJS decorators: @Get('x') @Post()
    (
        "NestJS",
        re.compile(r"""@(Get|Post|Put|Patch|Delete|All)\(\s*['"`]?([^'"`)\s]*)"""),
    ),
    # Spring: @GetMapping("/x") @PostMapping @RequestMapping(value="/x")
    (
        "Spring",
        re.compile(
            r"""@(?:Get|Post|Put|Patch|Delete|Request)Mapping\s*(?:\(\s*(?:value\s*=\s*)?['"`]([^'"`]+)['"`])?""",
            re.IGNORECASE,
        ),
    ),
    # FastAPI/Flask/Falcon decorators (regex-parser safety net)
    (
        "FastAPI/Flask",
        re.compile(
            r"""@(?:app|api|router|blueprint|[A-Za-z0-9_]*router)\.(get|post|put|patch|delete|route|api_route)\(\s*['"]([^'"]+)['"]"""
        ),
    ),
]

_METHOD_ALIASES = {"route": "ANY", "api_route": "ANY", "all": "ANY", "requestmapping": "ANY", "": "GET"}


def normalize_method(method: str) -> str:
    lowered = method.lower()
    return _METHOD_ALIASES.get(lowered, lowered.upper())


def extract_endpoints(content: str) -> list[dict]:
    endpoints: list[dict] = []
    seen: set[tuple[str, str, int]] = set()

    for framework, pattern in ENDPOINT_PATTERNS:
        for match in pattern.finditer(content):
            method_raw = match.group(1) or ""
            path_value = match.group(2) or ""

            if framework == "Spring":
                if match.group(0).startswith("@RequestMapping"):
                    method = normalize_method(match.group(1) or "") if match.group(1) else "ANY"
                else:
                    prefix = re.match(r"@(\w+)Mapping", match.group(0))
                    method = normalize_method(prefix.group(1)) if prefix else "ANY"
            elif framework == "NestJS":
                method = normalize_method(method_raw)
                if path_value and not path_value.startswith("/"):
                    path_value = "/" + path_value
            else:
                method = normalize_method(method_raw)

            line = content.count("\n", 0, match.start()) + 1
            key = (method, path_value, line)
            if key in seen:
                continue
            seen.add(key)

            if framework == "Express" and not path_value.startswith("/"):
                continue

            endpoints.append(
                {
                    "method": method,
                    "path": path_value,
                    "handler": None,
                    "framework": framework,
                    "line": line,
                }
            )

    endpoints.sort(key=lambda item: item["line"])
    return endpoints


def associate_handlers(endpoints: list[dict], symbols: list[dict]) -> None:
    """Attach the closest following function/method as the endpoint handler."""
    callable_symbols = [
        symbol
        for symbol in symbols
        if symbol["type"] in {"function", "method"} and symbol.get("line_start")
    ]
    callable_symbols.sort(key=lambda symbol: symbol["line_start"])

    for endpoint in endpoints:
        if endpoint.get("handler"):
            continue
        line = endpoint["line"]
        best = None
        for symbol in callable_symbols:
            distance = symbol["line_start"] - line
            if 0 <= distance <= 6:
                if best is None or symbol["line_start"] < best["line_start"]:
                    best = symbol
            if symbol["line_start"] > line + 6:
                break
        if best:
            endpoint["handler"] = best["name"]


ENV_VAR_PATTERN = re.compile(
    r"""(?:
        process\.env\.([A-Za-z0-9_]+)|
        process\.env\[\s*['"]([A-Za-z0-9_]+)['"]\s*\]|
        os\.getenv\(\s*['"]([A-Za-z0-9_]+)['"]|
        os\.environ(?:\.get)?\[\s*['"]([A-Za-z0-9_]+)['"]\s*\]|
        getenv\(\s*['"]([A-Za-z0-9_]+)['"]
    )""",
    re.VERBOSE,
)


def extract_env_variables(content: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in ENV_VAR_PATTERN.finditer(content):
        name = next((group for group in match.groups() if group), None)
        if name and name not in seen:
            seen.add(name)
            found.append(name)
    return found


DB_MODEL_PATTERNS = [
    # JPA / Hibernate entities
    re.compile(r"@Entity\s*(?:\([^)]*\))?\s*(?:public\s+)?(?:final\s+)?class\s+([A-Za-z0-9_]+)"),
    # TypeORM entity classes
    re.compile(r"@Entity\s*\(\s*\)?\s*(?:export\s+)?class\s+([A-Za-z0-9_]+)"),
    # Mongoose models
    re.compile(r"""mongoose\.model(?:<[^>]*>)?\(\s*['"]([A-Za-z0-9_]+)['"]"""),
    # Sequelize define
    re.compile(r"""sequelize\.define\(\s*['"]([A-Za-z0-9_]+)['"]"""),
]


def extract_db_models(content: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for pattern in DB_MODEL_PATTERNS:
        for match in pattern.finditer(content):
            name = match.group(1)
            if name not in seen:
                seen.add(name)
                found.append(name)
    return found


_FRONTEND_ROUTE_PATTERNS = [
    # React Router v4+: <Route path="/x" element={<Comp />} /> (both orders)
    re.compile(
        r"""<Route[^>]*?path\s*=\s*["'`](.*?)["'`][^>]*?element\s*=\s*\{\s*<([A-Za-z0-9_.$-]+)""",
        re.DOTALL,
    ),
    re.compile(
        r"""<Route[^>]*?element\s*=\s*\{\s*<([A-Za-z0-9_.$-]+)[^>]*?path\s*=\s*["'`](.*?)["'`]""",
        re.DOTALL,
    ),
    # createBrowserRouter style objects
    re.compile(r"""\{\s*(?:index:\s*(?:true|false),\s*)?path:\s*['"`]([^'"`]*)['"`][^}]*?element:\s*[<({]?\s*<?([A-Za-z0-9_.$-]+)\(?""",
              re.DOTALL),
]

FRONTEND_ROUTE_FILENAMES = {
    "app.jsx", "app.tsx", "app.js", "app.ts",
    "routes.jsx", "routes.tsx", "routes.js", "routes.ts",
    "router.jsx", "router.tsx", "router.js", "router.ts",
}


def extract_frontend_routes(content: str, file_path: str) -> list[dict]:
    routes: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for pattern in _FRONTEND_ROUTE_PATTERNS:
        for match in pattern.finditer(content):
            groups = match.groups()
            if pattern is _FRONTEND_ROUTE_PATTERNS[1]:
                component, route_path = groups[0], groups[1]
            else:
                route_path, component = groups[0], groups[1]
            key = (route_path.strip(), component.strip())
            if key[0] == "" and key[1] == "":
                continue
            if key in seen:
                continue
            seen.add(key)
            routes.append(
                {
                    "path": key[0],
                    "component": key[1],
                    "file": file_path,
                }
            )
    return routes[:100]


GO_MODULE_RE = re.compile(r"^\s*module\s+(\S+)", re.MULTILINE)


def extract_go_module(go_mod_content: str) -> str | None:
    match = GO_MODULE_RE.search(go_mod_content or "")
    return match.group(1) if match else None
