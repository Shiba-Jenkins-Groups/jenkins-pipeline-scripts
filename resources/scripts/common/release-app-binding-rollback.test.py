#!/usr/bin/env python3
"""LOCAL fixtures only. No Docker, launchd, network, or SQLite operations."""
import copy
import importlib.util
import json
from pathlib import Path
import plistlib
import types
import unittest


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = load("rollback", "release-app-binding-rollback.py")
F = load("fixture", "release-app-binding.test.py")
B = R.B


class IO(F.FakeIO):
    def __init__(self, fixture, producer, transaction):
        super().__init__(fixture.root)
        self.resumes = producer.resumes
        self.image_id = transaction.old_target["image_id"]
        self.retired = copy.deepcopy(transaction.old_target)
        self.candidate = producer.app(transaction, fixture.observed["container_id"])
        self.candidate["HostConfig"]["PortBindings"] = self.candidate["NetworkSettings"]["Ports"]
        # An exclusive candidate may be waiting to restart after denied startup.
        self.candidate["State"].update(Running=True, Restarting=True, Status="restarting")
        self.containers = {fixture.observed["container_id"]: self.candidate}

    def app(self, transaction, container_id):
        return copy.deepcopy(self.containers[container_id])

    def resume(self, transaction):
        assert self.paused and not transaction.pending.exists()
        assert all(path.exists() for path in transaction.owned_pending)
        assert B.document(self.root / "prod/owner.json")["services"]["app"]["docker"]["targets"][0]["id"] == "c" * 64
        self.paused = False
        self.resumes += 1
        return self.owner(transaction)


class RollbackTests(unittest.TestCase):
    def setUp(self):
        f = self.fixture = F.BindingTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        tx = f.begin()
        f.io.app_health = "starting"
        candidate = {k: v for k, v in f.observed.items() if k != "heartbeat"}
        tx.activate_provisional(candidate)
        self.archive = tx.backup
        self.io = IO(f, f.io, tx)
        tx.close()
        self.previous_request = {"version": "1.1.15", "commit": "0" * 40, "digest": "sha256:" + "a" * 64,
                                 "image": "localhost:9290/shiba-go-ditch-api-project/prod/1.1.15@sha256:" + "a" * 64}
        self.previous = {"container_id": tx.old_target["id"], "image_id": tx.old_target["image_id"],
                         "compose_project": "shiba-goditch-prod", "heartbeat": 200,
                         **{key: self.previous_request[key] for key in ("version", "commit", "digest")}}
        self.qualified = {"kind": "app-provisional-rollback-qualification", "status": "REVIEW_QUALIFIED",
                          "runtime_changed": False, "transaction_id": tx.id, "previous": self.previous,
                          "candidate": candidate, "review_sha256": "3" * 64,
                          "reviewed_writer": {"engine_id": self.io.engine_id}}
        self.prior = self.predecessor()
        native = {name: B.sha(B.read(self.archive / name)) for name in R.BACKUP_FILES}
        native.update({"candidate-state.json": B.sha(B.read(tx.prefix(tx.new_key).with_suffix(".state.json"))),
                       "consumer-job.json": B.sha(B.read(tx.job_path))})
        self.grant = {"kind": R.GRANT_KIND, "binding_evidence": native, "holder": self.io.owner(tx),
                      "owner": {"snapshot_id": "4" * 64, "binary_sha256": self.prior.binary_sha256}}
        self.calls = []
        self.writer = candidate["container_id"]
        self.fences = set(tx.owned_pending)
        self.original_journal = B.read(tx.journal)
        self.fail_heartbeat = False
        self.fail_prior = False
        self.wrong_writer = False

    def predecessor(self):
        f = self.fixture
        path = f.root / "releases" / ("1.1.15-" + "6" * 40)
        path.mkdir(mode=0o700)
        executable = path / "owner-darwin-arm64"
        F.store(executable, b"distinct reviewed prior Owner\n", mode=0o700)
        old = copy.deepcopy(f.config)
        old.update(executable=str(executable), driver_directory=str(path))
        data = plistlib.dumps({"Label": B.LABEL, "ProgramArguments": [str(executable), "--config", str(f.prod / "owner.json")],
                              "RunAtLoad": True, "KeepAlive": True})
        installation = copy.deepcopy(f.installation)
        installation["login_agent_sha256"] = B.sha(data)
        return types.SimpleNamespace(config=old, registry=f.registry, installed=installation, consumers=f.consumers,
                                     login_plist=f.root / "login.plist", executable=executable,
                                     binary_sha256=B.sha(B.read(executable, 0o700)), plist_data=data)

    def assert_writer(self, cid):
        self.assertEqual(cid, self.writer, "competing fixture writer")

    def stop_candidate(self, cid):
        self.calls.append("stop")
        self.assertEqual(cid, self.writer)
        self.assertTrue(self.io.paused)
        self.writer = "f" * 64 if self.wrong_writer else None
        self.io.candidate["State"].update(Running=False, Restarting=False, Status="exited")

    def assert_lease(self, env, fds, container):
        f = self.fixture
        job = B.document(f.locks / "consumer-jobs" / (self.qualified["transaction_id"] + ".json"))
        desc = json.loads(env["SHIBA_SERVICE_CONTROL_ADMISSION_FDS"])
        self.assertEqual(set(desc), set(job["resource_keys"]))
        self.assertEqual(set(fds), {f.lifecycle, *desc.values()})
        self.assertIn("docker:fixture-engine:" + container, desc)
        self.assertEqual(set(f.locks.glob("*.pending")) & self.fences, self.fences)

    def prepare_member(self, env, fds):
        self.calls.append("prepare")
        self.assert_lease(env, fds, self.qualified["candidate"]["container_id"])
        self.assertTrue(self.io.paused)
        self.assertIsNone(self.writer)
        planned = {k: v for k, v in self.previous.items() if k != "heartbeat"}
        planned["container_id"] = "c" * 64
        item = copy.deepcopy(self.io.candidate)
        item.update(Id=planned["container_id"], Image=planned["image_id"])
        item["Config"]["Labels"] = copy.deepcopy(self.io.retired["labels"])
        item["Config"]["Env"] = ["APP_VERSION=" + planned["version"], "BRANCH=prod",
                                 "APP_ENV=prod", "STORAGE_BUCKET=shiba-prod"]
        item["State"] = {"Running": False, "Restarting": False, "Status": "created"}
        self.io.containers[planned["container_id"]] = item
        return planned

    def verify_predecessor(self, predecessor, config):
        self.calls.append("verify-owner")
        self.assertTrue(self.io.paused)
        self.assertEqual(B.document(config)["executable"], str(self.prior.executable))
        self.assertFalse((self.fixture.prod / "owner-upgrade.pending.json").exists())
        if self.fail_prior:
            raise B.BindingError("fixture_prior_owner_verification_rejected")
        return {"owner_config_sha256": B.sha(config.read_bytes()), "configuration_valid": True}

    def start_member(self, observed, env, fds):
        self.calls.append("start")
        self.assert_lease(env, fds, observed["container_id"])
        self.assertFalse(self.io.paused)
        self.assertIsNone(self.writer)
        if self.fail_heartbeat:
            return dict(observed, heartbeat=503)
        self.writer = observed["container_id"]
        self.io.containers[self.writer]["State"].update(Running=True, Status="running", Health={"Status": "healthy"})
        return dict(observed, heartbeat=200)

    def rollback(self):
        return R.execute(self.grant, self.qualified, self.previous_request, self.fixture.runtime, self.fixture.lifecycle,
                         stop_candidate=self.stop_candidate, assert_writer=self.assert_writer,
                         prepare_previous=self.prepare_member, start_previous=self.start_member, io=self.io,
                         load_prior=lambda root, owner: self.prior, verify_prior=self.verify_predecessor)

    def test_exact_provisional_rollback_rebinds_stopped_prior_and_gates_release_on_health(self):
        receipt = self.rollback()
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(receipt["previous_container_id"], "a" * 64)
        self.assertEqual(receipt["restored_container_id"], "c" * 64)
        self.assertEqual(receipt["owner_binary_sha256"], self.prior.binary_sha256)
        self.assertEqual(self.calls, ["stop", "prepare", "verify-owner", "start"])
        f = self.fixture
        self.assertFalse(list(f.locks.glob("*.pending")))
        self.assertFalse(list((f.locks / "consumer-jobs").iterdir()))
        self.assertEqual(B.read(f.prod / "operations.jsonl"), self.original_journal)
        self.assertTrue((self.archive / "app-awaiting-health.json").exists())
        self.assertEqual(B.document(self.archive / "rollback/completed.json"), receipt)

    def test_tampered_archived_owner_is_blocked_before_mutation(self):
        F.store(self.archive / "owner.json", b"changed\n")
        with self.assertRaises(B.BindingError) as error:
            self.rollback()
        self.assertEqual(error.exception.receipt["code"], "rollback_archived_binding_evidence_changed")
        self.assertFalse(self.calls)
        self.assertTrue(all(path.exists() for path in self.fences))

    def test_competing_writer_after_stop_preserves_barriers_without_creating_prior(self):
        self.wrong_writer = True
        with self.assertRaises(B.BindingError) as error:
            self.rollback()
        self.assertEqual(error.exception.receipt["status"], "pending-preserved")
        self.assertEqual(self.calls, ["stop"])
        self.assertTrue(all(path.exists() for path in self.fences))
        self.assertTrue((self.fixture.prod / "owner-upgrade.pending.json").exists())

    def test_failed_live_prior_owner_verification_keeps_startup_gate(self):
        self.fail_prior = True
        with self.assertRaises(B.BindingError) as error:
            self.rollback()
        self.assertEqual(error.exception.receipt["code"], "fixture_prior_owner_verification_rejected")
        self.assertEqual(self.calls, ["stop", "prepare", "verify-owner"])
        self.assertTrue((self.fixture.prod / "owner-upgrade.pending.json").exists())
        self.assertTrue(all(path.exists() for path in self.fences))

    def test_failed_heartbeat_preserves_all_fences_without_a_second_attempt(self):
        self.fail_heartbeat = True
        with self.assertRaises(B.BindingError) as error:
            self.rollback()
        self.assertEqual(error.exception.receipt["code"], "rollback_prior_app_observation_changed")
        self.assertTrue(all(path.exists() for path in self.fences))
        with self.assertRaises(B.BindingError) as error:
            self.rollback()
        self.assertEqual(error.exception.receipt["code"], "rollback_transaction_already_claimed")
        self.assertEqual(self.calls, ["stop", "prepare", "verify-owner", "start"])


if __name__ == "__main__":
    unittest.main()
