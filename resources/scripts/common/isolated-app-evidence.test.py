"""Mock Jenkins archive + original candidate, scanner and report contracts."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('old', Path(__file__).with_name('release-candidate.test.py'))
old = importlib.util.module_from_spec(spec)
spec.loader.exec_module(old)
adapter, gate = old.adapter, old.gate


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(obj):
    return gate.canonical(obj) + b'\n'


class Evidence(unittest.TestCase):
    def setUp(self):
        case = old.CandidateTests('test_compose_scans_once_in_coordinator_with_all_scanners_mandatory')
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.compose()
        self.case = case
        e = self.e = case.evidence
        case.policy['isolated_app_candidate_v1'] = True
        e['stages'] = [dict(name=n, result='SUCCESS') for n in gate.APP_OFFLINE_STAGES]
        self.build = dict(number=1, building=False, result='SUCCESS', timestamp=1788868800000,
            duration=2000, queueId=384, url='http://jenkins.invalid/job/' + gate.PRODUCT + '/job/prod/1/',
            actions=[dict(remoteUrls=[adapter.LIBRARY_REMOTE], lastBuiltRevision={'SHA1':'e'*40})])
        self.workflow = dict(id='1', status='SUCCESS', stages=[dict(name=n, status='SUCCESS')
                                                              for n in gate.APP_OFFLINE_STAGES])
        self.image = (f"APP_NAME={gate.PRODUCT}\nBRANCH=prod\nBUILD_NUMBER=1\nAPP_VERSION=1.0.32\n"
                      f"IMAGE_REF={e['image_ref']}\nIMAGE_DIGEST={e['image_digest']}\n")
        candidate = {k: e[k] for k in ('mode','product','commit','job','build','branch','version',
                                       'stage_checks','artifact','artifact_name')}
        self.candidate = dict(candidate, schema_version=1)
        identity = dict(commit=e['commit'], job=e['job'], build=1, version=e['version'], run='f'*32,
                        tree='a'*40, library='e'*40)
        self.deps = dict(schema=1, job=e['job'], build_number='1', commit=e['commit'], module_count=4,
                         wheel_count=0, sdk_sha256='a'*64, bundle_sha256='8'*64,
                         inputs={k:'c'*64 for k in ('go.mod','go.sum',adapter.TOOLCHAIN,'scripts/ci/nexus-deps.py')})
        dep = sha(encoded(self.deps))
        source = dict(identity, schema='app-compiler-dispatch/v1', queue=384, source_pack_sha256='a'*64,
                      dependency_sha256=dep, secret_scan_sha256=sha(b'[]'))
        artifact = e['artifact']['sha256']
        compiled = dict(schema='shiba-offline-compilation/v1', identity=identity, release_authority=False,
                        artifact_sha256=artifact, source_pack_sha256='a'*64, package_sha256='4'*64,
                        dependency_sha256=dep, candidate_sha256=sha(gate.canonical(self.candidate)),
                        export_sha256='5'*64)
        labels = {'app.name':gate.PRODUCT, 'app.version':e['version'], 'app.branch':'prod',
                  'app.build':'1', 'app.tag':'', 'app.artifact.sha256':artifact,
                  'org.opencontainers.image.revision':e['commit'], 'app.ops.paired-backup-verify':'1',
                  'app.ops.service-control-owner':'1', 'maintainer':'shiba-dev'}
        image = dict(manifest=e['image_digest'], artifact_sha256=artifact, platform='linux/arm64',
                     config='sha256:'+'7'*64, archive_sha256='6'*64, diff_ids=['sha256:'+'8'*64])
        load = dict(image, scope='LOCAL', binary_verified=True, bootstrap_empty=True, health='PASS',
                    shutdown='PASS', cleanup='PASS', status='PASS', exit_code=0, host_mounts=0,
                    oom_killed=False, network='none', user='65532:65532', engine_id=e['image_digest'],
                    commit=e['commit'], labels=labels)
        vm = dict(identity, schema='shiba-isolated-handoff/v1', scope='LOCAL', status='PASS',
                  release_authority=False, published=False, scratch_cleaned=True, guest_uplinks=0,
                  guest_host_sockets=0, candidate=dict(image, revision=e['commit']), isolated_load=load)
        vm.pop('version')
        push = dict(status='CANDIDATE_READ_BACK', approval_sha256='c'*64, release_authority=False,
                    release_gate_evaluated=False, identity=identity, image_ref=e['image_ref'],
                    image_digest=e['image_digest'], handoff_sha256=sha(encoded(vm)), queue=384,
                    candidate_sha256=compiled['candidate_sha256'], compilation_sha256=sha(encoded(compiled)))
        self.proof = e['app_handoff'] = dict(source=source, compiled=compiled, handoff=vm, submission=push,
                                             secret_sha256=sha(b'[]'), dependency_sha256=dep)

    def complete(self):
        return adapter.completed_build(self.build, self.workflow, self.image, 'prod', 1,
                                       candidate=self.candidate, app_proof=self.proof)

    def test_gate(self):
        self.assertEqual(self.complete()['commit'], self.e['commit'])
        self.assertEqual(self.case.evaluate()['decision'], 'PASS')
        self.case.policy['isolated_app_candidate_v1'] = False
        with self.assertRaises(ValueError):
            self.case.evaluate()

    def test_no_silent_legacy_fallback(self):
        self.e.pop('app_handoff')
        self.e['stages'] = [dict(name=n, result='SUCCESS') for n in gate.COMPOSE_STAGES]
        with self.assertRaisesRegex(ValueError, 'isolated candidate'):
            self.case.evaluate()

    def test_jenkins_archive(self):
        files = {'api/json':encoded(self.build), 'wfapi/describe':encoded(self.workflow),
                 'artifact/image-ref.txt':self.image.encode(), 'artifact/gitleaks-report.json':b'[]',
                 'artifact/.pipeline/candidate.json':gate.canonical(self.candidate),
                 'artifact/.nexus-deps/receipt.json':encoded(self.deps)}
        files.update({'artifact/' + name: encoded(self.proof[key]) for key,name in adapter.APP_RECORDS.items()})
        def fetch(base, suffix, **kwargs):
            key = suffix.split('/prod/1/', 1)[1]
            if key in files:
                return files[key]
            return (self.case.root / key.removeprefix('artifact/')).read_bytes()
        with patch.object(adapter, 'jenkins_get', fetch), patch.object(adapter, 'isolated_transport', return_value=True):
            target = Path(self.enterContext(tempfile.TemporaryDirectory()))
            data = adapter.inspect('http://jenkins.invalid', 'prod', 1, target)
            self.assertEqual(data['app_handoff'], self.proof)
            self.assertEqual(data['dependency_receipt'], self.deps)
            files['artifact/gitleaks-report.json'] = b'[1]'
            with self.assertRaises(ValueError):
                adapter.inspect('http://jenkins.invalid', 'prod', 1, target)

    def test_wrong_stage_checkout_or_queue(self):
        for name in gate.APP_OFFLINE_STAGES:
            with patch.dict(self.workflow, stages=[s for s in self.workflow['stages'] if s['name'] != name]):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    self.complete()
        for change in (dict(queueId=1), dict(actions=[]), dict(actions=self.build['actions']*2),
                       dict(url='http://jenkins.invalid/job/other/job/prod/1/')):
            with patch.dict(self.build, change), self.assertRaises(ValueError):
                self.complete()
        with patch.dict(self.proof['compiled'], dependency_sha256='c'*64), self.assertRaises(ValueError):
            self.complete()

    def test_runtime_mismatch_even_with_rehashed_handoff(self):
        for key, value in [('host_mounts',1),('bootstrap_empty',False),('health','FAIL'),('shutdown','FAIL'),
                           ('cleanup','FAIL'), ('exit_code',137), ('oom_killed',True), ('user','root'),
                           ('binary_verified', False), ('network','bridge'), ('manifest','sha256:'+'f'*64)]:
            proof = copy.deepcopy(self.proof)
            proof['handoff']['isolated_load'][key] = value
            proof['submission']['handoff_sha256'] = sha(encoded(proof['handoff']))
            with self.subTest(field=key), patch.dict(self.e, app_handoff=proof), self.assertRaises(ValueError):
                self.case.evaluate()


if __name__ == '__main__':
    unittest.main()
