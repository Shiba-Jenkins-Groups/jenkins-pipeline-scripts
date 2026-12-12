#!/usr/bin/env python3
"""Disposable verification of independent product and native delivery keys."""

import base64
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "delivery", Path(__file__).with_name("release-host-approval-delivery.py")
)
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def tar(path, files, mode):
    with tarfile.open(path, mode) as archive:
        for name, raw in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(raw)
            entry.mode = 0o700
            archive.addfile(entry, io.BytesIO(raw))


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="signed-delivery-fixture-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        options = {name: self.root / name for name in (
            "review", "app_archive", "owner_archive", "app_source_archive", "library_archive", "verification",
            "local_acceptance", "prior_app_receipt", "prior_owner_delivery", "prior_owner_manifest",
            "prior_owner_public", "prior_installed_baseline", "app_key_file", "output",
        )}
        self.args = SimpleNamespace(issuer_library="c" * 40, **options)
        self.old_key, prior_der = self.generate_key("prior")
        self.key, self.key_der = self.generate_key("current")
        prior_raw, current_raw = prior_der[-32:], self.key_der[-32:]
        self.args.prior_owner_public.write_bytes(prior_raw)
        self.args.owner_public_key_sha256 = digest(current_raw)
        self.app_key = b"test product HMAC secret key only" * 2
        self.args.app_key_file.write_bytes(self.app_key)
        scope = patch.object(S, "PRIOR_PUBLIC_PIN", digest(prior_raw))
        scope.start()
        self.addCleanup(scope.stop)
        env = patch.dict(os.environ, {"JOB_NAME": S.JOB, "BUILD_NUMBER": "8",
                                      "HOST_APPROVAL_SIGNING_KEY": self.key.read_text()})
        env.start()
        self.addCleanup(env.stop)
        self.args.app_source_archive.write_bytes(b"fixed app source bytes")
        self.args.library_archive.write_bytes(b"fixed library source bytes")
        self.args.local_acceptance.write_bytes(b'{"environment":"local","fixture":true}')
        self.write_prior()
        self.write_review()
        self.write_candidate()

    def generate_key(self, name):
        key = self.root / (name + ".pem")
        key.write_bytes(S.openssl("genpkey", "-algorithm", "Ed25519"))
        key.chmod(0o600)
        return key, S.openssl("pkey", "-in", key, "-pubout", "-outform", "DER")

    @staticmethod
    def manifest(commit, version, suffix):
        files = {name: b"#!/bin/sh\n" + name.encode() for name in S.OWNER_FILES - {S.OWNER_BINARY}}
        files[S.OWNER_BINARY] = struct.pack("<IIII", 0xFEEDFACF, 0x0100000C, 0, 2) + suffix
        manifest = S.canonical({
            "schema_version": 1, "source_commit": commit, "version": version, "source_dirty": False,
            "platform": "darwin/arm64", "files": {name: digest(raw) for name, raw in files.items()},
        })
        return {**files, "manifest.json": manifest}

    def write_prior(self):
        app_image = "sha256:" + "a" * 64
        app_library = "4" * 40
        owner_config = "5" * 64
        payload = {
            "schema_version": 1, "kind": "runtime-deployment", "status": "SUCCESS", "product": S.PRODUCT,
            "commit": S.PRIOR_APP_SOURCE, "version": S.APP_VERSION, "digest": app_image,
            "library_revision": app_library,
            "observed": {"commit": S.PRIOR_APP_SOURCE, "version": S.APP_VERSION, "digest": app_image,
                         "image_id": "sha256:" + "b" * 64, "container_id": "f" * 64,
                         "compose_project": "shiba-goditch-prod", "heartbeat": 200},
        }
        self.args.prior_app_receipt.write_bytes(S.canonical(S.product.sign(payload, self.app_key)))
        manifest = self.manifest(S.PRIOR_OWNER_SOURCE, S.PRIOR_OWNER_VERSION, b"prior")["manifest.json"]
        self.args.prior_owner_manifest.write_bytes(manifest)
        raw = S.canonical({
            "kind": "shiba/prod-omlx-enforcement-delivery/v1", "environment": "prod", "mode": "enforce",
            "build": {"job": "shiba-prod-observation/omlx-enforcement", "number": 1,
                      "source_commit": S.PRIOR_OWNER_SOURCE},
            "owner_version": S.PRIOR_OWNER_VERSION, "artifact_manifest_sha256": digest(manifest),
            "target_owner_config_sha256": owner_config,
        })
        message = self.root / "unsigned"
        message.write_bytes(raw)
        signature = S.openssl("pkeyutl", "-sign", "-rawin", "-inkey", self.old_key, "-in", message)
        self.args.prior_owner_delivery.write_bytes(S.canonical({
            "payload": base64.b64encode(raw).decode(), "signature": base64.b64encode(signature).decode(),
        }))
        self.args.prior_installed_baseline.write_bytes(S.canonical({
            "at": "2026-12-12T05:00:00+08:00",
            "app": {"version": S.APP_VERSION, "source": S.PRIOR_APP_SOURCE, "running_healthy": True,
                    "immutable_ref": f"localhost:9290/{S.PRODUCT}/prod/{S.APP_VERSION}@{app_image}",
                    "image_id": payload["observed"]["image_id"],
                    "installed_container_id": payload["observed"]["container_id"],
                    "deployment_receipt_sha256": S.file_hash(self.args.prior_app_receipt),
                    "published_library": app_library},
            "owner": {"source": S.PRIOR_OWNER_SOURCE, "version": S.PRIOR_OWNER_VERSION,
                      "binary_sha256": json.loads(manifest)["files"][S.OWNER_BINARY],
                      "config_sha256": owner_config, "installation_sha256": "6" * 64,
                      "launch_agent_sha256": "7" * 64, "native_launch_agent_plist_sha256": "8" * 64},
        }))

    def write_review(self):
        fields = ("app_source_archive", "library_archive", "prior_app_receipt", "prior_owner_delivery",
                  "prior_owner_manifest", "prior_installed_baseline", "local_acceptance")
        review = {"schema_version": 1, "app_source": S.APP_SOURCE, "implementation_library": S.LIBRARY,
                  **{name + "_sha256": S.file_hash(getattr(self.args, name)) for name in fields}}
        raw = S.canonical(review)
        self.args.review.write_bytes(raw)
        self.args.review_sha256 = digest(raw)

    def write_candidate(self, mismatch=False):
        native = self.manifest(S.APP_SOURCE, S.APP_VERSION, b"candidate")
        tar(self.args.owner_archive, native, "w:gz")
        elf = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HH", 2, 183)
        app = elf + b"reviewed Linux App executable"
        layer = self.root / "layer.tar"
        files = {"app/app": app, **{"app/service-control-dist/" + name: raw for name, raw in native.items()}}
        if mismatch:
            files["app/app"] = elf + b"different bytes under same label"
        tar(layer, files, "w")
        oci = {"oci-layout": S.canonical({"imageLayoutVersion": "1.0.0"})}

        def blob(bytes_, media):
            hash_ = digest(bytes_)
            oci["blobs/sha256/" + hash_] = bytes_
            return {"mediaType": media, "digest": "sha256:" + hash_, "size": len(bytes_)}

        cfg = blob(S.canonical({
            "os": "linux", "architecture": "arm64",
            "config": {"User": "nonroot:nonroot", "Entrypoint": ["/app/app", "config/config.yaml"],
                       "Labels": {"app.artifact.sha256": digest(app), "app.name": S.PRODUCT, "app.version": S.APP_VERSION,
                                  "app.branch": "prod", "org.opencontainers.image.revision": S.APP_SOURCE}},
        }), S.OCI_CONFIG)
        layer_blob = blob(layer.read_bytes(), "application/vnd.oci.image.layer.v1.tar")
        manifest = blob(S.canonical({"schemaVersion": 2, "config": cfg, "layers": [layer_blob]}), S.OCI_MANIFEST)
        oci["index.json"] = S.canonical({"schemaVersion": 2, "manifests": [manifest]})
        tar(self.args.app_archive, oci, "w")
        self.args.verification.write_bytes(S.canonical({
            "schema_version": 1, "app_source": S.APP_SOURCE, "implementation_library": S.LIBRARY,
            "app_archive_sha256": S.file_hash(self.args.app_archive), "owner_archive_sha256": S.file_hash(self.args.owner_archive),
            "checks": {name: "passed" for name in S.CHECKS},
        }))

    def test_real_signatures_are_scoped_for_delivery_only(self):
        S.seal(self.args)
        self.assertEqual((self.args.output / "owner-signing-public.der").read_bytes(), self.key_der)
        names = {"app-delivery.json", "owner-delivery.json", "app-rollback-baseline.json", "owner-rollback-baseline.json"}
        self.assertEqual({file.name for file in self.args.output.iterdir()}, names | {"owner-signing-public.der"})
        scratch = self.root / "verified"
        scratch.mkdir(mode=0o700)
        signer = S.OwnerSigner(scratch, self.key.read_text(), self.args.owner_public_key_sha256,
                               self.args.prior_owner_public.read_bytes())
        for name in names:
            raw = (self.args.output / name).read_bytes()
            payload = signer.verify(raw) if name.startswith("owner") else S.product.verify(json.loads(raw), self.app_key)
            self.assertFalse(payload["activation_authorized"])
            self.assertFalse(payload["rollback_execution_authorized"])
            self.assertEqual(payload["scope"], "artifact-delivery-only")
            if "baseline" in name:
                self.assertEqual(payload["app_delivery_sha256"], S.file_hash(self.args.output / "app-delivery.json"))
                self.assertEqual(payload["owner_delivery_sha256"], S.file_hash(self.args.output / "owner-delivery.json"))
                self.assertEqual(payload["prior_installed"]["snapshot_sha256"],
                                 S.file_hash(self.args.prior_installed_baseline))

    def test_installed_baseline_must_agree_with_independently_signed_identities(self):
        path = self.args.prior_installed_baseline
        baseline = json.loads(path.read_bytes())
        baseline["app"]["installed_container_id"] = "e" * 64
        path.write_bytes(S.canonical(baseline))
        self.write_review()
        with self.assertRaisesRegex(S.InvalidDelivery, "installed App baseline does not match"):
            S.seal(self.args)
        self.assertFalse(self.args.output.exists())

    def test_mismatched_embedded_bytes_fails_even_if_package_evidence_agrees(self):
        self.write_candidate(mismatch=True)
        with self.assertRaisesRegex(S.InvalidDelivery, "OCI App file differs"):
            S.seal(self.args)
        self.assertFalse(self.args.output.exists())

    def test_wrong_signing_identity_fails(self):
        with patch.dict(os.environ, {"HOST_APPROVAL_SIGNING_KEY": self.old_key.read_text()}):
            with self.assertRaisesRegex(S.InvalidDelivery, "unexpected dedicated Owner signing key"):
                S.seal(self.args)
        with patch.dict(os.environ, {"JOB_NAME": "unexpected"}):
            with self.assertRaisesRegex(S.InvalidDelivery, "trusted dedicated Jenkins signer"):
                S.seal(self.args)
        self.assertFalse(self.args.output.exists())

    def test_prior_owner_signature_verified_separately_from_review(self):
        old = json.loads(self.args.prior_owner_delivery.read_bytes())
        old["signature"] = base64.b64encode(b"\x00" * 64).decode()
        self.args.prior_owner_delivery.write_bytes(S.canonical(old))
        self.write_review()
        with self.assertRaisesRegex(S.InvalidDelivery, "Ed25519 operation failed"):
            S.seal(self.args)
        self.assertFalse(self.args.output.exists())

    def test_local_acceptance_receipt_bytes_must_match(self):
        self.args.local_acceptance.write_bytes(b"not the reviewed acceptance evidence")
        with self.assertRaisesRegex(S.InvalidDelivery, "LOCAL acceptance evidence changed"):
            S.seal(self.args)
        self.assertFalse(self.args.output.exists())


if __name__ == "__main__":
    unittest.main()
