import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).with_name("ci-capacity.py")
spec = importlib.util.spec_from_file_location("ci_capacity", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class AdmissionTest(unittest.TestCase):
    def invoke(self, states, inspect_result=None, *, builder="shiba-app-ci", managed_result=True):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "ci-capacity.json"
            argv = [str(SCRIPT), "--builder", builder, "--capacity-script",
                    str(Path(directory) / "k3d.py"), "--policy-config",
                    str(Path(directory) / "policy.toml"), "--output", str(output)]
            calls = []

            def observe(_script, _output):
                state = states.pop(0)
                if isinstance(state, dict):
                    return state
                return {"status": state, "nodes": [{"node": "k3d"}], "docker": {"images": {}}}

            def run(command, *, check=True):
                calls.append(command)
                if command[2] == "inspect":
                    return inspect_result or mock.Mock(returncode=1, stdout="", stderr="missing")
                if command[2] == "prune":
                    return mock.Mock(returncode=0, stdout="reclaimed", stderr="")
                raise AssertionError(command)

            def verify_managed(policy, *, allow_unregistered):
                self.assertEqual(Path(directory) / "policy.toml", policy)
                self.assertTrue(allow_unregistered)
                calls.append(["verify", "managed", "ownership"])
                if isinstance(managed_result, Exception):
                    raise managed_result
                return managed_result

            with mock.patch.object(sys, "argv", argv), mock.patch.object(module, "observe", side_effect=observe), \
                    mock.patch.object(module, "run", side_effect=run), \
                    mock.patch.object(module, "inventory", return_value=3), \
                    mock.patch.object(module, "verify_ownership"), \
                    mock.patch.object(module, "verify_registration", side_effect=verify_managed), \
                    mock.patch.object(module.time, "sleep"):
                result = module.main()
            return result, json.loads(output.read_text()), calls

    @staticmethod
    def capacity(status, free_gib, *, disk_pressure="False", taint=False, used_percent=81):
        return {
            "status": status,
            "nodes": [{
                "node": "k3d",
                "available_bytes": free_gib * module.GIB,
                "disk_pressure": disk_pressure,
                "disk_pressure_taint": taint,
                "used_percent": used_percent,
            }],
            "docker": {"images": {}},
        }

    def test_healthy_never_prunes_or_inspects(self):
        result, report, calls = self.invoke(["OK"])
        self.assertEqual(0, result)
        self.assertEqual([], calls)
        self.assertFalse(report["reclaim"]["attempted"])
        self.assertEqual(25, report["threshold_gib"]["early_gate"])
        self.assertEqual(3, report["threshold_gib"]["observed_build_peak_rounded_up"])
        self.assertEqual(10, report["threshold_gib"]["provisional_margin"])
        self.assertEqual(27, report["threshold_gib"]["builder_gc_target_free"])

    def test_observe_enforces_app_capacity_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            nodes = root / "nodes.json"
            summaries = root / "summaries.json"
            docker = root / "docker.json"
            output = root / "report.json"
            nodes.write_text(json.dumps({"items": [{
                "metadata": {"name": "k3d"},
                "status": {"conditions": [{"type": "DiskPressure", "status": "False"}]},
            }]}))
            docker.write_text(json.dumps({"Images": [], "Containers": [], "Volumes": [], "BuildCache": []}))

            run = module.run

            def observe_fixture(command, *, check=True):
                return run(command + ["--nodes-file", str(nodes), "--summaries-file", str(summaries),
                                      "--docker-file", str(docker)], check=check)

            for available, expected in ((25 * module.GIB - 1, "BLOCKED"),
                                        (25 * module.GIB, "WARNING"), (26 * module.GIB, "OK")):
                with self.subTest(available=available):
                    summaries.write_text(json.dumps({"k3d": {"node": {"fs": {
                        "capacityBytes": 90 * module.GIB, "availableBytes": available,
                    }}}}))
                    with mock.patch.object(module, "run", side_effect=observe_fixture):
                        report = module.observe(SCRIPT.with_name("k3d-capacity.py"), output)
                    self.assertEqual(expected, report["status"])
                    self.assertEqual(25, report["thresholds"]["block_free_gib"])
                    self.assertEqual(26, report["thresholds"]["warn_free_gib"])

    def test_low_capacity_prunes_dedicated_old_cache_once_then_rechecks(self):
        inspect = mock.Mock(returncode=0, stdout="Name: shiba-app-ci\nDriver: docker-container\n", stderr="")
        result, report, calls = self.invoke(["BLOCKED", "OK"], inspect)
        self.assertEqual(0, result)
        prunes = [command for command in calls if command[2] == "prune"]
        self.assertEqual(1, len(prunes))
        self.assertEqual("shiba-app-ci", prunes[0][prunes[0].index("--builder") + 1])
        self.assertEqual("until=24h", prunes[0][prunes[0].index("--filter") + 1])
        self.assertEqual(str(27 * module.GIB), prunes[0][prunes[0].index("--min-free-space") + 1])
        self.assertEqual(str(2 * module.GIB), prunes[0][prunes[0].index("--reserved-space") + 1])
        self.assertNotIn("--all", prunes[0])
        self.assertTrue(report["reclaim"]["attempted"])

    def test_low_capacity_without_builder_fails_closed_without_shared_prune(self):
        result, report, calls = self.invoke(["BLOCKED", "BLOCKED"])
        self.assertEqual(2, result)
        self.assertEqual("BLOCKED", report["status"])
        self.assertFalse(report["reclaim"]["attempted"])
        self.assertFalse(any(command[2] == "prune" for command in calls))

    def test_wrong_driver_fails_without_prune(self):
        inspect = mock.Mock(returncode=0, stdout="Driver: docker\n", stderr="")
        result, report, calls = self.invoke(["BLOCKED"], inspect)
        self.assertEqual(2, result)
        self.assertIn("not isolated", report["reason"])
        self.assertFalse(any(command[2] == "prune" for command in calls))

    def test_low_capacity_verifies_managed_owner_before_prune(self):
        result, report, calls = self.invoke(["BLOCKED", "OK"], builder=module.MANAGED_BUILDER)
        self.assertEqual(0, result)
        self.assertEqual(["ownership", "prune"], [command[2] for command in calls])
        self.assertTrue(report["reclaim"]["attempted"])

    def test_low_capacity_refuses_prune_when_managed_ownership_fails(self):
        result, report, calls = self.invoke(
            ["BLOCKED"], builder=module.MANAGED_BUILDER, managed_result=RuntimeError("policy mismatch")
        )
        self.assertEqual(2, result)
        self.assertEqual(["ownership"], [command[2] for command in calls])
        self.assertFalse(report["reclaim"]["attempted"])
        self.assertEqual("policy mismatch", report["reason"])

    def test_waits_for_async_k3d_reclaim_then_passes(self):
        inspect = mock.Mock(returncode=0, stdout="Name: shiba-app-ci\nDriver: docker-container\n", stderr="")
        blocked = self.capacity("BLOCKED", 24)
        recovered = self.capacity("WARNING", 25, used_percent=76)
        result, report, calls = self.invoke([blocked, blocked, recovered], inspect)
        self.assertEqual(0, result)
        self.assertEqual("PASS", report["status"])
        self.assertTrue(report["recovery_wait"]["attempted"])
        self.assertEqual("capacity-converged", report["recovery_wait"]["outcome"])
        self.assertEqual(1, len(report["recovery_wait"]["observations"]))
        self.assertEqual(1, len([command for command in calls if command[2] == "prune"]))

    def test_persistent_low_capacity_times_out_without_broadening_reclaim(self):
        inspect = mock.Mock(returncode=0, stdout="Name: shiba-app-ci\nDriver: docker-container\n", stderr="")
        blocked = self.capacity("BLOCKED", 24)
        result, report, calls = self.invoke([blocked] * 14, inspect)
        self.assertEqual(2, result)
        self.assertEqual("timeout", report["recovery_wait"]["outcome"])
        self.assertEqual(12, len(report["recovery_wait"]["observations"]))
        prunes = [command for command in calls if command[2] == "prune"]
        self.assertEqual(1, len(prunes))
        self.assertNotIn("--all", prunes[0])

    def test_critical_capacity_never_waits(self):
        inspect = mock.Mock(returncode=0, stdout="Name: shiba-app-ci\nDriver: docker-container\n", stderr="")
        blocked = self.capacity("BLOCKED", 10, used_percent=91)
        result, report, _calls = self.invoke([blocked, blocked], inspect)
        self.assertEqual(2, result)
        self.assertFalse(report["recovery_wait"]["attempted"])
        self.assertIn("outside the safe transient recovery band", report["recovery_wait"]["skipped"])

    def test_disk_pressure_never_waits(self):
        inspect = mock.Mock(returncode=0, stdout="Name: shiba-app-ci\nDriver: docker-container\n", stderr="")
        blocked = self.capacity("BLOCKED", 25, disk_pressure="True")
        result, report, _calls = self.invoke([blocked, blocked], inspect)
        self.assertEqual(2, result)
        self.assertFalse(report["recovery_wait"]["attempted"])


if __name__ == "__main__":
    unittest.main()
