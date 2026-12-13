#!/usr/bin/env python3
"""Refresh the two release scanner databases through one managed entrypoint."""
import argparse
import calendar
import datetime as dt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import zipfile

HARBOR_IMAGE = "goharbor/trivy-adapter-photon:v2.15.5"
HARBOR_CACHE = "/home/scanner/.cache/trivy"


def run(argv):
    result = subprocess.run(argv, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise RuntimeError(f"managed scanner command failed: {argv[0]}")
    return result.stdout


def refresh(cache, prefix=()):
    command = [*prefix, "trivy", "--cache-dir", str(cache), "image",
               "--download-db-only", "--no-progress"]
    run(command)
    raw = run([*prefix, "trivy", "--cache-dir", str(cache), "--version", "--format", "json"])
    value = json.loads(raw)
    db = value.get("VulnerabilityDB") or {}
    if not value.get("Version") or not db.get("UpdatedAt") or not db.get("NextUpdate"):
        raise RuntimeError("scanner database provenance unavailable")
    return {"scanner_version": value["Version"], "updated_at": db["UpdatedAt"],
            "next_update": db["NextUpdate"]}


def harbor_container():
    raw = run(["docker", "ps", "--filter", "label=com.docker.compose.service=trivy-adapter",
               "--filter", "status=running", "--format", "{{json .}}"])
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if len(rows) != 1:
        raise RuntimeError("exactly one running Harbor Trivy adapter is required")
    container = rows[0].get("ID", "")
    if not re.fullmatch(r"[0-9a-f]{12,64}", container) or rows[0].get("Image") != HARBOR_IMAGE:
        raise RuntimeError("Harbor Trivy adapter identity changed")
    return container


# A dedicated owner mounts this batch before starting the single-use coordinator.
# Do not take paths, pins, commands or refresh results from the Jenkinsfile or workspace.
ROOT = Path("/run/shiba-release-scanner")
JOB = "shiba-release-automation/shiba-go-ditch-api-project-auto-release"
NODE = "shiba-app-release-coordinator"
ROUTES = {"base": "shiba-ci-gcr/v2/distroless/static-debian13",
          "kit": "shiba-ci-hub/v2/moby/buildkit", "go": "shiba-ci-govuln",
          "trivy": "shiba-ci-ghcr/v2/aquasecurity/trivy-db"}
SDK = "go1.27.5"
SDK_SHA = "6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb"
TOOL = "golang.org/x/vuln/cmd/govulncheck@v1.10.0"
LIMIT = 96 << 20
ZERO = "0001-01-01T00:00:00Z"


def need(condition, message):
    if not condition:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pin(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) and value != "0" * 64


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def document(data):
    def unique(items):
        obj = dict(items)
        need(len(obj) == len(items), "ambiguous evidence")
        return obj

    def invalid(_):
        raise ValueError("nonfinite evidence")
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)


def instant(value):
    # Preserve Go/OCI nanosecond precision, including at NextUpdate.
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
                         r"(?:\.([0-9]{1,9}))?(?:Z|\+00:00)", value)
    need(match, "invalid UTC time")
    seconds = dt.datetime.fromisoformat(match[1] + "+00:00")
    return calendar.timegm(seconds.utctimetuple()) * 10**9 + int((match[2] or "").ljust(9, "0"))


def isolated_mount():
    need(sys.flags.isolated and sys.dont_write_bytecode and not sys.flags.optimize and
         sys.version_info >= (3, 11) and sys.platform == "linux" and os.geteuid() != 0,
         "isolated Linux worker required")
    need(ROOT.resolve(strict=True) == ROOT and ROOT.is_dir() and not os.access(ROOT.parent, os.W_OK),
         "untrusted scanner root")
    mounts = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()]
    here = [m for m in mounts if m[4] == str(ROOT) or m[4].startswith(str(ROOT) + "/")]
    need(len(here) == 1 and here[0][4] == str(ROOT) and "ro" in here[0][5].split(",")
         and os.statvfs(ROOT).f_flag & os.ST_RDONLY, "separate read-only scanner mount required")


def read(name, limit=65536, *, checksum=False, executable=False):
    path = ROOT / name
    need(path.is_relative_to(ROOT) and path.resolve(strict=True) == path, "unsafe input path")
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == ROOT.stat().st_dev
         and 0 < info.st_size <= limit and not info.st_mode & 0o7022
         and (not executable or os.access(path, os.X_OK)), "invalid scanner input")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        need(os.path.samestat(info, os.fstat(stream.fileno())), "replaced scanner input")
        if checksum:
            result = {"bytes": info.st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
        else:
            result = stream.read(limit + 1)
            need(len(result) == info.st_size, "short read")
        after = os.fstat(stream.fileno())
        need((after.st_ctime_ns, after.st_size) == (info.st_ctime_ns, info.st_size), "changed scanner input")
        return result


def bound(name, expected):
    raw = read(name)
    need(pin(expected) and sha(raw) == expected, "detached scanner evidence")
    return document(raw)


def private_supply(pair, supply, batch):
    # Match the operator's approved_routes contract. Aliases require the original
    # reviewed, nonsecret provisioning record and its independent owner pin.
    routes = ROUTES
    access = pair["provision_sha256"]
    need(access == supply["provision_sha256"] == batch.get("provision_sha256"), "mixed Nexus bindings")
    if access is not None:
        proof = bound("provision.json", access)
        names = proof["repositories"]
        need(set(names) == set(routes) and len(set(names.values())) == 4 and
             all(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._-]{0,120}", v) and ".." not in v
                 for v in names.values()), "invalid Nexus aliases")
        permissions = sorted("nx-repository-view-" + ("raw" if k == "go" else "docker") +
                             "-" + name + "-read" for k, name in names.items())
        need(proof["schema"] == "shiba-supply-access/v1" and proof["status"] == "VERIFIED" and
             proof["principal"] == "shiba-ci-supply-reader" and proof["role"] == "shiba-ci-supply-read" and
             proof["pending"] is None and proof["reader_admin_http"] == 403 and
             proof["privileges"] == permissions and proof["upstream"] == {
                 "base": "https://gcr.io", "kit": "https://registry-1.docker.io",
                 "trivy": "https://ghcr.io", "go": "https://vuln.go.dev/"} and
             set(proof["anonymous"]) == set(routes) and all(code in (401, 403)
             for code in proof["anonymous"].values()), "unverified Nexus provisioning")
        routes = {k: names[k] + v[len(v.split("/")[0]):] for k, v in routes.items()}
    for row, schema, extra in ((pair, "shiba-trivy-pair/v1", {"java-db"}), (supply, "shiba-supply/v1", set())):
        need(row["schema"] == schema and row["scope"] == "LOCAL" and row["scanner_run"] is False
             and row["release_authority"] is False and row["origin"] == "127.0.0.1:9190"
             and row["routes"] == routes and set(row["anonymous"]) == set(routes) | extra
             and all(code in (401, 403) for code in row["anonymous"].values()), "private Nexus required")
    tools = pair["tools"]
    selected = supply["tools_sha256"]
    need(set(tools) == {"trivy_pair.py", "supply.py", "builder.py"} and all(map(pin, tools.values()))
         and tools["supply.py"] == selected["supply"] and tools["builder.py"] == selected["builder"]["builder.py"]
         and supply["platform"] == "linux/arm64", "mixed supply tools")


def trivy_inputs(pair, supply):
    # Same upstream snapshot. Separate fetches may have different DownloadedAt.
    need(set(pair["snapshots"]) == {"db", "java-db"}, "incomplete Trivy pair")
    files = {}
    for role, version, filename in (("db", 2, "trivy.db"), ("java-db", 1, "trivy-java.db")):
        info = pair["snapshots"][role]
        meta = info["metadata"]
        need(set(meta) == {"Version", "UpdatedAt", "NextUpdate", "DownloadedAt"}
             and type(meta["Version"]) is int and meta["Version"] == version
             and encode(info["official"]) == encode(dict(meta, DownloadedAt=ZERO))
             and pin(info["official_sha256"]) and type(info["compressed_bytes"]) is int
             and 0 < info["compressed_bytes"] <= 2 << 30
             and all(info[k].startswith("sha256:") and pin(info[k][7:]) for k in ("manifest", "layer"))
             and instant(meta["UpdatedAt"]) <= instant(info["created"]) <= instant(meta["DownloadedAt"])
             <= instant(pair["observed"]) < instant(meta["NextUpdate"]), "invalid Trivy source")
        prefix = "scanner/" + role + "/"
        need({p.name for p in (ROOT / prefix).iterdir()} == {"metadata.json", filename},
             "unrecognized Trivy cache file")
        actual = read(prefix + "metadata.json", 4096)
        need(actual == encode(meta), "Trivy metadata changed")
        files[prefix + "metadata.json"] = {"sha256": sha(actual), "bytes": len(actual)}
        files[prefix + filename] = read(prefix + filename, 4 << 30, checksum=True)
    need(encode(files) == encode(pair["files"]), "Trivy pair changed")
    original, other = pair["snapshots"]["db"], supply["trivy"]
    meta = other["metadata"]
    raw = encode(meta)
    need(all(other[k] == original[k] for k in ("manifest", "layer", "created", "official_sha256"))
         and encode(other["official_metadata"]) == encode(original["official"])
         and encode(dict(meta, DownloadedAt=ZERO)) == encode(original["official"])
         and instant(other["created"]) <= instant(meta["DownloadedAt"]) <= instant(supply["observed"])
         < instant(meta["NextUpdate"])
         and supply["files"]["scanner/db/metadata.json"] == {"bytes": len(raw), "sha256": sha(raw)}
         and supply["files"]["scanner/db/trivy.db"] == files["scanner/db/trivy.db"],
         "different Nexus Trivy batch")


def go_database(supply):
    # Validate an offline Go database, never a live volume or an open database.
    def item(name):
        raw = read("scanner/" + name, LIMIT)
        need(supply["files"]["scanner/" + name] == {"bytes": len(raw), "sha256": sha(raw)},
             "Go object changed")
        return raw
    data = item("vulndb.zip")
    index = item("index/db.json")
    modified = document(index)["modified"]
    with gzip.GzipFile(fileobj=io.BytesIO(item("index/modules.json.gz"))) as compressed:
        modules = compressed.read(LIMIT + 1)
    need(len(modules) <= LIMIT and instant(modified) <= instant(supply["observed"]), "invalid Go index")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        expected = {"index/db.json", "index/modules.json", "index/vulns.json"}
        need(len(set(names)) == len(names) <= 100000 and expected.issubset(names)
             and sum(f.file_size for f in archive.infolist()) <= 3 * LIMIT
             and all(stat.S_IFMT(f.external_attr >> 16) in (0, stat.S_IFREG) for f in archive.infolist())
             and all(n in expected or re.fullmatch(r"ID/GO-[0-9]{4}-[0-9]{4,}\.json", n) for n in names),
             "unexpected Go snapshot")
        need(archive.read("index/db.json") == index and
             document(archive.read("index/modules.json")) == document(modules), "Go index mismatch")
        ids = [r["id"] for r in document(archive.read("index/vulns.json"))]
        need(ids and len(set(ids)) == len(ids) and {"ID/" + i + ".json" for i in ids} == set(names) - expected
             and supply["go"] == {"modified": modified, "advisories": len(ids)}, "incomplete Go snapshot")
        root = ROOT / "scanner/go-db"
        need({p.name for p in root.iterdir()} == {"ID", "index"} and
             {p.relative_to(root).as_posix() for p in root.glob("*/*")} == set(names), "extra Go data")
        for name in names:
            local = read("scanner/go-db/" + name, LIMIT)
            need(local == archive.read(name) and
                 (name in expected or document(local)["id"] == Path(name).stem), "Go database differs from ZIP")
    return {"size": len(data), "sha256": sha(data)}


def go_inputs(proof, supply, batch):
    probe, records = proof["probe"], proof["verified_inputs"]
    conf, reads = probe["config"], proof["repository_reads"]
    info = supply["go"]
    need(proof["schema"] == "isolated-govuln-input/v1" and proof["scope"] == "LOCAL" and
         proof["release_authority"] is False and proof["resources_removed"] is True
         and proof["tool"] == TOOL and proof["go"] == SDK and "tool_binding" not in proof
         and proof["installer_sha256"] == "ce36046ef821d894955acedebb8c0ac25536186aa368431da69e6640694016a1"
         and all(re.fullmatch("[0-9a-f]{40}", proof[k]) for k in ("installer_commit", "tree"))
         and proof["input_supply_sha256"] == batch["supply_sha256"]
         and proof["database_modified"] == conf["db_last_modified"] == info["modified"]
         and proof["advisories"] == info["advisories"] > 0
         and all(type(reads[k]) is int and reads[k] > 0 for k in ("go-group", "go-dist-proxy", "go-sumdb-proxy"))
         and probe["network"] == "none" and probe["incomplete_index_rejected_by_preflight"] is True
         and type(probe["positive_control_advisories"]) is int and probe["positive_control_advisories"] > 0
         and conf["scanner_name"] == "govulncheck" and conf["scanner_version"] == TOOL.split("@")[1]
         and conf["db"] == "file:///home/jenkins/agent/db" and conf["go_version"] == SDK
         and conf["scan_level"] == "symbol" and conf["scan_mode"] == "source", "unverified Go toolchain")
    expected = {"vulndb.zip": go_database(supply)}
    for key, name in (("sdk", SDK + ".linux-arm64.tar.gz"), ("tool", "govulncheck")):
        result = read("tools/" + name, LIMIT, checksum=True, executable=key == "tool")
        expected[key] = {"size": result["bytes"], "sha256": result["sha256"]}
    need(encode(expected) == encode(records) and records["sdk"]["sha256"] == SDK_SHA, "Go toolchain mismatch")
    return dict(sdk=SDK, sdk_sha256=SDK_SHA, govulncheck_version=conf["scanner_version"],
                govulncheck_sha256=records["tool"]["sha256"], db_last_modified=info["modified"],
                database_sha256=records["vulndb.zip"]["sha256"], advisories=info["advisories"])


def installed(batch, pair, role, expected):
    row = batch[role]
    need(row["scanner_version"] == expected and row["pair_sha256"] == batch["pair_sha256"]
         and row["refreshed"] is True and row["offline"] is True and encode(row["readback"]) == encode(pair["files"])
         and instant(pair["observed"]) <= instant(row["checked"]) <= instant(batch["checked"]),
         "unverified scanner installation")
    meta = pair["snapshots"]["db"]["metadata"]
    java = pair["snapshots"]["java-db"]["metadata"]
    result = dict(scanner_version=expected, updated_at=meta["UpdatedAt"], next_update=meta["NextUpdate"],
                  java_updated_at=java["UpdatedAt"], java_next_update=java["NextUpdate"])
    if role == "harbor":
        need(row["image"] == HARBOR_IMAGE and pin(row["container"]) and row["service"] == "trivy-adapter"
             and type(row["running_instances"]) is int and row["running_instances"] == 1,
             "unverified Harbor adapter")
        result.update(image=HARBOR_IMAGE, container=row["container"])
    return result


def verify_isolated():
    """Consume an owner-sealed one-build mount. Recheck before and after scanning.

    refresh.json is separate from LOCAL staging and binds both installed caches.
    The operator must attest actual readback, including Harbor (not exposed by
    the Harbor vulnerability API). There is no CLI to create that attestation.
    """
    isolated_mount()
    raw = read("refresh.json")
    batch = document(raw)
    need(batch["schema"] == "shiba-release-scanner-refresh/v1" and batch["scope"] == "shared"
         and batch["status"] == "VERIFIED" and batch["node"] == os.environ["NODE_NAME"] == NODE
         and batch["job"] == os.environ["JOB_NAME"] == JOB
         and type(batch["build"]) is int and batch["build"] > 0 and str(batch["build"]) == os.environ["BUILD_NUMBER"]
         and batch["manager_sha256"] == sha(Path(__file__).read_bytes()), "wrong owner dispatch")
    pair = bound("trivy-pair-receipt.json", batch["pair_sha256"])
    supply = bound("supply-receipt.json", batch["supply_sha256"])
    proof = bound("govuln-supply.json", batch["go_supply_sha256"])
    private_supply(pair, supply, batch)
    trivy_inputs(pair, supply)
    coordinator = installed(batch, pair, "coordinator", "0.77.0")
    harbor = installed(batch, pair, "harbor", "0.76.2")
    go = go_inputs(proof, supply, batch)
    isolated_mount()
    need(read("refresh.json") == raw, "owner refresh changed")
    now = time.time_ns()
    checked = instant(batch["checked"])
    need(instant(supply["observed"]) <= instant(proof["observed"]) <= checked <= now
         and now - min(instant(supply["observed"]), instant(pair["observed"])) <= 3600 * 10**9
         and all(now < instant(s["metadata"]["NextUpdate"]) for s in pair["snapshots"].values()),
         "expired or future scanner evidence")
    return dict(schema_version=1, manager="trusted-release-coordinator", mode="isolated",
                observed_at=dt.datetime.now(dt.timezone.utc).isoformat(), status="PASS",
                batch_sha256=sha(raw), pair_sha256=batch["pair_sha256"], supply_sha256=batch["supply_sha256"],
                go_supply_sha256=batch["go_supply_sha256"], coordinator=coordinator, harbor=harbor, go=go)


def isolated_report(output):
    try:
        report = verify_isolated()
        code = 0
    except Exception as exc:
        # Never echo supplied fields, paths or internal exceptions into Jenkins.
        reason = "scanner owner handoff rejected: " + type(exc).__name__
        report = dict(schema_version=1, manager="trusted-release-coordinator", mode="isolated",
                      status="BLOCKED", reason=reason, observed_at=dt.datetime.now(dt.timezone.utc).isoformat())
        print("[scanner-db-manager] BLOCKED:", reason, file=sys.stderr)
        code = 2
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(encode(report))
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local-cache", type=Path)
    mode.add_argument("--isolated", action="store_true",
                      help="verify the fixed owner mount, no engine or direct downloads")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.isolated:
        return isolated_report(args.output)
    if os.environ.get("NODE_NAME") == NODE or os.environ.get("SHIBA_APP_TRANSPORT") == "registry-v1":
        parser.error("isolated coordinator requires --isolated")
    report = {"schema_version": 1, "manager": "trusted-release-coordinator",
              "observed_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    try:
        report["coordinator"] = refresh(args.local_cache)
        container = harbor_container()
        report["harbor"] = refresh(HARBOR_CACHE,
            ("docker", "exec", "--user", "scanner", container))
        report["harbor"]["container"] = container
        report["harbor"]["image"] = HARBOR_IMAGE
        report["status"] = "PASS"
        result = 0
    except Exception as exc:
        report["status"] = "BLOCKED"
        report["reason"] = str(exc)
        print(f"[scanner-db-manager] BLOCKED: {exc}", file=sys.stderr)
        result = 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n",
                           encoding="utf-8")
    return result


if __name__ == "__main__":
    sys.exit(main())
