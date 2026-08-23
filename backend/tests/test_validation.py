"""Regression tests: post-LLM claim validation (hallucination guard)."""

from app.intelligence.validation import (
    run_full_validation,
    validate_architecture,
    validate_issue_locations,
    validate_workflows,
)

TECH_INFO = {
    "frameworks": [
        {"name": "FastAPI", "category": "backend_framework", "confidence": 0.95},
    ],
    "databases": [{"name": "MongoDB", "confidence": 0.9}],
    "auth_systems": [],
    "cloud_services": [],
    "message_queues": [],
    "testing_frameworks": [],
    "containerization": [],
}

KNOWN_PATHS = {"src/main.py", "src/auth.py", "src/models/user.py", "README.md"}


class TestArchitectureValidation:
    def test_supported_database_claim_survives(self):
        architecture = {"database": "Uses MongoDB for persistence."}
        cleaned, adjustments = validate_architecture(
            architecture, TECH_INFO, endpoint_count=0, db_model_names=[], auth_keywords=set()
        )
        assert cleaned["database"] != ""
        assert adjustments == []

    def test_unsupported_database_claim_dropped(self):
        architecture = {"database": "Uses PostgreSQL with replication."}
        cleaned, adjustments = validate_architecture(
            architecture, TECH_INFO, endpoint_count=0, db_model_names=[], auth_keywords=set()
        )
        assert cleaned["database"] == ""
        assert any(a["claim"] == "architecture.database" for a in adjustments)

    def test_database_claim_backed_by_orm_models_survives(self):
        architecture = {"database": "SQLAlchemy models persist application state."}
        cleaned, _ = validate_architecture(
            architecture,
            {**TECH_INFO, "databases": []},
            endpoint_count=0,
            db_model_names=["User", "Order"],
            auth_keywords=set(),
        )
        assert cleaned["database"] != ""

    def test_backend_claim_dropped_without_evidence(self):
        architecture = {"backend": "A Node.js Express server handles requests."}
        cleaned, adjustments = validate_architecture(
            architecture,
            tech_info={"frameworks": [], "databases": [], "auth_systems": [],
                       "cloud_services": [], "message_queues": [],
                       "testing_frameworks": [], "containerization": []},
            endpoint_count=0,
            db_model_names=[],
            auth_keywords=set(),
        )
        assert cleaned["backend"] == ""
        assert any(a["claim"] == "architecture.backend" for a in adjustments)

    def test_backend_claim_survives_with_endpoints(self):
        architecture = {"backend": "FastAPI serves the REST API."}
        cleaned, adjustments = validate_architecture(
            architecture, TECH_INFO, endpoint_count=4, db_model_names=[], auth_keywords=set()
        )
        assert cleaned["backend"] != ""
        assert adjustments == []

    def test_auth_claim_requires_evidence(self):
        architecture = {"authentication": "Uses JWT bearer tokens."}
        cleaned, adjustments = validate_architecture(
            architecture, TECH_INFO, 0, [], auth_keywords=set()
        )
        assert cleaned["authentication"] == ""

        cleaned2, _ = validate_architecture(
            architecture, TECH_INFO, 0, [], auth_keywords={"pyjwt"}
        )
        assert cleaned2["authentication"] != ""

    def test_invented_external_services_removed(self):
        architecture = {"external_services": ["Stripe", "MadeUpQueueSystem"]}
        cleaned, adjustments = validate_architecture(
            architecture,
            {**TECH_INFO, "cloud_services": [{"name": "Stripe", "confidence": 0.9}]},
            0, [], set(),
        )
        assert cleaned["external_services"] == ["Stripe"]
        assert any("external_services" in a["claim"] for a in adjustments)


class TestWorkflowValidation:
    def test_workflow_citing_fake_file_dropped(self):
        workflows = [
            {"name": "login", "steps": ["src/fake_file.py::login", "src/auth.py::verify"]}
        ]
        validated, adjustments = validate_workflows(workflows, [], KNOWN_PATHS)
        assert validated == []
        assert len(adjustments) == 1

    def test_graph_derived_workflow_tagged_high_confidence(self):
        flows = [{"steps": ["src/auth.py::verify", "src/models/user.py::find"]}]
        workflows = [
            {"name": "login", "steps": ["src/auth.py::verify", "src/models/user.py::find"]}
        ]
        validated, _ = validate_workflows(workflows, flows, KNOWN_PATHS)
        assert validated[0]["source"] == "graph-derived"
        assert validated[0]["confidence"] == "HIGH"

    def test_llm_inferred_workflow_tagged_low_confidence(self):
        workflows = [{"name": "deploy", "steps": ["README.md::step"]}]
        validated, _ = validate_workflows(workflows, [], KNOWN_PATHS)
        assert validated[0]["source"] == "llm-inferred"
        assert validated[0]["confidence"] == "LOW"


class TestIssueLocationValidation:
    def test_issue_with_real_location_kept_and_verified(self):
        issues = [{"title": "SQL risk", "location": "src/auth.py"}]
        validated, adjustments = validate_issue_locations(issues, "issue", KNOWN_PATHS)
        assert validated[0]["location_verified"] is True
        assert adjustments == []

    def test_issue_with_invented_location_dropped(self):
        issues = [{"title": "RCE", "location": "src/does_not_exist.py"}]
        validated, adjustments = validate_issue_locations(issues, "issue", KNOWN_PATHS)
        assert validated == []
        assert len(adjustments) == 1

    def test_issue_without_location_marked_unverified_not_dropped(self):
        issues = [{"title": "No tests detected", "description": "general observation"}]
        validated, adjustments = validate_issue_locations(issues, "issue", KNOWN_PATHS)
        assert validated[0]["location_verified"] is False
        assert adjustments == []


class TestFullValidation:
    def test_report_counts_adjustments(self):
        analysis = {
            "architecture": {
                "database": "Uses Oracle DB.",
                "authentication": "JWT everywhere.",
                "backend": "Express server.",
            },
            "workflows": [{"name": "x", "steps": ["src/ghost.py::run"]}],
            "issues": [{"title": "t", "location": "src/nope.py"}],
            "recommendations": [],
        }
        cleaned, report = run_full_validation(
            analysis, TECH_INFO, KNOWN_PATHS, [], endpoint_count=0,
            db_model_names=[], auth_keywords=set(),
        )
        assert cleaned["architecture"]["database"] == ""
        assert cleaned["workflows"] == []
        assert cleaned["issues"] == []
        assert report["adjusted_or_dropped"] >= 3
        assert report["claims_checked"] >= 3
