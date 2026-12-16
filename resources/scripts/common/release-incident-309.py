"""One #310 continuation after #309 uploaded the #271 binary but did not tag it.

This control has no build, binary upload, registry write, or promotion capability.
It requires the signed original claims, fresh independent gates and a new,
exclusive claim. Neither the original FAILED entry nor its Jenkins archive moves.
"""
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

CONTROL = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, CONTROL / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ctl = load('release-promotion')
iso = load('release-isolated')
nexus = load('release-nexus-evidence')
gate, require = ctl.gate, ctl.require
SOURCE = 'b3786a47f6157ce0f6f8a734e89e20ba18e9bbc5'
MERGE = '1f6a4121d23d26f4600da70c9c76cc346c2ad088'
IMAGE = 'sha256:66e15fa7825d76b024bdad7162f56a9fe3eeb31ea89b866ab785ba8d75f007c1'
BINARY = '4e92a53d8a587cb23d9865e8088f8a5910c10aced7fc60a7bd03ba9d44c8de8b'
BASE = 'http://shiba-docker-nexus-dev:8081'
URL = BASE + '/repository/raw-artifacts/' + gate.PRODUCT + '/prod/1.1.61-271-1f6a412/' + gate.PRODUCT + '-prod-1.1.61'
STATE = Path('/var/jenkins_home/artifacts/release-state/finalization')
PIN = {'control/policy.json': '1a4237e510fec94e5a324cbdf45b50911fbf07a15abb295f7ee39dbfdc33c374',
 'finalization.json': '644384878e88e2fe9a5fb048affa45d543ff553b33001bda30483302cd6fb7d0',
 'prod/evidence/evidence.json': '4a693128c075d8fde5e5ffa111bd0f3e6ea881623b28f74091dee0c347ffc801',
 'prod/evidence/govulncheck-native.json': 'b711048cb9bdf5a06af89eff69531ce6bba673e6047023314cb2aa95da6a8c11',
 'prod/evidence/govulncheck-stream.jsonl': '6ed6c89bc31edbbd1c0b705ed73b608211ccfca8a4da533512e1ad21bd15ab87',
 'prod/evidence/govulncheck.json': '923fec7f8f82f733790eec0604dedc5d16655e232cff225680f1444965e24466',
 'prod/evidence/harbor-native.json': '112a1f1745a26364d38fe4876e62ca378e18c92749d866cf6dbf651ebd4ec1c7',
 'prod/evidence/harbor.json': '132ddf0b60a5435466a805754da0cc140548734ffc4f18b28d171d56561aa3cf',
 'prod/evidence/package-graphs.json': 'f2cb450f779d0f1a54585046466d6468c41ad230cce449e00f57aea021c4ddbc',
 'prod/evidence/trivy-native.json': '7a3f4061ab53c15a83f51ac0dbef31cba0d4e22252dfcde40aedeb0ea557e90c',
 'prod/evidence/trivy.json': '1a5c3e84d79350d5c18e61e64a6bbf87ede50bc21564865f37725e5488b594c8',
 'prod/identity.json': 'ce13b5b6859fdec1c64e1052660de9b31790f50a60634a0ca3e5356a9dd32f70',
 'promotion.json': '6fc773b9649907aea830dbe17fa8d949ea5a56c0a400378ad95fcfd2e6b74a83'}
ORIGINAL = Path('incident-309/original')
ROOT = Path('prod/evidence')
CLAIM = 'incident-309-271.claim.json'
RESULT = 'incident-309-271.result.json'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    require(path.is_file() and not path.is_symlink(), 'missing or linked ' + path.name)
    return json.loads(path.read_bytes())


def save(path, value):
    with path.open('xb') as dest:
        dest.write(gate.canonical(value))
        dest.flush()
        os.fsync(dest.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def age(timestamp, now, seconds):
    delta = (now - gate.timestamp(timestamp)).total_seconds()
    require(delta >= 0, 'future evidence')
    return delta <= seconds


def check_candidate(identity, evidence):
    require(identity['commit'] == MERGE and identity['build'] == 271 and identity['version'] == '1.1.61'
            and identity['branch'] == 'prod' and identity['job'] == gate.PRODUCT + '/prod'
            and identity['result'] == 'SUCCESS' and identity['image_digest'] == IMAGE
            and identity['artifact']['sha256'] == BINARY and identity['artifact_name'] == gate.PRODUCT + '-prod-1.1.61'
            and identity['image_ref'] == 'localhost:9290/' + gate.PRODUCT + '/prod/1.1.61:271'
            and evidence == dict(identity, reports=evidence['reports'], package_graph=evidence['package_graph']),
            'candidate differs from #271')


def originals(key, state, now):
    for name, expected in PIN.items():
        path = ORIGINAL / name
        require(path.is_file() and not path.is_symlink() and sha(path.read_bytes()) == expected,
                'changed #309 archive: ' + name)
    promotion = read(ORIGINAL / 'promotion.json')
    merged = ctl.verify(promotion, key)
    require(read(Path('promotion.json')) == promotion and merged['status'] == 'MERGED'
            and merged['source_commit'] == SOURCE and merged['merge_commit'] == MERGE
            and merged['develop_build'] == 452, 'different signed promotion')
    failed = read(ORIGINAL / 'finalization.json')
    prior = ctl.verify(failed, key)
    require(state.read(MERGE) == failed and prior['status'] == 'FAILED'
            and prior['kind'] == 'finalization' and prior['external_writes_may_have_started'] is True
            and prior['commit'] == MERGE and prior['digest'] == IMAGE and prior['artifact_sha256'] == BINARY
            and prior['evidence_sha256'] == PIN['prod/evidence/evidence.json']
            and prior['decision']['decision'] == 'PASS', 'wrong failed claim')
    require(not any(os.path.lexists(state.root / name) for name in (CLAIM, RESULT)),
            'incident already claimed')
    old = read(ORIGINAL / 'control/policy.json')
    policy = read(CONTROL / 'policy.json')
    require(policy == dict(old, library_revision=policy['library_revision'])
            and policy['library_revision'] != old['library_revision']
            and gate.SHA.fullmatch(policy['library_revision']), 'release rules changed')
    identity = read(ORIGINAL / 'prod/identity.json')
    evidence = read(ORIGINAL / 'prod/evidence/evidence.json')
    check_candidate(identity, evidence)
    require(read(Path('prod/identity.json')) == identity, 'Jenkins #271 identity changed')
    require(age(identity['completed_at'], now, policy['max_build_age_seconds']), 'original #271 expired')
    develop = read(Path('develop/evidence/evidence.json'))
    require(develop['commit'] == SOURCE and str(develop['build']) == os.environ['SOURCE_BUILD']
            and develop['gate'] == 'promotion' and gate.evaluate(develop, policy, Path('develop/evidence'), now)['decision'] == 'PASS',
            'source gate failed')
    return identity, policy


def scan_mode(policy, now):
    reports = [read(ORIGINAL / ('prod/evidence/' + name + '.json')) for name in policy['required_scanners']]
    valid = [age(item['completed_at'], now, policy['max_evidence_age_seconds']) for item in reports]
    return 'reuse' if all(valid) else 'refresh'


def prepare(key, state, now):
    identity, policy = originals(key, state, now)
    mode = scan_mode(policy, now)
    if mode == 'reuse':
        for name in PIN:
            if name.startswith('prod/evidence/'):
                with Path(name).open('xb') as out:
                    out.write((ORIGINAL / name).read_bytes())
    save(Path('incident-309-plan.json'), ctl.sign({
        'mode': mode, 'coordinator': 310, 'original': 309, 'prod': identity['build'], 'digest': IMAGE,
        'source_build': int(os.environ['SOURCE_BUILD']), 'library': policy['library_revision'],
        'failed_sha256': PIN['finalization.json'], 'checked_at': now.isoformat()}, key))
    print(mode)


def verify_candidate(identity, evidence, policy, now):
    check_candidate(identity, evidence)
    decision = gate.evaluate(evidence, policy, ROOT, now)
    require(decision['decision'] == 'PASS' and evidence['gate'] == 'deployment'
            and evidence['mode'] in gate.CANDIDATE_MODES, 'no exception for this incident')
    gate.verified_bytes(ROOT, evidence['artifact'])
    images = iso.verified(evidence)
    require(len(images) == 1 and evidence['immutable_image'] in images[0]['RepoDigests'],
            'candidate image digest mismatch')
    labels = images[0]['Config']['Labels']
    require(labels.get('app.artifact.sha256') == BINARY and labels.get('org.opencontainers.image.revision') == MERGE
            and labels.get('app.name') == gate.PRODUCT and labels.get('app.version') == '1.1.61'
            and labels.get('app.branch') == 'prod', 'image metadata mismatch')
    return decision


def create_tag(source):
    # No branch, force, delete, binary publish or retry operation in this command.
    allowed = {'GIT_EXEC_PATH', 'PATH', 'HOME', 'LANG', 'LC_ALL', 'GIT_ASKPASS', 'GIT_TERMINAL_PROMPT', 'GIT_CONFIG_GLOBAL',
               'GIT_CONFIG_SYSTEM', 'GIT_SSL_CAINFO', 'GITHUB_CREDENTIALS_USR', 'GITHUB_CREDENTIALS_PSW'}
    env = {k: v for k, v in os.environ.items() if k in allowed}
    require(env.get('GIT_EXEC_PATH') == '/home/jenkins/.jenkins/git-tools', 'missing restricted Git relay')
    require(Path(env['GIT_ASKPASS']) == CONTROL / 'release-askpass.sh', 'untrusted Git helper')
    env.update(GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='core.hooksPath', GIT_CONFIG_VALUE_0='/dev/null')
    result = subprocess.run(['bash', '-c', 'set -euo pipefail; source "$1"; push_git_tag v1.1.61',
                             'incident-309', str(CONTROL / 'git-tag.sh')], cwd=source, env=env, timeout=180)
    require(result.returncode == 0, 'tag creation failed; no retry')


def finalize(key, state, now):
    identity, policy = originals(key, state, now)
    plan = ctl.verify(read(Path('incident-309-plan.json')), key)
    evidence = read(ROOT / 'evidence.json')
    decision = verify_candidate(identity, evidence, policy, now)
    require(plan['coordinator'] == 310 and plan['digest'] == IMAGE and plan['library'] == policy['library_revision']
            and plan['mode'] == scan_mode(policy, gate.timestamp(plan['checked_at']))
            and (plan['mode'] == 'refresh' or evidence == read(ORIGINAL / 'prod/evidence/evidence.json')),
            'scan disposition changed')
    source = Path('prod/source').resolve()
    require(ctl.git(source, 'remote', 'get-url', 'origin') == ctl.REMOTE
            and ctl.git(source, 'rev-parse', 'HEAD') == MERGE and not ctl.git(source, 'status', '--porcelain'),
            'wrong or dirty finalization checkout')
    require(os.environ['NEXUS_BASE_URL'].rstrip('/') == BASE, 'Nexus endpoint changed')
    client = nexus.NexusArchive(BASE, os.environ['NEXUS_CRED_USR'], os.environ['NEXUS_CRED_PSW'])
    client.check_binary(URL, BINARY)
    require(ctl.heads(source) == (SOURCE, MERGE)
            and not ctl.git(source, 'ls-remote', '--tags', 'origin', 'refs/tags/v1.1.61', 'refs/tags/v1.1.61^{}'),
            'heads changed or tag no longer absent')
    claim = dict(plan, kind='incident-309-continuation', status='CLAIMED', promotion_sha256=PIN['promotion.json'],
                 binary_sha256=BINARY, evidence_sha256=sha(gate.canonical(evidence)))
    started = dt.datetime.now(dt.timezone.utc)
    require(age(identity['completed_at'], started, policy['max_build_age_seconds']) and
            all(age(read(ROOT / item['path'])['completed_at'], started, policy['max_evidence_age_seconds'])
                for item in evidence['reports']), 'evidence expired before write')
    save(state.root / CLAIM, ctl.sign(claim, key))
    record = dict(schema_version=1, kind='finalization', product=gate.PRODUCT, status='FAILED',
                  commit=MERGE, digest=IMAGE, version='1.1.61', evidence_sha256=claim['evidence_sha256'],
                  artifact_sha256=BINARY, decision=decision, started_at=started.isoformat())
    try:
        create_tag(source)
        peeled = 'refs/tags/v1.1.61^{}'
        require(ctl.git(source, 'ls-remote', '--tags', 'origin', peeled).split() == [MERGE, peeled],
                'published tag readback mismatch')
        manifest = dict(RELEASE_TAG='v1.1.61', GIT_COMMIT=MERGE, IMAGE_REF=identity['image_ref'],
                        IMAGE_DIGEST=IMAGE, NEXUS_ARTIFACT_URL=URL)
        pipeline = source / '.pipeline'
        pipeline.mkdir(exist_ok=True)
        with (pipeline / 'release-manifest.env').open('x') as out:
            out.write(''.join(k + '=' + v + '\n' for k, v in manifest.items()))
        record.update(status='SUCCESS', manifest=manifest)
    except BaseException:
        record.update(external_writes_may_have_started=True)
        raise
    finally:
        record['finished_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
        signed = ctl.sign(record, key)
        result = ctl.sign(dict(claim, status=record['status'], finalization=signed), key)
        save(state.root / RESULT, result)
        save(Path('incident-309-result.json'), result)
        save(Path('finalization.json'), signed)


def main():
    iso.workspace()
    require(os.environ['BUILD_NUMBER'] == '310' and os.environ['SOURCE_BUILD'] in ('456', '457')
            and os.environ['EXPECTED_COMMIT'] == SOURCE and Path(os.environ['FINALIZATION_STATE']) == STATE,
            'wrong release scope')
    state = ctl.State(STATE)
    key = Path(os.environ['RECEIPT_KEY_FILE']).read_bytes()
    action = {'prepare': prepare, 'finalize': finalize}.get(sys.argv[1])
    require(action is not None and len(sys.argv) == 2, 'invalid operation')
    with state.lock():
        action(key, state, dt.datetime.now(dt.timezone.utc))


if __name__ == '__main__':
    main()
