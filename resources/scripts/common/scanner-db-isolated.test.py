"""Offline handoff tests. No engine, scanner, key store or network is invoked."""
import contextlib
import gzip
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPT = Path(__file__).with_name("scanner-db-manager.py")
SPEC = importlib.util.spec_from_file_location("scanner_db", SCRIPT)
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
AT = "2026-12-13T03:05:00Z"
NOW = m.instant(AT)
UP = "2026-12-13T00:05:01.123456789Z"
DUE = "2026-12-13T06:05:01.123456789Z"
MODIFIED = "2026-12-04T21:12:45Z"  # Upstream age is distinct from local fetch age.
SDK = b"synthetic archive"
TOOL = b"not a real executable"
HEX = "a" * 64


class Isolated(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".scanner-owner-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for mock in (patch("subprocess.Popen", side_effect=AssertionError("process denied")),
                     patch("socket.socket", side_effect=AssertionError("network denied")),
                     patch.object(m, "ROOT", self.root), patch.object(m, "SDK_SHA", m.sha(SDK)),
                     patch.object(m.time, "time_ns", return_value=NOW),
                     patch.dict(os.environ, dict(JOB_NAME=m.JOB, NODE_NAME=m.NODE, BUILD_NUMBER="42"), clear=True)):
            mock.start()
            self.addCleanup(mock.stop)
        self.mount = patch.object(m, "isolated_mount")
        self.mount.start()
        self.addCleanup(self.mount.stop)
        source = dict(scope="LOCAL", origin="127.0.0.1:9190", observed=AT, scanner_run=False,
                      release_authority=False, provision_sha256=None, routes=m.ROUTES.copy())
        blocked = dict.fromkeys(m.ROUTES, 401)
        self.pair = dict(source, schema="shiba-trivy-pair/v1", snapshots={}, files={},
                         tools=dict.fromkeys(("supply.py", "builder.py", "trivy_pair.py"), HEX),
                         anonymous=dict(blocked, **{"java-db": 403}))
        self.supply = dict(source, schema="shiba-supply/v1", files={}, platform="linux/arm64",
                           anonymous=blocked, go=dict(modified=MODIFIED, advisories=1),
                           tools_sha256=dict(supply=HEX, builder={"builder.py": HEX}))
        for name, v, db in (("db", 2, "trivy.db"), ("java-db", 1, "trivy-java.db")):
            meta = dict(Version=v, UpdatedAt=UP, DownloadedAt=AT, NextUpdate=DUE)
            snap = dict(manifest="sha256:" + HEX, layer="sha256:" + "b"*64, compressed_bytes=100,
                        metadata=meta, official=dict(meta, DownloadedAt=m.ZERO), official_sha256=HEX, created=UP)
            self.pair["snapshots"][name] = snap
            prefix = f"scanner/{name}/"
            self.pair["files"][prefix + db] = self.put(prefix + db, db.encode())
            self.pair["files"][prefix + "metadata.json"] = self.put(prefix + "metadata.json", m.encode(meta))
            if name == "db":
                self.supply["trivy"] = dict(snap, official_metadata=snap["official"])
                self.supply["files"].update(self.pair["files"])
        adv = {"id": "GO-2026-1234"}
        rows = {"index/db.json": dict(modified=MODIFIED), "index/modules.json": [{}],
                "index/vulns.json": [adv], "ID/GO-2026-1234.json": adv}
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as z:
            for name, value in rows.items():
                z.writestr(name, m.encode(value))
                self.put("scanner/go-db/" + name, m.encode(value))
        data = blob.getvalue()
        for key, raw in (("vulndb.zip", data), ("index/db.json", m.encode(rows["index/db.json"])),
                         ("index/modules.json.gz", gzip.compress(m.encode(rows["index/modules.json"])))):
            self.supply["files"]["scanner/" + key] = self.put("scanner/" + key, raw)
        self.put("tools/govulncheck", TOOL, 0o555)
        self.put("tools/go1.27.5.linux-arm64.tar.gz", SDK)
        verified = {k: dict(size=len(v), sha256=m.sha(v)) for k, v in
                    (("tool", TOOL), ("sdk", SDK), ("vulndb.zip", data))}
        conf = dict(scanner_name="govulncheck", scanner_version="v1.10.0", go_version=m.SDK,
                    db="file:///home/jenkins/agent/db", db_last_modified=MODIFIED,
                    scan_level="symbol", scan_mode="source")
        probe = dict(network="none", incomplete_index_rejected_by_preflight=True,
                     positive_control_advisories=2, config=conf)
        self.go = dict(schema="isolated-govuln-input/v1", scope="LOCAL", release_authority=False,
                       resources_removed=True, tool=m.TOOL, go=m.SDK, tree="d"*40, installer_commit="e"*40,
                       installer_sha256="ce36046ef821d894955acedebb8c0ac25536186aa368431da69e6640694016a1",
                       observed=AT, database_modified=MODIFIED, advisories=1, verified_inputs=verified, probe=probe,
                       repository_reads={"go-group": 5, "go-dist-proxy": 1, "go-sumdb-proxy": 3})
        installed = dict(refreshed=True, offline=True, checked=AT, readback=self.pair["files"].copy())
        self.batch = dict(schema="shiba-release-scanner-refresh/v1", status="VERIFIED", scope="shared",
                          job=m.JOB, node=m.NODE, build=42, manager_sha256=m.sha(SCRIPT.read_bytes()), checked=AT,
                          coordinator=dict(installed, scanner_version="0.77.0"),
                          harbor=dict(installed, scanner_version="0.76.2", container=HEX,
                                      service="trivy-adapter", image=m.HARBOR_IMAGE, running_instances=1))
        self.store()

    def put(self, name, raw, mode=0o644):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        path.write_bytes(raw)
        path.chmod(mode)
        return {"bytes": len(raw), "sha256": m.sha(raw)}

    def store(self):
        pair = self.put("trivy-pair-receipt.json", m.encode(self.pair))["sha256"]
        for role in ("coordinator", "harbor"):
            self.batch[role]["pair_sha256"] = pair
        self.batch["pair_sha256"] = pair
        self.go["input_supply_sha256"] = self.batch["supply_sha256"] = self.put(
            "supply-receipt.json", m.encode(self.supply))["sha256"]
        self.batch["go_supply_sha256"] = self.put("govuln-supply.json", m.encode(self.go))["sha256"]
        self.put("refresh.json", m.encode(self.batch))

    def test_verified_receipt_readback(self):
        report = m.verify_isolated()
        self.assertEqual(report["go"]["db_last_modified"], MODIFIED)
        self.assertEqual(report["coordinator"]["java_next_update"], DUE)
        self.assertEqual(report["go"]["govulncheck_sha256"], m.sha(TOOL))
        self.assertEqual(report["batch_sha256"], m.sha((self.root / "refresh.json").read_bytes()))
        self.assertEqual(report["harbor"]["container"], HEX)
        self.assertEqual(report["status"], "PASS")

    def test_mount_is_required_even_if_other_files_match(self):
        self.mount.stop()
        with self.assertRaises((FileNotFoundError, ValueError)):
            m.verify_isolated()

    def test_mount_must_be_read_only_without_nested_mounts(self):
        self.mount.stop()
        line = f"44 43 2:2 / {self.root} ro,nosuid,nodev - ext4 /dev/vdb rw\n"
        with patch.object(sys, "platform", "linux"), patch.object(os, "geteuid", return_value=1000), \
                patch.object(os, "access", return_value=False), patch.object(os, "statvfs") as flags:
            flags.return_value.f_flag = os.ST_RDONLY
            with patch.object(Path, "read_text", return_value=line):
                m.isolated_mount()
            for contents in ("", line.replace(" ro,", " rw,"), line + line.replace(" ro,", "/sub ro,")):
                with patch.object(Path, "read_text", return_value=contents), self.assertRaises(ValueError):
                    m.isolated_mount()
            flags.return_value.f_flag = 0
            with patch.object(Path, "read_text", return_value=line), self.assertRaises(ValueError):
                m.isolated_mount()

    def test_alias_requires_independent_operator_binding(self):
        names = {key: "alias-" + key for key in m.ROUTES}
        provision = dict(schema="shiba-supply-access/v1", status="VERIFIED", role="shiba-ci-supply-read",
                         principal="shiba-ci-supply-reader", reader_admin_http=403, pending=None, repositories=names,
                         anonymous=dict.fromkeys(names, 403),
                         upstream=dict(base="https://gcr.io", kit="https://registry-1.docker.io",
                                       trivy="https://ghcr.io", go="https://vuln.go.dev/"),
                         privileges=sorted("nx-repository-view-" + ("raw" if key == "go" else "docker")
                                           + "-" + names[key] + "-read" for key in names))
        digest = self.put("provision.json", m.encode(provision))["sha256"]
        for staged in self.supply, self.pair:
            staged["provision_sha256"] = digest
            staged["routes"] = {k: names[k] + v[len(v.split("/")[0]):] for k, v in m.ROUTES.items()}
        self.store()
        with self.assertRaisesRegex(ValueError, "mixed Nexus"):
            m.verify_isolated()
        self.batch["provision_sha256"] = digest
        self.store()
        self.assertEqual(m.verify_isolated()["status"], "PASS")
        self.put("provision.json", m.encode(dict(provision, reader_admin_http=200)))
        with self.assertRaises(ValueError):
            m.verify_isolated()

    def test_cross_job_and_untrusted_dispatch(self):
        for key, value in (("JOB_NAME", "PR"), ("BUILD_NUMBER", "041"), ("NODE_NAME", "docker-agent")):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                m.verify_isolated()
        for field, value in (("manager_sha256", HEX), ("scope", "LOCAL"), ("pair_sha256", HEX),
                             ("go_supply_sha256", HEX), ("status", "STAGED"), ("supply_sha256", HEX)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.put("refresh.json", m.encode(dict(self.batch, **{field: value})))
                m.verify_isolated()

    def test_adapter_refresh_and_matching_service_required(self):
        for field, value in (("image", "unknown"), ("service", "core"), ("container", "f"*12),
                             ("running_instances", 2), ("refreshed", False), ("readback", {}),
                             ("offline", False), ("pair_sha256", HEX), ("scanner_version", "0.77.0")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                harbor = dict(self.batch["harbor"], **{field: value})
                self.put("refresh.json", m.encode(dict(self.batch, harbor=harbor)))
                m.verify_isolated()

    def test_future_stale_and_nanosecond_expiry(self):
        with patch.object(m.time, "time_ns", return_value=NOW+3600*10**9):
            self.assertEqual(m.verify_isolated()["status"], "PASS")
        for when in (NOW-1, NOW+3600*10**9+1):
            with patch.object(m.time, "time_ns", return_value=when), self.assertRaises(ValueError):
                m.verify_isolated()
        self.assertEqual(m.instant(DUE) % 10**9, 123456789)
        self.assertEqual(m.instant(AT), m.instant(AT[:-1] + "+00:00"))
        java = self.pair["snapshots"]["java-db"]
        java["metadata"]["NextUpdate"] = java["official"]["NextUpdate"] = "2026-12-13T03:05:00.000000001Z"
        name = "scanner/java-db/metadata.json"
        ref = self.put(name, m.encode(java["metadata"]))
        self.pair["files"][name] = self.batch["harbor"]["readback"][name] = ref
        self.store()
        self.assertEqual(m.verify_isolated()["status"], "PASS")
        with patch.object(m.time, "time_ns", return_value=NOW+1), self.assertRaisesRegex(ValueError, "expired"):
            m.verify_isolated()

    def test_changed_local_inputs(self):
        for name in ("scanner/db/trivy.db", "scanner/java-db/trivy-java.db", "scanner/index/db.json",
                     "scanner/vulndb.zip", "scanner/go-db/ID/GO-2026-1234.json", "scanner/db/metadata.json",
                     "tools/govulncheck", "tools/go1.27.5.linux-arm64.tar.gz"):
            path = self.root / name
            original, mode = path.read_bytes(), path.stat().st_mode & 0o777
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.put(name, b"changed", mode)
                m.verify_isolated()
            self.put(name, original, mode)
        self.put("scanner/go-db/ID/GO-2026-9999.json", b"{}")
        with self.assertRaisesRegex(ValueError, "extra Go data"):
            m.verify_isolated()

    def test_mixed_provenance(self):
        for obj, name, value in ((self.pair["anonymous"], "java-db", 200), (self.supply, "origin", "public"),
                                 (self.supply, "provision_sha256", HEX), (self.pair, "release_authority", True),
                                 (self.supply["trivy"], "manifest", "sha256:" + "b"*64),
                                 (self.go, "installer_sha256", HEX), (self.go, "tool_binding", {}),
                                 (self.go, "tool", "latest"), (self.go["probe"]["config"], "db_last_modified", AT),
                                 (self.go["probe"], "positive_control_advisories", 0),
                                 (self.go["repository_reads"], "go-dist-proxy", 0)):
            with self.subTest(name=name), patch.dict(obj, {name: value}), self.assertRaises(ValueError):
                self.store()
                m.verify_isolated()

    def test_symlink_hardlink_duplicate_fields(self):
        tool = self.root / "tools/govulncheck"
        linked = self.root / "tmp"
        os.link(tool, linked)
        with self.assertRaises(ValueError):
            m.verify_isolated()
        tool.unlink()
        tool.symlink_to(linked)
        with self.assertRaises(ValueError):
            m.verify_isolated()
        self.put("refresh.json", b'{"build":42,' + m.encode(self.batch)[1:])
        with self.assertRaisesRegex(ValueError, "ambiguous evidence"):
            m.verify_isolated()

    def test_no_cli_cache_or_source_override(self):
        path = self.root / "check.json"
        argv = [str(SCRIPT), "--isolated", "--output", str(path)]
        with contextlib.redirect_stderr(io.StringIO()):
            for flag in ("--root", "--local-cache", "--receipt", "--pair-sha256", "--tools"):
                with patch.object(sys, "argv", argv + [flag, "elsewhere"]), self.assertRaises(SystemExit):
                    m.main()
            (self.root / "refresh.json").unlink()
            with patch.object(sys, "argv", argv), patch.object(m, "refresh") as refresh, \
                    patch.object(m, "harbor_container") as engine:
                self.assertEqual(m.main(), 2)
                refresh.assert_not_called()
                engine.assert_not_called()
            self.assertEqual(json.loads(path.read_bytes())["status"], "BLOCKED")

    def test_legacy_entry_only_on_legacy_nodes(self):
        path = self.root / "classic.json"
        argv = [str(SCRIPT), "--local-cache", "/cache", "--output", str(path)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stderr(io.StringIO()), \
                patch.object(m, "refresh", side_effect=[{}, {}]) as refresh, \
                patch.object(m, "harbor_container", return_value=HEX) as engine:
            with self.assertRaises(SystemExit):
                m.main()
            refresh.assert_not_called()
            engine.assert_not_called()
            with patch.dict(os.environ, {"NODE_NAME": "ci-image-builder"}):
                self.assertEqual(m.main(), 0)
            self.assertEqual(refresh.call_count, 2)
            engine.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
