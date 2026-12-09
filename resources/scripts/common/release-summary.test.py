#!/usr/bin/env python3
"""Offline tests for the Jenkins release summary."""

import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("release_summary", Path(__file__).with_name("release-summary.py"))
summary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(summary)


class ReleaseSummary(unittest.TestCase):
    source = "1" * 40
    merge = "2" * 40
    digest = "sha256:" + "3" * 64
    product = "shiba-go-ditch-api-project"
    base_url = "https://jenkins.example.test/ci/"
    build_url = base_url + summary.COORDINATOR_JOB + "291/"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        identity = {"version": "1.1.55", "commit": self.merge, "digest": self.digest}
        self.promotion = {"payload": {
            "kind": "promotion", "status": "MERGED", "product": self.product, "version": "1.1.55",
            "develop_build": 430, "develop_job": self.product + "/develop",
            "source_commit": self.source, "merge_commit": self.merge,
        }}
        self.finalization = {"payload": {
            "kind": "finalization", "status": "SUCCESS", "product": self.product,
            **identity, "decision": {"decision": "APPROVED_EXCEPTION", "finding_count": 1},
        }}
        self.request = {"payload": {
            "kind": "deployment", "product": self.product, "prod_build": 260, "prod_job": self.product + "/prod",
            **identity, "promotion": self.promotion, "finalization": self.finalization,
        }}
        self.owner = {"payload": {
            "kind": "runtime-deployment", "product": self.product, "status": "SUCCESS",
            **identity, "observed": {**identity, "heartbeat": 200},
            "request_sha256": hashlib.sha256(summary.gate.canonical(self.request)).hexdigest(),
        }}
        self.semgrep = {"source_commit": self.source, "scanner": "semgrep-ce", "build_number": "430", "findings": 2}
        for name, obj in [
            ("promotion.json", self.promotion),
            ("finalization.json", self.finalization),
            ("deployment-request.json", self.request),
            ("summary-input/owner-receipt.json", self.owner),
            ("summary-input/semgrep-receipt.json", self.semgrep),
            ("develop/evidence/evidence.json", {
                "job": self.product + "/develop", "build": 430, "commit": self.source,
                "stages": [{"name": "Secret Scan", "result": "SUCCESS"}],
            }),
            ("prod/review.json", {"decision": "NEEDS_APPROVAL"}),
            ("prod/revalidated-review.json", {"decision": "NEEDS_APPROVAL"}),
        ]:
            self.write(name, obj)

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = summary.gate.canonical(data)
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def report(self, scanner, data):
        path = f"{scanner}-native.json"
        digest = self.write(f"prod/evidence/{path}", data)
        self.write(f"prod/evidence/{scanner}.json", {
            "scanner": scanner, "commit": self.merge, "image_digest": self.digest,
            "complete": True, "unfiltered": True, "native_report": {"path": path, "sha256": digest},
        })

    def render(self, owner_result="SUCCESS"):
        return summary.render(self.root, self.build_url, 430, 260, 129, owner_result)

    def test_exact_run_links_and_final_decision(self):
        html = self.render()
        for path in (summary.APP_JOB + "develop/430/", summary.COORDINATOR_JOB + "291/",
                     summary.APP_JOB + "prod/260/", summary.OWNER_JOB + "129/"):
            self.assertIn(f'href="{self.base_url}{path}"', html)
        for evidence in ("v1.1.55", self.source, self.merge, self.digest, "APPROVED_EXCEPTION",
                         "prod/revalidated-review.json", "2 項發現", "gitleaks-report.json", "HTTP 200",
                         "runtime-receipt.json"):
            self.assertIn(evidence, html)
        self.assertNotIn("prod/review.json", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("<style", html)

    def test_native_counts_include_zero_and_deduplicate_findings(self):
        trivy_item = {"VulnerabilityID": "CVE-2099-fixture", "PkgName": "libfixture",
                      "InstalledVersion": "1.0.0", "Severity": "HIGH"}
        self.report("trivy", {
            "SchemaVersion": 2, "Metadata": {"RepoDigests": ["image@" + self.digest]},
            "Results": [{"Target": "fixture", "Vulnerabilities": [trivy_item, trivy_item]}],
        })
        self.report("govulncheck", {"messages": [{"config": {}}]})
        self.report("harbor", {"artifact": {"digest": self.digest}, "report": {"vulnerabilities": []}})
        html = self.render()
        self.assertIn("Trivy</th><td>1 項 · CRITICAL 0 · HIGH 1", html)
        self.assertIn("govulncheck</th><td>0 項", html)
        self.assertIn("Harbor</th><td>0 項", html)
        self.assertIn("prod/evidence/trivy-native.json", html)
        self.write("prod/evidence/harbor-native.json", {"tampered": True})
        self.assertIn(f"Harbor</th><td>{summary.UNAVAILABLE}", self.render())

    def test_optional_receipts_must_be_exact_and_missing_is_distinct_from_zero(self):
        self.owner["payload"]["digest"] = "sha256:" + "0" * 64
        self.write("summary-input/owner-receipt.json", self.owner)
        self.semgrep["build_number"] = "429"
        self.write("summary-input/semgrep-receipt.json", self.semgrep)
        html = self.render()
        self.assertIn(f"Semgrep SAST</dt><dd>{summary.UNAVAILABLE}", html)
        self.assertIn(f"Trivy</th><td>{summary.UNAVAILABLE}", html)
        self.assertNotIn("HTTP 200", html)
        self.assertNotIn("runtime-receipt.json", html)

    def test_failed_owner_receipt_does_not_show_heartbeat(self):
        self.owner["payload"]["status"] = "FAILED"
        self.write("summary-input/owner-receipt.json", self.owner)
        html = self.render("FAILURE")
        self.assertIn("Jenkins 建置結果</dt><dd>FAILURE", html)
        self.assertIn("部署收據</dt><dd>FAILED", html)
        self.assertNotIn("HTTP 200", html)

    def test_initial_review_does_not_replace_final_decision(self):
        (self.root / "finalization.json").unlink()
        html = self.render()
        self.assertIn(f"最終決議</dt><dd>{summary.UNAVAILABLE}", html)
        self.assertIn("prod/revalidated-review.json", html)
        self.assertNotIn("APPROVED_EXCEPTION", html)

    def test_cli_creates_missing_output_parent(self):
        output = self.root / "reports/release-summary/index.html"
        self.assertFalse(output.parent.exists())
        subprocess.run([
            sys.executable, "-B", str(Path(__file__).with_name("release-summary.py")),
            "--root", str(self.root), "--build-url", self.build_url, "--source-build", "430",
            "--prod-build", "260", "--owner-build", "129", "--owner-result", "SUCCESS",
            "--output", str(output),
        ], check=True)
        self.assertIn("Owner #129", output.read_text(encoding="utf-8"))

    def test_only_canonical_coordinator_links_are_accepted(self):
        path = summary.COORDINATOR_JOB + "291/"
        for bad in (
            "javascript:/" + path,
            "https://user:token@jenkins.example.test/" + path,
            "https://jenkins.example.test/ci/../" + path,
            "https://jenkins.example.test/ci/" + path + "?redirect=/",
            "https://jenkins.example.test/ci/" + summary.OWNER_JOB + "291/",
            "https://jenkins.example.test/ci/" + summary.COORDINATOR_JOB + "0/",
            "https://jenkins.example.test/ci/" + path + '" onclick="alert(1)',
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                summary.jenkins_links(bad, 430, 260, 129)
        self.assertNotIn("<script>", self.render("<script>"))
        self.assertIn("&lt;script&gt;", self.render("<script>"))


if __name__ == "__main__":
    unittest.main()
