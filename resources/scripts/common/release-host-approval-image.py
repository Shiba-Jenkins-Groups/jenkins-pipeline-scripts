#!/usr/bin/env python3
"""Verify a local OCI archive in the isolated candidate build lane."""

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(path))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


evidence = module("release_evidence", "release-evidence.py")
runtime = module("runtime_image_verify", "runtime-image-verify.py")
require = evidence.require


def json_member(archive, name):
    member = archive.getmember(name)
    require(member.isfile() and 0 < member.size <= 4 * 1024 ** 2, "invalid OCI metadata member")
    return json.loads(archive.extractfile(member).read(member.size))


def image_descriptor(archive, descriptor):
    digest = descriptor["digest"]
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", digest), "invalid OCI image descriptor digest")
    member = archive.getmember("blobs/sha256/" + digest.removeprefix("sha256:"))
    require(member.isfile() and member.size == descriptor["size"] and 0 < member.size <= 4 * 1024 ** 2,
            "invalid OCI image descriptor")
    raw = archive.extractfile(member).read(member.size)
    require("sha256:" + hashlib.sha256(raw).hexdigest() == digest, "OCI image descriptor digest mismatch")
    return json.loads(raw)


def image_identity(path, commit, number):
    with tarfile.open(path, "r:") as archive:
        require(json_member(archive, "oci-layout") == {"imageLayoutVersion": "1.0.0"}, "unsupported OCI archive layout")
        index = json_member(archive, "index.json")
        descriptors = index["manifests"]
        require(index.get("schemaVersion") == 2 and len(descriptors) == 1, "expected one platform image in the OCI archive")
        manifest = image_descriptor(archive, descriptors[0])
        config = image_descriptor(archive, manifest["config"])
    labels = config["config"]["Labels"]
    require(config.get("os") == "linux" and config.get("architecture") == "arm64"
            and config["config"].get("User") in {"nonroot", "nonroot:nonroot", "65532", "65532:65532"}
            and all(labels.get(name) == value for name, value in {"app.name": evidence.gate.PRODUCT, "app.version": "1.1.58",
                    "app.branch": "prod", "app.build": number, "org.opencontainers.image.revision": commit}.items()),
            "OCI candidate platform, user or pinned source differs")
    return manifest["config"]["digest"], descriptors[0]["digest"]


def docker_load_archive(source, destination, image_id, manifest_digest, tag):
    """Adapt OCI framing for classic Docker, preserving the config and every layer byte."""
    def member(target, name, data, size):
        entry = tarfile.TarInfo(name)
        entry.size = size
        entry.mode = 0o600
        target.addfile(entry, data)

    with tarfile.open(source, "r:") as oci, tarfile.open(destination, "x:") as docker:
        index = json_member(oci, "index.json")
        selected = index["manifests"][0]
        require(selected["digest"] == manifest_digest, "OCI manifest changed before Docker load")
        manifest = image_descriptor(oci, selected)
        config_ref = manifest["config"]
        require(config_ref["digest"] == image_id, "OCI image config changed before Docker load")
        image_descriptor(oci, config_ref)
        config_name = image_id.removeprefix("sha256:") + ".json"
        with oci.extractfile("blobs/sha256/" + image_id.removeprefix("sha256:")) as data:
            member(docker, config_name, data, config_ref["size"])
        layer_paths = []
        for number, layer in enumerate(manifest["layers"]):
            digest = layer["digest"]
            require(re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                    and layer["mediaType"] in {"application/vnd.oci.image.layer.v1.tar",
                                               "application/vnd.oci.image.layer.v1.tar+gzip"},
                    "unsupported OCI image layer")
            item = oci.getmember("blobs/sha256/" + digest.removeprefix("sha256:"))
            require(item.isfile() and item.size == layer["size"] and 0 < item.size <= 1 << 30,
                    "OCI image layer size differs")
            with oci.extractfile(item) as data:
                require(hashlib.file_digest(data, "sha256").hexdigest() == digest.removeprefix("sha256:"),
                        "OCI layer digest differs before Docker load")
            name = f"layers/{number}/layer.tar"
            with oci.extractfile(item) as data:
                member(docker, name, data, item.size)
            layer_paths.append(name)
        raw = json.dumps([{"Config": config_name, "RepoTags": [tag], "Layers": layer_paths}]).encode()
        member(docker, "manifest.json", io.BytesIO(raw), len(raw))


def verify_go(reports, commit):
    native = {"messages": evidence.stream_objects((reports / "govulncheck.jsonl").read_text())}
    configs = [item["config"] for item in native["messages"] if "config" in item]
    require(len(configs) == 1 and configs[0].get("scanner_version") and configs[0].get("db_last_modified"),
            "govulncheck did not produce scanner provenance")
    names = ("prod-tests.packages", "dev-tests.packages", "prod-runtime.packages")
    graphs = [{**spec, "goos": "linux", "goarch": "arm64", "cgo_enabled": "0",
               "packages": sorted(set((reports / name).read_text().splitlines()))}
              for spec, name in zip(evidence.PACKAGE_GRAPHS, names)]
    require(all(graph["packages"] for graph in graphs), "Go package graph is incomplete")
    graph = evidence.save(reports, "package-graphs.json", {"schema_version": 1, "complete": True, "commit": commit,
                           "go_version": (reports / "go-version.txt").read_text().strip(), "graphs": graphs})
    findings = evidence.gate.native_findings("govulncheck", native, None)
    ignored = evidence.gate.verified_not_applicable({"commit": commit, "package_graph": graph}, evidence.policy([]),
                                                     reports, {"govulncheck": native}, findings)
    require(all(item["id"] in ignored for item in findings), "govulncheck reports an unapproved vulnerability")


def verify_image(output, reports, commit, number):
    path = output / "app-image.tar"
    image_id, digest = image_identity(path, commit, number)
    # Use a local image ID derived from the archived config, with a unique
    # sign-only label. The release path's immutable registry check stays intact.
    known = runtime.docker("image", "inspect", image_id, check=False).returncode == 0
    require(not known, "sign-only image identity unexpectedly already exists")
    try:
        with tempfile.TemporaryDirectory(prefix=".docker-load-", dir=output) as temporary:
            load_tar = Path(temporary) / "docker.tar"
            tag = f"shiba-host-approval-verify:{number}-{image_id[7:19]}"
            docker_load_archive(path, load_tar, image_id, digest, tag)
            runtime.docker("load", "--input", str(load_tar), timeout=300)
        loaded = json.loads(runtime.docker("image", "inspect", image_id).stdout)
        require(len(loaded) == 1 and loaded[0]["Id"] == image_id, "Docker did not load the exact OCI archive config")
        raw = output / "trivy-image.json"
        scan_env = {key: value for key, value in os.environ.items() if not key.startswith("TRIVY_")}
        result = subprocess.run(["trivy", "--cache-dir", str(reports / "trivy-cache"), "--config", "/dev/null", "image",
                                 "--image-src", "docker", "--scanners", "vuln", "--format", "json",
                                 "--exit-code", "0", "--severity", ",".join(sorted(evidence.gate.SEVERITIES)),
                                 "--ignorefile", "/dev/null", "--ignore-unfixed=false", "--ignore-status", "",
                                 "--ignore-policy", "", "--output", str(raw), image_id], env=scan_env, timeout=900)
        require(result.returncode == 0, "Trivy image scan failed")
        scan = json.loads(raw.read_bytes())
        require(scan.get("SchemaVersion") == 2 and scan.get("Metadata", {}).get("ImageID") == image_id
                and isinstance(scan.get("Results"), list) and scan["Results"], "Trivy evidence does not describe the exact OCI image")
        require(not any(target.get("Vulnerabilities") for target in scan["Results"]), "Trivy reports an unapproved image vulnerability")
        original_identity = runtime.identity
        try:
            runtime.identity = lambda _: (evidence.gate.PRODUCT, image_id, commit)
            report = runtime.verify(reports)
        finally:
            runtime.identity = original_identity
        report.update(profile="sign-only-local-oci", oci_manifest_digest=digest, activation_authorized=False)
        (output / "isolated-startup.json").write_text(json.dumps(report, sort_keys=True) + "\n")
    finally:
        if runtime.docker("image", "inspect", image_id, check=False).returncode == 0:
            runtime.docker("image", "rm", image_id)


if __name__ == "__main__":
    # This script never gets writer/signing credentials or touches a registry.
    root = Path.cwd()
    commit, number = os.environ["DELIVERY_APP_SOURCE"], os.environ["BUILD_NUMBER"]
    try:
        verify_go(root / "reports", commit)
        verify_image(root / "outgoing", root / "reports", commit, number)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, tarfile.TarError, RuntimeError) as error:
        print("Sign-only image verification failed: " + (str(error) if isinstance(error, evidence.gate.InvalidEvidence)
              else type(error).__name__), file=sys.stderr)
        sys.exit(1)
