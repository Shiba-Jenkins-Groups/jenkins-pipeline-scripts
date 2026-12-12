#!/usr/bin/env python3
"""Render one standalone sign-only job from an exact issuer Library commit."""

import argparse
import base64
import hashlib
from pathlib import Path
import re
import subprocess


BASE = "resources/scripts/common"
TEMPLATE = "release-host-approval-sign-only.groovy"
WORKERS = ("release-host-approval-build.sh", "release-host-approval-image.py", "release-host-approval-staging.py",
           "release-host-approval-delivery.py", "release-evidence.py", "release-promotion.py", "release-gate.py",
           "runtime-image-verify.py", "xml_limits.py")


def render(repository, issuer, review, prior_key, owner_key):
    pins = {"__ISSUER_LIBRARY__": issuer, "__REVIEW_SHA256__": review, "__PRIOR_OWNER_KEY_SHA256__": prior_key,
            "__OWNER_KEY_SHA256__": owner_key}
    if not re.fullmatch(r"[0-9a-f]{40}", issuer) or not all(re.fullmatch(r"[0-9a-f]{64}", pin) for pin in (review, prior_key, owner_key)):
        raise ValueError("full issuer commit and genuine SHA-256 pins required")

    def read(name):
        result = subprocess.run(["git", "--no-replace-objects", "show", f"{issuer}:{BASE}/{name}"], cwd=repository,
                                capture_output=True, timeout=15, check=True)
        if not 0 < len(result.stdout) <= 96 * 1024:
            raise ValueError("missing or oversized issuer resource: " + name)
        return result.stdout

    entries = []
    for name in WORKERS:
        value = read(name)
        encoded = base64.b64encode(value).decode("ascii")
        if len(encoded) > 60000:
            raise ValueError("issuer worker exceeds Groovy literal limit: " + name)
        entries.append(f"    '{name}': [sha256: '{hashlib.sha256(value).hexdigest()}', base64: '{encoded}']")
    pins["__REVIEWED_WORKERS__"] = "[\n" + ",\n".join(entries) + "\n]"
    template = read(TEMPLATE).decode("utf-8")
    for marker, value in pins.items():
        if template.count(marker) != 1:
            raise ValueError("unexpected issuer template marker count: " + marker)
        template = template.replace(marker, value)
    return template


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--issuer-library", required=True)
    parser.add_argument("--review-sha256", required=True)
    parser.add_argument("--prior-owner-key-sha256", required=True)
    parser.add_argument("--owner-key-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    content = render(args.repository, args.issuer_library, args.review_sha256, args.prior_owner_key_sha256, args.owner_key_sha256)
    with args.output.open("x", encoding="utf-8") as output:
        output.write(content)
