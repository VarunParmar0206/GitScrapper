"""Claim validation for LLM-generated analysis.

The LLM synthesizes explanations from structured evidence, but it must NOT
have final authority over factual correctness. Every important claim is
checked against deterministic index facts:

- files/paths mentioned must exist in the indexed inventory
- framework/database/auth claims must be backed by detector output
- workflows are tagged graph-derived (trusted) or llm-inferred (low
  confidence) and dropped when they cite nonexistent files

Pure functions only. Returns cleaned data PLUS a validation report so the
UI can show exactly what was adjusted or dropped.
"""

import re
from typing import Any

PATH_TOKEN_RE = re.compile(r"[\w./\\-]+\.(?:py|js|jsx|ts|tsx|go|java|rs|rb|php|cs|c|cpp|h|hpp|kt|swift|json|ya?ml|toml)")

# Terms that, when they appear inside a *claim string*, require matching
# detector evidence. Matched case-insensitively against known names.
CLAIM_TERM_MAP = {
    "databases": ["mongo", "postgres", "mysql", "sqlite", "redis", "dynamodb",
                  "elasticsearch", "firebase", "supabase", "prisma", "cassandra",
                  "oracle", "sqlserver", "mssql", "mariadb", "cockroachdb",
                  "neo4j", "influxdb", "clickhouse", "couchdb", "database"],
    "authentication": ["jwt", "oauth", "session", "auth0", "clerk", "nextauth",
                       "firebase auth", "passport"],
}


def _known_names_lower(tech_info: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for category in ("frameworks", "databases", "cloud_services", "auth_systems",
                     "message_queues", "testing_frameworks", "containerization"):
        for item in tech_info.get(category, []) or []:
            name = item.get("name") if isinstance(item, dict) else str(item)
            if name:
                names.add(str(name).lower())
    return names


def _path_exists(path: str, known_paths: set[str]) -> bool:
    normalized = path.replace("\\", "/").strip("./").lower()
    if not normalized:
        return False
    if path in known_paths:
        return True
    # Allow directory references and suffix matches.
    return any(known == normalized or known.endswith("/" + normalized) for known in known_paths)


def validate_architecture(
    architecture: dict[str, Any],
    tech_info: dict[str, Any],
    endpoint_count: int,
    db_model_names: list[str],
    auth_keywords: set[str],
) -> tuple[dict[str, Any], list[dict]]:
    """Null out unsupported architecture sub-claims instead of publishing them.

    Rules:
      - A claim naming a SPECIFIC technology (e.g. "PostgreSQL") requires
        evidence for THAT technology — unrelated detected techs do not count.
      - A generic claim (e.g. "a database persists state") passes only when
        some supporting evidence exists at all.
    """
    adjustments: list[dict] = []
    known = _known_names_lower(tech_info)
    cleaned = dict(architecture or {})
    model_names_lower = {name.lower() for name in db_model_names}

    def _specific_terms_hit(text: str, terms: list[str]) -> list[str]:
        lowered = text.lower()
        return [term for term in terms if term in lowered]

    def _evidence_supports(terms: list[str], extra_evidence: set[str]) -> bool:
        haystack = known | extra_evidence
        return any(
            term in name or name in term
            for term in terms
            for name in haystack
            if name
        )

    backend_frameworks = {
        str(item.get("name", "")).lower()
        for item in tech_info.get("frameworks", []) or []
        if isinstance(item, dict)
        and item.get("category") in {"backend_framework", None}
    }

    backend_text = str(cleaned.get("backend") or "").strip()
    if backend_text and not (
        endpoint_count > 0
        or backend_frameworks
        or tech_info.get("entry_points")
    ):
        cleaned["backend"] = ""
        adjustments.append({
            "claim": "architecture.backend",
            "reason": f"No backend endpoints, server frameworks or entry points were detected. Dropped claim: '{backend_text[:120]}'",
        })

    database_text = str(cleaned.get("database") or "").strip()
    if database_text:
        named_terms = _specific_terms_hit(database_text, CLAIM_TERM_MAP["databases"])
        has_any_db_evidence = bool(
            tech_info.get("databases") or db_model_names
        )
        if named_terms:
            if not _evidence_supports(named_terms, model_names_lower):
                cleaned["database"] = ""
                adjustments.append({
                    "claim": "architecture.database",
                    "reason": (
                        f"Claim references '{named_terms[0]}' but no matching "
                        "database dependency, ORM model or storage configuration "
                        f"was detected (detected: {sorted(known) or 'none'}). Dropped claim."
                    ),
                })
        elif not has_any_db_evidence:
            cleaned["database"] = ""
            adjustments.append({
                "claim": "architecture.database",
                "reason": "No database dependency, ORM model or storage configuration was detected. Dropped claim.",
            })

    auth_text = str(cleaned.get("authentication") or "").strip()
    if auth_text:
        named_terms = _specific_terms_hit(auth_text, CLAIM_TERM_MAP["authentication"])
        keyword_pool = auth_keywords | {
            item.get("name", "").lower()
            for item in tech_info.get("auth_systems", []) or []
            if isinstance(item, dict)
        }
        if named_terms:
            if not _evidence_supports(named_terms, keyword_pool):
                cleaned["authentication"] = ""
                adjustments.append({
                    "claim": "architecture.authentication",
                    "reason": (
                        f"Claim references '{named_terms[0]}' but no authentication "
                        "dependency, middleware or token handling was detected. Dropped claim."
                    ),
                })
        elif not keyword_pool:
            cleaned["authentication"] = ""
            adjustments.append({
                "claim": "architecture.authentication",
                "reason": "No authentication dependencies, middleware or token handling was detected. Dropped claim.",
            })

    external_services = cleaned.get("external_services")
    if isinstance(external_services, list) and external_services:
        verified = [
            service for service in external_services
            if isinstance(service, str)
            and any(name and name in service.lower() or service.lower() in name
                    for name in known | {t.lower() for t in CLAIM_TERM_MAP["databases"]})
        ]
        dropped = len(external_services) - len(verified)
        cleaned["external_services"] = verified
        if dropped:
            adjustments.append({
                "claim": "architecture.external_services",
                "reason": f"{dropped} external service(s) had no matching dependency or configuration evidence and were removed.",
            })

    return cleaned, adjustments


def validate_workflows(
    workflows: list[dict],
    graph_flows: list[dict],
    known_paths: set[str],
) -> tuple[list[dict], list[dict]]:
    """Tag workflow provenance and drop ones citing nonexistent files."""
    adjustments: list[dict] = []
    validated: list[dict] = []

    flow_step_index: set[str] = set()
    for flow in graph_flows or []:
        for step in flow.get("steps", []):
            flow_step_index.add(step.split("::")[0].lower())

    for workflow in workflows or []:
        if not isinstance(workflow, dict):
            continue
        steps = workflow.get("steps") or []
        cited_paths = [
            token.replace("\\", "/")
            for step in steps if isinstance(step, str)
            for token in PATH_TOKEN_RE.findall(step)
        ]
        bad_paths = [p for p in cited_paths if not _path_exists(p, known_paths)]

        if bad_paths:
            adjustments.append({
                "claim": f"workflow '{workflow.get('name', '')}'",
                "reason": f"Cites {len(bad_paths)} nonexistent file(s), e.g. '{bad_paths[0]}'. Workflow dropped.",
            })
            continue

        entry_file = (workflow.get("steps") or [""])[0].split("::")[0].lower() if steps else ""
        derived_from_graph = bool(entry_file and entry_file in flow_step_index)

        validated.append({
            **workflow,
            "source": "graph-derived" if derived_from_graph else "llm-inferred",
            "confidence": "HIGH" if derived_from_graph else "LOW",
        })

    return validated, adjustments


def validate_issue_locations(
    items: list[dict],
    kind: str,
    known_paths: set[str],
) -> tuple[list[dict], list[dict]]:
    """Issues/recommendations keep only evidence that points at real files.

    Items without any location pass through but are marked as general
    observations rather than file-backed findings.
    """
    adjustments: list[dict] = []
    validated: list[dict] = []

    for item in items or []:
        if not isinstance(item, dict):
            continue
        location = str(item.get("location") or "").strip()
        if not location:
            validated.append({**item, "location_verified": False})
            continue
        cited = PATH_TOKEN_RE.findall(location) or [location]
        if all(_path_exists(path, known_paths) for path in cited):
            validated.append({**item, "location_verified": True})
        else:
            adjustments.append({
                "claim": f"{kind} '{item.get('title', '')}'",
                "reason": f"Location '{location}' does not exist in the repository index. Item dropped.",
            })

    return validated, adjustments


def run_full_validation(
    analysis: dict[str, Any],
    tech_info: dict[str, Any],
    known_paths: set[str],
    graph_flows: list[dict],
    endpoint_count: int,
    db_model_names: list[str],
    auth_keywords: set[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate every important LLM claim. Returns (analysis, report)."""
    all_adjustments: list[dict] = []

    architecture = analysis.get("architecture") or {}
    if isinstance(architecture, dict):
        cleaned_architecture, adjustments = validate_architecture(
            architecture, tech_info, endpoint_count, db_model_names, auth_keywords,
        )
        analysis["architecture"] = cleaned_architecture
        all_adjustments.extend(adjustments)

    workflows = analysis.get("workflows") or []
    validated_workflows, adjustments = validate_workflows(workflows, graph_flows, known_paths)
    analysis["workflows"] = validated_workflows
    all_adjustments.extend(adjustments)

    issues = analysis.get("issues") or []
    validated_issues, adjustments = validate_issue_locations(issues, "issue", known_paths)
    analysis["issues"] = validated_issues
    all_adjustments.extend(adjustments)

    recommendations = analysis.get("recommendations") or []
    validated_recommendations, adjustments = validate_issue_locations(
        recommendations, "recommendation", known_paths,
    )
    analysis["recommendations"] = validated_recommendations
    all_adjustments.extend(adjustments)

    report = {
        "claims_checked": (
            len(issues) + len(recommendations) + len(workflows)
            + sum(1 for key in ("backend", "database", "authentication")
                  if str((analysis.get("architecture") or {}).get(key) or "").strip())
            + len((analysis.get("architecture") or {}).get("external_services") or [])
        ),
        "adjustments": all_adjustments,
        "adjusted_or_dropped": len(all_adjustments),
        "passed": True,
    }
    return analysis, report
