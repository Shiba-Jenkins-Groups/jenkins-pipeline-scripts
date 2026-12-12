#!/usr/bin/env python3
"""Build one exact App source tree in the nonpublishing, offline develop lane."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

JOBS = ('shiba-local-artifacts/restricted-source-qualification',)
NODE = 'shiba-app-source-offline'
SCAN = 'shiba-app-sast-offline'
ROOT = Path('/home/jenkins/agent')
COMPILE_WORKSPACE = ROOT / 'workspace/isolated-compile'
LOCKS = ('go.mod', 'go.sum', 'scripts/ci/nexus-deps.py', 'scripts/lib/ci-go-toolchain.py',
         'scripts/ci/semgrep-requirements.txt')
SDK_TOOLS = {
    'scripts/ci/nexus-deps.py': 'bf605149007f60a832393b2cd339d01542ed5a5a7b6837e27605f7ce38b23685',
    'scripts/lib/ci-go-toolchain.py': 'ce36046ef821d894955acedebb8c0ac25536186aa368431da69e6640694016a1',
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(path):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1, 'unsafe file')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def boundary(env, work, phase):
    require(env['NODE_NAME'] == (SCAN if phase == 'semgrep' else NODE) and env['JOB_NAME'] in JOBS and
            re.fullmatch('[1-9][0-9]*', env['BUILD_NUMBER']) and
            re.fullmatch('[a-f0-9]{40}', env['GIT_COMMIT']) and
            re.fullmatch('[a-f0-9]{40}', env['SOURCE_TREE']) and
            env['WORKSPACE'] == str(work) and work.is_relative_to(ROOT / 'workspace')
            and (phase == 'semgrep' or work == COMPILE_WORKSPACE)
            and not any(env.get(k) for k in ['CHANGE_ID','CHANGE_BRANCH','CHANGE_TARGET','TAG_NAME']),
            'unexpected job or source')
    require(os.getuid() == 1000 and os.getgid() == 1000 and os.uname().machine == 'aarch64' and
            os.statvfs('/').f_flag & os.ST_RDONLY, 'unexpected worker identity')
    sensitive = re.compile(r'(^|_)(TOKEN|SECRET|PASSWORD|CREDENTIALS?|PRIVATE_KEY|SIGNING_KEY|SSH_AUTH_SOCK|'
                           r'DOCKER_HOST|DOCKER_CONTEXT|DOCKER_CONFIG|DOCKER_CERT_PATH|BUILDKIT_HOST|'
                           r'CONTAINER_HOST|KUBECONFIG)(_|$)')
    require(not any(sensitive.search(k.upper()) and v for k,v in env.items()), 'forbidden environment')
    require(not any(os.path.lexists(p) for p in ['/run/docker.sock','/var/run/docker.sock',
            '/run/containerd/containerd.sock','/run/buildkit/buildkitd.sock','/run/secrets',
            '/var/jenkins_home','/home/jenkins/.docker/config.json','/home/jenkins/.ssh',
            '/home/jenkins/.gnupg','/tmp/sdk-reader.conf']), 'forbidden mount')
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    require(status['NoNewPrivs'].strip() == '1' and all(int(status[k], 16) == 0
            for k in ('CapEff','CapPrm','CapBnd','CapAmb')), 'unexpected capabilities')
    routes = Path('/proc/net/route').read_text().splitlines()[1:]
    require(not any(line.split()[1] == '00000000' for line in routes), 'unexpected default route')
    require(not any(line.split()[-1] != 'lo' and line.split()[1] == '00'
            for line in Path('/proc/net/ipv6_route').read_text().splitlines()), 'unexpected IPv6 route')


def validate_receipt(env, work):
    pack, receipt, bundle = work/'.pipeline/source.pack', work/'.nexus-deps/receipt.json', work/'.nexus-deps/bundle.tar'
    require(0 < pack.stat().st_size <= 512*1024**2 and digest(pack) == env['SOURCE_PACK_SHA256'],
            'source pack identity mismatch')
    require(0 < receipt.stat().st_size <= 16384 and digest(receipt) == env['DEPENDENCY_RECEIPT_SHA256'],
            'receipt pin mismatch')
    data = json.loads(receipt.read_bytes())
    require(data['schema'] == 1 and data['job'] == env['JOB_NAME'] and data['commit'] == env['GIT_COMMIT']
            and data['build_number'] == env['BUILD_NUMBER'] and data['module_count'] > 0
            and data['wheel_count'] > 0 and set(data['inputs']) == set(LOCKS)
            and all(data['inputs'][p] == pin for p,pin in SDK_TOOLS.items()), 'wrong dependency identity')
    require(0 < bundle.stat().st_size <= 768*1024**2 and digest(bundle) == data['bundle_sha256'],
            'bundle digest mismatch')
    return data


def junit_summary(xml):
    cases = ET.fromstring(xml).findall('.//testcase')
    failed = sum(case.find('failure') is not None or case.find('error') is not None for case in cases)
    skipped = sum(case.find('skipped') is not None for case in cases)
    require(len(cases) > skipped and not failed, 'failed or empty tests')
    return dict(passed=len(cases)-skipped, skipped=skipped, failed=failed)


def verify_binary(stamp, commit):
    expected = {'vcs': 'git', 'vcs.revision': commit, 'vcs.modified': 'false',
                'GOOS': 'linux', 'GOARCH': 'arm64', 'CGO_ENABLED': '0'}
    found = {}
    for line in stamp.splitlines():
        parts = line.split('\t')
        if len(parts) == 3 and parts[:2] == ['', 'build']:
            key, _, value = parts[2].partition('=')
            if key in expected:
                require(key not in found, 'duplicate binary stamp')
                found[key] = value
    require(found == expected, 'unexpected binary stamp')
    return found


def run_worker(work, inputs, home, phase):
    boundary(inputs, work, phase)
    receipt = validate_receipt(inputs, work)
    commit = inputs['GIT_COMMIT']
    env = {k:inputs[k] for k in ['JOB_NAME','BUILD_NUMBER','GIT_COMMIT','WORKSPACE','NODE_NAME']}
    env.update(HOME=home, TMPDIR=home, GOTMPDIR=home, PATH='/usr/local/bin:/usr/bin:/bin',
               LANG='C.UTF-8', PYTHONDONTWRITEBYTECODE='1', GIT_BRANCH='develop', GIT_ALLOW_PROTOCOL='',
               GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
               GIT_NO_LAZY_FETCH='1', GIT_NO_REPLACE_OBJECTS='1', TEST_LEVEL='unit',
               DO_ARCHIVE_ARTIFACT_PUBLISH='false', DO_ARCHIVE_GIT_TAG='false',
               SHIBA_CI_NEXUS_OFFLINE='1', PIP_CONFIG_FILE='/dev/null')
    def run(*args, stdin=subprocess.DEVNULL, timeout=90):
        return subprocess.run(args, env=env, check=True, stdin=stdin, stdout=subprocess.PIPE,
                              timeout=timeout, umask=0o022).stdout

    fresh = phase in ('semgrep', 'build')
    if fresh:
        require({x.name for x in work.iterdir()} == {'.nexus-deps','.pipeline'}
                and {x.name for x in (work/'.nexus-deps').iterdir()} == {'bundle.tar','receipt.json'},
                'unclean workspace')
        run('git','init','-q','--template=')
        with (work/'.pipeline/source.pack').open('rb') as src:
            run('git','index-pack','--stdin',stdin=src)
        (work/'.git/shallow').write_text(commit+'\n')
        paths = set(run('git','ls-tree','--name-only',commit).decode().splitlines())
        require(not paths.intersection({'.pipeline','.ci-tools','.nexus-deps','.gobuild','source.pack','reports'}),
                'reserved path in source')
        run('git','checkout','-q','--detach',commit)
    run('git','fsck','--strict','--no-dangling')
    require(run('git','rev-parse','HEAD').decode().strip() == commit and
            run('git','rev-parse','HEAD^{tree}').decode().strip() == inputs['SOURCE_TREE']
            and not run('git','remote').strip(), 'untrusted source')
    require(all(digest(work/p) == v for p,v in receipt['inputs'].items()), 'lock mismatch')
    run('git','diff','--quiet','HEAD','--')
    if fresh:
        require(not run('git','status','--porcelain'), 'unexpected source changes')
        options = ['--wheels-only'] if phase == 'semgrep' else []
        run('/usr/bin/python3','-I','-B','scripts/ci/nexus-deps.py','restore',*options,timeout=650)
    if phase == 'semgrep':
        run('/bin/bash','scripts/ci/semgrep-source-scan.sh',timeout=510)
        report = work/'reports/semgrep'
        for filename in ('receipt.json','semgrep.json','semgrep.sarif'):
            digest(report/filename)
        summary = json.loads((report/'receipt.json').read_bytes())
        require(summary['source_commit'] == commit and summary['build_number'] == env['BUILD_NUMBER']
                and summary['files_scanned'] > 0 and summary['scanner'] == 'semgrep-ce'
                and summary['requirements_sha256'] == receipt['inputs']['scripts/ci/semgrep-requirements.txt']
                and summary['rules_sha256'] == digest(work/'scripts/ci/semgrep-rules.yml'), 'wrong scan')
        run('git','diff','--quiet','HEAD','--')
        return
    sdk = run('/bin/bash','-ec','''
        . ./go-pipeline.env
        [[ "$GOPROXY" == off && "$GOVCS" == "*:off" && "$GOENV" == off && "$GOTOOLCHAIN" == local ]]
        [[ "$GOMODCACHE" == "$WORKSPACE/.nexus-deps/local/gopath/pkg/mod" ]]
        [[ "$GOCACHE" == "$WORKSPACE/.nexus-deps/local/build-cache" && "$PIP_NO_INDEX" == 1 ]]
        [[ "$GO_BUILD_TAGS" == nodynamic && "$GO_TEST_PKGS" == ./internal/... ]]
        [[ "$GOMAXPROCS" == 2 && "$GOMEMLIMIT" == 1536MiB && "$GOFLAGS" == -p=2 ]]
        go version
    ''').decode().strip()
    require(re.fullmatch(r'go version go[0-9.]+ linux/arm64',sdk),'wrong SDK')
    binary, junit = work/'.gobuild/app', work/'reports/junit/go-tests.xml'
    if phase == 'build':
        require(not run('git','status','--porcelain'), 'unclean build inputs')
    if phase in ('test','archive'):
        require(digest(binary) == inputs['SOURCE_BINARY_SHA256'], 'wrong binary')
    if phase == 'archive':
        require(digest(junit) == inputs['SOURCE_JUNIT_SHA256'], 'wrong junit')
    print('Offline source '+phase, flush=True)
    run('/bin/bash','.pipeline/scripts/go/go-'+phase+'.sh',timeout=1050)
    run('git','diff','--quiet','HEAD','--')
    artifact = digest(binary)
    stamp = verify_binary(run('/bin/bash','-ec','. ./go-pipeline.env; go version -m .gobuild/app').decode(),commit)
    if phase == 'build':
        require(not run('git','status','--porcelain'), 'unclean build outputs')
        return
    require(artifact == inputs['SOURCE_BINARY_SHA256'], 'changed binary')
    junit_sha = digest(junit)
    stats = junit_summary(junit.read_bytes())
    if phase == 'test':
        return
    require(junit_sha == inputs['SOURCE_JUNIT_SHA256'], 'changed junit')
    manifest = dict(line.split('=',1) for line in (work/'.pipeline/build.env').read_text().splitlines())
    require(manifest['BRANCH'] == 'develop' and manifest['BUILD_NUMBER'] == inputs['BUILD_NUMBER']
            and manifest['NEXUS_ARTIFACT_URL'] == '' and re.fullmatch('[A-Za-z0-9_.-]+',manifest['ARTIFACT_NAME'])
            and manifest['ARTIFACT_LOCAL'] == '/tmp/'+manifest['ARTIFACT_NAME']
            and digest(Path(manifest['ARTIFACT_LOCAL'])) == artifact, 'unexpected package')
    Path(manifest['ARTIFACT_LOCAL']).unlink()
    return dict(schema=1,status='PASS',job=inputs['JOB_NAME'],build=inputs['BUILD_NUMBER'],commit=commit,
                tree=inputs['SOURCE_TREE'],source_pack_sha256=inputs['SOURCE_PACK_SHA256'],
                receipt_sha256=inputs['DEPENDENCY_RECEIPT_SHA256'],bundle_sha256=receipt['bundle_sha256'],
                node=NODE,sdk=sdk,go_proxy='off',workspace=str(work),binary_stamp=stamp,
                binary_sha256=artifact,binary_bytes=binary.stat().st_size,
                junit_sha256=junit_sha,tests=stats,version=manifest['APP_VERSION'],release_authority=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('semgrep','build','test','archive'))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT,prefix='offline-') as home:
        result = run_worker(Path.cwd(), os.environ, home, args.phase)
    if args.phase == 'archive':
        with Path('reports/source-worker.json').open('x') as stream:
            json.dump(result,stream,sort_keys=True)
            stream.write('\n')
