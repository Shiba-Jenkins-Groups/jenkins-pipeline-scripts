#!/usr/bin/env python3
"""Read and seal an exact prior native Owner for a managed handoff.

This helper has no mutation CLI. A trusted Owner installer calls capture only
with an authorized pre-cutover identity while holding its installation locks.
Recovery consumes its digest from a newly signed rollback grant.
"""
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("binding_predecessor", Path(__file__).with_name("release-app-binding.py"))
binding = importlib.util.module_from_spec(spec)
spec.loader.exec_module(binding)
require, sha, encoded = binding.require, binding.sha, binding.encoded

KIND = "app-provisional-owner-predecessor"
PREFIX = "handoff-owner-baseline-"
NATIVE = "owner-darwin-arm64"
FILES = ("owner.json", "registry.json", "installation.json", "owner.plist", "login.plist", "consumer-admission.json")


def decode(raw):
    result = json.loads(raw, object_pairs_hook=binding.pairs)
    require(isinstance(result, dict), "invalid_predecessor_document")
    return result


def private(path):
    require(stat.S_IMODE(binding.directory(path).stat().st_mode) == 0o700,
            "predecessor_private_directory_required")
    return path


def login_path(root, installed):
    path = Path(installed["login_agent_path"])
    if root == binding.NativeIO.root:
        expected = Path.home() / "Library/LaunchAgents" / (binding.LABEL + ".plist")
        require(path == expected, "predecessor_launchagent_outside_installed_scope")
    else:
        require(path.is_absolute() and path.is_relative_to(root) and path.name.endswith(".plist"),
                "predecessor_launchagent_outside_fixture_scope")
    return path


def validate_bundle(root, raw, snapshot):
    config, registry, installed = (decode(raw[name]) for name in FILES[:3])
    consumers = decode(raw["consumer-admission.json"])
    identity = installed["identity"]
    commit, version = identity["source_commit"], identity["version"]
    owner_dir = root / "prod"
    require(snapshot["kind"] == KIND and type(snapshot["schema_version"]) is int and snapshot["schema_version"] == 1
            and snapshot["host_root"] == str(root) and snapshot["owner_uid"] == os.getuid()
            and snapshot["source_commit"] == commit and binding.COMMIT.fullmatch(commit)
            and snapshot["version"] == version and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
            "wrong_native_predecessor_identity_or_scope")
    require(installed["state"] == "ready" and identity["environment"] == config["environment"] == "prod"
            and identity["owner_uid"] == os.getuid() and config["enabled"] is True
            and set(config["services"]) == binding.SERVICES, "invalid_native_predecessor_installation")
    require(installed["owner_config_sha256"] == sha(raw["owner.json"])
            and identity["registry_digest"] == sha(encoded(registry))
            and identity["consumer_config_digest"] == sha(encoded(consumers)),
            "predecessor_component_hashes_disagree")

    release = root / "releases" / f"{version}-{commit}"
    executable = release / NATIVE
    resources = str(root / "resource-locks")
    require(config["executable"] == str(executable) and config["driver_directory"] == str(release)
            and config["journal_file"] == str(owner_dir / "operations.jsonl")
            and config["resource_lock_directory"] == consumers["resource_lock_directory"] == resources,
            "predecessor_managed_layout_changed")
    app = config["services"]["app"]
    mapped = registry["services"]["app"]
    require(app["actions"] == ["status"] and app["platform"] == "docker_container"
            and app["docker"] == mapped["docker"] and app["revision"] == mapped["revision"]
            and len(app["docker"]["targets"]) == 1,
            "predecessor_app_binding_unqualified")
    appkey = binding.resource_keys(app)[0]
    require(appkey in consumers["consumers"][binding.CONSUMER]["resource_keys"],
            "predecessor_app_intent_missing")

    manifest_raw = binding.read(release / "manifest.json")
    manifest = decode(manifest_raw)
    require(sha(manifest_raw) == snapshot["manifest_sha256"]
            and sha(encoded(manifest)) == identity["artifact_digest"]
            and manifest["version"] == version and manifest["source_commit"] == commit
            and manifest["source_dirty"] is False and isinstance(manifest["files"], dict)
            and manifest["files"].get(NATIVE) == snapshot["binary_sha256"],
            "predecessor_native_manifest_changed")
    require(sha(binding.read(executable, 0o700)) == snapshot["binary_sha256"], "predecessor_binary_changed")
    for name, pin in manifest["files"].items():
        require(isinstance(name, str) and Path(name).name == name and binding.SHA.fullmatch(pin),
                "invalid_predecessor_artifact_member")
        entry = release / name
        mode = stat.S_IMODE(entry.lstat().st_mode)
        require(mode in (0o600, 0o700) and sha(binding.read(entry, mode)) == pin, "predecessor_artifact_changed")

    helper = root / "service-consumer-admission.py"
    require(sha(binding.read(helper, 0o700)) == installed["consumer_helper_sha256"] == manifest["files"][helper.name],
            "predecessor_shared_helper_changed")
    login_plist = login_path(root, installed)
    require(sha(raw["owner.plist"]) == installed["login_agent_sha256"] and raw["owner.plist"] == raw["login.plist"],
            "predecessor_launchagent_hash_mismatch")
    plist = plistlib.loads(raw["owner.plist"])
    require(plist["Label"] == binding.LABEL and plist["ProgramArguments"] ==
            [str(executable), "--config", str(owner_dir / "owner.json")]
            and plist["RunAtLoad"] is True and plist["KeepAlive"] is True,
            "predecessor_launchagent_contract_mismatch")
    credentials = installed["credential_identity"]
    require(credentials["host_root"] == str(root) and credentials["owner_directory"] == str(owner_dir)
            and credentials["owner_uid"] == os.getuid() and credentials["environment"] == "prod"
            and sha(binding.read(Path(credentials["client_directory"]) / "client.json")) == installed["client_config_sha256"]
            and sha(binding.read(owner_dir / "credentials-stage0.json")) == installed["credential_stage0_receipt_sha256"],
            "predecessor_credentials_changed")
    return SimpleNamespace(original={name: raw[name] for name in FILES[:3]}, config=config, registry=registry,
                           installed=installed, consumers=consumers, plist_data=raw["owner.plist"],
                           login_plist=login_plist, executable=executable, binary_sha256=snapshot["binary_sha256"])


def load(root, grant_owner):
    """Resolve only the private snapshot named in a verified rollback grant."""
    root = private(Path(root))
    require(isinstance(grant_owner, dict) and set(grant_owner) == {"snapshot_id", "binary_sha256"}
            and all(isinstance(val, str) and binding.SHA.fullmatch(val) for val in grant_owner.values()),
            "invalid_signed_predecessor_reference")
    directory = private(root / "prod" / (PREFIX + grant_owner["snapshot_id"]))
    snapshot_raw = binding.read(directory / "snapshot.json")
    require(sha(snapshot_raw) == grant_owner["snapshot_id"], "signed_predecessor_snapshot_changed")
    snapshot = decode(snapshot_raw)
    require(set(snapshot) == {"schema_version", "kind", "host_root", "owner_uid", "source_commit", "version",
                              "manifest_sha256", "binary_sha256", "files"}
            and snapshot["binary_sha256"] == grant_owner["binary_sha256"]
            and isinstance(snapshot["files"], dict) and set(snapshot["files"]) == set(FILES),
            "signed_predecessor_snapshot_scope_changed")
    raw = {name: binding.read(directory / name) for name in FILES}
    require(all(sha(raw[name]) == snapshot["files"][name] for name in FILES), "predecessor_snapshot_member_changed")
    return validate_bundle(root, raw, snapshot)


def capture(root, expected):
    """Freeze the exact signed baseline. Caller owns and holds install locks."""
    root = private(Path(root))
    owner = root / "prod"
    require(isinstance(expected, dict) and set(expected) == {
        "source_commit", "version", "binary_sha256", "owner_config_sha256", "installation_sha256", "launch_agent_sha256"},
        "missing_predecessor_capture_authority")
    config_path, installed_path = owner / "owner.json", owner / "installation.json"
    raw = {
        "owner.json": binding.read(config_path),
        "registry.json": binding.read(owner / "registry.json"),
        "installation.json": binding.read(installed_path),
        "owner.plist": binding.read(root / (binding.LABEL + ".plist")),
        "consumer-admission.json": binding.read(root / "consumer-admission.json"),
    }
    installed = decode(raw["installation.json"])
    ident = installed["identity"]
    for field, name in (("owner_config_sha256", "owner.json"), ("installation_sha256", "installation.json"),
                        ("launch_agent_sha256", "owner.plist")):
        require(sha(raw[name]) == expected[field], "predecessor_capture_baseline_changed")
    commit, version = ident["source_commit"], ident["version"]
    require(binding.COMMIT.fullmatch(commit) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
            and commit == expected["source_commit"] and version == expected["version"],
            "predecessor_capture_release_changed")
    raw["login.plist"] = binding.read(login_path(root, installed))
    manifest = binding.read(root / "releases" / f"{version}-{commit}" / "manifest.json")
    snapshot = {"schema_version": 1, "kind": KIND, "host_root": str(root), "owner_uid": os.getuid(),
                "source_commit": commit, "version": version, "manifest_sha256": sha(manifest),
                "binary_sha256": expected["binary_sha256"], "files": {key: sha(value) for key, value in raw.items()}}
    validate_bundle(root, raw, snapshot)
    document = encoded(snapshot) + b"\n"
    result = {"snapshot_id": sha(document), "binary_sha256": snapshot["binary_sha256"]}
    directory = owner / (PREFIX + result["snapshot_id"])
    directory.mkdir(mode=0o700)
    binding.sync(owner)
    for name in FILES:
        binding.create(directory / name, raw[name])
    # Missing manifest after an interruption leaves the snapshot unusable.
    binding.create(directory / "snapshot.json", document)
    load(root, result)
    return result


def verify_live(predecessor, installed_owner_json, *, command=subprocess.run):
    """Check the exact rebound Owner before allowing the prior App to run."""
    config = Path(installed_owner_json)
    raw = binding.read(config)
    require(sha(binding.read(predecessor.executable, 0o700)) == predecessor.binary_sha256,
            "predecessor_executable_changed_before_activation")
    installed = binding.document(config.parent / "installation.json")
    require(installed["owner_config_sha256"] == sha(raw)
            and installed["identity"]["source_commit"] == predecessor.installed["identity"]["source_commit"],
            "rebound_predecessor_config_not_registered")
    require(not predecessor.config.get("omlx_startup_approval"), "predecessor_live_policy_requires_separate_restore")
    argv = [str(predecessor.executable), "--config", str(config)]
    checked = command(argv + ["--check-config"], capture_output=True, timeout=15)
    require(checked.returncode == 0 and checked.stdout == b"configuration_valid\n",
            "rebound_predecessor_configuration_rejected")
    if predecessor.installed.get("omlx_enforcement") is not True:
        return {"owner_config_sha256": sha(raw), "configuration_valid": True}
    current = command(argv + ["--verify-prod-omlx-enforcement"], capture_output=True, timeout=35)
    require(current.returncode == 0 and len(current.stdout) <= 65536, "predecessor_legacy_approval_unavailable")
    proof = decode(current.stdout)
    require(proof.get("environment") == "prod" and proof.get("service") == "omlx" and proof.get("mode") == "enforce"
            and proof.get("phase") == "preflight" and proof.get("status") == "verified" and proof.get("source") == "nexus"
            and proof.get("owner_config_sha256") == sha(raw)
            and dt.datetime.fromisoformat(proof["expires_at"]) > dt.datetime.now(dt.timezone.utc)
            and all(type(proof.get(name)) is int and proof[name] > 0 for name in ("approval_sequence", "revocation_sequence")),
            "predecessor_legacy_approval_not_current_online")
    return {name: proof[name] for name in ("owner_config_sha256", "source", "expires_at", "approval_sequence", "revocation_sequence")}
