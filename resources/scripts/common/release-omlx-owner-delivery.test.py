"""Offline contract tests. No issuing credentials, executable code or service access."""
import datetime as dt
import importlib.util
import io
import json
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("release-omlx-owner-delivery.py"))
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
FIXTURE = b"isolated-test-input" * 2
COMMIT = "a" * 40
NOW = dt.datetime.now(dt.timezone.utc)
SHA = "b" * 64
APP = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HH", 2, 183)
NATIVE = struct.pack("<II4xI", 0xfeedfacf, 0x0100000c, 2)
SCRIPTS = {k: b"# fixture " + k.encode() for k in d.COMPANIONS}
PINS = {k: d.sha(v) for k, v in SCRIPTS.items()}


def build_tar(rows):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as tar:
        for name, data in rows:
            item = tarfile.TarInfo(name)
            item.uid = item.gid = 65532
            item.size = len(data)
            item.mode = 0o755 if name in {"app/app", d.DIST + d.archive.OWNER_BINARY} else 0o644
            tar.addfile(item, io.BytesIO(data))
    return output.getvalue()


def image(path, change=None, legacy=None):
    objects = []
    def add(raw, kind):
        objects.append(("blobs/sha256/" + d.sha(raw), raw))
        return dict(mediaType=kind, digest="sha256:" + d.sha(raw), size=len(raw))
    labels = {"app.name": d.PRODUCT, "app.branch": "prod", "app.version": d.VERSION, "app.build": "17",
              "app.artifact.sha256": d.sha(APP), "org.opencontainers.image.revision": COMMIT,
              "app.ops.service-control-owner": "1", "app.ops.paired-backup-verify": "1",
              "app.tag": "", "maintainer": "shiba-dev"}
    config = dict(Labels=labels, User="nonroot:nonroot", WorkingDir="/app", Entrypoint=["/app/app", "config/config.yaml"])
    native = dict(schema_version=1, source_commit=COMMIT, version=d.VERSION, source_dirty=False,
                  platform="darwin/arm64", files={**PINS, d.archive.OWNER_BINARY: d.sha(NATIVE)})
    rows = [("app/app", APP), (d.DIST + d.archive.OWNER_BINARY, NATIVE)]
    rows += [(d.DIST + name, raw) for name, raw in SCRIPTS.items()]
    if change:
        change(rows, config, native)
    rows.append((d.DIST + "manifest.json", d.encode(native)))
    layer = add(build_tar(rows), "application/vnd.oci.image.layer.v1.tar")
    root = dict(type="layers", diff_ids=[layer["digest"]])
    cfg = add(d.encode(dict(os="linux", architecture="arm64", config=config, rootfs=root)), d.archive.OCI_CONFIG)
    manifest = add(d.encode(dict(schemaVersion=2, mediaType=d.archive.OCI_MANIFEST,
                                 config=cfg, layers=[layer])), d.archive.OCI_MANIFEST)
    if legacy:
        compat = [dict(Config=objects[1][0], Layers=[objects[0][0]])]
        legacy(compat)
        objects.append(("manifest.json", d.encode(compat)))
    objects.extend([("oci-layout", d.encode(dict(imageLayoutVersion="1.0.0"))),
                    ("index.json", d.encode(dict(schemaVersion=2, manifests=[manifest])))])
    path.write_bytes(build_tar(objects))
    return manifest["digest"]


def fixture_handoff(path):
    raw = path.read_bytes()
    with tarfile.open(path, mode="r:") as tar:
        names = tar.getnames()
        return dict(bytes=len(raw), archive_sha256=d.sha(raw), config="sha256:" + names[1].split("/")[-1],
                    artifact_sha256=d.sha(APP), diff_ids=["sha256:" + names[0].split("/")[-1]],
                    manifest="sha256:" + names[2].split("/")[-1])


def auth(digest, promote=None, finish=None, **extra):
    def signed(value):
        return d.deploy.control.sign(value, FIXTURE)
    promo = dict(schema_version=1, kind="promotion", status="MERGED", product=d.PRODUCT, version=d.VERSION,
                 library_revision=d.COORDINATOR, source_commit=d.SOURCE, previous_prod_commit=d.PREVIOUS,
                 merge_commit=COMMIT, develop_job=d.PRODUCT + "/develop", develop_build=12)
    final = dict(schema_version=1, kind="finalization", status="SUCCESS", product=d.PRODUCT, version=d.VERSION,
                 commit=COMMIT, digest=digest, evidence_sha256=SHA, artifact_sha256=d.sha(APP),
                 manifest=dict(IMAGE_DIGEST=digest, GIT_COMMIT=COMMIT, RELEASE_TAG="v" + d.VERSION,
                               IMAGE_REF=f"localhost:9290/{d.PRODUCT}/prod/{d.VERSION}:17"))
    request = dict(schema_version=2, kind="deployment", product=d.PRODUCT, version=d.VERSION, prod_build=17,
                   promotion=signed(dict(promo, **(promote or {}))), finalization=signed(dict(final, **(finish or {}))),
                   commit=COMMIT, prod_job=d.PRODUCT + "/prod", decision=dict(decision="PASS"), digest=digest,
                   image=f"localhost:9290/{d.PRODUCT}/prod/{d.VERSION}@{digest}", library_revision=d.COORDINATOR,
                   deployment_script_revision=COMMIT, evidence_sha256=SHA, created_at=NOW.isoformat(),
                   expires_at=(NOW + dt.timedelta(minutes=12)).isoformat())
    return signed(dict(request, **extra))


class Delivery(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.oci = Path(folder.name) / "fixture.tar"
        self.digest = image(self.oci)
        self.signed = auth(self.digest)
        self.request = d.authenticate(self.signed, FIXTURE, NOW)

    def test_exact_evidence(self):
        with mock.patch.object(d, "COMPANIONS", PINS):
            owner = d.candidate(self.oci, self.request, fixture_handoff(self.oci))
        self.assertEqual(owner["binary_sha256"], d.sha(NATIVE))
        self.assertEqual(owner["shared_helper_sha256"], PINS[d.archive.SHARED_HELPER])

    def test_matching_docker_manifest(self):
        self.assertEqual(image(self.oci, legacy=lambda data: None), self.digest)
        with mock.patch.object(d, "COMPANIONS", PINS):
            d.candidate(self.oci, self.request, fixture_handoff(self.oci))

    def test_conflicting_docker_manifest(self):
        for change in (lambda data: data[0].update(Config="unexpected"),
                       lambda data: data[0].update(Layers=[]), lambda data: data.append(data[0])):
            self.assertEqual(image(self.oci, legacy=change), self.digest)
            with self.assertRaisesRegex(ValueError, "Docker metadata conflicts"):
                d.candidate(self.oci, self.request, fixture_handoff(self.oci))

    def test_signed_scope(self):
        for options in [dict(recovery={}), dict(preclaim_135={}), dict(version="1.1.63"), dict(prod_build=18),
                        dict(product="other"), dict(library_revision="0"*40), dict(promote=dict(source_commit=COMMIT)),
                        dict(promote=dict(previous_prod_commit=COMMIT)), dict(finish=dict(status="FAILED"))]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                d.authenticate(auth(self.digest, **options), FIXTURE, NOW)

    def test_reject_tamper_and_expiry(self):
        with self.assertRaises(ValueError):
            d.authenticate(self.signed, FIXTURE, NOW + dt.timedelta(hours=1))
        self.signed["payload"]["decision"] = dict(decision="APPROVED_EXCEPTION")
        with self.assertRaises(ValueError):
            d.authenticate(self.signed, FIXTURE, NOW)

    def test_unreviewed_companions(self):
        with self.assertRaises(ValueError):
            d.candidate(self.oci, self.request, fixture_handoff(self.oci))

    def test_image_substitution(self):
        image(self.oci, lambda rows, cfg, native: cfg.update(User="0"))
        with self.assertRaisesRegex(ValueError, "not the published"):
            d.candidate(self.oci, self.request, fixture_handoff(self.oci))

    def test_reject_bad_layers_even_with_matching_digest(self):
        for change in [lambda rows, cfg, native: rows.append(rows[0]),
                       lambda rows, cfg, native: rows.append((d.DIST + "unreviewed", b"!")),
                       lambda rows, cfg, native: rows.append(("app/.wh.app", b"!")),
                       lambda rows, cfg, native: native.update(source_dirty=True),
                       lambda rows, cfg, native: native["files"].update({d.archive.SHARED_HELPER: d.PRIOR["shared_helper_sha256"]}),
                       lambda rows, cfg, native: cfg.update(User="0")]:
            request = d.authenticate(auth(image(self.oci, change)), FIXTURE, NOW)
            with mock.patch.object(d, "COMPANIONS", PINS), self.assertRaises(ValueError):
                d.candidate(self.oci, request, fixture_handoff(self.oci))

    def test_foreign_key_and_old_rollback_evidence(self):
        with self.assertRaisesRegex(ValueError, "wrong delivery root"):
            d.verify(b"{}", d.archive.ED25519_DER_PREFIX + bytes(32))
        with self.assertRaisesRegex(ValueError, "incumbent delivery"):
            d.predecessor(b"{}", bytes(44))

    def test_modified_archive_or_evidence(self):
        with self.assertRaisesRegex(ValueError, "unsigned builder evidence"):
            d.handoff(b"{}", self.request)
        before = fixture_handoff(self.oci)
        with self.oci.open("ab") as f:
            f.write(b"modified")
        with self.assertRaisesRegex(ValueError, "archive changed"):
            d.candidate(self.oci, self.request, before)

    def test_signing_requires_enrollment(self):
        issuer = mock.Mock()
        issuer.admission.return_value = {}
        with self.assertRaises(ValueError):
            d.issue(issuer, self.signed, FIXTURE, self.oci, b"", b"",
                    registered_library="c"*40, registered_review=SHA)
        issuer.sign_once.assert_not_called()

    def test_normal_publication_required(self):
        promo = self.request["promotion"]["payload"]
        final = self.request["finalization"]["payload"]
        decision = dict(decision="PASS", finding_count=0, not_applicable=[])
        promo.update(decision=decision, policy_sha256=SHA, evidence_sha256=SHA, develop_image_digest=None,
                     created_at=NOW.isoformat())
        final.update(decision=decision, started_at=NOW.isoformat(), finished_at=NOW.isoformat())
        base = "http://shiba-docker-nexus-dev:8081"
        directory = f"{base}/repository/raw-artifacts/{d.PRODUCT}/prod/{d.VERSION}-17-{COMMIT[:7]}"
        binary = f"{d.PRODUCT}-prod-{d.VERSION}"
        final["manifest"]["NEXUS_ARTIFACT_URL"] = directory + "/" + binary
        for key in ("promotion", "finalization"):
            self.request[key] = d.deploy.control.sign(self.request[key]["payload"], FIXTURE)
        digest = d.sha(d.publication.delivery_archive(binary, d.sha(APP),
                       d.encode(self.request["promotion"]), d.encode(self.request["finalization"])))
        receipt = dict(schema_version=1, kind="nexus-product-delivery-evidence", status="VERIFIED",
                       disposition="published", product=d.PRODUCT, version=d.VERSION,
                       commit=COMMIT, prod_build=17, image_digest=self.digest,
                       binary_url=directory + "/" + binary, binary_sha256=d.sha(APP),
                       archive_url=f"{directory}/delivery-evidence-{digest}.tar", archive_sha256=digest)
        auth = dict(coordinator_job=f"shiba-release-automation/{d.PRODUCT}-auto-release",
                    coordinator_build="10", source_job=d.PRODUCT + "/develop", source_build=12,
                    source_commit=d.SOURCE, authorized_by="isolated")
        proof = {"release-authorization.json": d.encode(auth),
                 "nexus-delivery-evidence.json": d.encode(d.deploy.control.sign(receipt, FIXTURE))}
        self.assertEqual(d.published(self.request, FIXTURE, proof, 10)["coordinator_build"], 10)
        with self.assertRaisesRegex(ValueError, "wrong coordinator"):
            d.published(self.request, FIXTURE, proof, 11)
        with self.assertRaisesRegex(ValueError, "missing normal"):
            d.published(self.request, FIXTURE, {"release-authorization.json": d.encode(auth)}, 10)
        for changed in ({"prod_build": 18}, {"status": "FAILED"}, {"disposition": "reused"}):
            proof["nexus-delivery-evidence.json"] = d.encode(d.deploy.control.sign(dict(receipt, **changed), FIXTURE))
            with self.assertRaisesRegex(ValueError, "publication"):
                d.published(self.request, FIXTURE, proof, 10)

    def test_binding_drift_before_claim(self):
        issuer = mock.Mock()
        source = dict(job=d.ISSUER, build=1, mode="normal", coordinator_build=10, library_revision="c"*40,
                      request_sha256=d.sha(d.encode(self.signed)), review_sha256=SHA)
        issuer.admission.return_value = source

        def moved(*args):
            source["build"] = 2
            return {}

        with mock.patch.object(d, "predecessor"), mock.patch.object(d, "candidate", side_effect=moved), \
                mock.patch.object(d, "published", return_value={}), \
                mock.patch.object(d, "handoff", return_value=fixture_handoff(self.oci)):
            with self.assertRaisesRegex(ValueError, "changed release"):
                d.issue(issuer, self.signed, FIXTURE, self.oci, b"", b"",
                        registered_library="c"*40, registered_review=SHA)
        issuer.sign_once.assert_not_called()

    def test_unregistered_revision_or_empty_review(self):
        for revision, review in [("a"*40, SHA), ("c"*40, "0"*64), ("0"*40, SHA)]:
            issuer = mock.Mock()
            issuer.admission.return_value = dict(job=d.ISSUER, build=1, mode="normal", coordinator_build=10, library_revision=revision,
                                                 request_sha256=d.sha(d.encode(self.signed)), review_sha256=review)
            with self.assertRaisesRegex(ValueError, "issuer admission"):
                d.issue(issuer, self.signed, FIXTURE, self.oci, b"", b"",
                        registered_library="c"*40, registered_review=review)
            issuer.sign_once.assert_not_called()

    def test_single_claim_no_retry(self):
        issuer = mock.Mock()
        issuer.admission.return_value = dict(job=d.ISSUER, build=1, mode="normal", coordinator_build=10, library_revision="c"*40,
                                             request_sha256=d.sha(d.encode(self.signed)), review_sha256=SHA)
        issuer.sign_once.side_effect = RuntimeError("claim spent")
        with mock.patch.object(d, "COMPANIONS", PINS), mock.patch.object(d, "predecessor"), \
                mock.patch.object(d, "published", return_value={}), \
                mock.patch.object(d, "handoff", return_value=fixture_handoff(self.oci)):
            with self.assertRaisesRegex(RuntimeError, "claim spent"):
                d.issue(issuer, self.signed, FIXTURE, self.oci, b"", b"",
                        registered_library="c"*40, registered_review=SHA)
        issuer.sign_once.assert_called_once()
        payload = json.loads(issuer.sign_once.call_args.args[1])
        self.assertIs(payload["activation_authorized"], False)
        self.assertIs(payload["rollback_execution_authorized"], False)


if __name__ == "__main__":
    unittest.main()
