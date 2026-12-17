"""One #312 → #137 deployment of the already published #271 after the signed #136 failure."""
import datetime as dt
import importlib.util
import os
from pathlib import Path
import sys
import uuid

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('historical', HERE / 'release-preclaim-135.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
gate, ctl, require = p.gate, p.ctl, p.require
PRIOR = 'fc2e76d83094f5d3840939e25310f7b8d85d674f'
IMAGE_ID = 'sha256:baf194249155bab5fa0b5f86fa63988f7cd3052c8d1fee023df44945b1e6f5ee'
ORIGINAL = Path('owner-136/original')
CLAIM = 'retry-136-271.claim.json'
REVIEW = Path('owner-136-revalidation.json')
PLAN = Path('owner-136-plan.json')
PINS = {
    'control/policy.json': 'df5d5948905ba31573ba192beccf3ac3ea5399b7b2b4357256e214729535560b',
    'deployment-request.json': '9dda42f9a267ca829adcbdff4576f8f865b9f966b34a6d1fc85d418d2430b514',
    'owner-135-revalidation.json': '647e8058b287e196b55c4881c6a195ae71bb935c81f754f14ef8b5774f1f6b21',
    'owner-135-plan.json': '68ec8c0ecadf0a50a375c5ca2d498bd50e25f3686e274b9fdf0a38ae1f8ce492',
    'prod/evidence/evidence.json': 'c6f31fe4a95820692197a79c2361305a2044e2361950c713b6265977b4420d68',
    'nexus-delivery-evidence.json': p.PIN['nexus-delivery-evidence.json'],
    'owner/request.json': '9dda42f9a267ca829adcbdff4576f8f865b9f966b34a6d1fc85d418d2430b514',
    'owner/identity.json': '73a8f72763d4cba4141d903b92688f21da859e41c1f39bc5e6ff30a4f8fecd1e',
    'owner/image-preload.json': '520f88b86a2778e8a0df20bdf1bbaddd199b111a5e0bc68f4f7ade49d06d881e',
    'owner/runtime-receipt.json': '421132f0de9f44695070d776997bb6afdeacedd2fb31c2baa163bbdeab5a087f',
}
AUTHOR = 'claude-code-use'


def digest(doc):
    return p.sha(gate.canonical(doc))


def recovery(failed, attempt):
    return dict(kind='failed-deployment-retry', attempt_id=attempt, coordinator_build=311,
                owner_build=136, authorized_by=AUTHOR, failed_receipt=failed)


def prior(key, state, policy, now):
    require(not any(os.path.lexists(path) for path in (state.root / CLAIM, REVIEW, p.REQUEST)),
            'already claimed #136 continuation')
    original, identity, published = p.published_material(key, state, policy, now)
    docs = {name: p.pin(ORIGINAL / name, pin) for name, pin in PINS.items()}
    require(policy['library_revision'] != PRIOR and docs['control/policy.json'] == dict(policy, library_revision=PRIOR),
            'previous gate changed')
    signed = docs['deployment-request.json']
    previous = ctl.verify(signed, key)
    issued = gate.timestamp(previous['created_at'])
    deploy = p.module('release-deploy')
    require(deploy.request_identity(signed, key, issued) == previous == docs['owner/identity.json']
            and docs['owner/request.json'] == signed and previous['library_revision'] == PRIOR
            and gate.timestamp(previous['expires_at']) <= now
            and previous['preclaim_135'] == docs['owner-135-revalidation.json'] ==
            p.pin(state.root / p.CLAIM, PINS['owner-135-revalidation.json'])
            and ctl.verify(docs['nexus-delivery-evidence.json'], key) == published, 'different #311 claim')
    check = ctl.verify(previous['preclaim_135'], key)
    oldplan = ctl.verify(docs['owner-135-plan.json'], key)
    require(oldplan['build'] == 311 and oldplan['batch'] == check['batch_sha256']
            and oldplan['library'] == PRIOR and oldplan['started_at'] == check['started_at']
            and oldplan['request'] == p.PIN['deployment-request.json']
            and check['image_id'] == IMAGE_ID and check['fresh_evidence_sha256'] == PINS['prod/evidence/evidence.json']
            and check['original_completed_at'] == identity['completed_at'], 'different #311 validation')
    failed = docs['owner/runtime-receipt.json']
    sample = dict(previous, recovery=recovery(failed, str(uuid.uuid4())))
    failure = deploy.failed_recovery_identity(sample, key)
    preload = ctl.verify(docs['owner/image-preload.json'], key)
    require(failure['request_sha256'] == preload['request_sha256'] == PINS['deployment-request.json']
            and failure['image_preload_sha256'] == PINS['owner/image-preload.json']
            and failure['deployment_phase'] == 'bootstrap' and failure['deployment_script_revision'] == p.MERGE
            and failure['library_revision'] == preload['library_revision'] == PRIOR
            and preload['status'] == 'SUCCESS' and preload['kind'] == 'owner-image-preload'
            and preload['image_id'] == IMAGE_ID and preload['image'] == original['image']
            and preload['target_engine_id'] == failure['target_engine_id']
            and preload['previous']['container_id'] == failure['previous_container_id']
            and preload['previous']['image_id'] == failure['previous_image_id']
            and issued <= gate.timestamp(preload['verified_at']) <= gate.timestamp(failure['started_at'])
            < gate.timestamp(previous['expires_at']) and gate.timestamp(failure['finished_at']) <= now,
            'not the original pre-mutation failure')
    return original, identity, published, failed


def fixed():
    return dict(kind='published-owner-retry/v1', status='VERIFIED', product=gate.PRODUCT, approval=AUTHOR,
                coordinator=312, owner=137, prior_coordinator=311, prior_owner=136, prod=271, source_build=456,
                source=p.SOURCE, commit=p.MERGE, version=p.VERSION, image_digest=p.IMAGE, image_id=IMAGE_ID,
                binary_sha256=p.BINARY, archive_sha256=p.ARCHIVE, nexus_receipt_sha256=PINS['nexus-delivery-evidence.json'],
                failed_receipt_sha256=PINS['owner/runtime-receipt.json'], prior_request_sha256=PINS['deployment-request.json'],
                original_request_sha256=p.PIN['deployment-request.json'], original_evidence_sha256=p.PIN['prod/evidence/evidence.json'],
                decision=p.CLEAN)


def validate_owner(signed, key, now):
    request = ctl.verify(signed, key)
    review = ctl.verify(request['retry_136'], key)
    require(all(review.get(k) == v for k, v in fixed().items()), 'wrong #136 retry subject')
    issued, expires = map(gate.timestamp, (request['created_at'], request['expires_at']))
    start = gate.timestamp(review['started_at'])
    require(start <= issued <= now < expires and 0 < (expires - issued).total_seconds() <= 900 and
            (expires - start).total_seconds() <= 3600 and expires <= gate.timestamp(review['batch_deadline'])
            and set(review['scan_times']) == set(p.CHECKS) and
            all(start <= gate.timestamp(t) <= issued for t in review['scan_times'].values())
            and all(len(review[k]) == 64 and bytes.fromhex(review[k]).hex() == review[k]
                    for k in ('fresh_evidence_sha256', 'batch_sha256')), 'incomplete or expired retry')
    failed = request['recovery']['failed_receipt']
    require(digest(failed) == PINS['owner/runtime-receipt.json'] and
            request['recovery'] == recovery(failed, review['attempt_id']) and
            ctl.verify(failed, key)['request_sha256'] == PINS['deployment-request.json'] and
            review['verified_at'] == request['created_at'] and review['expires_at'] == request['expires_at']
            and request['library_revision'] == review['library'] and gate.SHA.fullmatch(review['library'])
            and review['library'] not in (PRIOR, p.PREVIOUS) and request['decision'] == p.CLEAN
            and request['version'] == p.VERSION and request['commit'] == request['deployment_script_revision'] == p.MERGE
            and request['digest'] == p.IMAGE and request['prod_build'] == 271 and
            request['evidence_sha256'] == p.PIN['prod/evidence/evidence.json'] and
            all(digest(request[name]) == p.PIN[name + '.json'] for name in ('promotion','finalization'))
            and 'preclaim_135' not in request and 'mode' not in request, 'wrong recovery claim')


def handoff(key, state, policy, history):
    original, identity, published, failed = history
    plan = ctl.verify(p.read(PLAN), key)
    batch = p.read(Path('scanner-db-receipt.json'))
    start = gate.timestamp(plan['started_at'])
    require(plan['build'] == 312 and plan['library'] == policy['library_revision'] and
            plan['failed'] == PINS['owner/runtime-receipt.json'] and batch['status'] == 'PASS'
            and plan['batch'] == batch['batch_sha256'] and batch['mode'] == 'isolated'
            and gate.timestamp(batch['observed_at']) <= start, 'untrusted scan plan')
    require(p.check_current(original, identity, published, key) == IMAGE_ID, 'published image changed')
    now = dt.datetime.now(dt.timezone.utc)
    stamps, evidence = p.fresh_scans(identity, policy, start, now)
    expires = min(now + dt.timedelta(minutes=15), start + dt.timedelta(seconds=policy['max_evidence_age_seconds']),
                  gate.timestamp(plan['batch_deadline']))
    require(expires > now + dt.timedelta(minutes=3), 'freshness exhausted at handoff')
    proof = dict(fixed(), attempt_id=plan['attempt_id'], verified_at=now.isoformat(), expires_at=expires.isoformat(),
                 fresh_evidence_sha256=evidence, scan_times=stamps, batch_sha256=plan['batch'],
                 batch_deadline=plan['batch_deadline'], started_at=plan['started_at'],
                 original_completed_at=identity['completed_at'], library=plan['library'])
    receipt = ctl.sign(proof, key)
    payload = dict(original, library_revision=plan['library'], created_at=proof['verified_at'], expires_at=proof['expires_at'],
                   retry_136=receipt, recovery=recovery(failed, plan['attempt_id']))
    signed = ctl.sign(payload, key)
    p.module('release-deploy').request_identity(signed, key, now)
    for name in ('promotion.json', 'finalization.json', 'nexus-delivery-evidence.json'):
        p.save(Path(name), p.pin(p.ORIG / name, p.PIN[name]))
    p.save(state.root / CLAIM, receipt)
    p.save(REVIEW, receipt)
    p.save(p.REQUEST, signed)


def main():
    iso = p.module('release-isolated')
    iso.workspace()
    require(os.environ['BUILD_NUMBER'] == '312' and os.environ['SOURCE_BUILD'] == '456'
            and os.environ['EXPECTED_COMMIT'] == p.SOURCE and Path(os.environ['FINALIZATION_STATE']) == p.STATE,
            'unexpected coordinator')
    policy = p.read(HERE / 'policy.json')
    state = ctl.State(p.STATE)
    key = Path(os.environ['RECEIPT_KEY_FILE']).read_bytes()
    require((state.root / 'promotion.lock').is_file() and not (state.root / 'promotion.lock').is_symlink(),
            'historical state lock absent')
    with state.lock():
        prepare = sys.argv[1:] == ['prepare']
        require(prepare or sys.argv[1:] == ['handoff'], 'unapproved action')
        if prepare:
            p.copy_checks()
        history = prior(key, state, policy, dt.datetime.now(dt.timezone.utc))
        if not prepare:
            handoff(key, state, policy, history)
            return
        batch = p.read(Path('scanner-db-receipt.json'))
        db = p.read(iso.MOUNT / 'refresh.json')
        require(db['build'] == 312 and db['source_build'] == 456 and db['status'] == 'VERIFIED'
                and db['library'] == policy['library_revision'] and db['source_commit'] == p.SOURCE
                and p.sha((iso.MOUNT / 'refresh.json').read_bytes()) == batch['batch_sha256'], 'scanner batch changed')
        p.save(PLAN, ctl.sign(dict(build=312, attempt_id=str(uuid.uuid4()), failed=PINS['owner/runtime-receipt.json'],
               batch=batch['batch_sha256'], library=policy['library_revision'], batch_deadline=db['expires'],
               started_at=dt.datetime.now(dt.timezone.utc).isoformat()), key))


if __name__ == '__main__':
    main()
