#!/usr/bin/env python3
"""Trusted Jenkins adapter for one explicitly reviewed provisional App rollback."""
import argparse
import datetime as dt
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sys


def load(filename):
    spec = importlib.util.spec_from_file_location(filename, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy = load("release-deploy.py")
binding = load("release-app-binding.py")
rollback = load("release-app-binding-rollback.py")
predecessor = load("release-owner-predecessor.py")
control, gate, require = deploy.control, deploy.gate, deploy.require
JOB = "shiba-release-automation/shiba-go-ditch-api-project-prod-provisional-rollback"
RUNTIME = Path("/Users/surpend/Developer/01_project/shiba-go-ditch-api-project")
REVIEW_KIND = "app-provisional-rollback-operator-review"
MAX_JSON = 128 * 1024


def digest(value):
    return sha256(gate.canonical(value)).hexdigest()


def read(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    require(0 < len(raw) <= MAX_JSON, "incident evidence missing or oversized")
    value = json.loads(raw, object_pairs_hook=binding.pairs)
    require(isinstance(value, dict), "incident evidence must be a JSON object")
    return value


def write(path, value):
    with path.open("xb") as stream:
        stream.write(gate.canonical(value))


def verify_binding_review(root, qualification, grant):
    transaction_id = qualification["transaction_id"]
    archive = root / "prod" / ("app-binding-" + transaction_id)
    resources = root / "resource-locks"
    resource_key = "docker:" + grant["engine_id"] + ":" + qualification["candidate"]["container_id"]
    evidence = {name: archive / name for name in rollback.BACKUP_FILES} | {
        "candidate-state.json": (resources / binding.sha(resource_key.encode())).with_suffix(".state.json"),
        "consumer-job.json": resources / "consumer-jobs" / (transaction_id + ".json"),
    }
    for name, path in evidence.items():
        raw = binding.read(path)
        require(binding.sha(raw) == grant["binding_evidence"][name], "reviewed provisional binding evidence changed")
        if name == "owner-resumed.json":
            owner = json.loads(raw, object_pairs_hook=binding.pairs)
            require(owner.get("transaction_id") == transaction_id and owner.get("owner_after") == grant["holder"],
                    "reviewed holder differs from the recorded provisional Owner")


def issue(document, key, now, *, review_sha, author, operation, build, library, runtime, state, engine,
          native_root=binding.NativeIO.root):
    require(set(document) == {"schema_version", "kind", "authorized_by", "operation_id", "failed_receipt",
                             "previous_receipt", "previous_request", "migration", "writer", "backup", "holder",
                             "owner", "binding_evidence"}
            and type(document.get("schema_version")) is int and document["schema_version"] == 1
            and document["kind"] == REVIEW_KIND, "wrong incident operator review shape")
    require(deploy.SHA256.fullmatch(review_sha) and digest(document) == review_sha
            and document["authorized_by"] == author and document["operation_id"] == operation,
            "submitted incident review differs from the authorized operator, operation or checksum")
    expires = now + dt.timedelta(minutes=15)
    stamps = {"created_at": now.isoformat(), "expires_at": expires.isoformat()}
    fields = ("schema_version", "authorized_by", "failed_receipt", "previous_receipt", "migration", "writer", "backup")
    review = control.sign({name: document[name] for name in fields} | stamps |
                          {"kind": deploy.ROLLBACK_REVIEW, "product": gate.PRODUCT}, key)
    qualification = deploy.qualify_provisional_rollback(review, key, now)
    source_commit = qualification["candidate"]["commit"]
    pins = document["binding_evidence"]
    require(isinstance(pins, dict) and set(pins) == {*rollback.BACKUP_FILES, "candidate-state.json", "consumer-job.json"},
            "incident review lacks the exact provisional binding inventory")
    grant = control.sign({name: document[name] for name in
                          ("schema_version", "authorized_by", "operation_id", "holder", "owner", "binding_evidence", "previous_request")}
                         | stamps | {"kind": deploy.ROLLBACK_EXECUTION, "product": gate.PRODUCT,
                                     "source_commit": source_commit, "runtime_root": str(runtime), "state_directory": str(state),
                                     "engine_id": engine, "library_revision": library, "rollback_review": review}, key)
    payload, authenticated_review, _ = deploy.rollback_execution_grant(grant, key, now, runtime, state, engine, library)
    require(qualification["reviewed_writer"]["engine_id"] == engine
            and Path(qualification["backup"]["path"]).parent == runtime / "data/backups/prod-predeploy",
            "incident review targets a different runtime or Docker engine")
    deploy.rollback_previous_request(payload, authenticated_review, key)
    prior_owner = predecessor.load(native_root, payload["owner"])
    native_config = prior_owner.config["services"]["app"]["docker"]
    native_target = native_config["targets"][0]
    require(native_config["engine_id"] == engine and native_target["id"] == qualification["previous"]["container_id"]
            and native_target["image_id"] == qualification["previous"]["image_id"],
            "preserved native predecessor does not belong to the prior successful App")
    verify_binding_review(native_root, qualification, payload)
    if qualification["candidate"]["version"] == "1.1.64":
        load("release-omlx-rollback-1164.py").review(payload, qualification, runtime, native_root, prior_owner)

    # These are read-only checks. The execution path repeats the checks under
    # the owner's lifecycle and resource locks before claiming any mutation.
    saved = control.State(state)
    with saved.lock(create_missing=False):
        for name, identity in (("failed_receipt", qualification["candidate"]), ("previous_receipt", qualification["previous"])):
            require(saved.exists(identity["commit"]) and digest(saved.read(identity["commit"])) == digest(document[name]),
                    "reviewed receipts differ from the preserved owner state")

    public = {"schema_version": 1, "kind": "app-provisional-rollback-jenkins-qualification", "product": gate.PRODUCT,
              "job": JOB, "build": build, "library_revision": library, "authorized_by": author, "operation_id": operation,
              "operator_review_sha256": review_sha, "grant_sha256": digest(grant), "source_commit": source_commit,
              "owner_predecessor": payload["owner"], "qualification": qualification}
    return grant, control.sign(public, key)


def verify_result(qualified, signed, key, *, author, operation, build, library):
    admission = control.verify(qualified, key)
    require(admission.get("kind") == "app-provisional-rollback-jenkins-qualification" and admission.get("product") == gate.PRODUCT
            and admission.get("job") == JOB and admission.get("build") == build and admission.get("library_revision") == library
            and admission.get("authorized_by") == author and admission.get("operation_id") == operation,
            "rollback qualification differs from this Jenkins invocation")
    result = control.verify(signed, key)
    expected = admission["qualification"]
    require(result.get("schema_version") == 1 and result.get("kind") == deploy.ROLLBACK_EXECUTION + "-receipt"
            and result.get("product") == gate.PRODUCT and result.get("status") == "SUCCESS" and result.get("phase") == "complete"
            and result.get("operation_id") == operation and result.get("authorized_by") == author
            and result.get("library_revision") == library and result.get("grant_sha256") == admission["grant_sha256"]
            and result.get("source_commit") == admission["source_commit"] and result.get("transaction_id") == expected["transaction_id"]
            and result.get("engine_id") == expected["reviewed_writer"]["engine_id"]
            and result.get("automatic_rollback") is False and result.get("database_restored") is False
            and all(result.get(name) == expected[name] for name in ("candidate", "previous", "backup")),
            "rollback receipt does not prove the exact authorized operation completed")
    prior, observed, bind = expected["previous"], result["observed"], result["app_binding"]
    require(all(observed[name] == prior[name] for name in ("commit", "digest", "image_id", "version", "compose_project"))
            and deploy.SHA256.fullmatch(observed["container_id"])
            and observed["container_id"] not in {prior["container_id"], expected["candidate"]["container_id"]}
            and observed["heartbeat"] == 200 and bind.get("status") == "completed" and bind.get("heartbeat") == 200
            and bind.get("restored_container_id") == observed["container_id"]
            and bind.get("owner_binary_sha256") == admission["owner_predecessor"]["binary_sha256"],
            "rollback receipt lacks the prior healthy App and predecessor Owner")
    if expected["candidate"]["version"] == "1.1.64":
        load("release-omlx-rollback-1164.py").proof(bind["prior_owner_verification"], admission["owner_predecessor"],
                                                  expected["transaction_id"], observed["container_id"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("issue", "verify-result"))
    parser.add_argument("--job", required=True)
    parser.add_argument("--build", type=int, required=True)
    parser.add_argument("--author", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--library-revision", required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--qualification", type=Path, required=True)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--review-sha256")
    parser.add_argument("--state-directory", type=Path)
    parser.add_argument("--engine-id")
    parser.add_argument("--grant", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    try:
        require(args.job == JOB and args.build > 0 and gate.SHA.fullmatch(args.library_revision), "incorrect trusted Jenkins rollback scope")
        key = args.key_file.read_bytes()
        common = {"author": args.author, "operation": args.operation, "build": args.build, "library": args.library_revision}
        if args.command == "issue":
            require(sys.platform == "darwin", "rollback issuance requires the managed macOS Owner node")
            claim, qualification = issue(read(args.review), key, dt.datetime.now(dt.timezone.utc), review_sha=args.review_sha256,
                                         runtime=RUNTIME, state=args.state_directory, engine=args.engine_id, **common)
            write(args.qualification, qualification)
            write(args.grant, claim)
        else:
            verify_result(read(args.qualification), read(args.receipt), key, **common)
    except (KeyError, TypeError, ValueError, OSError) as error:
        message = str(error) if isinstance(error, gate.InvalidEvidence) else "incident review or runtime evidence is invalid"
        print("BLOCKED: " + message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
