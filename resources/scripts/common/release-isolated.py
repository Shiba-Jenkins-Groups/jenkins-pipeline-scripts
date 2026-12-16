"""Trusted App coordinator. No daemon, source scripts, signing keys or mutable image tags."""
import argparse
import contextlib
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import threading

MOUNT = Path('/run/shiba-release-scanner')
NODE = 'shiba-app-release-coordinator'
JOB = 'shiba-release-automation/shiba-go-ditch-api-project-auto-release'
HARBOR = 'http://host.docker.internal:9290'


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def workspace():
    require(os.environ.get('NODE_NAME') == NODE and os.environ.get('JOB_NAME') == JOB
            and os.environ.get('SHIBA_APP_TRANSPORT') == 'registry-v1', 'untrusted release context')
    require(not any(k in os.environ for k in ('DOCKER_HOST', 'DOCKER_CONTEXT','BUILDKIT_HOST',
                                               'CONTAINER_HOST', 'DOCKER_CERT_PATH'))
            and not any(os.path.lexists(p) for p in ('/var/run/docker.sock', '/run/docker.sock',
                '/run/containerd/containerd.sock', '/run/buildkit/buildkitd.sock',
                '/var/run/podman/podman.sock')), 'unexpected daemon access')
    root = Path.cwd()
    n = os.environ['BUILD_NUMBER']
    require(n.isascii() and n.isdecimal() and str(int(n)) == n and int(n) > 0 and
            root == Path(os.environ['WORKSPACE']) / ('auto-release-' + n)
            and Path(__file__).resolve().parent == root / 'control', 'wrong coordinator workspace')
    return root


def prepare(path):
    root = workspace()
    require(path in ('prod/identity.json', 'recovery/prod/evidence/evidence.json'),
            'unexpected identity path')
    require(not any(k in os.environ for k in ('RECEIPT_KEY_FILE', 'APPROVAL_KEY_FILE',
                    'RELEASE_GIT_PASSWORD', 'NEXUS_CRED_PSW', 'HARBOR_PASS')), 'mixed credential scope')
    source = root / path
    require(source.resolve() == source and source.is_file() and source.stat().st_size <= 4 << 20,
            'unsafe coordinator identity')
    evidence = json.loads(source.read_bytes())
    load('release-registry').materialize(evidence, HARBOR, os.environ['REGISTRY_USER'],
                                         os.environ['REGISTRY_PASSWORD'], root / 'candidate-oci')


def verified(evidence):
    return load('release-registry').verify(evidence, workspace() / 'candidate-oci')


@contextlib.contextmanager
def readonly_registry(directory, digest):
    """Expose only one verified manifest and its referenced blobs on temporary loopback.
    Trivy reports the actual digest from a registry scan. No native JSON is rewritten.
    """
    def blob(key):
        return directory / 'blobs' / 'sha256' / key.removeprefix('sha256:')

    manifest = blob(digest)
    desc = json.loads(manifest.read_bytes())
    objects = {'/v2/': (None, 'application/json', None),
               '/v2/candidate/manifests/' + digest: (manifest, desc['mediaType'], digest)}
    for item in [desc['config'], *desc['layers']]:
        key = item['digest']
        objects['/v2/candidate/blobs/' + key] = (blob(key), item['mediaType'], key)

    class ReadOnly(http.server.BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path not in objects:
                self.send_error(404)
                return
            target, mime, key = objects[self.path]
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Docker-Distribution-Api-Version', 'registry/2.0')
            if key:
                self.send_header('Docker-Content-Digest', key)
            self.send_header('Content-Length', str(target.stat().st_size if target else 2))
            self.end_headers()
            if self.command != 'HEAD':
                if target:
                    with target.open('rb') as src:
                        shutil.copyfileobj(src, self.wfile)
                else:
                    self.wfile.write(b'{}')

        do_HEAD = do_GET

    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), ReadOnly) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield f'127.0.0.1:{server.server_port}/candidate@{digest}'
        finally:
            server.shutdown()
            thread.join()


def check_trivy(raw, ref, image, manifest):
    body = json.loads(raw)
    meta = body['Metadata']
    require(body['SchemaVersion'] == 2 and body['ArtifactType'] == 'container_image'
            and body['ArtifactName'] == ref and meta['RepoDigests'] == [ref]
            and meta['ImageID'] == image['Id'] and meta['DiffIDs'] == image['RootFS']['Layers']
            and [v['Digest'] for v in meta['Layers']] == [v['digest'] for v in manifest['layers']]
            and [v['DiffID'] for v in meta['Layers']] == meta['DiffIDs']
            and meta['ImageConfig']['config']['Labels'] == image['Config']['Labels']
            and any(v.get('Type') == 'gobinary' and v['Target'].lstrip('/') == 'app/app'
                    and v.get('Packages') for v in body['Results']), 'wrong Trivy target or incomplete inventory')


def scan_image(evidence, root, run, env, batch, severities):
    cache = MOUNT / 'scanner'
    # No inherited proxies, docker config, external scanner updates, or credential fallback.
    image, = verified(evidence)
    oci = workspace() / 'candidate-oci'
    digest = evidence['image_digest']
    manifest = json.loads((oci/'blobs'/'sha256'/digest[7:]).read_bytes())
    with tempfile.TemporaryDirectory() as home, readonly_registry(oci, digest) as ref:
        safe = dict(PATH=env['PATH'], HOME=home, LANG='C.UTF-8', NO_PROXY='127.0.0.1')
        base = ['trivy', '--cache-dir', str(cache)]
        version = json.loads(run(base + ['--version', '--format', 'json'], root, safe))
        require(version['Version'] == batch['coordinator']['scanner_version']
                and version['VulnerabilityDB'] == json.loads((cache/'db'/'metadata.json').read_bytes()),
                'Trivy version or snapshot mismatch')
        raw = run(base + ['--config', '/dev/null', 'image', '--image-src', 'remote',
                   '--scanners', 'vuln', '--format', 'json', '--exit-code', '0',
                   '--severity', ','.join(sorted(severities)), '--ignorefile', '/dev/null',
                   '--ignore-unfixed=false', '--ignore-status', '', '--ignore-policy', '',
                   '--cache-backend', 'memory', '--list-all-pkgs', '--no-progress', '--offline-scan',
                   '--disable-telemetry', '--skip-db-update', '--skip-java-db-update', ref], root, safe)
        check_trivy(raw, ref, image, manifest)
    return raw, version


@contextlib.contextmanager
def offline_go(batch, source, run, expected):
    pins = batch['go']
    archive = MOUNT / 'tools' / 'go1.27.5.linux-arm64.tar.gz'
    scanner = MOUNT / 'tools' / 'govulncheck'
    db = (MOUNT / 'scanner' / 'go-db').as_uri()
    require(pins['sdk'] == 'go1.27.5' and pins['govulncheck_version'] == expected.split('@')[1],
            'incompatible source scanner')
    # The worker's /tmp is small and noexec. Keep the verified SDK and Go's
    # own scratch space on the private job mount, outside the source checkout.
    with tempfile.TemporaryDirectory(dir=workspace(), prefix='.scan-go-') as tmp:
        with archive.open('rb') as src, scanner.open('rb') as exe:
            require(hashlib.file_digest(src, 'sha256').hexdigest() == pins['sdk_sha256']
                    and hashlib.file_digest(exe, 'sha256').hexdigest() == pins['govulncheck_sha256'],
                    'source tools changed')
            src.seek(0)
            with tarfile.open(fileobj=src, mode='r:gz') as package:
                for entry in package:
                    require((entry.isfile() or entry.isdir()) and (entry.name == 'go' or entry.name.startswith('go/'))
                            and '..' not in Path(entry.name).parts, 'invalid SDK archive entry')
                    package.extract(entry, tmp, filter='data')
        sdk = Path(tmp) / 'go'
        go = str(sdk / 'bin/go')
        env = dict(HOME=tmp, TMPDIR=tmp, GOTMPDIR=tmp,
                   PATH=str(sdk/'bin')+':/usr/bin:/bin', GOROOT=str(sdk), GOENV='off',
                   GOWORK='off', GOPROXY='off', GOVCS='*:off', GOTOOLCHAIN='local', GOFLAGS='-mod=readonly',
                   GOCACHE=tmp+'/build', GOMODCACHE=str(MOUNT/'gomodcache'), GOOS='linux',
                   GOARCH='arm64', CGO_ENABLED='0', GOVULNDB=db, LANG='C.UTF-8')
        version = run([go, 'version'], source, env).strip()
        require(version == 'go version '+pins['sdk']+' linux/arm64', 'wrong scanner SDK')
        run([go, 'mod', 'verify'], source, env)
        raw = run([str(scanner), '-db', db, '-json', './...'], source, env)
        yield raw, go, env, version


if __name__ == '__main__':
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--identity', required=True)
    os.umask(0o077)
    prepare(parser.parse_args().identity)
