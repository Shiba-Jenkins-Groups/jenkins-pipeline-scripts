"""One signed provisional incident only: Shiba 1.1.64 driver, offline Owner, 1.1.63 App.

No mutation entry point. The caller authenticates the grant, failed deployment,
previous success, prior request, exclusive writer and backup with the release key.
The historical activation proves provenance only. It cannot authorize this action.
"""
import datetime as dt
import importlib.util
import os
from pathlib import Path, PurePosixPath
import re
import subprocess


spec = importlib.util.spec_from_file_location("admission", Path(__file__).with_name("release-omlx-admission.py"))
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
b, pre, need, sha, encode = a.b, a.pre, a.need, a.sha, a.encode
RUNTIME = Path("/Users/surpend/Developer/01_project/shiba-go-ditch-api-project")
PRODUCT = RUNTIME.name
# Canonical signed success of PROD #273, deploy #139, independently authenticated by the job.
PREVIOUS_RECEIPT = "6e90300f3ec2f01912c4b152cd7e8cf278c82048a7f2c5633b3f8c65dfe9a5a8"
RECORDS = ("delivery", "activation", "activation-request", "plan", "admission", "offline-fallback", "predecessor")
CLIENT = PurePosixPath("/app/service-control")
ENDPOINT = "HOST_APPROVAL_OWNER_ENDPOINT=https://host.docker.internal:8120/v1/startup/host-approval"
SOURCE = "shiba/local-owner-1164-with-app-1163/v1"


def current(grant):
    stamp = dt.datetime.fromisoformat
    start, end = stamp(grant["created_at"]), stamp(grant["expires_at"])
    need(start <= dt.datetime.now(dt.timezone.utc) < end <= start + dt.timedelta(minutes=15),
         "offline_pair_incident_expired")


def review(grant, q, runtime, root, prior):
    """Run at qualification and again under the existing rollback locks before pause."""
    current(grant)
    review = grant["rollback_review"]
    failed = review["payload"]["failed_receipt"]["payload"]
    previous = review["payload"]["previous_receipt"]
    target, old = q["candidate"], q["previous"]
    need(runtime == RUNTIME and root == b.NativeIO.root and grant["runtime_root"] == str(runtime)
         and grant["kind"] == "app-provisional-rollback" and grant["product"] == PRODUCT
         and grant["source_commit"] == failed["commit"] == target["commit"]
         and grant["library_revision"] == failed["library_revision"]
         and q["review_sha256"] == sha(encode(review)) and q["status"] == "REVIEW_QUALIFIED"
         and q["runtime_changed"] is q["automatic_rollback"] is False
         and q["reviewed_migration"]["disposition"] == "prior-image-compatible" and q["backup"]
         and q["reviewed_writer"]["engine_id"] == grant["engine_id"]
         and q["reviewed_writer"]["status"] == "exclusive-candidate"
         and q["reviewed_writer"]["container_id"] == target["container_id"]
         and failed["status"] == "FAILED" and failed["deployment_phase"] == "finalize"
         and failed["provisional_app_binding"]["transaction_id"] == q["transaction_id"]
         and failed["bootstrap_candidate"] == target and target["version"] == a.VERSION
         and sha(encode(previous)) == PREVIOUS_RECEIPT and old == previous["payload"]["observed"]
         and old["commit"] == a.PREVIOUS and old["version"] == "1.1.63" and old["heartbeat"] == 200,
         "offline_pair_unrelated_incident")

    digest = failed["request_sha256"]
    history = failed["offline_pair_1164"]
    need(b.SHA.fullmatch(digest) and digest[:32] != "0"*32
         and history["kind"] == "shiba/offline-owner-admitted-1164/v1", "offline_pair_missing_admission")
    folder = pre.private(root / "prod" / ("resident-owner-handoff-" + digest[:32]))
    need(not os.path.lexists(folder / "incomplete.json") and
         not os.path.lexists(root / "prod/owner-upgrade.pending.json"), "offline_pair_incomplete")
    raw = {name: b.read(folder / (name + ".json")) for name in RECORDS}
    need(history["files"] == {name: sha(data) for name, data in raw.items()}, "offline_pair_archive_changed")
    # Reverify the two original signatures against independent, fixed public roots.
    packet = a.signed(raw["delivery"], a.DELIVERY)
    activation = a.signed(raw["activation"], a.ACTIVATION)
    plan, auth, done, ref, retired = (a.decode(raw[name]) for name in
                                      ("plan", "activation-request", "admission", "offline-fallback", "predecessor"))
    stamp = dt.datetime.fromisoformat
    admitted = stamp(history["checked_at"])
    need(stamp(failed["started_at"]) <= admitted <= stamp(failed["finished_at"])
         and stamp(activation["issued_at"]) <= stamp(done["recorded_at"]) <= admitted < stamp(activation["expires_at"])
         and activation["kind"] == "shiba/native-owner-offline-activation/v1"
         and activation["scope"] == auth["scope"] == "shiba-prod-owner-1.1.64"
         and activation["operation_id"] == auth["operation_id"] == done["operation_id"] == digest[:32]
         and activation["authorization_sha256"] == sha(encode(auth))
         and activation["plan_sha256"] == done["plan_sha256"] == sha(raw["plan"])
         and packet["kind"] == "shiba/native-owner-offline-delivery/v1"
         and packet["product"] == PRODUCT and packet["environment"] == "prod" and packet["source"] == a.SOURCE
         and packet["promotion"] == packet["owner"]["source_commit"] == target["commit"]
         and packet["version"] == packet["owner"]["version"] == a.VERSION and packet["digest"] == target["digest"]
         and packet["coordinator"] == grant["library_revision"] and packet["prod_build"] == 274
         and packet["issuer"]["request_sha256"] == auth["request_sha256"] == plan["request_sha256"]
         == done["request_sha256"] == digest and plan["delivery_sha256"] == sha(raw["delivery"])
         and packet["activation_authorized"] is done["old_owner_start_allowed"] is False
         and all(doc["rollback_execution_authorized"] is False for doc in (activation, packet, plan, done)),
         "offline_pair_wrong_handoff")
    # The online predecessor remains sealed. Never load its helper or execute it.
    need(retired["snapshot_id"] == plan["predecessor_sha256"]
         and retired["binary_sha256"] == packet["prior_owner"]["binary_sha256"]
         and b.SHA.fullmatch(retired["snapshot_id"]) and retired != ref, "offline_pair_wrong_retired_owner")
    directory = pre.private(root / "prod" / (pre.PREFIX + retired["snapshot_id"]))
    manifest = b.read(directory / "snapshot.json")
    need(sha(manifest) == retired["snapshot_id"] and a.decode(manifest)["files"] ==
         {name: sha(b.read(directory / name)) for name in pre.FILES}, "offline_pair_retired_snapshot_changed")
    # pre.load has verified the named snapshot, all artifacts, credentials, helper and both launch agents.
    policy = prior.config["omlx_startup_approval"]
    app = prior.config["services"]["app"]["docker"]
    need(ref == grant["owner"] == done["owner"] and b.SHA.fullmatch(ref["snapshot_id"]),
         "offline_pair_wrong_snapshot_reference")
    snapshot = pre.private(root / "prod" / (pre.PREFIX + ref["snapshot_id"]))
    need(done["previous_app"] == a.PREVIOUS
         and plan["target_files"] == b.document(snapshot / "snapshot.json")["files"]
         and grant["holder"]["binary_sha256"] == ref["binary_sha256"] == prior.binary_sha256
         == packet["owner"]["binary_sha256"] and grant["holder"]["kernel_path"] == str(prior.executable)
         and prior.installed["identity"]["source_commit"] == target["commit"]
         and prior.installed["identity"]["version"] == a.VERSION and prior.installed["omlx_enforcement"] is False
         and prior.installed["consumer_helper_sha256"] == plan["target_helper"] == packet["owner"]["shared_helper_sha256"]
         and sha(b.read(prior.executable.parent / "manifest.json")) == packet["owner"]["manifest_sha256"]
         and set(policy) == {"baseline_file", "app_certificate_sha256"}
         and policy["baseline_file"] == str(runtime / "data/operations/service-control/prod/compliance/approved-omlx.json")
         and re.fullmatch("[a-zA-Z0-9_-]{43}", policy["app_certificate_sha256"])
         and app["engine_id"] == grant["engine_id"] and app["targets"][0]["id"] == old["container_id"]
         and app["targets"][0]["image_id"] == old["image_id"], "offline_pair_wrong_snapshot")
    current(grant)


def prepared(raw, values, previous, request, image_id):
    """Only a freshly created container. The running port and health checks remain mandatory."""
    state, network = raw["State"], raw["NetworkSettings"]
    ports = {"8090/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8090"}]}
    need(previous["version"] == request["version"] == values["APP_VERSION"] == "1.1.63"
         and previous["commit"] == request["commit"] == a.PREVIOUS
         and previous["digest"] == request["digest"] and values["BRANCH"] == "prod"
         and raw["Config"]["Image"] == request["image"] and raw["Image"] == image_id == previous["image_id"]
         and state["Status"] == "created" and state["Running"] is state["Restarting"] is state["Paused"] is False
         and raw["HostConfig"]["PortBindings"] == ports and raw["HostConfig"]["PublishAllPorts"] is False
         and network["Ports"] in (None, {}, ports), "offline_pair_invalid_created_app")
    return dict(container_id=raw["Id"], image_id=image_id, commit=request["commit"], version=request["version"],
                digest=request["digest"], compose_project="shiba-goditch-prod",
                database_access="Docker owner locking domain; host file-owner inventory only")


def container(tx, raw, *, created):
    """Supplement the managed identity check using the same Engine observation."""
    current(tx.grant)
    cfg, state = raw["Config"], raw["State"]
    need(raw["Id"] not in (tx.previous["container_id"], tx.candidate["container_id"])
         and raw["Image"] == tx.previous["image_id"] and cfg["Image"] == tx.previous_request["image"]
         and cfg["User"] == f"{os.getuid()}:{os.getgid()}" and os.getuid() != 0
         and [v for v in cfg["Env"] if v.partition("=")[0] == "HOST_APPROVAL_OWNER_ENDPOINT"] == [ENDPOINT]
         and state["Status"] == ("created" if created else "running") and state["Running"] is (not created)
         and state["Restarting"] is False, "offline_pair_wrong_container")
    if not created:
        need(raw["NetworkSettings"]["Ports"] == raw["HostConfig"]["PortBindings"]
             == {"8090/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8090"}]}, "offline_pair_wrong_running_port")
    sources = []
    for mount in raw["Mounts"]:
        path = PurePosixPath(mount["Destination"])
        need(path.anchor == "/" and str(path) == mount["Destination"] and ".." not in path.parts,
             "offline_pair_ambiguous_mount")
        if path == CLIENT:
            sources.append(mount)
        else:
            need(not path.is_relative_to(CLIENT) and not CLIENT.is_relative_to(path), "offline_pair_shadowed_client")
    need(len(sources) == 1 and sources[0]["Type"] == "bind" and sources[0]["RW"] is False
         and sources[0]["Source"] == str(tx.t.runtime / "data/operations/service-control/prod/client"),
         "offline_pair_wrong_client")


def measure(tx):
    """Check the exact installed offline Owner. Keep the host measurement out of CI."""
    current(tx.grant)
    tx.locked()
    tx.assert_intents()
    tx.assert_fences()
    t, prior = tx.t, tx.prior
    config = t.owner_directory / "owner.json"
    raw = b.read(config)
    installed = b.document(config.parent / "installation.json")
    need(not os.path.lexists(t.pending) and installed == t.installed and a.decode(raw) == t.config
         and installed["owner_config_sha256"] == sha(raw)
         and installed["identity"]["source_commit"] == prior.installed["identity"]["source_commit"]
         and installed["identity"]["version"] == a.VERSION and installed["omlx_enforcement"] is False
         and t.config["executable"] == str(prior.executable)
         and t.config["omlx_startup_approval"] == prior.config["omlx_startup_approval"]
         and sha(b.read(prior.executable, 0o700)) == prior.binary_sha256 == tx.grant["owner"]["binary_sha256"],
         "offline_pair_unregistered_owner")

    argv = [str(prior.executable), "--config", str(config)]
    checked = subprocess.run(argv + ["--check-config"], stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    need(checked.returncode == 0 and checked.stdout == b"configuration_valid\n", "offline_pair_invalid_owner")
    # Only this pinned offline binary implements the local dual-file verifier.
    # Never collect its stdout, map a legacy proof or enable remote enforcement.
    measured = subprocess.run(argv + ["--verify-prod-omlx-enforcement"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=35)
    need(measured.returncode == 0 and b.read(config) == raw and installed == b.document(config.parent / "installation.json")
         and sha(b.read(prior.executable, 0o700)) == prior.binary_sha256 and not os.path.lexists(t.pending),
         "offline_pair_local_check_failed")
    tx.locked()
    tx.assert_intents()
    tx.assert_fences()
    current(tx.grant)
    return dict(source=SOURCE, owner_config_sha256=sha(raw), configuration_valid=True,
                snapshot_id=tx.grant["owner"]["snapshot_id"], local_policy_verified=True,
                transaction_id=tx.t.id, container_id=t.config["services"]["app"]["docker"]["targets"][0]["id"])


def proof(value, owner, transaction, container_id):
    need(isinstance(value, dict) and b.SHA.fullmatch(value.get("owner_config_sha256", ""))
         and encode(value) == encode(dict(source=SOURCE, owner_config_sha256=value["owner_config_sha256"],
                                         configuration_valid=True, local_policy_verified=True,
                                         snapshot_id=owner["snapshot_id"], transaction_id=transaction,
                                         container_id=container_id)), "offline_pair_missing_or_wrong_proof")
