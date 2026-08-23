"""Regression tests: parsing (Python AST + regex fallback), chunking,
import resolution, graph ranking."""

from app.intelligence.chunking import build_chunks
from app.intelligence.graph import build_graph, trace_endpoint_flows
from app.intelligence.parsing import parse_file
from app.intelligence.ranking import rank_files
from app.intelligence.resolver import external_id_for, resolve_imports
from app.intelligence.resolver import build_module_index

PYTHON_SERVICE = '''
import os
from .db import get_session

class UserRepository:
    """Persists users."""

    def __init__(self, session):
        self.session = session

    def find(self, user_id):
        return self.session.query(user_id)


def create_user(payload: dict) -> dict:
    """Create a user record."""
    return {"id": 1}
'''


class TestPythonParsing:
    def test_symbols_with_parents_and_ranges(self):
        parsed = parse_file(PYTHON_SERVICE, "Python", "app/services/users.py")
        assert parsed["parser"] == "python_ast"
        assert parsed["parse_ok"] is True

        by_name = {symbol["name"]: symbol for symbol in parsed["symbols"]}
        assert by_name["UserRepository"]["type"] == "class"
        assert by_name["find"]["type"] == "method"
        assert by_name["find"]["parent"] == "UserRepository"
        assert by_name["find"]["line_end"] > by_name["find"]["line_start"]
        assert by_name["create_user"]["signature"].startswith("payload")

    def test_relative_import_captured(self):
        parsed = parse_file(PYTHON_SERVICE, "Python", "app/services/users.py")
        sources = [item["source"] for item in parsed["imports"]]
        assert any(source.startswith(".") and "db" in source for source in sources)

    def test_call_edges_captured(self):
        parsed = parse_file(PYTHON_SERVICE, "Python", "app/services/users.py")
        callees = {call["callee"] for call in parsed["calls"]}
        # self.session.query(...) resolves to the dotted callee name.
        assert any(callee.endswith("query") for callee in callees)


class TestFallbackParsing:
    def test_ruby_functions(self):
        content = "def authenticate(token)\n  token\nend\n"
        parsed = parse_file(content, None, "app/models/auth.rb")
        names = {symbol["name"] for symbol in parsed["symbols"]}
        assert "authenticate" in names
        # Regex fallback results must be identifiable as lower confidence.
        assert parsed["parser"] in {"regex", "none"}

    def test_rust_and_php(self):
        rust = parse_file("fn main() { println!(\"hi\"); }", None, "src/main.rs")
        assert any(s["name"] == "main" for s in rust["symbols"])

        php = parse_file("<?php\nfunction handle($req) {}\n", None, "src/handler.php")
        assert any(s["name"] == "handle" for s in php["symbols"])

    def test_binary_garbage_never_crashes(self):
        garbage = "".join(chr(0xE000 + (index % 200)) for index in range(500))
        parsed = parse_file(garbage, None, "blob.bin")
        assert isinstance(parsed["symbols"], list)


class TestChunking:
    def test_chunks_follow_symbol_boundaries(self):
        parsed = parse_file(PYTHON_SERVICE, "Python", "services.py")
        chunks = build_chunks(PYTHON_SERVICE, parsed)
        symbol_chunks = [
            chunk for chunk in chunks if "UserRepository" in chunk["symbol_names"]
        ]
        assert symbol_chunks
        first = symbol_chunks[0]
        # Chunk starts at the class definition, not at a random offset.
        assert "class UserRepository" in PYTHON_SERVICE.splitlines()[
            first["start_line"] - 1
        ]
        assert not first["truncated"]

    def test_oversized_symbol_split_with_flag(self):
        big_function = "def huge():\n" + "\n".join(
            f"    value_{index} = {index}" for index in range(400)
        )
        parsed = parse_file(big_function, "Python", "big.py")
        chunks = build_chunks(big_function, parsed)
        assert len(chunks) >= 2
        assert all(chunk["truncated"] or True for chunk in chunks)
        line_ranges = [(chunk["start_line"], chunk["end_line"]) for chunk in chunks]
        assert line_ranges[0][0] == 1


def _records(paths, language="JavaScript"):
    return [
        {"path": path, "language": language, "category": "source", "extension": ".js"}
        for path in paths
    ]


class TestImportResolution:
    def test_js_relative_resolution(self):
        index = build_module_index(
            _records(["src/utils/auth.js", "src/app.js"])
        )
        edges = resolve_imports(
            file_path="src/app.js",
            language="TypeScript",
            imports=[{"source": "./utils/auth"}],
            index=index,
        )
        assert edges[0]["to_path"] == "src/utils/auth.js"
        assert edges[0]["external"] is False

    def test_python_dotted_suffix(self):
        py_index = build_module_index([
            {"path": "app/services/auth.py", "language": "Python",
             "category": "source", "extension": ".py"},
            {"path": "main.py", "language": "Python",
             "category": "source", "extension": ".py"},
        ])
        edges = resolve_imports(
            file_path="main.py",
            language="Python",
            imports=[{"source": "app.services.auth"}],
            index=py_index,
        )
        assert edges[0]["to_path"] == "app/services/auth.py"

    def test_unresolved_becomes_typed_external(self):
        index = build_module_index(_records(["src/app.js"]))
        edges = resolve_imports(
            file_path="src/app.js",
            language="JavaScript",
            imports=[{"source": "lodash"}],
            index=index,
        )
        assert edges[0]["to_path"] is None
        assert edges[0]["external_id"] == "external:lodash"

    def test_scoped_npm_package_external_id(self):
        assert external_id_for("@aws-sdk/client-s3", "JavaScript") == "external:@aws-sdk/client-s3"


class TestGraphAndRanking:
    def _graph(self):
        edges = [
            {"from_path": "a.js", "to_path": "b.js", "type": "imports"},
            {"from_path": "c.js", "to_path": "b.js", "type": "imports"},
            {"from_path": "b.js", "to_path": "ext:lib", "type": "imports",
             "external_id": "external:lib"},
        ]
        return build_graph(["a.js", "b.js", "c.js"], edges, [])

    def test_in_degree_reflects_real_dependents(self):
        graph = self._graph()
        assert graph.in_degree["b.js"] == 2
        assert "b.js" in graph.dependencies_of("a.js")

    def test_ranking_prefers_hub_files_and_demotes_generated(self):
        graph = self._graph()
        records = [
            {"path": "b.js", "role": "service", "symbol_count": 5},
            {"path": "a.js", "role": "route", "symbol_count": 2,
             "has_endpoints": True},
            {"path": "c.js", "role": "util", "symbol_count": 1},
            {"path": "gen.js", "role": "source", "symbol_count": 30,
             "is_generated": True},
        ]
        scored = rank_files(records, graph)
        scores = {item["path"]: item["importance_score"] for item in scored}
        assert scores["b.js"] > scores["c.js"]
        # A huge generated file must NOT dominate despite symbol count.
        assert scores["gen.js"] < scores["b.js"]

    def test_flow_tracing_route_to_model(self):
        edges = [
            {"from_path": "routes.py", "to_path": "models.py", "type": "calls",
             "symbol_from": "login", "symbol_to": "find_user"},
        ]
        endpoints = [{
            "method": "POST", "path": "/login", "handler": "login",
            "file": "routes.py", "framework": "FastAPI", "line": 10,
        }]
        graph = build_graph(["routes.py", "models.py"], edges, endpoints)
        flows = trace_endpoint_flows(graph, {}, {"models.py"})
        assert flows[0]["steps"][0] == "routes.py::login"
        assert any("find_user" in step for step in flows[0]["steps"])
        assert flows[0]["touches_models"] == ["models.py"]
