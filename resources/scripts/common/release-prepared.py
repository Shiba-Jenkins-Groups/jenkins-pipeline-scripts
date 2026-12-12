#!/usr/bin/env python3
"""Seal a successful PROD candidate at the boundary before runtime authorization."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from importlib.util import module_from_spec, spec_from_file_location


spec = spec_from_file_location("release_recovery", Path(__file__).with_name("release-recovery.py"))
recovery = module_from_spec(spec)
spec.loader.exec_module(recovery)
control, gate, require = recovery.control, recovery.gate, recovery.require
COORDINATOR = recovery.COORDINATOR
FIELDS = {"schema_version", "kind", "product", "coordinator_build", "develop_build", "source_commit",
          "prod_build", "commit", "version", "image", "digest", "promotion_sha256",
          "evidence_sha256", "library_revision"}


def digest(value):
    return hashlib.sha256(gate.canonical(value)).hexdigest()


def bind(signed, key, source_build, source_commit, revision):
    promotion = control.verify(signed, key)
    require(promotion.get("kind") == "promotion" and promotion.get("status") == "MERGED"
            and promotion.get("product") == gate.PRODUCT and promotion.get("develop_build") == source_build
            and promotion.get("source_commit") == source_commit and promotion.get("library_revision") == revision
            and promotion.get("develop_job") == gate.PRODUCT + "/develop"
            and gate.SHA.fullmatch(promotion.get("merge_commit", "")), "promotion differs from prepared source")
    return promotion


def seal(signed, evidence, key, coordinator, source_build, source_commit, revision):
    promotion = bind(signed, key, source_build, source_commit, revision)
    candidate = {
        "schema_version": 1, "kind": "prepared-prod-candidate", "product": gate.PRODUCT,
        "coordinator_build": coordinator, "develop_build": source_build, "source_commit": source_commit,
        "prod_build": evidence["build"], "commit": evidence["commit"], "version": evidence["version"],
        "image": evidence["immutable_image"], "digest": evidence["image_digest"], "promotion_sha256": digest(signed),
        "evidence_sha256": digest(evidence), "library_revision": revision,
    }
    require(evidence.get("job") == gate.PRODUCT + "/prod",
            "preparation requires the formal PROD CI candidate")
    verify(candidate, promotion, coordinator, source_build, source_commit, revision)
    return control.sign(candidate, key)


def verify(candidate, promotion, coordinator, source_build, source_commit, revision):
    require(set(candidate) == FIELDS and candidate["schema_version"] == 1
            and candidate["kind"] == "prepared-prod-candidate" and candidate["product"] == gate.PRODUCT
            and candidate["coordinator_build"] == coordinator and candidate["develop_build"] == source_build
            and candidate["source_commit"] == source_commit and candidate["library_revision"] == revision,
            "prepared candidate differs from requested source or Library")
    require(candidate["commit"] == promotion["merge_commit"] and candidate["version"] == promotion["version"]
            and type(candidate["prod_build"]) is int and candidate["prod_build"] > 0
            and gate.DIGEST.fullmatch(candidate["digest"])
            and re.fullmatch(r"[0-9a-f]{64}", candidate["evidence_sha256"])
            and candidate["image"] == f"localhost:9290/{gate.PRODUCT}/prod/{candidate['version']}@{candidate['digest']}",
            "prepared candidate differs from formal image")


def load(base, key, coordinator, source_build, source_commit, revision):
    prefix = recovery.prefix(COORDINATOR, coordinator)

    def read(path):
        return json.loads(recovery.adapter.jenkins_get(base, prefix + path, max_xml_bytes=4 * 1024 ** 2))

    run = read("api/json?tree=number,building,result")
    require(run.get("number") == coordinator and run.get("building") is False and run.get("result") == "SUCCESS",
            "prepared coordinator did not finish successfully")
    signed, envelope = read("artifact/promotion.json"), read("artifact/prepared-candidate.json")
    promotion = bind(signed, key, source_build, source_commit, revision)
    candidate = control.verify(envelope, key)
    require(candidate.get("promotion_sha256") == digest(signed), "prepared promotion envelope differs")
    verify(candidate, promotion, coordinator, source_build, source_commit, revision)
    return signed, candidate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("seal", "load"))
    parser.add_argument("--receipt-key-file", type=Path, required=True)
    parser.add_argument("--coordinator-build", type=int, required=True)
    parser.add_argument("--source-build", type=int, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--library-revision", required=True)
    parser.add_argument("--promotion", type=Path, required=True)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--jenkins-url")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    key = args.receipt_key_file.read_bytes()
    identity = (args.coordinator_build, args.source_build, args.source_commit, args.library_revision)
    require(all(number > 0 for number in identity[:2]) and all(gate.SHA.fullmatch(value) for value in identity[2:]),
            "invalid prepared release identity")
    if args.command == "seal":
        require(args.evidence is not None, "formal candidate evidence is required")
        output = seal(recovery.read(args.promotion), recovery.read(args.evidence), key, *identity)
    else:
        require(args.jenkins_url, "trusted Jenkins endpoint is required")
        promotion, output = load(args.jenkins_url, key, *identity)
        recovery.write(args.promotion, promotion)
    recovery.write(args.output, output)


if __name__ == "__main__":
    main()
