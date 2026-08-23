"""Regression tests: multi-signal technology detection.

Covers: manifest deps, import-only signals (no manifests), config presence,
browser-extension architecture, ML frameworks, and architecture evidence.
"""

from app.services.technology_detector import detect_technologies


def _tree(paths):
    return [{"type": "blob", "path": path, "size": 100} for path in paths]


class TestManifestSignals:
    def test_fastapi_from_requirements(self):
        result = detect_technologies(
            _tree(["main.py", "requirements.txt"]),
            {"requirements.txt": "fastapi==0.110\nuvicorn\n"},
        )
        names = {f["name"] for f in result["frameworks"]}
        assert "FastAPI" in names
        fastapi = next(f for f in result["frameworks"] if f["name"] == "FastAPI")
        assert fastapi["confidence"] >= 0.9
        assert any("requirements.txt" in ev for ev in fastapi["evidence"])

    def test_express_from_package_json(self):
        result = detect_technologies(
            _tree(["server.js", "package.json"]),
            {"package.json": '{"dependencies": {"express": "^4.18.0"}}'},
        )
        assert any(f["name"] == "Express" for f in result["frameworks"])


class TestImportOnlySignals:
    def test_framework_detected_without_manifest(self):
        # No package.json anywhere — detection must still work from imports.
        result = detect_technologies(
            _tree(["src/app.js", "src/routes.js"]),
            {},
            import_signals={
                "external_ids": ["external:express", "external:react"],
                "raw_imports": [],
            },
        )
        names = {f["name"] for f in result["frameworks"]}
        assert "Express" in names
        assert "React" in names
        express = next(f for f in result["frameworks"] if f["name"] == "Express")
        assert any("source code" in ev.lower() for ev in express["evidence"])
        # Import-only evidence must carry LOWER confidence than manifests.
        assert express["confidence"] < 0.95

    def test_ml_framework_from_python_imports(self):
        result = detect_technologies(
            _tree(["train.py"]),
            {},
            import_signals={"raw_imports": ["torch", "torchvision", "sklearn"]},
        )
        names = {f["name"] for f in result["ml_frameworks"]}
        assert "PyTorch" in names
        assert "scikit-learn" in names


class TestConfigPresenceSignals:
    def test_tailwind_from_config(self):
        result = detect_technologies(_tree(["tailwind.config.js", "index.html"]), {})
        assert any(f["name"] == "Tailwind CSS" for f in result["frameworks"])

    def test_graphql_protocol_from_schema(self):
        result = detect_technologies(_tree(["schema.graphql", "resolvers.js"]), {})
        assert any(p["name"] == "GraphQL" for p in result["api_protocols"])

    def test_grpc_from_proto(self):
        result = detect_technologies(_tree(["proto/service.proto"]), {})
        assert any("gRPC" in p["name"] for p in result["api_protocols"])


class TestArchitectureDetection:
    def test_browser_extension(self):
        manifest = '{"manifest_version": 3, "content_scripts": [{"matches": ["<all_urls>"]}]}'
        result = detect_technologies(
            _tree(["manifest.json", "content.js"]),
            {"manifest.json": manifest},
        )
        assert result["architecture_type"] == "browser_extension"
        assert result["architecture_evidence"]
        assert any("Chrome Extension" in f["name"] for f in result["frameworks"])

    def test_monorepo(self):
        result = detect_technologies(
            _tree(["apps/web/package.json", "apps/api/package.json", "package.json"]),
            {},
        )
        assert result["is_monorepo"] is True
        assert result["architecture_type"] == "monorepo"

    def test_serverless(self):
        result = detect_technologies(_tree(["vercel.json", "api/handler.js"]), {})
        assert result["architecture_type"] == "serverless"

    def test_python_cli(self):
        result = detect_technologies(
            _tree(["setup.py", "pkg/__init__.py"]),
            {"setup.py": "entry_points={'console_scripts': ['tool=pkg:main']}", "pyproject.toml": ""},
        )
        assert result["architecture_type"] == "cli"

    def test_microservices_evidence(self):
        result = detect_technologies(
            _tree(["Dockerfile", "svc2/Dockerfile", "docker-compose.yml"]),
            {},
        )
        assert result["architecture_type"] == "microservices"
        assert result["architecture_evidence"]

    def test_every_architecture_has_evidence_or_is_default(self):
        result = detect_technologies(_tree(["main.py"]), {})
        # monolith is the honest default; no invented evidence required.
        assert result["architecture_type"] in {"monolith", "library", "cli"}


class TestLanguagePercentages:
    def test_language_distribution(self):
        result = detect_technologies(
            _tree(["a.py", "b.py", "c.js"]), {}
        )
        languages = result["languages"]
        assert languages["Python"] == pytest_approx(66.67)


def pytest_approx(value):
    class _Approx:
        def __eq__(self, other):
            return abs(other - value) < 0.1

    return _Approx()
