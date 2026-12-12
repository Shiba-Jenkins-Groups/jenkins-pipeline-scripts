#!/usr/bin/env python3
"""Move hash-pinned sign-only inputs and immutable delivery files through Nexus."""

import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import urlsplit


INPUT_REPOSITORY = "shiba-host-approval-inputs"
OUTPUT_REPOSITORY = "shiba-host-approval-deliveries"
JOB = "shiba-release-automation/shiba-host-approval-sign-only/delivery"
SHA256 = re.compile(r"[0-9a-f]{64}")
APP = "a9bb60c67235af957185d88be2a91bb62a50d9ac"
LIBRARY = "0e016fd206e3c3cbdfb0d900674a2e2574d19639"
CHUNK = 1024 * 1024
INPUTS = {
    "app-source.git.tar.gz": ("app_source_archive_sha256", 128 * CHUNK),
    "library-source.git.tar.gz": ("library_archive_sha256", 64 * CHUNK),
    "local-acceptance.json": ("local_acceptance_sha256", 4 * CHUNK),
    "prior-app-receipt.json": ("prior_app_receipt_sha256", CHUNK),
    "prior-owner-delivery.json": ("prior_owner_delivery_sha256", CHUNK),
    "prior-owner-manifest.json": ("prior_owner_manifest_sha256", CHUNK),
    "current-rollback-baseline.json": ("prior_installed_baseline_sha256", CHUNK),
}
SIGNED_NAMES = {"app-delivery.json", "owner-delivery.json", "app-rollback-baseline.json", "owner-rollback-baseline.json",
                "owner-signing-public.der"}
DELIVERY_NAMES = {"app-image.tar", "owner-bundle.tgz", "library-source.git.tar.gz", "verification.json",
                  "source-scans.tar.gz", "trivy-image.json", "isolated-startup.json", "review.json"} | SIGNED_NAMES


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pairs(values):
    result = {}
    for key, value in values:
        require(key not in result, "duplicate JSON key in pinned input")
        result[key] = value
    return result


def checksum(source, *, output=None, limit=None):
    digest = hashlib.sha256()
    size = 0
    while block := source.read(CHUNK):
        size += len(block)
        require(limit is None or size <= limit, "received artifact exceeds its declared limit")
        digest.update(block)
        if output is not None:
            output.write(block)
    return size, digest.hexdigest()


class Nexus:
    def __init__(self, origin, user, password, command):
        url = urlsplit(origin)
        require(url.scheme in {"http", "https"} and url.hostname == "shiba-docker-nexus-dev"
                and url.port == 8081 and url.netloc == "shiba-docker-nexus-dev:8081"
                and not any((url.path, url.query, url.fragment)), "sign-only job requires the fixed Jenkins Nexus origin")
        expected_user = "shiba-host-approval-reader" if command == "fetch" else "shiba-host-approval-writer"
        require(user == expected_user and password, "sign-only Nexus credential is unavailable or out of scope")
        self.origin = url
        self.repository = INPUT_REPOSITORY if command == "fetch" else OUTPUT_REPOSITORY
        self.authorization = "Basic " + base64.b64encode((user + ":" + password).encode()).decode("ascii")

    def request(self, method, path, *, body=None, size=None):
        route = f"/repository/{self.repository}/{path}"
        cls = http.client.HTTPSConnection if self.origin.scheme == "https" else http.client.HTTPConnection
        client = cls(self.origin.hostname, self.origin.port, timeout=30)
        headers = {"Authorization": self.authorization, "Accept-Encoding": "identity"}
        if size is not None:
            headers.update({"Content-Length": str(size), "Content-Type": "application/octet-stream"})
        try:
            client.request(method, route, body, headers)
            return client, client.getresponse()
        except BaseException:
            client.close()
            raise

    def download(self, path, dest, expected, limit):
        require(isinstance(expected, str) and SHA256.fullmatch(expected), "missing SHA-256 for " + dest.name)
        client, response = self.request("GET", path)
        try:
            require(response.status == 200, f"Nexus read {dest.name} returned HTTP {response.status}")
            with dest.open("xb") as output:
                size, digest = checksum(response, output=output, limit=limit)
            require(size and digest == expected, "Nexus input digest mismatch for " + dest.name)
        finally:
            client.close()

    def require_absent(self, path, name):
        client, response = self.request("HEAD", path)
        try:
            require(response.status == 404, f"Nexus expected new asset {name}, got HTTP {response.status}")
        finally:
            client.close()

    def publish(self, path, source):
        before = os.fstat(source.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "delivery asset is not a regular file")
        size, digest = checksum(source)
        require(size == before.st_size and size > 0, "delivery asset length changed")
        source.seek(0)
        client, response = self.request("PUT", path, body=source, size=size)
        try:
            require(response.status in {200, 201, 204}, f"Nexus publication returned HTTP {response.status}")
        finally:
            client.close()
        current = os.fstat(source.fileno())
        require((current.st_size, current.st_mtime_ns, current.st_ctime_ns) == (size, before.st_mtime_ns, before.st_ctime_ns),
                "local delivery asset changed during publication")
        client, response = self.request("GET", path)
        try:
            require(response.status == 200, f"Nexus publication readback returned HTTP {response.status}")
            require(checksum(response, limit=size) == (size, digest), "published delivery asset digest differs on readback")
        finally:
            client.close()
        return {"bytes": size, "sha256": digest}


def fetch(nexus, options):
    prefix = "inputs/" + options.review_sha256
    options.directory.mkdir(mode=0o700)
    review_file = options.directory / "review.json"
    nexus.download(f"{prefix}/review.json", review_file, options.review_sha256, CHUNK)
    review = json.loads(review_file.read_bytes(), object_pairs_hook=pairs)
    require(review.get("schema_version") == 1 and review.get("app_source") == APP
            and review.get("implementation_library") == LIBRARY, "review does not authorize both fixed source revisions")
    for name, (key, limit) in INPUTS.items():
        nexus.download(f"{prefix}/{name}", options.directory / name, review.get(key), limit)
    for name, digest in (("prior-owner-public.key", options.prior_owner_key_sha256),
                         ("incumbent-consumer-admission.py", options.incumbent_helper_sha256)):
        nexus.download(f"{prefix}/{name}", options.directory / name, digest, CHUNK)


def publish(nexus, options):
    build = os.environ["BUILD_NUMBER"]
    prefix = f"deliveries/{APP}/{LIBRARY}/{options.issuer_library}/{build}"
    require({path.name for path in options.directory.iterdir()} == DELIVERY_NAMES,
            "delivery inputs differ from the exact authorized asset set")
    # An interrupted individual PUT may have succeeded. Never replace, resume,
    # or delete a prefix from an interrupted attempt.
    for name in sorted(DELIVERY_NAMES | {"delivery-index.json"}):
        nexus.require_absent(f"{prefix}/{name}", name)
    copied = {}
    for name in sorted(DELIVERY_NAMES):
        fd = os.open(options.directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            copied[name] = nexus.publish(f"{prefix}/{name}", source)
    index = {"schema_version": 1, "kind": "host-approval-sign-only-publication", "activation_authorized": False,
             "job": JOB, "build": int(build), "repository": OUTPUT_REPOSITORY, "prefix": prefix,
             "app_source": APP, "implementation_library": LIBRARY, "issuer_library": options.issuer_library,
             "assets": copied, "scope": "Nexus candidate staging; no Harbor gate"}
    with options.output.open("x+b") as receipt:
        receipt.write((json.dumps(index, sort_keys=True, separators=(",", ":")) + "\n").encode())
        receipt.flush()
        receipt.seek(0)
        nexus.publish(f"{prefix}/delivery-index.json", receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "publish"):
        command = commands.add_parser(name)
        command.add_argument("--origin", required=True)
        command.add_argument("--directory", type=Path, required=True)
    commands.choices["fetch"].add_argument("--review-sha256", required=True)
    commands.choices["fetch"].add_argument("--prior-owner-key-sha256", required=True)
    commands.choices["fetch"].add_argument("--incumbent-helper-sha256", required=True)
    commands.choices["publish"].add_argument("--issuer-library", required=True)
    commands.choices["publish"].add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    try:
        require(os.environ.get("JOB_NAME") == JOB and re.fullmatch(r"[1-9][0-9]*", os.environ.get("BUILD_NUMBER", "")),
                "expected the fixed sign-only job and build identity")
        if options.command == "fetch":
            require(SHA256.fullmatch(options.review_sha256), "invalid pinned review digest")
        else:
            require(re.fullmatch(r"[0-9a-f]{40}", options.issuer_library), "invalid issuer Library revision")
        nexus = Nexus(options.origin, os.environ.get("DELIVERY_NEXUS_USER"), os.environ.get("DELIVERY_NEXUS_PASSWORD"), options.command)
        (fetch if options.command == "fetch" else publish)(nexus, options)
    except (ValueError, OSError, http.client.HTTPException) as error:
        # Never return Nexus response bodies or include credential-bearing URLs.
        print(f"Sign-only Nexus staging failed: {error}" if isinstance(error, ValueError)
              else "Sign-only Nexus staging transport or filesystem failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
