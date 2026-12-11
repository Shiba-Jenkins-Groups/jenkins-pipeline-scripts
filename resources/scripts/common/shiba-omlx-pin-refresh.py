#!/usr/bin/env python3
"""Verify and deliver the one-time PROD oMLX 0.8.5 registration."""

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import time


JOB = "shiba-release-automation/shiba-go-ditch-api-project-prod-omlx-pin-refresh"
CONTRACT = "shiba/prod-omlx-085-pin-refresh/v1"
SOURCE = "d7eb7e12568fc06dea19c3134164670574bc7861"
PLAN = "fd5ce3d3959c708f00f3d2b287cbcdb120736e024bc72ae07695e064a651dee9"
ACTOR = "claude-code-use"
# Same Ed25519 signer and out-of-band public pin as the prior native owner delivery.
SIGNER_DOMAIN = b"shiba/prod-app-owner-artifact/v1"
SIGNER_SHA = "ca32d54f98e2d0c7b203bd1a1cffe48658eca125b37856ee801bdaec7b2e6bdc"
ED25519_PKCS8 = bytes.fromhex("302e020100300506032b657004220420")
WINDOW = 45 * 60
DOCUMENT, SIGNATURE, PUBLIC_KEY = "owner-artifact.json", "owner-artifact.sig", "owner-artifact-key.der"
ENTRYPOINT = "scripts/service-control-refresh-omlx-085.py"
FILES = {
    ENTRYPOINT: "f7acaa188fd1fd8061db5a117acfba892c28f9c61ac417e5845e718310df0ddc",
    "scripts/service-control-setup.py": "2720b855b5c79b6f6c5f62462c0b8e3394f1df5e5e1318a510d1a9c5acd674ac",
    "scripts/lib/service-control-artifact.py": "74bc76cf9cf3450ada3ef51f6c77510c595de289bf2659d0fea850d634b4a45f",
    "scripts/lib/service-consumer-admission.py": "3f8fe5ea957b43611455cfdac12206cff2e8033a3e8e4c81595920c1855133ea",
}
PINNED_EXECUTABLES = {
    "owner_sha256": (
        Path("/Applications/oMLX.app/Contents/MacOS/oMLX"),
        "0e345f12d5567e5468c417f455eda91aabcbe00c7f7b7242765ca2b325a3524a",
    ),
    "program_sha256": (
        Path("/Applications/oMLX.app/Contents/Resources/Python/cpython-3.11/bin/python3.11"),
        "9ac7c38e812d001309b9881a828a40d4a4ae38456dcc406dff11ae83cf5d0180",
    ),
}
APP_IMAGE = "localhost:9290/shiba-go-ditch-api-project/prod/1.1.58@sha256:b6066763efdc351332e666b9ee960e82fb37c2565472351e0e6f5337edd606aa"
OWNER_LABEL = "com.shiba.service-control.prod"
OWNER_RELEASE = "1.1.38-e198865a84245aa8173c6d6e385ba89dc4a6db0b"


def require(condition, code):
    if not condition:
        raise ValueError(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode()


def read_file(path, limit=1 << 20, require_private=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        before = os.fstat(src.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= limit, "invalid_artifact_file")
        if require_private:
            require(before.st_uid == os.getuid() and stat.S_IMODE(before.st_mode) == 0o600,
                    "invalid_private_file_identity")
        data = src.read(limit + 1)
        after = os.fstat(src.fileno())
    require(before.st_size == len(data) == after.st_size and before.st_ctime_ns == after.st_ctime_ns
            and os.path.samestat(before, path.lstat()), "artifact_changed_during_read")
    return data


def write_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as target:
        target.write(data)
        target.flush()
        os.fsync(target.fileno())


def run(*args, timeout=30, check=True):
    env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin",
           "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([str(arg) for arg in args], check=check, capture_output=True, env=env, timeout=timeout)


def openssl(*args):
    command = "/opt/homebrew/opt/openssl@3/bin/openssl" if sys.platform == "darwin" else "/usr/bin/openssl"
    return run(command, *args).stdout


def build_identity(build):
    require(build == JOB + "/1", "unexpected_jenkins_job_or_build")
    return {"contract": CONTRACT, "job": JOB, "build_number": 1, "source_commit": SOURCE,
            "environment": "prod", "plan_sha256": PLAN, "requested_by": ACTOR, "public_key_sha256": SIGNER_SHA,
            "app_image": APP_IMAGE}


def read_sources(root):
    require(root.is_dir() and not root.is_symlink(), "invalid_artifact_directory")
    for name in ("scripts", "scripts/lib"):
        path = root / name
        require(path.is_dir() and not path.is_symlink(), "invalid_artifact_directory")
    files = {name: read_file(root / name) for name in FILES}
    require({name: sha(data) for name, data in files.items()} == FILES, "signed_maintenance_sources_changed")
    return files


def stage_sources(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_file(path, data)


def seal(args):
    payload = build_identity(args.build)
    files = read_sources(args.candidate)
    credential = read_file(args.signing_key, limit=16384)
    require(len(credential) >= 32, "signing_credential_too_short")
    issued = int(time.time())
    payload.update(files=FILES, issued_at=issued, expires_at=issued + WINDOW)
    with tempfile.TemporaryDirectory(prefix="omlx-pin-seal-") as work:
        root = Path(work)
        key = root / "seed.der"
        document = root / DOCUMENT
        seed = hmac.digest(credential, SIGNER_DOMAIN + b"\x00ed25519-seed", "sha256")
        write_file(key, ED25519_PKCS8 + seed)
        public = openssl("pkey", "-in", key, "-inform", "DER", "-pubout", "-outform", "DER")
        require(hmac.compare_digest(sha(public), SIGNER_SHA), "release_signing_key_does_not_match_pin")
        write_file(document, canonical(payload))
        signature = openssl("pkeyutl", "-sign", "-rawin", "-inkey", key, "-keyform", "DER", "-in", document)
    require(len(signature) == 64, "invalid_signature_length")
    args.output.mkdir(mode=0o700, exist_ok=False)
    stage_sources(args.output, files)
    for name, data in ((DOCUMENT, canonical(payload)), (SIGNATURE, signature), (PUBLIC_KEY, public)):
        write_file(args.output / name, data)


def verify(args):
    identity = build_identity(args.build)
    raw = read_file(args.bundle / DOCUMENT, 16384)
    signature = read_file(args.bundle / SIGNATURE, 64)
    public = read_file(args.trusted_key, 128)
    require(hmac.compare_digest(sha(public), SIGNER_SHA) and len(signature) == 64,
            "release_public_key_or_signature_does_not_match")
    # Verify precisely the same bytes we then parse, even on a mutable workspace.
    with tempfile.TemporaryDirectory(prefix="omlx-pin-verify-") as work:
        root = Path(work)
        for name, data in ((DOCUMENT, raw), (SIGNATURE, signature), (PUBLIC_KEY, public)):
            write_file(root / name, data)
        openssl("pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", root / PUBLIC_KEY, "-keyform", "DER",
                "-in", root / DOCUMENT, "-sigfile", root / SIGNATURE)
    payload = json.loads(raw)
    require(raw == canonical(payload) and set(payload) == set(identity) | {"files", "issued_at", "expires_at"}
            and all(payload[key] == value for key, value in identity.items()) and payload["files"] == FILES,
            "unexpected_signed_scope")
    issued, expires = payload["issued_at"], payload["expires_at"]
    require(type(issued) is int and type(expires) is int and expires - issued == WINDOW
            and issued - 30 <= int(time.time()) < expires, "signed_delivery_window_invalid_or_expired")
    return payload, read_sources(args.bundle), sha(raw)


def app_runtime():
    docker = "/Applications/Docker.app/Contents/Resources/bin/docker"
    fields = "{{.Id}} {{.Image}} {{.Config.Image}} {{.State.Status}} {{.State.Health.Status}}"
    cid, image_id, image, status, health = run(
        docker, "--context", "desktop-linux", "container", "inspect", "--format", fields,
        "shiba-go-ditch-api-prod",
    ).stdout.decode().split()
    require(re.fullmatch(r"[a-f0-9]{64}", cid) and re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)
            and image == APP_IMAGE and status == "running" and health == "healthy", "unexpected_prod_app_runtime")
    return {"container_id": cid, "image_id": image_id, "image": image, "health": health}


def launched_pid(binary):
    result = run("/bin/launchctl", "print", f"gui/{os.getuid()}/{OWNER_LABEL}", check=False)
    require(result.returncode == 0, "resident_owner_launch_agent_missing")
    listing = result.stdout.decode()
    require(re.search(r"^\tprogram = " + re.escape(str(binary)) + r"$", listing, re.MULTILINE),
            "resident_owner_executable_changed")
    pid = re.search(r"^\tpid = ([1-9][0-9]*)$", listing, re.MULTILINE)
    if pid and re.search(r"^\tstate = running$", listing, re.MULTILINE):
        return int(pid[1])
    return None


def verify_registered(owner, registration):
    require(registration.pop("status") == "registered"
            and registration.pop("approved_plan_sha256") == PLAN, "registration_receipt_missing")
    after = registration.pop("after")
    # The signed plan observed the same Python inode and SHA with mode 0775.
    # If App Management needed confirmation, only that mode can have changed.
    program = registration["executables"]["program"]
    require(program["mode"] in (0o755, 0o775), "registration_observed_python_mode_invalid")
    program["mode"] = 0o775
    require(sha(canonical(registration).rstrip(b"\n")) == PLAN and set(after) ==
            {"owner.json", "registry.json", "installation.json"}, "registration_receipt_scope_changed")
    installed = {}
    for name, digest in after.items():
        raw = read_file(owner / name, require_private=True)
        require(sha(raw) == digest, "committed_registration_receipt_changed")
        installed[name] = json.loads(raw)
    for field, (path, pin) in PINNED_EXECUTABLES.items():
        require(all(installed[name]["services"]["omlx"]["mac"][field] == pin
                    for name in ("owner.json", "registry.json")), "committed_omlx_pin_mismatch")
        require(stat.S_IMODE(path.lstat().st_mode) == 0o755 and sha(read_file(path, 64 << 20)) == pin,
                "installed_omlx_executable_or_mode_mismatch")
    require(installed["installation.json"]["owner_config_sha256"] == after["owner.json"]
            and installed["installation.json"]["identity"]["registry_digest"] ==
            sha(canonical(installed["registry.json"]).rstrip(b"\n")), "committed_installation_digest_mismatch")
    return {"status": "registered", "after": after, "python_mode": "0755",
            "executable_sha256": {field: pin for field, (_, pin) in PINNED_EXECUTABLES.items()}}


def wait_for_owner(binary):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        pid = launched_pid(binary)
        if pid:
            listener = run("/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-iTCP:8120",
                           "-sTCP:LISTEN", "-Fpn", check=False)
            if listener.returncode == 0 and f"p{pid}".encode() in listener.stdout.splitlines() \
                    and b"n127.0.0.1:8120" in listener.stdout.splitlines():
                status = run(binary, "client", "--environment", "prod", "--service", "recognition", "--action",
                             "status", check=False, timeout=12)
                if status.returncode == 0:
                    response = json.loads(status.stdout)["response"]
                    services = response["services"]
                    require(response["schema_version"] == 1 and response["kind"] == "status" and len(services) == 1
                            and services[0]["id"] == "recognition" and services[0]["environment"] == "prod",
                            "unexpected_authenticated_status")
                    if launched_pid(binary) == pid:
                        return {"label": OWNER_LABEL, "pid": pid, "listener": "127.0.0.1:8120",
                                "authenticated_status": True}
        time.sleep(2)
    raise ValueError("resident_owner_online_not_confirmed")


def apply(args):
    payload, files, handoff_sha = verify(args)
    receipt = {**build_identity(args.build), "handoff_sha256": handoff_sha, "status": "FAILED", "phase": "preflight"}
    result = 1
    try:
        require(sys.platform == "darwin" and platform.machine() == "arm64" and os.getuid() != 0,
                "native_prod_owner_required")
        root = Path.home() / "Library/Application Support/ShibaServiceControl"
        binary = root / "releases" / OWNER_RELEASE / "owner-darwin-arm64"
        owner = root / "prod"
        names = ("owner.json", "registry.json", "installation.json")
        before = {name: sha(read_file(owner / name, require_private=True)) for name in names}
        original_executable = sha(read_file(binary, 64 << 20))
        require(launched_pid(binary) is None, "resident_owner_already_active")
        receipt["app"] = app_runtime()
        receipt["phase"] = "registration"
        require(time.time() < payload["expires_at"], "signed_delivery_window_invalid_or_expired")
        with tempfile.TemporaryDirectory(prefix="omlx-pin-apply-") as work:
            work = Path(work)
            stage_sources(work, files)
            operation = run("/usr/bin/python3", "-I", "-B", work / ENTRYPOINT, "apply",
                            "--expected-plan-sha256", PLAN, check=False, timeout=120)
        if operation.returncode == 42:
            require(not operation.stdout and operation.stderr.strip() ==
                    b"omlx-085-pin-refresh: python_app_management_permission_required",
                    "unexpected_app_management_exit")
            key = f"mac:{os.getuid()}:{PINNED_EXECUTABLES['owner_sha256'][0]}"
            resource = root / "resource-locks" / (sha(key.encode()) + ".pending")
            fences = (resource, owner / "owner-upgrade.pending.json", owner / "omlx.lifecycle.pending")
            require(not any(os.path.lexists(path) for path in fences)
                    and all(sha(read_file(owner / name, require_private=True)) == digest
                            for name, digest in before.items())
                    and app_runtime() == receipt["app"], "unconfirmed_permission_only_exit")
            receipt.update(status="WAITING_APP_MANAGEMENT", code="python_app_management_permission_required")
            result = 42
        else:
            if operation.returncode:
                known_error = re.fullmatch(rb"omlx-085-pin-refresh: ([a-zA-Z_]{2,100})\n?", operation.stderr)
                raise ValueError(known_error[1].decode() if known_error else "registration_command_failed")
            receipt["registration"] = verify_registered(owner, json.loads(operation.stdout))
            receipt["phase"] = "owner_readiness"
            receipt["owner"] = wait_for_owner(binary)
            require(sha(read_file(binary, 64 << 20)) == original_executable and app_runtime() == receipt["app"],
                    "resident_owner_or_app_runtime_changed")
            receipt.update(status="SUCCESS", phase="complete")
            result = 0
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as error:
        receipt["code"] = str(error) if type(error) is ValueError else type(error).__name__
    write_file(args.output, canonical(receipt))
    print(receipt["status"] + " " + receipt["phase"] + " " + receipt.get("code", "registered_and_online"))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    signer = commands.add_parser("seal")
    signer.add_argument("--candidate", type=Path, required=True)
    signer.add_argument("--signing-key", type=Path, required=True)
    signer.add_argument("--output", type=Path, required=True)
    for name in ("verify", "apply"):
        command = commands.add_parser(name)
        command.add_argument("--bundle", type=Path, required=True)
        command.add_argument("--trusted-key", type=Path, required=True)
        if name == "apply":
            command.add_argument("--output", type=Path, required=True)
    for command in commands.choices.values():
        command.add_argument("--build", required=True)
    args = parser.parse_args()
    try:
        if args.action == "seal":
            seal(args)
        elif args.action == "verify":
            verify(args)
        else:
            return apply(args)
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as error:
        code = str(error) if type(error) is ValueError else type(error).__name__
        print(f"oMLX registration delivery rejected: {code}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
