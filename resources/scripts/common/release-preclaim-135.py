"""One-time post-publication check. No build, promotion, push, tag or archive write.

The original completed_at values are immutable. Check the historical authorization
at its signed time, then require separate, live proof for the identical bytes.
This procedure is not the failed-claim recovery or the normal release gate.
"""
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys

CONTROL = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location(name, CONTROL / (name + '.py'))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


ctl = module('release-promotion')
gate, require = ctl.gate, ctl.require
PREVIOUS = '3aec495bab71fecb4f0dab48dcc71bec25d8460b'
SOURCE = 'b3786a47f6157ce0f6f8a734e89e20ba18e9bbc5'
MERGE = '1f6a4121d23d26f4600da70c9c76cc346c2ad088'
TREE = 'ab2f85a7514c0d6882b0dc4210aa191b12b2112a'
IMAGE = 'sha256:66e15fa7825d76b024bdad7162f56a9fe3eeb31ea89b866ab785ba8d75f007c1'
BINARY = '4e92a53d8a587cb23d9865e8088f8a5910c10aced7fc60a7bd03ba9d44c8de8b'
ARCHIVE = 'fe36c089311a0b52299a140ddbee228c4f50847b114be67f60c12eb6702f8b07'
NEXUS = 'http://shiba-docker-nexus-dev:8081'
VERSION = '1.1.61'
STATE = Path('/var/jenkins_home/artifacts/release-state/finalization')
CLAIM = 'preload-135-271.claim.json'
ORIG = Path('owner-135/original')
OUTPUT = Path('prod/evidence')
REQUEST = Path('deployment-request.json')
REVIEW = Path('owner-135-revalidation.json')
CHECKS = ('trivy', 'govulncheck', 'harbor')
CLEAN = dict(decision='PASS', finding_count=0, not_applicable=[])
PIN = {
    "control/policy.json": "780598f5cfed75bb7146fbf3ed05d936b60c31241fd896a9cf67438e0e399f9d",
    "promotion.json": "6fc773b9649907aea830dbe17fa8d949ea5a56c0a400378ad95fcfd2e6b74a83",
    "finalization.json": "eaa27ec01c54f9486b4774819cada83563f7207891c9627839b727ea27f7a1b1",
    "deployment-request.json": "cbe05e6837ab6c9e59ea6bbd80d33a0554adb9012c697dfe156b05e9133adfb8",
    "nexus-delivery-evidence.json": "1ef31a4b11f7ea9bfcb8f8601a4ab19b0283133f295b39fb21abbd561b1201cc",
    "incident-309-result.json": "8fea3c3af4fdfa8970e301062931de8f0516599fc4026e8f6ca7e57457dc1cdb",
    "prod/identity.json": "ce13b5b6859fdec1c64e1052660de9b31790f50a60634a0ca3e5356a9dd32f70",
    "develop/identity.json": "81e67551482aab2862df1bdf83ee190a3da31d2928eacc7ca9b6f43c786f4427",
    "develop/evidence/evidence.json": "d60b8986ff9bb4bd9484e1bae48f97f9a53183dfcb80d3a4184e527d7ecf12c7",
    "prod/evidence/evidence.json": "42f7829767b1cdc460fff2ba665270bb1ecd517a4d9259aa641cea3049380285",
    "prod/evidence/govulncheck-native.json": "27633ef6e0c00933c16c8ded9c4c1062c66501b3abc452a3090b30a81622929e",
    "prod/evidence/govulncheck-stream.jsonl": "6a3fac9260aeed07b4d10abeadb888091710a31d25036df49a735851bc7b6a74",
    "prod/evidence/govulncheck.json": "11f12ccc996158daac560b9aa6b8e20f76f25ee4cd39fd75c07b5fa3ab4b234d",
    "prod/evidence/harbor-native.json": "a89c0e57c8bc22a20cadd781d28d68b226bd0ef380e9f3fae11d74383d250570",
    "prod/evidence/harbor.json": "40b52e9ea0c5b4749742b5470b19db45a2e384630bf0d70d6ce1b644c691423f",
    "prod/evidence/package-graphs.json": "f2cb450f779d0f1a54585046466d6468c41ad230cce449e00f57aea021c4ddbc",
    "prod/evidence/trivy-native.json": "a73b9306531572e89c8d34e092262a79e5e41e4d31aa3aea6696f4ae880c09fd",
    "prod/evidence/trivy.json": "14f1f68f6610761bc160891a57583ca3882e28c7fda81c5e254fb5afe2159212"
}
OWNER = {
    "identity.json": "0c453204a4c44ee2968f1d1fa3438aca53ee3c4f77db301c2beb1c5c205d5ecd",
    "request.json": "cbe05e6837ab6c9e59ea6bbd80d33a0554adb9012c697dfe156b05e9133adfb8"
}
FAILED = '644384878e88e2fe9a5fb048affa45d543ff553b33001bda30483302cd6fb7d0'
PRIOR_CLAIM = '0b709411ff564c5fce5b626e77639056436f3829a7fd2fe723dadd3566325950'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    require(path.is_file() and not path.is_symlink(), 'invalid evidence: ' + str(path))
    return json.loads(path.read_bytes())


def save(path, value):
    with path.open('xb') as out:
        out.write(gate.canonical(value))
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def pin(path, expected):
    data = read(path) if path.suffix == '.json' else None
    require(path.resolve() == Path.cwd() / path and path.is_file() and sha(path.read_bytes()) == expected,
            'changed original ' + path.name)
    return data


def verify_original(key, state, policy, now):
    require(not os.path.lexists(state.root / CLAIM) and not os.path.lexists(REQUEST)
            and not os.path.lexists(REVIEW), 'handoff already claimed')
    return published_material(key, state, policy, now)


def published_material(key, state, policy, now):
    """Verify publication history only. The caller must enforce its own one-shot claim."""
    for name, h in PIN.items():
        pin(ORIG / name, h)
    for name, h in OWNER.items():
        pin(ORIG / 'owner' / name, h)
    old = read(ORIG / 'control/policy.json')
    require(old['library_revision'] == PREVIOUS and gate.SHA.fullmatch(policy['library_revision'])
            and policy['library_revision'] != PREVIOUS
            and policy == dict(old, library_revision=policy['library_revision']), 'modified publication policy')
    failed = pin(state.path(MERGE), FAILED)
    original = read(ORIG / 'deployment-request.json')
    request = ctl.verify(original, key)
    require(read(ORIG / 'owner/request.json') == original and read(ORIG / 'owner/identity.json') == request,
            'different previous owner')
    issued = gate.timestamp(request['created_at'])
    require(issued < gate.timestamp(request['expires_at']) <= now, 'prior owner authorization not retired')
    require(module('release-deploy').request_identity(original, key, issued) == request,
            'wrong historical identity')
    finalization = read(ORIG / 'finalization.json')
    promotion = read(ORIG / 'promotion.json')
    final, promoted = ctl.verify(finalization, key), ctl.verify(promotion, key)
    require(request['finalization'] == finalization and request['promotion'] == promotion
            and request['library_revision'] == PREVIOUS and request['prod_build'] == 271
            and request['decision'] == final['decision'] == promoted['decision'] == CLEAN
            and request['commit'] == request['deployment_script_revision'] == MERGE
            and request['version'] == VERSION and request['digest'] == IMAGE
            and 'recovery' not in request and 'mode' not in request
            and promoted['source_commit'] == SOURCE and promoted['develop_build'] == 452
            and final['artifact_sha256'] == BINARY and gate.timestamp(final['finished_at']) <= issued,
            'inconsistent published provenance')
    claim = ctl.verify(pin(state.root / 'incident-309-271.claim.json', PRIOR_CLAIM), key)
    result = ctl.verify(pin(state.root / 'incident-309-271.result.json', PIN['incident-309-result.json']), key)
    require(ctl.verify(failed, key)['status'] == 'FAILED' and claim['status'] == 'CLAIMED'
            and claim['coordinator'] == 310 and claim['original'] == 309 and claim['prod'] == 271
            and claim['source_build'] == 456 and claim['failed_sha256'] == FAILED
            and claim['promotion_sha256'] == PIN['promotion.json']
            and result == dict(claim, status='SUCCESS', finalization=finalization)
            and result['evidence_sha256'] == final['evidence_sha256'] == PIN['prod/evidence/evidence.json'],
            'missing signed publication reconciliation')
    published = ctl.verify(read(ORIG / 'nexus-delivery-evidence.json'), key)
    require(published['status'] == 'VERIFIED' and published['disposition'] == 'published'
            and published['prod_build'] == 271 and published['version'] == VERSION
            and published['image_digest'] == IMAGE and published['archive_sha256'] == ARCHIVE
            and published['binary_sha256'] == BINARY and published['commit'] == MERGE,
            'Nexus not published')
    dev = read(ORIG / 'develop/evidence/evidence.json')
    identity = read(ORIG / 'prod/identity.json')
    require(dev['build'] == 456 and dev['commit'] == SOURCE and dev['version'] == VERSION
            and read(Path('develop/identity.json')) == read(ORIG / 'develop/identity.json')
            and read(Path('develop/evidence/evidence.json')) == dev
            and identity == read(Path('prod/identity.json')) and identity['result'] == 'SUCCESS'
            and identity['build'] == 271 and identity['commit'] == MERGE and identity['image_digest'] == IMAGE
            and identity['artifact']['sha256'] == BINARY and identity['immutable_image'] == request['image']
            and identity['app_handoff']['source']['tree'] == TREE, 'Jenkins source or PROD build changed')
    # Only the historical claim is verified at its own authenticated issue time.
    root = ORIG / 'prod/evidence'
    former = read(root / 'evidence.json')
    require(former == dict(identity, reports=former['reports'], package_graph=former['package_graph'])
            and gate.evaluate(dev, old, ORIG / 'develop/evidence', issued) == CLEAN
            and gate.evaluate(former, old, root, issued) == CLEAN, 'invalid original verdict')
    return request, identity, published


def copy_checks():
    # Use the stage files retrieved from prod #271 through the trusted inspector.
    for name in ('.pipeline/candidate-artifact', '.pipeline/candidate-stages/test.json', '.pipeline/candidate-stages/test.log',
                 '.pipeline/candidate-stages/contract.json', '.pipeline/candidate-stages/contract.log',
                 'reports/junit/go-tests.xml'):
        src, dst = OUTPUT / name, ORIG / 'prod/evidence' / name
        require(src.resolve() == Path.cwd() / src and src.is_file(), 'unsafe native stage')
        dst.parent.mkdir(exist_ok=True, parents=True)
        if name == '.pipeline/candidate-artifact':
            os.link(src, dst, follow_symlinks=False)
        else:
            with src.open('rb') as reader, dst.open('xb') as writer:
                shutil.copyfileobj(reader, writer)


def check_current(request, identity, published, key):
    iso, archive, adapter = (module(n) for n in ('release-isolated', 'release-nexus-evidence', 'release-evidence'))
    source = Path('prod/source').resolve()
    require(os.environ.get('GIT_EXEC_PATH') == '/home/jenkins/.jenkins/git-tools'
            and Path(os.environ['GIT_ASKPASS']) == CONTROL / 'release-askpass.sh'
            and os.environ['NEXUS_BASE_URL'].rstrip('/') == NEXUS, 'unexpected transport')
    merged = request['promotion']['payload']
    require(ctl.git(source, 'remote', 'get-url', 'origin') == ctl.REMOTE
            and ctl.git(source, 'rev-parse', 'HEAD') == MERGE
            and ctl.git(source, 'rev-parse', 'HEAD^{tree}') == TREE
            and ctl.git(source, 'rev-list', '--parents', '-n', '1', MERGE).split()
                == [MERGE, merged['previous_prod_commit'], SOURCE]
            and not ctl.git(source, 'status', '--porcelain', '--untracked-files=all'), 'dirty or unrelated checkout')
    candidate = iso.verified(identity)
    adapter.candidate_image(identity, candidate)
    require(len(gate.verified_bytes(OUTPUT, identity['artifact'])) == 96010400, 'different candidate bytes')
    promo = (ORIG / 'promotion.json').read_bytes()
    final = (ORIG / 'finalization.json').read_bytes()
    _, binary, url, directory, build = archive.release_identity(promo, final, key, NEXUS)
    data = archive.delivery_archive(binary, BINARY, promo, final)
    require(build == 271 and published['binary_url'] == url and sha(data) == ARCHIVE
            and published['archive_url'] == directory + '/delivery-evidence-' + ARCHIVE + '.tar', 'archive address changed')
    client = archive.NexusArchive(NEXUS, os.environ['NEXUS_CRED_USR'], os.environ['NEXUS_CRED_PSW'])
    client.check_binary(url, BINARY)
    require(client.check_archive(published['archive_url'], data), 'archive missing')
    tag = 'refs/tags/v1.1.61^{}'
    require(ctl.heads(source) == (SOURCE, MERGE) and
            ctl.git(source, 'ls-remote', '--tags', 'origin', tag).split() == [MERGE, tag],
            'published Git references changed')
    require(candidate[0]['Id'] == identity['app_handoff']['handoff']['candidate']['config'],
            'original candidate config differs from the verified manifest')
    return candidate[0]['Id']


def fresh_scans(identity, policy, start, now):
    current = read(OUTPUT / 'evidence.json')
    require(current == dict(identity, reports=current['reports'], package_graph=current['package_graph'])
            and current['package_graph'] == read(ORIG / 'prod/evidence/evidence.json')['package_graph'],
            'candidate, dependency graph or build time changed')
    gate.app_handoff(current)
    findings, exceptions = gate.verified_findings(current, policy, OUTPUT, now)
    require(not findings and not exceptions, 'fresh evidence must be clean without exceptions')
    stamps = {ref['scanner']:gate.verified_report(OUTPUT, ref)['completed_at'] for ref in current['reports']}
    require(set(stamps) == set(CHECKS) and all(start <= gate.timestamp(v) <= now for v in stamps.values()),
            'scans not created by this coordinator')
    return stamps, sha(gate.canonical(current))


def handoff(key, state, policy):
    now = dt.datetime.now(dt.timezone.utc)
    request, identity, published = verify_original(key, state, policy, now)
    plan = ctl.verify(read(Path('owner-135-plan.json')), key)
    batch = read(Path('scanner-db-receipt.json'))
    require(plan['build'] == 311 and plan['library'] == policy['library_revision'] and
            plan['request'] == PIN['deployment-request.json'] and batch['status'] == 'PASS'
            and plan['batch'] == batch['batch_sha256'] and batch['mode'] == 'isolated', 'untrusted plan')
    start = gate.timestamp(plan['started_at'])
    require(gate.timestamp(batch['observed_at']) <= start <= now, 'invalid scan sequence')
    image_id = check_current(request, identity, published, key)
    now = dt.datetime.now(dt.timezone.utc)
    stamps, evidence_hash = fresh_scans(identity, policy, start, now)
    expires = min(now + dt.timedelta(minutes=15), start + dt.timedelta(seconds=policy['max_evidence_age_seconds']),
                  gate.timestamp(plan['batch_deadline']))
    require(expires > now + dt.timedelta(minutes=3), 'freshness exhausted at handoff')
    verified = dict(kind='owner-preclaim-revalidation/v1', product=gate.PRODUCT, status='VERIFIED',
                    coordinator=311, owner=136, prior_coordinator=310, prior_owner=135, prod=271,
                    source_build=456, source=SOURCE, commit=MERGE, image_digest=IMAGE, image_id=image_id,
                    binary_sha256=BINARY, archive_sha256=ARCHIVE, original_request_sha256=PIN['deployment-request.json'],
                    original_evidence_sha256=PIN['prod/evidence/evidence.json'], original_completed_at=identity['completed_at'],
                    fresh_evidence_sha256=evidence_hash, scan_times=stamps, batch_sha256=plan['batch'],
                    started_at=plan['started_at'], verified_at=now.isoformat(), expires_at=expires.isoformat(),
                    library=policy['library_revision'], approval='claude-code-use', decision=CLEAN)
    receipt = ctl.sign(verified, key)
    # New authorization, same signed promotion and finalization; the historical
    # request is never resubmitted and no previous deployment state is replaced.
    payload = {k:request[k] for k in ('schema_version','kind','product','promotion','finalization','prod_job','prod_build',
               'commit','version','image','digest','deployment_script_revision','evidence_sha256')}
    payload.update(created_at=verified['verified_at'], expires_at=verified['expires_at'], decision=CLEAN,
                   library_revision=policy['library_revision'], preclaim_135=receipt)
    signed = ctl.sign(payload, key)
    validate_owner(signed, key, now)
    for name in ('promotion.json', 'finalization.json', 'nexus-delivery-evidence.json'):
        save(Path(name), pin(ORIG / name, PIN[name]))
    save(state.root / CLAIM, receipt)
    save(REVIEW, receipt)
    save(REQUEST, signed)


def validate_owner(signed, key, now):
    request = ctl.verify(signed, key)
    review = ctl.verify(request['preclaim_135'], key)
    created, expires = map(gate.timestamp, [request['created_at'], request['expires_at']])
    start = gate.timestamp(review['started_at'])
    require(start <= created <= now < expires and 0 < (expires-created).total_seconds() <= 900
            and (expires-start).total_seconds() <= 3600 and set(review['scan_times']) == set(CHECKS)
            and all(start <= gate.timestamp(t) <= created for t in review['scan_times'].values()),
            'expired or incomplete preclaim validation')
    require(request['deployment_script_revision'] == MERGE and review['kind'] == 'owner-preclaim-revalidation/v1' and review['status'] == 'VERIFIED'
            and review['coordinator'] == 311 and review['owner'] == 136 and review['prior_owner'] == 135
            and review['prior_coordinator'] == 310 and review['prod'] == request['prod_build'] == 271
            and request['version'] == VERSION and review['product'] == request['product'] == gate.PRODUCT
            and review['commit'] == request['commit'] == MERGE and review['image_digest'] == request['digest'] == IMAGE
            and review['source_build'] == 456 and review['source'] == SOURCE and gate.DIGEST.fullmatch(review['image_id'])
            and review['decision'] == request['decision'] == CLEAN
            and review['verified_at'] == request['created_at'] and review['expires_at'] == request['expires_at']
            and review['binary_sha256'] == BINARY and review['archive_sha256'] == ARCHIVE
            and review['library'] == request['library_revision'] and review['approval'] == 'claude-code-use'
            and review['original_request_sha256'] == PIN['deployment-request.json']
            and review['original_evidence_sha256'] == request['evidence_sha256'] == PIN['prod/evidence/evidence.json']
            and sha(gate.canonical(request['promotion'])) == PIN['promotion.json']
            and sha(gate.canonical(request['finalization'])) == PIN['finalization.json']
            and all(len(review[k]) == 64 and bytes.fromhex(review[k]).hex() == review[k]
                    for k in ('fresh_evidence_sha256', 'batch_sha256'))
            and 'mode' not in request and 'recovery' not in request, 'unrelated owner request')


def main():
    now = dt.datetime.now(dt.timezone.utc)
    iso = module('release-isolated')
    iso.workspace()
    require(os.environ['BUILD_NUMBER'] == '311' and os.environ['SOURCE_BUILD'] == '456'
            and os.environ['EXPECTED_COMMIT'] == SOURCE and Path(os.environ['FINALIZATION_STATE']) == STATE,
            'unexpected coordinator scope')
    state = ctl.State(STATE)
    policy = read(CONTROL / 'policy.json')
    key = Path(os.environ['RECEIPT_KEY_FILE']).read_bytes()
    require((state.root / 'promotion.lock').is_file() and not (state.root / 'promotion.lock').is_symlink(),
            'historical state lock absent')
    with state.lock():
        if sys.argv[1:] == ['prepare']:
            copy_checks()
            verify_original(key, state, policy, now)
            batch = read(Path('scanner-db-receipt.json'))
            db = read(iso.MOUNT / 'refresh.json')
            require(db['build'] == 311 and db['source_build'] == 456 and db['status'] == 'VERIFIED'
                    and db['library'] == policy['library_revision'] and db['source_commit'] == SOURCE
                    and sha((iso.MOUNT / 'refresh.json').read_bytes()) == batch['batch_sha256'], 'scanner batch changed')
            save(Path('owner-135-plan.json'), ctl.sign(dict(build=311, request=PIN['deployment-request.json'],
                 batch=batch['batch_sha256'], library=policy['library_revision'],
                 batch_deadline=db['expires'], started_at=now.isoformat()), key))
        else:
            require(sys.argv[1:] == ['handoff'], 'unapproved action')
            handoff(key, state, policy)


if __name__ == '__main__':
    main()
