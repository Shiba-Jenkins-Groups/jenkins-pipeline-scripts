#!/usr/bin/env python3
"""Native portion of a separately signed rollback of one failed provisional App.

Only the release owner runner calls this helper. It owns the external grant and
the check around each SQLite writer transition. No standalone mutation entry
point or generic recovery command is registered here.
"""
import copy
import datetime as dt
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import stat


BACKUP_FILES = (
    "authorized.json", "commit-authorized.json", "owner-resumed.json", "app-awaiting-health.json",
    "owner-upgrade.pending.committed.json", "deploy-admitted.json", "owner.json", "registry.json",
    "installation.json", "consumer-admission.json", "owner.plist", "operations-before-pause.jsonl",
    "operations-after-pause.jsonl",
)
CONFIG_FILES = ("owner.json", "registry.json", "installation.json", "consumer-admission.json")
GRANT_KIND = "app-provisional-rollback"
TX = re.compile(r"[0-9a-f]{32}\Z")


def import_neighbor(filename):
    spec = importlib.util.spec_from_file_location(filename, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


B = import_neighbor("release-app-binding.py")
require = B.require


def decode(data):
    return json.loads(data, object_pairs_hook=B.pairs)


class Rollback:
    def __init__(self, grant, qualified, previous_request, runtime, lifecycle_fd, io, load_prior, verify_prior):
        require(grant.get("kind") == GRANT_KIND and qualified.get("kind") == "app-provisional-rollback-qualification"
                and qualified.get("status") == "REVIEW_QUALIFIED" and qualified.get("runtime_changed") is False,
                "verified_provisional_rollback_scope_required")
        self.grant, self.qualified, self.previous_request = grant, qualified, previous_request
        self.previous, self.candidate = qualified["previous"], qualified["candidate"]
        self.io, self.load_prior, self.verify_prior = io, load_prior, verify_prior
        self.pair1164 = None
        self.t = B.AppBinding(previous_request, runtime, lifecycle_fd, io)
        self.t.id = qualified["transaction_id"]
        require(isinstance(self.t.id, str) and TX.fullmatch(self.t.id), "invalid_rollback_transaction")
        self.archive = self.t.owner_directory / ("app-binding-" + self.t.id)
        self.claimed = False
        self.restored = None
        self.resumed = None
        self.release_started = False
        self.released = []
        self.completed = False

    def live_config_path(self, name):
        return (self.t.root if name == "consumer-admission.json" else self.t.owner_directory) / name

    def exact_lifecycle_lock(self):
        t = self.t
        path = t.runtime / "data/locks/prod.lock"
        held, current = os.fstat(t.lifecycle_fd), path.lstat()
        require(t.lifecycle_fd >= 3 and stat.S_ISREG(held.st_mode) and held.st_uid == os.getuid()
                and stat.S_IMODE(held.st_mode) == 0o600
                and (held.st_dev, held.st_ino) == (current.st_dev, current.st_ino), "rollback_prod_lock_identity_changed")
        probe = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            pinned = os.fstat(probe)
            require((pinned.st_dev, pinned.st_ino) == (held.st_dev, held.st_ino), "rollback_prod_lock_changed")
            try:
                fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            raise B.BindingError("rollback_prod_lock_not_exclusive")
        finally:
            os.close(probe)

    def locked(self):
        for fd in self.t.fds.values():
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.exact_lifecycle_lock()

    def assert_fences(self):
        t = self.t
        t.assert_pending()
        require(all(B.read(marker) == (t.id + "\n").encode() for marker in t.owned_pending)
                and B.read(t.job_path) == t.job_raw, "rollback_existing_admission_changed")

    def config_scope(self, config, registry, installed, consumers):
        t = self.t
        app = config["services"]["app"]
        require(installed.get("state") == "ready" and config.get("enabled") is True
                and installed["identity"].get("environment") == config.get("environment") == "prod"
                and installed["identity"].get("owner_uid") == os.getuid()
                and set(config["services"]) == B.SERVICES
                and app.get("platform") == "docker_container" and app.get("actions") == ["status"]
                and app["docker"]["engine_id"] == self.engine and len(app["docker"]["targets"]) == 1
                and app["lifecycle_lock"] == str(t.runtime / "data/locks/prod.lock")
                and registry["services"]["app"]["docker"] == app["docker"]
                and registry["services"]["app"]["revision"] == app["revision"]
                and config["journal_file"] == str(t.journal)
                and config["resource_lock_directory"] == consumers["resource_lock_directory"] == str(t.resources)
                and not consumers["consumers"][B.CONSUMER].get("shared_lifecycle_locks"),
                "rollback_owner_configuration_scope_changed")
        return app["docker"]["targets"][0]

    def engine_image(self):
        require(self.io.engine(self.t) == self.engine and self.io.image(self.t) == self.previous["image_id"],
                "rollback_engine_or_prior_image_changed")

    def verify_container(self, raw, identity, target, *, stopped=False):
        require(raw["Id"] == identity["container_id"] == target["id"]
                and raw["Image"] == identity["image_id"] == target["image_id"], "rollback_app_identity_changed")
        values = {}
        for entry in raw["Config"]["Env"]:
            name, value = entry.split("=", 1)
            require(name not in values, "rollback_duplicate_container_environment")
            values[name] = value
        state, labels = raw["State"], raw["Config"].get("Labels") or {}
        mounts = [m for m in raw.get("Mounts", []) if m["Destination"] == "/app/data/db/app"]
        require(values.get("APP_ENV") == "prod" and values.get("STORAGE_BUCKET") == "shiba-prod"
                and values.get("BRANCH") == "prod" and values.get("APP_VERSION") == identity["version"]
                and labels.get("org.opencontainers.image.revision") == identity["commit"]
                and labels.get("com.docker.compose.project") == "shiba-goditch-prod"
                and labels.get("com.docker.compose.service") == "app"
                and all(labels.get(key) == value for key, value in target["labels"].items())
                and raw["HostConfig"]["RestartPolicy"]["Name"] == target["restart_policy"] == "unless-stopped"
                and raw["HostConfig"]["PortBindings"].get("8090/tcp") == [{"HostIp": "127.0.0.1", "HostPort": "8090"}]
                and len(mounts) == 1 and mounts[0]["Type"] == "bind" and mounts[0]["RW"] is True
                and mounts[0]["Source"] == str(self.t.runtime / "data/db/app") and not state.get("Paused"),
                "rollback_app_runtime_scope_changed")
        if stopped:
            require(state.get("Running") is False and not state.get("Restarting"),
                    "rollback_prior_app_not_prepared_stopped")

    def observe_target(self, observed, *, healthy=False, new_cid=None):
        require(isinstance(observed, dict) and B.SHA.fullmatch(observed.get("container_id", ""))
                and all(observed.get(k) == self.previous[k] for k in ("image_id", "commit", "version", "digest", "compose_project"))
                and observed["container_id"] not in {self.previous["container_id"], self.candidate["container_id"]}
                and (new_cid is None or observed["container_id"] == new_cid)
                and (observed.get("heartbeat") == 200 if healthy else "heartbeat" not in observed),
                "rollback_prior_app_observation_changed")

    def prepare(self):
        t, grant = self.t, self.grant
        B.directory(self.archive)
        archive = self.archive.lstat()
        require(archive.st_uid == os.getuid() and stat.S_IMODE(archive.st_mode) == 0o700, "rollback_archive_not_private")
        require(not os.path.lexists(self.archive / "rollback"), "rollback_transaction_already_claimed")
        self.exact_lifecycle_lock()
        t.lock(t.owner_directory / "owner-upgrade.lock")
        t.lock(t.root / "consumer-helper-upgrade.lock")
        self.engine = self.qualified["reviewed_writer"]["engine_id"]
        require(all(self.previous[k] == self.previous_request[k] for k in ("commit", "version", "digest"))
                and self.previous_request["image"] == "localhost:9290/shiba-go-ditch-api-project/prod/"
                + self.previous["version"] + "@" + self.previous["digest"], "rollback_prior_request_scope_changed")
        pins = grant["binding_evidence"]
        require(isinstance(pins, dict) and set(pins) == {*BACKUP_FILES, "candidate-state.json", "consumer-job.json"}
                and all(isinstance(value, str) and B.SHA.fullmatch(value) for value in pins.values()),
                "rollback_exact_binding_evidence_required")
        records = {name: B.read(self.archive / name) for name in BACKUP_FILES}
        require(all(B.sha(data) == pins[name] for name, data in records.items()), "rollback_archived_binding_evidence_changed")
        for name in ("authorized.json", "commit-authorized.json", "owner-resumed.json", "app-awaiting-health.json",
                     "owner-upgrade.pending.committed.json", "deploy-admitted.json"):
            require(decode(records[name]).get("transaction_id") == t.id, "rollback_archive_transaction_changed")
        marked = decode(records["owner-upgrade.pending.committed.json"])
        receipt = decode(records["app-awaiting-health.json"])["receipt"]
        require(marked.get("kind") == "active-app-binding" and marked.get("backup") == str(self.archive)
                and receipt.get("kind") == "active-app-binding" and receipt.get("status") == "provisional"
                and receipt.get("transaction_id") == t.id and receipt.get("backup") == str(self.archive)
                and receipt.get("binding_committed") is True and receipt.get("admission_released") is False
                and all(receipt.get(name) == self.candidate[name] for name in ("container_id", "image_id")),
                "rollback_provisional_snapshot_changed")
        authorized = decode(records["authorized.json"])
        committed = decode(records["commit-authorized.json"])
        require(all(committed["observed"].get(k) == self.candidate[k]
                    for k in ("container_id", "image_id", "version", "commit", "digest", "compose_project"))
                and decode(records["owner-resumed.json"]).get("owner_after") == grant["holder"],
                "rollback_candidate_owner_generation_changed")

        live = {name: B.read(self.live_config_path(name)) for name in CONFIG_FILES}
        require(committed["after_sha256"] == {str(self.live_config_path(name)): B.sha(data) for name, data in live.items()},
                "rollback_live_binding_drift")
        t.config, t.registry, t.installed, t.consumers = (decode(live[name]) for name in CONFIG_FILES)
        self.target = self.config_scope(t.config, t.registry, t.installed, t.consumers)
        archived = [decode(records[name]) for name in CONFIG_FILES]
        prior_target = self.config_scope(*archived)
        require(prior_target["id"] == self.previous["container_id"] and prior_target["image_id"] == self.previous["image_id"]
                and self.target["id"] == self.candidate["container_id"]
                and self.target["image_id"] == self.candidate["image_id"], "rollback_previous_or_candidate_target_drift")
        self.prior_key = "docker:" + self.engine + ":" + prior_target["id"]
        self.candidate_key = "docker:" + self.engine + ":" + self.target["id"]
        require(marked.get("old_app_key") == self.prior_key and B.read(t.plist) == records["owner.plist"],
                "rollback_predeployment_layout_changed")
        state_keys = self.resource_scope(archived[0], archived[3])
        require(self.resource_scope(t.config, t.consumers) == state_keys - {self.prior_key} | {self.candidate_key},
                "rollback_resource_scope_changed")
        hold_keys = state_keys | {self.candidate_key}
        require(len(hold_keys) <= 33, "rollback_resource_scope_too_large")
        for key in sorted(hold_keys):
            t.fds[key] = t.lock(t.prefix(key).with_suffix(".lock"))
        t.owned_pending = [t.prefix(key).with_suffix(".pending") for key in sorted(hold_keys)]
        t.pending_raw = b""
        t.job_path = t.resources / "consumer-jobs" / (t.id + ".json")
        t.job_raw = B.read(t.job_path)
        t.job = decode(t.job_raw)
        expected_scope = sorted(t.consumers["consumers"][B.CONSUMER]["resource_keys"])
        require(B.sha(t.job_raw) == pins["consumer-job.json"] and t.job.get("job_id") == t.id
                and t.job.get("consumer_id") == B.CONSUMER and t.job.get("resource_keys") == expected_scope,
                "rollback_consumer_job_changed")
        self.state_paths = {t.prefix(key).with_suffix(".state.json") for key in state_keys}
        self.state_pins = authorized["state_pins"]
        require(set(self.state_pins) == {str(path) for path in self.state_paths}, "rollback_original_intent_scope_changed")
        candidate_state = t.prefix(self.candidate_key).with_suffix(".state.json")
        self.state_paths.add(candidate_state)
        self.state_pins[str(candidate_state)] = pins["candidate-state.json"]
        self.assert_intents()
        require(not os.path.lexists(t.pending), "rollback_owner_pending_conflict")
        self.assert_fences()
        self.live_pins = live
        self.journal_before = records["operations-after-pause.jsonl"]
        require(self.journal_before.startswith(records["operations-before-pause.jsonl"])
                and B.read(t.journal).startswith(self.journal_before), "rollback_owner_history_changed")
        self.verify_live_owner(authorized)
        self.prior = self.load_prior(t.root, grant["owner"])
        self.prior_target = self.config_scope(self.prior.config, self.prior.registry, self.prior.installed, archived[3])
        require(self.prior_target == prior_target and self.prior.consumers == archived[3]
                and self.resource_scope(self.prior.config, archived[3]) == state_keys
                and self.prior.installed["identity"]["consumer_config_digest"] == B.sha(B.encoded(archived[3]))
                and self.prior.login_plist == Path(t.installed["login_agent_path"])
                and self.prior.binary_sha256 == self.grant["owner"]["binary_sha256"]
                and self.prior.config["executable"] == str(self.prior.executable),
                "rollback_predecessor_owner_target_or_scope_changed")
        self.verify_prior_scope(archived[0], archived[1], archived[2])
        self.prior_consumers = archived[3]
        if self.candidate["version"] == "1.1.64":
            self.pair1164 = import_neighbor("release-omlx-rollback-1164.py")
            self.pair1164.review(grant, self.qualified, t.runtime, t.root, self.prior)
            self.pair1164.measure(self)  # Before claiming the binding, pausing the Owner or stopping the App.

    def verify_prior_scope(self, config, registry, installed):
        changed = {"executable", "driver_directory", "omlx_startup_approval", "services"}
        require({k: v for k, v in self.prior.config.items() if k not in changed} ==
                {k: v for k, v in config.items() if k not in changed}
                and self.prior.installed["credential_identity"] == installed["credential_identity"]
                and all(self.prior.installed[key] == installed[key] for key in
                        ("client_config_sha256", "credential_stage0_receipt_sha256", "consumer_helper_sha256")),
                "rollback_predecessor_credentials_or_owner_scope_changed")
        for service in B.SERVICES - {"app", "omlx"}:
            require(self.prior.config["services"][service] == config["services"][service]
                    and self.prior.registry["services"][service] == registry["services"][service],
                    "rollback_unrelated_owner_service_changed")
        before, prior = (copy.deepcopy(doc["services"]["omlx"]) for doc in (config, self.prior.config))
        for service in (before, prior):
            for key in ("program_sha256", "owner_sha256"):
                service.get("mac", {}).pop(key, None)
        require(before == prior, "rollback_omlx_service_scope_changed")

    def resource_scope(self, config, consumers):
        return {key for service in config["services"].values() for key in B.resource_keys(service)} | set(
            consumers["consumers"][B.CONSUMER]["resource_keys"])

    def verify_live_owner(self, authorized):
        t = self.t
        t.release = Path(t.config["executable"]).parent
        t.manifest = B.document(t.release / "manifest.json")
        require(B.sha(B.encoded(t.manifest)) == t.installed["identity"]["artifact_digest"]
                and all(Path(name).name == name and B.SHA.fullmatch(digest)
                        for name, digest in t.manifest["files"].items()), "rollback_candidate_owner_manifest_changed")
        t.artifact_modes = {name: stat.S_IMODE((t.release / name).lstat().st_mode) for name in t.manifest["files"]}
        self.candidate_source_pins = authorized["pins"]
        require(t.config["driver_directory"] == str(t.release) and t.source_pins() == self.candidate_source_pins
                and self.io.owner(t) == self.grant["holder"], "rollback_resident_owner_changed")

    def assert_intents(self):
        require(all(B.sha(B.read(path)) == self.state_pins[str(path)] for path in self.state_paths),
                "rollback_original_intent_changed")

    def lease(self):
        t = self.t
        scope = t.job["resource_keys"]
        env = t.env_for_deploy({})
        return env, (t.lifecycle_fd, *(t.fds[key] for key in scope))

    def commit_prior(self, stopped):
        t = self.t
        config, registry, installed = map(copy.deepcopy, (self.prior.config, self.prior.registry, self.prior.installed))
        consumers = copy.deepcopy(self.prior_consumers)
        app = copy.deepcopy(self.prior_target)
        app["id"] = stopped["container_id"]
        raw = self.io.app(t, app["id"])
        self.verify_container(raw, stopped, app, stopped=True)
        if self.pair1164:
            self.pair1164.container(self, raw, created=True)
        self.restored = app
        new_key = "docker:" + self.engine + ":" + app["id"]
        self.reserve_restored_key(new_key)
        revision = max(t.config["services"]["app"]["revision"], config["services"]["app"]["revision"]) + 1
        for bound in (config["services"]["app"], registry["services"]["app"]):
            bound["docker"]["targets"] = [app]
            bound["revision"] = revision
        registry["registry_revision"] = max(t.registry["registry_revision"], registry["registry_revision"]) + 1
        registry["evidence"]["app"] = {"verified": True, "checked_at": B.stamp(),
                                      "note": "Status-only identity for reviewed prior App rollback " + t.id}
        for entry in consumers["consumers"].values():
            entry["resource_keys"] = [new_key if key == self.prior_key else key for key in entry["resource_keys"]]
        installed["owner_config_sha256"] = B.sha(B.encoded(config) + b"\n")
        installed["identity"]["registry_digest"] = B.sha(B.encoded(registry))
        installed["identity"]["consumer_config_digest"] = B.sha(B.encoded(consumers))
        t.job["resource_keys"] = sorted(consumers["consumers"][B.CONSUMER]["resource_keys"])
        t.job_raw = B.encoded(t.job) + b"\n"
        self.after = {self.live_config_path(name): B.encoded(value) + b"\n"
                      for name, value in zip(CONFIG_FILES, (config, registry, installed, consumers))}
        self.after.update({t.plist: self.prior.plist_data, self.prior.login_plist: self.prior.plist_data,
                           t.job_path: t.job_raw})
        t.event("rollback-binding-authorized", files={str(path): B.sha(data) for path, data in self.after.items()},
                candidate=self.candidate, restored=stopped)
        for path, data in self.after.items():
            B.replace(path, data)
        self.assert_restored_binding()
        t.config, t.registry, t.installed, t.consumers = config, registry, installed, consumers
        t.phase = "app-awaiting-health"
        t.event("rollback-binding-committed", restored=stopped)

    def reserve_restored_key(self, key):
        t = self.t
        target = t.prefix(key)
        lock, marker, state = (target.with_suffix(extension) for extension in (".lock", ".pending", ".state.json"))
        require(not os.path.lexists(marker) and not os.path.lexists(state), "rollback_restored_target_has_existing_intent")
        t.fds[key] = t.lock(lock, True)
        B.create(marker, (t.id + "\n").encode())
        t.owned_pending.append(marker)
        B.create(state, B.encoded({"schema_version": 1, "resource_key": key, "desired_state": "running",
                                   "updated_at": B.stamp()}) + b"\n")
        self.state_paths.add(state)
        self.state_pins[str(state)] = B.sha(B.read(state))

    def assert_candidate_binding(self):
        require(all(B.read(self.live_config_path(name)) == data for name, data in self.live_pins.items())
                and self.t.source_pins() == self.candidate_source_pins,
                "rollback_candidate_binding_changed_before_stop")

    def assert_restored_binding(self):
        require(all(B.read(path) == data for path, data in self.after.items()), "rollback_restored_binding_changed")
        self.assert_intents()

    def assert_prior_approval(self):
        proof = self.prior_verification
        require(isinstance(proof, dict) and proof.get("owner_config_sha256") ==
                B.sha(B.read(self.t.owner_directory / "owner.json")),
                "rollback_prior_owner_approval_identity_changed")
        if self.pair1164:
            self.pair1164.current(self.grant)
            self.pair1164.proof(proof, self.grant["owner"], self.t.id, self.restored["id"])
            return
        if self.prior.installed.get("omlx_enforcement") is not True:
            require(proof.get("configuration_valid") is True and set(proof) ==
                    {"owner_config_sha256", "configuration_valid"}, "rollback_prior_owner_config_unverified")
            return
        require(proof.get("source") == "nexus"
                and dt.datetime.fromisoformat(proof["expires_at"]) > dt.datetime.now(dt.timezone.utc)
                and all(type(proof.get(name)) is int and proof[name] > 0
                        for name in ("approval_sequence", "revocation_sequence")),
                "rollback_prior_owner_live_approval_expired")

    def execute(self, stop_candidate, assert_writer, prepare_previous, start_previous):
        t = self.t
        self.prepare()
        self.engine_image()
        self.verify_container(self.io.app(t, self.candidate["container_id"]), self.candidate, self.target)
        assert_writer(self.candidate["container_id"])
        self.assert_candidate_binding()
        require(self.io.owner(t) == self.grant["holder"], "rollback_owner_changed_before_claim")
        t.backup = self.archive / "rollback"
        t.backup.mkdir(mode=0o700)
        B.sync(self.archive)
        self.claimed = True
        t.event("rollback-authorized", review_sha256=self.qualified["review_sha256"], candidate=self.candidate,
                previous=self.previous, prior_owner=self.grant["owner"])
        for name, data in self.live_pins.items():
            B.create(t.backup / ("candidate-" + name), data)
        B.create(t.backup / "candidate-owner.plist", B.read(t.plist))
        B.create(t.backup / "candidate-consumer-job.json", t.job_raw)
        B.create(t.backup / "operations-before-rollback.jsonl", B.read(t.journal))
        t.pending_raw = B.encoded({"schema_version": 1, "kind": "app-provisional-rollback", "transaction_id": t.id,
                                    "backup": str(t.backup)}) + b"\n"
        B.create(t.pending, t.pending_raw)
        t.owner_before = self.grant["holder"]
        t.owner_pause_requested = True
        self.io.pause(t)
        t.owner_paused = True
        journal_fd = t.lock(t.journal)
        paused_history = B.read(t.journal)
        require(paused_history.startswith(self.journal_before), "rollback_owner_history_changed")
        B.journal_idle(paused_history)
        B.create(t.backup / "operations-after-rollback-pause.jsonl", paused_history)
        t.event("rollback-owner-paused")
        self.assert_fences()
        self.assert_intents()
        self.assert_candidate_binding()
        self.engine_image()
        assert_writer(self.candidate["container_id"])
        raw = self.io.app(t, self.candidate["container_id"])
        self.verify_container(raw, self.candidate, self.target)
        t.event("rollback-stop-authorized", candidate=self.candidate,
                state={key: raw["State"].get(key) for key in
                       ("Status", "Running", "Restarting", "OOMKilled", "StartedAt", "FinishedAt", "ExitCode")})
        stop_candidate(self.candidate["container_id"])
        assert_writer(None)
        t.event("rollback-candidate-quiesced")
        t.phase = "app-awaiting-health"
        stopped = prepare_previous(*self.lease())
        self.locked()
        self.observe_target(stopped)
        assert_writer(None)
        self.assert_fences()
        self.assert_intents()
        self.engine_image()
        require(B.read(t.journal) == paused_history and self.io.owner(t) is None, "rollback_paused_owner_changed")
        self.commit_prior(stopped)
        self.assert_fences()
        os.close(journal_fd)
        t.lock_fds.remove(journal_fd)
        os.rename(t.pending, t.backup / "owner-upgrade.pending.rollback-committed.json")
        B.sync(t.owner_directory)
        B.sync(t.backup)
        t.owner_before = dict(t.owner_before, binary_sha256=self.grant["owner"]["binary_sha256"])
        try:
            if self.pair1164:
                self.prior_verification = self.pair1164.measure(self)
            else:
                self.prior_verification = self.verify_prior(self.prior, t.owner_directory / "owner.json")
            self.assert_prior_approval()
            t.event("rollback-prior-owner-approval-verified", evidence=self.prior_verification)
            self.resumed = self.io.resume(t)
        except BaseException:
            B.create(t.pending, t.pending_raw)
            raise
        t.owner_paused = False
        require(self.resumed["binary_sha256"] == self.grant["owner"]["binary_sha256"]
                and self.resumed["kernel_path"] == t.config["executable"], "rollback_predecessor_owner_mismatch")
        t.event("rollback-prior-owner-resumed", owner_after=self.resumed)
        t.phase = "app-awaiting-health"
        self.assert_restored_binding()
        assert_writer(None)
        healthy = start_previous(stopped, *self.lease())
        self.locked()
        self.observe_target(healthy, healthy=True, new_cid=stopped["container_id"])
        assert_writer(healthy["container_id"])
        self.engine_image()
        raw = self.io.app(t, healthy["container_id"])
        self.verify_container(raw, healthy, self.restored)
        if self.pair1164:
            self.pair1164.container(self, raw, created=False)
        require(raw["State"].get("Running") is True and not raw["State"].get("Restarting")
                and raw["State"].get("Health", {}).get("Status") == "healthy", "rollback_restored_app_not_healthy")
        self.assert_restored_binding()
        self.assert_fences()
        require(not os.path.lexists(t.pending) and self.io.owner(t) == self.resumed
                and B.read(t.journal).startswith(paused_history), "rollback_owner_or_history_changed_before_release")
        self.assert_prior_approval()
        t.event("rollback-health-verified", restored=healthy)
        self.release_started = True
        t.job_path.unlink()
        B.sync(t.job_path.parent)
        for path in t.owned_pending:
            require(B.read(path) == (t.id + "\n").encode(), "rollback_foreign_fence_before_release")
            path.unlink()
            self.released.append(str(path))
        B.sync(t.resources)
        self.completed = True
        result = {"schema_version": 1, "kind": "app-provisional-rollback-binding", "status": "completed",
                  "transaction_id": t.id, "backup": str(t.backup), "previous_container_id": self.previous["container_id"],
                  "candidate_container_id": self.candidate["container_id"], "restored_container_id": healthy["container_id"],
                  "owner_binary_sha256": self.resumed["binary_sha256"], "heartbeat": 200, "automatic_rollback": False,
                  "prior_owner_verification": self.prior_verification}
        B.create(t.backup / "completed.json", B.encoded(result) + b"\n")
        return result

    def failure(self, error):
        public = {"schema_version": 1, "kind": "app-provisional-rollback-binding",
                  "status": "outcome-unconfirmed" if self.release_started else "pending-preserved" if self.claimed else "blocked",
                  "transaction_id": self.t.id, "phase": self.t.phase,
                  "backup": str(self.t.backup) if self.claimed else None, "automatic_rollback": False,
                  "automatic_retry": False, "admission_released": self.completed, "released_fences": self.released,
                  "code": str(error) if isinstance(error, B.BindingError) else type(error).__name__}
        if (self.pair1164 and isinstance(error, self.pair1164.b.BindingError)
                and re.fullmatch(r"offline_pair_[a-z_]+", str(error))):
            public["code"] = str(error)
        if self.claimed:
            try:
                B.create(self.t.backup / "failure.json", B.encoded(public) + b"\n")
            except OSError:
                pass
        return public


def execute(grant, qualified, previous_request, runtime, lifecycle_fd, *,
            stop_candidate, assert_writer, prepare_previous, start_previous, io=None, load_prior=None, verify_prior=None):
    if load_prior is None or verify_prior is None:
        predecessor = import_neighbor("release-owner-predecessor.py")
        load_prior = load_prior or predecessor.load
        verify_prior = verify_prior or predecessor.verify_live
    transaction = Rollback(grant, qualified, previous_request, runtime, lifecycle_fd, io or B.NativeIO(), load_prior, verify_prior)
    try:
        return transaction.execute(stop_candidate, assert_writer, prepare_previous, start_previous)
    except BaseException as error:
        receipt = transaction.failure(error)
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        raise B.BindingError("app_provisional_rollback_failed_preserved", receipt) from None
    finally:
        transaction.t.close()
