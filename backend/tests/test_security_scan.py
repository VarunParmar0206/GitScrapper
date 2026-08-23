"""Regression tests: deterministic security scanner."""

from app.intelligence.security_scan import scan_content, scan_files, summarize_findings


class TestSecretDetection:
    def test_aws_key_detected(self):
        content = 'client = boto3.client("s3", aws_access_key_id="AKIAIOSFODNN7EXAMPLE")'
        findings = scan_content(content)
        assert any(f["rule_id"] == "SEC-AWS-KEY" for f in findings)
        finding = next(f for f in findings if f["rule_id"] == "SEC-AWS-KEY")
        assert finding["severity"] == "critical"
        assert finding["confidence"] >= 0.9
        assert finding["line"] == 1

    def test_placeholder_credentials_not_flagged(self):
        content = 'API_KEY = process.env.API_KEY\nSECRET = "your-api-key-here"\ntoken = "<placeholder>"'
        findings = scan_content(content)
        assert not any(f["category"] == "secrets" for f in findings)

    def test_private_key_block(self):
        content = "PEM = '''-----BEGIN RSA PRIVATE KEY-----\nMIIEow...\n'''"
        findings = scan_content(content)
        assert any(f["rule_id"] == "SEC-PRIVATE-KEY" for f in findings)

    def test_mongo_uri_with_credentials(self):
        content = 'MONGO_URL = "mongodb://admin:s3cret@cluster0.abc.mongodb.net/db"'
        findings = scan_content(content)
        assert any(f["rule_id"] == "SEC-MONGO-URI" for f in findings)


class TestInjectionAndExecDetection:
    def test_shell_true(self):
        findings = scan_content('subprocess.run(cmd, shell=True, capture_output=True)')
        assert any(f["rule_id"] == "SEC-SHELL-TRUE" for f in findings)

    def test_python_eval(self):
        findings = scan_content("result = eval(user_input)")
        assert any(f["rule_id"] == "SEC-PY-EVAL" for f in findings)

    def test_sql_fstring(self):
        findings = scan_content('cursor.execute(f"SELECT * FROM users WHERE id = {uid}")')
        assert any(f["rule_id"] == "SEC-SQL-FSTRING" for f in findings)

    def test_tls_verification_disabled(self):
        assert any(
            f["rule_id"] == "SEC-TLS-VERIFY-OFF-PY"
            for f in scan_content("requests.get(url, verify=False)")
        )
        assert any(
            f["rule_id"] == "SEC-TLS-VERIFY-OFF-JS"
            for f in scan_content("https.createServer({ rejectUnauthorized: false }, app)")
        )


class TestEvidenceFields:
    def test_finding_has_line_and_excerpt(self):
        content = "import os\n\ntoken = 'ghp_' + 'A' * 40\n"
        # Use a realistic token shape
        content = "token = 'ghp_" + "A" * 36 + "'"
        findings = scan_content(content)
        assert findings, "expected at least one finding"
        first = findings[0]
        assert set(first) >= {"rule_id", "title", "severity", "confidence", "line", "excerpt"}
        assert first["line"] == 1
        assert "ghp_" in first["excerpt"]

    def test_per_file_cap(self):
        content = "\n".join(
            f'data{index} = eval("1")' for index in range(50)
        )
        findings = scan_content(content)
        assert len(findings) <= 10


class TestScanFiles:
    def test_sorted_by_severity_across_files(self):
        contents = {
            "a_low.py": 'h = hashlib.md5(b"x")',
            "b_critical.py": 'key = "AKIAIOSFODNN7EXAMPLE"',
        }
        findings = scan_files(contents)
        assert findings[0]["severity"] == "critical"
        assert findings[0]["path"] == "b_critical.py"

    def test_summarize_counts_by_severity(self):
        summary = summarize_findings(
            [
                {"path": "a", "severity": "critical", "confidence": 1, "line": 1},
                {"path": "b", "severity": "high", "confidence": 1, "line": 2},
                {"path": "b", "severity": "high", "confidence": 1, "line": 3},
            ]
        )
        assert summary["total"] == 3
        assert summary["by_severity"]["critical"] == 1
        assert summary["by_severity"]["high"] == 2
        assert summary["files_affected"] == 2

    def test_clean_code_produces_no_findings(self):
        content = (
            "def add(a, b):\n"
            "    return a + b\n"
            "\n"
            "print(add(os.environ['X'], 2))\n"
        )
        assert scan_content(content) == []
