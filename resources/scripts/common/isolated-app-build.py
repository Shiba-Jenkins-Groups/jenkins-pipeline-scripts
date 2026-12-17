"""Trusted Library resource for a disposable, networkless App prod compiler.

Installed read-only with this library's scripts and the reviewed context exporter.
No automatic Jenkinsfile routing, arbitrary command input, engine or credentials.
"""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


WORK = Path('/home/jenkins/agent/workspace/isolated-app-prod')
NODE = 'shiba-app-prod-offline'
GO_PROCS = 4
COMMON = Path(__file__).resolve().parent
GO = COMMON.parent / 'go'
TOOLS = {
    'scripts/ci/nexus-deps.py': 'bf605149007f60a832393b2cd339d01542ed5a5a7b6837e27605f7ce38b23685',
    'scripts/lib/ci-go-toolchain.py': 'ce36046ef821d894955acedebb8c0ac25536186aa368431da69e6640694016a1',
}
CONTRACT = '''set -eu
. ./go-pipeline.env
bash tests/ci-go-budget.sh
bash tests/recognition-boundary.sh
bash tests/model-runtime-dependency.sh
bash tests/notification-dependency.sh
bash tests/runtime-architecture.sh --artifact .gobuild/app
bash tests/service-control-artifact.sh --ci
PYTHONDONTWRITEBYTECODE=1 python3 tests/lifecycle-lock.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/controlled-deploy.py
bash scripts/tests/paired-backup.sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -p "*_test.py"'''


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def identity(env):
    require(env['NODE_NAME'] == NODE and env['JOB_NAME'] == 'shiba-go-ditch-api-project/prod'
            and env['BRANCH_NAME'] == 'prod' and re.fullmatch('[1-9][0-9]{0,9}', env['BUILD_NUMBER'])
            and env['WORKSPACE'] == str(WORK) and not any(env.get(k) for k in (
                'CHANGE_ID', 'CHANGE_BRANCH', 'CHANGE_TARGET', 'TAG_NAME', 'SHIBA_CI_NEXUS_ONLY')),
            'unapproved App compiler dispatch')
    sensitive = re.compile(r'(^|_)(TOKEN|SECRET|PASSWORD|PASS|PSW|CREDENTIALS?|PRIVATE_KEY|SIGNING_KEY|'
                           r'SSH_AUTH_SOCK|DOCKER|BUILDKIT|CONTAINER_HOST|KUBECONFIG|PROXY)(_|$)')
    require(not any(sensitive.search(k.upper()) and v for k, v in env.items()), 'mixed worker authority')
    return dict(job=env['JOB_NAME'], build=int(env['BUILD_NUMBER']), commit=env['GIT_COMMIT'],
                tree=env['SOURCE_TREE'], library=env['SOURCE_LIBRARY'], version=env['SOURCE_VERSION'],
                run=env['SOURCE_RUN'])


def boundary():
    require(Path.cwd() == WORK and os.getuid() == os.getgid() == 1000 and os.uname().machine == 'aarch64'
            and all(os.statvfs(path).f_flag & os.ST_RDONLY for path in ('/', COMMON, GO, '/opt/shiba/isolated-builder'))
            and not any(os.path.lexists(p) for p in ('/run/docker.sock', '/var/run/docker.sock',
                '/run/containerd/containerd.sock', '/run/buildkit/buildkitd.sock', '/run/secrets',
                '/var/jenkins_home', '/home/jenkins/.ssh', '/home/jenkins/.docker')),
            'unexpected compiler host or mount')
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    require(status['NoNewPrivs'].strip() == '1' and all(int(status[k], 16) == 0
            for k in ('CapEff', 'CapPrm', 'CapBnd', 'CapAmb')), 'unexpected capabilities')
    require(not any(row.split()[1] == '00000000' for row in Path('/proc/net/route').read_text().splitlines()[1:])
            and not any(row.split()[-1] != 'lo' and row.split()[1] == '00'
                        for row in Path('/proc/net/ipv6_route').read_text().splitlines()), 'external route')


PHASES = ('prepare', 'compile', 'test', 'contract', 'package')
FILES = {
    'prepare': ('.nexus-deps/offline.env',),
    'compile': ('.gobuild/app',),
    'test': ('.pipeline/candidate-stages/test.json', '.pipeline/candidate-stages/test.log',
             'reports/junit/go-tests.xml', 'reports/coverage/index.html', 'coverage.out'),
    'contract': ('.pipeline/candidate-stages/contract.json', '.pipeline/candidate-stages/contract.log',
                 'dist/service-control/manifest.json', 'dist/service-control/owner-darwin-arm64'),
}


def run_phase(x, work, row, pack_pin, dependency_pin, home, phase, previous):
    """Only Jenkins holds the digest of the last completed phase across shell calls."""
    require(phase in PHASES, 'unknown compiler step')
    index = PHASES.index(phase)
    require((index == 0 and previous == '') or (index > 0 and x.hex_id(previous)),
            'unexpected previous phase')
    b = x.b
    for pin in (pack_pin, dependency_pin):
        require(x.hex_id(pin), 'missing upstream digest')
    x.check_identity(row, dependency_pin)
    generation = work / '.pipeline'
    pack = generation / 'source.pack'
    bundle = work / '.nexus-deps/bundle.tar'
    target = generation / ('compilation.json' if phase == 'package' else f'phase-{phase}.json')
    require(not os.path.lexists(target) and not os.path.lexists(target.with_suffix('.pending')),
            'phase already attempted')
    if not index:
        require({f.name for f in work.iterdir()} == {'.nexus-deps', '.pipeline'}, 'dirty compiler workspace')
        b.inventory(generation, {'source.pack'})
        b.inventory(bundle.parent, {'bundle.tar', 'receipt.json'})
    b.regular(pack, 512 << 20)
    b.regular(bundle, 768 << 20)
    receipt = x.read(work, x.RECEIPT, 65536)
    require(b.sha(receipt) == dependency_pin and b.checksum(pack) == pack_pin, 'upstream digest mismatch')
    deps = b.document(receipt)
    require(deps['job'] == row['job'] and deps['commit'] == row['commit']
            and deps['build_number'] == str(row['build']) and deps['wheel_count'] == 0
            and deps['bundle_sha256'] == b.checksum(bundle) and set(deps['inputs']) == set(x.LOCKS)
            and all(deps['inputs'][k] == v for k, v in TOOLS.items()), 'unexpected Nexus receipt')
    commit = row['commit']
    env = dict(HOME=home, GOTMPDIR=home, TMPDIR=home, LANG='C.UTF-8', PATH='/usr/local/bin:/usr/bin:/bin',
               WORKSPACE=str(work), JOB_NAME=row['job'], BUILD_NUMBER=str(row['build']), GIT_COMMIT=commit,
               GIT_BRANCH='prod', BRANCH_NAME='prod', NODE_NAME=NODE, GIT_ALLOW_PROTOCOL='', GIT_NO_LAZY_FETCH='1',
               GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL='/dev/null', TEST_LEVEL='coverage', SHIBA_CI_NEXUS_OFFLINE='1',
               DO_ARCHIVE_ARTIFACT_PUBLISH='false', DO_ARCHIVE_GIT_TAG='false', CI_SHARED_GO_DIR=str(GO),
               SHIBA_OFFLINE_APP_PROCS=str(GO_PROCS), SHIBA_APP_OFFLINE_TESTS='true',
               PYTHONDONTWRITEBYTECODE='1', RELEASE_CANDIDATE_MODE='controlled-compose-v2')

    def run(*args, stdin=subprocess.DEVNULL, timeout=120):
        subprocess.run(args, check=True, timeout=timeout, env=env, cwd=work, stdin=stdin,
                       stdout=sys.stderr, umask=0o022)

    def check_source():
        require(x.git(work, 'rev-parse', 'HEAD').decode().strip() == commit
                and x.git(work, 'rev-parse', 'HEAD^{tree}').decode().strip() == row['tree']
                and not x.git(work, 'status', '--porcelain') and not x.git(work, 'remote')
                and all(b.sha(x.read(work, key, 2 << 20)) == digest for key, digest in deps['inputs'].items())
                and x.read(work, 'VERSION', 256).decode().strip() == row['version'], 'changed prod source')

    def snapshot(until):
        pins = {}
        for key in PHASES[:until]:
            for name in FILES[key]:
                path = work / name
                b.regular(path, 512 << 20)
                pins[name] = b.checksum(path)
        return dict(schema='app-compiler-phase/v1', identity=row, phase=PHASES[until-1],
                    source_pack_sha256=pack_pin, dependency_sha256=dependency_pin,
                    go_procs=GO_PROCS, files=pins, release_authority=False)

    def confirm_prior():
        check_source()
        if index:
            name = '.pipeline/phase-' + PHASES[index-1] + '.json'
            raw = x.read(work, name, 65536, mode=0o600)
            require(b.sha(raw) == previous and raw == b.encode(snapshot(index)),
                    'changed upstream compiler output')

    candidate = ('/usr/bin/python3', '-IB', COMMON / 'release-candidate.py')
    if index:
        confirm_prior()
    if phase == 'prepare':
        start = time.monotonic()
        run('/usr/bin/git', 'init', '-q', '--template=')
        with pack.open('rb') as f:
            run('/usr/bin/git', 'index-pack', '--stdin', stdin=f)
        (work / '.git/shallow').write_text(commit + '\n')
        roots = x.git(work, 'ls-tree', '--name-only', commit).decode().splitlines()
        require(not set(roots).intersection({'.pipeline', '.ci-tools', '.nexus-deps', '.gobuild', 'reports', 'dist'})
                and x.git(work, 'rev-parse', commit + '^{tree}').decode().strip() == row['tree'], 'wrong source tree')
        # Owner builds after the two generated test reports. Never ignore their
        # parent directories or omit a change to any tracked source file.
        (work / '.git/info').mkdir(exist_ok=True)
        with (work / '.git/info/exclude').open('x') as stream:
            stream.write('/reports/junit/go-tests.xml\n/reports/coverage/index.html\n')
        run('/usr/bin/git', 'checkout', '-q', '--detach', commit)
        run('/usr/bin/git', 'fsck', '--strict', '--no-dangling')
        check_source()
        print(f'[ci-timing] offline_git_checkout_seconds={time.monotonic()-start:.3f}', file=sys.stderr)
        start = time.monotonic()
        run('/usr/bin/python3', '-IB', 'scripts/ci/nexus-deps.py', 'restore', timeout=650)
        import app_go_cache
        archives = app_go_cache.warm(work, deps)
        print(f'[ci-timing] restore_seconds={time.monotonic()-start:.3f} package_archives={archives}',
              file=sys.stderr)
    elif phase == 'compile':
        run('/bin/bash', GO / 'go-build.sh', timeout=1100)
    elif phase == 'test':
        run(*candidate, '--stage', 'Test', 'run', '--', '/bin/bash', GO / 'go-test.sh', timeout=1850)
    elif phase == 'contract':
        run(*candidate, '--stage', 'Fast Contract Test', 'run', '--', '/bin/bash', '-c', CONTRACT, timeout=1850)
    if phase != 'package':
        confirm_prior()
        return b.persist(target, snapshot(index + 1))

    artifact = b.checksum(work / x.APP)
    run('/bin/bash', GO / 'go-archive.sh', timeout=120)
    run(*candidate, 'manifest')
    confirm_prior()
    require(not x.git(work, 'status', '--porcelain') and b.checksum(generation / 'candidate-artifact') == artifact
            and b.checksum(work / x.RECEIPT) == dependency_pin, 'post-test artifact or dependency drift')
    generation.chmod(0o700)
    doc = x.export(work, generation / 'context-export', row, artifact)
    report = dict(schema='shiba-offline-compilation/v1', identity=row, source_pack_sha256=pack_pin,
                artifact_sha256=artifact, export_sha256=b.sha(b.encode(doc)),
                candidate_sha256=b.checksum(generation / 'candidate.json'), dependency_sha256=dependency_pin,
                package_sha256=doc['reports'][x.PACKAGE], release_authority=False)
    return b.persist(target, report)


if __name__ == '__main__':
    require(sys.flags.isolated and sys.dont_write_bytecode and not sys.flags.optimize
            and sys.version_info >= (3, 11) and len(sys.argv) == 2, 'isolated Python worker required')
    row = identity(os.environ)
    boundary()
    sys.path.insert(0, '/opt/shiba/isolated-builder')
    import export_context as exporter
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='app-prod-', dir=WORK.parents[1]) as home:
        digest = run_phase(exporter, WORK, row, os.environ['SOURCE_PACK_SHA256'],
                           os.environ['DEPENDENCY_RECEIPT_SHA256'], home, sys.argv[1],
                           os.environ.get('APP_PRIOR_SHA256', ''))
    print(f'[ci-timing] {sys.argv[1]}_seconds={time.monotonic()-start:.3f}', file=sys.stderr)
    print(digest)
