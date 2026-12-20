#!/usr/bin/env python3
"""Trusted macOS runner: signed request -> locked owner-runtime deploy -> receipt.

No agent/terminal is to invoke this against a live environment. The centrally
managed Jenkins deployment job owns this entry point and its final verification.
SQLite is never opened by this host process.
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import urllib.request

spec = importlib.util.spec_from_file_location("release_promotion", Path(__file__).with_name("release-promotion.py"))
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)
gate, require = control.gate, control.require
PROJECT = "shiba-goditch-prod"
DB_DESTINATION = "/app/data/db/app"
SHA256 = re.compile(r"[0-9a-f]{64}")
DEPLOY_CONTRACT_PATH = "scripts/prod-deploy-contract"
OWNER_STARTUP_CONTRACT = "owner-startup-verification-v1"
ROLLBACK_REVIEW = "app-provisional-rollback-review"
ROLLBACK_EXECUTION = "app-provisional-rollback"
APP_ADMISSION_ENV = {"SHIBA_SERVICE_CONTROL_ADMISSION_FILE", "SHIBA_SERVICE_CONTROL_ADMISSION_FDS", "SHIBA_SERVICE_CONTROL_JOB_ID",
                     "SHIBA_SERVICE_CONTROL_CONSUMER_ID", "SHIBA_SERVICE_CONTROL_REEXEC_CONSUMER"}


def failed_recovery_identity(request, key):
    """A separately signed retry names one original, non-recursive failure."""
    recovery = request["recovery"]
    require(isinstance(recovery, dict) and set(recovery) == {
        "kind", "attempt_id", "coordinator_build", "owner_build", "authorized_by", "failed_receipt"},
        "invalid deployment recovery contract")
    require(recovery["kind"] == "failed-deployment-retry", "invalid deployment recovery kind")
    require(isinstance(recovery["attempt_id"], str) and re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", recovery["attempt_id"]),
        "invalid canonical recovery attempt UUID")
    require(all(type(recovery[field]) is int and recovery[field] > 0
                for field in ("coordinator_build", "owner_build")), "invalid failed build coordinates")
    author = recovery["authorized_by"]
    require(isinstance(author, str) and author == author.strip() and 0 < len(author) <= 256
            and all(ord(char) >= 32 and ord(char) != 127 for char in author),
            "missing valid deployment recovery authorization")
    signed = recovery["failed_receipt"]
    require(isinstance(signed, dict) and set(signed) == {"payload", "signature"}
            and isinstance(signed["payload"], dict) and isinstance(signed["signature"], str)
            and SHA256.fullmatch(signed["signature"]), "invalid signed failed deployment receipt")
    failed = control.verify(signed, key)
    require(type(failed.get("schema_version")) is int and failed["schema_version"] == 1
            and failed.get("kind") == "runtime-deployment"
            and failed.get("status") == "FAILED" and failed.get("product") == gate.PRODUCT,
            "recovery requires an original signed FAILED deployment")
    require(all(failed.get(field) == request[field] for field in ("commit", "version", "digest")),
            "failed deployment identity mismatch")
    require("recovery" not in failed and "failed_receipt_sha256" not in failed,
            "recursive deployment recovery is forbidden")
    require(isinstance(failed.get("request_sha256"), str) and SHA256.fullmatch(failed["request_sha256"])
            and isinstance(failed.get("previous_container_id"), str) and SHA256.fullmatch(failed["previous_container_id"])
            and isinstance(failed.get("previous_image_id"), str) and gate.DIGEST.fullmatch(failed["previous_image_id"]),
            "failed deployment lacks exact original identities")
    require(failed.get("new_backup_and_migration_files") == [] and failed.get("automatic_rollback") is False,
            "failed deployment has mutation evidence requiring manual reconciliation")
    require("bootstrap_candidate" not in failed and "provisional_app_binding" not in failed,
            "failed phased deployment requires reconciliation of the provisional App binding")
    return failed


def qualify_rollback_backup(failed, backup):
    require(isinstance(backup, dict) and set(backup) == {"path", "sha256", "verification_evidence_sha256"}
            and all(isinstance(backup.get(name), str) and SHA256.fullmatch(backup[name])
                    for name in ("sha256", "verification_evidence_sha256")), "missing reviewed rollback backup evidence")
    saved = failed.get("new_backup_and_migration_files")
    root = Path(failed.get("backup_directory", ""))
    path = Path(backup["path"])
    require(isinstance(saved, list) and backup["path"] in saved and root.is_absolute()
            and root.parts[-3:] == ("data", "backups", "prod-predeploy") and root.resolve(strict=True) == root
            and path.parent == root and str(path) == backup["path"]
            and re.fullmatch(r"(?:prod-predeploy|migration)-[0-9]{8}-[0-9]{6}\.db", path.name),
            "rollback backup is not an exact exported predeploy snapshot from this attempt")
    # The owner has already exported and verified this inactive snapshot. Read
    # its bytes only to bind the signed review to the preserved artifact.
    digest = hashlib.sha256()
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as snapshot:
            before = os.fstat(snapshot.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size > 0,
                    "rollback backup is not a nonempty regular snapshot")
            while block := snapshot.read(1024 * 1024):
                digest.update(block)
            after = os.fstat(snapshot.fileno())
            named = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            versions = {(info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
                         info.st_mtime_ns, info.st_ctime_ns) for info in (before, after, named)}
            require(len(versions) == 1 and digest.hexdigest() == backup["sha256"],
                    "reviewed rollback backup changed")
    finally:
        os.close(directory)


def qualify_provisional_rollback(signed, key, now):
    """Validate the signed review and snapshot bytes without rechecking the live writer."""
    review = control.verify(signed, key)
    require(isinstance(review, dict) and set(review) == {"schema_version", "kind", "product", "created_at", "expires_at",
            "authorized_by", "failed_receipt", "previous_receipt", "migration", "writer", "backup"}
            and type(review["schema_version"]) is int and review["schema_version"] == 1
            and review["kind"] == ROLLBACK_REVIEW and review["product"] == gate.PRODUCT,
            "wrong phased rollback review authorization")
    author = review["authorized_by"]
    require(isinstance(author, str) and author == author.strip() and 0 < len(author) <= 256 and author.isprintable(),
            "missing phased rollback reviewer")
    issued, expires = gate.timestamp(review["created_at"]), gate.timestamp(review["expires_at"])
    require(issued <= now < expires and 0 < (expires - issued).total_seconds() <= 900, "expired phased rollback review")
    failed = control.verify(review["failed_receipt"], key)
    previous = control.verify(review["previous_receipt"], key)
    require(all(receipt.get("schema_version") == 1 and receipt.get("kind") == "runtime-deployment"
                and receipt.get("status") == status and receipt.get("product") == gate.PRODUCT
                and receipt.get("automatic_rollback") is False
                and gate.SHA.fullmatch(receipt.get("commit", "")) and gate.DIGEST.fullmatch(receipt.get("digest", ""))
                and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", receipt.get("version", ""))
                for receipt, status in ((failed, "FAILED"), (previous, "SUCCESS"))),
            "signed failed and prior successful App receipts required")
    require(failed.get("deployment_contract") == OWNER_STARTUP_CONTRACT and failed.get("deployment_phase") == "finalize"
            and failed.get("mutation_may_have_started") is True and not failed.get("observed")
            and failed["commit"] != previous["commit"] and failed["digest"] != previous["digest"],
            "rollback review only covers a failed provisional health phase before persistence")
    require(gate.timestamp(previous["finished_at"]) <= gate.timestamp(failed["started_at"])
            <= gate.timestamp(failed["finished_at"]) <= issued, "rollback receipts are out of order")
    prior = previous.get("observed", {})
    candidate = failed.get("bootstrap_candidate", {})
    for identity, receipt in ((prior, previous), (candidate, failed)):
        require(isinstance(identity, dict) and identity.get("compose_project") == PROJECT
                and SHA256.fullmatch(identity.get("container_id", "")) and gate.DIGEST.fullmatch(identity.get("image_id", ""))
                and all(identity.get(name) == receipt[name] for name in ("commit", "version", "digest")),
                "rollback identities differ from their signed receipts")
    require(prior.get("heartbeat") == 200 and "heartbeat" not in candidate
            and prior["container_id"] == failed.get("previous_container_id")
            and prior["image_id"] == failed.get("previous_image_id")
            and prior["container_id"] != candidate["container_id"], "original App is not the exact prior healthy runtime")
    binding = failed.get("provisional_app_binding", {})
    require(isinstance(binding, dict) and binding.get("kind") == "active-app-binding" and binding.get("status") == "provisional"
            and binding.get("binding_committed") is True and binding.get("admission_released") is False
            and re.fullmatch(r"[0-9a-f]{32}", binding.get("transaction_id", ""))
            and all(binding.get(name) == candidate[name] for name in ("container_id", "image_id")),
            "rollback requires a preserved exact provisional App binding")
    migration = review["migration"]
    require(isinstance(migration, dict) and set(migration) == {"disposition", "evidence_sha256"}
            and migration["disposition"] == "prior-image-compatible"
            and SHA256.fullmatch(migration.get("evidence_sha256", "")), "migration compatibility with the prior App is unproven")
    writer = review["writer"]
    require(isinstance(writer, dict) and set(writer) == {"engine_id", "container_id", "status", "evidence_sha256"}
            and writer["status"] == "exclusive-candidate" and writer["container_id"] == candidate["container_id"]
            and isinstance(writer["engine_id"], str) and writer["engine_id"] and writer["engine_id"] == failed.get("target_engine_id")
            and SHA256.fullmatch(writer.get("evidence_sha256", "")), "exclusive writer for the exact failed candidate is unproven")
    qualify_rollback_backup(failed, review["backup"])
    return {"schema_version": 1, "kind": "app-provisional-rollback-qualification", "product": gate.PRODUCT,
            "status": "REVIEW_QUALIFIED", "runtime_changed": False, "automatic_rollback": False,
            "transaction_id": binding["transaction_id"], "review_sha256": hashlib.sha256(gate.canonical(signed)).hexdigest(),
            "previous": prior, "candidate": candidate, "backup": review["backup"], "qualified_at": now.isoformat(),
            "reviewed_migration": migration, "reviewed_writer": writer,
            "follow_up": "Recheck the signed scope at a separately authorized native rollback entry before any mutation"}


def request_identity(signed, key, now):
    request = control.verify(signed, key)
    if request.get("schema_version") == 3:
        spec = importlib.util.spec_from_file_location("published_rebuild", Path(__file__).with_name("release-rebuild.py"))
        rebuild = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rebuild)
        return rebuild.validate_identity(request, key, now)
    require(request.get("schema_version") == 2 and request.get("kind") == "deployment"
            and request.get("product") == gate.PRODUCT, "wrong deployment request")
    require(gate.SHA.fullmatch(request.get("commit", "")) and gate.DIGEST.fullmatch(request.get("digest", "")),
            "invalid deployment identity")
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", request.get("version", "")), "invalid deployment version")
    expected = f"localhost:9290/{gate.PRODUCT}/prod/{request['version']}@{request['digest']}"
    require(request.get("image") == expected, "unexpected immutable image repository")
    require(request.get("prod_job") == gate.PRODUCT + "/prod" and type(request.get("prod_build")) is int
            and request["prod_build"] > 0, "invalid PROD build coordinate")
    issued, expires = gate.timestamp(request["created_at"]), gate.timestamp(request["expires_at"])
    require(issued <= now < expires and 0 < (expires - issued).total_seconds() <= 900, "expired deployment request")
    promotion = control.verify(request["promotion"], key)
    require(promotion.get("kind") == "promotion" and promotion.get("status") == "MERGED"
            and promotion.get("product") == gate.PRODUCT and promotion.get("merge_commit") == request["commit"]
            and promotion.get("version") == request["version"], "missing matching promotion receipt")
    require(promotion.get("develop_job") == gate.PRODUCT + "/develop"
            and gate.SHA.fullmatch(promotion.get("source_commit", "")), "invalid develop provenance")
    require(request.get("decision", {}).get("decision") in {"PASS", "APPROVED_EXCEPTION"}, "deployment not authorized")
    final = control.verify(request['finalization'], key)
    require(final.get('kind') == 'finalization' and final.get('status') == 'SUCCESS' and final.get('product') == gate.PRODUCT
            and final.get('commit') == request['commit'] and final.get('digest') == request['digest']
            and final.get('version') == request['version'] and final.get('evidence_sha256') == request['evidence_sha256'],
            'deployment requires matching verified finalization')
    if 'preclaim_135' in request:
        spec = importlib.util.spec_from_file_location('preclaim', Path(__file__).with_name('release-preclaim-135.py'))
        preclaim = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(preclaim)
        preclaim.validate_owner(signed, key, now)
    if "retry_136" in request:
        spec = importlib.util.spec_from_file_location("retry136", Path(__file__).with_name("release-retry-136.py"))
        retry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(retry)
        retry.validate_owner(signed, key, now)
    if "recovery" in request:
        failed_recovery_identity(request, key)
    return request


def preserve_failed_attempt(state, commit, signed):
    """Called only under both owner locks, before replacing the current claim.

    No overwrite or reconciliation of an existing archive is automatic. Even a
    matching archive may be evidence of an interrupted previous recovery.
    """
    data = gate.canonical(signed)
    digest = hashlib.sha256(data).hexdigest()
    root_fd = os.open(state.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            os.mkdir("attempts", mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        directory = os.open("attempts", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        try:
            info = os.fstat(directory)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
                    "failed attempt archive directory is not private and owned")
            try:
                fd = os.open(f"{commit}-{digest}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=directory)
            except FileExistsError:
                raise gate.InvalidEvidence("failed attempt archive already exists; reconcile interrupted recovery")
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)
            os.fsync(root_fd)
        finally:
            os.close(directory)
    finally:
        os.close(root_fd)
    return digest


def run(command, **kwargs):
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, **kwargs)
    require(result.returncode == 0, "runtime command failed: " + command[0])
    return result.stdout.strip()


def docker_json(*args):
    return json.loads(run(["docker", *args]))


def environment(container):
    result = {}
    for entry in container["Config"]["Env"]:
        name, value = entry.split("=", 1)
        require(name not in result, "duplicate container environment")
        result[name] = value
    return result


def target_container(containers, runtime, *, require_running=True):
    matches = [c for c in containers if c["Config"].get("Labels", {}).get("com.docker.compose.project") == PROJECT
               and c["Config"]["Labels"].get("com.docker.compose.service") == "app"]
    require(len(matches) == 1, "PROD app owner missing or ambiguous; cold start is not automatic")
    target = matches[0]
    if require_running:
        require(target["State"].get("Running") is True, "PROD app is not running; recovery requires authorization")
    values = environment(target)
    require(values.get("APP_ENV") == "prod" and values.get("STORAGE_BUCKET") == "shiba-prod", "wrong runtime environment")
    db = (runtime / "data/db/app").resolve()
    mounts = [m for m in target.get("Mounts", []) if m["Destination"] == DB_DESTINATION]
    require(len(mounts) == 1 and mounts[0].get("Type") == "bind" and mounts[0].get("RW") is True
            and Path(mounts[0]["Source"]).resolve() == db, "PROD database mount mismatch")
    for other in containers:
        if other["Id"] == target["Id"] or not other["State"].get("Running"):
            continue
        for mount in other.get("Mounts", []):
            if mount.get("Type") == "bind":
                source = Path(mount["Source"]).resolve()
                require(not (db.is_relative_to(source) or source.is_relative_to(db)), "another container shares PROD database tree")
    return target



def missing_runtime(containers, runtime):
    """只允許已授權的災難恢復；保留原 DB，拒絕任何殘留 owner 或其他 writer。"""
    require(not any(c["Config"].get("Labels", {}).get("com.docker.compose.project") == PROJECT
                    and c["Config"]["Labels"].get("com.docker.compose.service") == "app" for c in containers),
            "disaster rebuild requires missing PROD runtime; existing owner must be reconciled")
    db = (runtime / "data/db/app").resolve()
    main = db / "shiba-go-ditch-api.db"
    require(main.is_file() and not main.is_symlink() and main.stat().st_size > 0,
            "original PROD DB missing; refusing empty bootstrap")
    for container in containers:
        if not container["State"].get("Running"):
            continue
        for mount in container.get("Mounts", []):
            if mount.get("Type") == "bind":
                path = Path(mount["Source"]).resolve()
                require(not (db.is_relative_to(path) or path.is_relative_to(db)),
                        "another container owns the PROD database tree")
    return {"Id": None, "Image": None}


def containers():
    ids = run(["docker", "ps", "-aq"]).splitlines()
    require(ids, "Docker has no runtime containers")
    return docker_json("inspect", *ids)


def image_identity(request):
    images = docker_json("image", "inspect", request["image"])
    require(len(images) == 1, "candidate image unavailable; no implicit pull/rebuild")
    image = images[0]
    require(request["image"] in image.get("RepoDigests", []), "candidate registry digest mismatch")
    labels = image["Config"].get("Labels", {})
    require(labels.get("org.opencontainers.image.revision") == request["commit"]
            and labels.get("app.version") == request["version"] and labels.get("app.branch") == "prod"
            and labels.get("app.name") == gate.PRODUCT, "candidate image metadata mismatch")
    for proof in ('preclaim_135', 'retry_136'):
        if proof in request:
            require(image['Id'] == request[proof]['payload']['image_id'], 'different published OCI config')
    return image["Id"]


def no_host_writer(runtime):
    # Inventory open file descriptors only. Never sqlite3/open/read the live DB.
    directory = runtime / "data/db/app"
    require(directory.is_dir(), "PROD DB directory missing")
    result = subprocess.run(["lsof", "-Fpc", "+D", str(directory)], capture_output=True, text=True, timeout=30)
    require(result.returncode in {0, 1} and not result.stderr.strip(), "host file-owner inventory unavailable")
    if result.returncode == 1 and not result.stdout.strip():
        return
    pids = [line[1:] for line in result.stdout.splitlines() if line.startswith("p")]
    require(pids and all(pid.isdigit() for pid in pids), "host file-owner inventory incomplete")
    # Docker Desktop's backend and VM process necessarily hold bind-mounted DB
    # files on behalf of the one validated Docker locking domain. They are not
    # independent host SQLite clients. Every other host process still blocks.
    docker_owners = {
        "/Applications/Docker.app/Contents/MacOS/com.docker.backend",
        "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/"
        "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine",
    }
    for pid in pids:
        owner = subprocess.run(["ps", "-ww", "-p", pid, "-o", "command="],
                               capture_output=True, text=True, timeout=5)
        require(owner.returncode == 0 and owner.stdout.strip() and not owner.stderr.strip(),
                "host file-owner identity unavailable")
        executable = owner.stdout.strip().split()[0]
        require(executable in docker_owners, "host process has PROD DB tree open")


def final_identity(request, image_id, runtime, *, require_health=True, expected_container=None, require_running=True):
    target = target_container(containers(), runtime, require_running=require_running)
    if expected_container is not None:
        require(target["Id"] == expected_container, "runtime container changed after provisional App binding")
    values = environment(target)
    require(target["Image"] == image_id and image_identity(request) == image_id, "runtime image ID/digest mismatch")
    require(values.get("APP_VERSION") == request["version"] and values.get("BRANCH") == "prod", "runtime version mismatch")
    ports = target["NetworkSettings"]["Ports"].get("8090/tcp")
    require(ports == [{"HostIp": "127.0.0.1", "HostPort": "8090"}], "runtime port mapping mismatch")
    observed = {"container_id": target["Id"], "image_id": image_id, "commit": request["commit"],
                "version": request["version"], "digest": request["digest"], "compose_project": PROJECT,
                "database_access": "Docker owner locking domain; host file-owner inventory only"}
    if require_health:
        require(target["State"].get("Health", {}).get("Status") == "healthy", "runtime Docker health is not healthy")
        with urllib.request.urlopen("http://127.0.0.1:8090/api/heartbeat", timeout=5) as response:
            require(response.status == 200, "runtime heartbeat failed")
            response.read(65536)
        observed["heartbeat"] = 200
    return observed


def uses_owner_startup_contract(source, commit):
    entry = control.git(source, "ls-tree", commit, "--", DEPLOY_CONTRACT_PATH)
    if not entry:
        return False
    require(re.fullmatch(r"100644 blob [0-9a-f]{40}\t" + re.escape(DEPLOY_CONTRACT_PATH), entry),
            "invalid signed deployment contract in source tree")
    marker = subprocess.run(["git", "show", f"{commit}:{DEPLOY_CONTRACT_PATH}"], cwd=source,
                            capture_output=True, timeout=15)
    require(marker.returncode == 0 and marker.stdout == (OWNER_STARTUP_CONTRACT + "\n").encode(),
            "unsupported signed deployment contract")
    return True


def deploy_command(request, source, env, inherited, timeout=1800):
    result = subprocess.run(["bash", "scripts/deploy.sh", "prod", "deploy", request["image"]],
                            cwd=source, env=env, pass_fds=inherited, timeout=timeout)
    require(result.returncode == 0, "controlled deploy failed; no automatic rollback")


def wait_final_identity(request, image_id, runtime):
    # Bounded read-only retries allow the legacy image HEALTHCHECK to settle.
    deadline = time.monotonic() + 90
    while True:
        try:
            return final_identity(request, image_id, runtime)
        except (gate.InvalidEvidence, OSError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(3)


def app_binding_class():
    spec = importlib.util.spec_from_file_location(
        "app_binding", Path(__file__).with_name("release-app-binding.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.AppBinding


def begin_app_binding(request, runtime, lifecycle_fd):
    return app_binding_class().begin(request, runtime, lifecycle_fd)


def owner_env(request, runtime, fd):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RELEASE_", "RECEIPT_", "APPROVAL_", "JENKINS_API_"))
           and k not in {"SHIBA_DEPLOY_PHASE", "SHIBA_DEPLOY_EXPECTED_CONTAINER", "SHIBA_ROLLBACK_SOURCE_COMMIT"}}
    return dict(env, SHIBA_CONTROLLED_DEPLOY="true", SHIBA_RUNTIME_ROOT=str(runtime),
                SHIBA_EXPECTED_COMMIT=request["commit"], SHIBA_EXPECTED_VERSION=request["version"],
                SHIBA_LIFECYCLE_LOCK_FD=str(fd), PYTHONDONTWRITEBYTECODE="1")


def retained_image(previous, runtime, state, key, engine_id):
    """Bind retained rollback bytes to the prior successful receipt and the live App."""
    require(run(["docker", "info", "--format", "{{.ID}}"]) == engine_id and engine_id,
            "retained image engine mismatch")
    require(previous["State"].get("Health", {}).get("Status") == "healthy"
            and SHA256.fullmatch(previous["Id"]) and gate.DIGEST.fullmatch(previous["Image"]),
            "prior runtime is not healthy or immutable")
    images = docker_json("image", "inspect", previous["Image"])
    require(len(images) == 1 and images[0]["Id"] == previous["Image"], "prior image unavailable")
    commit = images[0]["Config"]["Labels"]["org.opencontainers.image.revision"]
    require(gate.SHA.fullmatch(commit) and state.exists(commit), "prior deployment receipt missing")
    prior = control.verify(state.read(commit), key)
    observed = prior["observed"]
    require(prior["kind"] == "runtime-deployment" and prior["status"] == "SUCCESS"
            and prior["product"] == gate.PRODUCT and prior["commit"] == commit
            and prior.get("target_engine_id", engine_id) == engine_id
            and observed["container_id"] == previous["Id"] and observed["image_id"] == previous["Image"]
            and observed["compose_project"] == PROJECT and observed["heartbeat"] == 200
            and all(prior[k] == observed[k] for k in ("commit", "version", "digest"))
            and gate.DIGEST.fullmatch(prior["digest"]) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", prior["version"]),
            "retained image differs from prior signed deployment")
    image = f"localhost:9290/{gate.PRODUCT}/prod/{prior['version']}@{prior['digest']}"
    require_rollback_app_ref(runtime, image)
    require(image_identity(dict(prior, image=image)) == previous["Image"], "prior image changed")
    return dict(container_id=previous["Id"], image_id=previous["Image"], image=image, commit=commit)


def verify_preload(receipt, signed, key, image_id, previous, runtime, state, engine_id):
    proof = control.verify(receipt, key)
    request = request_identity(signed, key, dt.datetime.now(dt.timezone.utc))
    require(request["schema_version"] == 2 and ("recovery" not in request or "retry_136" in request) and "mode" not in request
            and proof["schema_version"] == 1 and proof["kind"] == "owner-image-preload"
            and proof["status"] == "SUCCESS" and proof["action"] in ("pulled", "reused")
            and proof["product"] == gate.PRODUCT and proof["target_engine_id"] == engine_id
            and proof["library_revision"] == request["library_revision"]
            and proof["request_sha256"] == hashlib.sha256(gate.canonical(signed)).hexdigest()
            and proof["image"] == request["image"] and proof["image_id"] == image_id
            and image_id != previous["Image"]
            and gate.timestamp(request["created_at"]) <= gate.timestamp(proof["verified_at"]) <= dt.datetime.now(dt.timezone.utc)
            and proof["previous"] == retained_image(previous, runtime, state, key, engine_id),
            "invalid or stale signed image preload receipt")


def execute(signed, key, source, runtime, state, engine_id, now, output, *, preload=None):
    request = request_identity(signed, key, now)
    if 'preclaim_135' in request or 'retry_136' in request:
        require(preload is not None, 'published #271 requires a signed image preload')
    require(sys.platform == "darwin", "runtime runner must be on the configured macOS owner host")
    require(runtime.is_absolute() and runtime.resolve() == runtime and runtime.is_dir(), "invalid fixed runtime root")
    require((runtime / ".env.prod").is_file(), "PROD runtime env file missing")
    require(control.git(source, "remote", "get-url", "origin") == control.REMOTE, "deployment source remote mismatch")
    require(control.git(source, "rev-parse", "HEAD") == request["commit"]
            and not control.git(source, "status", "--porcelain"), "deployment source checkout mismatch or dirty")
    startup_contract = uses_owner_startup_contract(source, request["commit"])
    require(run(["docker", "info", "--format", "{{.ID}}"] ) == engine_id and engine_id, "Docker engine identity mismatch")
    lock_dir = runtime / "data/locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_dir / "prod.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    binding = None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise gate.InvalidEvidence("PROD lifecycle lock is busy")
        with state.lock():
            recovering = "recovery" in request
            rebuilding = request.get("mode") == "published-prod-disaster-rebuild"
            state_key = request["commit"]
            if rebuilding:
                require(request["target_engine_id"] == engine_id, "restored engine differs from signed authorization")
                require(state.exists(request["commit"]), "original successful PROD deployment state missing")
                original = control.verify(state.read(request["commit"]), key)
                published = control.verify(request["published"]["finalization"], key)
                require(original.get("kind") == "runtime-deployment" and original.get("status") == "SUCCESS"
                        and original.get("product") == gate.PRODUCT and original.get("commit") == request["commit"]
                        and original.get("version") == request["version"] and original.get("digest") == published["digest"],
                        "original successful deployment does not match published provenance")
                # 同一 engine／commit 只允許一次災難恢復；不覆寫先前正式部署或失敗紀錄。
                state_key = hashlib.sha256((request["commit"] + ":disaster:" + engine_id).encode()).hexdigest()[:40]
                require(not state.exists(state_key), "disaster restore already claimed; inspect receipt before retry")
            elif recovering:
                require(state.exists(request["commit"]), "failed deployment state missing; recovery is not a fresh claim")
                existing = state.read(request["commit"])
                control.verify(existing, key)
                require(gate.canonical(existing) == gate.canonical(request["recovery"]["failed_receipt"]),
                        "failed deployment state changed; recovery already claimed or ambiguous")
                failed = failed_recovery_identity(request, key)
            else:
                require(not state.exists(request["commit"]), "deployment already claimed; inspect receipt before any retry")
            develop, prod = control.heads(source)
            require(prod == request["commit"], "prod branch advanced after promotion")
            if recovering:
                require(develop == request["promotion"]["payload"]["source_commit"],
                        "develop candidate advanced after failed deployment")
            # Same runtime lock covers classification, deploy and final verification.
            previous = missing_runtime(containers(), runtime) if rebuilding else target_container(containers(), runtime)
            no_host_writer(runtime)
            image_id = image_identity(request)
            if preload is not None:
                verify_preload(preload, signed, key, image_id, previous, runtime, state, engine_id)
            if startup_contract:
                require(previous["Image"] != image_id, "phased deployment candidate is already active; reconcile before deployment")
            if recovering:
                require(previous["Id"] == failed["previous_container_id"]
                        and previous["Image"] == failed["previous_image_id"]
                        and previous["State"].get("Health", {}).get("Status") == "healthy",
                        "failed deployment previous runtime changed or unhealthy")
                require(previous["Image"] != image_id, "recovery candidate is already active")
            request_identity(signed, key, dt.datetime.now(dt.timezone.utc))
            # This trusted, CI-delivered transaction owns admission descriptors
            # across the unchanged source's recursive deploy entry and then
            # hands only the App Docker identity to the installed native owner.
            # Legacy installations without global admission return None.
            admitted_pair = None
            if request["version"] == "1.1.64" or request.get("promotion", {}).get("payload", {}).get("source_commit") == (
                    "6ea3458a48b18f6757044bc3261b3b31ecad98f6"):
                require(startup_contract and preload is not None and not recovering and not rebuilding,
                        "offline Owner requires normal verified preload")
                spec = importlib.util.spec_from_file_location(
                    "offline_admission", Path(__file__).with_name("release-omlx-admission.py"))
                offline = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(offline)
                admitted_pair = offline.admit(signed, runtime, previous)
                request_identity(signed, key, dt.datetime.now(dt.timezone.utc))
            binding = begin_app_binding(request, runtime, fd)
            require(not startup_contract or binding is not None, "owner startup deployment contract requires managed App binding")
            request_identity(signed, key, dt.datetime.now(dt.timezone.utc))
            record = {"schema_version": 1, "kind": "runtime-deployment", "product": gate.PRODUCT,
                      "status": "CLAIMED", "request_sha256": hashlib.sha256(gate.canonical(signed)).hexdigest(),
                      "commit": request["commit"], "version": request["version"], "digest": request["digest"],
                      "previous_container_id": previous["Id"], "previous_image_id": previous["Image"],
                      "started_at": now.isoformat(), "automatic_rollback": False}
            if preload is not None:
                record["image_preload_sha256"] = hashlib.sha256(gate.canonical(preload)).hexdigest()
            backup_root = runtime / "data/backups/prod-predeploy"
            before = {p.name for p in backup_root.iterdir()} if backup_root.is_dir() else set()
            record.update(library_revision=request.get("library_revision"), deployment_script_revision=request["commit"],
                          deploy_journal=str(runtime / "data/logs/prod-deploy-journal.log"), backup_directory=str(backup_root))
            if recovering:
                failed_hash = preserve_failed_attempt(state, request["commit"], existing)
                record.update(recovery=request["recovery"], failed_receipt_sha256=failed_hash)
            if rebuilding:
                record.update(mode=request["mode"], target_engine_id=engine_id,
                              original_deployment_sha256=hashlib.sha256(gate.canonical(state.read(request["commit"]))).hexdigest(),
                              prod_build=request["prod_build"], state_key=state_key)
            if startup_contract:
                record.update(deployment_contract=OWNER_STARTUP_CONTRACT, deployment_phase="bootstrap", target_engine_id=engine_id)
            state.write(state_key, control.sign(record, key))
            try:
                env = owner_env(request, runtime, fd)
                deploy_env = env
                inherited = (fd,)
                if binding is not None:
                    deploy_env = binding.env_for_deploy(env)
                    inherited = binding.pass_fds()
                if startup_contract:
                    deadline = time.monotonic() + 1800
                    deploy_command(request, source, dict(deploy_env, SHIBA_DEPLOY_PHASE="bootstrap"), inherited)
                    record["deployment_phase"] = "verify-bootstrap"
                    candidate = final_identity(request, image_id, runtime, require_health=False)
                    container_id = candidate["container_id"]
                    require(SHA256.fullmatch(container_id), "bootstrap requires an exact candidate container ID")
                    record["bootstrap_candidate"] = candidate
                    require(container_id != previous["Id"], "bootstrap did not replace the previous App container")
                    record["deployment_phase"] = "activate-provisional"
                    state.write(state_key, control.sign(record, key))
                    record["provisional_app_binding"] = binding.activate_provisional(candidate)

                    def complete_phase(phase):
                        record["deployment_phase"] = phase
                        state.write(state_key, control.sign(record, key))
                        remaining = deadline - time.monotonic()
                        require(remaining > 0, "controlled deploy exceeded the phase deadline; no automatic rollback")
                        phase_env = dict(binding.env_for_deploy(env), SHIBA_DEPLOY_PHASE=phase,
                                         SHIBA_DEPLOY_EXPECTED_CONTAINER=container_id)
                        deploy_command(request, source, phase_env, binding.pass_fds(), timeout=remaining)

                    complete_phase("finalize")
                    observed = final_identity(request, image_id, runtime, expected_container=container_id)
                    record["app_binding"] = binding.finish(observed, persist=lambda: complete_phase("commit"))
                    record["deployment_phase"] = "complete"
                else:
                    deploy_command(request, source, deploy_env, inherited)
                    observed = wait_final_identity(request, image_id, runtime)
                    if binding is not None:
                        record["app_binding"] = binding.finish(observed)
                record.update(status="SUCCESS", observed=observed)
            except BaseException as error:
                record.update(status="FAILED", mutation_may_have_started=True,
                              follow_up="Preserve runtime, deploy journal and migration evidence; explicit authorization required")
                if admitted_pair is not None and record.get("deployment_phase") == "finalize":
                    record["offline_pair_1164"] = admitted_pair
                if isinstance(getattr(error, 'receipt', None), dict):
                    record['app_binding'] = error.receipt
                raise
            finally:
                record["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                # Only list artifact paths. Do not read a DB file on the host.
                record["new_backup_and_migration_files"] = sorted(str(p) for p in backup_root.iterdir()
                    if p.name not in before) if backup_root.is_dir() else []
                receipt = control.sign(record, key)
                state.write(state_key, receipt)
                with output.open("xb") as stream:
                    stream.write(gate.canonical(receipt))
            return receipt
    finally:
        if binding is not None:
            binding.close()
        os.close(fd)


def rollback_execution_grant(signed, key, now, runtime, state_root, engine_id, library_revision):
    grant = control.verify(signed, key)
    require(set(grant) == {"schema_version", "kind", "product", "created_at", "expires_at", "authorized_by", "operation_id",
                            "library_revision", "source_commit", "runtime_root", "state_directory", "engine_id", "holder", "owner",
                            "binding_evidence", "rollback_review", "previous_request"}
            and type(grant["schema_version"]) is int and grant["schema_version"] == 1
            and grant["kind"] == ROLLBACK_EXECUTION and grant["product"] == gate.PRODUCT,
            "wrong signed provisional rollback grant")
    require(runtime.is_absolute() and runtime.resolve() == runtime and runtime.is_dir()
            and grant["runtime_root"] == str(runtime) and engine_id and grant["engine_id"] == engine_id
            and gate.SHA.fullmatch(grant["library_revision"]) and grant["library_revision"] == library_revision
            and gate.SHA.fullmatch(grant["source_commit"]), "rollback runtime, engine or authorized source mismatch")
    state_info = state_root.stat()
    require(state_root.resolve() == state_root and str(state_root) == grant["state_directory"]
            and stat.S_ISDIR(state_info.st_mode) and stat.S_IMODE(state_info.st_mode) == 0o700
            and state_info.st_uid == os.getuid(), "rollback claim state differs from the authorization")
    require(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", grant["operation_id"])
            and isinstance(grant["authorized_by"], str) and grant["authorized_by"] == grant["authorized_by"].strip()
            and 0 < len(grant["authorized_by"]) <= 256 and grant["authorized_by"].isprintable(),
            "invalid rollback operator or operation identity")
    issued, expires = gate.timestamp(grant["created_at"]), gate.timestamp(grant["expires_at"])
    require(issued <= now < expires and 0 < (expires - issued).total_seconds() <= 900, "expired provisional rollback authorization")
    holder = grant["holder"]
    require(isinstance(holder, dict) and set(holder) == {"pid", "kernel_path", "binary_sha256", "uid_start"}
            and type(holder["pid"]) is int and holder["pid"] > 0 and Path(holder["kernel_path"]).is_absolute()
            and SHA256.fullmatch(holder["binary_sha256"]) and holder["uid_start"].startswith(str(os.getuid()) + " ")
            and holder["uid_start"].isprintable(), "invalid rollback Owner holder identity")
    owner, pins = grant["owner"], grant["binding_evidence"]
    require(isinstance(owner, dict) and set(owner) == {"snapshot_id", "binary_sha256"}
            and all(SHA256.fullmatch(value) for value in owner.values())
            and isinstance(pins, dict) and pins and all(SHA256.fullmatch(value) for value in pins.values()),
            "missing predecessor Owner or exact binding evidence")
    review = control.verify(grant["rollback_review"], key)
    require(gate.timestamp(review["created_at"]) <= issued < expires <= gate.timestamp(review["expires_at"]),
            "execution is not within its signed rollback review")
    return grant, review, expires


def rollback_previous_request(grant, review, key):
    raw = grant["previous_request"]
    previous = control.verify(raw, key)
    previous = request_identity(raw, key, gate.timestamp(previous["created_at"]))
    receipt = control.verify(review["previous_receipt"], key)
    require(all(previous[name] == receipt[name] for name in ("commit", "version", "digest"))
            and receipt.get("request_sha256") == hashlib.sha256(gate.canonical(raw)).hexdigest()
            and gate.timestamp(previous["created_at"]) <= gate.timestamp(receipt["started_at"]) < gate.timestamp(previous["expires_at"]),
            "previous image authorization differs from the prior signed successful runtime")
    return previous


def require_rollback_app_ref(runtime, image):
    # The failed phase ran before persistence; accept only the single line the
    # prior signed deployment already persisted. Other .env values stay private.
    fd = os.open(runtime / ".env.prod", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as values:
        require(stat.S_ISREG(os.fstat(values.fileno()).st_mode), "rollback environment file is not regular")
        data = values.read(128 * 1024 + 1)
    require(len(data) <= 128 * 1024, "rollback environment file is too large")
    entries = [line for line in data.splitlines() if re.match(rb"^[ \t]*(?:export[ \t]+)?APP_IMAGE(?:[ \t]*[=:]|[ \t]*$)", line)]
    require(entries == [b"APP_IMAGE=" + image.encode()], "prior App image reference has changed or is ambiguous")


def rollback_app_writer(runtime, container_id, image_id, *, states):
    target = target_container(containers(), runtime, require_running=False)
    actual = target["State"]
    status = actual.get("Status")
    require(target["Id"] == container_id and target["Image"] == image_id
            and status in states and actual.get("Paused") is False
            and actual.get("Restarting") is (status == "restarting")
            and (status == "restarting" or actual.get("Running") is (status == "running")),
            "rollback App identity or writer state has changed")
    no_host_writer(runtime)
    return status


def execute_provisional_rollback(signed, key, source, runtime, state, engine_id, library_revision, now, output):
    grant, review, expires = rollback_execution_grant(signed, key, now, runtime, state.root, engine_id, library_revision)
    require(sys.platform == "darwin", "rollback runner must be the configured macOS owner")
    require(control.git(source, "remote", "get-url", "origin") == control.REMOTE
            and control.git(source, "rev-parse", "HEAD") == grant["source_commit"]
            and not control.git(source, "status", "--porcelain")
            and uses_owner_startup_contract(source, grant["source_commit"]), "rollback driver source differs from the signed source")

    lock_directory = runtime / "data/locks"
    require(lock_directory.resolve(strict=True) == lock_directory, "invalid rollback lifecycle lock root")
    fd = os.open(lock_directory / "prod.lock", os.O_RDWR | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600,
                "unsafe rollback lifecycle descriptor")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with state.lock(create_missing=False):
            checked_at = dt.datetime.now(dt.timezone.utc)
            qualification = qualify_provisional_rollback(grant["rollback_review"], key, checked_at)
            prior, failed_app = qualification["previous"], qualification["candidate"]
            require(failed_app["commit"] == grant["source_commit"]
                    and qualification["reviewed_writer"]["engine_id"] == engine_id
                    and Path(qualification["backup"]["path"]).parent == runtime / "data/backups/prod-predeploy",
                    "rollback incident does not match the signed runtime and driver")
            for evidence, expected in (("failed_receipt", failed_app), ("previous_receipt", prior)):
                require(state.exists(expected["commit"])
                        and gate.canonical(state.read(expected["commit"])) == gate.canonical(review[evidence]),
                        "rollback source receipts no longer match owner state")
            transaction_id = qualification["transaction_id"]
            claim = hashlib.sha256((ROLLBACK_EXECUTION + ":" + transaction_id).encode()).hexdigest()[:40]
            require(not state.exists(claim), "provisional rollback already claimed; inspect preserved evidence")
            previous = rollback_previous_request(grant, review, key)
            paired = None
            if failed_app["version"] == "1.1.64":
                spec = importlib.util.spec_from_file_location(
                    "paired_recovery", Path(__file__).with_name("release-omlx-rollback-1164.py"))
                paired = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(paired)
            require_rollback_app_ref(runtime, previous["image"])
            previous_image_id = image_identity(previous)
            require(previous_image_id == prior["image_id"], "exact prior App image is no longer available")

            def check_active_grant():
                require(dt.datetime.now(dt.timezone.utc) < expires, "provisional rollback authorization expired")
                require(run(["docker", "info", "--format", "{{.ID}}"]) == engine_id, "rollback Docker engine changed")

            prepared = healthy = None
            stopped = False

            def assert_writer(expected_cid):
                target = prepared if prepared is not None else failed_app
                require(expected_cid is None or expected_cid == target["container_id"], "unexpected rollback writer scope")
                if prepared is not None:
                    allowed = {"running"} if expected_cid is not None else {"created"}
                else:
                    allowed = {"running", "restarting", "exited"} if expected_cid is not None else {"exited"}
                return rollback_app_writer(runtime, target["container_id"], target["image_id"], states=allowed)

            check_active_grant()
            assert_writer(failed_app["container_id"])
            record = {"schema_version": 1, "kind": ROLLBACK_EXECUTION + "-receipt", "product": gate.PRODUCT,
                      "status": "CLAIMED", "transaction_id": transaction_id, "operation_id": grant["operation_id"],
                      "authorized_by": grant["authorized_by"], "source_commit": grant["source_commit"], "library_revision": library_revision,
                      "grant_sha256": hashlib.sha256(gate.canonical(signed)).hexdigest(), "engine_id": engine_id,
                      "candidate": failed_app, "previous": prior, "backup": qualification["backup"],
                      "phase": "restore-binding", "started_at": checked_at.isoformat(), "automatic_rollback": False,
                      "database_restored": False}
            state.write(claim, control.sign(record, key))

            def set_phase(phase):
                record["phase"] = phase
                state.write(claim, control.sign(record, key))

            def stop_candidate(container_id):
                nonlocal stopped
                require(not stopped and container_id == failed_app["container_id"], "rollback stop does not name the exact failed candidate")
                check_active_grant()
                require_rollback_app_ref(runtime, previous["image"])
                candidate_state = assert_writer(container_id)
                set_phase("stop-failed-candidate")
                stopped = True
                if candidate_state != "exited":
                    run(["docker", "stop", "--time", "70", container_id])
                assert_writer(None)

            def rollback_phase(phase, container_id, env, inherited):
                check_active_grant()
                require_rollback_app_ref(runtime, previous["image"])
                require(fd in inherited and env.get("SHIBA_SERVICE_CONTROL_JOB_ID") == transaction_id
                        and env.get("SHIBA_SERVICE_CONTROL_CONSUMER_ID") == "app-lifecycle-prod",
                        "rollback phase lacks its exact admitted lifecycle lease")
                set_phase(phase)
                phase_env = owner_env(previous, runtime, fd)
                phase_env.update({name: env[name] for name in APP_ADMISSION_ENV if name in env})
                phase_env.update(SHIBA_DEPLOY_PHASE=phase, SHIBA_DEPLOY_EXPECTED_CONTAINER=container_id,
                                 SHIBA_ROLLBACK_SOURCE_COMMIT=grant["source_commit"])
                remaining = (expires - dt.datetime.now(dt.timezone.utc)).total_seconds()
                require(remaining > 0, "provisional rollback authorization expired")
                deploy_command(previous, source, phase_env, inherited, timeout=remaining)

            def prepare_previous(env, inherited):
                nonlocal prepared
                require(stopped and prepared is None, "rollback prepare is not once after candidate stop")
                assert_writer(None)
                rollback_phase("rollback-create", failed_app["container_id"], env, inherited)
                if paired:
                    target = target_container(containers(), runtime, require_running=False)
                    prepared = paired.prepared(target, environment(target), prior, previous, image_identity(previous))
                else:
                    prepared = final_identity(previous, previous_image_id, runtime, require_health=False, require_running=False)
                require(SHA256.fullmatch(prepared["container_id"]) and prepared["container_id"] not in
                        {failed_app["container_id"], prior["container_id"]}, "rollback did not create a distinct prior App container")
                assert_writer(None)
                record["restored_candidate"] = prepared
                return prepared

            def start_previous(observed, env, inherited):
                nonlocal healthy
                require(prepared is not None and healthy is None and observed == prepared, "rollback start differs from prepared prior App")
                assert_writer(None)
                rollback_phase("rollback-start", prepared["container_id"], env, inherited)
                healthy = final_identity(previous, previous_image_id, runtime, expected_container=prepared["container_id"])
                assert_writer(healthy["container_id"])
                return healthy

            try:
                binding = app_binding_class().rollback_provisional(
                    grant, qualification, previous, runtime, fd, stop_candidate=stop_candidate, assert_writer=assert_writer,
                    prepare_previous=prepare_previous, start_previous=start_previous)
                require(healthy is not None and binding.get("kind") == "app-provisional-rollback-binding"
                        and binding.get("status") == "completed" and binding.get("transaction_id") == transaction_id
                        and binding.get("restored_container_id") == healthy["container_id"]
                        and binding.get("owner_binary_sha256") == grant["owner"]["binary_sha256"]
                        and binding.get("heartbeat") == 200, "rollback native Owner or prior App restoration is unconfirmed")
                proof = binding.get("prior_owner_verification", {})
                if paired:
                    paired.proof(proof, grant["owner"], transaction_id, healthy["container_id"])
                else:
                    require(isinstance(proof, dict) and SHA256.fullmatch(proof.get("owner_config_sha256", ""))
                            and ((proof.get("configuration_valid") is True and set(proof) == {"owner_config_sha256", "configuration_valid"})
                                 or (proof.get("source") == "nexus" and gate.timestamp(proof["expires_at"]) > dt.datetime.now(dt.timezone.utc)
                                     and all(type(proof.get(name)) is int and proof[name] > 0
                                             for name in ("approval_sequence", "revocation_sequence")))),
                            "rollback predecessor Owner approval proof is missing or expired")
                require_rollback_app_ref(runtime, previous["image"])
                record.update(status="SUCCESS", phase="complete", observed=healthy, app_binding=binding)
            except BaseException as error:
                record.update(status="FAILED", mutation_may_have_started=True,
                              follow_up="Preserve all incident evidence; no retry, compensating rollback, or DB overwrite")
                if isinstance(getattr(error, "receipt", None), dict):
                    record["app_binding"] = error.receipt
                raise
            finally:
                record["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                receipt = control.sign(record, key)
                state.write(claim, receipt)
                with output.open("xb") as stream:
                    stream.write(gate.canonical(receipt))
            return receipt
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["inspect", "deploy", "qualify-rollback", "rollback-provisional"])
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--state-directory", type=Path)
    parser.add_argument("--docker-engine-id")
    parser.add_argument("--library-revision")
    parser.add_argument("--preload-receipt", type=Path)
    args = parser.parse_args()
    if args.preload_receipt and args.command != "deploy":
        parser.error("image preload receipts only apply to normal deployment")
    try:
        signed, key, now = json.loads(args.request.read_bytes()), args.key_file.read_bytes(), dt.datetime.now(dt.timezone.utc)
        if args.command == "inspect":
            with args.output.open("xb") as output:
                output.write(gate.canonical(request_identity(signed, key, now)))
        elif args.command == "qualify-rollback":
            qualification = qualify_provisional_rollback(signed, key, now)
            with args.output.open("xb") as output:
                output.write(gate.canonical(control.sign(qualification, key)))
        elif args.command == "rollback-provisional":
            execute_provisional_rollback(signed, key, args.source, args.runtime_root, control.State(args.state_directory),
                                         args.docker_engine_id, args.library_revision, now, args.output)
        else:
            proof = None
            if args.preload_receipt:
                proof = json.loads(args.preload_receipt.read_bytes())
                require(isinstance(proof, dict), "missing signed image preload receipt")
            execute(signed, key, args.source, args.runtime_root, control.State(args.state_directory),
                    args.docker_engine_id, now, args.output, preload=proof)
    except Exception as exc:
        public_binding = getattr(exc, 'receipt', None)
        if isinstance(public_binding, dict):
            # A pre-claim native handoff failure must not replace the original
            # signed FAILED deployment. Archive its separate public metadata.
            failure_path = args.output.with_name('app-binding-failure.json')
            try:
                with failure_path.open('xb') as stream:
                    stream.write(gate.canonical(public_binding))
            except OSError:
                pass  # Preserve an existing artifact; never overwrite evidence.
        print("BLOCKED: " + (str(exc) if isinstance(exc, gate.InvalidEvidence) else "runtime verification/deployment failed"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
