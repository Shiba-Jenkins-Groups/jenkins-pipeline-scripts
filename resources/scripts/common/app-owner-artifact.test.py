#!/usr/bin/env python3
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("app-owner-artifact.py")
SPEC = importlib.util.spec_from_file_location("owner_artifact", SCRIPT)
OWNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OWNER)


class AppOwnerArtifactTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="shiba-owner-artifact-test.")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.files = {name: b"#!/bin/sh\n" for name in OWNER.FILES}
        self.files["owner-darwin-arm64"] = OWNER.MACH_ARM64 + b"fake test executable"
        self.candidate = self.root / "candidate"
        self.candidate.mkdir()
        self.manifest = {"schema_version": 1, "source_commit": "a" * 40, "source_dirty": False,
                         "version": OWNER.TARGET_VERSION, "platform": "darwin/arm64",
                         "files": {name: hashlib.sha256(data).hexdigest() for name, data in self.files.items()}}
        for name, data in self.files.items():
            (self.candidate / name).write_bytes(data)
        self.manifest_write()
        self.credential = self.root / "fake-credential"
        self.credential.write_bytes(b"fake shared Jenkins receipt key for contract test only")
        self.artifact = self.root / "signed"
        self.destination = self.root / "verified"
        self.args = dict(source="a" * 40, library="b" * 40, target_digest="c" * 64,
                         target_owner_build=125, build_number=17)

    def manifest_write(self):
        (self.candidate / "manifest.json").write_bytes(OWNER.canonical(self.manifest))

    def seal(self):
        OWNER.seal(argparse.Namespace(**self.args, candidate=self.candidate, receipt_key=self.credential,
                                      requested_by="fixture-admin", output=self.artifact))

    def verify(self, **overrides):
        public = self.artifact / "owner-artifact-key.der"
        defaults = dict(self.args, artifact=self.artifact, output=self.destination, public_key=public,
                        public_key_sha256=OWNER.sha(public.read_bytes()))
        OWNER.verify(argparse.Namespace(**(defaults | overrides)))

    def test_round_trip_checks_existing_installable_files(self):
        self.seal()
        self.verify()
        self.assertEqual({name: (self.destination / name).read_bytes() for name in self.files}, self.files)
        self.assertEqual((self.destination / "owner-darwin-arm64").stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.destination / "manifest.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.artifact.glob("seed.der")), [])
        receipt = json.loads((self.artifact / "owner-artifact.json").read_bytes())
        self.assertFalse(receipt["app_deployment_authorized"])
        self.assertFalse(receipt["runtime_mutated"])

    def test_wrong_build_target_source_or_key_pin_rejected(self):
        self.seal()
        for override in ({"build_number": 99}, {"source": "b" * 40}, {"target_digest": "d" * 64},
                         {"target_owner_build": 99}, {"public_key_sha256": "9" * 64}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.verify(**override)
        self.assertFalse(self.destination.exists())

    def test_modified_bundle_and_receipt_rejected(self):
        self.seal()
        bundle = self.artifact / "owner-bundle.tgz"
        bundle.write_bytes(bundle.read_bytes() + b"tampered")
        with self.assertRaisesRegex(ValueError, "bundle checksum"):
            self.verify()
        receipt = self.artifact / "owner-artifact.json"
        receipt.write_bytes(receipt.read_bytes().replace(b"fixture-admin", b"forged-admin"))
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()
        self.assertFalse(self.destination.exists())

    def test_tampered_candidate_or_dirty_source_rejected(self):
        (self.candidate / "app.sh").write_bytes(b"#!/bin/sh\n# changed")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.seal()
        self.artifact.rmdir()
        (self.candidate / "app.sh").write_bytes(self.files["app.sh"])
        self.manifest["source_dirty"] = True
        self.manifest_write()
        with self.assertRaisesRegex(ValueError, "manifest identity"):
            self.seal()
        self.assertFalse((self.artifact / "owner-artifact.sig").exists())

    def test_archive_rejects_traversal_symlinks_and_duplicate_names(self):
        for name, kind, links in (("../outside", tarfile.REGTYPE, 1), ("app.sh", tarfile.SYMTYPE, 1),
                                  ("app.sh", tarfile.REGTYPE, 2)):
            with self.subTest(name=name, links=links):
                payload = io.BytesIO()
                with tarfile.open(fileobj=payload, mode="w:gz") as bundle:
                    for _ in range(links):
                        member = tarfile.TarInfo(name)
                        member.type = kind
                        member.size = 1 if kind == tarfile.REGTYPE else 0
                        bundle.addfile(member, io.BytesIO(b"x"))
                with self.assertRaisesRegex(ValueError, "invalid member"):
                    OWNER.checked_bundle(payload.getvalue(), self.args["source"])


if __name__ == "__main__":
    unittest.main()
