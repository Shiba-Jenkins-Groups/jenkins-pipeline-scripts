"""Offline Shiba 1.1.64 deployment guard. No live Owner, locks, agents, credentials, DB or network."""
import base64
import datetime as dt
import importlib.util
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


a = module("release-omlx-admission")
promotion = module("release-promotion")
b, pre = a.b, a.pre
encode, sha = a.encode, a.sha
PUBLIC_ROOTS = tuple(sha(der[12:]) for der in (a.DELIVERY, a.ACTIVATION))
PRODUCT = "shiba-go-ditch-api-project"
COMMIT = "8"*40
ISSUER = "shiba-release-automation/shiba-host-approval-sign-only/omlx-owner-1164"
REVIEW = "6"*64
CID = "a"*64


def record(value):
    return encode(value) + b"\n"


def store(path, value, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else record(value))
    path.chmod(mode)


class Admission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix=".admission-1164-", dir=HERE)
        cls.addClassCleanup(temp.cleanup)
        cls.work = Path(temp.name)
        cls.openssl = a.OPENSSL if Path(a.OPENSSL).is_file() else "/usr/bin/openssl"
        cls.public = {}
        for role in ("delivery", "activation"):
            cls.tool("genpkey", "-algorithm", "ED25519", "-out", role)
            cls.public[role] = cls.tool("pkey", "-in", role, "-pubout", "-outform", "DER")
        cls.receipt_key = os.urandom(32)

    @classmethod
    def tool(cls, *args):
        return subprocess.run([cls.openssl, *args], check=True, capture_output=True,
                              cwd=cls.work, stdin=subprocess.DEVNULL, timeout=10,
                              env={"OPENSSL_CONF": "/dev/null"}).stdout

    def envelope(self, role, payload):
        raw = payload if isinstance(payload, bytes) else encode(payload)
        store(self.work / "message", raw)
        signature = self.tool("pkeyutl", "-sign", "-rawin", "-inkey", role, "-in", "message")
        return encode(dict(payload=base64.b64encode(raw).decode(), signature=base64.b64encode(signature).decode()))

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.work)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.runtime = self.home / "app"
        self.root = self.home / "Owner"
        self.prod = self.root / "prod"
        # Redirect both the NativeIO root and pre.login_path before any native read or write.
        for stub in (patch.object(Path, "home", return_value=self.home), patch.object(b.NativeIO, "root", self.root),
                     patch.object(a, "OPENSSL", self.openssl), patch.object(a, "DELIVERY", self.public["delivery"]),
                     patch.object(a, "ACTIVATION", self.public["activation"]), patch.object(tempfile, "tempdir", str(self.home))):
            stub.start()
            self.addCleanup(stub.stop)
        self.root.mkdir(mode=0o700)
        self.prod.mkdir(mode=0o700)
        self.previous = dict(Id=CID, State={"Running": True, "Health": {"Status": "healthy"}})
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.request = self.deployment()
        self.req = self.request["payload"]
        self.digest = sha(encode(self.request))
        self.ticket = self.digest[:32]
        self.folder = self.prod / ("resident-owner-handoff-" + self.ticket)
        self.old_ref, self.prior = self.install("1.1.58", "a9bb60c67235af957185d88be2a91bb62a50d9ac")
        self.ref, self.owner = self.install(a.VERSION, COMMIT)
        self.packet = dict(schema_version=1, kind="shiba/native-owner-offline-delivery/v1", product=PRODUCT,
                           scope="artifact-delivery-only", environment="prod", source=a.SOURCE,
                           promotion=COMMIT, version=a.VERSION, prod_build=274, digest=self.req["digest"],
                           coordinator=self.req["library_revision"], evidence_sha256=self.req["evidence_sha256"],
                           archive_sha256="9"*64, owner=self.owner, prior_owner=self.prior,
                           publication=dict(coordinator_build=316, publication_sha256="1"*64, authorization_sha256="2"*64),
                           issuer=dict(job=ISSUER, build=1, coordinator_build=316, mode="normal",
                                       library_revision="c2dcec61f3255f4ab241a2432d2dce9c882215c5",
                                       review_sha256=REVIEW, request_sha256=self.digest),
                           issued_at=self.at(-80), activation_authorized=False, rollback_execution_authorized=False)
        self.seal()

    def at(self, seconds):
        return (self.now + dt.timedelta(seconds=seconds)).isoformat()

    def deployment(self):
        def sign(payload):
            return promotion.sign(payload, self.receipt_key)
        common = dict(product=PRODUCT, version=a.VERSION, library_revision="40dc906413d254d74d9172af922430cf6db6b90e")
        promo = sign(dict(common, schema_version=1, kind="promotion", status="MERGED", source_commit=a.SOURCE,
                          previous_prod_commit=a.PREVIOUS, merge_commit=COMMIT, develop_build=460,
                          develop_job=PRODUCT+"/develop"))
        digest = "sha256:"+"b"*64
        final = sign(dict(schema_version=1, kind="finalization", status="SUCCESS", product=PRODUCT,
                          version=a.VERSION, commit=COMMIT, digest=digest, evidence_sha256="e"*64))
        return sign(dict(common, schema_version=2, kind="deployment", commit=COMMIT, prod_build=274,
                         prod_job=PRODUCT+"/prod", digest=digest, promotion=promo, finalization=final,
                         evidence_sha256="e"*64, created_at=self.at(-90), expires_at=self.at(720)))

    def install(self, version, commit):
        release = self.root / "releases" / (version+"-"+commit)
        helper = "service-consumer-admission.py"
        files = {pre.NATIVE: ("inert native fixture "+version).encode(), helper: ("inert helper "+version).encode()}
        for name, raw in files.items():
            store(release / name, raw, 0o700)
        store(self.root / helper, files[helper], 0o700)
        manifest = dict(schema_version=1, version=version, source_commit=commit, source_dirty=False,
                        platform="darwin/arm64", files={k:sha(v) for k,v in files.items()})
        store(release / "manifest.json", manifest)
        app = dict(actions=["status"], platform="docker_container", revision=1,
                   docker=dict(engine_id="synthetic", targets=[{"id":CID}]))
        registry = dict(services={"app":app}, note="測試")
        directory = str(self.root / "resource-locks")
        consumers = dict(resource_lock_directory=directory,
                         consumers={b.CONSUMER:dict(resource_keys=b.resource_keys(app))})
        policy = dict(app_certificate_sha256="7"*64, baseline_file=str(self.runtime /
                      "data/operations/service-control/prod/compliance/approved-omlx.json"))
        config = dict(environment="prod", enabled=True, services={k:app if k=="app" else {} for k in b.SERVICES},
                      executable=str(release/pre.NATIVE), driver_directory=str(release),
                      journal_file=str(self.prod/"operations.jsonl"), resource_lock_directory=directory,
                      omlx_startup_approval=policy if version==a.VERSION else {"legacy":True})
        login = self.home / "Library/LaunchAgents" / (b.LABEL+".plist")
        agent = plistlib.dumps(dict(Label=b.LABEL, RunAtLoad=True, KeepAlive=True,
                                   ProgramArguments=[config["executable"], "--config", str(self.prod/"owner.json")]))
        client = self.home / "dummy"
        identity = dict(owner_uid=os.getuid(), environment="prod", source_commit=commit, version=version,
                        artifact_digest=sha(encode(manifest)), registry_digest=sha(encode(registry)),
                        consumer_config_digest=sha(encode(consumers)))
        install = dict(state="ready", identity=identity, owner_config_sha256=sha(record(config)),
                       login_agent_path=str(login), login_agent_sha256=sha(agent), consumer_helper_sha256=sha(files[helper]),
                       credential_identity=dict(host_root=str(self.root), owner_directory=str(self.prod),
                                                client_directory=str(client), environment="prod", owner_uid=os.getuid()),
                       client_config_sha256=sha(record({})), credential_stage0_receipt_sha256=sha(record({})))
        for path, value in [(self.prod/"owner.json", config), (self.prod/"registry.json", registry),
                            (self.prod/"installation.json", install), (self.root/"consumer-admission.json", consumers),
                            (self.root/(b.LABEL+".plist"), agent), (login, agent), (client/"client.json", {}),
                            (self.prod/"credentials-stage0.json", {})]:
            store(path, value)
        owner = dict(version=version, source_commit=commit, manifest_sha256=sha(record(manifest)),
                     binary_sha256=sha(files[pre.NATIVE]), shared_helper_sha256=sha(files[helper]))
        # Use the actual snapshot writer/reader solely on the private synthetic tree.
        ref = pre.capture(self.root, dict(version=version, source_commit=commit, binary_sha256=owner["binary_sha256"],
                          owner_config_sha256=sha(record(config)), installation_sha256=sha(record(install)),
                          launch_agent_sha256=sha(agent)))
        if version == a.VERSION:
            owner["platform"] = "darwin/arm64"
        else:
            owner["delivery_sha256"] = "5"*64
        return ref, owner

    def seal(self, *, plan_change=None, grant_change=None, review=REVIEW, ticket=None):
        self.delivery = self.envelope("delivery", self.packet)
        files = a.decode((self.prod/(pre.PREFIX+self.ref["snapshot_id"])/"snapshot.json").read_bytes())["files"]
        self.plan = dict(kind="shiba/native-owner-offline-plan/v1", delivery_sha256=sha(self.delivery),
                         target_helper=self.owner["shared_helper_sha256"], previous_helper=self.prior["shared_helper_sha256"],
                         target_files=files, predecessor_sha256=self.old_ref["snapshot_id"], request_sha256=self.digest,
                         approval_review="a"*64, compatibility="b"*64, controls={}, rollback_execution_authorized=False)
        self.plan.update(plan_change or {})
        common = dict(operation_id=ticket or self.ticket, scope="shiba-prod-owner-1.1.64", issued_at=self.at(-70),
                      expires_at=self.at(480), plan_sha256=sha(record(self.plan)))
        self.auth = dict(common, kind="shiba/native-owner-offline-activation-request/v1",
                         authorized_by="fixture", request_sha256=self.digest, review_sha256=review,
                         authorization_source_sha256="8"*64)
        self.grant = dict(common, kind="shiba/native-owner-offline-activation/v1",
                          authorization_sha256=sha(encode(self.auth)), rollback_execution_authorized=False)
        self.grant.update(grant_change or {})
        self.activation = self.envelope("activation", self.grant)
        self.done = dict(kind="shiba/native-owner-offline-preservation/v1", operation_id=common["operation_id"],
                         recorded_at=self.at(-55), plan_sha256=common["plan_sha256"], request_sha256=self.digest,
                         owner=self.ref, previous_app=a.PREVIOUS, old_owner_start_allowed=False,
                         rollback_execution_authorized=False)
        for name, value in [("admission", self.done), ("delivery", self.delivery), ("activation", self.activation),
                            ("plan", self.plan), ("activation-request", self.auth), ("predecessor", self.old_ref),
                            ("offline-fallback", self.ref)]:
            store(self.folder / (name+".json"), value)

    def admit(self):
        return a.admit(self.request, self.runtime, self.previous)

    def check(self, **changes):
        args = dict(request=self.req, request_hash=self.digest, delivery=self.delivery, activation=self.activation,
                    plan_raw=record(self.plan), auth=self.auth, completed=self.done, now=self.now)
        return a.bindings(**{**args, **changes})

    def test_read_only_admission(self):
        def capture():
            return {p: (p.read_bytes(),p.stat().st_mtime_ns) for p in self.home.rglob("*") if p.is_file()}
        before = capture()
        self.assertEqual(self.check(), (self.plan,self.packet))
        self.admit()
        self.assertEqual(capture(), before)

    def test_key_separation_and_envelope_shape(self):
        for raw in (self.envelope("activation", self.packet), self.delivery+b"\n",
                    self.envelope("delivery", record(self.packet)), b'{"payload":"x","payload":"y"}',
                    encode(dict(payload="*", signature="invalid"))):
            with self.assertRaises(ValueError):
                self.check(delivery=raw)
        with self.assertRaises(ValueError):
            self.check(activation=self.envelope("delivery", self.grant))

    def test_request_identity(self):
        for field, value in dict(kind="recovery", prod_build=273, version="1.1.63", product="other",
                                 commit="0"*40, library_revision="9"*40, evidence_sha256="0"*64,
                                 digest="sha256:"+"0"*64).items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(request=dict(self.req, **{field:value}))
        with self.assertRaises(ValueError):
            self.check(request_hash="b"*64)

    def test_wrong_delivery_even_if_resigned(self):
        original = self.packet
        for delta in [dict(environment="dev"), dict(activation_authorized=True), dict(rollback_execution_authorized=True),
                      dict(source=a.PREVIOUS), dict(scope="owner"), dict(issued_at=self.at(-100))] + [
                      dict(issuer=dict(original["issuer"], **change)) for change in
                      (dict(job="foreign"),dict(build=2),dict(coordinator_build=315),dict(mode="resume"))]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                self.packet = dict(original, **delta)
                self.seal()
                self.check()

    def test_production_public_pins_are_distinct_and_unchanged(self):
        self.assertEqual(PUBLIC_ROOTS, (
            "8bc49ad1a0e6e66f10d91e3065400125b30a189f2eb6274056c559a2c99e0643",
            "5dbeebd5c220ebd8a9afe6892b96c173973f1c36152a8aa11c8cabab48625cf5"))
        self.assertNotEqual(self.public["activation"], self.public["delivery"])

    def test_issuer_exact_types_and_nonzero_proof(self):
        original = self.packet["issuer"]
        for field, values in (("build", [True, 1.0, "1"]), ("coordinator_build", [316.0, "316"]),
                              ("library_revision", ["0"*40, "1"*39, "F"*40, "f"*64]),
                              ("review_sha256", ["0"*64, "d"*63, "Z"*64, "d"*40])):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.packet["issuer"] = dict(original, **{field:value})
                    # Match both review copies and sign both messages again, isolating the guard itself.
                    self.seal(review=self.packet["issuer"]["review_sha256"])
                    with self.assertRaisesRegex(ValueError, "different native delivery"):
                        self.check()

    def test_consistent_but_unrelated_ticket(self):
        self.seal(ticket=("0" if self.ticket[0] != "0" else "1") + self.ticket[1:])
        with self.assertRaisesRegex(ValueError, "different native activation"):
            self.check()

    def test_missing_or_symlinked_receipt(self):
        entry = self.folder / "activation.json"
        entry.rename(self.folder / "other")
        with self.assertRaises(FileNotFoundError):
            self.admit()
        entry.symlink_to("other")
        with self.assertRaises(ValueError):
            self.admit()

    def test_plan_and_activation_bound_to_each_other(self):
        with self.assertRaises(ValueError):
            self.check(plan_raw=encode(self.plan))
        for change in [dict(rollback_execution_authorized=True),dict(delivery_sha256="d"*64),dict(target_helper="1"*64)]:
            self.seal(plan_change=change)
            with self.assertRaises(ValueError):
                self.check()
        for change in [dict(rollback_execution_authorized=True),dict(scope="prod"),dict(operation_id="e"*32),
                       dict(authorization_sha256="b"*64)]:
            self.seal(grant_change=change)
            with self.assertRaises(ValueError):
                self.check()

    def test_auth_and_completion_tamper(self):
        with self.assertRaises(ValueError):
            self.check(auth=dict(self.auth, authorized_by="someone-else"))
        for field,value in dict(operation_id="a"*32,old_owner_start_allowed=True,previous_app=COMMIT,
                                recorded_at=self.at(5),plan_sha256="f"*64,rollback_execution_authorized=True).items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(completed=dict(self.done, **{field:value}))

    def test_expiry_and_reversed_clock(self):
        with self.assertRaises(ValueError):
            self.check(now=dt.datetime.fromisoformat(self.grant["expires_at"]))
        with self.assertRaises(ValueError):
            self.check(now=self.now-dt.timedelta(minutes=2))
        with self.assertRaises(ValueError):
            self.check(request=dict(self.req, expires_at=self.at(901)))

    def test_pending_or_partial(self):
        for path in [self.prod/"owner-upgrade.pending.json", self.folder/"incomplete.json"]:
            store(path,{})
            with self.assertRaisesRegex(ValueError,"native transition incomplete"):
                self.admit()
            path.unlink()

    def test_rejects_unhealthy_or_foreign_app(self):
        self.previous["State"]["Health"]["Status"] = "unhealthy"
        with self.assertRaises(ValueError):
            self.admit()
        self.previous["State"]["Health"]["Status"] = "healthy"
        self.previous["Id"] = "0"*64
        with self.assertRaises(ValueError):
            self.admit()

    def test_current_owner_and_preserved_bytes(self):
        for path in [self.prod/"owner.json", self.root/"service-consumer-admission.py",
                     self.prod/(pre.PREFIX+self.ref["snapshot_id"])/"registry.json",
                     self.prod/(pre.PREFIX+self.old_ref["snapshot_id"])/"owner.plist"]:
            previous = path.read_bytes()
            path.write_bytes(previous+b"\n")
            with self.subTest(member=path.name), self.assertRaises(ValueError):
                self.admit()
            path.write_bytes(previous)
        self.admit()

    def test_reference_and_file_permissions(self):
        store(self.folder/"offline-fallback.json", self.old_ref)
        with self.assertRaises(ValueError):
            self.admit()
        store(self.folder/"offline-fallback.json", self.ref)
        (self.folder/"activation.json").chmod(0o644)
        with self.assertRaises(ValueError):
            self.admit()

    def test_different_runtime_policy_path(self):
        with self.assertRaisesRegex(ValueError,"wrong offline policy"):
            a.admit(self.request,self.home/"other",self.previous)


if __name__ == "__main__":
    unittest.main()
