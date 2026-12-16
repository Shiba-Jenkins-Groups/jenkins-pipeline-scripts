"""Offline controls for the exact incident. No network, daemon or operator credentials."""
import datetime as dt
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('incident', Path(__file__).with_name('release-incident-309.py'))
i = importlib.util.module_from_spec(spec)
spec.loader.exec_module(i)
gate = i.gate
CREATE_TAG = i.create_tag
KEY = b'incident testing only - isolated - fixture'
PASS = {'decision': 'PASS', 'not_applicable': [], 'finding_count': 0}


class OneAttempt(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        old = Path.cwd()
        self.addCleanup(os.chdir, old)
        os.chdir(folder.name)
        def swap(obj, name, value):
            handle = patch.object(obj, name, value)
            handle.start()
            self.addCleanup(handle.stop)
        env = patch.dict(os.environ, SOURCE_BUILD='456', EXPECTED_COMMIT=i.SOURCE,
                         NEXUS_BASE_URL=i.BASE, NEXUS_CRED_USR='fixture', NEXUS_CRED_PSW='fixture')
        env.start()
        self.addCleanup(env.stop)
        self.state = i.ctl.State(Path.cwd())
        controls = Path('control').absolute()
        controls.mkdir()
        swap(i, 'CONTROL', controls)
        self.now = dt.datetime.now(dt.timezone.utc)
        policy = dict(required_scanners=['trivy', 'govulncheck', 'harbor'], max_build_age_seconds=7200,
                      max_evidence_age_seconds=3600, library_revision='b' * 40)
        identity = dict(commit=i.MERGE, build=271, version='1.1.61', branch='prod', job=gate.PRODUCT + '/prod',
                        result='SUCCESS', image_digest=i.IMAGE, artifact=dict(sha256=i.BINARY),
                        artifact_name=gate.PRODUCT + '-prod-1.1.61', gate='deployment', mode='controlled-compose-v2',
                        image_ref='localhost:9290/'+gate.PRODUCT+'/prod/1.1.61:271', completed_at=self.now.isoformat(),
                        immutable_image='localhost:9290/'+gate.PRODUCT+'/prod/1.1.61@'+i.IMAGE, reports=[])
        self.identity = identity
        self.evidence = dict(identity, package_graph={}, reports=[{'path': s + '.json'} for s in policy['required_scanners']])
        promotion = i.ctl.sign(dict(status='MERGED', merge_commit=i.MERGE, source_commit=i.SOURCE, develop_build=452), KEY)
        self.failed = i.ctl.sign(dict(status='FAILED', kind='finalization', commit=i.MERGE, digest=i.IMAGE,
                                      decision=PASS, external_writes_may_have_started=True, artifact_sha256=i.BINARY,
                                      evidence_sha256=i.sha(gate.canonical(self.evidence))), KEY)
        self.state.write(i.MERGE, self.failed)
        for path in (i.ROOT, Path('prod/source'), Path('develop/evidence'), i.ORIGINAL/'control', i.ORIGINAL/i.ROOT):
            path.mkdir(parents=True)
        i.save(controls/'policy.json', policy)
        i.save(Path('develop/evidence/evidence.json'),dict(commit=i.SOURCE, build=456, gate='promotion'))
        i.save(Path('promotion.json'), promotion)
        i.save(Path('prod/identity.json'), identity)
        originals = {'control/policy.json': dict(policy,library_revision='a'*40), 'prod/identity.json':identity,
                     'prod/evidence/evidence.json':self.evidence, 'promotion.json':promotion, 'finalization.json':self.failed}
        for report in self.evidence['reports']:
            originals['prod/evidence/'+report['path']] = {'completed_at':self.now.isoformat()}
        for name,value in originals.items():
            i.save(i.ORIGINAL/name,value)
        swap(i,'PIN',{name:i.sha((i.ORIGINAL/name).read_bytes()) for name in originals})
        self.events = []
        self.tagged = False
        self.bad_read = False
        def git(source, *args):
            if args[0] == 'ls-remote':
                return i.MERGE + '\trefs/tags/v1.1.61^{}' if self.tagged else ''
            return {'remote':i.ctl.REMOTE, 'rev-parse':i.MERGE, 'status':''}[args[0]]
        def create(source):
            self.assertTrue(Path(i.CLAIM).exists())
            self.events.append('tag')
            self.tagged = True
        def binary(client, url, want):
            self.assertEqual((url,want),(i.URL,i.BINARY))
            self.events.append('get-binary')
            gate.require(not self.bad_read, 'binary mismatch')
        swap(i.ctl, 'git', git)
        swap(i.ctl, 'heads', lambda _: (i.SOURCE,i.MERGE))
        swap(i, 'create_tag', create)
        swap(i.nexus.NexusArchive,'check_binary',binary)
        swap(i.nexus.NexusArchive,'request',lambda *a: self.fail('unexpected network request'))
        swap(gate,'evaluate',lambda *a: PASS)
        swap(gate,'verified_bytes',lambda *a:b'')
        labels={'app.artifact.sha256':i.BINARY,'org.opencontainers.image.revision':i.MERGE,'app.name':gate.PRODUCT,
                'app.branch':'prod','app.version':'1.1.61'}
        swap(i.iso,'verified',lambda _: [dict(RepoDigests=[identity['immutable_image']], Config=dict(Labels=labels))])

    def run_step(self,func,seconds=0):
        with self.state.lock():
            func(KEY,self.state,self.now + dt.timedelta(seconds=seconds))
        self.assertEqual(self.state.read(i.MERGE), self.failed)

    def test_reconcile_once_get_only(self):
        self.run_step(i.prepare)
        self.run_step(i.finalize)
        self.assertEqual(self.events,['get-binary','tag'])
        self.assertEqual(i.ctl.verify(i.read(Path('finalization.json')), KEY)['status'],'SUCCESS')
        with self.assertRaisesRegex(gate.InvalidEvidence, 'already claimed'):
            self.run_step(i.finalize)
        self.assertEqual(self.events,['get-binary','tag'])

    def test_expired_scan_refresh_only(self):
        self.run_step(i.prepare,3601)
        self.assertFalse(any(i.ROOT.iterdir()))
        self.assertEqual(i.ctl.verify(i.read(Path('incident-309-plan.json')),KEY)['mode'],'refresh')

    def test_expired_release_stops(self):
        with self.assertRaisesRegex(gate.InvalidEvidence,'#271 expired'):
            self.run_step(i.prepare,7201)
        self.assertEqual(self.events,[])

    def test_unchanged_legacy_state_required(self):
        self.state.write(i.MERGE,i.ctl.sign({'status':'SUCCESS'},KEY))
        with self.assertRaisesRegex(gate.InvalidEvidence,'wrong failed claim'):
            self.run_step(i.prepare)

    def test_different_identity_or_signature_rejected(self):
        with self.assertRaises(gate.InvalidEvidence):
            i.check_candidate(self.identity,dict(self.evidence,build=272))
        with self.assertRaises(gate.InvalidEvidence):
            i.ctl.verify(self.failed,KEY+b'!')

    def test_existing_tag_never_rewritten(self):
        self.tagged=True
        self.run_step(i.prepare)
        with self.assertRaisesRegex(gate.InvalidEvidence,'tag no longer absent'):
            self.run_step(i.finalize)
        self.assertEqual(self.events,['get-binary'])

    def test_no_write_if_nexus_mismatch(self):
        self.bad_read=True
        self.run_step(i.prepare)
        with self.assertRaisesRegex(gate.InvalidEvidence,'binary mismatch'):
            self.run_step(i.finalize)
        self.assertEqual(self.events,['get-binary'])

    def test_git_must_use_same_gateway_and_scope(self):
        with patch.dict(os.environ, GIT_EXEC_PATH='/home/jenkins/.jenkins/git-tools',
                        GIT_ASKPASS=str(i.CONTROL/'release-askpass.sh'), RECEIPT_KEY_FILE='/unused'), \
                patch.object(i.subprocess, 'run') as cmd:
            cmd.return_value.returncode=0
            CREATE_TAG(Path('prod/source'))
            env=cmd.call_args.kwargs['env']
            self.assertEqual(env['GIT_EXEC_PATH'],'/home/jenkins/.jenkins/git-tools')
            self.assertFalse(set(env) & {'RECEIPT_KEY_FILE','NEXUS_CRED_PSW'})
            os.environ.pop('GIT_EXEC_PATH')
            with self.assertRaisesRegex(gate.InvalidEvidence,'restricted Git relay'):
                CREATE_TAG(Path('prod/source'))
            self.assertEqual(cmd.call_count,1)

    def test_failed_write_is_single_use(self):
        self.run_step(i.prepare)
        with patch.object(i,'create_tag',side_effect=OSError('git failed')):
            with self.assertRaises(OSError):
                self.run_step(i.finalize)
        self.assertEqual(i.ctl.verify(i.read(Path('finalization.json')), KEY)['status'],'FAILED')
        self.assertEqual(self.state.read(i.MERGE),self.failed)
        with self.assertRaisesRegex(gate.InvalidEvidence,'already claimed'):
            self.run_step(i.finalize)


if __name__ == '__main__':
    unittest.main()
