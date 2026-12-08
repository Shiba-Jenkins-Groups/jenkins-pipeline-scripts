#!/usr/bin/env python3
"""Offline tests for bounded XML used by App release workflows."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).parent
spec = importlib.util.spec_from_file_location("candidate_tests", ROOT / "release-candidate.test.py")
contracts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contracts)
gate, adapter, candidate = contracts.gate, contracts.adapter, contracts.candidate
limits = gate.xml_limits


def ordinary_failure(size):
    prefix = (
        b'<testsuite tests="1" failures="1"><testcase name="ordinaryAssertion">'
        b'<failure message="fixture assertion"/><system-out>'
    )
    suffix = b'</system-out></testcase></testsuite>'
    output = b'ordinary fixture output from one test\n'
    count = size - len(prefix) - len(suffix)
    lines = output * (count // len(output) + 1)
    return prefix + lines[:count] + suffix


class XmlLimitsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = contracts.CandidateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.compose()

    def candidate_run(self, raw, test_exit):
        source = Path(self.fixture.root) / "input-junit.xml"
        source.write_bytes(raw)
        env = os.environ | {
            "GIT_COMMIT": self.fixture.evidence["commit"],
            "JOB_NAME": self.fixture.evidence["job"],
            "BUILD_NUMBER": str(self.fixture.evidence["build"]),
        }
        emit_report = (
            "from pathlib import Path; import shutil,sys;"
            "p=Path('reports/junit/go-tests.xml'); p.parent.mkdir(parents=True, exist_ok=True);"
            "shutil.copyfile(sys.argv[1],p); print('offline test output'); sys.exit(int(sys.argv[2]))"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "release-candidate.py"), "--stage", "Test",
             "run", "--", sys.executable, "-I", "-B", "-c", emit_report, str(source), str(test_exit)],
            cwd=self.fixture.root, env=env, capture_output=True, text=True, timeout=15,
        )
        return result, Path(self.fixture.root) / ".pipeline/candidate-stages/test.json"

    def test_candidate_keeps_assertion_failure_at_size_limit(self):
        raw = ordinary_failure(limits.JUNIT_BYTES)
        run, record_path = self.candidate_run(raw, 1)
        self.assertEqual(run.returncode, 10, run.stderr)
        record = json.loads(record_path.read_text())
        self.assertEqual((record["outcome"], record["finding_count"]), ("WAIVER_REQUIRED", 1))
        self.assertEqual(record["reports"][1]["sha256"], hashlib.sha256(raw).hexdigest())

    def test_candidate_rejects_oversize_before_writing_stage_record(self):
        run, record_path = self.candidate_run(ordinary_failure(limits.JUNIT_BYTES + 1), 1)
        self.assertEqual(run.returncode, 2)
        self.assertFalse(record_path.exists())

    def test_gate_checks_bounded_large_failure_and_preserves_approval(self):
        self.fixture.failed_test()
        record = self.fixture.records["Test"]
        raw = ordinary_failure(1_950_000)
        record["reports"][1] = self.fixture.raw("junit.xml", raw)
        self.fixture.write_checks()
        review = contracts.control.review(
            self.fixture.evidence, self.fixture.policy, self.fixture.root, self.fixture.now)
        self.assertEqual(review["decision"], "NEEDS_APPROVAL")
        approval = self.fixture.approve()
        self.assertEqual(self.fixture.evaluate(approval=approval, approval_key=self.fixture.key)["decision"],
                         "APPROVED_EXCEPTION")
        record["reports"][1] = self.fixture.raw("junit.xml", ordinary_failure(limits.JUNIT_BYTES + 1))
        self.fixture.write_checks()
        with self.assertRaisesRegex(gate.InvalidEvidence, "input limit"):
            self.fixture.evaluate(approval=approval, approval_key=self.fixture.key)

    def test_guard_preserves_text_and_encoded_bytes(self):
        text = '<?xml version="1.0" encoding="iso-8859-1"?><testsuite><testcase name="café"/></testsuite>'
        self.assertEqual(candidate.junit_failures(text), 0)
        self.assertEqual(candidate.junit_failures(text.encode("iso-8859-1")), 0)
        with self.assertRaises(gate.InvalidEvidence):
            candidate.junit_failures(b"<testsuite><testcase>")

    def test_guard_translates_worker_failures(self):
        raw = b'<testsuite><testcase name="ordinary"/></testsuite>'
        errors = [
            (subprocess.TimeoutExpired([], limits.WALL_SECONDS), "wall-clock"),
            (OSError("fixture"), "could not start"),
            (subprocess.CompletedProcess([], -9, b""), "resource limit"),
            (subprocess.CompletedProcess([], 0, b"true"), "invalid result"),
            (subprocess.CompletedProcess([], 0, b"not-json"), "invalid result"),
        ]
        for value, message in errors:
            args = {"side_effect": value} if isinstance(value, Exception) else {"return_value": value}
            with self.subTest(message=message), patch.object(limits, "run_parser", **args) as run:
                with self.assertRaisesRegex(gate.InvalidEvidence, message):
                    candidate.junit_failures(raw)
                self.assertEqual(run.call_args.kwargs["timeout"], limits.WALL_SECONDS)
                self.assertEqual(set(run.call_args.kwargs["env"]), {"PATH", "LC_ALL"})

    def test_xml_http_read_is_bounded_without_content_length(self):
        with io.BytesIO(b"<config/>" + b"\n" * limits.BRANCH_XML_BYTES) as response:
            with patch.dict(os.environ, {"JENKINS_API_USER": "fixture", "JENKINS_API_TOKEN": "fixture"}), \
                    patch.object(adapter.urllib.request, "build_opener") as opener, \
                    patch.object(response, "read", wraps=response.read) as read:
                opener.return_value.open.return_value = response
                with self.assertRaisesRegex(gate.InvalidEvidence, "input limit"):
                    adapter.jenkins_get("http://offline.invalid", "/config.xml",
                                        max_xml_bytes=limits.BRANCH_XML_BYTES)
                read.assert_called_once_with(limits.BRANCH_XML_BYTES + 1)


if __name__ == "__main__":
    unittest.main()
