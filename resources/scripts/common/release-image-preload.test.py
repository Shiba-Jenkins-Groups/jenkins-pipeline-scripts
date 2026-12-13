#!/usr/bin/env python3
"""Offline only. All Docker, network and host inspection boundaries are replaced."""
import base64
import contextlib
import datetime as dt
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


spec = importlib.util.spec_from_file_location("preload", Path(__file__).with_name("release-image-preload.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
owner, control = p.owner, p.control


class TestPreload(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(contextlib.ExitStack())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        (self.root / 'data/locks').mkdir(parents=True)
        (self.root / 'data/locks/prod.lock').touch(mode=0o600)
        (self.root / 'state').mkdir()
        (self.root / 'state/promotion.lock').touch(mode=0o600)
        self.state = control.State(self.root / 'state')
        self.key = b'offline-only-owner-preload-fixture-000'
        self.out = self.root / 'receipt.json'
        self.now = dt.datetime.now(dt.timezone.utc)
        self.revision = '3' * 40
        product = owner.gate.PRODUCT

        def image(commit, version, digest):
            return dict(product=product, commit=commit, version=version, digest=digest,
                        image=f'localhost:9290/{product}/prod/{version}@{digest}')

        previous = image('1' * 40, '1.0.1', 'sha256:' + '1' * 64)
        new = image('2' * 40, '1.0.2', 'sha256:' + '2' * 64)
        self.data = dict(new, kind='deployment', schema_version=2, prod_job=product + '/prod', prod_build=8,
                         created_at=self.now.isoformat(), expires_at=(self.now + dt.timedelta(minutes=10)).isoformat(),
                         deployment_script_revision=new['commit'], library_revision=self.revision,
                         evidence_sha256='5' * 64, decision={'decision': 'PASS'})
        self.data['promotion'] = control.sign(dict(kind='promotion', status='MERGED', product=product,
            source_commit='6' * 40, develop_job=product + '/develop', merge_commit=new['commit'], version=new['version']), self.key)
        self.data['finalization'] = control.sign(dict(new, kind='finalization', status='SUCCESS',
            evidence_sha256=self.data['evidence_sha256']), self.key)
        self.old = dict(Id='7' * 64, Image='sha256:' + '7' * 64,
                        State={'Health': {'Status': 'healthy'}, 'Running': True})
        self.candidate = 'sha256:' + '8' * 64
        self.prior = dict(previous, kind='runtime-deployment', status='SUCCESS', target_engine_id='engine',
            observed=dict(previous, container_id=self.old['Id'], image_id=self.old['Image'],
                          compose_project=owner.PROJECT, heartbeat=200))
        self.state.write(previous['commit'], control.sign(self.prior, self.key))
        (self.root / '.env.prod').write_text('APP_IMAGE=' + previous['image'] + '\n')
        def metadata(row, image_id):
            return dict(Id=image_id, RepoDigests=[row['image']], Config={'Labels': {
                'org.opencontainers.image.revision': row['commit'], 'app.version': row['version'],
                'app.branch': 'prod', 'app.name': product}})
        self.images = {new['image']: metadata(new, self.candidate), previous['image']: metadata(previous, self.old['Image'])}
        self.images[self.old['Image']] = self.images[previous['image']]
        stack.enter_context(patch.object(owner.sys, 'platform', 'darwin'))
        stack.enter_context(patch.object(owner, 'run', return_value='engine'))
        stack.enter_context(patch.object(owner, 'containers', return_value=[self.old]))
        stack.enter_context(patch.object(owner, 'target_container', return_value=self.old))
        stack.enter_context(patch.object(owner, 'docker_json', side_effect=lambda *a: [self.images[a[-1]]]))
        stack.enter_context(patch.object(p, 'LocalEngine'))
        self.call = stack.enter_context(patch.object(p, 'engine_request', side_effect=self.api))
        self.cached, self.error, self.engine = False, False, 'engine'

    def api(self, engine, method, path, status, headers=None):
        if path == '/version':
            return 200, b'{"ApiVersion":"1.50"}'
        if path.endswith('/info'):
            return 200, json.dumps({'ID': self.engine}).encode()
        if method == 'GET':
            self.assertEqual(path, '/v1.50/images/' + self.data['image'] + '/json')
            return (200 if self.cached else 404), b'{}'
        self.assertEqual((method, urlsplit(path).path), ('POST', '/v1.50/images/create'))
        self.assertEqual(parse_qs(urlsplit(path).query),
                         {'fromImage': [self.data['image'].split('@')[0]], 'tag': [self.data['digest']]})
        auth = json.loads(base64.urlsafe_b64decode(headers['X-Registry-Auth']))
        self.assertEqual(auth, dict(username='fixture-reader', password='fixture-only', serveraddress='localhost:9290'))
        return 200, b'{"errorDetail":{"message":"failed"}}' if self.error else b'{"status":"ok"}'

    def invoke(self, signed=None, engine='engine'):
        p.preload(signed or control.sign(self.data, self.key), self.key, self.root, self.state, engine,
                  self.revision, self.out, 'fixture-reader', 'fixture-only')
        self.assertNotIn(b'fixture-only', self.out.read_bytes())
        return json.loads(self.out.read_bytes())

    def verify(self, receipt):
        owner.verify_preload(receipt, control.sign(self.data, self.key), self.key, self.candidate, self.old,
                             self.root, self.state, 'engine')

    def mutations(self):
        return [c for c in self.call.call_args_list if c.args[1] == 'POST']

    def test_pull_and_signed_receipt(self):
        receipt = self.invoke()
        self.assertEqual(len(self.mutations()), 1)
        self.assertEqual(receipt['payload']['previous']['image_id'], self.old['Image'])
        self.assertEqual(receipt['payload']['action'], 'pulled')
        self.verify(receipt)
        self.assertFalse(self.state.exists(self.data['commit']))
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.invoke()
        self.assertEqual(len(self.mutations()), 1)

    def test_exact_hit_reuses_without_pull(self):
        self.cached = True
        receipt = self.invoke()
        self.assertEqual(receipt['payload']['action'], 'reused')
        self.assertFalse(self.mutations())
        self.verify(receipt)

    def test_invalid_signature_wrong_repository_build_and_expiry_never_contact_engine(self):
        for item in (control.sign(self.data, b'0' * 32),
                     control.sign(dict(self.data, image='localhost:9290/other:latest'), self.key),
                     control.sign(dict(self.data, library_revision='1' * 40), self.key),
                     control.sign(dict(self.data, deployment_script_revision='1' * 40), self.key),
                     control.sign(dict(self.data, expires_at=self.now.isoformat()), self.key)):
            with self.assertRaises(ValueError):
                self.invoke(item)
        self.call.assert_not_called()

    def test_wrong_engine_or_changed_context_denied(self):
        with self.assertRaises(ValueError):
            self.invoke(engine='other')
        self.engine = 'other'
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertFalse(self.mutations())

    def test_interrupted_stream_with_http_success_rejected(self):
        self.error = True
        with self.assertRaisesRegex(ValueError, 'preload failed'):
            self.invoke()
        self.assertFalse(self.out.exists())

    def test_tampered_prior_receipt_or_claim_stops_before_pull(self):
        self.state.write(self.prior['commit'], control.sign(self.prior, b'x' * 32))
        with self.assertRaises(ValueError):
            self.invoke()
        self.state.write(self.data['commit'], {})
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.invoke()
        self.call.assert_not_called()

    def test_wrong_candidate_metadata_or_digest_never_admitted(self):
        image = self.images[self.data['image']]
        image['Config']['Labels']['app.version'] = '1.2.3'
        with self.assertRaisesRegex(ValueError, 'metadata'):
            self.invoke()
        image['RepoDigests'] = []
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.invoke()
        self.assertFalse(self.out.exists())

    def test_receipt_bound_to_prior_image_candidate_engine_and_signed_handoff(self):
        proof = self.invoke()
        for field in ('target_engine_id', 'library_revision', 'request_sha256', 'image_id', 'image', 'previous'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify(control.sign(dict(proof['payload'], **{field: 'different'}), self.key))
        proof['signature'] = 'f' * 64
        with self.assertRaises(ValueError):
            self.verify(proof)
        self.images[self.old['Image']]['RepoDigests'] = []
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.verify(control.sign(proof['payload'], self.key))
        self.assertEqual(len(self.mutations()), 1)


if __name__ == '__main__':
    unittest.main()
