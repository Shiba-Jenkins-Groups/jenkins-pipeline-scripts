import copy
import datetime as dt
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid


spec = importlib.util.spec_from_file_location("rollback_job", Path(__file__).with_name("release-provisional-rollback-job.py"))
job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(job)


class RollbackJobTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="shiba-rollback-jenkins-fixture-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state_root = self.root / "state"
        self.state_root.mkdir(mode=0o700)
        (self.state_root / "promotion.lock").touch(mode=0o600)
        state = job.control.State(self.state_root)
        self.key = b"fixture-key-material" * 3
        self.now = dt.datetime.now(dt.timezone.utc)
        timestamp = lambda delta: (self.now + dt.timedelta(seconds=delta)).isoformat()
        key = {"product": job.gate.PRODUCT, "schema_version": 1, "kind": "runtime-deployment", "automatic_rollback": False}
        previous = dict(key, commit="a" * 40, digest="sha256:" + "1" * 64, version="1.1.57", status="SUCCESS",
                        started_at=timestamp(-80), finished_at=timestamp(-70))
        failed = dict(key, commit="b" * 40, digest="sha256:" + "2" * 64, version="1.1.58", status="FAILED",
                      started_at=timestamp(-60), finished_at=timestamp(-30))

        def observed(record, identity):
            return {name: record[name] for name in ("commit", "digest", "version")} | dict(
                container_id=identity * 64, image_id="sha256:" + identity * 64, compose_project=job.deploy.PROJECT)

        self.prior = previous["observed"] = dict(observed(previous, "3"), heartbeat=200)
        self.candidate = failed["bootstrap_candidate"] = observed(failed, "4")
        self.transaction, self.operation = "5" * 32, str(uuid.uuid4())
        failed.update(deployment_contract=job.deploy.OWNER_STARTUP_CONTRACT, deployment_phase="finalize",
                      mutation_may_have_started=True, target_engine_id="fixture-engine",
                      previous_container_id=self.prior["container_id"], previous_image_id=self.prior["image_id"],
                      provisional_app_binding=dict(kind="active-app-binding", status="provisional", transaction_id=self.transaction,
                                                   binding_committed=True, admission_released=False,
                                                   **{field: self.candidate[field] for field in ("container_id", "image_id")}))
        backup = self.root / "data/backups/prod-predeploy/prod-predeploy-20261212-012345.db"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b"synthetic inactive snapshot; no SQLite access")
        failed.update(backup_directory=str(backup.parent), new_backup_and_migration_files=[str(backup)])
        self.backup_path = backup
        promotion = dict(kind="promotion", status="MERGED", product=job.gate.PRODUCT, merge_commit=previous["commit"],
                         version=previous["version"], develop_job=job.gate.PRODUCT + "/develop", source_commit="6" * 40)
        finalization = dict(kind="finalization", status="SUCCESS", product=job.gate.PRODUCT, evidence_sha256="7" * 64,
                            **{field: previous[field] for field in ("commit", "digest", "version")})
        old_request = dict(finalization, schema_version=2, kind="deployment", created_at=timestamp(-90), expires_at=timestamp(30),
                           image=f"localhost:9290/{job.gate.PRODUCT}/prod/{previous['version']}@{previous['digest']}",
                           decision={"decision": "PASS"}, prod_job=job.gate.PRODUCT + "/prod", prod_build=3,
                           promotion=job.control.sign(promotion, self.key), finalization=job.control.sign(finalization, self.key))
        prior_request = job.control.sign(old_request, self.key)
        previous["request_sha256"] = job.digest(prior_request)
        prior_receipt, failed_receipt = (job.control.sign(receipt, self.key) for receipt in (previous, failed))
        state.write(previous["commit"], prior_receipt)
        state.write(failed["commit"], failed_receipt)
        self.approver = "fixture-operator"
        self.inputs = {"schema_version": 1, "kind": job.REVIEW_KIND, "authorized_by": self.approver, "operation_id": self.operation,
                       "failed_receipt": failed_receipt, "previous_receipt": prior_receipt, "previous_request": prior_request,
                       "migration": {"disposition": "prior-image-compatible", "evidence_sha256": "8" * 64},
                       "writer": {"status": "exclusive-candidate", "engine_id": "fixture-engine", "evidence_sha256": "9" * 64,
                                  "container_id": self.candidate["container_id"]},
                       "backup": {"path": str(backup), "sha256": sha256(backup.read_bytes()).hexdigest(),
                                  "verification_evidence_sha256": "f" * 64},
                       "holder": {"pid": 4545, "kernel_path": "/fixture/current-owner", "binary_sha256": "c" * 64,
                                  "uid_start": str(os.getuid()) + " fixture birth time"},
                       "owner": {"snapshot_id": "d" * 64, "binary_sha256": "e" * 64},
                       "binding_evidence": {item: "0" * 64 for item in
                                            (*job.rollback.BACKUP_FILES, "candidate-state.json", "consumer-job.json")}}
        self.native_target = {"id": self.prior["container_id"], "image_id": self.prior["image_id"]}
        self.native_config = {"engine_id": "fixture-engine", "targets": [self.native_target]}
        mocked = SimpleNamespace(config={"services": {"app": {"docker": self.native_config}}})
        self.native_load = self.enterContext(patch.object(job.predecessor, "load", return_value=mocked))
        self.scope = {"author": self.approver, "operation": self.operation, "build": 17, "library": "9" * 40}
        archive = self.root / "prod" / ("app-binding-" + self.transaction)
        resources = self.root / "resource-locks"
        archive.mkdir(parents=True, mode=0o700)
        (resources / "consumer-jobs").mkdir(parents=True, mode=0o700)
        candidate_prefix = job.binding.sha(("docker:fixture-engine:" + self.candidate["container_id"]).encode())
        files = {item: archive / item for item in job.rollback.BACKUP_FILES} | {
            "candidate-state.json": resources / (candidate_prefix + ".state.json"),
            "consumer-job.json": resources / "consumer-jobs" / (self.transaction + ".json"),
        }
        for name, path in files.items():
            raw = (job.gate.canonical({"transaction_id": self.transaction, "owner_after": self.inputs["holder"]})
                   if name == "owner-resumed.json" else (name + "\n").encode())
            path.write_bytes(raw)
            path.chmod(0o600)
            self.inputs["binding_evidence"][name] = sha256(raw).hexdigest()
        self.archived_binding = files["deploy-admitted.json"]

    def issue(self, *, document=None, review_sha=None, **scope):
        document = self.inputs if document is None else document
        return job.issue(document, self.key, self.now, review_sha=review_sha or job.digest(document), runtime=self.root,
                         state=self.state_root, engine="fixture-engine", native_root=self.root, **(self.scope | scope))

    def test_issue_only_binds_exact_evidence_and_leaves_state(self):
        grant, qualification = self.issue()
        auth = job.control.verify(grant, self.key)
        result = job.control.verify(qualification, self.key)
        self.assertEqual(auth["source_commit"], self.candidate["commit"])
        self.assertEqual(auth["previous_request"], self.inputs["previous_request"])
        self.assertEqual(job.gate.timestamp(auth["expires_at"]) - job.gate.timestamp(auth["created_at"]), dt.timedelta(minutes=15))
        self.assertEqual(result["grant_sha256"], job.digest(grant))
        self.assertEqual(result["qualification"]["transaction_id"], self.transaction)
        self.assertFalse(result["qualification"]["runtime_changed"])
        self.assertEqual(len(list(self.state_root.glob("*.json"))), 2)
        self.native_load.assert_called_once_with(self.root, self.inputs["owner"])

    def test_rejects_different_operator_checkout_inputs_and_state(self):
        for change in ({"review_sha": "0" * 64}, {"author": "wrong"}, {"operation": str(uuid.uuid4())}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "differs from the authorized"):
                self.issue(**change)
        changed = copy.deepcopy(self.inputs)
        changed["previous_request"]["payload"]["version"] = "1.0.1"
        with self.assertRaisesRegex(ValueError, "signature"):
            self.issue(document=changed)
        job.control.State(self.state_root).write(self.candidate["commit"], self.inputs["previous_receipt"])
        with self.assertRaisesRegex(ValueError, "preserved owner state"):
            self.issue()

    def test_rejects_unknown_migration_writer_owner_backup_and_unexpected_binding_pin(self):
        for name, field, value, reason in (("migration", "disposition", "unknown", "migration compatibility"),
                                          ("writer", "status", "unknown", "exclusive writer"),
                                          ("backup", "sha256", "0" * 64, "backup changed"),
                                          ("binding_evidence", "unexpected.txt", "1" * 64, "binding inventory")):
            changed = copy.deepcopy(self.inputs)
            changed[name][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, reason):
                self.issue(document=changed)
        self.native_target["id"] = self.candidate["container_id"]
        with self.assertRaisesRegex(ValueError, "preserved native predecessor"):
            self.issue()

    def test_rejects_binding_drift_and_foreign_holder_before_claim(self):
        changed = copy.deepcopy(self.inputs)
        changed["holder"]["pid"] += 1
        with self.assertRaisesRegex(ValueError, "recorded provisional Owner"):
            self.issue(document=changed)
        self.archived_binding.write_bytes(b"drifted")
        with self.assertRaisesRegex(ValueError, "binding evidence changed"):
            self.issue()

    def test_verify_result_requires_signed_exact_success_and_native_predecessor(self):
        grant, qualification = self.issue()
        result = dict(schema_version=1, kind=job.deploy.ROLLBACK_EXECUTION + "-receipt", product=job.gate.PRODUCT,
                      status="SUCCESS", phase="complete", operation_id=self.operation, authorized_by=self.approver,
                      library_revision=self.scope["library"], grant_sha256=job.digest(grant), source_commit=self.candidate["commit"],
                      transaction_id=self.transaction, engine_id="fixture-engine", automatic_rollback=False, database_restored=False,
                      candidate=self.candidate, previous=self.prior, backup=self.inputs["backup"],
                      observed=dict(self.prior, container_id="b" * 64), app_binding=dict(status="completed", heartbeat=200,
                          restored_container_id="b" * 64, owner_binary_sha256=self.inputs["owner"]["binary_sha256"]))
        self.assertIsNone(job.verify_result(qualification, job.control.sign(result, self.key), self.key, **self.scope))
        for field, value in (("status", "FAILED"), ("database_restored", True), ("transaction_id", "6" * 32)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "exact authorized operation"):
                job.verify_result(qualification, job.control.sign(dict(result, **{field: value}), self.key), self.key, **self.scope)
        result["app_binding"]["owner_binary_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "predecessor Owner"):
            job.verify_result(qualification, job.control.sign(result, self.key), self.key, **self.scope)

    def test_document_reader_rejects_duplicate_keys(self):
        file = self.root / "duplicate.json"
        file.write_text('{"kind":"allowed","kind":"overridden"}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            job.read(file)


if __name__ == "__main__":
    unittest.main()
