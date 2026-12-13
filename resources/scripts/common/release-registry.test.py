"""Offline tests. Fake responses only, including a hard ban on sockets."""
import base64
from email.message import Message
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


r = load('release-registry')
adapter = load('release-evidence')
VERSION = '1.1.60'
REPO = r.PRODUCT + '/prod/' + VERSION
REF = 'localhost:9290/' + REPO
SCOPE = 'repository:' + REPO + ':pull'


def digest(raw):
    return 'sha256:' + hashlib.sha256(raw).hexdigest()


def encode(obj):
    return json.dumps(obj).encode()


def descriptor(media, raw):
    return dict(mediaType=media, digest=digest(raw), size=len(raw))


class Response(io.BytesIO):
    def __init__(self, body, media, pin=None):
        super().__init__(body)
        self.status = 200
        self.headers = Message()
        self.headers['Content-Type'] = media
        self.headers['Content-Length'] = str(len(body))
        if pin:
            self.headers['Docker-Content-Digest'] = pin


class Registry(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.root / 'oci'
        self.enterContext(patch('socket.socket', side_effect=AssertionError('socket forbidden')))
        self.enterContext(patch.object(r.http.client, 'HTTPConnection', self.connect))
        self.enterContext(patch.dict(os.environ, {'HTTP_PROXY': 'http://not-the-registry.invalid',
                                                'HTTPS_PROXY': 'http://not-the-registry.invalid'}))
        self.requests = []
        self.fixture()

    def fixture(self, docker=False, plain=False):
        manifest_type = r.DOCKER + 'distribution.manifest.v2+json' if docker else r.OCI + 'manifest.v1+json'
        config_type = r.FORMATS[manifest_type][0]
        layer_type = r.OCI + ('layer.v1.tar' if plain else 'layer.v1.tar+gzip')
        if docker:
            layer_type = r.DOCKER + 'image.rootfs.diff.tar.gzip'
        self.token = Response(b'{"token":"fake.jwt.value"}', 'application/json; charset=UTF-8')
        raw = [b'base' * 100, b'app' * 100]
        self.layers = raw if plain else [gzip.compress(data, mtime=0) for data in raw]
        self.config_type = config_type
        self.labels = {'app.name': r.PRODUCT, 'app.artifact.sha256': '2' * 64, 'app.version': VERSION,
                       'app.build': '265', 'app.tag': '', 'app.ops.paired-backup-verify': '1',
                       'app.ops.service-control-owner': '1', 'app.branch': 'prod',
                       'org.opencontainers.image.revision': '1' * 40, 'maintainer': 'shiba-dev'}
        self.config = dict(os='linux', architecture='arm64', rootfs=dict(type='layers', diff_ids=list(map(digest, raw))),
                           config={'User': 'nonroot:nonroot', 'Labels': self.labels})
        self.manifest = dict(schemaVersion=2, mediaType=manifest_type,
                             layers=[descriptor(layer_type, data) for data in self.layers])
        self.pin()

    def pin(self, raw_manifest=None, raw_config=None):
        raw_config = raw_config or encode(self.config)
        self.manifest['config'] = descriptor(self.config_type, raw_config)
        raw_manifest = raw_manifest or encode(self.manifest)
        pin = digest(raw_manifest)
        self.e = dict(product=r.PRODUCT, schema_version=1, branch='prod', job=r.PRODUCT + '/prod',
                      mode='controlled-compose-v2', event='branch', gate='deployment', trusted=True,
                      building=False, post_complete=True, result='SUCCESS', build=265, version=VERSION,
                      image_ref=REF + ':265', image_digest=pin, immutable_image=REF + '@' + pin,
                      artifact_name=r.PRODUCT + '-prod-' + VERSION, commit='1' * 40,
                      artifact={'path': '.pipeline/candidate-artifact', 'sha256': '2' * 64})
        self.payloads = {'manifests/' + pin: Response(raw_manifest, self.manifest['mediaType'], pin)}
        for raw in [raw_config] + self.layers:
            self.payloads['blobs/' + digest(raw)] = Response(raw, 'application/octet-stream', digest(raw))

    def connect(self, host, port, timeout):
        self.assertEqual((host, port), ('host.docker.internal', 9290))
        self.assertTrue(0 < timeout <= 30)
        return self

    def request(self, method, path, headers):
        self.assertEqual(method, 'GET')
        self.assertEqual(headers['Accept-Encoding'], 'identity')
        self.requests.append(path)
        if path.startswith('/service/token?'):
            self.assertEqual(parse_qs(path.split('?', 1)[1]), {'service': ['harbor-registry'], 'scope': [SCOPE]})
            self.assertEqual(headers['Authorization'], 'Basic ' + base64.b64encode(b'test:fake').decode())
            self.response = self.token
        else:
            self.assertEqual(headers['Authorization'], 'Bearer fake.jwt.value')
            self.assertTrue(path.startswith('/v2/' + REPO + '/'))
            self.response = self.payloads[path.removeprefix('/v2/' + REPO + '/')]

    def getresponse(self):
        return self.response

    def close(self):
        self.response.close()

    def pull(self, **changes):
        return r.materialize(dict(self.e, **changes), r.BASE, 'test', 'fake', self.out)

    def reject(self, **changes):
        with self.assertRaises(ValueError):
            self.pull(**changes)
        self.assertFalse(os.path.lexists(self.out))

    def expect_success(self):
        images = self.pull()
        adapter.candidate_image(self.e, images)
        self.assertEqual(images[0]['Id'], self.manifest['config']['digest'])
        self.assertEqual(images[0]['RootFS']['Layers'], self.config['rootfs']['diff_ids'])
        self.assertEqual(images[0]['Config'], self.config['config'])
        self.assertEqual(images[0]['RepoDigests'], [self.e['immutable_image']])
        self.assertEqual(self.requests[1:], ['/v2/' + REPO + '/' + path for path in self.payloads])
        for path in [self.out, *self.out.rglob('*')]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
        index = json.loads((self.out / 'index.json').read_bytes())
        self.assertEqual(index['manifests'][0]['digest'], self.e['image_digest'])
        with patch.object(r.gzip, 'GzipFile', side_effect=AssertionError('offline re-expansion')), \
             patch.object(r.http.client, 'HTTPConnection', side_effect=AssertionError('network')):
            self.assertEqual(r.verify(self.e, self.out), images)

    def test_oci(self):
        self.expect_success()

    def test_plain_layers_with_chunked_body(self):
        self.fixture(plain=True)
        for response in self.payloads.values():
            del response.headers['Content-Length']
            response.headers['Transfer-Encoding'] = 'chunked'
        self.expect_success()

    def test_harbor_token_with_empty_secondary_field(self):
        self.token = Response(encode(dict(token='fake.jwt.value', access_token='')), 'application/json')
        self.expect_success()

    def test_distribution_v2(self):
        self.fixture(docker=True)
        self.token = Response(encode(dict(access_token='fake.jwt.value', scope=SCOPE)), 'application/json')
        self.e['result'] = 'UNSTABLE'  # gate checks eligibility independently
        self.expect_success()

    def test_wrong_identity_never_authenticates(self):
        for key, value in [('branch', 'develop'), ('version', '../prod'), ('product', 'other'), ('job', 'other'),
                           ('event', 'tag'), ('trusted', 1), ('post_complete', 1), ('building', True),
                           ('result', 'FAILURE'), ('gate', 'promotion'), ('mode', 'legacy'), ('build', True),
                           ('artifact_name', 'other'), ('artifact', dict(self.e['artifact'], path='../app')),
                           ('image_ref', REF + ':latest'), ('image_digest', '../foo'), ('commit', 'HEAD'),
                           ('immutable_image', self.e['immutable_image'].replace('localhost', 'other'))]:
            with self.subTest(key=key):
                self.reject(**{key: value})
        self.assertFalse(self.requests)

    def test_invalid_input_or_output_never_authenticates(self):
        unsafe = self.root / 'other'
        unsafe.mkdir()
        (self.root / 'link').symlink_to(unsafe)
        for base, user, out in [(r.BASE + '/', 'test', self.out), (r.BASE, 'user:other', self.out),
                                (r.BASE, 'test', unsafe), (r.BASE, 'test', Path('relative')),
                                (r.BASE, 'test', self.root / 'link' / 'oci'), (r.BASE, 'test', unsafe / '..' / 'oci')]:
            with self.assertRaises(ValueError):
                r.materialize(self.e, base, user, 'fake', out)
        self.assertFalse(self.requests)
        self.assertFalse(list(unsafe.iterdir()))

    def test_redirect_or_auth_error_stops_before_next_request(self):
        for index in (0, 1, 4):
            for code in (200, 302, 307, 401, 403, 404):
                self.fixture()
                self.requests.clear()
                response = [self.token, *self.payloads.values()][index]
                response.status = code
                response.headers['Location'] = 'http://different.invalid/redirect'
                self.reject()
                self.assertEqual(len(self.requests), index + 1)

    def test_token_never_reused_for_wrong_scope_or_ambiguous_response(self):
        for bad in (dict(token='x', scope=SCOPE + ',push'), dict(token='x', access_token='y'), dict(token='x\ny')):
            self.token = Response(encode(bad), 'application/json')
            self.reject()
        self.assertEqual(len(self.requests), 3)

    def test_bad_headers_or_missing_digest(self):
        for key, value in [('Docker-Content-Digest', None), ('Docker-Content-Digest', 'sha256:' + '4' * 64),
                           ('Content-Length', '400000000'), ('Content-Length', '4'),
                           ('Content-Encoding', 'gzip'), ('Transfer-Encoding', 'chunked'),
                           ('Content-Type', 'text/html'), ('Content-Type', r.DOCKER + 'distribution.manifest.v2+json')]:
            self.fixture()
            response = next(iter(self.payloads.values()))
            del response.headers[key]
            if value:
                response.headers[key] = value
            self.reject()
        self.fixture()
        self.token.headers['Content-Length'] = '7'
        self.reject()

    def test_corrupt_or_short_blob(self):
        for index in range(4):
            for truncate in (False, True):
                self.fixture()
                response = list(self.payloads.values())[index]
                if truncate:
                    response.truncate(2)
                else:
                    response.write(b'!')
                    response.seek(0)
                self.reject()

    def test_untrusted_descriptor_and_external_source(self):
        for change in (dict(urls=['https://other.invalid']), dict(data='inline'), dict(size=True),
                       dict(size=r.LAYER + 1), dict(size=1), dict(digest='../../danger'),
                       dict(mediaType='unknown'), dict(mediaType=['tar'])):
            self.fixture()
            self.manifest['layers'][0].update(change)
            self.pin()
            self.reject()
        self.fixture()
        self.manifest['layers'].append(self.manifest['layers'][0])
        self.config['rootfs']['diff_ids'].append(self.config['rootfs']['diff_ids'][0])
        self.pin()
        self.reject()

    def test_platform_config_and_labels(self):
        for key, value in [('os', 'darwin'), ('variant', 'v7'), ('architecture', 'amd64'),
                           ('rootfs', dict(type='layers', diff_ids=[]))]:
            self.fixture()
            self.config[key] = value
            self.pin()
            self.reject()
        for key in self.labels:
            if key != 'maintainer':
                self.fixture()
                self.labels[key] = 'wrong'
                self.pin()
                self.reject()
        self.fixture()
        self.config['config']['User'] = 'root'
        self.pin()
        self.reject()

    def test_json_and_media(self):
        for data in (b'{}', b'{"a": 3, "a": 1}', b'{"a":NaN}', b'[]', b'bad', b'\xff'):
            self.fixture()
            self.pin(raw_manifest=data)
            self.reject()
            self.fixture()
            self.pin(raw_config=data)
            self.reject()
        self.fixture()
        self.manifest['mediaType'] = r.OCI + 'index.v1+json'
        self.pin()
        self.reject()

    def test_inflation_validation(self):
        for plain in (False, True):
            self.fixture(plain=plain)
            self.config['rootfs']['diff_ids'][0] = digest(b'other')
            self.pin()
            self.reject()
        self.fixture()
        with patch.object(r, 'TOTAL', 450):
            self.reject()
        self.fixture()
        self.layers[1] = b'invalid gzip'
        self.manifest['layers'][1] = descriptor(self.manifest['layers'][1]['mediaType'], self.layers[1])
        self.pin()
        self.reject()

    def test_rollback_rejects_new_evidence(self):
        images = self.pull()
        with self.assertRaises(ValueError):
            r.verify(dict(self.e, commit='5' * 40), self.out)
        with self.assertRaises(ValueError):
            self.pull()
        self.assertEqual(r.verify(self.e, self.out), images)

    def test_verify_rejects_unexpected_files_modes_links_and_damage(self):
        images = self.pull()
        paths = list(self.out.rglob('*'))
        for p in [self.out, *paths]:
            mode = stat.S_IMODE(p.stat().st_mode)
            p.chmod(mode | 0o004)
            with self.assertRaises(ValueError):
                r.verify(self.e, self.out)
            p.chmod(mode)
            if p.is_dir():
                other = p / 'extra'
                other.touch()
                with self.assertRaises(ValueError):
                    r.verify(self.e, self.out)
                other.unlink()
                continue
            saved = p.read_bytes()
            for corrupted in (b'!' + saved[1:], saved + b'!', saved[:-1]):
                p.write_bytes(corrupted)
                with self.assertRaises(ValueError):
                    r.verify(self.e, self.out)
            p.write_bytes(saved)
            sibling = self.root / 'saved'
            sibling.hardlink_to(p)
            with self.assertRaises(ValueError):
                r.verify(self.e, self.out)
            p.unlink()
            p.symlink_to(sibling)
            with self.assertRaises((ValueError, OSError)):
                r.verify(self.e, self.out)
            p.unlink()
            sibling.rename(p)
        self.assertEqual(r.verify(self.e, self.out), images)


if __name__ == '__main__':
    unittest.main()
