#!/usr/bin/env python3
"""Seal and verify the isolated, single-purpose Shiba App native owner artifact."""
import argparse
import gzip
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile

JOB = "shiba-release-automation/shiba-go-ditch-api-project-owner-artifact-only"
CONTRACT = "shiba/prod-app-owner-artifact/v1"
FILES = {"owner-darwin-arm64", "app.sh", "minio.sh", "notify.sh", "ocrsvc.sh",
         "ollama.sh", "omlx.sh", "recognition.sh", "service-consumer-admission.py",
         "service-control-prepare-ocr-migration.py"}
TARGET_VERSION = "1.1.51"
MAX_NATIVE = 32 * 1024 * 1024
MAX_MANIFEST = 32 * 1024
MACH_ARM64 = bytes.fromhex("cffaedfe0c000001")
ED25519_PKCS8 = bytes.fromhex("302e020100300506032b657004220420")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode()


def flat_read(path, limit):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= limit,
            f"artifact invalid: {path.name}")
    return path.read_bytes()


def checked_files(files, source):
    require(set(files) == FILES | {"manifest.json"}, "owner bundle member set mismatch")
    manifest = json.loads(files["manifest.json"])
    require(isinstance(manifest, dict) and set(manifest) ==
            {"schema_version", "source_commit", "version", "source_dirty", "platform", "files"},
            "owner manifest schema mismatch")
    require(manifest["schema_version"] == 1 and manifest["source_commit"] == source and
            manifest["version"] == TARGET_VERSION and manifest["source_dirty"] is False and
            manifest["platform"] == "darwin/arm64" and isinstance(manifest["files"], dict) and
            set(manifest["files"]) == FILES, "owner manifest identity mismatch")
    for name in FILES:
        require(manifest["files"][name] == sha(files[name]), f"owner file checksum mismatch: {name}")
        if name.endswith((".sh", ".py")):
            require(files[name].startswith(b"#!/"), f"owner driver invalid: {name}")
    require(files["owner-darwin-arm64"].startswith(MACH_ARM64), "owner is not a Mac arm64 executable")


def member_limit(name):
    return MAX_NATIVE if name == "owner-darwin-arm64" else MAX_MANIFEST


def bundle_bytes(files):
    data = io.BytesIO()
    with gzip.GzipFile(fileobj=data, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as bundle:
            for name, contents in sorted(files.items()):
                member = tarfile.TarInfo(name)
                member.size = len(contents)
                member.mode = 0o600 if name == "manifest.json" else 0o700
                bundle.addfile(member, io.BytesIO(contents))
    return data.getvalue()


def checked_bundle(data, source):
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as bundle:
        for member in bundle:
            require(member.name in FILES | {"manifest.json"} and member.name not in files and
                    member.type == tarfile.REGTYPE and 0 < member.size <= member_limit(member.name),
                    "owner bundle contains invalid member")
            files[member.name] = bundle.extractfile(member).read()
    checked_files(files, source)
    return files


def match_identity(args):
    require(re.fullmatch(r"[a-f0-9]{40}", args.source) and re.fullmatch(r"[a-f0-9]{40}", args.library)
            and re.fullmatch(r"[a-f0-9]{64}", args.target_digest)
            and args.target_owner_build == 125,
            "exact source, library, current App image digest and owner receipt #125 required")
    return {"contract": CONTRACT, "job": JOB, "source_commit": args.source,
            "library_revision": args.library, "environment": "prod", "app_version": TARGET_VERSION,
            "app_image_digest": "sha256:" + args.target_digest, "app_owner_build": args.target_owner_build,
            "runtime_mutated": False, "app_deployment_authorized": False}


def openssl(*args):
    return subprocess.run(["openssl", *args], check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout


def seal(args):
    identity = match_identity(args)
    require(args.build_number >= 1 and re.fullmatch(r"[a-zA-Z0-9-]{1,64}", args.requested_by),
            "approved Jenkins user and exact build required")
    args.output.mkdir(mode=0o700, exist_ok=False)
    require(not args.candidate.is_symlink() and args.candidate.is_dir() and
            {entry.name for entry in args.candidate.iterdir()} == FILES | {"manifest.json"},
            "owner candidate member set mismatch")
    files = {entry.name: flat_read(entry, member_limit(entry.name)) for entry in args.candidate.iterdir()}
    checked_files(files, args.source)
    key_material = flat_read(args.receipt_key, 16384)
    require(len(key_material) >= 32, "owner artifact signing credential too short")
    seed = hmac.digest(key_material, CONTRACT.encode() + b"\x00ed25519-seed", "sha256")
    bundle = bundle_bytes(files)
    with tempfile.TemporaryDirectory(dir=args.output) as tmp:
        key = Path(tmp) / "seed.der"
        key.touch(mode=0o600, exist_ok=False)
        key.write_bytes(ED25519_PKCS8 + seed)
        public = openssl("pkey", "-in", key, "-inform", "DER", "-pubout", "-outform", "DER")
        payload = {**identity, "build_number": args.build_number, "requested_by": args.requested_by,
                   "owner_manifest_sha256": sha(files["manifest.json"]), "owner_bundle_sha256": sha(bundle),
                   "public_key_sha256": sha(public)}
        document = args.output / "owner-artifact.json"
        document.write_bytes(canonical(payload))
        signature = openssl("pkeyutl", "-sign", "-rawin", "-inkey", key, "-keyform", "DER", "-in", document)
    (args.output / "owner-artifact.sig").write_bytes(signature)
    (args.output / "owner-artifact-key.der").write_bytes(public)
    (args.output / "owner-bundle.tgz").write_bytes(bundle)
    print(f"App owner maintenance signer public key SHA-256: {sha(public)}")


def verify(args):
    identity = match_identity(args)
    public = args.public_key
    document = args.artifact / "owner-artifact.json"
    signature = args.artifact / "owner-artifact.sig"
    public_data = flat_read(public, 128)
    require(re.fullmatch(r"[a-f0-9]{64}", args.public_key_sha256) and sha(public_data) == args.public_key_sha256,
            "trusted signer public key does not match its expected pin")
    require(len(flat_read(signature, 64)) == 64, "owner artifact signature length mismatch")
    raw = flat_read(document, MAX_MANIFEST)
    openssl("pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", public, "-keyform", "DER",
            "-in", document, "-sigfile", signature)
    payload = json.loads(raw)
    require(raw == canonical(payload) and set(payload) == set(identity) |
            {"build_number", "requested_by", "owner_bundle_sha256", "owner_manifest_sha256", "public_key_sha256"},
            "owner artifact receipt schema mismatch")
    require(all(payload[name] == val for name, val in identity.items()) and
            payload["build_number"] == args.build_number and payload["public_key_sha256"] == sha(public_data),
            "owner artifact not authorized for this exact build or installed App")
    bundle = flat_read(args.artifact / "owner-bundle.tgz", MAX_NATIVE + MAX_MANIFEST * len(FILES))
    require(payload["owner_bundle_sha256"] == sha(bundle), "owner bundle checksum mismatch")
    files = checked_bundle(bundle, args.source)
    require(payload["owner_manifest_sha256"] == sha(files["manifest.json"]), "owner manifest checksum mismatch")
    args.output.mkdir(mode=0o700, exist_ok=False)
    for name, data in files.items():
        mode = stat.S_IRUSR | stat.S_IWUSR
        if name != "manifest.json":
            mode |= stat.S_IXUSR
        fd = os.open(args.output / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
    print("Verified exact App owner maintenance bundle only")


def main():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="operation", required=True)
    for action in (seal, verify):
        sub = subparsers.add_parser(action.__name__)
        sub.add_argument("--source", required=True)
        sub.add_argument("--library", required=True)
        sub.add_argument("--target-digest", required=True)
        sub.add_argument("--target-owner-build", type=int, required=True)
        sub.add_argument("--build-number", type=int, required=True)
        sub.add_argument("--output", type=Path, required=True)
        sub.set_defaults(run=action)
    signer = subparsers.choices["seal"]
    signer.add_argument("--candidate", type=Path, required=True)
    signer.add_argument("--receipt-key", type=Path, required=True)
    signer.add_argument("--requested-by", required=True)
    reader = subparsers.choices["verify"]
    reader.add_argument("--artifact", type=Path, required=True)
    reader.add_argument("--public-key", type=Path, required=True)
    reader.add_argument("--public-key-sha256", required=True)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        print(f"Owner artifact rejected: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
