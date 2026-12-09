#!/usr/bin/env python3
"""Render a read-only App release summary from the coordinator's artifacts."""

import argparse
from collections import Counter
import hashlib
from html import escape
import importlib.util
import json
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit


gate_spec = importlib.util.spec_from_file_location("release_gate", Path(__file__).with_name("release-gate.py"))
gate = importlib.util.module_from_spec(gate_spec)
gate_spec.loader.exec_module(gate)

APP_JOB = f"job/{gate.PRODUCT}/job/"
RELEASE_JOB = f"job/shiba-release-automation/job/{gate.PRODUCT}"
COORDINATOR_JOB = f"{RELEASE_JOB}-auto-release/"
OWNER_JOB = f"{RELEASE_JOB}-prod-deploy/"
UNAVAILABLE = "證據未提供或無法對應"
BUILD_RESULTS = ("SUCCESS", "FAILURE", "UNSTABLE", "ABORTED", "NOT_BUILT")
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
SCANNERS = (("trivy", "Trivy"), ("govulncheck", "govulncheck"), ("harbor", "Harbor"))


def positive_build(value):
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise argparse.ArgumentTypeError("expected a positive Jenkins build number")
    return int(value)


def jenkins_links(build_url, source_build, prod_build, owner_build):
    if any(character in "?#\\" or character.isspace() or ord(character) < 32 or ord(character) == 127
           for character in build_url):
        raise ValueError("invalid Jenkins coordinator build URL")
    url = urlsplit(build_url)
    match = re.fullmatch(
        rf"(?P<prefix>(?:/[a-zA-Z0-9._~-]+)*)/{COORDINATOR_JOB}(?P<build>[1-9][0-9]*)/",
        url.path,
    )
    host = r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?"
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or not re.fullmatch(host, url.netloc) or url.port == 0
            or not match or set(match["prefix"].split("/")) & {".", ".."}):
        raise ValueError("invalid Jenkins coordinator build URL")
    base = urlunsplit((url.scheme, url.netloc, match["prefix"] + "/", "", ""))
    return {
        "develop": f"{base}{APP_JOB}develop/{source_build}/",
        "coordinator": f"{base}{COORDINATOR_JOB}{match['build']}/",
        "prod": f"{base}{APP_JOB}prod/{prod_build}/",
        "owner": f"{base}{OWNER_JOB}{owner_build}/",
    }, int(match["build"])


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def read_json(path):
    try:
        return object_or_empty(json.loads(path.read_bytes()))
    except (OSError, ValueError):
        return {}


def payload(envelope):
    return object_or_empty(envelope.get("payload"))


def identity_matches(record, identity):
    return bool(identity) and all(record.get(field) == value for field, value in identity.items())


def release_records(root, source_build, prod_build):
    promotion_envelope = read_json(root / "promotion.json")
    promotion = payload(promotion_envelope)
    if (promotion.get("kind") != "promotion" or promotion.get("status") != "MERGED"
            or promotion.get("product") != gate.PRODUCT or promotion.get("develop_job") != f"{gate.PRODUCT}/develop"
            or type(promotion.get("develop_build")) is not int or promotion["develop_build"] != source_build
            or not gate.SHA.fullmatch(str(promotion.get("source_commit")))
            or not gate.SHA.fullmatch(str(promotion.get("merge_commit")))
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", str(promotion.get("version")))):
        return {}, {}, {}, {}

    final_envelope = read_json(root / "finalization.json")
    finalization = payload(final_envelope)
    request_envelope = read_json(root / "deployment-request.json")
    request = payload(request_envelope)
    identity = {"version": promotion["version"], "commit": promotion["merge_commit"]}
    if (request.get("kind") != "deployment" or request.get("product") != gate.PRODUCT
            or request.get("prod_job") != f"{gate.PRODUCT}/prod" or type(request.get("prod_build")) is not int
            or request["prod_build"] != prod_build or not identity_matches(request, identity)
            or request.get("promotion") != promotion_envelope
            or not gate.DIGEST.fullmatch(str(request.get("digest")))):
        return promotion, {}, {}, {}
    identity["digest"] = request["digest"]
    if (finalization.get("kind") != "finalization" or finalization.get("status") != "SUCCESS"
            or finalization.get("product") != gate.PRODUCT or not identity_matches(finalization, identity)
            or request.get("finalization") != final_envelope):
        finalization = {}
    return promotion, identity, finalization, request_envelope


def anchor(url, label):
    return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>'


def source_checks(root, source_url, source_build, promotion):
    commit = promotion.get("source_commit")
    evidence = read_json(root / "develop/evidence/evidence.json")
    has_binding = (commit and evidence.get("commit") == commit and type(evidence.get("build")) is int
                   and evidence["build"] == source_build and evidence.get("job") == f"{gate.PRODUCT}/develop")
    gitleaks = semgrep = UNAVAILABLE
    stages = evidence.get("stages")
    if has_binding and isinstance(stages, list):
        scan = [entry.get("result") for entry in stages if isinstance(entry, dict) and entry.get("name") == "Secret Scan"]
        if len(scan) == 1 and scan[0] in BUILD_RESULTS:
            gitleaks = f"{scan[0]} · {anchor(source_url + 'artifact/gitleaks-report.json', '原始報告')}"

    receipt = read_json(root / "summary-input/semgrep-receipt.json")
    findings = receipt.get("findings")
    if (commit and receipt.get("source_commit") == commit and receipt.get("scanner") == "semgrep-ce"
            and type(receipt.get("build_number")) in (str, int) and str(receipt["build_number"]) == str(source_build)
            and type(findings) is int and findings >= 0):
        artifacts = source_url + "artifact/reports/semgrep/"
        semgrep = (f"{findings} 項發現 · {anchor(artifacts + 'semgrep.json', 'JSON')} · "
                   f"{anchor(artifacts + 'semgrep.sarif', 'SARIF')} · {anchor(artifacts + 'receipt.json', '收據')}")
    return gitleaks, semgrep


def scanner_results(root, identity, coordinator_url):
    evidence_root = root / "prod/evidence"
    for scanner, label in SCANNERS:
        report = read_json(evidence_root / f"{scanner}.json")
        native = object_or_empty(report.get("native_report"))
        filename = f"{scanner}-native.json"
        result = UNAVAILABLE
        if (identity and report.get("scanner") == scanner and report.get("commit") == identity["commit"]
                and report.get("image_digest") == identity["digest"] and report.get("complete") is True
                and report.get("unfiltered") is True and native.get("path") == filename):
            try:
                data = gate.verified_report(evidence_root, native)
                findings = gate.native_findings(scanner, data, identity["digest"])
                unique = {gate.finding_key(item): item["severity"] for item in findings}
                if set(unique.values()) <= gate.SEVERITIES:
                    counts = Counter(unique.values())
                    report_url = coordinator_url + f"artifact/prod/evidence/{filename}"
                    levels = " · ".join(f"{severity} {counts[severity]}" for severity in SEVERITIES)
                    result = f"{len(unique)} 項 · {levels} · {anchor(report_url, '原始報告')}"
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        yield label, result


def prod_checks(root, finalization, coordinator_url):
    gate_result = UNAVAILABLE
    decision = object_or_empty(finalization.get("decision"))
    if decision.get("decision") in ("PASS", "APPROVED_EXCEPTION"):
        gate_result = decision["decision"]
        count = decision.get("finding_count")
        if type(count) is int and count >= 0:
            gate_result += f" · {count} 項閘門判定"
        gate_result += " · " + anchor(coordinator_url + "artifact/finalization.json", "發布定案收據")
    for relative in ("prod/revalidated-review.json", "prod/review.json"):
        if read_json(root / relative).get("decision") in ("PASS", "NEEDS_APPROVAL", "BLOCK"):
            return gate_result, anchor(coordinator_url + "artifact/" + relative, "PROD 審查紀錄")
    return gate_result, ""


def owner_checks(root, identity, request, owner_url):
    owner = payload(read_json(root / "summary-input/owner-receipt.json"))
    status = owner.get("status")
    if (not identity_matches(owner, identity) or owner.get("kind") != "runtime-deployment"
            or owner.get("product") != gate.PRODUCT or status not in ("SUCCESS", "FAILED")
            or owner.get("request_sha256") != hashlib.sha256(gate.canonical(request)).hexdigest()):
        return UNAVAILABLE, UNAVAILABLE
    observed = object_or_empty(owner.get("observed"))
    heartbeat = UNAVAILABLE
    if (status == "SUCCESS" and identity_matches(observed, identity)
            and type(observed.get("heartbeat")) is int and observed["heartbeat"] == 200):
        heartbeat = "HTTP 200"
    return f"{status} · {anchor(owner_url + 'artifact/runtime-receipt.json', 'Runtime 收據')}", heartbeat


def render(root, build_url, source_build, prod_build, owner_build, owner_result):
    links, coordinator_build = jenkins_links(build_url, source_build, prod_build, owner_build)
    promotion, identity, finalization, request = release_records(root, source_build, prod_build)
    gitleaks, semgrep = source_checks(root, links["develop"], source_build, promotion)
    gate_status, review_link = prod_checks(root, finalization, links["coordinator"])
    review = f"<p>{review_link}</p>" if review_link else ""
    receipt_status, heartbeat = owner_checks(root, identity, request, links["owner"])
    version = f"v{promotion['version']}" if promotion else UNAVAILABLE
    jobs = (
        ("develop", f"Develop #{source_build}"),
        ("coordinator", f"Coordinator #{coordinator_build}"),
        ("prod", f"PROD CI #{prod_build}"),
        ("owner", f"Owner #{owner_build}"),
    )
    navigation = "\n".join(f"<li>{anchor(links[key], label)}</li>" for key, label in jobs)
    scanners = "\n".join(f'<tr><th scope="row">{escape(label)}</th><td>{result}</td></tr>'
                         for label, result in scanner_results(root, identity, links["coordinator"]))
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Shiba App PROD 發布摘要</title>
</head>
<body>
<main>
<h1>Shiba App PROD 發布摘要</h1>
<dl>
<dt>版本</dt><dd>{escape(version)}</dd>
<dt>來源 commit</dt><dd><code>{escape(promotion.get("source_commit", UNAVAILABLE))}</code></dd>
<dt>Promotion commit</dt><dd><code>{escape(promotion.get("merge_commit", UNAVAILABLE))}</code></dd>
<dt>映像 digest</dt><dd><code>{escape(identity.get("digest", UNAVAILABLE))}</code></dd>
</dl>
<nav aria-label="本次發布的 Jenkins 建置"><ul>
{navigation}
</ul></nav>
<h2>Develop 來源檢查</h2>
<dl>
<dt>Gitleaks</dt><dd>{gitleaks}</dd>
<dt>Semgrep SAST</dt><dd>{semgrep}</dd>
</dl>
<h2>PROD 發布閘門</h2>
<dl><dt>最終決議</dt><dd>{gate_status}</dd></dl>
{review}
<table>
<caption>原始安全掃描結果</caption>
<thead><tr><th scope="col">掃描器</th><th scope="col">發現數量與原始報告</th></tr></thead>
<tbody>
{scanners}
</tbody>
</table>
<h2>Owner 部署</h2>
<dl>
<dt>Jenkins 建置結果</dt><dd>{escape(owner_result)}</dd>
<dt>部署收據</dt><dd>{receipt_status}</dd>
<dt>Heartbeat</dt><dd>{heartbeat}</dd>
</dl>
</main>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--build-url", required=True)
    parser.add_argument("--source-build", type=positive_build, required=True)
    parser.add_argument("--prod-build", type=positive_build, required=True)
    parser.add_argument("--owner-build", type=positive_build, required=True)
    parser.add_argument("--owner-result", choices=BUILD_RESULTS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        summary = render(args.root, args.build_url, args.source_build, args.prod_build, args.owner_build,
                         args.owner_result)
    except ValueError as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(summary, encoding="utf-8")


if __name__ == "__main__":
    main()
