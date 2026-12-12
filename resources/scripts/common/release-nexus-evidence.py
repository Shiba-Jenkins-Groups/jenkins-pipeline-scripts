#!/usr/bin/env python3
"""Archive the signed product delivery evidence next to its immutable App binary."""

import argparse
import base64
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import urllib.error
import urllib.request


spec = importlib.util.spec_from_file_location('archive_control', Path(__file__).with_name('release-promotion.py'))
control = importlib.util.module_from_spec(spec)
spec.loader.exec_module(control)
gate, require = control.gate, control.require

PROMOTION_FIELDS = set('schema_version kind product source_commit previous_prod_commit develop_job develop_build '
                       'develop_image_digest decision library_revision policy_sha256 evidence_sha256 created_at '
                       'status merge_commit version'.split())
FINALIZATION_FIELDS = set('schema_version kind product status commit digest version evidence_sha256 artifact_sha256 '
                          'decision started_at finished_at manifest'.split())
SHA256 = re.compile(r'[0-9a-f]{64}')
MAX_RECEIPT = 64 * 1024


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def signed_receipt(raw, key, fields):
    require(0 < len(raw) <= MAX_RECEIPT, 'signed receipt exceeds archive bounds')
    original = json.loads(raw)
    require(isinstance(original, dict) and set(original) == {'payload', 'signature'}
            and raw == gate.canonical(original), 'signed receipt serialization mismatch')
    receipt = control.verify(original, key)
    require(isinstance(receipt, dict) and set(receipt) == fields and receipt['schema_version'] == 1
            and receipt['product'] == gate.PRODUCT, 'unsupported signed product receipt')

    decision = receipt['decision']
    require(isinstance(decision, dict) and type(decision.get('finding_count')) is int,
            'invalid signed product decision')
    if decision.get('decision') == 'PASS':
        require(set(decision) == {'decision', 'finding_count', 'not_applicable'}
                and decision['finding_count'] == 0 and isinstance(decision['not_applicable'], list)
                and all(re.fullmatch(r'[A-Z0-9-]{1,64}', finding) for finding in decision['not_applicable']),
                'invalid passing decision')
    else:
        require(decision.get('decision') == 'APPROVED_EXCEPTION'
                and set(decision) == {'decision', 'finding_count', 'approval_id'} and decision['finding_count'] > 0
                and re.fullmatch(r'[A-Za-z0-9_/.:#-]{1,200}', decision['approval_id']),
                'invalid exception decision')
    return receipt


def release_identity(promotion_raw, finalization_raw, key, base):
    promotion = signed_receipt(promotion_raw, key, PROMOTION_FIELDS)
    finalization = signed_receipt(finalization_raw, key, FINALIZATION_FIELDS)
    commit, version = finalization['commit'], finalization['version']
    require((promotion['kind'], promotion['status']) == ('promotion', 'MERGED')
            and (finalization['kind'], finalization['status']) == ('finalization', 'SUCCESS')
            and promotion['merge_commit'] == commit and promotion['version'] == version
            and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version), 'receipts do not describe one finalized release')
    require(all(gate.SHA.fullmatch(value) for value in (commit, promotion['source_commit'],
                promotion['previous_prod_commit'], promotion['library_revision']))
            and promotion['develop_job'] == gate.PRODUCT + '/develop'
            and type(promotion['develop_build']) is int and promotion['develop_build'] > 0
            and (promotion['develop_image_digest'] is None or gate.DIGEST.fullmatch(promotion['develop_image_digest']))
            and gate.DIGEST.fullmatch(finalization['digest'])
            and all(SHA256.fullmatch(value) for value in (finalization['artifact_sha256'],
                finalization['evidence_sha256'], promotion['policy_sha256'], promotion['evidence_sha256'])),
            'invalid product release provenance')
    require(gate.timestamp(promotion['created_at']) <= gate.timestamp(finalization['started_at'])
            <= gate.timestamp(finalization['finished_at']), 'invalid product receipt timeline')

    manifest = finalization['manifest']
    ref = f'localhost:9290/{gate.PRODUCT}/prod/{version}:'
    build = re.fullmatch(re.escape(ref) + r'([1-9][0-9]*)', manifest.get('IMAGE_REF', ''))
    require(build is not None, 'invalid finalized App image reference')
    binary = f'{gate.PRODUCT}-prod-{version}'
    directory = f'{base}/repository/raw-artifacts/{gate.PRODUCT}/prod/{version}-{build[1]}-{commit[:7]}'
    binary_url = f'{directory}/{binary}'
    require(manifest == {'RELEASE_TAG': 'v' + version, 'GIT_COMMIT': commit, 'IMAGE_REF': ref + build[1],
                         'IMAGE_DIGEST': finalization['digest'], 'NEXUS_ARTIFACT_URL': binary_url},
            'signed Nexus binary path or image digest mismatch')
    return finalization, binary, binary_url, directory, int(build[1])


def delivery_archive(binary, binary_sha256, promotion_raw, finalization_raw):
    receipts = [('promotion.json', promotion_raw), ('finalization.json', finalization_raw)]
    sums = f'{binary_sha256}  {binary}\n' + ''.join(f'{sha256(raw)}  {name}\n' for name, raw in receipts)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for name, raw in [('SHA256SUMS', sums.encode('ascii')), *receipts]:
            item = tarfile.TarInfo(name)
            item.mode = 0o644
            item.size = len(raw)
            archive.addfile(item, io.BytesIO(raw))
    return buffer.getvalue()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class NexusArchive:
    def __init__(self, base, user, password):
        self.base = base.rstrip('/')
        require(re.fullmatch(r'https?://[A-Za-z0-9.-]+(?::[0-9]+)?', self.base), 'invalid trusted Nexus endpoint')
        require(user and ':' not in user and password, 'missing Nexus archive credentials')
        self.auth = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode('ascii')
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)

    def request(self, url, method='GET', raw=None):
        headers = {'Authorization': self.auth}
        if method == 'PUT':
            headers.update({'If-None-Match': '*', 'Content-Type': 'application/octet-stream'})
        return self.opener.open(urllib.request.Request(url, data=raw, method=method, headers=headers), timeout=60)

    def check_binary(self, url, expected):
        digest = hashlib.sha256()
        with self.request(url) as response:
            require(response.status == 200, 'Nexus App binary response is incomplete')
            while block := response.read(1024 * 1024):
                digest.update(block)
        require(digest.hexdigest() == expected, 'Nexus App binary checksum mismatch')

    def check_archive(self, url, expected):
        try:
            with self.request(url) as response:
                require(response.status == 200 and response.read(len(expected) + 1) == expected,
                        'existing Nexus archive differs; retained without overwrite')
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 404:
                return False
            raise
        return True

    def publish(self, url, raw):
        if self.check_archive(url, raw):
            return 'already-present'
        try:
            with self.request(url, 'PUT', raw) as response:
                require(response.status in {200, 201, 204}, 'Nexus archive PUT was unsuccessful')
        except urllib.error.HTTPError as exc:
            exc.close()
            # A racing publisher may have performed the single immutable add.
            # Nexus must enforce Disable redeploy; no second PUT is attempted.
            if exc.code in {400, 409, 412} and self.check_archive(url, raw):
                return 'already-present'
            raise
        require(self.check_archive(url, raw), 'Nexus archive missing after PUT')
        return 'published'


def archive_release(promotion_raw, finalization_raw, key, nexus):
    finalization, binary, binary_url, directory, build = release_identity(
        promotion_raw, finalization_raw, key, nexus.base)
    binary_sha256 = finalization['artifact_sha256']
    nexus.check_binary(binary_url, binary_sha256)
    raw = delivery_archive(binary, binary_sha256, promotion_raw, finalization_raw)
    archive_sha256 = sha256(raw)
    archive_url = f'{directory}/delivery-evidence-{archive_sha256}.tar'
    disposition = nexus.publish(archive_url, raw)
    return {'schema_version': 1, 'kind': 'nexus-product-delivery-evidence', 'status': 'VERIFIED',
            'disposition': disposition, 'product': gate.PRODUCT, 'version': finalization['version'],
            'commit': finalization['commit'], 'prod_build': build, 'image_digest': finalization['digest'],
            'binary_url': binary_url, 'binary_sha256': binary_sha256, 'archive_url': archive_url,
            'archive_sha256': archive_sha256}


def read_receipt(path):
    with path.open('rb') as source:
        return source.read(MAX_RECEIPT + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ['promotion', 'finalization', 'receipt-key-file', 'output']:
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        require(not args.output.exists() and not args.output.is_symlink(), 'archive receipt output already exists')
        nexus = NexusArchive(os.environ['NEXUS_BASE_URL'], os.environ['NEXUS_CRED_USR'], os.environ['NEXUS_CRED_PSW'])
        key = args.receipt_key_file.read_bytes()
        receipt = archive_release(read_receipt(args.promotion), read_receipt(args.finalization), key, nexus)
        with args.output.open('xb') as output:
            output.write(gate.canonical(control.sign(receipt, key)))
    except gate.InvalidEvidence as error:
        print(f'BLOCKED: {error}', file=sys.stderr)
        return 1
    except urllib.error.HTTPError as error:
        print(f'BLOCKED: Nexus archive HTTP {error.code} ({error.filename.rsplit("/", 1)[-1]})', file=sys.stderr)
        return 1
    except Exception:
        print('BLOCKED: product archive I/O or receipt validation failed', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
