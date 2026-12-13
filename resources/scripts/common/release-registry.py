"""Digest-only read path for a completed Shiba App production candidate.

The caller authenticates the evidence and supplies a dedicated pull credential.
Only the fixed agent-side Harbor origin is contacted. No Docker socket, CLI,
environment proxy, executable from the image, tag lookup or registry mutation.
"""
import base64
from contextlib import contextmanager, ExitStack
import gzip
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import urlencode
import zlib

PRODUCT = 'shiba-go-ditch-api-project'
BASE = 'http://host.docker.internal:9290'
REGISTRY = 'localhost:9290'
MIB = 1 << 20
META = 4 * MIB
LAYER = 256 * MIB
TOTAL = 1024 * MIB
OCI = 'application/vnd.oci.image.'
DOCKER = 'application/vnd.docker.'
FORMATS = {
    OCI + 'manifest.v1+json': (OCI + 'config.v1+json',
                               {OCI + 'layer.v1.tar', OCI + 'layer.v1.tar+gzip'}),
    DOCKER + 'distribution.manifest.v2+json': (DOCKER + 'container.image.v1+json',
                                               {DOCKER + 'image.rootfs.diff.tar.gzip'}),
}
SHA = re.compile(r'sha256:[0-9a-f]{64}')
LAYOUT = b'{"imageLayoutVersion":"1.0.0"}\n'


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), 'duplicate JSON key')
    return dict(pairs)


def invalid(_):
    raise ValueError('non-finite JSON number')


def document(raw):
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique, parse_constant=invalid)
    except (ValueError, RecursionError):
        raise ValueError('invalid registry JSON') from None
    require(type(value) is dict, 'expected registry JSON object')
    return value


def identity(e):
    require(type(e) is dict and type(e.get('schema_version')) is int and e['schema_version'] == 1
            and e.get('product') == PRODUCT and e.get('mode') == 'controlled-compose-v2'
            and e.get('gate') == 'deployment' and e.get('branch') == 'prod'
            and e.get('job') == PRODUCT + '/prod' and e.get('event') == 'branch'
            and e.get('trusted') is True and e.get('post_complete') is True
            and e.get('building') is False and e.get('result') in ('SUCCESS', 'UNSTABLE'),
            'expected a completed App production candidate')
    version, number, manifest = e.get('version'), e.get('build'), e.get('image_digest')
    artifact = e.get('artifact')
    require(type(version) is str and re.fullmatch(r'[0-9]{1,10}\.[0-9]{1,10}\.[0-9]{1,10}', version)
            and type(number) is int and 0 < number < 2**31
            and type(manifest) is str and SHA.fullmatch(manifest)
            and type(e.get('commit')) is str and re.fullmatch('[0-9a-f]{40}', e['commit'])
            and e.get('artifact_name') == PRODUCT + '-prod-' + version
            and type(artifact) is dict and artifact.get('path') == '.pipeline/candidate-artifact'
            and type(artifact.get('sha256')) is str and re.fullmatch('[0-9a-f]{64}', artifact['sha256']),
            'invalid App identity')
    repo = PRODUCT + '/prod/' + version
    ref = REGISTRY + '/' + repo
    require(e.get('image_ref') == ref + ':' + str(number) and e.get('immutable_image') == ref + '@' + manifest,
            'invalid App registry reference')
    return repo


def header(response, name):
    values = response.headers.get_all(name, [])
    require(len(values) <= 1, 'ambiguous registry response')
    return values[0] if values else None


@contextmanager
def get(path, auth, types, deadline):
    # Fixed authority, separate requests and no redirects. Never send the Basic
    # credential to a realm chosen by a challenge or follow a blob redirect.
    require(time.monotonic() < deadline, 'Harbor pull timed out')
    connection = http.client.HTTPConnection('host.docker.internal', 9290, timeout=30)
    try:
        connection.request('GET', path, headers={'Authorization': auth, 'Accept': ', '.join(types),
                                                 'Accept-Encoding': 'identity', 'Connection': 'close'})
        response = connection.getresponse()
        require(response.status == 200, 'Harbor GET returned HTTP ' + str(response.status))
        require(header(response, 'Location') is None and header(response, 'Content-Encoding') in (None, 'identity')
                and header(response, 'Transfer-Encoding') in (None, 'chunked'), 'unexpected registry framing')
        media = (header(response, 'Content-Type') or '').split(';', 1)[0].strip().lower()
        require(media in types, 'unexpected registry media type')
        yield response, media
    except (OSError, http.client.HTTPException):
        raise ValueError('Harbor transfer failed') from None
    finally:
        connection.close()


def transfer(response, sink, maximum, deadline, *, digest=None, size=None):
    length = header(response, 'Content-Length')
    require((length is None) != (header(response, 'Transfer-Encoding') is None), 'ambiguous body length')
    if length is not None:
        require(re.fullmatch('[1-9][0-9]{0,10}', length) and int(length) <= maximum and
                (size is None or size == int(length)), 'invalid registry content length')
        size = int(length)
    expected = header(response, 'Docker-Content-Digest')
    if digest is not None:
        require(expected in (None, digest), 'registry digest header mismatch')
    actual = hashlib.sha256()
    count = 0
    limit = size if size is not None else maximum
    while True:
        require(time.monotonic() < deadline, 'Harbor pull timed out')
        chunk = response.read(min(MIB, limit - count + 1))
        if not chunk:
            break
        count += len(chunk)
        require(count <= limit, 'registry body too large')
        actual.update(chunk)
        require(sink.write(chunk) == len(chunk), 'short write')
    require(count and (size is None or count == size), 'short registry response')
    if digest is not None:
        require('sha256:' + actual.hexdigest() == digest, 'registry blob checksum mismatch')


def pull_token(repo, username, password, deadline):
    require(all(type(x) is str and 0 < len(x) <= 1024 and x.isprintable() for x in (username, password))
            and ':' not in username, 'invalid Harbor credentials')
    basic = base64.b64encode((username + ':' + password).encode()).decode('ascii')
    scope = 'repository:' + repo + ':pull'
    params = urlencode({'service': 'harbor-registry', 'scope': scope})
    with get('/service/token?' + params, 'Basic ' + basic, ['application/json'], deadline) as (response, _):
        raw = io.BytesIO()
        transfer(response, raw, 65536, deadline)
        data = document(raw.getvalue())
    token = data.get('token', data.get('access_token'))
    require(type(token) is str and re.fullmatch('[A-Za-z0-9._~+/-]{1,16384}={0,2}', token)
            and data.get('access_token', token) in ('', token) and data.get('scope', scope) == scope,
            'unexpected Harbor pull token')
    return 'Bearer ' + token


def directory(path):
    info = path.lstat()
    require(path.is_absolute() and path.resolve() == path and stat.S_ISDIR(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid(), 'unsafe OCI directory')


@contextmanager
def write(path, cleanup):
    with path.open('xb') as output:
        cleanup.callback(path.unlink, missing_ok=True)
        os.fchmod(output.fileno(), 0o600)
        yield output
        output.flush()
        os.fsync(output.fileno())


@contextmanager
def read(path, limit, size=None):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= limit
                and (size is None or info.st_size == size) and os.path.samestat(info, path.lstat()),
                'unsafe OCI file or incorrect size')
        yield source
        after = path.lstat()
        require(os.path.samestat(info, after) and after.st_ctime_ns == info.st_ctime_ns
                and after.st_mtime_ns == info.st_mtime_ns, 'changed OCI file')


def descriptor(entry, types, limit):
    require(type(entry) is dict and set(entry) <= {'mediaType', 'size', 'digest', 'annotations'}
            and type(entry.get('mediaType')) is str and entry['mediaType'] in types
            and type(entry.get('digest')) is str
            and SHA.fullmatch(entry['digest']) and type(entry.get('size')) is int
            and 0 < entry['size'] <= limit, 'invalid OCI descriptor')


def manifest(raw):
    doc = document(raw)
    require(set(doc) <= {'schemaVersion', 'mediaType', 'config', 'layers', 'annotations'} and
            type(doc.get('schemaVersion')) is int and doc['schemaVersion'] == 2 and
            type(doc.get('mediaType')) is str and doc['mediaType'] in FORMATS and
            type(doc.get('layers')) is list and 0 < len(doc['layers']) <= 40, 'unsupported manifest')
    config_type, layers = FORMATS[doc['mediaType']]
    descriptor(doc.get('config'), [config_type], META)
    for entry in doc['layers']:
        descriptor(entry, layers, LAYER)
    require(sum(entry['size'] for entry in doc['layers']) <= TOTAL, 'oversize layer set')
    return doc


def image(evidence, raw, count):
    doc = document(raw)
    require(doc.get('os') == 'linux' and doc.get('architecture') == 'arm64'
            and doc.get('variant', 'v8') == 'v8', 'wrong App image platform')
    root = doc.get('rootfs')
    require(type(root) is dict and root.get('type') == 'layers' and
            type(root.get('diff_ids')) is list and len(root['diff_ids']) == count and
            all(type(d) is str and SHA.fullmatch(d) for d in root['diff_ids']), 'invalid diff IDs')
    expected = {'app.name': PRODUCT, 'app.version': evidence['version'], 'app.branch': 'prod',
                'app.build': str(evidence['build']), 'app.artifact.sha256': evidence['artifact']['sha256'],
                'app.ops.paired-backup-verify': '1', 'app.ops.service-control-owner': '1',
                'org.opencontainers.image.revision': evidence['commit']}
    config = doc.get('config')
    require(type(config) is dict and config.get('User') in ('nonroot:nonroot', '65532:65532')
            and type(config.get('Labels')) is dict, 'unexpected App runtime config')
    labels = config['Labels']
    require(all(labels.get(k) == v for k, v in expected.items())
            and labels.get('app.tag') in ('', 'v' + evidence['version']), 'wrong App image labels')
    return {'RepoDigests': [evidence['immutable_image']], 'Config': {'Labels': labels, 'User': config['User']},
            'Id': 'sha256:' + hashlib.sha256(raw).hexdigest(), 'RootFS': {'Type': 'layers', 'Layers': root['diff_ids']},
            'Os': 'linux', 'Architecture': 'arm64'}


def expanded(path, descriptor, diff_id, remaining):
    if not descriptor['mediaType'].endswith(('+gzip', '.gzip')):
        require(descriptor['digest'] == diff_id and descriptor['size'] <= remaining, 'wrong uncompressed layer')
        return descriptor['size']
    result = hashlib.sha256()
    limit = min(remaining, LAYER)
    count = 0
    with read(path, LAYER, descriptor['size']) as source, gzip.GzipFile(fileobj=source) as archive:
        while True:
            block = archive.read(min(MIB, limit - count + 1))
            if not block:
                break
            count += len(block)
            require(count <= limit, 'oversize expanded layer')
            result.update(block)
    require(count > 0 and 'sha256:' + result.hexdigest() == diff_id, 'wrong uncompressed layer')
    return count


def index_bytes(digest, media, size):
    descriptor = dict(digest=digest, mediaType=media, size=size,
                      platform=dict(os='linux', architecture='arm64'))
    return (json.dumps(dict(schemaVersion=2, manifests=[descriptor]), separators=(',', ':'),
                       sort_keys=True) + '\n').encode('ascii')


def walk(evidence, output, fetch=None):
    blobs = output / 'blobs' / 'sha256'
    for path in (output, output / 'blobs', blobs):
        directory(path)
    used = set()

    def load(digest, types, limit, size=None, *, layer=False):
        key = digest[7:]
        require(key not in used, 'duplicate OCI descriptor')
        used.add(key)
        path = blobs / key
        media = None
        if fetch:
            media = fetch(path, digest, types, limit, size)
        with read(path, limit, size) as source:
            if layer:
                actual = hashlib.file_digest(source, 'sha256').hexdigest()
                raw = None
            else:
                raw = source.read(limit + 1)
                actual = hashlib.sha256(raw).hexdigest()
            require(actual == key, 'invalid OCI blob')
        return path, raw, media

    digest = evidence['image_digest']
    _, raw, media = load(digest, list(FORMATS), META)
    doc = manifest(raw)
    require(media in (None, doc['mediaType']), 'wrong manifest media type')
    entry = doc['config']
    _, config, _ = load(entry['digest'], [entry['mediaType']], META, entry['size'])
    result = image(evidence, config, len(doc['layers']))
    remaining = TOTAL
    for entry, diff in zip(doc['layers'], result['RootFS']['Layers']):
        path, _, _ = load(entry['digest'], [entry['mediaType']], LAYER, entry['size'], layer=True)
        if fetch:
            remaining -= expanded(path, entry, diff, remaining)
    require({p.name for p in blobs.iterdir()} == used, 'unexpected OCI blob')
    return [result], index_bytes(digest, doc['mediaType'], len(raw))


def verify(evidence, output):
    """Re-hash every byte. Reuse the compressed layer identities already expanded at intake."""
    identity(evidence)
    result, index = walk(evidence, output)
    require({f.name for f in output.iterdir()} == {'index.json', 'oci-layout', 'blobs'}
            and {f.name for f in (output / 'blobs').iterdir()} == {'sha256'}, 'unexpected OCI files')
    for name, expected in [('oci-layout', LAYOUT), ('index.json', index)]:
        with read(output / name, META, len(expected)) as stream:
            require(stream.read() == expected, 'changed OCI layout metadata')
    return result


def materialize(evidence, base_url, username, password, output):
    """Resolve only the admitted digest, then publish a private, single-manifest OCI layout."""
    repo = identity(evidence)
    require(base_url == BASE and isinstance(output, Path) and output.is_absolute() and
            output.resolve() == output and not os.path.lexists(output), 'invalid Harbor origin or output')
    parent = output.parent.stat()
    require(parent.st_uid == os.getuid() and not parent.st_mode & 0o022, 'unsafe OCI parent')
    deadline = time.monotonic() + 300
    with ExitStack() as cleanup:
        for directory_path in (output, output / 'blobs', output / 'blobs/sha256'):
            directory_path.mkdir(mode=0o700)
            cleanup.callback(directory_path.rmdir)
        token = pull_token(repo, username, password, deadline)

        def fetch(path, digest, types, maximum, size):
            section = 'manifests' if size is None else 'blobs'
            if section == 'blobs':
                types = [*types, 'application/octet-stream']
            route = '/v2/' + repo + '/' + section + '/' + digest
            with get(route, token, types, deadline) as (response, media):
                if section == 'manifests':
                    require(header(response, 'Docker-Content-Digest') == digest, 'wrong manifest digest')
                with write(path, cleanup) as stream:
                    transfer(response, stream, maximum, deadline, digest=digest, size=size)
            return media

        try:
            result, index = walk(evidence, output, fetch)
        except (OSError, EOFError, zlib.error):
            raise ValueError('invalid or incomplete OCI image') from None
        for name, raw in [('oci-layout', LAYOUT), ('index.json', index)]:
            with write(output / name, cleanup) as stream:
                stream.write(raw)
        cleanup.pop_all()
    return result
