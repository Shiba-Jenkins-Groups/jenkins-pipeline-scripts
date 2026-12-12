#!/usr/bin/env python3
"""Trusted coordinator adapters for completed Jenkins builds and native scans."""
import argparse
import base64
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


gate = module("release_gate", "release-gate.py")
require = gate.require
xml_limits = gate.xml_limits
RELEASE_FOLDER = "shiba-release-automation"
STAGES = ["Checkout", "Load Scripts", "Detect", "Early Capacity Admission", "Secret Scan", "Build", "Test",
          "Fast Contract Test", "Dependency Scan", "Package / Publish / Tag", "Docker Build",
          "Image Scan", "Harbor Push", "Harbor Vulnerability Report", "Smoke Test",
          "Deployment Verification — k3s", "Declarative: Post Actions"]
FINALIZE = "Release Finalization — Artifact / Git Tag"
GOVULNCHECK_PACKAGE = "golang.org/x/vuln/cmd/govulncheck@v1.10.0"
LEAN_STAGES = ["Checkout", "Load Scripts", "Detect", "Secret Scan", "Build", "Test",
               "Package / Publish / Tag", "Declarative: Post Actions"]
LEAN_SKIPPED = ["Runtime Image Verification", "Early Capacity Admission", "Fast Contract Test", "Dependency Scan",
                "Docker Build", "Image Scan", "Harbor Push", "Harbor Vulnerability Report",
                "Smoke Test", "Deployment Verification — k3s", FINALIZE]
PACKAGE_GRAPHS = [
    {"name": "linux-arm64-nodynamic-tests", "tags": "nodynamic", "test": True, "target": "./..."},
    {"name": "linux-arm64-devseed-nodynamic-tests", "tags": "devseed,nodynamic", "test": True, "target": "./..."},
    {"name": "linux-arm64-nodynamic-server", "tags": "nodynamic", "test": False, "target": "./cmd/app/server"},
]


def policy(approvers):
    return {"schema_version": 1, "product": gate.PRODUCT,
            "jobs": {"promotion": gate.PRODUCT + "/develop", "deployment": gate.PRODUCT + "/prod"},
            "required_stages": {"promotion": STAGES, "deployment": STAGES + [FINALIZE]},
            "required_scanners": ["trivy", "govulncheck", "harbor"],
            "not_applicable_advisories": [{"id": "GO-2026-5932",
                "affected_package_prefix": "golang.org/x/crypto/openpgp",
                "required_package_graphs": [item["name"] for item in PACKAGE_GRAPHS],
                "require_no_govuln_affected_package_finding": True}],
            "max_evidence_age_seconds": 3600, "max_exception_seconds": 900,
            "approvers": approvers, "revoked_approval_ids": []}


def key_values(raw):
    values = {}
    for line in raw.splitlines():
        require("=" in line, "invalid artifact metadata line")
        key, value = line.split("=", 1)
        require(key not in values, "duplicate artifact metadata key")
        values[key] = value
    return values


def completed_build(build, workflow, image_text, branch, number, release_text=None, candidate=None, lean=False):
    require(branch in {"develop", "prod"}, "unsupported branch")
    require(not lean or branch == "develop" and candidate is None, "lean evidence is develop-only")
    require(type(number) is int and number > 0 and build.get("number") == number, "wrong build")
    results = {'SUCCESS', 'UNSTABLE'} if candidate is not None else {'SUCCESS'}
    require(build.get("building") is False and build.get("result") in results, "build not complete or eligible")
    require(workflow.get("status") in results and str(workflow.get("id")) == str(number),
            "workflow incomplete or wrong build")
    shas = {revision["SHA1"] for action in build.get("actions", [])
            if (revision := action.get("lastBuiltRevision"))
            for item in revision.get("branch", []) if item.get("name") in {branch, "origin/" + branch}}
    require(len(shas) == 1, "ambiguous product checkout revision")
    commit = shas.pop()
    require(gate.SHA.fullmatch(commit), "invalid product checkout SHA")
    require(not any(action.get("parameters") and any(p.get("name") == "CHANGE_ID" and p.get("value")
                for p in action["parameters"]) for action in build.get("actions", [])), "PR build rejected")
    compose = candidate is not None and candidate.get('mode') == 'controlled-compose-v2'
    require(not compose or branch == 'prod', 'Compose candidate is PROD-only')
    compose_skipped = {'Dependency Scan', 'Image Scan', 'Harbor Vulnerability Report',
                       'Smoke Test', 'Deployment Verification — k3s'}
    stages = []
    semgrep_seen = False
    for stage in workflow.get("stages", []):
        if stage['name'] == gate.SEMGREP_SAST_STAGE:
            require(not semgrep_seen, 'duplicate CI stage: Semgrep SAST')
            semgrep_seen = True
            if lean:
                require(stage['status'] == 'SUCCESS', 'non-success lean Semgrep SAST stage')
                stages.append({"name": stage["name"], "result": stage["status"]})
            else:
                require(stage['status'] == 'NOT_EXECUTED', 'Semgrep SAST must be skipped outside lean develop')
            continue
        if not lean and (compose and stage['name'] in compose_skipped or not compose and stage['name'] == 'Runtime Image Verification'):
            require(stage['status'] == 'NOT_EXECUTED', 'unexpected verification/scan lane execution')
            continue
        if lean:
            if stage['name'] in LEAN_SKIPPED:
                require(stage['status'] == 'NOT_EXECUTED', 'lean stage unexpectedly executed: ' + stage['name'])
                continue
            if stage['name'] in {'Prepare（準備）', 'Continuous Integration（持續整合）'}:
                require(stage['status'] == 'SUCCESS', 'failed lean parent stage')
                continue
            if stage['name'] == 'Continuous Delivery（持續交付）':
                require(stage['status'] in {'SUCCESS', 'NOT_EXECUTED'}, 'failed lean delivery parent stage')
                continue
            require(stage['name'] in LEAN_STAGES and stage['status'] == 'SUCCESS',
                    'unexpected or non-success lean stage: ' + stage['name'])
            stages.append({"name": stage["name"], "result": stage["status"]})
            continue
        if candidate is not None and stage['name'] == 'Develop Image Verification':
            require(stage['status'] == 'NOT_EXECUTED', 'lean image lane is incompatible with controlled candidates')
            continue  # Full Image Scan and Smoke Test remain mandatory below.
        if (branch == "develop" or candidate is not None) and stage["name"] == FINALIZE and stage["status"] == "NOT_EXECUTED":
            continue  # The only structurally inapplicable stage in this policy.
        if candidate is not None and stage['name'] in {'Prepare（準備）', 'Continuous Integration（持續整合）', 'Continuous Delivery（持續交付）'}:
            require(stage['status'] in results, 'failed parent stage')
            continue  # Aggregate status; every mandatory leaf is checked below.
        require(stage['status'] == 'SUCCESS' or candidate is not None and stage['name'] in gate.WAIVABLE_STAGES and stage['status'] == 'UNSTABLE',
                'non-success stage: ' + stage['name'])
        stages.append({"name": stage["name"], "result": stage["status"]})
    expected = LEAN_STAGES if lean else (gate.COMPOSE_STAGES if compose else STAGES) + ([FINALIZE] if branch == "prod" and candidate is None else [])
    require(candidate is None or FINALIZE not in {s['name'] for s in stages}, 'candidate finalized before release approval')
    require(set(expected).issubset({s["name"] for s in stages}), "required CI stage missing")
    require(len(stages) == len({s["name"] for s in stages}), "duplicate CI stage")
    if candidate is not None:
        groups = {'Prepare（準備）': STAGES[:3], 'Continuous Integration（持續整合）': STAGES[3:9],
                  'Continuous Delivery（持續交付）': STAGES[9:-1]}
        for parent in workflow['stages']:
            if parent['name'] in groups and parent['status'] == 'UNSTABLE':
                require(any(s['name'] in groups[parent['name']] and s['result'] == 'UNSTABLE' for s in stages), 'unexplained parent stage result')
    finished = dt.datetime.fromtimestamp((build["timestamp"] + build["duration"]) / 1000, dt.timezone.utc)
    if lean:
        return {"schema_version": 1, "product": gate.PRODUCT, "mode": "lean-develop-success-v1",
                "gate": "promotion", "branch": branch, "event": "branch", "trusted": True,
                "job": gate.PRODUCT + "/develop", "build": number, "commit": commit,
                "building": False, "post_complete": True, "result": "SUCCESS",
                "completed_at": finished.isoformat(), "stages": stages, "reports": []}
    image = key_values(image_text)
    require(image.get("APP_NAME") == gate.PRODUCT and image.get("BRANCH") == branch,
            "artifact product or branch mismatch")
    require(image.get("BUILD_NUMBER") == str(number), "artifact build mismatch")
    version = image.get("APP_VERSION", "")
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), "invalid release version")
    ref = f"localhost:9290/{gate.PRODUCT}/{branch}/{version}:{number}"
    require(image.get("IMAGE_REF") == ref and gate.DIGEST.fullmatch(image.get("IMAGE_DIGEST", "")),
            "unexpected artifact reference")
    if branch == "prod" and candidate is None:
        release = key_values(release_text or "")
        require(release.get("GIT_COMMIT") == commit and release.get("RELEASE_TAG") == "v" + version
                and release.get("IMAGE_REF") == ref and release.get("IMAGE_DIGEST") == image["IMAGE_DIGEST"],
                "release finalization receipt mismatch")
        require(release.get("NEXUS_ARTIFACT_URL", "").startswith("http"), "missing release artifact")
    result = {"schema_version": 1, "product": gate.PRODUCT,
            "gate": "promotion" if branch == "develop" else "deployment", "branch": branch,
            "event": "branch", "trusted": True, "job": gate.PRODUCT + "/" + branch,
            "build": number, "commit": commit, "image_ref": ref, "image_digest": image["IMAGE_DIGEST"],
            "version": version, "immutable_image": ref.rsplit(":", 1)[0] + "@" + image["IMAGE_DIGEST"],
            "building": False, "post_complete": True, "result": build['result'],
            "completed_at": finished.isoformat(), "stages": stages, "reports": []}
    if candidate is not None:
        require(candidate.get('schema_version') == 1 and candidate.get('mode') in gate.CANDIDATE_MODES, 'missing candidate contract')
        for key in ['product', 'commit', 'job', 'build', 'branch', 'version']:
            require(candidate[key] == result[key], 'candidate identity mismatch')
        result.update(mode=candidate['mode'], stage_checks=candidate['stage_checks'], artifact=candidate['artifact'], artifact_name=candidate['artifact_name'])
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the Jenkins credential to another endpoint.


def jenkins_get(base, suffix, *, max_xml_bytes=None):
    parsed = urllib.parse.urlsplit(base)
    require(parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username,
            "invalid Jenkins API URL")
    auth = base64.b64encode((os.environ["JENKINS_API_USER"] + ":" + os.environ["JENKINS_API_TOKEN"]).encode()).decode()
    req = urllib.request.Request(base.rstrip("/") + suffix, headers={"Authorization": "Basic " + auth})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
        if max_xml_bytes is not None:
            return xml_limits.read_limited(response, max_xml_bytes, gate.InvalidEvidence)
        return response.read()


def inspect(base, branch, number, candidate_root=None, lean=False):
    require(branch in {"develop", "prod"} and number > 0, "invalid build coordinate")
    require(not lean or branch == 'develop' and candidate_root is None, 'lean inspection is develop-only')
    prefix = f"/job/{gate.PRODUCT}/job/{branch}/{number}/"
    build = json.loads(jenkins_get(base, prefix + "api/json"))
    workflow = json.loads(jenkins_get(base, prefix + "wfapi/describe"))
    image = None if lean else jenkins_get(base, prefix + "artifact/image-ref.txt").decode()
    release = jenkins_get(base, prefix + "artifact/.pipeline/release-manifest.env").decode() if branch == "prod" and candidate_root is None else None
    candidate = json.loads(jenkins_get(base, prefix + 'artifact/.pipeline/candidate.json')) if candidate_root is not None else None
    result = completed_build(build, workflow, image, branch, number, release, candidate, lean)
    if candidate is not None:
        def fetch(record, *, junit=False):
            path = Path(record['path'])
            require(not path.is_absolute() and '..' not in path.parts and re.fullmatch(r'[A-Za-z0-9_./-]+', str(path)), 'unsafe candidate report path')
            target = candidate_root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            require(target.resolve().is_relative_to(candidate_root.resolve()), 'candidate report escapes root')
            url_path = prefix + 'artifact/' + str(path)
            if junit or path.as_posix() == 'reports/junit/go-tests.xml':
                raw = jenkins_get(base, url_path, max_xml_bytes=xml_limits.JUNIT_BYTES)
            else:
                raw = jenkins_get(base, url_path)
            require(hashlib.sha256(raw).hexdigest() == record['sha256'], 'candidate artifact checksum mismatch')
            with target.open('xb') as out: out.write(raw)
            return raw
        fetch(result['artifact'])
        for record in result['stage_checks']:
            value = json.loads(fetch(record))
            if value.get('stage') == 'Test':
                require(len(value['reports']) == 2, 'test assertions report missing')
            for index, report in enumerate(value['reports']):
                fetch(report, junit=value.get('stage') == 'Test' and index == 1)
    return result


def bind_source(identity, source, root):
    require(identity.get('mode') == 'lean-develop-success-v1' and identity.get('gate') == 'promotion',
            'source binding requires lean develop evidence')
    env = {k: v for k, v in os.environ.items() if k not in {'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE'}}
    require(run(['git', 'rev-parse', 'HEAD'], source, env).strip() == identity['commit'],
            'develop source checkout mismatch')
    require(not run(['git', 'status', '--porcelain', '--untracked-files=all'], source, env).strip(),
            'develop source checkout must be clean')
    version = (source / 'VERSION').read_text().strip()
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version), 'invalid release version')
    evidence = dict(identity, version=version)
    root.mkdir(parents=True, exist_ok=True)
    save(root, 'evidence.json', evidence)
    return evidence


def prod_routing(xml):
    return xml_limits.validate('prod-routing', xml, gate.InvalidEvidence)


def _prod_routing(xml):
    root = ET.fromstring(xml)
    properties = root.findall(".//jenkins.branch.NoTriggerBranchProperty")
    require(len(properties) == 1, "prod automatic SCM triggers are not suppressed")
    prop = properties[0]
    # branch-api 2.1268 uses INDEXING / EVENTS / NONE.  With a regex that
    # matches no branch, the handler suppresses both indexing and event causes
    # before consulting the strategy; NONE is therefore the explicit setting
    # for this installed version.  Keep ALL accepted for older serialized
    # configurations that exposed an all-causes enum.
    require(prop.findtext("strategy", "NONE") in {"NONE", "ALL"}
            and prop.findtext("triggeredBranchesRegex", "^$") in {"", "^$", "(?!)"},
            "prod trigger suppression is incomplete")


def owner_library_routing(xml, expected_revision):
    require(isinstance(expected_revision, str) and gate.SHA.fullmatch(expected_revision),
            "invalid expected deployment library revision")
    return xml_limits.validate('owner-routing', xml, gate.InvalidEvidence, expected_revision)


def _owner_library_routing(xml, expected_revision):
    """Verify the fixed owner's literal Library and config pins, without Groovy execution.

    The centrally managed owner has one supported script shape: a literal
    @Library annotation followed by one prodDeploymentPipeline named-argument
    call. Reject dynamic expressions and ambiguous declarations rather than
    guessing which Groovy value Jenkins would evaluate.
    """
    require(isinstance(expected_revision, str) and gate.SHA.fullmatch(expected_revision),
            "invalid expected deployment library revision")
    require(isinstance(xml, (str, bytes)) and 0 < len(xml) <= 1024 * 1024,
            "invalid deployment owner configuration")
    require((b"<!DOCTYPE" if isinstance(xml, bytes) else "<!DOCTYPE") not in xml.upper(),
            "deployment owner XML declarations are unsupported")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise gate.InvalidEvidence("invalid deployment owner configuration") from None
    definitions = root.findall("definition")
    require(root.tag == "flow-definition" and len(definitions) == 1
            and definitions[0].get("class") == "org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition",
            "deployment owner must use one fixed Pipeline script")
    scripts = root.findall(".//script")
    require(len(scripts) == 1 and scripts[0] in list(definitions[0]) and not list(scripts[0]),
            "deployment owner Pipeline script missing or ambiguous")
    script = scripts[0].text or ""
    require(len(script) <= 65536, "deployment owner Pipeline script is oversized")
    tokens, at = [], 0
    while at < len(script):
        char = script[at]
        if char.isspace():
            at += 1
        elif script.startswith("//", at):
            end = script.find("\n", at + 2)
            at = len(script) if end < 0 else end + 1
        elif script.startswith("/*", at):
            end = script.find("*/", at + 2)
            require(end >= 0, "unterminated deployment owner comment")
            at = end + 2
        elif char in "'\"":
            require(not script.startswith(char * 3, at), "unsupported deployment owner string")
            quote, value, escaped = char, [], False
            at += 1
            while at < len(script) and script[at] != quote:
                require(script[at] not in "\r\n", "unsupported deployment owner string")
                if script[at] == "\\":
                    require(at + 1 < len(script), "unterminated deployment owner string")
                    escaped = True
                    at += 1
                value.append(script[at])
                at += 1
            require(at < len(script), "unterminated deployment owner string")
            value = "".join(value)
            require(quote != '"' or "$" not in value, "dynamic deployment owner string")
            tokens.append(("string", value, escaped))
            at += 1
        else:
            name = re.match(r"[A-Za-z_][A-Za-z0-9_]*", script[at:])
            if name:
                tokens.append(("name", name[0], False))
                at += len(name[0])
            else:
                require(char in "@():,;", "unsupported deployment owner expression")
                tokens.append(("symbol", char, False))
                at += 1

    position = 0

    def take(kind, value=None):
        nonlocal position
        require(position < len(tokens), "deployment owner routing is incomplete")
        token = tokens[position]
        require(token[0] == kind and (value is None or token[1] == value),
                "deployment owner routing is not a fixed literal declaration")
        position += 1
        return token

    take("symbol", "@")
    take("name", "Library")
    take("symbol", "(")
    library = take("string")
    require(not library[2] and library[1] == "jenkins-pipeline@" + expected_revision,
            "deployment owner Library revision mismatch")
    take("symbol", ")")
    take("name", "_")
    take("name", "prodDeploymentPipeline")
    take("symbol", "(")
    arguments = {}
    while position < len(tokens) and tokens[position][:2] != ("symbol", ")"):
        name = take("name")[1]
        require(name not in arguments, "duplicate deployment owner argument")
        take("symbol", ":")
        require(position < len(tokens) and (tokens[position][0] == "string"
                or tokens[position][:2] in {("name", "true"), ("name", "false")}),
                "dynamic deployment owner argument")
        arguments[name] = tokens[position]
        position += 1
        if position < len(tokens) and tokens[position][:2] == ("symbol", ","):
            position += 1
        else:
            break
    take("symbol", ")")
    if position < len(tokens) and tokens[position][:2] == ("symbol", ";"):
        position += 1
    require(position == len(tokens), "ambiguous deployment owner Pipeline script")
    configured = arguments.get("libraryRevision")
    require(configured is not None and configured == ("string", expected_revision, False),
            "deployment owner configured library revision mismatch")


def runtime_ready(job, computers, label):
    require(job.get("fullName") == RELEASE_FOLDER + "/" + gate.PRODUCT + "-prod-deploy" and job.get("buildable") is True,
            "trusted deployment job is unavailable")
    nodes = [node for node in computers.get("computer", [])
             if any(item.get("name") == label for item in node.get("assignedLabels", []))]
    require(len(nodes) == 1 and nodes[0].get("offline") is False and nodes[0].get("temporarilyOffline") is False
            and nodes[0].get("numExecutors", 0) > 0, "unique deployment executor is not ready")


def stream_objects(raw):
    decoder, offset, values = json.JSONDecoder(), 0, []
    while offset < len(raw):
        if raw[offset].isspace():
            offset += 1
            continue
        value, offset = decoder.raw_decode(raw, offset)
        require(isinstance(value, dict), "invalid scanner stream record")
        values.append(value)
    require(values, "empty scanner stream")
    return values


def save(root, name, value):
    return save_raw(root, name, gate.canonical(value))


def save_raw(root, name, raw):
    target = root / name
    with target.open("xb") as stream:
        stream.write(raw)
    return {"path": name, "sha256": hashlib.sha256(raw).hexdigest()}


def run(command, cwd, env):
    result = subprocess.run(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=900, check=False)
    require(result.returncode == 0, "scanner command failed: " + command[0])
    return result.stdout.decode()


def scan(evidence, source, root, harbor_url):
    # No repo-controlled TRIVY_* settings or ignore files may suppress evidence.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TRIVY_", "GOVULN", "HARBOR_", "JENKINS_API_"))
           and k not in {"GOFLAGS", "GOWORK"}}
    env.update(GOVULNDB="https://vuln.go.dev", GOWORK="off", GOFLAGS="")
    actual = run(["git", "rev-parse", "HEAD"], source, env).strip()
    require(actual == evidence["commit"], "scanner checkout mismatch")
    require(not run(["git", "status", "--porcelain", "--untracked-files=all"], source, env).strip(),
            "scanner checkout must be clean")
    if evidence.get('mode') in gate.CANDIDATE_MODES:
        candidate_image(evidence, json.loads(run(['docker', 'image', 'inspect', evidence['immutable_image']], source, env)))
    root.mkdir(parents=True, exist_ok=True)
    # Reuse the trusted agent cache; Trivy still checks freshness on every scan.
    cache = Path.home() / ".cache/shiba-release-trivy"
    raw_trivy = run(["trivy", "--cache-dir", str(cache), "--config", "/dev/null", "image",
                     "--image-src", "docker", "--scanners", "vuln", "--format", "json", "--exit-code", "0",
                     "--severity", ",".join(sorted(gate.SEVERITIES)), "--ignorefile", "/dev/null",
                     "--ignore-unfixed=false", "--ignore-status", "", "--ignore-policy", "",
                     evidence["immutable_image"]], root, env)
    trivy_ref = save_raw(root, "trivy-native.json", raw_trivy.encode())
    version = json.loads(run(["trivy", "--cache-dir", str(cache), "--version", "--format", "json"], root, env))
    trivy = json.loads(raw_trivy)
    # Use the verified checkout's SDK for the scanner build, source scan and package graphs.
    sdk = json.loads(run(["go", "env", "-json", "GOROOT", "GOVERSION"], source,
                         dict(env, GOTOOLCHAIN="auto")))
    goroot = Path(sdk["GOROOT"])
    require(goroot.is_absolute(), "invalid scanner Go SDK path")
    go_bin = goroot / "bin"
    go = str(go_bin / "go")
    go_env = dict(env, GOROOT=str(goroot), GOTOOLCHAIN="local",
                  PATH=str(go_bin) + os.pathsep + env["PATH"])
    go_version = run([go, "version"], source, go_env).strip()
    require(go_version.startswith("go version " + sdk["GOVERSION"] + " "), "scanner Go SDK version mismatch")
    with tempfile.TemporaryDirectory(prefix="shiba-release-govulncheck-") as tools:
        run([go, "install", GOVULNCHECK_PACKAGE], Path(tools), dict(go_env, GOBIN=tools))
        raw_go = run([str(Path(tools) / "govulncheck"), "-json", "./..."], source, go_env)
    save_raw(root, "govulncheck-stream.jsonl", raw_go.encode())
    go_messages = stream_objects(raw_go)
    go_ref = save(root, "govulncheck-native.json", {"messages": go_messages})
    configs = [m["config"] for m in go_messages if "config" in m]
    require(len(configs) == 1, "govulncheck config missing or duplicated")
    go_config = configs[0]
    graphs = []
    for spec in PACKAGE_GRAPHS:
        graph_env = dict(go_env, GOOS="linux", GOARCH="arm64", CGO_ENABLED="0")
        command = [go, "list", "-mod=readonly", "-deps"]
        if spec["test"]:
            command.append("-test")
        command.extend(["-tags=" + spec["tags"], spec["target"]])
        packages = sorted(set(line for line in run(command, source, graph_env).splitlines() if line))
        require(packages, "empty package graph")
        graphs.append({**spec, "goos": "linux", "goarch": "arm64", "cgo_enabled": "0", "packages": packages})
    evidence["package_graph"] = save(root, "package-graphs.json", {
        "schema_version": 1, "complete": True, "commit": evidence["commit"],
        "go_version": go_version, "graphs": graphs})
    harbor = module("release_harbor", "harbor-vulnerability-report.py")
    api = harbor.HarborAPI(harbor_url, os.environ["HARBOR_USER"], os.environ["HARBOR_PASS"])
    item = harbor.scan_image(api, evidence["immutable_image"], timeout_seconds=600, poll_seconds=3)
    require(item.digest == evidence["image_digest"], "Harbor resolved different image")
    native_harbor = {"artifact": {"digest": item.digest}, "report": item.report}
    harbor_ref = save(root, "harbor-native.json", native_harbor)
    harbor_report = item.report.get(harbor.VULNERABILITY_MIME, item.report)
    # Harbor API exposes report generation time, not the vulnerability DB hash.
    # Record this limitation explicitly instead of inventing a DB revision.
    provenance = {
        "trivy": (version["Version"], version["VulnerabilityDB"]["UpdatedAt"]),
        "govulncheck": (go_config["scanner_version"], go_config["db_last_modified"]),
        "harbor": (harbor_report["scanner"]["version"], "not-exposed-by-harbor;report=" + harbor_report["generated_at"]),
    }
    for scanner, native in [("trivy", trivy), ("govulncheck", {"messages": go_messages}), ("harbor", native_harbor)]:
        gate.native_findings(scanner, native, evidence["image_digest"])
        native_ref = {"trivy": trivy_ref, "govulncheck": go_ref, "harbor": harbor_ref}[scanner]
        scanner_version, database_revision = provenance[scanner]
        require(scanner_version and database_revision, "missing scan provenance")
        envelope = {"schema_version": 1, "scanner": scanner, "scanner_version": scanner_version,
                    "database_revision": database_revision, "complete": True, "unfiltered": True,
                    "commit": evidence["commit"], "image_digest": evidence["image_digest"],
                    "severities": sorted(gate.SEVERITIES), "completed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "native_report": native_ref}
        evidence["reports"].append({"scanner": scanner, **save(root, scanner + ".json", envelope)})
    save(root, "evidence.json", evidence)
    return evidence


def candidate_image(evidence, images):
    require(len(images) == 1 and evidence['immutable_image'] in images[0].get('RepoDigests', []), 'candidate registry digest mismatch')
    labels = images[0]['Config'].get('Labels', {})
    require(labels.get('org.opencontainers.image.revision') == evidence['commit']
            and labels.get('app.artifact.sha256') == evidence['artifact']['sha256']
            and labels.get('app.version') == evidence['version'] and labels.get('app.branch') == evidence['branch']
            and labels.get('app.name') == gate.PRODUCT, 'candidate source/binary/image identity mismatch')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("inspect")
    read.add_argument("--jenkins-url", required=True)
    read.add_argument("--branch", choices=["develop", "prod"], required=True)
    read.add_argument("--build", type=int, required=True)
    read.add_argument("--output", type=Path, required=True)
    read.add_argument('--candidate-root', type=Path)
    read.add_argument('--lean-develop', action='store_true')
    bind = commands.add_parser('bind-source')
    bind.add_argument('--identity', type=Path, required=True)
    bind.add_argument('--source', type=Path, required=True)
    bind.add_argument('--output', type=Path, required=True)
    routing = commands.add_parser("check-routing")
    routing.add_argument("--jenkins-url", required=True)
    routing.add_argument("--deployment-label", required=True)
    routing.add_argument("--library-revision")
    routing.add_argument("--configuration-only", action="store_true")
    collect = commands.add_parser("scan")
    collect.add_argument("--identity", type=Path, required=True)
    collect.add_argument("--source", type=Path, required=True)
    collect.add_argument("--output", type=Path, required=True)
    collect.add_argument("--harbor-url", required=True)
    args = parser.parse_args()
    try:
        if args.command == "check-routing":
            if args.library_revision is not None:
                require(gate.SHA.fullmatch(args.library_revision), "invalid expected deployment library revision")
            prod_routing(jenkins_get(args.jenkins_url, f"/job/{gate.PRODUCT}/job/prod/config.xml",
                                    max_xml_bytes=xml_limits.BRANCH_XML_BYTES))
            if args.library_revision is not None:
                owner_library_routing(jenkins_get(args.jenkins_url,
                    f"/job/{RELEASE_FOLDER}/job/{gate.PRODUCT}-prod-deploy/config.xml",
                    max_xml_bytes=xml_limits.OWNER_XML_BYTES), args.library_revision)
            if not args.configuration_only:
                runtime_ready(json.loads(jenkins_get(args.jenkins_url, f"/job/{RELEASE_FOLDER}/job/{gate.PRODUCT}-prod-deploy/api/json")),
                              json.loads(jenkins_get(args.jenkins_url, "/computer/api/json?depth=1")), args.deployment_label)
        elif args.command == "inspect":
            args.output.write_bytes(gate.canonical(inspect(args.jenkins_url, args.branch, args.build,
                                                           args.candidate_root, args.lean_develop)))
        elif args.command == 'bind-source':
            bind_source(json.loads(args.identity.read_bytes()), args.source.resolve(), args.output.resolve())
        else:
            scan(json.loads(args.identity.read_bytes()), args.source.resolve(), args.output.resolve(), args.harbor_url)
    except Exception as exc:
        print("BLOCKED: " + (str(exc) if isinstance(exc, gate.InvalidEvidence) else "release evidence collection failed"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
