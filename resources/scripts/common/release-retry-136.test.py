"""Offline tests with independent fixture signatures. No credential or engine access."""
import datetime as dt
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

spec = importlib.util.spec_from_file_location('retry', Path(__file__).with_name('release-retry-136.py'))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
p, ctl = r.p, r.ctl
owner = p.module('release-deploy')
key = b'only a synthetic key for the isolated 136 fixture'
now = dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc)


class ExactRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.state = ctl.State(Path(self.tmp).resolve())
        self.author = dict(schema_version=2, kind='deployment', product=p.gate.PRODUCT,
                           commit=p.MERGE, version=p.VERSION, digest=p.IMAGE, deployment_script_revision=p.MERGE,
                           image=f'localhost:9290/{p.gate.PRODUCT}/prod/{p.VERSION}@{p.IMAGE}',
                           prod_job=p.gate.PRODUCT+'/prod', prod_build=271, decision=p.CLEAN,
                           evidence_sha256=p.PIN['prod/evidence/evidence.json'])
        self.author.update(
            promotion=ctl.sign(dict(kind='promotion', status='MERGED', product=p.gate.PRODUCT, merge_commit=p.MERGE,
                version=p.VERSION, develop_job=p.gate.PRODUCT+'/develop', source_commit=p.SOURCE),key),
            finalization=ctl.sign(dict(kind='finalization', status='SUCCESS', product=p.gate.PRODUCT, commit=p.MERGE,
                digest=p.IMAGE, version=p.VERSION, evidence_sha256=p.PIN['prod/evidence/evidence.json']),key))
        self.failed = ctl.sign(dict(schema_version=1, kind='runtime-deployment', status='FAILED', product=p.gate.PRODUCT,
                       commit=p.MERGE, version=p.VERSION, digest=p.IMAGE, previous_container_id='6'*64,
                       previous_image_id='sha256:'+'7'*64, request_sha256=r.PINS['deployment-request.json'],
                       new_backup_and_migration_files=[], automatic_rollback=False), key)
        self.enterContext(patch.dict(r.PINS,{'owner/runtime-receipt.json':r.digest(self.failed)}))
        self.enterContext(patch.dict(p.PIN,{k+'.json':r.digest(self.author[k]) for k in ('promotion','finalization')}))
        issued = now.isoformat()
        attempt = str(uuid.uuid4())
        expiry = (now + dt.timedelta(minutes=15)).isoformat()
        self.proof = dict(r.fixed(), attempt_id=attempt, verified_at=issued, expires_at=expiry,
                started_at=issued, batch_deadline=expiry, batch_sha256='5'*64, fresh_evidence_sha256='4'*64,
                scan_times={k:issued for k in p.CHECKS}, library='3'*40)
        self.author.update(created_at=issued,expires_at=expiry,library_revision='3'*40,
                           recovery=r.recovery(self.failed, attempt), retry_136=ctl.sign(self.proof,key))

    def test_original_subject_only(self):
        signed = ctl.sign(self.author,key)
        r.validate_owner(signed,key,now)
        self.assertEqual(owner.failed_recovery_identity(self.author,key),self.failed['payload'])
        with self.assertRaisesRegex(ValueError,'wrong #136 retry subject'):
            owner.request_identity(signed,key,now)  # real pins reject synthetic history

    def test_mismatched_signed_fields(self):
        for k, value in dict(prior_owner=135,owner=138,prior_coordinator=310,coordinator=313,prod=272,
                        source_build=457,source='0'*40, image_id=p.IMAGE, binary_sha256='0'*64,
                        failed_receipt_sha256='2'*64,nexus_receipt_sha256='3'*64,decision={},
                        archive_sha256='0'*64, scan_times={}, attempt_id=str(uuid.uuid4())).items():
            altered = dict(self.author,retry_136=ctl.sign(dict(self.proof,**{k:value}),key))
            with self.subTest(k=k), self.assertRaises(ValueError):
                r.validate_owner(ctl.sign(altered,key),key,now)

    def test_no_replay_or_substitution(self):
        for changed in (dict(mode='other'),dict(preclaim_135={}),dict(digest='sha256:'+'1'*64),
                        dict(recovery=dict(self.author['recovery'],owner_build=135)),
                        dict(recovery=dict(self.author['recovery'],failed_receipt=ctl.sign({},key)))):
            with self.assertRaises(ValueError):
                r.validate_owner(ctl.sign(dict(self.author,**changed),key),key,now)
        with self.assertRaises(ValueError):
            r.validate_owner(ctl.sign(self.author,key),key,now+dt.timedelta(minutes=15))
        with self.assertRaises(ValueError):
            r.validate_owner(ctl.sign(self.author,key),b'another-key',now)
        p.save(self.state.root/r.CLAIM,self.failed)
        with self.assertRaisesRegex(ValueError,'already claimed'):
            r.prior(key,self.state,{},now)

    def test_immutable_image(self):
        metadata=dict(Id=r.IMAGE_ID,RepoDigests=[self.author['image']],Config=dict(Labels={
            'org.opencontainers.image.revision':p.MERGE,'app.version':p.VERSION,'app.branch':'prod','app.name':p.gate.PRODUCT}))
        with patch.object(owner,'docker_json',return_value=[metadata]):
            self.assertEqual(owner.image_identity(self.author),r.IMAGE_ID)
            metadata['Id']='sha256:'+'0'*64
            with self.assertRaisesRegex(ValueError,'published OCI'):
                owner.image_identity(self.author)


if __name__ == '__main__':
    unittest.main()
