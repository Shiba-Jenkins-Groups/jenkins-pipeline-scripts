"""Shiba 1.1.64 only. Installed read-only by an enrolled, single-use worker.

The host owns the review record, original queue snapshot and operation lease.
These are never sourced from job parameters, workspaces or submitted archives.
"""
import base64
import datetime as dt
import importlib.util
import os
from pathlib import Path
import re
import resource
import stat
import subprocess
import sys
import tempfile


CODE = Path("/opt/shiba")
INPUT = Path("/run/shiba/input")
TRUST = Path("/run/shiba/trust")
OUTPUT = Path("/run/shiba/output")
LIBRARY = "20a9fef69a26ef194c8a1bbe646a1b6dd6d4775f"
SOURCE = "6ea3458a48b18f6757044bc3261b3b31ecad98f6"
COORD = "shiba-release-automation/shiba-go-ditch-api-project-auto-release"
JOBS = dict(delivery="shiba-release-automation/shiba-host-approval-sign-only/omlx-owner-1164",
            activation="shiba-release-automation/shiba-native-owner-activation-authority/omlx-owner-1164")
ACTIVATION = "5dbeebd5c220ebd8a9afe6892b96c173973f1c36152a8aa11c8cabab48625cf5"
APPROVAL = "df88f8c97217c54a24fdcc11e92ae855ff065d66930da372a687a22819ee3b7e"
COMPAT = "533b49fcc81faa419d0a57af0b6bfb699ea6a575f1fabf9999c1017ac3c820a1"
CONTROLS = {
    "release-app-binding.py": "b00b05350d473b2f81742700f036180096ddc7d309a68800889b1900f1590bc4",
    "release-owner-predecessor.py": "a20f1468d51f60a3890822a0fa7ff02dfb87ccc711f5a37bf128b78f73a0e9cb",
    "release-app-binding-rollback.py": "90cf0b9099ae5e64aa9763d88915b5407c189746e57317c842d2d60fecaa7f86",
    "release-omlx-admission.py": "cfe06db329a28e6838d061be32da423769fdd574f94a410116cc6e0bdf5ca64d",
    "release-omlx-rollback-1164.py": "2dc9e0aace22a8cf7da52fb5bb45653ef58d4882050b1a743ea3aba5002743b7",
    "release-provisional-rollback-job.py": "6edc4a24cc9c0c1beaed7024be834aa15e18f1fdef0af8e46970c276b739b24f",
    "release-deploy.py": "46cf596efeff826bf81b19983ea60561161c5a8177b452348b8cb985daeea91a",
}
FILES = {"owner.json", "registry.json", "installation.json", "owner.plist", "login.plist", "consumer-admission.json"}
OPENSSL = "/usr/bin/openssl"
TOOL_ENV = {"OPENSSL_CONF": "/dev/null", "LANG": "C"}
PEM = {"SHIBA_DELIVERY_ED25519", "SHIBA_ACTIVATION_ED25519", "SHIBA_RECEIPT_FILE"}


def need(ok):
    if not ok:
        raise ValueError("unapproved issuance")


def digest(value, n=64):
    return type(value) is str and re.fullmatch("[0-9a-f]{%d}" % n, value) and value != "0"*n


def now():
    return dt.datetime.now(dt.timezone.utc)


def load(folder):
    path = folder / "release-omlx-owner-delivery.py"
    spec = importlib.util.spec_from_file_location("delivery", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    need(module.SOURCE == SOURCE and module.ISSUER == JOBS["delivery"])
    return module


def check_queue(data, env):
    role = data["role"]
    need(role in JOBS and set(data) == {"role", "job", "build", "node", "executor", "coordinator_job",
                                         "coordinator_build", "queue_id", "task_id", "coordinator_queue_id"})
    numbers = [data[k] for k in ("coordinator_queue_id", "queue_id", "task_id")]
    need(all(type(n) is int and n > 0 for n in numbers) and numbers[0] < numbers[1] < numbers[2])
    need(all(type(data[k]) is int for k in ("coordinator_build", "build", "executor"))
         and (data["coordinator_build"], data["build"], data["executor"]) == (316, 1, 0)
         and data["coordinator_job"] == COORD and data["job"] == JOBS[role]
         and data["node"] == "shiba-omlx-owner-" + role + "-1164")
    fields = dict(SHIBA_ISSUER_ROLE=role, JOB_NAME=data["job"], NODE_NAME=data["node"],
                  EXECUTOR_NUMBER="0", BUILD_NUMBER="1", SHIBA_COORDINATOR_JOB=COORD, SHIBA_COORDINATOR_BUILD="316")
    need(all(env[k] == value for k, value in fields.items()))
    need(PEM.intersection(env) == ({"SHIBA_DELIVERY_ED25519", "SHIBA_RECEIPT_FILE"}
                                   if role == "delivery" else {"SHIBA_ACTIVATION_ED25519"}))
    return role


def unique(folder, name, raw):
    with os.fdopen(os.open(folder / name, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def openssl(*args, stdin=b""):
    result = subprocess.run([OPENSSL, *map(str, args)], env=TOOL_ENV, input=stdin, capture_output=True, timeout=10)
    need(result.returncode == 0)
    return result.stdout


class Provider:
    def __init__(self, d, directory, trusted, output, env):
        self.d, self.directory, self.trusted, self.output = d, directory, trusted, output
        self.queue = self.read("admission.json")
        self.role = check_queue(self.queue, env)
        self.trust = self.read("operation.json", trusted=True)
        self.check_trust()
        self._signed = False
        variable = "SHIBA_" + self.role.upper() + "_ED25519"
        self._key = env.pop(variable).encode()
        need(0 < len(self._key) <= 4096 and self._key.startswith(b"-----BEGIN PRIVATE KEY-----"))
        self.public = openssl("pkey", "-pubout", "-outform", "DER", stdin=self._key)
        pin = d.ROOT if self.role == "delivery" else ACTIVATION
        need(len(self.public) == 44 and self.public[:12] == d.archive.ED25519_DER_PREFIX
             and d.sha(self.public[12:]) == pin)

    def check_trust(self):
        t, d = self.trust, self.d
        need(set(t) == {"scope", "role", "source", "library", "mode", "admission_sha256", "request_sha256",
                        "review_sha256", "operation_id", "authorized_by", "authorization_source_sha256",
                        "expires_at", "plan_sha256", "delivery_sha256"})
        need(t["scope"] == "shiba-prod-owner-1.1.64" and t["role"] == self.role and t["mode"] == "normal"
             and t["source"] == SOURCE and t["library"] == LIBRARY and digest(t["operation_id"], 32)
             and t["operation_id"] == t["request_sha256"][:32]
             and t["admission_sha256"] == d.sha(d.encode(self.queue))
             and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}", t["authorized_by"])
             and all(digest(t[k]) for k in ("request_sha256", "review_sha256", "authorization_source_sha256")))
        for k in ("plan_sha256", "delivery_sha256"):
            need(digest(t[k]) if self.role == "activation" else t[k] is None)
        deadline = dt.datetime.fromisoformat(t["expires_at"])
        stamp = now()
        need(deadline.utcoffset() == dt.timedelta() and stamp < deadline <= stamp + dt.timedelta(minutes=15))
        need(d.encode(self.read("operation.json", trusted=True)) == d.encode(t)
             and d.encode(self.read("admission.json")) == d.encode(self.queue))

    def raw(self, name, trusted=False, limit=1 << 20):
        root = self.trusted if trusted else self.directory
        path = root / name
        need(path.resolve(strict=True) == path and path.lstat().st_nlink == 1)
        return self.d.archive.read_bytes(path, limit)

    def read(self, name, trusted=False):
        raw = self.raw(name, trusted)
        value = self.d.archive.decode(raw)
        need(raw == self.d.encode(value))
        return value

    def public_der(self):
        return self.public

    def admission(self):
        self.check_trust()
        return dict(job=JOBS["delivery"], build=1, library_revision=LIBRARY,
                    request_sha256=self.trust["request_sha256"], review_sha256=self.trust["review_sha256"],
                    coordinator_build=316, mode="normal")

    def original_receipts(self):
        return {name: self.raw(name) for name in ("release-authorization.json", "nexus-delivery-evidence.json")}

    def sign_once(self, request_hash, message):
        d = self.d
        self.check_trust()
        need(not self._signed and request_hash == self.trust["request_sha256"] and 0 < len(message) <= 1 << 20)
        self._signed = True
        key, self._key = self._key, None
        # Durable, one output directory per (source,role). Never reuse after an uncertain result.
        claim = dict(role=self.role, operation_id=self.trust["operation_id"], request_sha256=request_hash,
                     message_sha256=d.sha(message), admission_sha256=self.trust["admission_sha256"])
        unique(self.output, "claim.json", d.encode(claim))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "message"
            path.write_bytes(message)
            sig = openssl("pkeyutl", "-sign", "-rawin", "-inkey", "/dev/stdin", "-in", path, stdin=key)
            need(len(sig) == 64)
            pub, signature = Path(folder) / "public", Path(folder) / "signature"
            pub.write_bytes(self.public)
            signature.write_bytes(sig)
            openssl("pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                    "-inkey", pub, "-in", path, "-sigfile", signature)
        return sig

    def delivery(self, receipt_key):
        d = self.d
        need(self.role == "delivery")
        signed = self.read("deployment-request.json")
        req = d.authenticate(signed, receipt_key, now())
        need(req["prod_build"] == 274 and req["promotion"]["payload"]["develop_build"] == 460
             and dt.datetime.fromisoformat(self.trust["expires_at"]) <= dt.datetime.fromisoformat(req["expires_at"]))
        return d.issue(self, signed, receipt_key, self.directory / "app.tar", self.raw("owner-delivery.json", True),
                       self.raw("evidence.json", limit=4 << 20), registered_library=LIBRARY,
                       registered_review=self.trust["review_sha256"])

    def activation(self):
        need(self.role == "activation")
        d, t = self.d, self.trust
        envelope = self.raw("delivery.json")
        packet = d.verify(envelope, self.raw("owner-signing-public.der", True))
        issued = dt.datetime.fromisoformat(packet["issued_at"])
        need(issued <= now() and dt.datetime.fromisoformat(t["expires_at"]) <= issued + dt.timedelta(minutes=15))
        need(d.sha(envelope) == t["delivery_sha256"] and packet["kind"] == "shiba/native-owner-offline-delivery/v1"
             and packet["product"] == d.PRODUCT and packet["environment"] == "prod" and packet["version"] == d.VERSION
             and packet["source"] == SOURCE and packet["scope"] == "artifact-delivery-only"
             and packet["prod_build"] == 274 and packet["coordinator"] == d.COORDINATOR
             and packet["activation_authorized"] is packet["rollback_execution_authorized"] is False
             and d.encode(packet["issuer"]) == d.encode(self.admission()) and packet["prior_owner"] == d.PRIOR
             and packet["owner"]["shared_helper_sha256"] == d.COMPANIONS[d.archive.SHARED_HELPER])
        raw = self.raw("plan.json")
        plan = d.archive.decode(raw)
        files = plan["target_files"]
        need(raw == d.encode(plan) + b"\n" and d.sha(raw) == t["plan_sha256"] and set(files) == FILES
             and all(digest(value) for value in files.values()) and files["owner.plist"] == files["login.plist"]
             and digest(plan["predecessor_sha256"]))
        expected = dict(kind="shiba/native-owner-offline-plan/v1", delivery_sha256=d.sha(envelope),
                        target_files=files, target_helper=packet["owner"]["shared_helper_sha256"],
                        previous_helper=d.PRIOR["shared_helper_sha256"], predecessor_sha256=plan["predecessor_sha256"],
                        approval_review=APPROVAL, compatibility=COMPAT, controls=CONTROLS,
                        request_sha256=t["request_sha256"], rollback_execution_authorized=False)
        need(d.encode(plan) == d.encode(expected))
        auth = self.read("activation-request.json")
        start = dt.datetime.fromisoformat(auth["issued_at"])
        end = dt.datetime.fromisoformat(auth["expires_at"])
        need(issued <= start <= now() < end <= dt.datetime.fromisoformat(t["expires_at"])
             and start.utcoffset() == end.utcoffset() == dt.timedelta())
        shared = {k: t[k] for k in ("scope", "operation_id", "plan_sha256")}
        shared.update(issued_at=auth["issued_at"], expires_at=auth["expires_at"])
        req = dict(shared, kind="shiba/native-owner-offline-activation-request/v1", request_sha256=t["request_sha256"],
                   authorized_by=t["authorized_by"], review_sha256=t["review_sha256"],
                   authorization_source_sha256=t["authorization_source_sha256"])
        need(d.encode(auth) == d.encode(req))
        grant = dict(shared, kind="shiba/native-owner-offline-activation/v1", rollback_execution_authorized=False,
                     authorization_sha256=d.sha(d.encode(req)))
        message = d.encode(grant)
        signature = self.sign_once(t["request_sha256"], message)
        need(now() < end)
        return d.encode(dict(payload=base64.b64encode(message).decode(), signature=base64.b64encode(signature).decode()))

    def publish(self, envelope):
        self.check_trust()
        unique(self.output, "envelope.json", envelope)


def main():
    need(sys.flags.isolated and sys.flags.dont_write_bytecode and not sys.flags.optimize
         and len(sys.argv) == 1 and Path(__file__).resolve() == CODE / "issue.py"
         and os.getuid() == os.geteuid() == os.getgid() == os.getegid() == 1000)
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for folder in (CODE, INPUT, TRUST, OUTPUT):
        need(folder.resolve(strict=True) == folder and folder.is_dir()
             and bool(os.statvfs(folder).f_flag & os.ST_RDONLY) == (folder != OUTPUT))
    need(not any(OUTPUT.iterdir()) and not any(os.path.lexists(x) for x in ("/run/docker.sock", "/var/run/docker.sock")))
    provider = Provider(load(CODE), INPUT, TRUST, OUTPUT, os.environ)
    if provider.role == "delivery":
        key = Path(os.environ.pop("SHIBA_RECEIPT_FILE"))
        meta = key.lstat()
        need(key.resolve(strict=True) == key and stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
             and meta.st_uid == os.getuid() and not meta.st_mode & 0o077 and "secretFiles" in key.parts)
        result = provider.delivery(provider.d.archive.read_bytes(key, 4096))
    else:
        result = provider.activation()
    provider.publish(result)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Shiba Owner issuance denied")
