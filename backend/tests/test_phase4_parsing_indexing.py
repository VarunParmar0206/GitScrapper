"""Phase 4 regression tests: parsing truthfulness, symbols, chunking,
fallback ranges, semantic persistence and incremental indexing.

The persistence tests drive the REAL run_repository_index against
in-memory Mongo fakes — no live MongoDB, no GitHub.
"""

import asyncio

import pytest

from app.intelligence.chunking import (
    build_chunks,
    build_fallback_chunks,
)
from app.intelligence.parsing import fallback
from app.intelligence.parsing.engine import parse_file


# =====================================================
# FIXTURE SOURCES (#17)
# =====================================================

PY_GOOD = '''\
import os
from app.models import User

MAX_RETRIES = 3

class AuthService:
    """Handles authentication."""

    def __init__(self, secret):
        self.secret = secret

    async def login(self, username, password):
        user = await User.find(username)
        return user is not None

def logout(session_id):
    os.environ.clear()
    return session_id
'''

PY_BROKEN = "def broken(:\n    pass\n"

JS_GOOD = '''\
import { store } from './store';
export default class Cart {
  constructor() { this.items = []; }
  add(item) { this.items.push(item); }
}
export const total = (items) => items.length;
function helper() { function inner() { return 1; } return inner(); }
'''

TS_GOOD = '''\
interface Config { retries: number; }
type Handler = (event: string) => void;

export class Runner implements Config {
  retries = 3;
  run(handler: Handler) { handler("go"); }
}

export enum Mode { Fast, Slow }
'''

GO_GOOD = '''\
package main

import "fmt"

type Server struct {
	Port int
}

func (s *Server) Start() error {
	fmt.Println(s.Port)
	return nil
}

func main() {
	s := Server{Port: 8080}
	_ = s.Start()
}
'''

JAVA_GOOD = '''\
package demo;

import java.util.List;

public class Greeter {
    private List<String> names;

    public String greet(String who) {
        return "hi " + who;
    }
}
'''

ZERO_SYMBOL_PY = "\n".join(f"value_{i} = {i}" for i in range(200))
LARGE_PY = "\n".join(
    f"def generated_function_{i}(x):\n    return x * {i}\n" for i in range(400)
)
MINIFIED_JS = "var a=function(){return 1};" + " " * 50


# =====================================================
# A/B. PARSER + SYMBOL TESTS
# =====================================================


class TestStructuralParsers:
    def test_python_clean_parse_and_symbols(self):
        result = parse_file(PY_GOOD, "Python", "auth.py")
        assert result["parse_ok"] is True
        assert result["parse_degraded"] is False
        names = {s["name"] for s in result["symbols"]}
        assert {"AuthService", "__init__", "login", "logout", "MAX_RETRIES"} <= names
        login = next(s for s in result["symbols"] if s["name"] == "login")
        assert login["parent"] == "AuthService"
        # Real body range, not a one-liner, not EOF.
        assert login["line_end"] > login["line_start"]
        assert login["line_end"] < 20

    def test_js_symbols_cover_required_constructs(self):
        result = parse_file(JS_GOOD, "JavaScript", "cart.js")
        assert result["parse_ok"] is True
        names = {s["name"] for s in result["symbols"]}
        assert {"Cart", "constructor", "add", "total", "helper", "inner"} <= names
        kinds = {
            s["name"]: s["type"]
            for s in result["symbols"]
        }
        assert kinds["Cart"] == "class"
        assert kinds["add"] == "method"
        assert kinds["total"] == "function"
        inner = next(s for s in result["symbols"] if s["name"] == "inner")
        assert all(s["line_start"] <= s["line_end"] for s in result["symbols"])

    def test_ts_types_and_enum_extracted(self):
        result = parse_file(TS_GOOD, "TypeScript", "runner.ts")
        assert result["parse_ok"] is True
        by_type = {}
        for symbol in result["symbols"]:
            by_type.setdefault(symbol["type"], []).append(symbol["name"])
        assert "Runner" in by_type.get("class", [])
        assert "Config" in by_type.get("interface", [])
        assert "Handler" in by_type.get("type", [])
        assert "Mode" in by_type.get("enum", [])

    def test_go_structs_methods_functions(self):
        result = parse_file(GO_GOOD, "Go", "main.go")
        assert result["parse_ok"] is True
        by_name = {s["name"]: s for s in result["symbols"]}
        assert by_name["Server"]["type"] == "struct"
        assert by_name["Start"]["parent"] == "Server"
        assert by_name["Start"]["type"] == "method"
        assert by_name["main"]["type"] == "function"

    def test_java_class_method_imports(self):
        result = parse_file(JAVA_GOOD, "Java", "Greeter.java")
        assert result["parse_ok"] is True
        by_name = {s["name"]: s for s in result["symbols"]}
        assert by_name["Greeter"]["type"] == "class"
        assert by_name["greet"]["type"] == "method"
        assert any(i["source"] == "java.util.List" for i in result["imports"])

    def test_all_symbol_ranges_sane_across_languages(self):
        cases = [
            (PY_GOOD, "Python", "a.py"),
            (JS_GOOD, "JavaScript", "a.js"),
            (TS_GOOD, "TypeScript", "a.ts"),
            (GO_GOOD, "Go", "a.go"),
            (JAVA_GOOD, "Java", "A.java"),
        ]
        for content, language, path in cases:
            result = parse_file(content, language, path)
            assert result["symbols"], path
            for symbol in result["symbols"]:
                assert 1 <= symbol["line_start"] <= symbol["line_end"], (
                    path, symbol["name"], symbol["line_start"], symbol["line_end"]
                )
                assert symbol["line_end"] <= content.count("\n") + 1


# =====================================================
# TRUTHFULNESS: degradation states (#2 / #14)
# =====================================================


class TestParseTruthfulness:
    def test_malformed_python_is_degraded_not_success(self):
        result = parse_file(PY_BROKEN, "Python", "bad.py")
        assert result["parse_ok"] is False
        assert result["parse_degraded"] is True
        assert result["degrade_reason"] == "structural_failed_regex_fallback"
        assert result["structural_error"]

    def test_zero_symbol_ast_is_explicitly_degraded(self):
        result = parse_file(ZERO_SYMBOL_PY, "Python", "consts.py")
        assert result["parse_ok"] is False
        assert result["parse_degraded"] is True
        assert result["degrade_reason"].startswith("zero_symbols")

    def test_unsupported_language_marked_fallback(self):
        ruby = "def greet\n  puts 'hi'\nend\n"
        result = parse_file(ruby, None, "app.rb")
        assert result["parse_ok"] is False
        assert result["parse_degraded"] is True
        assert result["degrade_reason"] == "unsupported_language_fallback"

    def test_empty_file_never_reaches_a_parser(self):
        result = parse_file("", "Python", "empty.py")
        assert result["parse_ok"] is False
        assert result["parse_degraded"] is False
        assert result["parser"] == "none"


# =====================================================
# D. FALLBACK RANGE BUG (#4)
# =====================================================


class TestFallbackRanges:
    def test_ten_python_functions_get_bounded_distinct_ranges(self):
        source = "\n\n".join(
            f"def f{i}():\n    return {i}" for i in range(10)
        )
        result = fallback.parse(source, "x.py")
        ends = [s["line_end"] for s in result["symbols"]]
        starts = [s["line_start"] for s in result["symbols"]]
        # Every body covered: end is beyond the signature line...
        assert all(e > s for s, e in zip(starts, ends))
        # ...but nothing reaches EOF (file is 40 lines).
        assert max(ends) <= 40
        # Ranges are distinct — no shared EOF tail.
        assert len(set(zip(starts, ends))) == 10

    def test_nested_python_closes_before_enclosing_scope(self):
        source = (
            "def outer():\n"
            "    def inner():\n"
            "        return 1\n"
            "    return inner()\n"
            "\n"
            "def later():\n"
            "    pass\n"
        )
        result = fallback.parse(source, "x.py")
        by_name = {s["name"]: s for s in result["symbols"]}
        # inner closes where outer's body resumes (line 4), NOT at EOF.
        assert by_name["inner"]["line_end"] == 3
        assert by_name["outer"]["line_start"] == 1
        assert by_name["outer"]["line_end"] >= 4
        assert by_name["outer"]["line_end"] < 8

    def test_brace_language_fallback_ranges_bounded(self):
        source = "\n\n".join(
            f"class C{i} {{ void m() {{ }} }}" for i in range(5)
        )
        result = fallback.parse(source, "x.js")
        for symbol in result["symbols"]:
            assert symbol["line_end"] >= symbol["line_start"]
            assert symbol["line_end"] <= source.count("\n") + 1


# =====================================================
# E. CHUNKING (#5 / #6)
# =====================================================


class TestChunking:
    def test_semantic_chunks_have_types_and_cover_symbols(self):
        parsed = parse_file(PY_GOOD, "Python", "auth.py")
        chunks = build_chunks(PY_GOOD, parsed)
        assert all(c["kind"] in {"preamble", "symbol", "section"} for c in chunks)
        # Top-level function gets its own symbol chunk with real body.
        logout_chunk = next(
            c for c in chunks if "logout" in (c["symbol_names"] or [])
        )
        assert logout_chunk["kind"] == "symbol"
        assert "os.environ.clear()" in logout_chunk["content"]
        # Methods live inside their class's body chunk.
        class_chunk = next(
            c for c in chunks if "AuthService" in (c["symbol_names"] or [])
        )
        assert "await User.find(username)" in class_chunk["content"]

    def test_module_level_code_after_symbols_is_section_chunked(self):
        source = PY_GOOD + "\n\napp = build_app()\napp.run()\n" + "\n"
        parsed = parse_file(source, "Python", "app.py")
        chunks = build_chunks(source, parsed)
        section = next((c for c in chunks if c["kind"] == "section"), None)
        assert section is not None
        assert "build_app()" in section["content"]

    def test_long_module_level_tail_no_longer_lost(self):
        # The Phase-1 probe: 200 constant lines produced 120-line coverage
        # under a single preamble cap. Fallback chunking must cover ALL.
        chunks = build_fallback_chunks(ZERO_SYMBOL_PY)
        covered = sum(c["end_line"] - c["start_line"] + 1 for c in chunks)
        assert len(chunks) >= 3
        assert covered == 200

    def test_fallback_windows_partition_without_overlap(self):
        chunks = build_fallback_chunks(LARGE_PY[:5000])
        seen_lines = []
        for chunk in chunks:
            seen_lines.extend(range(chunk["start_line"], chunk["end_line"] + 1))
        assert len(seen_lines) == len(set(seen_lines)), "windows must not overlap"

    def test_fallback_chunks_are_size_bounded(self):
        from app.intelligence.chunking import MAX_CHUNK_CHARS, FALLBACK_WINDOW_LINES

        chunks = build_fallback_chunks(LARGE_PY)
        for chunk in chunks:
            assert len(chunk["content"]) <= MAX_CHUNK_CHARS
            assert chunk["end_line"] - chunk["start_line"] + 1 <= FALLBACK_WINDOW_LINES

    def test_blank_input_yields_zero_fallback_chunks(self):
        assert build_fallback_chunks("") == []
        assert build_fallback_chunks("\n \n \n") == []

    def test_semantic_path_coverage_on_clean_fixture(self):
        parsed = parse_file(PY_GOOD, "Python", "auth.py")
        chunks = build_chunks(PY_GOOD, parsed)
        non_blank = sum(1 for line in PY_GOOD.splitlines() if line.strip())
        covered_non_blank = sum(
            1
            for chunk in chunks
            for idx in range(chunk["start_line"], chunk["end_line"] + 1)
            if PY_GOOD.splitlines()[idx - 1].strip()
        )
        # Section filling keeps us near-complete; short decorative seams
        # (< SECTION_GAP_MIN_LINES blank-separated) are allowed out.
        assert covered_non_blank / non_blank > 0.9


# =====================================================
# F. PERSISTENCE + INCREMENTAL SEMANTICS (fake Mongo world)
# =====================================================


class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration

    async def to_list(self, length=None):
        return list(self._docs)


def _snapshot(doc):
    """Materialize like real pymongo: callers must never alias stored docs.

    Without this, run-start state writes (_set_index_state → "indexing")
    would mutate the snapshot the unchanged-fast-path later inspects —
    something impossible against a real MongoDB decode.
    """
    import copy

    return copy.deepcopy(doc)


def _match(doc, query):
    for key, expected in (query or {}).items():
        if isinstance(expected, dict):
            if "$in" in expected:
                if doc.get(key) not in expected["$in"]:
                    return False
            elif "$nin" in expected:
                if doc.get(key) in expected["$nin"]:
                    return False
            elif "$exists" in expected:
                exists = key.split(".")[0] in doc and bool(
                    doc.get(key.split(".")[0])
                )
                if exists != expected["$exists"]:
                    return False
            elif "$ne" in expected:
                if doc.get(key) == expected["$ne"]:
                    return False
            else:
                return False
        elif doc.get(key) != expected:
            return False
    return True


class FakeCollection:
    def __init__(self, name, world):
        self.name = name
        self.world = world
        self.docs = []

    def _set_dotted(self, doc, updates):
        for key, value in updates.items():
            target = doc
            parts = key.split(".")
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            target[parts[-1]] = value

    async def find_one(self, query=None, projection=None, **kw):
        for doc in self.docs:
            if _match(doc, query):
                return _snapshot(doc)
        return None

    def find(self, query=None, projection=None, **kw):
        return FakeCursor(
            [_snapshot(d) for d in self.docs if _match(d, query)]
        )

    async def insert_many(self, documents, **kw):
        for document in documents:
            self.docs.append(dict(document))

    async def bulk_write(self, operations, ordered=False):
        from pymongo import ReplaceOne, UpdateOne

        for op in operations:
            if isinstance(op, ReplaceOne):
                hit = next((d for d in self.docs if _match(d, op._filter)), None)
                if hit:
                    hit.clear()
                    hit.update(op._doc)
                elif getattr(op, "_upsert", False):
                    self.docs.append(dict(op._doc))
            elif isinstance(op, UpdateOne):
                hit = next((d for d in self.docs if _match(d, op._filter)), None)
                if hit:
                    self._set_dotted(hit, op._doc.get("$set", {}))

    async def delete_many(self, query):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _match(d, query)]
        return type("R", (), {"deleted_count": before - len(self.docs)})()

    async def count_documents(self, query=None):
        return len([d for d in self.docs if _match(d, query)])

    async def update_one(self, query, update, **kw):
        hit = next((d for d in self.docs if _match(d, query)), None)
        if hit is None and kw.get("upsert"):
            new_doc = dict(query)
            self.docs.append(new_doc)
            hit = new_doc
        if hit is not None:
            self._set_dotted(hit, update.get("$set", {}))


class IndexWorld:
    """Everything run_repository_index touches, offline."""

    def __init__(self, monkeypatch, tree_items, contents_by_path, tree_sha="sha-A"):
        import app.intelligence.indexer as indexer_module
        import app.services.repository_service as repo_service_module
        from bson import ObjectId

        self.indexer = indexer_module
        self.tree_sha = tree_sha
        self.repo_id = ObjectId()
        self.user_id = ObjectId()
        self.content_calls = {"count": 0}

        self.repositories = FakeCollection("repositories", self)
        self.files = FakeCollection("files", self)
        self.chunks = FakeCollection("chunks", self)
        self.symbols = FakeCollection("symbols", self)
        self.edges = FakeCollection("edges", self)
        self.modules = FakeCollection("modules", self)

        self.repositories.docs.append(
            {
                "_id": self.repo_id,
                "user_id": self.user_id,
                "repo_url": "https://github.com/acme/widgets",
                "owner": "acme",
                "name": "widgets",
                "full_name": "acme/widgets",
                "index": {},
            }
        )

        async def find_one(query=None, projection=None, **kw):
            return self.repositories.docs[0]

        async def update_one_repo(query, update, **kw):
            self.repositories._set_dotted(
                self.repositories.docs[0], update.get("$set", {})
            )

        self.repositories.update_one = update_one_repo
        # _set_index_state uses repositories_collection.update_one; keep the
        # default generic implementation too (already bound above).

        async def fake_metadata(repo):
            return {
                "id": 77,
                "full_name": "acme/widgets",
                "default_branch": "main",
            }

        async def fake_tree(repo, metadata=None):
            return {
                "items": tree_items,
                "tree_sha": self.tree_sha,
                "truncated": False,
            }

        async def fake_fetch_file_content(repo_url, file_path):
            self.content_calls["count"] += 1
            if file_path not in contents_by_path:
                from app.intelligence.github_client import NotFoundError

                raise NotFoundError(404, "missing")
            return {
                "path": file_path,
                "content": contents_by_path[file_path],
                "is_binary": False,
            }

        monkeypatch.setattr(indexer_module, "repositories_collection", self.repositories)
        monkeypatch.setattr(indexer_module, "repository_files_collection", self.files)
        monkeypatch.setattr(indexer_module, "repository_chunks_collection", self.chunks)
        monkeypatch.setattr(indexer_module, "repository_symbols_collection", self.symbols)
        monkeypatch.setattr(indexer_module, "repository_edges_collection", self.edges)
        monkeypatch.setattr(indexer_module, "repository_modules_collection", self.modules)
        # _invalidate_stale_summaries imports this FUNCTION-LOCALLY from the
        # mongodb module — patch it at the source module.
        import app.database.mongodb as mongo_module

        self.summaries = FakeCollection("summaries", self)
        monkeypatch.setattr(
            mongo_module, "repository_summaries_collection", self.summaries
        )
        monkeypatch.setattr(indexer_module, "fetch_repository_metadata", fake_metadata)
        monkeypatch.setattr(indexer_module, "fetch_repository_tree", fake_tree)
        # update_tree_sha is bound into indexer from cache_manager at import
        # time and would hit the REAL client inside a silent try/except;
        # route it to the fake repositories collection instead.
        async def fake_update_tree_sha(repository_id, sha):
            self.repositories._set_dotted(
                self.repositories.docs[0], {"index.tree_sha": sha}
            )

        monkeypatch.setattr(
            indexer_module, "update_tree_sha", fake_update_tree_sha
        )
        monkeypatch.setattr(
            repo_service_module, "fetch_file_content", fake_fetch_file_content
        )

    def run(self, force=False):
        return asyncio.run(
            self.indexer.run_repository_index(
                repository_id=self.repo_id,
                user_id=self.user_id,
                force=force,
            )
        )


def _blob(path, size=100):
    return {"type": "blob", "path": path, "size": size, "sha": f"sha-{path}"}


BASE_TREE = [
    _blob("auth.py"),
    _blob("cart.js"),
]
BASE_CONTENTS = {
    "auth.py": PY_GOOD,
    "cart.js": JS_GOOD,
}


@pytest.fixture()
def world(monkeypatch):
    yield IndexWorld(monkeypatch, BASE_TREE, BASE_CONTENTS)


class TestInitialIndexAndPersistence:
    def test_valid_sources_produce_persisted_chunks_and_symbols(self, world):
        result = world.run()
        assert result["status"] == "ready"
        assert result["chunks"] == len(world.chunks.docs)
        assert result["symbols"] == len(world.symbols.docs)
        assert result["chunks"] > 0
        assert result["symbols"] > 0

        # Revision stamping on semantic artifacts.
        for chunk in world.chunks.docs:
            assert chunk["revision_tree_sha"] == "sha-A"
            assert chunk["chunk_type"] in {
                "preamble", "symbol", "section", "fallback",
            }
        for symbol in world.symbols.docs:
            assert symbol["revision_tree_sha"] == "sha-A"

        statuses = {d["path"]: d["parse_status"] for d in world.files.docs}
        assert statuses["auth.py"] == "ok"
        assert statuses["cart.js"] == "ok"

    def test_statistics_reflect_persisted_reality_not_claims(self, world):
        result = world.run()
        stats = asyncio.run(world.indexer.get_index_statistics(world.repo_id))
        assert stats["chunks"] == len(world.chunks.docs) == result["chunks"]
        assert stats["symbols"] == len(world.symbols.docs) == result["symbols"]
        assert stats["files"] == len(world.files.docs)


class TestIncrementalSemantics:
    def test_unchanged_rerun_skips_fetch_and_preserves_children(self, monkeypatch):
        world = IndexWorld(monkeypatch, BASE_TREE, BASE_CONTENTS)
        world.run()
        assert world.content_calls["count"] == 2

        # Tamper-marker: prove children are NOT rebuilt on the fast path.
        victim = world.chunks.docs[0]
        victim["content"] = "TAMPERED-MARKER"

        # Count real parse work too (counters, not log eyeballing).
        parse_calls = {"count": 0}
        original_parse_scan = world.indexer._parse_and_scan

        def counting_parse_scan(*args, **kwargs):
            parse_calls["count"] += 1
            return original_parse_scan(*args, **kwargs)

        world.indexer._parse_and_scan = counting_parse_scan

        # Leg 1 — unchanged fast path: identical tree_sha short-circuits
        # before any GitHub/provider work.
        calls_before = world.content_calls["count"]
        parses_before = parse_calls["count"]
        result = world.run()  # same tree_sha -> unchanged fast path
        assert result["status"] == "unchanged"
        assert world.content_calls["count"] == calls_before, (
            "unchanged rerun must not refetch any file"
        )
        assert parse_calls["count"] == parses_before
        assert world.chunks.docs[0]["content"] == "TAMPERED-MARKER"

        # Leg 2 — TRUE incremental path: the TREE moved upstream but every
        # file blob sha is identical (e.g. a sibling path outside our
        # inventory changed). The fast path must NOT fire (tree differs);
        # per-file blob-sha detection must skip fetch AND parse for each
        # unchanged file, seeded outcomes must carry their history, and
        # partition_replaceable_paths must retain their stored children.
        async def fake_tree_moved(repo, metadata=None):
            assert metadata is not None
            return {
                "items": [dict(item) for item in BASE_TREE],
                "tree_sha": "sha-moved",
                "truncated": False,
            }

        world.indexer.fetch_repository_tree = fake_tree_moved

        fetches_before = world.content_calls["count"]
        parses_before = parse_calls["count"]
        result_incremental = world.run(force=False)

        assert result_incremental["status"] in {"ready", "partial"}
        assert result_incremental["changed"] == 0
        assert world.content_calls["count"] == fetches_before, (
            "blob-sha-identical files must not be refetched"
        )
        assert parse_calls["count"] == parses_before, (
            "blob-sha-identical files must not be reparsed"
        )
        # Stored children survived untouched (marker intact, no duplicates).
        assert world.chunks.docs[0]["content"] == "TAMPERED-MARKER"
        assert result_incremental["chunks"] == len(world.chunks.docs)
        # Revision stamp advanced on the index while children persist.
        repo_index = [
            d for d in world.repositories.docs
        ][0]["index"]
        assert repo_index["tree_sha"] == "sha-moved"

    def test_changed_file_replaces_only_its_own_semantic_data(self, monkeypatch):
        world = IndexWorld(monkeypatch, BASE_TREE, BASE_CONTENTS)
        world.run()

        # Marker MUST come from a chunk containing the bytes that will
        # change — not an invariant preamble chunk.
        old_marker_chunks = [
            c for c in world.chunks.docs
            if c["path"] == "auth.py" and "MAX_RETRIES = 3" in c["content"]
        ]
        assert old_marker_chunks, "fixture must contain the modified constant"
        old_marker = old_marker_chunks[0]["content"]
        js_chunk_contents = [
            c["content"] for c in world.chunks.docs if c["path"] == "cart.js"
        ]

        # Change ONLY auth.py upstream.
        new_contents = dict(BASE_CONTENTS)
        new_contents["auth.py"] = PY_GOOD.replace("MAX_RETRIES = 3", "MAX_RETRIES = 7")
        assert "MAX_RETRIES = 7" in new_contents["auth.py"]
        new_tree = [dict(item) for item in BASE_TREE]
        new_tree[0]["sha"] = "sha-auth-v2"

        import app.services.repository_service as rsm

        original_fetch = rsm.fetch_file_content

        async def swapped(repo_url, file_path):
            world.content_calls["count"] += 1
            return {"path": file_path, "content": new_contents[file_path], "is_binary": False}

        rsm.fetch_file_content = swapped
        world.tree_sha = "sha-B"
        # Rebind tree/metadata seams to the NEW revision.
        async def fake_tree_v2(repo, metadata=None):
            return {"items": new_tree, "tree_sha": "sha-B", "truncated": False}
        world.indexer.fetch_repository_tree = fake_tree_v2

        try:
            result = world.run(force=False)
        finally:
            rsm.fetch_file_content = original_fetch

        assert result["status"] == "ready"
        assert result["changed"] == 1
        # auth.py chunks replaced: old constant text gone, new present...
        py_markers = [c["content"] for c in world.chunks.docs if c["path"] == "auth.py"]
        assert old_marker not in py_markers
        assert any("MAX_RETRIES = 7" in c for c in py_markers)
        assert any(c["revision_tree_sha"] == "sha-B" for c in world.chunks.docs)
        # ...while cart.js chunks are byte-identical survivors.
        surviving_js = [
            c["content"] for c in world.chunks.docs if c["path"] == "cart.js"
        ]
        assert surviving_js == js_chunk_contents
        assert all(c["revision_tree_sha"] == "sha-A" for c in world.chunks.docs if c["path"] == "cart.js")
        assert world.content_calls["count"] == 3  # only the changed file

    def test_deleted_files_lose_all_semantic_records(self, monkeypatch):
        world = IndexWorld(monkeypatch, BASE_TREE, BASE_CONTENTS)
        world.run()
        assert any(c["path"] == "cart.js" for c in world.chunks.docs)

        tree_without_js = [BASE_TREE[0]]
        async def fake_tree_deleted(repo, metadata=None):
            return {"items": tree_without_js, "tree_sha": "sha-C", "truncated": False}
        world.indexer.fetch_repository_tree = fake_tree_deleted
        world.tree_sha = "sha-C"

        result = world.run(force=True)
        assert "removed" in result and result["removed"] == 1
        assert not any(c["path"] == "cart.js" for c in world.chunks.docs)
        assert not any(s["path"] == "cart.js" for s in world.symbols.docs)
        assert not any(f["path"] == "cart.js" for f in world.files.docs)
        assert any(f["path"] == "auth.py" for f in world.files.docs)


class TestDegradedEndToEndIndexing:
    def test_parser_failure_still_yields_fallback_chunks(self, monkeypatch):
        tree = [_blob("broken.py"), _blob("ruby.rb")]
        contents = {
            "broken.py": PY_BROKEN,
            "ruby.rb": "def greet\n  puts 'hi'\nend\n",
        }
        world = IndexWorld(monkeypatch, tree, contents)
        result = world.run()
        assert result["status"] in {"ready", "partial"}

        statuses = {d["path"]: d["parse_status"] for d in world.files.docs}
        assert statuses["broken.py"] == "fallback"
        assert statuses["ruby.rb"] == "fallback"
        # Both files hold REAL chunks despite no clean AST.
        assert all(
            any(c["path"] == p for c in world.chunks.docs)
            for p in ("broken.py", "ruby.rb")
        )
        assert all(
            c["chunk_type"] == "fallback"
            for c in world.chunks.docs
            if c["path"] == "ruby.rb"
        )

    def test_zero_symbol_source_gets_full_coverage_and_honest_warning(
        self, monkeypatch
    ):
        tree = [_blob("consts.py")]
        world = IndexWorld(monkeypatch, tree, {"consts.py": ZERO_SYMBOL_PY})
        result = world.run()
        assert result["status"] == "ready"
        quality_warnings = result["quality"]["warnings"]
        assert any("fallback parsing" in w for w in quality_warnings)
        # Full line coverage through deterministic windows.
        covered = {
            idx
            for chunk in world.chunks.docs
            for idx in range(chunk["start_line"], chunk["end_line"] + 1)
        }
        assert len(covered) == len(ZERO_SYMBOL_PY.splitlines())

    def test_empty_file_is_empty_not_failed(self, monkeypatch):
        tree = [_blob("nothing.py"), _blob("real.py")]
        contents = {"nothing.py": "", "real.py": PY_GOOD}
        world = IndexWorld(monkeypatch, tree, contents)
        result = world.run()
        statuses = {d["path"]: d["parse_status"] for d in world.files.docs}
        assert statuses["nothing.py"] == "empty"
        assert statuses["real.py"] == "ok"
        assert not any(c["path"] == "nothing.py" for c in world.chunks.docs)
        assert result["status"] == "ready"

    def test_timings_reported_from_real_run(self, monkeypatch):
        world = IndexWorld(monkeypatch, BASE_TREE, BASE_CONTENTS)
        result = world.run()
        timings = result["timings"]
        assert timings["parse_seconds"] >= 0
        assert timings["chunk_seconds"] >= 0
        assert timings["slowest_file"] in BASE_CONTENTS
