"""Read-only guard after controlled activation, under the existing deployment EX lock."""
import base64
import datetime as dt
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile


spec = importlib.util.spec_from_file_location("previous", Path(__file__).with_name("release-owner-predecessor.py"))
pre = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pre)
b = pre.binding
sha, encode, decode, need = b.sha, b.encoded, pre.decode, b.require
SOURCE = "6ea3458a48b18f6757044bc3261b3b31ecad98f6"
PREVIOUS = "8a81c616a91f782a1268cfd55a9491cd9e4c2750"
DELIVERY = bytes.fromhex("302a300506032b65700321002e74cb88b4faec52bdae1bdf350aa6c17132202f76c509f70e229b3d89531c17")
ACTIVATION = bytes.fromhex("302a300506032b6570032100375e2ee3d66a3e6c0945ef1a8f827ba353db5f8238eb4d711af54db8c9d9b6ab")
OPENSSL = "/opt/homebrew/opt/openssl@3/bin/openssl"
VERSION = "1.1.64"


def signed(raw, der):
    envelope = decode(raw)
    need(set(envelope) == {"payload","signature"} and raw == encode(envelope), "invalid native envelope")
    msg, sig = (base64.b64decode(envelope[n], validate=True) for n in ("payload","signature"))
    need(0 < len(msg) < 65536 and len(sig) == 64, "invalid signature parameters")
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in (("key", der), ("payload", msg), ("signature", sig)):
            (Path(tmp) / name).write_bytes(data)
        proc = subprocess.run([OPENSSL, "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                               "-inkey", "key", "-in", "payload", "-sigfile", "signature"],
                              cwd=tmp, capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                              env={"OPENSSL_CONF":"/dev/null"})
        need(proc.returncode == 0 and encode(decode(msg)) == msg, "unverified native signature")
    return decode(msg)


def bindings(request, request_hash, delivery, activation, plan_raw, auth, completed, now):
    ticket = request_hash[:32]
    plan = decode(plan_raw)
    packet = signed(delivery, DELIVERY)
    grant = signed(activation, ACTIVATION)
    job = packet["issuer"]
    promo = request["promotion"]["payload"]
    need(request["kind"] == "deployment" and request["schema_version"] == 2 and request["prod_build"] == 274
         and request["version"] == packet["version"] == VERSION and promo["develop_build"] == 460
         and request["product"] == packet["product"] == "shiba-go-ditch-api-project"
         and packet["environment"] == "prod" and packet["scope"] == "artifact-delivery-only"
         and packet["source"] == promo["source_commit"] == SOURCE and promo["previous_prod_commit"] == PREVIOUS
         and packet["promotion"] == packet["owner"]["source_commit"] == request["commit"]
         and packet["digest"] == request["digest"] and packet["evidence_sha256"] == request["evidence_sha256"]
         and packet["prod_build"] == request["prod_build"] and packet["coordinator"] == request["library_revision"]
         and packet["kind"] == "shiba/native-owner-offline-delivery/v1"
         and packet["activation_authorized"] is packet["rollback_execution_authorized"] is False
         and job["job"] == "shiba-release-automation/shiba-host-approval-sign-only/omlx-owner-1164"
         and type(job["build"]) is type(job["coordinator_build"]) is int
         and job["build"] == 1 and job["coordinator_build"] == 316 and job["mode"] == "normal"
         and b.COMMIT.fullmatch(job["library_revision"]) and job["library_revision"] != "0"*40
         and b.SHA.fullmatch(job["review_sha256"]) and job["review_sha256"] != "0"*64
         and job["review_sha256"] == auth["review_sha256"], "different native delivery")
    need(plan_raw == encode(plan)+b"\n" and plan["kind"] == "shiba/native-owner-offline-plan/v1"
         and plan["delivery_sha256"] == sha(delivery)
         and plan["target_helper"] == packet["owner"]["shared_helper_sha256"]
         and plan["previous_helper"] == packet["prior_owner"]["shared_helper_sha256"]
         and auth["kind"] == "shiba/native-owner-offline-activation-request/v1"
         and grant["kind"] == "shiba/native-owner-offline-activation/v1"
         and grant["scope"] == auth["scope"] == "shiba-prod-owner-1.1.64"
         and grant["operation_id"] == auth["operation_id"] == completed["operation_id"] == ticket
         and grant["plan_sha256"] == auth["plan_sha256"] == completed["plan_sha256"] == sha(plan_raw)
         and grant["authorization_sha256"] == sha(encode(auth))
         and auth["request_sha256"] == completed["request_sha256"] == request_hash ==
             plan["request_sha256"] == job["request_sha256"]
         and completed["kind"] == "shiba/native-owner-offline-preservation/v1"
         and completed["previous_app"] == PREVIOUS and completed["old_owner_start_allowed"] is False
         and grant["rollback_execution_authorized"] is plan["rollback_execution_authorized"] is
             completed["rollback_execution_authorized"] is False, "different native activation")
    stamp = dt.datetime.fromisoformat
    start, end = stamp(grant["issued_at"]), stamp(grant["expires_at"])
    need(auth["issued_at"] == grant["issued_at"] and auth["expires_at"] == grant["expires_at"]
         and stamp(request["created_at"]) <= stamp(packet["issued_at"]) <= start <= stamp(completed["recorded_at"])
         <= now < end <= stamp(request["expires_at"]) <= stamp(request["created_at"])+dt.timedelta(minutes=15),
         "expired native activation")
    return plan, packet


def admit(signed_request, runtime, previous):
    root = pre.private(b.NativeIO.root)
    req = signed_request["payload"]
    digest = sha(encode(signed_request))
    folder = pre.private(root / "prod" / ("resident-owner-handoff-" + digest[:32]))
    need(not os.path.lexists(folder/"incomplete.json") and not os.path.lexists(root/"prod/owner-upgrade.pending.json"),
         "native transition incomplete")

    # Bind only the exact admitted records to the signed failure, never a private
    # request, host fingerprint, credential or reusable startup decision.
    hashes = {}

    def raw(name):
        data = b.read(folder / (name+".json"))
        hashes[name] = sha(data)
        return data

    completed = decode(raw("admission"))
    delivery, activation, plan_raw = raw("delivery"), raw("activation"), raw("plan")
    auth = decode(raw("activation-request"))
    checked = dt.datetime.now(dt.timezone.utc)
    plan, packet = bindings(req, digest, delivery, activation, plan_raw, auth, completed, checked)
    ref = decode(raw("offline-fallback"))
    need(encode(ref) == encode(completed["owner"]) and ref["binary_sha256"] == packet["owner"]["binary_sha256"],
         "wrong preserved fallback")
    snapshot = pre.load(root, ref)
    paths = {name: root / "prod" / name for name in pre.FILES[:3]}
    paths.update({"consumer-admission.json": root / "consumer-admission.json",
                  "login.plist": pre.login_path(root, snapshot.installed), "owner.plist": root / (b.LABEL+".plist")})
    current = {k: sha(b.read(path)) for k, path in paths.items()}
    preserved = root / "prod" / (pre.PREFIX+ref["snapshot_id"])
    need(current == plan["target_files"] == decode(b.read(preserved / "snapshot.json"))["files"]
         and snapshot.installed["identity"]["source_commit"] == req["commit"]
         and snapshot.installed["identity"]["version"] == VERSION
         and sha(b.read(snapshot.executable.parent/"manifest.json")) == packet["owner"]["manifest_sha256"]
         and snapshot.config["services"]["app"]["docker"]["targets"][0]["id"] == previous["Id"]
         and previous["State"]["Health"]["Status"] == "healthy", "changed owner or App after activation")
    settings = snapshot.config["omlx_startup_approval"]
    need(set(settings) == {"app_certificate_sha256","baseline_file"}
         and settings["baseline_file"] == str(runtime/"data/operations/service-control/prod/compliance/approved-omlx.json"),
         "wrong offline policy")
    # The former binary remains inactive. Verify snapshot bytes without trying to activate its old helper.
    prior = decode(raw("predecessor"))
    need(prior["snapshot_id"] == plan["predecessor_sha256"]
         and prior["binary_sha256"] == packet["prior_owner"]["binary_sha256"], "wrong predecessor")
    directory = pre.private(root / "prod" / (pre.PREFIX+prior["snapshot_id"]))
    manifest = b.read(directory / "snapshot.json")
    need(sha(manifest) == prior["snapshot_id"] and decode(manifest)["files"] ==
         {name: sha(b.read(directory / name)) for name in pre.FILES}, "predecessor data changed")
    return dict(kind="shiba/offline-owner-admitted-1164/v1", checked_at=checked.isoformat(), files=hashes)
