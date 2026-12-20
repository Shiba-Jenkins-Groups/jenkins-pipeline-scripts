"""Trusted Shiba 1.1.64 delivery only. No CLI, key import, job dispatch or installation.

The registered isolated issuer supplies the immutable request, the same OCI
archive used by the builder, a one-use grant and the dedicated signing service.
No product code, native executable or archive-provided script is run here.
"""
import base64
import datetime as dt
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import tarfile
import tempfile


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy = load("release-deploy")
publication = load("release-nexus-evidence")
archive = load("release-host-approval-delivery")
require, encode = archive.require, deploy.gate.canonical
PRODUCT = "shiba-go-ditch-api-project"
VERSION = "1.1.64"
SOURCE = "6ea3458a48b18f6757044bc3261b3b31ecad98f6"
PREVIOUS = "8a81c616a91f782a1268cfd55a9491cd9e4c2750"
COORDINATOR = "3f0e5340c78d7f3fdbdff15c0528fefd777f994d"
TREE = "ea5cdeb4f658eb944f4c34277ba90a6678ba35cd"
APP_LIBRARY = "b29d5f81cd4454b61ef7bd91e337b3b525fcf925"
ISSUER = "shiba-release-automation/shiba-host-approval-sign-only/omlx-owner-1164"
ROOT = "8bc49ad1a0e6e66f10d91e3065400125b30a189f2eb6274056c559a2c99e0643"
PRIOR = {
    "version": "1.1.58", "source_commit": "a9bb60c67235af957185d88be2a91bb62a50d9ac",
    "delivery_sha256": "66ee05bed786f52b540bb37103dbf0eaae2c88b652702077afafcf79abb329f2",
    "manifest_sha256": "87926fa60760be8281faea0cdaa21fd9f0e305e3d55758b9f7bf5dfd35504a9d",
    "binary_sha256": "294ca7fe65dd460e3463c955897cbedc370bf944ad344dac0ad6323bd7b5cb96",
    "shared_helper_sha256": "3f8fe5ea957b43611455cfdac12206cff2e8033a3e8e4c81595920c1855133ea",
}
# Product companions only. No host-service version, credentials or host measurements.
COMPANIONS = {
    "service-consumer-admission.py": "0b4263a62c003f3115bc427182a984ad55624f9dfd4b9af6bbdf45bfb738a3de",
    "app.sh": "5348be10de5472952b1c587e8cc0e0f646621b447057ad953a2df0f255a6d9a5",
    "minio.sh": "d285ce9f6245b2652ddcb40cbc0fdadaf476f2773e142d5b83efe3356ab35c22",
    "notify.sh": "d54f29cc03e00ab5900d70ef3381316b4abe0b36317bfee12cf2ed79a522a5e5",
    "ocrsvc.sh": "2baa6c1fd98c4ef37832cb214b0ad581ab55f1ebe2f673be6ab0cdf9b6e12825",
    "ollama.sh": "c99edafd107301bff825956f7aa1752f3910dd364f80ee3c886556e3824920d9",
    "omlx.sh": "599af09e880d99c103a9578f1747d2c945b672dbb8c21570d5f5caa9c638d74d",
    "recognition.sh": "2a71266257d438e49c57d920c8bee2c3c20d5277660357e8d4316a6a06b436fd",
    "service-control-prepare-ocr-migration.py": "bce3851eb50d531aea5ee46c2f0b1ee32738a18a59749104683e1fd0f84a21ee",
}
DIST = "app/service-control-dist/"
NORMAL = {"schema_version", "kind", "product", "finalization", "promotion", "prod_job",
          "prod_build", "commit", "version", "image", "digest", "decision", "created_at",
          "library_revision", "deployment_script_revision", "expires_at", "evidence_sha256"}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def authenticate(signed, key, now):
    # Restrict the route before loading any legacy recovery code.
    require(set(signed) == {"payload", "signature"} and set(signed["payload"]) == NORMAL
            and signed["payload"]["schema_version"] == 2, "ordinary release only")
    request = deploy.request_identity(signed, key, now)
    promotion = request["promotion"]["payload"]
    final = request["finalization"]["payload"]
    merge = request["commit"]
    require(request["version"] == VERSION and request["product"] == PRODUCT
            and merge == request["deployment_script_revision"] and merge not in {PREVIOUS, SOURCE, "0"*40}
            and request["library_revision"] == promotion["library_revision"] == COORDINATOR
            and promotion["source_commit"] == SOURCE and promotion["previous_prod_commit"] == PREVIOUS
            and type(promotion["develop_build"]) is int and promotion["develop_build"] > 0
            and archive.hex_value(request["evidence_sha256"]), "wrong App promotion")
    published = final["manifest"]
    require(published["IMAGE_DIGEST"] == request["digest"] and published["GIT_COMMIT"] == merge
            and published["IMAGE_REF"] == f"localhost:9290/{PRODUCT}/prod/{VERSION}:{request['prod_build']}"
            and published["RELEASE_TAG"] == "v" + VERSION and archive.hex_value(final["artifact_sha256"]),
            "wrong published artifact")
    return request


def inspect_layers(tar, layers, commit, app_sha):
    # All descriptors have already been verified against the signed manifest.
    # Refuse shadowing across layers, even for a byte-identical second entry.
    expected = {"app/app"} | {DIST + n for n in archive.OWNER_FILES | {"manifest.json"}}
    actual = {}
    for blob in layers:
        with tar.extractfile(blob) as f, tarfile.open(fileobj=f, mode="r|*") as layer:
            for item in layer:
                path = archive.safe_member_name(item)
                require(path not in {".wh.app", ".wh..wh..opq"} and not path.startswith("app/.wh."),
                        "opaque or removed App layer")
                if path in {"app", DIST[:-1]}:
                    require(item.isdir(), "redirected App directory")
                    continue
                if path != "app/app" and not path.startswith(DIST):
                    continue
                require(path in expected and path not in actual and item.isreg() and not item.issparse()
                        and item.uid == item.gid == 65532, "unsafe App member")
                executable = path in {"app/app", DIST + archive.OWNER_BINARY}
                require(item.mode == (0o755 if executable else 0o644), "unexpected member permissions")
                if path == "app/app":
                    require(item.mode & 0o111 and 0 < item.size <= archive.APP_BINARY_LIMIT, "invalid App binary")
                    with layer.extractfile(item) as app:
                        header = app.read(20)
                        require(len(header) == 20 and header[:7] == b"\x7fELF\x02\x01\x01"
                                and struct.unpack("<HH", header[16:])[0] in {2, 3}
                                and struct.unpack("<HH", header[16:])[1] == 183, "invalid Linux arm64 executable")
                        actual[path] = archive.stream_hash(app, archive.APP_BINARY_LIMIT, header)
                    continue
                name = path[len(DIST):]
                limit = archive.NATIVE_LIMIT if name == archive.OWNER_BINARY else archive.JSON_LIMIT
                raw = archive.member_bytes(layer, item, limit)
                actual[path] = sha(raw)
                if name == archive.OWNER_BINARY:
                    require(item.mode & 0o111 and len(raw) >= 16 and struct.unpack("<II4xI", raw[:16])
                            == (0xFEEDFACF, 0x0100000C, 2), "invalid Darwin arm64 executable")
                elif name == "manifest.json":
                    manifest = archive.native_manifest(raw, commit, VERSION)
    require(set(actual) == expected and actual["app/app"] == app_sha, "missing or wrong App content")
    binary = actual[DIST + archive.OWNER_BINARY]
    require(binary != PRIOR["binary_sha256"] and manifest == {**COMPANIONS, archive.OWNER_BINARY: binary}
            and all(actual[DIST + key] == value for key, value in manifest.items()), "native Owner bytes differ")
    return dict(platform="darwin/arm64", version=VERSION, source_commit=commit, binary_sha256=binary,
                manifest_sha256=actual[DIST + "manifest.json"], shared_helper_sha256=manifest[archive.SHARED_HELPER])


def checked_layers(tar, files, manifest, config):
    descs = manifest["layers"]
    root = config["rootfs"]
    require(config.get("variant", "v8") == "v8" and root["type"] == "layers"
            and len(root["diff_ids"]) == len(descs), "incomplete layer history")
    layers = []
    for desc, diff in zip(descs, root["diff_ids"]):
        require(not {"urls", "data"}.intersection(desc) and desc["size"] <= 256 << 20, "inadmissible layer")
        item = archive.descriptor(tar, files, desc, archive.OCI_LAYERS)
        with tar.extractfile(item) as stream:
            if desc["mediaType"].endswith("+gzip"):
                with gzip.GzipFile(fileobj=stream) as expanded:
                    actual = archive.stream_hash(expanded, 256 << 20)
            else:
                actual = desc["digest"][7:]
        require(diff == "sha256:" + actual, "layer content mismatch")
        layers.append(item)
    if "manifest.json" in files:
        legacy = json.loads(archive.member_bytes(tar, files.pop("manifest.json")), object_pairs_hook=archive.pairs)
        require(isinstance(legacy, list) and len(legacy) == 1
                and legacy[0]["Config"] == "blobs/sha256/" + manifest["config"]["digest"][7:]
                and legacy[0]["Layers"] == ["blobs/sha256/" + row["digest"][7:] for row in descs],
                "Docker metadata conflicts with OCI")
    return layers


def handoff(raw, request):
    require(0 < len(raw) <= 4 << 20 and sha(raw) == request["evidence_sha256"], "unsigned builder evidence")
    evidence = archive.decode(raw)
    deploy.gate.app_handoff(evidence)
    vm = evidence["app_handoff"]["handoff"]
    image = vm["candidate"]
    require(evidence["trusted"] is True and evidence["product"] == PRODUCT and evidence["gate"] == "deployment"
            and evidence["version"] == VERSION and evidence["commit"] == request["commit"]
            and evidence["immutable_image"] == request["image"] and evidence["build"] == request["prod_build"]
            and vm["tree"] == TREE and vm["library"] == APP_LIBRARY and image["format"] == "oci"
            and image["manifest"] == request["digest"] and type(image["bytes"]) is int
            and 0 < image["bytes"] <= 512 << 20, "unrelated candidate handoff")
    return image


def candidate(path, request, attested):
    # Immutable snapshot. Never parse from a mutable pathname after hashing.
    blob = archive.read_bytes(path, 512 << 20)
    require(len(blob) == attested["bytes"] and sha(blob) == attested["archive_sha256"], "OCI archive changed")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as tar:
        files = archive.archive_inventory(tar)
        require(archive.decode(archive.member_bytes(tar, files.pop("oci-layout"))) ==
                {"imageLayoutVersion": "1.0.0"}, "bad OCI version")
        index = archive.decode(archive.member_bytes(tar, files.pop("index.json")))
        require(index["schemaVersion"] == 2 and len(index["manifests"]) == 1, "ambiguous image")
        selected = index["manifests"][0]
        platform = selected.get("platform", {"os": "linux", "architecture": "arm64"})
        kind = "application/vnd.oci.image.index.v1+json"
        require(index.get("mediaType", kind) == kind and platform.get("os") == "linux"
                and platform.get("architecture") == "arm64" and platform.get("variant", "v8") == "v8"
                and selected["digest"] == request["digest"] == attested["manifest"], "not the published candidate")

        def read(desc, kind):
            require(not {"urls", "data"}.intersection(desc), "external or inline descriptor")
            return archive.decode(archive.member_bytes(tar, archive.descriptor(tar, files, desc, {kind})))

        manifest = read(selected, archive.OCI_MANIFEST)
        require(manifest["schemaVersion"] == 2 and manifest["mediaType"] == archive.OCI_MANIFEST
                and 0 < len(manifest["layers"]) <= 40, "invalid layers")
        config = read(manifest["config"], archive.OCI_CONFIG)
        require(manifest["config"]["digest"] == attested["config"]
                and config["rootfs"]["diff_ids"] == attested["diff_ids"], "different OCI configuration")
        layers = checked_layers(tar, files, manifest, config)
        runtime, app_sha = config["config"], request["finalization"]["payload"]["artifact_sha256"]
        labels = runtime["Labels"]
        expect = {"app.name": PRODUCT, "app.branch": "prod", "app.version": VERSION,
                  "app.build": str(request["prod_build"]), "app.artifact.sha256": app_sha,
                  "org.opencontainers.image.revision": request["commit"], "app.ops.service-control-owner": "1",
                  "app.ops.paired-backup-verify": "1", "app.tag": "", "maintainer": "shiba-dev"}
        require(not files and config["os"] == "linux" and config["architecture"] == "arm64"
                and runtime["User"] == "nonroot:nonroot" and runtime["WorkingDir"] == "/app"
                and runtime["Entrypoint"] == ["/app/app", "config/config.yaml"]
                and labels == expect and app_sha == attested["artifact_sha256"], "bad App image binding")
        return inspect_layers(tar, layers, request["commit"], app_sha)


def verify(raw, der):
    require(len(der) == 44 and der[:12] == archive.ED25519_DER_PREFIX and sha(der[12:]) == ROOT,
            "wrong delivery root")
    envelope = archive.decode(raw)
    require(set(envelope) == {"payload", "signature"}, "invalid delivery envelope")
    message, signature = (base64.b64decode(envelope[k], validate=True) for k in ("payload", "signature"))
    require(0 < len(message) <= archive.JSON_LIMIT and len(signature) == 64, "invalid delivery fields")
    with tempfile.TemporaryDirectory(prefix="shiba-owner-public-") as directory:
        folder = Path(directory)
        for name, data in (("public", der), ("payload", message), ("signature", signature)):
            (folder / name).write_bytes(data)
        tool = "/opt/homebrew/opt/openssl@3/bin/openssl" if Path("/System/Library").exists() else "/usr/bin/openssl"
        result = subprocess.run([tool, "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                                 "-inkey", "public", "-in", "payload", "-sigfile", "signature"],
                                cwd=folder, env={"OPENSSL_CONF": "/dev/null"}, capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=10)
        require(result.returncode == 0, "Ed25519 readback failed")
    return archive.decode(message)


def predecessor(raw, public):
    require(sha(raw) == PRIOR["delivery_sha256"], "expected incumbent delivery #4")
    body = verify(raw, public)
    owner = body["candidate"]["owner"]
    require(body["kind"] == "shiba/native-owner-host-approval-delivery/v1"
            and body["issuer"]["job"] == archive.JOB and body["issuer"]["build"] == 4
            and body["product"] == PRODUCT and body["environment"] == "prod"
            and body["sources"]["app_source"] == PRIOR["source_commit"]
            and all(owner[k] == PRIOR[k] for k in ("version", "manifest_sha256", "binary_sha256"))
            and body["activation_authorized"] is body["rollback_execution_authorized"] is False,
            "wrong delivery predecessor")


def published(request, key, proof, upstream):
    """Only read the original coordinator's receipts, before the deployment."""
    require(set(proof) == {"release-authorization.json", "nexus-delivery-evidence.json"},
            "missing normal release proofs")
    auth = archive.decode(proof["release-authorization.json"])
    expected = dict(coordinator_job=f"shiba-release-automation/{PRODUCT}-auto-release",
                    coordinator_build=str(upstream), source_job=PRODUCT + "/develop",
                    source_build=request["promotion"]["payload"]["develop_build"], source_commit=SOURCE)
    require(isinstance(auth.get("authorized_by"), str) and auth["authorized_by"].strip()
            and encode(auth) == encode(dict(expected, authorized_by=auth["authorized_by"])), "wrong coordinator")
    promo, final = encode(request["promotion"]), encode(request["finalization"])
    # The fixed CI archive location is only used for offline receipt equality.
    sealed, binary, url, directory, build = publication.release_identity(
        promo, final, key, "http://shiba-docker-nexus-dev:8081")
    digest = sha(publication.delivery_archive(binary, sealed["artifact_sha256"], promo, final))
    expected = dict(schema_version=1, kind="nexus-product-delivery-evidence", status="VERIFIED",
                    disposition="published", product=PRODUCT, version=VERSION, commit=request["commit"],
                    prod_build=request["prod_build"], image_digest=request["digest"], binary_url=url,
                    binary_sha256=sealed["artifact_sha256"], archive_sha256=digest,
                    archive_url=f"{directory}/delivery-evidence-{digest}.tar")
    raw = proof["nexus-delivery-evidence.json"]
    envelope = archive.decode(raw)
    require(build == request["prod_build"] and set(envelope) == {"payload", "signature"}
            and raw == encode(envelope) and encode(deploy.control.verify(envelope, key)) == encode(expected),
            "publication was not verified for this candidate")
    return dict(coordinator_build=upstream, publication_sha256=sha(raw),
                authorization_sha256=sha(proof["release-authorization.json"]))


def issue(issuer, signed, key, oci, previous, evidence, *, registered_library, registered_review):
    """Only a registered provider can supply this object, never a Jenkins parameter.

    The provider owns the immutable classpath, admission checks, pinned source,
    restricted Ed25519 key and durable one-use ledger. It must authenticate the
    approved registration, job, queue, upstream and archive before entry.
    Normal mode must exclude backfill, prepared, resumed, published-recovery
    and revalidation jobs using the complete authenticated upstream inventory.
    """
    now = dt.datetime.now(dt.timezone.utc)
    raw_request = encode(signed)
    signed = archive.decode(raw_request)
    req = authenticate(signed, key, now)
    request_hash = sha(raw_request)
    admission = encode(issuer.admission())
    binding = archive.decode(admission)
    require(set(binding) == {"job", "build", "library_revision", "request_sha256", "review_sha256",
                             "coordinator_build", "mode"}
            and type(binding["coordinator_build"]) is int and binding["coordinator_build"] > 0
            and binding["mode"] == "normal"
            and binding["job"] == ISSUER and type(binding["build"]) is int and binding["build"] > 0
            and archive.hex_value(registered_library, archive.COMMIT)
            and binding["library_revision"] == registered_library != "0"*40
            and binding["review_sha256"] == registered_review != "0"*64
            and binding["request_sha256"] == request_hash and archive.hex_value(binding["review_sha256"]),
            "issuer admission missing")
    public = issuer.public_der()
    predecessor(previous, public)
    receipt = published(req, key, issuer.original_receipts(), binding["coordinator_build"])
    attested = handoff(evidence, req)
    native = candidate(oci, req, attested)
    issued = dt.datetime.now(dt.timezone.utc)
    require(encode(req) == encode(authenticate(signed, key, issued)) and sha(encode(signed)) == request_hash
            and admission == encode(issuer.admission()), "changed release or authorization")
    payload = dict(schema_version=1, kind="shiba/native-owner-offline-delivery/v1",
                   product=PRODUCT, environment="prod", scope="artifact-delivery-only",
                   activation_authorized=False, rollback_execution_authorized=False,
                   issued_at=issued.isoformat(), issuer=binding, source=SOURCE, promotion=req["commit"],
                   version=VERSION, digest=req["digest"], prod_build=req["prod_build"],
                   coordinator=COORDINATOR, publication=receipt, prior_owner=PRIOR, owner=native,
                   evidence_sha256=req["evidence_sha256"], archive_sha256=attested["archive_sha256"])
    message = encode(payload)
    # A failed or uncertain signature is consumed. No retry or fallback key.
    signature = issuer.sign_once(request_hash, message)
    envelope = encode(dict(payload=base64.b64encode(message).decode(),
                           signature=base64.b64encode(signature).decode()))
    require(encode(verify(envelope, public)) == message, "signed result differs")
    authenticate(signed, key, dt.datetime.now(dt.timezone.utc))
    return envelope
