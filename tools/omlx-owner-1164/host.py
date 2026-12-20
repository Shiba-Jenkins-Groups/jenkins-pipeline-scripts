"""Handoff contract for the registered owner. The caller owns upstream
authentication and enrollment. Never derive independent pins from job inputs.
"""
import datetime as dt
import hashlib
import io
import json
import re
import tarfile


def require(ok):
    if not ok:
        raise ValueError("unverified 1.1.64 handoff")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def operation(issuer, request, queue, *, review_pin, authorized_by, authorization_source_sha256,
              deployment_pin, delivery=None, plan=None):
    """Compute a role-specific trust mount after verifying the upstream and queue."""
    role, body = queue["role"], request["payload"]
    require(sha(encode(request)) == deployment_pin and all(re.fullmatch("[a-f0-9]{64}", h) and h != "0"*64
            for h in (review_pin, deployment_pin, authorization_source_sha256)))
    require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}", authorized_by))
    require(set(request) == {"payload", "signature"} and body["schema_version"] == 2
            and body["product"] == "shiba-go-ditch-api-project" and body["version"] == "1.1.64"
            and body["kind"] == "deployment" and body["prod_build"] == 274
            and body["promotion"]["payload"]["source_commit"] == issuer.SOURCE
            and body["promotion"]["payload"]["develop_build"] == 460
            and not set(body).intersection({"mode","recovery","retry_136","preclaim_135","prepared"}))
    require(queue["job"] == issuer.JOBS[role] and queue["coordinator_job"] == issuer.COORD
            and queue["coordinator_build"] == 316 and queue["build"] == 1 and queue["executor"] == 0
            and queue["node"] == "shiba-omlx-owner-"+role+"-1164")
    ids = [queue[k] for k in ("coordinator_queue_id", "queue_id", "task_id")]
    require(all(type(x) is int and x > 0 for x in ids) and ids[0] < ids[1] < ids[2])
    clock = dt.datetime.fromisoformat
    start, end = clock(body["created_at"]), clock(body["expires_at"])
    require(start <= issuer.now() < end <= start+dt.timedelta(minutes=15) and end.utcoffset()==dt.timedelta())
    op = dict(scope="shiba-prod-owner-1.1.64", role=role, source=issuer.SOURCE, library=issuer.LIBRARY,
              mode="normal", admission_sha256=sha(encode(queue)), request_sha256=deployment_pin,
              operation_id=deployment_pin[:32], authorized_by=authorized_by, review_sha256=review_pin,
              authorization_source_sha256=authorization_source_sha256, expires_at=body["expires_at"],
              plan_sha256=None, delivery_sha256=None)
    if role == "delivery":
        require(delivery is plan is None)
        return op, None
    require(role=="activation" and type(delivery) is bytes and type(plan) is dict)
    require(plan["kind"] == "shiba/native-owner-offline-plan/v1" and plan["delivery_sha256"] == sha(delivery)
            and plan["request_sha256"] == deployment_pin and plan["rollback_execution_authorized"] is False)
    op.update(plan_sha256=sha(encode(plan)+b"\n"), delivery_sha256=sha(delivery))
    auth = {k:op[k] for k in ("scope","operation_id","plan_sha256","request_sha256","authorized_by","expires_at",
                                "review_sha256","authorization_source_sha256")}
    auth.update(kind="shiba/native-owner-offline-activation-request/v1", issued_at=issuer.now().isoformat())
    require(clock(auth["issued_at"]) < end)
    return op, auth


def members(d, oci, request, evidence, packet):
    """Take only the signed native members. Do not extract a filesystem tree."""
    attested = d.handoff(evidence, request)
    expected = d.candidate(oci, request, attested)
    require(encode(expected) == encode(packet["owner"]) and packet["archive_sha256"] == attested["archive_sha256"])
    blob = d.archive.read_bytes(oci, 512 << 20)
    require(len(blob)==attested["bytes"] and sha(blob)==attested["archive_sha256"])
    out = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as tar:
        catalog = d.archive.archive_inventory(tar)
        descriptor = catalog["blobs/sha256/" + attested["manifest"][7:]]
        manifest = d.archive.decode(d.archive.member_bytes(tar, descriptor))
        for desc in manifest["layers"]:
            item = catalog["blobs/sha256/" + desc["digest"][7:]]
            with tar.extractfile(item) as stream, tarfile.open(fileobj=stream, mode="r|*") as layer:
                for obj in layer:
                    path = d.archive.safe_member_name(obj)
                    if path.startswith(d.DIST):
                        name = path[len(d.DIST):]
                        require(name in d.archive.OWNER_FILES | {"manifest.json"} and name not in out and obj.isreg())
                        limit = d.archive.NATIVE_LIMIT if name == d.archive.OWNER_BINARY else d.archive.JSON_LIMIT
                        out[name] = d.archive.member_bytes(layer, obj, limit)
    require(set(out) == d.archive.OWNER_FILES | {"manifest.json"}
            and sha(out["manifest.json"]) == expected["manifest_sha256"]
            and sha(out[d.archive.OWNER_BINARY]) == expected["binary_sha256"]
            and all(sha(out[k]) == pin for k,pin in d.COMPANIONS.items()))
    return out
