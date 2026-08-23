"""Deterministic static security scanning.

Runs over already-fetched source content during indexing. Every finding is
evidence-backed (file, line, matched excerpt) and carries a confidence so
the report layer can audit or drop it. Pure functions only — no I/O.

This is a heuristic scanner: it surfaces *signals* for human review, not
confirmed vulnerabilities. Findings are capped to keep large repositories
bounded.
"""

import re
from dataclasses import dataclass

MAX_FINDINGS_PER_FILE = 10
MAX_TOTAL_FINDINGS = 200
MAX_EXCERPT_CHARS = 160


@dataclass(frozen=True)
class SecurityRule:
    rule_id: str
    title: str
    severity: str          # critical | high | medium | low
    confidence: float      # 0..1 — pattern precision
    pattern: re.Pattern
    category: str          # secrets | injection | unsafe_exec | transport | xss | crypto


def _rule(
    rule_id: str,
    title: str,
    severity: str,
    confidence: float,
    pattern: str,
    category: str,
    flags: int = 0,
) -> SecurityRule:
    return SecurityRule(
        rule_id=rule_id,
        title=title,
        severity=severity,
        confidence=confidence,
        pattern=re.compile(pattern, flags),
        category=category,
    )


# Values that look like secrets but are placeholders/examples.
_PLACEHOLDER_RE = re.compile(
    r"(?i)(?:process\.env|os\.environ|getenv|import\.meta\.env|config\[|"
    r"your[_-]?api[_-]?key|<[^>]+>|\$\{|placeholder|xxx+|dummy|"
    r"changeme|test[_-]?key|\*\*\*)"
)

RULES: list[SecurityRule] = [
    # ---------------- Secrets ----------------
    _rule(
        "SEC-AWS-KEY", "AWS access key ID literal", "critical", 0.95,
        r"\bAKIA[0-9A-Z]{16}\b", "secrets",
    ),
    _rule(
        "SEC-GCP-KEY", "Google API key literal", "critical", 0.9,
        r"\bAIza[0-9A-Za-z_\-]{35}\b", "secrets",
    ),
    _rule(
        "SEC-SLACK-TOKEN", "Slack token literal", "critical", 0.9,
        r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b", "secrets",
    ),
    _rule(
        "SEC-PRIVATE-KEY", "Embedded private key block", "critical", 0.98,
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----", "secrets",
    ),
    _rule(
        "SEC-GITHUB-TOKEN", "GitHub personal access token literal", "critical", 0.9,
        r"\bgh[pousr]_[0-9A-Za-z]{36,}\b", "secrets",
    ),
    _rule(
        "SEC-HARDCODED-CREDENTIAL", "Hardcoded credential assignment", "high", 0.55,
        r"(?i)\b(?:api[_-]?key|apikey|secret|access[_-]?token|auth[_-]?token|passwd|password)\b\s*[:=]\s*['\"][^'\"\s]{12,}['\"]",
        "secrets",
    ),
    _rule(
        "SEC-MONGO-URI", "MongoDB connection URI with credentials", "high", 0.85,
        r"mongodb(?:\+srv)?://[^/\s:'\"]+:[^@\s/']+@", "secrets",
    ),
    # ---------------- Unsafe execution / injection ----------------
    _rule(
        "SEC-SHELL-TRUE", "subprocess call with shell=True", "high", 0.9,
        r"shell\s*=\s*True", "unsafe_exec",
    ),
    _rule(
        "SEC-NODE-EXEC", "child_process exec usage (shell injection surface)", "medium", 0.7,
        r"\brequire\(\s*['\"]child_process['\"]\s*\).*\.exec\b|child_process\.exec\(", "unsafe_exec",
    ),
    _rule(
        "SEC-PY-EVAL", "Python eval()/exec() on dynamic input", "medium", 0.6,
        r"\b(?:eval|exec)\s*\(", "unsafe_exec",
    ),
    _rule(
        "SEC-JS-EVAL", "JavaScript eval() usage", "medium", 0.65,
        r"(?<![\w.$])eval\s*\(", "unsafe_exec",
    ),
    _rule(
        "SEC-PICKLE-LOAD", "Insecure deserialization via pickle.loads", "medium", 0.75,
        r"\bpickle\.loads?\s*\(|\byaml\.load\s*\((?![^)]*Loader)", "injection",
    ),
    _rule(
        "SEC-SQL-FSTRING", "SQL query built with f-string/format (injection risk)", "high", 0.6,
        r"(?is)\bf['\"](?:SELECT|INSERT|UPDATE|DELETE)[^'\"]*\{(?!\})|\.format\s*\([^)]*(?<!\))['\"]?(?:SELECT|INSERT|UPDATE|DELETE)",
        "injection",
    ),
    # ---------------- Transport / TLS ----------------
    _rule(
        "SEC-TLS-VERIFY-OFF-PY", "TLS certificate verification disabled", "high", 0.85,
        r"verify\s*=\s*False|CURLOPT_SSL_VERIFYPEER\s*,?\s*(?:false|0)|CHECK_VERIFY\s*=\s*(?:False|0)", "transport",
    ),
    _rule(
        "SEC-TLS-VERIFY-OFF-JS", "TLS verification disabled (rejectUnauthorized)", "high", 0.8,
        r"rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0", "transport",
    ),
    _rule(
        "SEC-GO-INSECURE-TLS", "Go InsecureSkipVerify enabled", "high", 0.85,
        r"InsecureSkipVerify\s*:\s*true", "transport",
    ),
    # ---------------- XSS ----------------
    _rule(
        "SEC-DANGEROUS-HTML", "dangerouslySetInnerHTML usage (XSS surface)", "medium", 0.6,
        r"dangerouslySetInnerHTML|v-html\s*=", "xss",
    ),
    _rule(
        "SEC-DOC-WRITE", "document.write of dynamic content", "low", 0.4,
        r"document\.write\s*\(", "xss",
    ),
    # ---------------- Weak crypto ----------------
    _rule(
        "SEC-WEAK-HASH", "MD5/SHA1 used (weak for security purposes)", "low", 0.5,
        r"hashlib\.(?:md5|sha1)\(|createHash\(\s*['\"](?:md5|sha1)['\"]", "crypto",
    ),
]


def _line_of(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def scan_content(content: str) -> list[dict]:
    """Scan one file's text and return evidence-backed findings."""
    findings: list[dict] = []
    if not content:
        return findings

    for rule in RULES:
        for match in rule.pattern.finditer(content):
            line = _line_of(content, match.start())
            excerpt_line = content.splitlines()[line - 1] if line <= content.count("\n") + 1 else ""
            excerpt = excerpt_line.strip()[:MAX_EXCERPT_CHARS]
            if rule.category == "secrets" and _PLACEHOLDER_RE.search(excerpt):
                continue
            findings.append(
                {
                    "rule_id": rule.rule_id,
                    "title": rule.title,
                    "severity": rule.severity,
                    "category": rule.category,
                    "confidence": rule.confidence,
                    "line": line,
                    "excerpt": excerpt,
                }
            )
            if len(findings) >= MAX_FINDINGS_PER_FILE:
                return findings
    return findings


def scan_files(
    contents_by_path: dict[str, str],
    max_total: int = MAX_TOTAL_FINDINGS,
) -> list[dict]:
    """Scan many files; returns findings sorted by severity with path attached."""
    severity_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    all_findings: list[dict] = []

    for path in sorted(contents_by_path):
        content = contents_by_path[path]
        if not content:
            continue
        for finding in scan_content(content):
            all_findings.append({"path": path, **finding})
            if len(all_findings) >= max_total:
                all_findings.sort(
                    key=lambda item: (
                        severity_rank.get(item["severity"], 9),
                        -item["confidence"],
                        item["path"],
                        item["line"],
                    )
                )
                return all_findings

    all_findings.sort(
        key=lambda item: (
            severity_rank.get(item["severity"], 9),
            -item["confidence"],
            item["path"],
            item["line"],
        )
    )
    return all_findings


def summarize_findings(findings: list[dict]) -> dict:
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for finding in findings:
        if finding["severity"] in counts:
            counts[finding["severity"]] += 1
    return {
        "total": len(findings),
        "by_severity": counts,
        "files_affected": len({finding["path"] for finding in findings}),
    }
