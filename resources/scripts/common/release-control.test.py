#!/usr/bin/env python3
"""Coordinator behavior with fake API payloads, scanners, and local Git only."""
import copy
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parent


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


fixtures = load("gate_tests", "release-gate.test.py")
adapter = load("evidence_adapter", "release-evidence.py")
promotion = load("promotion_control", "release-promotion.py")


class Controls(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ReleaseGateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.policy = self.fixture.policy
        self.evidence = self.fixture.evidence
        self.now, self.key = self.fixture.now, self.fixture.key

    def build_inputs(self, branch="develop"):
        built = {"number": 188, "building": False, "result": "SUCCESS", "timestamp": 1788829200000,
                 "duration": 1000, "actions": [
                     {"lastBuiltRevision": {"SHA1": "a" * 40, "branch": [{"name": "main"}]}},
                     {"lastBuiltRevision": {"SHA1": "b" * 40, "branch": [{"name": branch}]}}]}
        stages = [{"name": name, "status": "SUCCESS"} for name in adapter.STAGES]
        stages.append({"name": adapter.FINALIZE, "status": "SUCCESS" if branch == "prod" else "NOT_EXECUTED"})
        workflow = {"id": "188", "status": "SUCCESS", "stages": stages}
        image = (f"APP_NAME={adapter.gate.PRODUCT}\nBRANCH={branch}\nBUILD_NUMBER=188\nAPP_VERSION=1.0.32\n"
                 f"IMAGE_REF=localhost:9290/{adapter.gate.PRODUCT}/{branch}/1.0.32:188\nIMAGE_DIGEST={self.fixture.digest}\n")
        return built, workflow, image

    def mixed_advisories(self):
        graph = self.fixture.configure_openpgp_not_applicable()
        for advisory, package, version in [('GO-2026-5932', 'golang.org/x/crypto', 'v0.56.0'),
                                           ('DLA-4792-1', 'tzdata', '2026b-0+deb12u1')]:
            self.fixture.native['trivy']['Results'][0]['Vulnerabilities'].append({
                'VulnerabilityID': advisory, 'PkgName': package,
                'InstalledVersion': version, 'Severity': 'UNKNOWN'})
            self.fixture.native['harbor']['report']['vulnerabilities'].append({
                'id': advisory, 'package': package, 'version': version, 'severity': 'Unknown'})
        self.fixture.native['govulncheck']['messages'].append({'finding': {
            'osv': 'GO-2026-5932', 'trace': [{'module': 'golang.org/x/crypto', 'version': 'v0.56.0'}]}})
        self.fixture.write_reports()
        return graph

    def approve_mixed(self):
        return promotion.approve(self.evidence, self.policy, self.root,
            {'id': 'mixed-advisory-fixture', 'approver': 'test-approver',
             'reason': 'Accept only this build and its exact tzdata findings'}, self.key, self.now)

    def test_mixed_not_applicable_and_waivable_findings_share_exact_approval_set(self):
        self.mixed_advisories()
        original = {p.name: p.read_bytes() for p in self.root.glob('*.json')}
        review = promotion.review(self.evidence, self.policy, self.root, self.now)
        self.assertEqual(review['decision'], 'NEEDS_APPROVAL')
        self.assertEqual(len(review['findings']), 2)
        self.assertEqual({item['id'] for item in review['findings'].values()}, {'DLA-4792-1'})
        self.assertEqual({item['scanner'] for item in review['findings'].values()}, {'trivy', 'harbor'})
        approval = self.approve_mixed()
        self.assertEqual(approval['payload']['finding_keys'], sorted(review['findings']))
        decision = promotion.gate.evaluate(self.evidence, self.policy, self.root, self.now,
                                           approval, self.key)
        self.assertEqual((decision['decision'], decision['finding_count']), ('APPROVED_EXCEPTION', 2))
        self.assertEqual({p.name: p.read_bytes() for p in self.root.glob('*.json')}, original)

    def test_mixed_findings_cannot_approve_unproven_not_applicable_advisory(self):
        graph = self.mixed_advisories()
        graph['graphs'][0]['packages'].append('golang.org/x/crypto/openpgp/packet')
        self.evidence['package_graph'] = self.fixture.write('package-graphs.json', graph)
        with self.assertRaisesRegex(promotion.gate.InvalidEvidence, 'affected openpgp package'):
            self.approve_mixed()
        graph['graphs'][0]['packages'].pop()
        self.evidence['package_graph'] = self.fixture.write('package-graphs.json', graph)
        self.fixture.native['govulncheck']['messages'][-1]['finding']['trace'][0]['package'] = 'golang.org/x/crypto/openpgp'
        self.fixture.write_reports()
        with self.assertRaisesRegex(promotion.gate.InvalidEvidence, 'govulncheck reports'):
            self.approve_mixed()

    def test_mixed_findings_legacy_broad_approval_and_tampered_report_still_block(self):
        self.mixed_advisories()
        with self.assertRaisesRegex(promotion.gate.InvalidEvidence, 'approval does not match exact findings'):
            promotion.gate.evaluate(self.evidence, self.policy, self.root, self.now,
                                    self.fixture.approval(), self.key)
        (self.root / 'trivy-native.json').write_text('{}')
        with self.assertRaisesRegex(promotion.gate.InvalidEvidence, 'checksum mismatch'):
            self.approve_mixed()

    def test_mixed_findings_preserve_other_advisories_for_explicit_review(self):
        self.mixed_advisories()
        self.fixture.native['harbor']['report']['vulnerabilities'].append({
            'id': 'CVE-TEST-UNAPPROVED', 'package': 'other', 'version': '1', 'severity': 'High'})
        self.fixture.write_reports()
        review = promotion.review(self.evidence, self.policy, self.root, self.now)
        self.assertEqual(len(review['findings']), 3)
        self.assertEqual({item['id'] for item in review['findings'].values()},
                         {'DLA-4792-1', 'CVE-TEST-UNAPPROVED'})

    def lean_inputs(self):
        built, _, _ = self.build_inputs('develop')
        stages = ([{"name": name, "status": "SUCCESS"} for name in adapter.LEAN_STAGES]
                  + [{"name": name, "status": "NOT_EXECUTED"} for name in adapter.LEAN_SKIPPED]
                  + [{"name": "Prepare（準備）", "status": "SUCCESS"},
                     {"name": "Continuous Integration（持續整合）", "status": "SUCCESS"},
                     {"name": "Continuous Delivery（持續交付）", "status": "NOT_EXECUTED"}])
        return built, {"id": "188", "status": "SUCCESS", "stages": stages}

    def test_real_shape_selects_product_commit_not_library(self):
        evidence = adapter.completed_build(*self.build_inputs(), "develop", 188)
        self.assertEqual(evidence["commit"], "b" * 40)
        self.assertTrue(evidence["post_complete"])
        self.assertTrue(evidence["immutable_image"].endswith("@" + self.fixture.digest))

    def test_lean_develop_requires_success_and_proves_skipped_release_work(self):
        built, workflow = self.lean_inputs()
        evidence = adapter.completed_build(built, workflow, None, 'develop', 188, lean=True)
        self.assertEqual(evidence['mode'], 'lean-develop-success-v1')
        self.assertNotIn('image_digest', evidence)
        workflow['stages'][len(adapter.LEAN_STAGES)]['status'] = 'SUCCESS'
        with self.assertRaisesRegex(ValueError, 'unexpectedly executed'):
            adapter.completed_build(built, workflow, None, 'develop', 188, lean=True)

    def test_lean_develop_semgrep_is_optional_and_preserves_original_stage_evidence(self):
        built, workflow = self.lean_inputs()
        baseline = adapter.completed_build(built, workflow, None, 'develop', 188, lean=True)
        stage_name = 'Semgrep SAST'
        insert_at = adapter.LEAN_STAGES.index('Secret Scan') + 1
        workflow['stages'].insert(insert_at, {'name': stage_name, 'status': 'SUCCESS'})
        evidence = adapter.completed_build(built, workflow, None, 'develop', 188, lean=True)
        expected = baseline['stages'][:]
        expected.insert(insert_at, {'name': stage_name, 'result': 'SUCCESS'})
        self.assertEqual(evidence['stages'], expected)
        self.assertEqual(evidence['reports'], [])
        workflow['stages'] = [stage for stage in workflow['stages'] if stage['name'] != 'Test']
        with self.assertRaisesRegex(ValueError, 'required CI stage missing'):
            adapter.completed_build(built, workflow, None, 'develop', 188, lean=True)

    def test_nexus_transfer_binds_exact_job_and_checkout(self):
        import hashlib
        built, flow = self.lean_inputs()
        flow['stages'][4:4] = [dict(name=n, status='SUCCESS') for n in ('Nexus dependencies', 'Semgrep SAST')]
        source = (self.root / 'receipt-source').resolve()
        source.mkdir()
        sdk = 'a' * 64
        files = {'go.mod': b'module test', 'go.sum': b'locked', 'scripts/ci/nexus-deps.py': b'never executed',
                 adapter.TOOLCHAIN: ("    'linux-arm64': ('" + sdk + "', 1),\n").encode(),
                 adapter.WHEELS: b'example==1 --hash=sha256:' + b'9' * 64}
        for name, content in files.items():
            p = source / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content)
        (source / 'Jenkinsfile').write_text('    nexusDependencies: true,\n    semgrepSourceScan: true,\n')
        receipt = dict(schema=1, job=adapter.gate.PRODUCT + '/develop', commit='b' * 40, build_number='188',
                       sdk_sha256=sdk, bundle_sha256='d' * 64, module_count=1, wheel_count=1,
                       inputs={k:hashlib.sha256(v).hexdigest() for k,v in files.items()})
        def collect(value):
            with patch.object(adapter, 'jenkins_get', side_effect=[
                    json.dumps(built), json.dumps(flow), value]) as get:
                result = adapter.inspect('http://fixture.invalid', 'develop', 188, lean=True)
                self.assertEqual(get.call_args.args[1],
                    '/job/shiba-go-ditch-api-project/job/develop/188/artifact/.nexus-deps/receipt.json')
                return result
        raw = json.dumps(receipt).encode()
        evidence = collect(raw)
        adapter.verify_dependency_inputs(evidence, source)
        for key, value in [('commit','f'*40),('job','other'),('schema',True),('build_number','189'),
                           ('module_count',False),('bundle_sha256','x'),('inputs',{}),('wheel_count',0),
                           ('sdk_sha256','9'*64),('wheel_count',2)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                adapter.verify_dependency_inputs(collect(json.dumps(dict(receipt,**{key:value})).encode()), source)
        for bad in [b'{"schema":1,' + raw[1:], b' ' * 16385 + raw]:
            with self.assertRaises(ValueError):
                collect(bad)
        for name in ['Nexus dependencies','Semgrep SAST']:
            with self.assertRaises(ValueError):
                adapter.verify_dependency_inputs(dict(evidence, stages=[
                    s for s in evidence['stages'] if s['name']!=name]), source)
        (source/'go.sum').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'checkout digest mismatch'):
            adapter.verify_dependency_inputs(evidence, source)

    def test_nexus_stage_must_be_successful_and_unique(self):
        for statuses in [('SUCCESS','SUCCESS'),('UNSTABLE',),('FAILURE',),('NOT_EXECUTED',)]:
            built, flow = self.lean_inputs()
            flow['stages'].extend(dict(name='Nexus dependencies',status=s) for s in statuses)
            with self.assertRaisesRegex(ValueError, 'Nexus stage'):
                adapter.completed_build(built, flow, None, 'develop',188,lean=True)

    def test_prod_transfer_does_not_require_wheels_or_allow_pr(self):
        identity=dict(branch='prod',job=adapter.gate.PRODUCT+'/prod',build=265,commit='c'*40,
                      stages=[dict(name='Nexus dependencies',result='SUCCESS')])
        receipt = dict(schema=1, job=identity['job'], commit=identity['commit'], build_number='265',
                       sdk_sha256='a'*64, bundle_sha256='d'*64, module_count=42, wheel_count=0,
                       inputs={k:'e'*64 for k in ('go.mod','go.sum','scripts/ci/nexus-deps.py',adapter.TOOLCHAIN)})
        self.assertEqual(adapter.dependency_receipt(json.dumps(receipt).encode(),identity),receipt)
        for update in (dict(job=adapter.gate.PRODUCT+'/PR-1'),dict(wheel_count=67)):
            with self.assertRaises(ValueError):
                adapter.dependency_receipt(json.dumps(dict(receipt, **update)).encode(),identity)

    def test_lean_develop_semgrep_must_be_successful_and_unique(self):
        built, workflow = self.lean_inputs()
        for status in ('NOT_EXECUTED', 'FAILED', 'UNSTABLE', 'ABORTED'):
            candidate = copy.deepcopy(workflow)
            candidate['stages'].append({'name': 'Semgrep SAST', 'status': status})
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, 'non-success lean Semgrep SAST'):
                adapter.completed_build(built, candidate, None, 'develop', 188, lean=True)
        workflow['stages'].extend([{'name': 'Semgrep SAST', 'status': 'SUCCESS'}] * 2)
        with self.assertRaisesRegex(ValueError, 'duplicate CI stage'):
            adapter.completed_build(built, workflow, None, 'develop', 188, lean=True)

    def test_legacy_develop_omits_skipped_semgrep_and_rejects_execution(self):
        built, workflow, image = self.build_inputs()
        baseline = adapter.completed_build(built, workflow, image, 'develop', 188)
        semgrep_stage = {'name': 'Semgrep SAST', 'status': 'NOT_EXECUTED'}
        workflow['stages'].append(semgrep_stage)
        self.assertEqual(adapter.completed_build(built, workflow, image, 'develop', 188), baseline)
        for status in ('SUCCESS', 'FAILED'):
            semgrep_stage['status'] = status
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, 'must be skipped outside lean develop'):
                adapter.completed_build(built, workflow, image, 'develop', 188)

    def test_release_gate_confines_semgrep_evidence_to_lean_develop(self):
        self.evidence['stages'].append({'name': 'Semgrep SAST', 'result': 'SUCCESS'})
        with self.assertRaisesRegex(ValueError, 'unexpected Semgrep SAST stage outside lean develop'):
            promotion.gate.evaluate(self.evidence, self.policy, self.root, self.now)
        self.policy['develop_mode'] = 'lean-success-v1'
        self.evidence.update(mode='lean-develop-success-v1', reports=[])
        self.evidence.pop('image_digest')
        self.assertEqual(promotion.gate.evaluate(self.evidence, self.policy, self.root, self.now)['decision'], 'PASS')
        self.evidence['stages'][-1]['result'] = 'UNSTABLE'
        with self.assertRaisesRegex(ValueError, 'non-success stage'):
            promotion.gate.evaluate(self.evidence, self.policy, self.root, self.now)

    def test_lean_source_binding_uses_exact_clean_checkout_version(self):
        built, workflow = self.lean_inputs()
        identity = adapter.completed_build(built, workflow, None, 'develop', 188, lean=True)
        source, output = self.root / 'lean-source', self.root / 'lean-evidence'
        source.mkdir()
        (source / 'VERSION').write_text('1.0.60\n')
        with patch.object(adapter, 'run', side_effect=[identity['commit'], '']):
            evidence = adapter.bind_source(identity, source, output)
        self.assertEqual(evidence['version'], '1.0.60')
        self.assertEqual(json.loads((output / 'evidence.json').read_bytes()), evidence)

    def test_post_failure_or_absence_blocks(self):
        for missing in [False, True]:
            built, workflow, image = self.build_inputs()
            if missing:
                workflow["stages"] = [s for s in workflow["stages"] if s["name"] != "Declarative: Post Actions"]
            else:
                workflow["stages"][-2]["status"] = "FAILED"
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                adapter.completed_build(built, workflow, image, "develop", 188)

    def test_duplicate_product_shas_or_wrong_artifact_rejected(self):
        built, workflow, image = self.build_inputs()
        built["actions"].append({"lastBuiltRevision": {"SHA1": "f" * 40, "branch": [{"name": "develop"}]}})
        with self.assertRaises(ValueError):
            adapter.completed_build(built, workflow, image, "develop", 188)
        built, workflow, image = self.build_inputs()
        with self.assertRaises(ValueError):
            adapter.completed_build(built, workflow, image.replace("BUILD_NUMBER=188", "BUILD_NUMBER=189"), "develop", 188)

    def test_prod_needs_matching_finalization(self):
        built, workflow, image = self.build_inputs("prod")
        with self.assertRaises(ValueError):
            adapter.completed_build(built, workflow, image, "prod", 188)
        data = adapter.key_values(image)
        release = (f"GIT_COMMIT={'b' * 40}\nRELEASE_TAG=v1.0.32\nIMAGE_REF={data['IMAGE_REF']}\n"
                   f"IMAGE_DIGEST={data['IMAGE_DIGEST']}\nNEXUS_ARTIFACT_URL=http://nexus.invalid/artifact\n")
        evidence = adapter.completed_build(built, workflow, image, "prod", 188, release)
        self.assertEqual(evidence["gate"], "deployment")
        workflow['stages'].append({'name': 'Semgrep SAST', 'status': 'NOT_EXECUTED'})
        self.assertEqual(adapter.completed_build(built, workflow, image, 'prod', 188, release), evidence)
        workflow['stages'].append({'name': 'Semgrep SAST', 'status': 'NOT_EXECUTED'})
        with self.assertRaisesRegex(ValueError, 'duplicate CI stage'):
            adapter.completed_build(built, workflow, image, 'prod', 188, release)

    def test_duplicate_image_metadata_blocks(self):
        with self.assertRaises(ValueError):
            adapter.key_values("IMAGE_DIGEST=x\nIMAGE_DIGEST=y")

    def test_prod_routing_requires_complete_trigger_suppression(self):
        valid = '<project><properties><jenkins.branch.NoTriggerBranchProperty><strategy>NONE</strategy><triggeredBranchesRegex>^$</triggeredBranchesRegex></jenkins.branch.NoTriggerBranchProperty></properties></project>'
        adapter.prod_routing(valid)
        for invalid in ['<project/>', valid.replace('NONE', 'INDEXING'), valid.replace('^$', '.*')]:
            with self.subTest(xml=invalid), self.assertRaises(ValueError):
                adapter.prod_routing(invalid)

    def test_stream_parser_rejects_truncated_success_prefix(self):
        self.assertEqual(len(adapter.stream_objects('{"config": {}}\n {"osv": {}}')), 2)
        for raw in ['', '{"config": {}}\n {"osv":', '[]']:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                adapter.stream_objects(raw)

    def test_runtime_readiness_blocks_missing_disabled_offline_or_ambiguous_node(self):
        job = {'fullName': adapter.RELEASE_FOLDER + '/' + adapter.gate.PRODUCT + '-prod-deploy', 'buildable': True}
        node = {'assignedLabels': [{'name': 'mac-prod'}], 'offline': False, 'temporarilyOffline': False, 'numExecutors': 1}
        adapter.runtime_ready(job, {'computer': [node]}, 'mac-prod')
        for computers in [[], [node, node], [dict(node, offline=True)], [dict(node, numExecutors=0)]]:
            with self.subTest(computers=computers), self.assertRaises(ValueError):
                adapter.runtime_ready(job, {'computer': computers}, 'mac-prod')
        with self.assertRaises(ValueError):
            adapter.runtime_ready(dict(job, buildable=False), {'computer': [node]}, 'mac-prod')

    def test_scanner_collection_pins_flags_and_native_digest(self):
        self.evidence["immutable_image"] = "localhost:9290/app@" + self.fixture.digest
        out = self.root / "collected"
        sdk = self.root / "go1.27.5"
        go = str(sdk / "bin/go")
        scanner_dir = None

        def check_go_env(env):
            self.assertEqual(env["GOROOT"], str(sdk))
            self.assertEqual(env["GOTOOLCHAIN"], "local")
            self.assertEqual(env["PATH"].split(os.pathsep)[0], str(sdk / "bin"))
            self.assertEqual(env["GOWORK"], "off")
            self.assertEqual(env["GOFLAGS"], "")

        def run(command, cwd, env):
            nonlocal scanner_dir
            self.assertNotIn("TRIVY_IGNORE_UNFIXED", env)
            self.assertNotIn("HARBOR_PASS", env)
            if command[:3] == ["git", "rev-parse", "HEAD"]: return self.evidence["commit"]
            if command[0] == "git": return ""
            if command[:2] == ["go", "env"]:
                self.assertEqual(command[2:], ["-json", "GOROOT", "GOVERSION"])
                self.assertEqual(cwd, self.root)
                self.assertEqual(env["GOTOOLCHAIN"], "auto")
                return json.dumps({"GOROOT": str(sdk), "GOVERSION": "go1.27.5"})
            if command[:2] == [go, "install"]:
                check_go_env(env)
                self.assertEqual(command[2:], ["golang.org/x/vuln/cmd/govulncheck@v1.10.0"])
                scanner_dir = cwd
                self.assertTrue(scanner_dir.is_dir())
                self.assertEqual(env["GOBIN"], str(scanner_dir))
                return ""
            if Path(command[0]).name == "govulncheck":
                check_go_env(env)
                self.assertEqual(command, [str(scanner_dir / "govulncheck"), "-json", "./..."])
                self.assertEqual(cwd, self.root)
                self.assertEqual(env["GOVULNDB"], "https://vuln.go.dev")
                return json.dumps({"config": {"scanner_version": "test", "db_last_modified": "2026-09-08"}})
            if command[:2] == [go, "list"]:
                check_go_env(env)
                self.assertEqual(env["GOOS"], "linux")
                self.assertEqual(env["GOARCH"], "arm64")
                self.assertEqual(env["CGO_ENABLED"], "0")
                return "example/app\ngolang.org/x/crypto/argon2\n"
            if command == [go, "version"]:
                check_go_env(env)
                return "go version go1.27.5 linux/arm64"
            if "image" in command:
                self.assertEqual(command[command.index("--ignorefile") + 1], "/dev/null")
                self.assertEqual(command[command.index("--config") + 1], "/dev/null")
                self.assertEqual(set(command[command.index("--severity") + 1].split(',')), adapter.gate.SEVERITIES)
                return json.dumps(self.fixture.native["trivy"])
            return json.dumps({"Version": "test", "VulnerabilityDB": {"UpdatedAt": "2026-09-08"}})
        native = {"vulnerabilities": [], "scanner": {"version": "test"}, "generated_at": "2026-09-08"}
        def scan_image(api, image, *, timeout_seconds, poll_seconds):
            self.assertEqual((timeout_seconds, poll_seconds), (600, 3))
            return types.SimpleNamespace(digest=self.fixture.digest, report=native)
        fake = types.SimpleNamespace(VULNERABILITY_MIME="mime", HarborAPI=lambda *args: None,
                                     scan_image=scan_image)
        with patch.object(adapter, "run", side_effect=run), patch.object(adapter, "module", return_value=fake), \
             patch.dict('os.environ', {"HARBOR_USER": "test", "HARBOR_PASS": "secret", "TRIVY_IGNORE_UNFIXED": "true"}):
            self.evidence["reports"] = []
            adapter.scan(self.evidence, self.root, out, "http://harbor.invalid")
        self.assertEqual(len(self.evidence["reports"]), 3)
        graph = json.loads((out / "package-graphs.json").read_text())
        self.assertEqual(graph["go_version"], "go version go1.27.5 linux/arm64")
        self.assertTrue((out / "evidence.json").is_file())
        self.assertFalse(scanner_dir.exists())

    def setup_git(self):
        remote, source = self.root / "remote.git", self.root / "source"
        def cmd(*args, cwd=None):
            result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                                     '-c', 'user.name=test', '-c', 'user.email=test@example.invalid', *args],
                                    cwd=cwd, capture_output=True, text=True, check=True)
            return result.stdout.strip()
        cmd('init', '--bare', '-q', str(remote))
        cmd('init', '-q', '-b', 'prod', str(source))
        (source / 'VERSION').write_text('1.0.32\n')
        cmd('add', '.', cwd=source)
        cmd('commit', '-qm', 'base', cwd=source)
        old = cmd('rev-parse', 'HEAD', cwd=source)
        cmd('remote', 'add', 'origin', str(remote), cwd=source)
        cmd('push', '-q', 'origin', 'prod', cwd=source)
        cmd('checkout', '-qb', 'develop', cwd=source)
        (source / 'app.txt').write_text('candidate\n')
        cmd('add', '.', cwd=source)
        cmd('commit', '-qm', 'candidate', cwd=source)
        commit = cmd('rev-parse', 'HEAD', cwd=source)
        cmd('push', '-q', 'origin', 'develop', cwd=source)
        self.evidence.update(commit=commit, version='1.0.32')
        self.fixture.write_reports()
        state_dir = self.root / 'state'
        state_dir.mkdir()
        return cmd, source, remote, old, promotion.State(state_dir)

    def promote(self, source, remote, state):
        return promotion.promote(source, state, self.evidence, self.policy, self.root, self.key, self.now,
                                 expected_remote=str(remote))

    def recover(self, source, remote, state):
        return promotion.promote(source, state, self.evidence, self.policy, self.root, self.key, self.now,
                                 expected_remote=str(remote), recover=True)

    def test_exact_merge_persists_receipt_and_duplicate_is_rejected(self):
        cmd, source, remote, old, state = self.setup_git()
        receipt = self.promote(source, remote, state)
        payload = promotion.verify(receipt, self.key)
        self.assertEqual(payload['status'], 'MERGED')
        self.assertEqual(cmd('rev-list', '--parents', '-n', '1', 'HEAD', cwd=source).split(),
                         [payload['merge_commit'], old, self.evidence['commit']])
        self.assertEqual(promotion.heads(source)[1], payload['merge_commit'])
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.promote(source, remote, state)

    def test_lean_success_promotes_without_a_develop_image_claim(self):
        cmd, source, remote, old, state = self.setup_git()
        self.policy.update(develop_mode='lean-success-v1')
        self.policy['required_stages']['promotion'] = adapter.LEAN_STAGES
        self.evidence.update(mode='lean-develop-success-v1', reports=[],
                             stages=[{'name': name, 'result': 'SUCCESS'} for name in adapter.LEAN_STAGES])
        self.evidence.pop('image_digest')
        receipt = self.promote(source, remote, state)
        self.assertIsNone(promotion.verify(receipt, self.key)['develop_image_digest'])

    def test_recovery_cannot_create_a_new_release_claim(self):
        _cmd, source, remote, old, state = self.setup_git()
        with self.assertRaisesRegex(ValueError, 'no existing release claim'):
            self.recover(source, remote, state)
        self.assertFalse(state.exists(self.evidence['commit']))
        self.assertEqual(promotion.heads(source)[1], old)

    def test_recovery_reuses_signed_merged_receipt_without_another_push(self):
        cmd, source, remote, old, state = self.setup_git()
        receipt = self.promote(source, remote, state)
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        with patch.object(promotion, 'git', wraps=promotion.git) as git_call:
            recovered = self.recover(source, remote, state)
        self.assertEqual(recovered, receipt)
        self.assertFalse(any(call.args[1] == 'push' for call in git_call.call_args_list))
        self.assertEqual(promotion.heads(source)[1], promotion.verify(receipt, self.key)['merge_commit'])

        # A newer eligible build is required once the original build evidence
        # expires. It may have a different non-reproducible develop image, but
        # must revalidate the exact same source commit and version.
        self.evidence['build'] += 1
        new_digest = 'sha256:' + 'e' * 64
        self.evidence['image_digest'] = new_digest
        self.fixture.digest = new_digest
        self.fixture.native['trivy']['Metadata']['RepoDigests'] = ['registry/app@' + new_digest]
        self.fixture.native['harbor']['artifact']['digest'] = new_digest
        self.fixture.write_reports()
        self.assertEqual(self.recover(source, remote, state), receipt)

    def test_automatic_duplicate_is_classified_without_prod_resume(self):
        cmd, source, remote, _old, state = self.setup_git()
        receipt = self.promote(source, remote, state)
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        status = promotion.promotion_status(source, state, self.evidence, self.policy,
            self.root, self.key, self.now, expected_remote=str(remote))
        self.assertEqual('PENDING_RECOVERY', status['decision'])
        self.assertEqual(promotion.verify(receipt, self.key)['merge_commit'], status['merge_commit'])


    def test_recovery_rejects_tampered_or_incomplete_claim(self):
        cmd, source, remote, old, state = self.setup_git()
        receipt = self.promote(source, remote, state)
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        saved = json.loads(state.path(self.evidence['commit']).read_bytes())
        saved['signature'] = '0' * 64
        state.path(self.evidence['commit']).write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, 'signature'):
            self.recover(source, remote, state)
        receipt['payload']['status'] = 'PUSHING'
        state.write(self.evidence['commit'], promotion.sign(receipt['payload'], self.key))
        with self.assertRaisesRegex(ValueError, 'not safely resumable'):
            self.recover(source, remote, state)

        receipt['payload']['status'] = 'MERGED'
        receipt['payload']['develop_build'] = self.evidence['build'] + 1
        state.write(self.evidence['commit'], promotion.sign(receipt['payload'], self.key))
        with self.assertRaisesRegex(ValueError, 'predates existing promotion'):
            self.recover(source, remote, state)

    def test_recovery_rejects_moved_prod_or_existing_tag(self):
        cmd, source, remote, old, state = self.setup_git()
        receipt = self.promote(source, remote, state)
        merge = promotion.verify(receipt, self.key)['merge_commit']
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        cmd('tag', 'v1.0.32', merge, cwd=source)
        cmd('push', '-q', 'origin', 'refs/tags/v1.0.32', cwd=source)
        with self.assertRaisesRegex(ValueError, 'already finalized'):
            self.recover(source, remote, state)

        cmd('push', '-q', 'origin', ':refs/tags/v1.0.32', cwd=source)
        cmd('checkout', '--detach', merge, cwd=source)
        (source / 'after.txt').write_text('moved\n')
        cmd('add', '.', cwd=source)
        cmd('commit', '-qm', 'move prod', cwd=source)
        cmd('push', '-q', 'origin', 'HEAD:prod', cwd=source)
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        with self.assertRaisesRegex(ValueError, 'PROD moved'):
            self.recover(source, remote, state)

    def test_failed_gate_never_pushes_or_claims(self):
        cmd, source, remote, old, state = self.setup_git()
        self.fixture.vulnerable()
        with self.assertRaises(ValueError):
            self.promote(source, remote, state)
        self.assertEqual(promotion.heads(source)[1], old)
        self.assertFalse(state.exists(self.evidence['commit']))

    def test_superseded_develop_never_merges(self):
        cmd, source, remote, old, state = self.setup_git()
        (source / 'app.txt').write_text('next\n')
        cmd('commit', '-qam', 'next', cwd=source)
        cmd('push', '-q', 'origin', 'develop', cwd=source)
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        with self.assertRaisesRegex(ValueError, 'superseded'):
            self.promote(source, remote, state)
        self.assertEqual(promotion.heads(source)[1], old)

    def test_immutable_tag_collision_stops_before_push(self):
        cmd, source, remote, old, state = self.setup_git()
        cmd('tag', 'v1.0.32', old, cwd=source)
        cmd('push', '-q', 'origin', 'refs/tags/v1.0.32', cwd=source)
        with self.assertRaisesRegex(ValueError, 'version tag'):
            self.promote(source, remote, state)
        self.assertEqual(promotion.heads(source)[1], old)

    def test_lost_push_response_preserves_unknown_state(self):
        cmd, source, remote, old, state = self.setup_git()
        real_git = promotion.git
        def lost(source, *args):
            result = real_git(source, *args)
            if args[0] == 'push': raise ValueError('simulated lost response')
            return result
        with patch.object(promotion, 'git', side_effect=lost), self.assertRaises(ValueError):
            self.promote(source, remote, state)
        saved = promotion.verify(json.loads(state.path(self.evidence['commit']).read_bytes()), self.key)
        self.assertEqual(saved['status'], 'PUSHING')
        self.assertEqual(promotion.heads(source)[1], saved['merge_commit'])
        cmd('checkout', '--detach', self.evidence['commit'], cwd=source)
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.promote(source, remote, state)

    def test_exception_signer_requires_real_identity_and_reason(self):
        self.fixture.vulnerable()
        identity = {'id': 'fixture', 'approver': 'test-approver', 'reason': 'accepted exact fixture CVE'}
        signed = promotion.approve(self.evidence, self.policy, self.root, identity, self.key, self.now)
        self.assertEqual(promotion.gate.evaluate(self.evidence, self.policy, self.root, self.now,
                                                signed, self.key)['decision'], 'APPROVED_EXCEPTION')
        identity['approver'] = 'outsider'
        with self.assertRaises(ValueError):
            promotion.approve(self.evidence, self.policy, self.root, identity, self.key, self.now)

    def test_handoff_rejects_direct_prod_push_and_forged_receipt(self):
        receipt = promotion.sign({'kind': 'promotion', 'status': 'MERGED', 'product': promotion.gate.PRODUCT,
                                  'merge_commit': 'c' * 40, 'version': '1.0.32'}, self.key)
        self.evidence.update(gate='deployment', branch='prod', version='1.0.32')
        with self.assertRaisesRegex(ValueError, 'does not match'):
            promotion.deploy_handoff(receipt, self.key, self.evidence, self.policy, self.root, self.now)
        receipt['payload']['merge_commit'] = self.evidence['commit']
        with self.assertRaisesRegex(ValueError, 'signature'):
            promotion.deploy_handoff(receipt, self.key, self.evidence, self.policy, self.root, self.now)


if __name__ == '__main__':
    unittest.main()
