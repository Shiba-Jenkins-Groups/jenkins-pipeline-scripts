"""Offline regression for the controlled Compose candidate's JUnit guard."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from xml_limits import JUNIT_BYTES


CANDIDATE = Path(__file__).resolve().with_name("release-candidate.py")
REPORT = Path("reports/junit/go-tests.xml")
RECORD = Path(".pipeline/candidate-stages/test.json")


class CandidateXMLTest(unittest.TestCase):
    def run_candidate(self, report, mode):
        with TemporaryDirectory(prefix="jenkins-candidate-xml-") as directory:
            root = Path(directory)
            (root / REPORT).parent.mkdir(parents=True)
            (root / REPORT).write_bytes(report)
            result = subprocess.run(
                [sys.executable, "-B", str(CANDIDATE), "--stage", "Test", "run", "--",
                 sys.executable, "-B", "-c", 'print("test assertion failed"); raise SystemExit(1)'],
                cwd=root, capture_output=True, timeout=15,
                env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1", "GIT_COMMIT": "a" * 40,
                     "JOB_NAME": "shiba-go-ditch-api-project/prod", "BUILD_NUMBER": "1",
                     "RELEASE_CANDIDATE_MODE": mode},
            )
            record = json.loads((root / RECORD).read_bytes()) if (root / RECORD).exists() else None
            return result, record

    def test_exact_limit_keeps_assertion_finding_and_original_checksum(self):
        prefix = b"<testsuite><testcase><failure>test assertion failed</failure><system-out>"
        suffix = b"</system-out></testcase></testsuite>"
        report = prefix + b"x" * (JUNIT_BYTES - len(prefix) - len(suffix)) + suffix
        result, record = self.run_candidate(report, "controlled-compose-v2")
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertEqual(record["outcome"], "WAIVER_REQUIRED")
        self.assertEqual(record["finding_count"], 1)
        self.assertEqual(record["reports"][1], {
            "path": REPORT.as_posix(),
            "sha256": hashlib.sha256(report).hexdigest(),
        })

    def test_oversize_is_nonwaivable_only_for_compose_candidate(self):
        document = b"<testsuite><testcase><failure/></testcase></testsuite>"
        report = document + b" " * (JUNIT_BYTES + 1 - len(document))
        result, record = self.run_candidate(report, "controlled-compose-v2")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIsNone(record)
        result, record = self.run_candidate(report, "controlled-candidate-v1")
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertEqual(record["outcome"], "WAIVER_REQUIRED")


if __name__ == "__main__":
    unittest.main()
