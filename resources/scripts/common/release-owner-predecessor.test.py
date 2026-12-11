#!/usr/bin/env python3
"""Fixture coverage for an exact protected Owner predecessor and live-proof gate."""
import datetime as dt
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

HERE = Path(__file__).parent


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    item = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(item)
    return item


P = module("predecessor", "release-owner-predecessor.py")
T = module("binding_fixtures", "release-app-binding.test.py")


class PredecessorTests(unittest.TestCase):
    def setUp(self):
        self.fixture = T.BindingTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.config = self.fixture.prod / "owner.json"
        install = self.fixture.installation
        self.expected = {
            **{key: install["identity"][key] for key in ("source_commit", "version")},
            "owner_config_sha256": install["owner_config_sha256"],
            "launch_agent_sha256": install["login_agent_sha256"],
            "installation_sha256": P.sha((self.fixture.prod / "installation.json").read_bytes()),
            "binary_sha256": P.sha(Path(self.fixture.config["executable"]).read_bytes()),
        }

    def test_capture_round_trip_and_durable_member_tampering(self):
        signed_ref = P.capture(self.root, self.expected)
        frozen = P.load(self.root, signed_ref)
        self.assertEqual(frozen.config, self.fixture.config)
        self.assertEqual(frozen.consumers, self.fixture.consumers)
        snapshot = self.fixture.prod / (P.PREFIX + signed_ref["snapshot_id"])
        with self.assertRaises(FileExistsError):
            P.capture(self.root, self.expected)
        T.store(snapshot / "owner.plist", b"changed")
        with self.assertRaisesRegex(ValueError, "predecessor_snapshot_member_changed"):
            P.load(self.root, signed_ref)

    def test_bad_baseline_and_mutated_binary_rejected(self):
        with self.assertRaisesRegex(ValueError, "predecessor_capture_baseline_changed"):
            P.capture(self.root, dict(self.expected, installation_sha256="0" * 64))
        signed_ref = P.capture(self.root, self.expected)
        T.store(Path(self.fixture.config["executable"]), b"changed", 0o700)
        with self.assertRaisesRegex(ValueError, "predecessor_binary_changed"):
            P.load(self.root, signed_ref)

    def test_old_regulatory_owner_requires_fresh_nexus_proof_before_app(self):
        self.fixture.installation["omlx_enforcement"] = True
        path = self.fixture.prod / "installation.json"
        T.store(path, self.fixture.installation)
        self.expected["installation_sha256"] = P.sha(path.read_bytes())
        previous = P.load(self.root, P.capture(self.root, self.expected))
        checked = P.sha(self.config.read_bytes())
        proof = {"environment": "prod", "service": "omlx", "mode": "enforce", "phase": "preflight",
                 "status": "verified", "source": "nexus", "owner_config_sha256": checked,
                 "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)).isoformat(),
                 "approval_sequence": 3, "revocation_sequence": 4}

        def command(argv, **_):
            self.assertEqual(argv[:3], [str(previous.executable), "--config", str(self.config)])
            result = b"configuration_valid\n" if argv[-1] == "--check-config" else json.dumps(proof).encode()
            return SimpleNamespace(returncode=0, stdout=result)

        self.assertEqual(P.verify_live(previous, self.config, command=command)["revocation_sequence"], 4)
        proof["source"] = "cache"
        with self.assertRaisesRegex(ValueError, "predecessor_legacy_approval_not_current_online"):
            P.verify_live(previous, self.config, command=command)

    def test_already_rebound_owner_cannot_change_registered_source(self):
        previous = P.load(self.root, P.capture(self.root, self.expected))
        self.fixture.installation["identity"]["source_commit"] = "c" * 40
        T.store(self.fixture.prod / "installation.json", self.fixture.installation)
        with self.assertRaisesRegex(ValueError, "rebound_predecessor_config_not_registered"):
            P.verify_live(previous, self.config)


if __name__ == "__main__":
    unittest.main()
