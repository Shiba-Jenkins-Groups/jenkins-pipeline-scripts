#!/usr/bin/env python3
"""Exercise the App archive contract against an isolated HTTP artifact store."""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
from pathlib import Path
import tarfile
import threading
import unittest
import urllib.error


spec = importlib.util.spec_from_file_location('release_archive', Path(__file__).with_name('release-nexus-evidence.py'))
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)
control, gate = archive.control, archive.gate

PRODUCT = gate.PRODUCT
VERSION = '1.1.60'
COMMIT = '1' * 40
KEY = b'fixture verification key (not production)'
AUTH = 'Basic ' + base64.b64encode(b'fixture:fixture').decode()
BINARY = b'fixture app executable\n'
BASENAME = f'{PRODUCT}-prod-{VERSION}'
DIRECTORY = f'/repository/raw-artifacts/{PRODUCT}/prod/{VERSION}-265-{COMMIT[:7]}'
DECISION = {'decision': 'PASS', 'finding_count': 0, 'not_applicable': []}


class Repository(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        fixture = self.server.fixture
        fixture.calls.append(('GET', self.path))
        if self.headers.get('Authorization') != AUTH:
            self.send_error(401)
        elif self.path == fixture.redirect_path:
            self.send_response(302)
            self.send_header('Location', '/wrong-origin-path')
            self.end_headers()
        elif self.path not in fixture.objects:
            self.send_error(404)
        else:
            body = fixture.objects[self.path]
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_PUT(self):
        fixture = self.server.fixture
        fixture.calls.append(('PUT', self.path))
        body = self.rfile.read(int(self.headers['Content-Length']))
        if self.headers.get('Authorization') != AUTH:
            self.send_error(401)
        elif self.headers.get('If-None-Match') != '*':
            self.send_error(428)
        elif self.path in fixture.objects:
            self.send_error(400)
        elif fixture.concurrent:
            fixture.objects[self.path] = body
            self.send_error(400)
        else:
            fixture.objects[self.path] = b'incorrect server read-back' if fixture.corrupt_put else body
            self.send_response(201)
            self.end_headers()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), Repository)
        server.fixture = self
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.base = f'http://127.0.0.1:{server.server_port}'
        self.binary_path = f'{DIRECTORY}/{BASENAME}'
        self.objects = {self.binary_path: BINARY}
        self.calls = []
        self.redirect_path = None
        self.concurrent = False
        self.corrupt_put = False
        self.nexus = archive.NexusArchive(self.base, 'fixture', 'fixture')
        self.promotion = {
            'schema_version': 1, 'kind': 'promotion', 'product': PRODUCT, 'source_commit': '2' * 40,
            'previous_prod_commit': '3' * 40, 'develop_job': f'{PRODUCT}/develop', 'develop_build': 445,
            'develop_image_digest': None, 'decision': DECISION, 'library_revision': '4' * 40,
            'policy_sha256': '5' * 64, 'evidence_sha256': '6' * 64, 'created_at': '2026-12-12T01:00:00Z',
            'status': 'MERGED', 'merge_commit': COMMIT, 'version': VERSION,
        }
        self.finalization = {
            'schema_version': 1, 'kind': 'finalization', 'product': PRODUCT, 'status': 'SUCCESS', 'commit': COMMIT,
            'digest': 'sha256:' + 'a' * 64, 'version': VERSION, 'evidence_sha256': '7' * 64,
            'artifact_sha256': archive.sha256(BINARY), 'decision': DECISION, 'started_at': '2026-12-12T01:01:00Z',
            'finished_at': '2026-12-12T01:05:00Z', 'manifest': {
                'RELEASE_TAG': f'v{VERSION}', 'GIT_COMMIT': COMMIT, 'IMAGE_REF': f'localhost:9290/{PRODUCT}/prod/{VERSION}:265',
                'IMAGE_DIGEST': 'sha256:' + 'a' * 64, 'NEXUS_ARTIFACT_URL': self.base + self.binary_path,
            },
        }

    def originals(self):
        return tuple(gate.canonical(control.sign(value, KEY)) for value in (self.promotion, self.finalization))

    def bundle(self):
        return archive.delivery_archive(BASENAME, archive.sha256(BINARY), *self.originals())

    def asset(self):
        return f'{DIRECTORY}/delivery-evidence-{archive.sha256(self.bundle())}.tar'

    def publish(self):
        return archive.archive_release(*self.originals(), KEY, self.nexus)

    def test_first_publish_preserves_exact_signed_receipts_and_sha256_manifest(self):
        result = self.publish()
        asset = self.asset()
        self.assertEqual(result['disposition'], 'published')
        self.assertEqual(result['archive_url'], self.base + asset)
        self.assertEqual(result['archive_sha256'], archive.sha256(self.objects[asset]))
        self.assertEqual(self.calls, [('GET', self.binary_path), ('GET', asset), ('PUT', asset), ('GET', asset)])
        with tarfile.open(fileobj=io.BytesIO(self.objects[asset])) as packed:
            self.assertEqual(packed.getnames(), ['SHA256SUMS', 'promotion.json', 'finalization.json'])
            self.assertTrue(all(m.isfile() and m.mtime == 0 for m in packed.getmembers()))
            promotion, finalization = self.originals()
            self.assertEqual(packed.extractfile('promotion.json').read(), promotion)
            self.assertEqual(packed.extractfile('finalization.json').read(), finalization)
            file_bytes = [(BASENAME, BINARY), ('promotion.json', promotion), ('finalization.json', finalization)]
            self.assertEqual(packed.extractfile('SHA256SUMS').read().decode(),
                             ''.join(f'{archive.sha256(raw)}  {name}\n' for name, raw in file_bytes))

    def test_idempotent_recheck_performs_no_put(self):
        self.objects[self.asset()] = self.bundle()
        self.assertEqual(self.publish()['disposition'], 'already-present')
        self.assertEqual(self.calls, [('GET', self.binary_path), ('GET', self.asset())])

    def test_different_existing_bytes_are_never_overwritten(self):
        self.objects[self.asset()] = b'improper bytes'
        with self.assertRaisesRegex(gate.InvalidEvidence, 'retained without overwrite'):
            self.publish()
        self.assertEqual(self.objects[self.asset()], b'improper bytes')
        self.assertEqual(self.calls, [('GET', self.binary_path), ('GET', self.asset())])

    def test_racing_publisher_is_accepted_after_exact_readback(self):
        self.concurrent = True
        self.assertEqual(self.publish()['disposition'], 'already-present')
        self.assertEqual(self.calls.count(('PUT', self.asset())), 1)

    def test_wrong_readback_is_a_failed_archive(self):
        self.corrupt_put = True
        with self.assertRaisesRegex(gate.InvalidEvidence, 'retained without overwrite'):
            self.publish()
        self.assertEqual(self.calls.count(('PUT', self.asset())), 1)

    def test_binary_checksum_mismatch_denies_before_archive_io(self):
        self.objects[self.binary_path] = b'improper binary'
        with self.assertRaisesRegex(gate.InvalidEvidence, 'App binary checksum mismatch'):
            self.publish()
        self.assertEqual(self.calls, [('GET', self.binary_path)])

    def test_wrong_nexus_origin_denies_before_io(self):
        self.finalization['manifest']['NEXUS_ARTIFACT_URL'] = 'http://127.0.0.1:1' + self.binary_path
        with self.assertRaisesRegex(gate.InvalidEvidence, 'Nexus binary path'):
            self.publish()
        self.assertEqual(self.calls, [])

    def test_receipts_for_different_release_deny_before_io(self):
        self.promotion['merge_commit'] = '7' * 40
        with self.assertRaisesRegex(gate.InvalidEvidence, 'one finalized release'):
            self.publish()
        self.assertEqual(self.calls, [])

    def test_invalid_signature_denies_before_io(self):
        with self.assertRaisesRegex(gate.InvalidEvidence, 'invalid receipt signature'):
            archive.archive_release(*self.originals(), b'wrong key ' * 4, self.nexus)
        self.assertEqual(self.calls, [])

    def test_redirect_aborts_without_forwarding_credentials(self):
        self.redirect_path = self.asset()
        with self.assertRaises(urllib.error.HTTPError) as failure:
            self.publish()
        self.assertEqual(failure.exception.code, 302)
        self.assertEqual(self.calls, [('GET', self.binary_path), ('GET', self.asset())])


if __name__ == '__main__':
    unittest.main()
