"""Offline regression tests. No service access, production signatures or durable state."""
import datetime as dt
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('preclaim', Path(__file__).with_name('release-preclaim-135.py'))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
o = p.module('release-deploy')
KEY = b'only a synthetic test fixture for one preclaim'
NOW = dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc)


class OneOwner(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = p.ctl.State(Path(state.name).resolve())
        self.pr = p.ctl.sign(dict(kind='promotion', status='MERGED', product=p.gate.PRODUCT, merge_commit=p.MERGE,
            version=p.VERSION, develop_job=p.gate.PRODUCT+'/develop', source_commit=p.SOURCE), KEY)
        self.fi = p.ctl.sign(dict(kind='finalization', status='SUCCESS', product=p.gate.PRODUCT, commit=p.MERGE,
            digest=p.IMAGE, version=p.VERSION, evidence_sha256=p.PIN['prod/evidence/evidence.json']), KEY)
        self.pins = dict(p.PIN, **{k:p.sha(p.gate.canonical(v)) for k,v in
            [('promotion.json',self.pr), ('finalization.json',self.fi)]})
        self.request = dict(schema_version=2, kind='deployment', product=p.gate.PRODUCT, promotion=self.pr,
            finalization=self.fi, prod_job=p.gate.PRODUCT+'/prod', prod_build=271, commit=p.MERGE, version=p.VERSION,
            image=f'localhost:9290/{p.gate.PRODUCT}/prod/{p.VERSION}@{p.IMAGE}', digest=p.IMAGE,
            deployment_script_revision=p.MERGE, evidence_sha256=p.PIN['prod/evidence/evidence.json'])
        self.folder = self.state.root
        self.policy = dict(library_revision='e'*40, max_evidence_age_seconds=3600)
        self.batch = dict(batch_sha256='5'*64, observed_at=NOW.isoformat(), mode='isolated',status='PASS')
        self.start = NOW + dt.timedelta(seconds=1)
        self.plan = p.ctl.sign(dict(build=311, library='e'*40, request=p.PIN['deployment-request.json'],
            batch='5'*64, started_at=self.start.isoformat(), batch_deadline=(NOW+dt.timedelta(minutes=15)).isoformat()),KEY)
        self.stamps = {n:(NOW+dt.timedelta(minutes=1)).isoformat() for n in p.CHECKS}
        self.done = NOW + dt.timedelta(minutes=2)
        self.clock = self.enterContext(patch.object(p.dt,'datetime',wraps=dt.datetime))
        self.clock.now.return_value = self.done
        self.enterContext(patch.object(p,'PIN',self.pins))
        self.enterContext(patch.object(p,'verify_original',return_value=(self.request,{'completed_at':NOW.isoformat()},{})))
        self.enterContext(patch.object(p,'check_current',return_value='sha256:'+'9'*64))
        self.enterContext(patch.object(p,'fresh_scans',return_value=(self.stamps,'2'*64)))
        self.enterContext(patch.object(p,'read',side_effect=[self.plan,self.batch]))
        self.enterContext(patch.object(p,'pin',return_value={}))
        self.enterContext(patch.object(p,'save',side_effect=lambda path,v:self.observed.update({path.name:v})))
        self.observed = {}
        p.handoff(KEY, self.state, self.policy)
        self.signed = self.observed['deployment-request.json']
        self.review = self.observed['owner-135-revalidation.json']
        self.assertEqual(self.observed[p.CLAIM],self.review)

    def test_owner_requires_signed_preload(self):
        # The module loaded during inspect must reject our non-production signing fixtures by default.
        with self.assertRaisesRegex(ValueError, 'unrelated owner request'):
            o.request_identity(self.signed,KEY,self.done)
        p.validate_owner(self.signed,KEY,self.done)
        self.assertEqual(self.signed['payload']['finalization'],self.fi)
        self.assertEqual(self.signed['payload']['promotion'],self.pr)

    def test_expiration_provenance_and_scans(self):
        with self.assertRaises(p.gate.InvalidEvidence):
            p.validate_owner(self.signed,KEY,NOW+dt.timedelta(minutes=15))
        for k,v in {'source_build':457,'owner':135,'batch_sha256':'0','commit':'2'*40,
                    'image_digest':'sha256:'+'8'*64,'prod':272,'library':'6'*40,'coordinator':310,
                    'scan_times':{},'scan_times_old': {s:NOW.isoformat() for s in p.CHECKS}}.items():
            changed = dict(self.review['payload'])
            changed[k.removesuffix('_old')] = v
            outer = p.ctl.sign(dict(self.signed['payload'],preclaim_135=p.ctl.sign(changed,KEY)),KEY)
            with self.subTest(k=k), self.assertRaises(p.gate.InvalidEvidence):
                p.validate_owner(outer,KEY,self.done)

    def test_reject_modified_inner_signature(self):
        wrong = dict(self.review,signature='0'*64)
        outer = p.ctl.sign(dict(self.signed['payload'],preclaim_135=wrong),KEY)
        with self.assertRaises(p.gate.InvalidEvidence):
            p.validate_owner(outer,KEY,self.done)

    def test_write_once(self):
        path=self.folder/p.CLAIM
        self.real_save(path,self.review)
        with self.assertRaises(FileExistsError):
            self.real_save(path,self.review)

    real_save=staticmethod(p.save)


if __name__ == '__main__':
    unittest.main()
