"""Differential 1.1.64/1.1.63 test only. No live Engine, Owner, Jenkins, DB or production signing key."""
import copy
import datetime as dt
import fcntl
import importlib.util
from io import BytesIO
import os
from pathlib import Path
import plistlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


A = load("release-omlx-admission.test")
RB = load("release-app-binding-rollback.test")
job = load("release-provisional-rollback-job")
pair = load("release-omlx-rollback-1164")
F, R, a, b = RB.F, RB.R, A.a, A.b
store, sha, encode = A.store, A.sha, A.encode
# A local executable substitute asserts the two distinct command contracts.
# The actual Go verifier and the previous decoder have separate scope and evidence.
STUB = b"""#!/bin/sh
set -eu
test "$#" = 3 && test "$1" = --config && test -f "$2" || exit 2
case "$3" in
--check-config) echo configuration_valid ;;
--verify-prod-omlx-enforcement) test ! -e "$2.deny" || exit 4
  echo fixture-must-never-be-retained ;;
*) exit 5 ;;
esac
"""


class Recovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(A.Admission.doClassCleanups)
        A.Admission.setUpClass()

    def setUp(self):
        f = self.fixture = F.BindingTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        ad = self.ad = A.Admission()
        ad.home, ad.root, ad.prod, ad.runtime = f.root, f.root, f.prod, f.runtime
        ad.now = dt.datetime.now(dt.timezone.utc)
        self.key = ad.receipt_key
        for obj, name, value in ((Path, "home", lambda: f.root), (b.NativeIO, "root", f.root),
                                 (a, "DELIVERY", ad.public["delivery"]), (a, "ACTIVATION", ad.public["activation"]),
                                 (a, "OPENSSL", ad.openssl), (pair, "a", a), (pair.b.NativeIO, "root", f.root),
                                 (pair, "RUNTIME", f.runtime)):
            self.enterContext(patch.object(obj, name, value))
        # Use the original loaders for every control except this exact test-key instance.
        for obj, name in ((R, "import_neighbor"), (job, "load")):
            original = getattr(obj, name)
            self.enterContext(patch.object(obj, name, lambda path, orig=original:
                              pair if path == "release-omlx-rollback-1164.py" else orig(path)))
        ad.request = ad.deployment()
        ad.req = ad.request["payload"]
        ad.digest = sha(encode(ad.request))
        ad.ticket = ad.digest[:32]
        ad.folder = f.prod / ("resident-owner-handoff-" + ad.ticket)
        ad.old_ref, ad.prior = ad.install("1.1.58", "1" * 40)
        ad.ref, ad.owner = self.install_offline()
        ad.packet = dict(kind="shiba/native-owner-offline-delivery/v1", product=A.PRODUCT, environment="prod",
                         version=a.VERSION, prod_build=274, source=a.SOURCE, promotion=A.COMMIT, digest=ad.req["digest"],
                         coordinator=ad.req["library_revision"], scope="artifact-delivery-only",
                         evidence_sha256=ad.req["evidence_sha256"], owner=ad.owner, prior_owner=ad.prior,
                         issuer=dict(job=A.ISSUER, build=1, coordinator_build=316, mode="normal",
                                     library_revision="c"*40, review_sha256=A.REVIEW, request_sha256=ad.digest),
                         issued_at=ad.at(-80), activation_authorized=False, rollback_execution_authorized=False)
        ad.seal()
        ad.previous = dict(Id=A.CID, State={"Running": True, "Health": {"Status": "healthy"}})
        history = ad.admit()
        self.assertEqual(set(history["files"]), set(pair.RECORDS))
        f.request.update(version=a.VERSION, commit=A.COMMIT, digest=ad.req["digest"],
                         image=f"localhost:9290/{A.PRODUCT}/prod/{a.VERSION}@" + ad.req["digest"])
        f.observed.update(version=a.VERSION, commit=A.COMMIT, digest=ad.req["digest"])
        tx = f.begin()
        f.io.app_health = "starting"
        candidate = {k: v for k, v in f.observed.items() if k != "heartbeat"}
        provisional = tx.activate_provisional(candidate)
        io = self.io = RB.IO(f, f.io, tx)
        tx.close()
        self.archive, self.fences = tx.backup, set(tx.owned_pending)
        self.calls, self.writer = [], candidate["container_id"]
        self.fail_heartbeat = self.wrong_writer = False
        self.previous = dict(commit=a.PREVIOUS, version="1.1.63", container_id=A.CID, image_id=tx.old_target["image_id"],
                             compose_project=job.deploy.PROJECT, digest="sha256:" + "1"*64, heartbeat=200)
        self.issue(tx, candidate, provisional, history)

    def install_offline(self):
        f = self.fixture
        release = f.root / "releases" / (a.VERSION + "-" + A.COMMIT)
        helper = "service-consumer-admission.py"
        for path in (release / helper, f.root / helper):
            store(path, F.HELPER, 0o700)
        store(release / a.pre.NATIVE, STUB, 0o700)
        manifest = dict(schema_version=1, version=a.VERSION, source_commit=A.COMMIT, source_dirty=False,
                        platform="darwin/arm64", files={a.pre.NATIVE: sha(STUB), helper: sha(F.HELPER)})
        store(release / "manifest.json", manifest)
        settings = dict(app_certificate_sha256="A"*43, baseline_file=str(f.runtime /
                        "data/operations/service-control/prod/compliance/approved-omlx.json"))
        f.config.update(executable=str(release/a.pre.NATIVE), driver_directory=str(release), omlx_startup_approval=settings)
        for doc in (f.config, f.registry):
            doc["services"]["app"]["docker"]["targets"][0]["labels"]["org.opencontainers.image.revision"] = a.PREVIOUS
        login = f.root / "Library/LaunchAgents" / (b.LABEL + ".plist")
        plist = plistlib.dumps(dict(Label=b.LABEL, RunAtLoad=True, KeepAlive=True,
                                    ProgramArguments=[f.config["executable"], "--config", str(f.prod/"owner.json")]))
        f.installation["identity"].update(version=a.VERSION, source_commit=A.COMMIT, artifact_digest=sha(encode(manifest)),
                                          registry_digest=sha(encode(f.registry)))
        f.installation.update(omlx_enforcement=False, owner_config_sha256=sha(A.record(f.config)),
                              credential_stage0_receipt_sha256=sha(b.read(f.prod / "credentials-stage0.json")),
                              login_agent_path=str(login), login_agent_sha256=sha(plist))
        for path, data in ((login, plist), (f.root / (b.LABEL+".plist"), plist), (f.prod/"owner.json", f.config),
                           (f.prod/"installation.json", f.installation), (f.prod/"registry.json", f.registry),
                           (f.root/"consumer-admission.json", f.consumers)):
            store(path, data)
        ref = a.pre.capture(f.root, dict(source_commit=A.COMMIT, version=a.VERSION, binary_sha256=sha(STUB),
                          owner_config_sha256=sha(A.record(f.config)), installation_sha256=sha(A.record(f.installation)),
                          launch_agent_sha256=sha(plist)))
        return ref, dict(version=a.VERSION, source_commit=A.COMMIT, binary_sha256=sha(STUB),
                         manifest_sha256=sha(A.record(manifest)), shared_helper_sha256=sha(F.HELPER))

    def issue(self, tx, candidate, provisional, history):
        f, ad, old = self.fixture, self.ad, self.previous
        def sign(value):
            return job.control.sign(value, self.key)
        previous = {k: old[k] for k in ("commit", "digest", "version")}
        promo = sign(dict(kind="promotion", product=A.PRODUCT, version=old["version"], status="MERGED",
                          develop_job=A.PRODUCT+"/develop", source_commit="d"*40, merge_commit=a.PREVIOUS))
        final = dict(previous, kind="finalization", status="SUCCESS", product=A.PRODUCT, evidence_sha256="7"*64)
        self.previous_request = dict(final, schema_version=2, kind="deployment", created_at=ad.at(-240),
                                     expires_at=ad.at(-120), prod_job=A.PRODUCT+"/prod", prod_build=273,
                                     image=f"localhost:9290/{A.PRODUCT}/prod/1.1.63@" + old["digest"],
                                     decision={"decision": "PASS"}, promotion=promo, finalization=sign(final))
        original = sign(self.previous_request)
        common = dict(product=A.PRODUCT, schema_version=1, kind="runtime-deployment", automatic_rollback=False)
        success = sign(dict(common, **previous, status="SUCCESS", observed=old, started_at=ad.at(-210),
                            finished_at=ad.at(-180), request_sha256=job.digest(original)))
        # This synthetic success cannot satisfy the production receipt pin.
        self.assertNotEqual(pair.PREVIOUS_RECEIPT, job.digest(success))
        self.enterContext(patch.object(pair, "PREVIOUS_RECEIPT", job.digest(success)))
        backup = f.runtime / "data/backups/prod-predeploy/prod-predeploy-20261220-000000.db"
        store(backup, b"inactive synthetic non-database bytes")
        failed = sign(dict(common, commit=A.COMMIT, version=a.VERSION, digest=candidate["digest"], status="FAILED",
                           started_at=ad.at(-2), finished_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                           deployment_contract=job.deploy.OWNER_STARTUP_CONTRACT, deployment_phase="finalize",
                           previous_container_id=A.CID, previous_image_id=old["image_id"], bootstrap_candidate=candidate,
                           library_revision=ad.req["library_revision"], request_sha256=ad.digest, offline_pair_1164=history,
                           provisional_app_binding=provisional, mutation_may_have_started=True, target_engine_id=self.io.engine_id,
                           backup_directory=str(backup.parent), new_backup_and_migration_files=[str(backup)]))
        state = f.base / "claim-state"
        store(state/"promotion.lock", b"")
        self.saved = saved = job.control.State(state)
        saved.write(a.PREVIOUS, success)
        saved.write(A.COMMIT, failed)
        pins = {name: sha(b.read(tx.backup/name)) for name in R.BACKUP_FILES}
        pins["candidate-state.json"] = sha(b.read(tx.prefix(tx.new_key).with_suffix(".state.json")))
        pins["consumer-job.json"] = sha(b.read(tx.job_path))
        self.scope = dict(author="fixture", operation=str(uuid.uuid4()), build=1, library=ad.req["library_revision"])
        inputs = dict(kind=job.REVIEW_KIND, schema_version=1, operation_id=self.scope["operation"], authorized_by="fixture",
                      holder=self.io.owner(tx), owner=ad.ref, binding_evidence=pins, previous_request=original,
                      failed_receipt=failed, previous_receipt=success,
                      migration=dict(disposition="prior-image-compatible", evidence_sha256="8"*64),
                      writer=dict(status="exclusive-candidate", engine_id=self.io.engine_id,
                                  container_id=candidate["container_id"], evidence_sha256="9"*64),
                      backup=dict(path=str(backup), sha256=sha(backup.read_bytes()), verification_evidence_sha256="f"*64))
        self.signed, self.admission = job.issue(inputs, self.key, dt.datetime.now(dt.timezone.utc),
                         review_sha=job.digest(inputs), runtime=f.runtime, state=state, engine=self.io.engine_id,
                         native_root=f.root, **self.scope)
        self.grant = job.control.verify(self.signed, self.key)
        self.qualified = job.control.verify(self.admission, self.key)["qualification"]
        self.candidate = self.qualified["candidate"]

    assert_lease = RB.RollbackTests.assert_lease
    assert_writer = RB.RollbackTests.assert_writer
    stop_candidate = RB.RollbackTests.stop_candidate

    def start_member(self, observed, env, fds):
        raw = self.io.containers[observed["container_id"]]
        raw["NetworkSettings"]["Ports"] = copy.deepcopy(raw["HostConfig"]["PortBindings"])
        return RB.RollbackTests.start_member(self, observed, env, fds)

    def prepare_member(self, env, fds):
        planned = RB.RollbackTests.prepare_member(self, env, fds)
        raw = self.io.containers[planned["container_id"]]
        raw["Config"]["Image"] = self.previous_request["image"]
        raw["Config"]["User"] = f"{os.getuid()}:{os.getgid()}"
        raw["HostConfig"]["PublishAllPorts"] = False
        raw["State"]["Paused"] = False
        raw["NetworkSettings"]["Ports"] = {}
        raw["Config"]["Env"].append(pair.ENDPOINT)
        raw["Mounts"].append(dict(Type="bind", RW=False, Destination="/app/service-control",
                                 Source=str(self.fixture.runtime / "data/operations/service-control/prod/client")))
        prepared = pair.prepared(raw, job.deploy.environment(raw), self.previous, self.previous_request, raw["Image"])
        self.assertEqual({k: prepared[k] for k in planned}, planned)
        return prepared

    def run_pair(self):
        return R.execute(self.grant, self.qualified, self.previous_request, self.fixture.runtime, self.fixture.lifecycle,
                         stop_candidate=self.stop_candidate, assert_writer=self.assert_writer, io=self.io,
                         prepare_previous=self.prepare_member, start_previous=self.start_member)

    def run_managed_fixture(self):
        """Use the signed runner through verify-result. All external boundaries are test doubles."""
        f, d, io = self.fixture, job.deploy, self.io
        store(f.runtime/".env.prod", ("APP_IMAGE=" + self.previous_request["image"] + "\n").encode())
        output = f.base / "receipt.json"
        io.candidate["State"]["Paused"] = False
        # Let the actual execution owner acquire the same synthetic lifecycle lock.
        fcntl.flock(f.lifecycle, fcntl.LOCK_UN)
        def activity(argv):
            if argv == ["docker", "info", "--format", "{{.ID}}"]:
                return io.engine_id
            self.assertEqual(argv, ["docker", "stop", "--time", "70", self.candidate["container_id"]])
            self.stop_candidate(argv[-1])
        def observe_image(req):
            self.assertEqual(req, self.previous_request)
            return self.previous["image_id"]
        def entry(*args, **actions):
            f.lifecycle = args[4]
            return R.execute(*args, io=io, **actions)
        def command(request, source, env, fds, timeout):
            self.assertEqual(env["SHIBA_ROLLBACK_SOURCE_COMMIT"], A.COMMIT)
            self.assertEqual(env["SHIBA_EXPECTED_COMMIT"], a.PREVIOUS)
            self.assertEqual(env["SHIBA_EXPECTED_VERSION"], "1.1.63")
            self.assertEqual(request, self.previous_request)
            self.assertTrue(0 < timeout <= 900)
            if env["SHIBA_DEPLOY_PHASE"] == "rollback-create":
                self.assertEqual(env["SHIBA_DEPLOY_EXPECTED_CONTAINER"], self.candidate["container_id"])
                self.prepared = self.prepare_member(env, fds)
                del io.containers[self.candidate["container_id"]]
            else:
                self.assertEqual(env["SHIBA_DEPLOY_PHASE"], "rollback-start")
                self.assertEqual(env["SHIBA_DEPLOY_EXPECTED_CONTAINER"], self.prepared["container_id"])
                self.start_member(self.prepared, env, fds)
        def heartbeat(url, timeout):
            self.assertEqual((url, timeout), ("http://127.0.0.1:8090/api/heartbeat", 5))
            response = BytesIO(b"fixture")
            response.status = 200
            return response
        def git(path, *args):
            return {("remote", "get-url", "origin"): job.control.REMOTE, ("rev-parse", "HEAD"): A.COMMIT,
                    ("status", "--porcelain"): ""}[args]
        for obj, name, value in ((d, "run", activity), (d, "containers", lambda: list(io.containers.values())),
             (d, "no_host_writer", lambda runtime: self.assertEqual(runtime, f.runtime)),
             (d, "image_identity", observe_image), (d, "deploy_command", command),
             (d, "app_binding_class", lambda: SimpleNamespace(rollback_provisional=entry)),
             (d, "uses_owner_startup_contract", lambda src, commit: src == f.base and commit == A.COMMIT),
             (d.urllib.request, "urlopen", heartbeat), (job.control, "git", git)):
            self.enterContext(patch.object(obj, name, value))
        signed = d.execute_provisional_rollback(self.signed, self.key, f.base, f.runtime, self.saved,
                              io.engine_id, self.scope["library"], dt.datetime.now(dt.timezone.utc), output)
        self.assertEqual(encode(signed), output.read_bytes())
        job.verify_result(self.admission, signed, self.key, **self.scope)
        return job.control.verify(signed, self.key)

    def test_signed_fixture_reaches_only_the_bound_old_app(self):
        f = self.fixture
        receipt = self.run_managed_fixture()
        result = receipt["app_binding"]
        self.assertEqual(self.calls, ["stop", "prepare", "start"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["restored_container_id"], "c"*64)
        self.assertEqual(b.document(self.archive / "rollback/completed.json"), result)
        self.assertFalse(list(f.locks.glob("*.pending")))
        self.assertNotIn(b"fixture-must-never-be-retained", encode(result))
        self.assertTrue((f.prod / (a.pre.PREFIX+self.ad.old_ref["snapshot_id"]) / "snapshot.json").is_file())
        self.assertEqual(receipt["observed"]["container_id"], self.writer)
        result["prior_owner_verification"] = dict(configuration_valid=True, owner_config_sha256="1"*64)
        with self.assertRaisesRegex(ValueError, "offline_pair_missing_or_wrong_proof"):
            job.verify_result(self.admission, job.control.sign(receipt, self.key), self.key, **self.scope)

    def blocked(self, code, expected_calls=()):
        with self.assertRaises(R.B.BindingError) as refusal:
            self.run_pair()
        self.assertEqual(self.calls, list(expected_calls))
        self.assertEqual(refusal.exception.receipt["code"], code)
        self.assertEqual(refusal.exception.receipt["status"], "pending-preserved" if expected_calls else "blocked")
        self.assertTrue(all(marker.exists() for marker in self.fences))
        if not expected_calls:
            self.assertEqual(self.io.pauses, 0)
            self.assertFalse((self.archive/"rollback").exists())

    def test_missing_or_different_handoff_stops_before_pause(self):
        # Only the temporary archive changes. The original signed failure stays fixed.
        for name in pair.RECORDS:
            with self.subTest(name=name):
                path = self.ad.folder / (name + ".json")
                raw = path.read_bytes()
                path.write_bytes(raw + b" ")
                try:
                    self.blocked("offline_pair_archive_changed")
                finally:
                    path.write_bytes(raw)
        (self.ad.folder / "activation.json").unlink()
        self.blocked("FileNotFoundError")

    def test_invalid_pair_and_stale_authority_rejected(self):
        f = self.fixture
        prior = a.pre.load(f.root, self.ad.ref)
        def review(grant, qualified):
            pair.review(grant, qualified, f.runtime, f.root, prior)
        for changes in (dict(library_revision="d"*40), dict(owner=self.ad.old_ref),
                        dict(expires_at=self.ad.at(-5)), dict(source_commit="d"*40)):
            with self.subTest(changed=tuple(changes)), self.assertRaises(ValueError):
                review(dict(self.grant, **changes), self.qualified)
        for changes in (dict(previous=dict(self.previous, version="1.1.62")),
                        dict(candidate=dict(self.qualified["candidate"], version="1.1.65")),
                        dict(reviewed_migration={"disposition":"not-compatible"}), dict(transaction_id="9"*32)):
            with self.subTest(changed=tuple(changes)), self.assertRaises(ValueError):
                review(self.grant, dict(self.qualified, **changes))
        with patch.object(pair, "PREVIOUS_RECEIPT", "0"*64), self.assertRaises(ValueError):
            review(self.grant, self.qualified)
        with patch.object(a, "ACTIVATION", self.ad.public["delivery"]), self.assertRaises(ValueError):
            review(self.grant, self.qualified)
        with patch.object(a, "DELIVERY", self.ad.public["activation"]), self.assertRaises(ValueError):
            review(self.grant, self.qualified)
        with self.assertRaisesRegex(ValueError, "predecessor_live_policy_requires_separate_restore"):
            # The unmodified legacy entry must still refuse a nonempty offline policy.
            a.pre.verify_live(prior, f.prod/(a.pre.PREFIX+self.ad.ref["snapshot_id"])/"owner.json")

    def test_preflight_local_failure_blocks_before_pause(self):
        (self.fixture.prod/"owner.json.deny").touch()
        self.blocked("offline_pair_local_check_failed")

    def test_local_failure_after_rebind_preserves_fences_and_never_starts(self):
        original = self.prepare_member
        def denied(*args):
            result = original(*args)
            (self.fixture.prod/"owner.json.deny").touch()
            return result
        self.prepare_member = denied
        self.blocked("offline_pair_local_check_failed", ("stop", "prepare"))
        self.assertTrue((self.fixture.prod/"owner-upgrade.pending.json").is_file())
        self.assertTrue(self.io.paused)

    def test_created_and_running_container_boundaries(self):
        checked = []
        def malformed(*args):
            result = original(*args)
            raw = self.io.containers[result["container_id"]]
            self.t = self.fixture
            for change in (lambda d: d["State"].update(Status="running"),
                           lambda d: d["HostConfig"].update(PublishAllPorts=True),
                           lambda d: d["NetworkSettings"].update(Ports={"8090/tcp": []}),
                           lambda d: d["HostConfig"]["PortBindings"]["8090/tcp"][0].update(HostIp="0.0.0.0")):
                copy_raw = copy.deepcopy(raw)
                change(copy_raw)
                with self.assertRaises(ValueError):
                    pair.prepared(copy_raw, job.deploy.environment(copy_raw), self.previous,
                                  self.previous_request, copy_raw["Image"])
            for change in (lambda d: d["Config"]["Env"].pop(), lambda d: d["Config"]["Env"].append(pair.ENDPOINT),
                           lambda d: d["Config"]["Env"].__setitem__(-1, pair.ENDPOINT+"/wrong"),
                           lambda d: d["Config"].update(User="0:0"), lambda d: d["Config"].update(Image="other"),
                           lambda d: d["Mounts"][-1].update(RW=True), lambda d: d["Mounts"][-1].update(Source="/tmp"),
                           lambda d: d["Mounts"].append(dict(Destination="/app/service-control/client.json")),
                           lambda d: d["Mounts"].append(dict(Destination="/app"))):
                copy_raw = copy.deepcopy(raw)
                change(copy_raw)
                with self.assertRaises(ValueError):
                    pair.container(self, copy_raw, created=True)
            copy_raw = copy.deepcopy(raw)
            copy_raw["State"].update(Status="running", Running=True)
            with self.assertRaisesRegex(ValueError, "wrong_running_port"):
                pair.container(self, copy_raw, created=False)
            raw["Config"]["Env"].pop()
            checked.append(result["container_id"])
            return result
        original = self.prepare_member
        self.prepare_member = malformed
        self.blocked("offline_pair_wrong_container", ("stop", "prepare"))
        self.assertEqual(checked, ["c"*64])
        self.assertIsNone(self.writer)
        self.assertTrue(self.io.paused)


if __name__ == "__main__":
    unittest.main()
