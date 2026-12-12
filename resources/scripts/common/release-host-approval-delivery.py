#!/usr/bin/env python3
"""Validate and sign delivery evidence. This entry has no runtime actions."""

import argparse
import base64
import binascii
import datetime as dt
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile


spec = importlib.util.spec_from_file_location("handoff_product", Path(__file__).with_name("release-promotion.py"))
product = importlib.util.module_from_spec(spec)
spec.loader.exec_module(product)
canonical = product.gate.canonical

PRODUCT = product.gate.PRODUCT
JOB = "shiba-release-automation/shiba-host-approval-sign-only/delivery"
APP_SOURCE = "a9bb60c67235af957185d88be2a91bb62a50d9ac"
LIBRARY = "0e016fd206e3c3cbdfb0d900674a2e2574d19639"
APP_VERSION = "1.1.58"
PRIOR_APP_SOURCE = "58aa2abed3fb06a417a909f49ea41cde10c47ae3"
PRIOR_APP_BUILD = 132
PRIOR_OWNER_SOURCE = "71ca9bae76239feed46f514c0410cfb653ccf8d8"
PRIOR_OWNER_VERSION = "1.1.38"
PRIOR_PUBLIC_PIN = "ae260ec6e09bcaeea40d2b0c746bffda39c060e6ca07058b21636d36b270985c"
ED25519_DER_PREFIX = bytes.fromhex("302a300506032b6570032100")
JSON_LIMIT = 1 << 20
NATIVE_LIMIT = 64 << 20
APP_BINARY_LIMIT = 256 << 20
APP_LIMIT = 2 << 30
SHA = re.compile("[0-9a-f]{64}")
COMMIT = re.compile("[0-9a-f]{40}")
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
OCI_LAYERS = {"application/vnd.oci.image.layer.v1.tar", "application/vnd.oci.image.layer.v1.tar+gzip"}
OWNER_BINARY = "owner-darwin-arm64"
OWNER_FILES = {
    OWNER_BINARY, "app.sh", "minio.sh", "notify.sh", "ocrsvc.sh", "ollama.sh", "omlx.sh", "recognition.sh",
    "service-consumer-admission.py", "service-control-prepare-ocr-migration.py",
}
SHARED_HELPER = "service-consumer-admission.py"
CHECKS = {"app_tests", "owner_tests", "library_tests", "isolated_app_startup"}
REVIEW_FIELDS = {
    "schema_version", "app_source", "implementation_library", "local_acceptance_sha256",
    "app_source_archive_sha256", "library_archive_sha256", "prior_app_receipt_sha256",
    "prior_owner_delivery_sha256", "prior_owner_manifest_sha256", "prior_installed_baseline_sha256",
}


class InvalidDelivery(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise InvalidDelivery(message)


def pairs(values):
    result = {}
    for key, value in values:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def decode(raw):
    value = json.loads(raw, object_pairs_hook=pairs)
    require(isinstance(value, dict), "expected a JSON object")
    return value


def hex_value(value, pattern=SHA):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def file_open(path, limit):
    stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    metadata = os.fstat(stream.fileno())
    if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= limit:
        stream.close()
        raise InvalidDelivery("artifact size or type is invalid")
    return stream


def read_bytes(path, limit=JSON_LIMIT):
    with file_open(path, limit) as stream:
        data = stream.read(limit + 1)
    require(0 < len(data) <= limit, "artifact exceeds its size limit")
    return data


def stream_hash(stream, limit, initial=b""):
    digest = sha256(initial)
    total = len(initial)
    for block in iter(lambda: stream.read(1 << 20), b""):
        total += len(block)
        require(total <= limit, "artifact exceeds its size limit")
        digest.update(block)
    return digest.hexdigest()


def file_hash(path, limit=APP_LIMIT):
    with file_open(path, limit) as stream:
        return stream_hash(stream, limit)


def pinned(path, expected):
    raw = read_bytes(path)
    require(sha256(raw).hexdigest() == expected, "reviewed evidence bytes changed")
    return raw


def safe_member_name(member):
    path = PurePosixPath(member.name)
    require(not path.is_absolute() and ".." not in path.parts, "unsafe archive member")
    return path.as_posix()


def archive_inventory(archive):
    inventory = {}
    for count, member in enumerate(archive):
        require(count < 1024, "archive inventory exceeds its limit")
        name = safe_member_name(member)
        if member.isdir():
            continue
        require(member.isfile() and name not in inventory, "unexpected or duplicate archive member")
        inventory[name] = member
    return inventory


def member_bytes(archive, member, limit=JSON_LIMIT):
    require(0 < member.size <= limit, "invalid archive member size")
    with archive.extractfile(member) as stream:
        raw = stream.read(limit + 1)
    require(len(raw) == member.size, "truncated archive member")
    return raw


def native_manifest(raw, commit, version):
    manifest = decode(raw)
    require(set(manifest) == {"schema_version", "source_commit", "version", "source_dirty", "platform", "files"}
            and type(manifest["schema_version"]) is int and manifest["schema_version"] == 1
            and manifest["source_commit"] == commit and manifest["version"] == version
            and manifest["source_dirty"] is False and manifest["platform"] == "darwin/arm64"
            and isinstance(manifest["files"], dict) and set(manifest["files"]) == OWNER_FILES
            and all(hex_value(value) for value in manifest["files"].values()), "native Owner manifest differs")
    return manifest["files"]


def verify_owner(path, prior_files):
    with file_open(path, NATIVE_LIMIT) as stream, tarfile.open(fileobj=stream, mode="r:gz") as archive:
        files = archive_inventory(archive)
        require(set(files) == OWNER_FILES | {"manifest.json"}, "unexpected native Owner archive inventory")
        manifest = member_bytes(archive, files["manifest.json"])
        hashes = native_manifest(manifest, APP_SOURCE, APP_VERSION)
        require(hashes[SHARED_HELPER] == prior_files[SHARED_HELPER], "installed shared helper identity changed")
        for name in sorted(hashes):
            raw = member_bytes(archive, files[name], NATIVE_LIMIT)
            require(sha256(raw).hexdigest() == hashes[name], "native Owner member differs from manifest")
            if name == OWNER_BINARY:
                require(len(raw) >= 16 and (files[name].mode & 0o111) != 0, "missing executable native Owner")
                magic, cpu, _, kind = struct.unpack("<IIII", raw[:16])
                require((magic, cpu, kind) == (0xFEEDFACF, 0x0100000C, 2), "native Owner is not Apple Silicon Mach-O")
            else:
                require(raw.startswith(b"#!/"), "native Owner companion has no interpreter")
        require(hashes[OWNER_BINARY] != prior_files[OWNER_BINARY], "candidate Owner equals the predecessor")
        return {
            "platform": "darwin/arm64", "version": APP_VERSION, "binary_sha256": hashes[OWNER_BINARY],
            "manifest_sha256": sha256(manifest).hexdigest(),
        }, {**hashes, "manifest.json": sha256(manifest).hexdigest()}


def descriptor(archive, inventory, spec, media):
    require(isinstance(spec, dict) and spec.get("mediaType") in media, "unexpected OCI media type")
    digest, size = spec.get("digest"), spec.get("size")
    require(isinstance(digest, str) and digest.startswith("sha256:") and hex_value(digest[7:])
            and type(size) is int and 0 < size <= APP_LIMIT, "invalid OCI descriptor")
    member = inventory.pop("blobs/sha256/" + digest[7:], None)
    require(member is not None and member.size == size, "OCI descriptor size or blob differs")
    with archive.extractfile(member) as stream:
        require(stream_hash(stream, size) == digest[7:], "OCI blob SHA-256 differs")
    return member


def verify_app_files(archive, layers, expected):
    remaining = dict(expected)
    protected = {".wh.app", "app/.wh.service-control-dist", "app/.wh..wh..opq",
                 "app/service-control-dist/.wh..wh..opq"}
    for name in expected:
        path = PurePosixPath(name)
        protected.add(str(path.with_name(".wh." + path.name)))
    for blob in reversed(layers):
        with archive.extractfile(blob) as stream, tarfile.open(fileobj=stream, mode="r|*") as layer:
            seen = set()
            for member in layer:
                path = safe_member_name(member)
                require(path not in protected, "unsupported App layer whiteout")
                require(not (path in {"app", "app/service-control-dist"} and not member.isdir()),
                        "unexpected App directory type in OCI layer")
                if path not in remaining:
                    continue
                limit = APP_BINARY_LIMIT if path == "app/app" else NATIVE_LIMIT
                require(member.isfile() and member.size <= limit and path not in seen,
                        "unexpected or duplicate App file in OCI layer")
                if path in {"app/app", "app/service-control-dist/" + OWNER_BINARY}:
                    require((member.mode & 0o111) != 0, "App release file is not executable")
                with layer.extractfile(member) as item:
                    initial = b""
                    if path == "app/app":
                        initial = item.read(20)
                        require(len(initial) == 20 and initial[:7] == b"\x7fELF\x02\x01\x01", "invalid App ELF header")
                        kind, machine = struct.unpack("<HH", initial[16:])
                        require(kind in {2, 3} and machine == 183, "OCI App is not Linux Arm64 ELF")
                    require(stream_hash(item, limit, initial) == remaining[path], "OCI App file differs from review")
                seen.add(path)
            for path in seen:
                del remaining[path]
        if not remaining:
            return
    raise InvalidDelivery("OCI image is missing reviewed App or Owner files")


def verify_app(path, owner_hashes):
    with file_open(path, APP_LIMIT) as stream, tarfile.open(fileobj=stream, mode="r:") as archive:
        files = archive_inventory(archive)
        require({"oci-layout", "index.json"}.issubset(files), "OCI layout is incomplete")
        layout = decode(member_bytes(archive, files.pop("oci-layout")))
        require(layout == {"imageLayoutVersion": "1.0.0"}, "unexpected OCI layout version")
        index = decode(member_bytes(archive, files.pop("index.json")))
        require(index.get("schemaVersion") == 2 and isinstance(index.get("manifests"), list)
                and len(index["manifests"]) == 1, "expected a single OCI image manifest")
        selected = index["manifests"][0]
        manifest = decode(member_bytes(archive, descriptor(archive, files, selected, {OCI_MANIFEST})))
        require(manifest.get("schemaVersion") == 2 and isinstance(manifest.get("layers"), list)
                and 0 < len(manifest["layers"]) <= 64, "invalid OCI image manifest")
        config = decode(member_bytes(archive, descriptor(archive, files, manifest.get("config"), {OCI_CONFIG})))
        layers = [descriptor(archive, files, entry, OCI_LAYERS) for entry in manifest["layers"]]
        require(not files, "OCI archive contains unreviewed extra files")
        runtime = config["config"]
        labels = runtime["Labels"]
        artifact = labels.get("app.artifact.sha256")
        require(config.get("os") == "linux" and config.get("architecture") == "arm64"
                and runtime.get("User") in {"65532:65532", "nonroot:nonroot"}
                and runtime.get("Entrypoint") == ["/app/app", "config/config.yaml"]
                and labels.get("app.name") == PRODUCT and labels.get("app.version") == APP_VERSION
                and labels.get("app.branch") == "prod"
                and labels.get("org.opencontainers.image.revision") == APP_SOURCE and hex_value(artifact),
                "OCI image platform, startup or App provenance differs")
        expected = {"app/app": artifact, **{"app/service-control-dist/" + name: sha for name, sha in owner_hashes.items()}}
        verify_app_files(archive, layers, expected)
        return {"platform": "linux/arm64", "version": APP_VERSION, "manifest_digest": selected["digest"],
                "image_id": manifest["config"]["digest"], "binary_sha256": artifact}


def openssl(*arguments):
    result = subprocess.run(["openssl", *map(str, arguments)], capture_output=True, timeout=20)
    require(result.returncode == 0, "Ed25519 operation failed")
    return result.stdout


class OwnerSigner:
    def __init__(self, directory, private_pem, public_pin, prior_raw):
        require(len(prior_raw) == 32 and sha256(prior_raw).hexdigest() == PRIOR_PUBLIC_PIN,
                "unexpected predecessor Owner public key")
        self.key = directory / "key.pem"
        with os.fdopen(os.open(self.key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
            stream.write(private_pem)
        der = openssl("pkey", "-in", self.key, "-pubout", "-outform", "DER")
        require(der.startswith(ED25519_DER_PREFIX) and len(der) == len(ED25519_DER_PREFIX) + 32
                and sha256(der[len(ED25519_DER_PREFIX):]).hexdigest() == public_pin
                and public_pin != PRIOR_PUBLIC_PIN, "unexpected dedicated Owner signing key")
        self.public_der = der
        self.public = directory / "public.der"
        self.public.write_bytes(der)
        self.prior = directory / "prior.der"
        self.prior.write_bytes(ED25519_DER_PREFIX + prior_raw)
        self.message = directory / "message"
        self.signature = directory / "signature"

    def verify(self, raw, *, prior=False):
        envelope = decode(raw)
        require(set(envelope) == {"payload", "signature"}, "invalid Owner signature envelope")
        message = base64.b64decode(envelope["payload"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        require(len(signature) == 64, "invalid Ed25519 signature length")
        self.message.write_bytes(message)
        self.signature.write_bytes(signature)
        openssl("pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                "-inkey", self.prior if prior else self.public, "-in", self.message, "-sigfile", self.signature)
        return decode(message)

    def seal(self, payload):
        raw = canonical(payload)
        self.message.write_bytes(raw)
        signature = openssl("pkeyutl", "-sign", "-rawin", "-inkey", self.key, "-in", self.message)
        envelope = canonical({"payload": base64.b64encode(raw).decode(), "signature": base64.b64encode(signature).decode()})
        require(self.verify(envelope) == payload, "Owner receipt readback differs")
        return envelope


def verify_prior_app(raw, app_key):
    envelope = decode(raw)
    require(set(envelope) == {"payload", "signature"}, "invalid prior App receipt")
    payload = product.verify(envelope, app_key)
    observed = payload["observed"]
    digest = payload.get("digest")
    require(payload.get("schema_version") == 1 and payload.get("kind") == "runtime-deployment"
            and payload.get("product") == PRODUCT and payload.get("status") == "SUCCESS"
            and payload.get("commit") == observed.get("commit") == PRIOR_APP_SOURCE
            and payload.get("version") == observed.get("version") == APP_VERSION
            and digest == observed.get("digest") and hex_value(digest, product.gate.DIGEST)
            and hex_value(observed.get("image_id"), product.gate.DIGEST)
            and hex_value(observed.get("container_id")) and observed.get("compose_project") == "shiba-goditch-prod"
            and hex_value(payload.get("library_revision"), COMMIT)
            and observed.get("heartbeat") == 200, "prior App receipt differs from the admitted baseline")
    return {"version": APP_VERSION, "commit": PRIOR_APP_SOURCE, "digest": digest, "image_id": observed["image_id"],
            "container_id": observed["container_id"], "owner_build": PRIOR_APP_BUILD,
            "library_revision": payload["library_revision"],
            "receipt_sha256": sha256(raw).hexdigest()}


def verify_prior_owner(raw, manifest, signer):
    payload = signer.verify(raw, prior=True)
    build = payload["build"]
    manifest_sha = sha256(manifest).hexdigest()
    require(payload.get("kind") == "shiba/prod-omlx-enforcement-delivery/v1"
            and payload.get("environment") == "prod" and payload.get("mode") == "enforce"
            and build == {"job": "shiba-prod-observation/omlx-enforcement", "number": 1, "source_commit": PRIOR_OWNER_SOURCE}
            and payload.get("owner_version") == PRIOR_OWNER_VERSION
            and hex_value(payload.get("target_owner_config_sha256"))
            and payload.get("artifact_manifest_sha256") == manifest_sha, "prior Owner delivery identity differs")
    hashes = native_manifest(manifest, PRIOR_OWNER_SOURCE, PRIOR_OWNER_VERSION)
    return {"version": PRIOR_OWNER_VERSION, "source_commit": PRIOR_OWNER_SOURCE,
            "delivery_sha256": sha256(raw).hexdigest(), "manifest_sha256": manifest_sha,
            "binary_sha256": hashes[OWNER_BINARY], "shared_helper_sha256": hashes[SHARED_HELPER],
            "delivery_owner_config_sha256": payload["target_owner_config_sha256"]}, hashes


def verify_installed_baseline(raw, prior_app, prior_owner):
    baseline = decode(raw)
    app, owner = baseline["app"], baseline["owner"]
    image = f"localhost:9290/{PRODUCT}/prod/{prior_app['version']}@{prior_app['digest']}"
    expected_app = {
        "version": prior_app["version"], "source": prior_app["commit"], "immutable_ref": image,
        "image_id": prior_app["image_id"], "installed_container_id": prior_app["container_id"],
        "deployment_receipt_sha256": prior_app["receipt_sha256"], "published_library": prior_app["library_revision"],
    }
    require(app.get("running_healthy") is True and all(app.get(key) == value for key, value in expected_app.items()),
            "installed App baseline does not match the official deployment receipt")
    require(owner.get("source") == prior_owner["source_commit"] and owner.get("version") == prior_owner["version"]
            and owner.get("binary_sha256") == prior_owner["binary_sha256"]
            and owner.get("config_sha256") == prior_owner["delivery_owner_config_sha256"],
            "installed Owner baseline does not match the official Owner delivery")
    hashes = ("config_sha256", "installation_sha256", "launch_agent_sha256", "native_launch_agent_plist_sha256")
    require(all(hex_value(owner.get(key)) for key in hashes), "installed Owner baseline is missing public file hashes")
    return {"snapshot_sha256": sha256(raw).hexdigest(), "app_image": image,
            "captured_at": product.gate.timestamp(baseline["at"]).isoformat(),
            "owner_files": {key: owner[key] for key in hashes}}


def verify_build(raw, app_sha, owner_sha):
    proof = decode(raw)
    expected = {"schema_version": 1, "app_source": APP_SOURCE, "implementation_library": LIBRARY,
                "app_archive_sha256": app_sha, "owner_archive_sha256": owner_sha,
                "checks": {name: "passed" for name in CHECKS}}
    require(type(proof.get("schema_version")) is int and proof == expected, "build verification evidence differs")


def seal(args):
    number = os.environ.get("BUILD_NUMBER", "")
    require(os.environ.get("JOB_NAME") == JOB and re.fullmatch(r"[1-9][0-9]{0,8}", number)
            and hex_value(args.issuer_library, COMMIT), "trusted dedicated Jenkins signer is required")
    review = decode(pinned(args.review, args.review_sha256))
    require(set(review) == REVIEW_FIELDS and type(review["schema_version"]) is int and review["schema_version"] == 1
            and review["app_source"] == APP_SOURCE and review["implementation_library"] == LIBRARY
            and all(hex_value(review[key]) for key in REVIEW_FIELDS if key.endswith("_sha256")),
            "reviewed delivery scope differs")
    require(file_hash(args.app_source_archive) == review["app_source_archive_sha256"]
            and file_hash(args.library_archive) == review["library_archive_sha256"], "reviewed source archive changed")
    require(file_hash(args.local_acceptance, JSON_LIMIT) == review["local_acceptance_sha256"],
            "reviewed LOCAL acceptance evidence changed")
    candidate_app_sha = file_hash(args.app_archive)
    candidate_owner_sha = file_hash(args.owner_archive, NATIVE_LIMIT)
    verification = read_bytes(args.verification)
    verify_build(verification, candidate_app_sha, candidate_owner_sha)
    app_key = read_bytes(args.app_key_file, 4096)
    prior_app = verify_prior_app(pinned(args.prior_app_receipt, review["prior_app_receipt_sha256"]), app_key)
    with tempfile.TemporaryDirectory(prefix="owner-delivery-sign-") as private:
        signer = OwnerSigner(Path(private), os.environ["HOST_APPROVAL_SIGNING_KEY"], args.owner_public_key_sha256,
                             read_bytes(args.prior_owner_public, 32))
        prior_owner, prior_files = verify_prior_owner(
            pinned(args.prior_owner_delivery, review["prior_owner_delivery_sha256"]),
            pinned(args.prior_owner_manifest, review["prior_owner_manifest_sha256"]), signer,
        )
        installed = verify_installed_baseline(
            pinned(args.prior_installed_baseline, review["prior_installed_baseline_sha256"]), prior_app, prior_owner,
        )
        owner, owner_files = verify_owner(args.owner_archive, prior_files)
        app = verify_app(args.app_archive, owner_files)
        require(file_hash(args.app_archive) == candidate_app_sha
                and file_hash(args.owner_archive, NATIVE_LIMIT) == candidate_owner_sha,
                "reviewed archive changed during validation")
        require(app["manifest_digest"] != prior_app["digest"], "candidate App equals the predecessor")
        common = {
            "schema_version": 1, "product": PRODUCT, "environment": "prod", "scope": "artifact-delivery-only",
            "activation_authorized": False, "rollback_execution_authorized": False,
            "issued_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
            "issuer": {"job": JOB, "build": int(number), "library_revision": args.issuer_library},
            "sources": {key: review[key] for key in ("app_source", "implementation_library",
                                                     "app_source_archive_sha256", "library_archive_sha256")},
            "local_acceptance_sha256": review["local_acceptance_sha256"],
            "review_sha256": args.review_sha256, "verification_sha256": sha256(verification).hexdigest(),
        }
        candidate = {
            "app": {**app, "archive_sha256": candidate_app_sha},
            "owner": {**owner, "archive_sha256": candidate_owner_sha},
        }
        app_delivery = canonical(product.sign({**common, "kind": "shiba/app-host-approval-delivery/v1",
                                              "candidate": candidate}, app_key))
        owner_delivery = signer.seal({**common, "kind": "shiba/native-owner-host-approval-delivery/v1",
                                      "candidate": candidate, "prior_owner": prior_owner})
        references = {"app_delivery_sha256": sha256(app_delivery).hexdigest(),
                      "owner_delivery_sha256": sha256(owner_delivery).hexdigest()}
        app_baseline = canonical(product.sign({**common, **references, "kind": "shiba/app-rollback-baseline/v1",
                                              "prior_app": prior_app, "prior_owner": prior_owner,
                                              "prior_installed": installed}, app_key))
        owner_baseline = signer.seal({**common, **references, "kind": "shiba/native-owner-rollback-baseline/v1",
                                      "prior_owner": prior_owner, "prior_installed": installed})
        owner_public_der = signer.public_der
    args.output.mkdir(mode=0o700)
    for name, content in {
        "app-delivery.json": app_delivery, "owner-delivery.json": owner_delivery,
        "app-rollback-baseline.json": app_baseline, "owner-rollback-baseline.json": owner_baseline,
        "owner-signing-public.der": owner_public_der,
    }.items():
        path = args.output / name
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
            stream.write(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="action", required=True).add_parser("seal")
    for name in ("review", "app-archive", "owner-archive", "app-source-archive", "library-archive", "verification",
                 "local-acceptance", "prior-app-receipt", "prior-owner-delivery", "prior-owner-manifest",
                 "prior-owner-public", "prior-installed-baseline", "app-key-file", "output"):
        command.add_argument("--" + name, type=Path, required=True)
    command.add_argument("--review-sha256", required=True)
    command.add_argument("--owner-public-key-sha256", required=True)
    command.add_argument("--issuer-library", required=True)
    args = parser.parse_args()
    try:
        seal(args)
    except InvalidDelivery as error:
        print(f"Host approval delivery rejected: {error}.", file=sys.stderr)
        return 1
    except (product.gate.InvalidEvidence, KeyError, TypeError, ValueError, binascii.Error,
            OSError, tarfile.TarError, subprocess.SubprocessError):
        # Do not forward archive metadata, customer paths, or signing errors.
        print("Host approval delivery evidence or signing validation failed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
