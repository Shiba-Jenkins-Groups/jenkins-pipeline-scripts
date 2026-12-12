#!/usr/bin/env python3
"""Offline contract fixtures for the isolated App develop source and legacy releases."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('adapter', Path(__file__).with_name('release-evidence.py'))
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)
COMMIT, LIBRARY, TREE = 'b' * 40, 'c' * 40, 'd' * 40
JOB = 'shiba-go-ditch-api-project/develop'
PREFIX = '/job/shiba-go-ditch-api-project/job/develop/188/'
JUNIT = 'reports/junit/go-tests.xml'
SEMGREP = 'reports/semgrep/receipt.json'


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class SourceHandoff(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='shiba-release-source-')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.source = self.root / 'checkout'
        self.source.mkdir()
        files = {
            'go.mod': b'module example', 'go.sum': b'fixture', 'scripts/ci/nexus-deps.py': b'# no execution',
            'scripts/lib/ci-go-toolchain.py': f'"linux-arm64": ("{"e"*64}", 1),\n'.encode(),
            'scripts/ci/semgrep-requirements.txt': f'semgrep==1.188.0 --hash=sha256:{"1"*64}\n'.encode(),
        }
        for file, raw in files.items():
            path = self.source / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        (self.source / 'VERSION').write_text('1.1.60\n')
        (self.source / 'scripts/ci/semgrep-rules.yml').write_bytes(b'rules: []')
        (self.source / 'Jenkinsfile').write_text(
            f"@Library('jenkins-pipeline@{LIBRARY}') _\n"
            "if (env.JOB_NAME == 'shiba-go-ditch-api-project/develop') {\n    restrictedAppDevelop()\n"
            "} else {\n    ciPipeline(\n        nexusDependencies: true,\n        semgrepSourceScan: true,\n    )\n}\n")
        self.build = dict(number=188, queueId=300, url='https://jenkins.invalid' + PREFIX,
            building=False, result='SUCCESS', timestamp=1788829200000, duration=1000, actions=[
                dict(remoteUrls=[adapter.LIBRARY_REMOTE], lastBuiltRevision=dict(SHA1=LIBRARY, branch=[])),
                dict(remoteUrls=[adapter.SOURCE_REMOTE], lastBuiltRevision=dict(
                    SHA1=COMMIT, branch=[dict(name='refs/remotes/origin/develop')])),
                dict(_class='hudson.tasks.junit.TestResultAction', failCount=0, skipCount=1, totalCount=2)])
        stages = ['Prepare（準備）', 'Checkout', 'Load Scripts', 'Detect', 'Continuous Integration（持續整合）',
                  'Secret Scan', 'Nexus dependencies', 'Semgrep SAST', 'Build', 'Test',
                  'Package / Publish / Tag', 'Validate source handoff', 'Declarative: Post Actions']
        self.workflow = dict(id='188', status='SUCCESS', stages=[dict(name=s, status='SUCCESS') for s in stages])
        deps = dict(schema=1, job=JOB, commit=COMMIT, build_number='188', module_count=1, wheel_count=1,
                    inputs={k:digest(v) for k,v in files.items()}, sdk_sha256='e'*64, bundle_sha256='f'*64)
        receipt = json.dumps(deps).encode()
        xml = b'<testsuites><testsuite><testcase/><testcase><skipped/></testcase></testsuite></testsuites>'
        stamp = {'vcs': 'git', 'vcs.revision': COMMIT, 'vcs.modified': 'false', 'GOOS': 'linux',
                 'GOARCH': 'arm64', 'CGO_ENABLED': '0'}
        self.worker = dict(schema=1, status='PASS', job=JOB, build='188', commit=COMMIT, tree=TREE,
                           node='shiba-app-source-offline', workspace='/home/jenkins/agent/workspace/isolated-compile',
                           source_pack_sha256='2'*64, binary_sha256='3'*64, binary_bytes=1200, binary_stamp=stamp,
                           bundle_sha256=deps['bundle_sha256'], receipt_sha256=digest(receipt), go_proxy='off',
                           junit_sha256=digest(xml), tests=dict(passed=1, skipped=1, failed=0),
                           version='1.1.60', release_authority=False, sdk='go version go1.27.5 linux/arm64')
        self.scan = dict(source_commit=COMMIT, build_number='188', scanner='semgrep-ce', scanner_version='1.188.0',
                         rules_sha256=digest(b'rules: []'), requirements_sha256=deps['inputs'][adapter.WHEELS],
                         files_scanned=1, findings=1)
        self.files = {adapter.RECEIPT_PATH:receipt, 'gitleaks-report.json':b'[]', JUNIT:xml,
                      adapter.SOURCE_WORKER:self.worker, SEMGREP:self.scan,
                      'reports/semgrep/semgrep.json':dict(errors=[], results=[{}], version='1.188.0', paths=dict(scanned=['a.go'])),
                      'reports/semgrep/semgrep.sarif':dict(version='2.1.0', runs=[{}])}

    def collect(self):
        def get(_, path, **limits):
            self.assertTrue(path.startswith(PREFIX))
            key = path[len(PREFIX):]
            if key == 'api/json':
                return json.dumps(self.build).encode()
            if key == 'wfapi/describe':
                return json.dumps(self.workflow).encode()
            self.assertTrue(key.startswith('artifact/'))
            raw = self.files[key[len('artifact/'):]]
            self.assertIn('max_xml_bytes' if key.endswith('.xml') else 'max_bytes', limits)
            return raw if isinstance(raw, bytes) else json.dumps(raw).encode()
        with patch.object(adapter, 'jenkins_get', side_effect=get):
            return adapter.inspect('https://jenkins.invalid','develop',188,lean=True)

    def bind(self, identity):
        commands = {('git','rev-parse','HEAD'): COMMIT, ('git','rev-parse','HEAD^{tree}'): TREE,
                    ('git','status','--porcelain','--untracked-files=all'): ''}
        with patch.object(adapter, 'run', side_effect=lambda cmd, *_: commands[tuple(cmd)]):
            return adapter.bind_source(identity, self.source, self.root/'evidence')

    def test_exact_source_advisory_only_and_original_gate(self):
        result = self.bind(self.collect())
        self.assertEqual(result['job'], JOB)
        self.assertEqual(result['source_checkout'], dict(commit=COMMIT,library=LIBRARY,queue=300))
        self.assertEqual(result['source_handoff']['semgrep']['findings'], 1)
        self.assertEqual(set(result['source_handoff']['digests']), set(self.files))
        self.assertEqual(result['reports'], [])
        policy = adapter.policy([])
        policy.update(candidate_mode=True,develop_mode='lean-success-v1')
        policy['required_stages']['promotion'] = adapter.LEAN_STAGES
        decision = adapter.gate.evaluate(result, policy, self.root, adapter.gate.timestamp(result['completed_at']))
        self.assertEqual(decision['decision'], 'PASS')

    def test_missing_misordered_duplicate_or_extra_stage(self):
        stages = self.workflow['stages']
        for index,stage in enumerate(stages):
            with self.subTest(stage=stage['name']), patch.dict(self.workflow,
                    stages=stages[:index]+stages[index+1:]), self.assertRaises(ValueError):
                self.collect()
            with self.subTest(index=index), patch.dict(stage,status='NOT_EXECUTED'), self.assertRaises(ValueError):
                self.collect()
        for altered in (stages[::-1],stages+[stages[-1]],stages+[dict(name='Harbor Push',status='SUCCESS')]):
            with patch.dict(self.workflow,stages=altered), self.assertRaises(ValueError):
                self.collect()

    def test_no_wrong_source_or_alternate_checkout(self):
        actions = self.build['actions']
        for obj, key, value in ((self.build,'queueId',0),(self.build,'url','https://jenkins.invalid/job/untrusted/188/'),
                (actions[1],'remoteUrls',['http://other.invalid/app.git']),
                (actions[1]['lastBuiltRevision'],'branch',[dict(name='origin/develop')]),
                (self.build,'actions',actions + [actions[1]]), (self.build,'actions',actions[1:]),
                (actions[0]['lastBuiltRevision'],'SHA1','main'), (actions[2],'totalCount',3)):
            with self.subTest(key=key), patch.dict(obj,{key:value}), self.assertRaises(ValueError):
                self.collect()
        with self.assertRaises(ValueError):
            adapter.completed_build(self.build,self.workflow,None,'prod',188)

    def test_evidence_cannot_cross_runs_or_claim_a_release(self):
        for obj,key,value in ((self.worker,'commit','a'*40), (self.worker,'build','189'),
                (self.worker,'job','shiba-local-artifacts/restricted-source-qualification'),
                (self.worker,'release_authority',True),(self.worker,'go_proxy','direct'),
                (self.worker,'node','ci-image-builder'),(self.worker,'receipt_sha256','1'*64),
                (self.worker,'bundle_sha256','2'*64),(self.worker['binary_stamp'],'vcs.modified','true'),
                (self.scan,'build_number','189'),(self.scan,'source_commit','a'*40),(self.scan,'findings',0),
                (self.files,'reports/semgrep/semgrep.sarif',{}),(self.files,'gitleaks-report.json',b'[{}]'),
                (self.files,adapter.SOURCE_WORKER,b'{"schema":1,"schema":1}'),(self.files, JUNIT,b'<changed/>')):
            with self.subTest(field=key), patch.dict(obj,{key:value}), self.assertRaises(ValueError):
                self.collect()

    def test_bad_junit_even_with_matching_digest(self):
        raw = b'<testsuite><testcase><failure/></testcase></testsuite>'
        self.files[JUNIT] = raw
        self.worker['junit_sha256'] = digest(raw)
        with self.assertRaises(ValueError):
            self.collect()

    def test_reject_downgrade_and_different_trusted_checkout(self):
        evidence = self.collect()
        for key in ('source_checkout', 'source_handoff'):
            stripped = deepcopy(evidence)
            del stripped[key]
            with self.assertRaises(ValueError):
                self.bind(stripped)
        for obj,key,value in ((evidence['source_checkout'],'library','a'*40),
                (evidence['source_handoff']['worker'],'version','1.1.61'),
                (evidence['source_handoff']['worker'],'tree','f'*40),
                (evidence['source_handoff']['semgrep'],'rules_sha256','1'*64)):
            with self.subTest(field=key), patch.dict(obj,{key:value}), self.assertRaises(ValueError):
                self.bind(evidence)
        legacy = {k:v for k,v in evidence.items() if not k.startswith('source_')}
        legacy['stages'] = [s for s in legacy['stages'] if s['name']!=adapter.HANDOFF]
        with self.assertRaises(ValueError):
            self.bind(legacy)


if __name__ == '__main__':
    unittest.main()
