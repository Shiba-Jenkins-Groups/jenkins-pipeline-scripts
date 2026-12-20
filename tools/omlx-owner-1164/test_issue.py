"""Offline protocol exercise. No production keys, receipts, jobs or archives.

Run delivery and activation in separate, disconnected workers. Only a public
fixture and its test signature pass to the second worker.
"""
import base64
import contextlib
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HERE = Path(__file__).resolve().parent
LIB = HERE if (HERE / "release-omlx-owner-delivery.py").is_file() else HERE.parents[1] / "resources/scripts/common"
i = module(HERE / "issue.py")
if sys.platform == "darwin":
    i.OPENSSL = "/opt/homebrew/opt/openssl@3/bin/openssl"
d = i.load(LIB)
f = module(LIB / "release-omlx-owner-delivery.test.py")
d.COMPANIONS = f.PINS
encode, sha = d.encode, d.sha
sha64 = f.SHA
negatives = []


@contextlib.contextmanager
def reject(case):
    try:
        yield
    except (KeyError, ValueError, FileExistsError):
        negatives.append(case)
    else:
        raise AssertionError(case)


def signed(raw, pem):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "body"
        path.write_bytes(encode(raw))
        sig = i.openssl("pkeyutl", "-sign", "-rawin", "-inkey", "/dev/stdin", "-in", path, stdin=pem)
        return encode(dict(payload=base64.b64encode(encode(raw)).decode(), signature=base64.b64encode(sig).decode()))


def builder(inside):
    path = inside / "app.tar"
    labels = {}
    def label(rows, config, native):
        labels.update(config["Labels"])
        labels["app.build"] = "274"
        config["Labels"] = labels
    digest = f.image(path, label)
    candidate = f.fixture_handoff(path)
    identity = dict(job=d.PRODUCT + "/prod", build=274, commit=f.COMMIT, tree=d.TREE,
                    library=d.APP_LIBRARY, version=d.VERSION, run="1"*32)
    src = dict(identity, schema="app-compiler-dispatch/v1", queue=3, source_pack_sha256=sha64,
               dependency_sha256=sha64, secret_scan_sha256=sha64)
    ref = f"localhost:9290/{d.PRODUCT}/prod/{d.VERSION}:274"
    info = dict(mode="controlled-compose-v2", product=d.PRODUCT, commit=f.COMMIT, job=identity["job"],
                build=274, branch="prod", version=d.VERSION, stage_checks={}, artifact={"sha256":sha(f.APP)},
                artifact_name="isolated")
    cs = sha(encode(dict(info, schema_version=1)))
    compiled = dict(schema="shiba-offline-compilation/v1", release_authority=False, identity=identity,
                    candidate_sha256=cs, artifact_sha256=sha(f.APP), dependency_sha256=sha64, export_sha256=sha64,
                    source_pack_sha256=sha64, package_sha256=sha64)
    load = dict(candidate, platform="linux/arm64", scope="LOCAL", binary_verified=True, bootstrap_empty=True,
                cleanup="PASS", health="PASS", shutdown="PASS", status="PASS", exit_code=0, host_mounts=0,
                oom_killed=False, network="none", user="65532:65532", engine_id=digest, commit=f.COMMIT, labels=labels)
    del load["bytes"]
    vm = dict(identity, schema="shiba-isolated-handoff/v1", scope="LOCAL", status="PASS", release_authority=False,
              published=False, scratch_cleaned=True, guest_uplinks=0, guest_host_sockets=0,
              candidate=dict(candidate, format="oci", platform="linux/arm64", revision=f.COMMIT), isolated_load=load)
    submission = dict(queue=3, identity=identity, candidate_sha256=cs, compilation_sha256=sha(encode(compiled)+b"\n"),
                      status="CANDIDATE_READ_BACK", approval_sha256=sha64, release_authority=False,
                      release_gate_evaluated=False, image_ref=ref, image_digest=digest, handoff_sha256=sha(encode(vm)+b"\n"))
    proof = dict(source=src, compiled=compiled, handoff=vm, submission=submission, secret_sha256=sha64, dependency_sha256=sha64)
    req = f.auth(digest)["payload"]
    ev = encode(dict(info, gate="deployment", trusted=True, result="SUCCESS", image_ref=ref, immutable_image=req["image"],
                     image_digest=digest, stages=[dict(name=n, result="SUCCESS") for n in d.deploy.gate.APP_OFFLINE_STAGES],
                     app_handoff=proof))
    (inside / "evidence.json").write_bytes(ev)
    decision = dict(decision="PASS", finding_count=0, not_applicable=[])
    stamp = f.NOW.isoformat()
    promote, finish = (req[k]["payload"] for k in ("promotion","finalization"))
    promote.update(develop_build=460, decision=decision, policy_sha256=sha64, evidence_sha256=sha64,
                   develop_image_digest=None, created_at=stamp)
    finish.update(decision=decision, started_at=stamp, finished_at=stamp, evidence_sha256=sha(ev))
    base = "http://shiba-docker-nexus-dev:8081"
    directory = f"{base}/repository/raw-artifacts/{d.PRODUCT}/prod/{d.VERSION}-274-{f.COMMIT[:7]}"
    binary = f"{d.PRODUCT}-prod-{d.VERSION}"
    finish["manifest"].update(IMAGE_REF=ref, NEXUS_ARTIFACT_URL=directory + "/" + binary)
    def seal(obj):
        return d.deploy.control.sign(obj, f.FIXTURE)
    req.update(prod_build=274, promotion=seal(promote), finalization=seal(finish), evidence_sha256=sha(ev))
    request = encode(seal(req))
    (inside / "deployment-request.json").write_bytes(request)
    archive = sha(d.publication.delivery_archive(binary, sha(f.APP), encode(req["promotion"]), encode(req["finalization"])))
    publication = dict(schema_version=1, kind="nexus-product-delivery-evidence", status="VERIFIED", disposition="published",
                       product=d.PRODUCT, version=d.VERSION, commit=f.COMMIT, prod_build=274, image_digest=digest,
                       binary_url=directory + "/" + binary, binary_sha256=sha(f.APP),
                       archive_url=f"{directory}/delivery-evidence-{archive}.tar", archive_sha256=archive)
    auth = dict(coordinator_job=i.COORD, coordinator_build="316", source_job=d.PRODUCT + "/develop",
                source_build=460, source_commit=d.SOURCE, authorized_by="isolated")
    (inside / "release-authorization.json").write_bytes(encode(auth))
    (inside / "nexus-delivery-evidence.json").write_bytes(encode(seal(publication)))
    return sha(request)


def exercise(role, link, root):
    inside, trust, output = [root / name for name in ("input", "trust", "output")]
    for folder in (inside, trust, output):
        folder.mkdir()
    queue = dict(role=role, job=i.JOBS[role], node="shiba-omlx-owner-" + role + "-1164", coordinator_job=i.COORD,
                 build=1, executor=0, coordinator_build=316, queue_id=5 if role=="delivery" else 7,
                 task_id=6 if role=="delivery" else 8, coordinator_queue_id=2)
    env = dict(SHIBA_ISSUER_ROLE=role, JOB_NAME=queue["job"], NODE_NAME=queue["node"], EXECUTOR_NUMBER="0",
               BUILD_NUMBER="1", SHIBA_COORDINATOR_JOB=i.COORD, SHIBA_COORDINATOR_BUILD="316")
    key = i.openssl("genpkey", "-algorithm", "Ed25519")
    der = i.openssl("pkey", "-pubout", "-outform", "DER", stdin=key)
    env["SHIBA_" + role.upper() + "_ED25519"] = key.decode()
    if role == "delivery":
        env["SHIBA_RECEIPT_FILE"] = "fixture"
    (inside / "admission.json").write_bytes(encode(queue))
    t = dict(scope="shiba-prod-owner-1.1.64", role=role, source=d.SOURCE, library=i.LIBRARY, mode="normal",
             admission_sha256=sha(encode(queue)), review_sha256=sha64, operation_id="4"*32, authorized_by="lab",
             authorization_source_sha256="3"*64, expires_at=(i.now()+dt.timedelta(minutes=5)).isoformat(),
             plan_sha256=None, delivery_sha256=None)
    if role == "delivery":
        d.ROOT = sha(der[12:])
        old = dict(kind="shiba/native-owner-host-approval-delivery/v1", issuer=dict(job=d.archive.JOB, build=4),
                   product=d.PRODUCT, environment="prod", sources=dict(app_source=d.PRIOR["source_commit"]),
                   activation_authorized=False, rollback_execution_authorized=False,
                   candidate=dict(owner={k:d.PRIOR[k] for k in ("version","manifest_sha256","binary_sha256")}))
        prev = signed(old, key)
        d.PRIOR["delivery_sha256"] = sha(prev)
        (trust / "owner-delivery.json").write_bytes(prev)
        t["request_sha256"] = builder(inside)
    else:
        i.ACTIVATION = sha(der[12:])
        pub = (link / "test.der").read_bytes()
        d.ROOT = sha(pub[12:])
        (trust / "owner-signing-public.der").write_bytes(pub)
        envelope = (link / "test.json").read_bytes()
        (inside / "delivery.json").write_bytes(envelope)
        body = d.verify(envelope, pub)
        d.PRIOR["delivery_sha256"] = body["prior_owner"]["delivery_sha256"]
        t.update(delivery_sha256=sha(envelope), request_sha256=body["issuer"]["request_sha256"])
        plan = dict(kind="shiba/native-owner-offline-plan/v1", delivery_sha256=sha(envelope),
                    target_files={k:sha64 for k in i.FILES}, target_helper=f.PINS[d.archive.SHARED_HELPER],
                    previous_helper=d.PRIOR["shared_helper_sha256"], predecessor_sha256=sha64, approval_review=i.APPROVAL,
                    compatibility=i.COMPAT, controls=i.CONTROLS, request_sha256=t["request_sha256"],
                    rollback_execution_authorized=False)
        raw = encode(plan) + b"\n"
        (inside / "plan.json").write_bytes(raw)
        t["plan_sha256"] = sha(raw)
        auth = {k: t[k] for k in ("scope","operation_id","plan_sha256","request_sha256","authorized_by","expires_at",
                                    "review_sha256","authorization_source_sha256")}
        auth.update(kind="shiba/native-owner-offline-activation-request/v1", issued_at=i.now().isoformat())
        (inside / "activation-request.json").write_bytes(encode(auth))
    t["operation_id"] = t["request_sha256"][:32]
    if role == "activation":
        auth["operation_id"] = t["operation_id"]
        (inside / "activation-request.json").write_bytes(encode(auth))
    record = trust / "operation.json"
    record.write_bytes(encode(t))
    for field, value in dict(task_id=2, build=True, coordinator_build=315, executor=1, role="other", job="x",
                              node="x", coordinator_job="x", recovery=True).items():
        with reject(field):
            i.check_queue(dict(queue, **{field:value}), env)
    with reject("both credentials"):
        i.check_queue(queue, dict(env, SHIBA_DELIVERY_ED25519="x", SHIBA_ACTIVATION_ED25519="x"))
    def instance():
        return i.Provider(d, inside, trust, output, env.copy())
    def complete(obj):
        return obj.activation() if role == "activation" else obj.delivery(f.FIXTURE)
    with reject("expired"):
        record.write_bytes(encode(dict(t, expires_at=(i.now()-dt.timedelta(seconds=1)).isoformat())))
        instance()
    record.write_bytes(encode(t))
    worker = instance()
    for name in (["deployment-request.json","app.tar","evidence.json","nexus-delivery-evidence.json"] if role == "delivery"
                 else ["delivery.json","plan.json","activation-request.json"]):
        path = inside / name
        clean = path.read_bytes()
        path.write_bytes(clean[:-1]+b"x")
        with reject("tampered "+name):
            complete(worker)
        path.write_bytes(clean)
    if role == "activation":
        for field, value in dict(authorized_by="stranger", authorization_source_sha256=sha64,
                                  rollback_execution_authorized=True, plan_sha256=sha64).items():
            (inside / "activation-request.json").write_bytes(encode(dict(auth, **{field:value})))
            with reject(field):
                complete(worker)
        (inside / "activation-request.json").write_bytes(encode(auth))
    assert not list(output.iterdir())
    result = complete(worker)
    worker.publish(result)
    with reject("same worker"):
        complete(worker)
    with reject("duplicate claim"):
        complete(instance())
    with reject("duplicate output"):
        worker.publish(result)
    assert set(p.name for p in output.iterdir()) == {"claim.json","envelope.json"}
    if role == "delivery":
        assert d.verify(result, der)["activation_authorized"] is False
        i.unique(link, "test.der", der)
        i.unique(link, "test.json", result)
    else:
        grant = d.archive.decode(base64.b64decode(d.archive.decode(result)["payload"], validate=True))
        assert grant["authorization_sha256"] == sha(encode(auth))
        assert grant["rollback_execution_authorized"] is False and grant["plan_sha256"] == sha(raw)
    print(json.dumps(dict(role=role, synthetic=True, rejected=negatives, verified=True, release_authority=False)))


if __name__ == "__main__":
    assert sys.flags.isolated and sys.flags.dont_write_bytecode and not sys.flags.optimize
    with tempfile.TemporaryDirectory() as tmp:
        exercise(sys.argv[1], Path(sys.argv[2]), Path(tmp).resolve())
