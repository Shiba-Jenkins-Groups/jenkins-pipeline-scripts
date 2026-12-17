"""Offline dispatch and cross-repository compile/export contract. No product build."""
import importlib.util
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('compiler', Path(__file__).with_name('isolated-app-build.py'))
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
builder = None
if __name__ == '__main__' and sys.argv[1:2] == ['--builder']:
    builder = Path(sys.argv[2]).resolve(strict=True)
    del sys.argv[1:3]


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.env = dict(NODE_NAME=worker.NODE, WORKSPACE=str(worker.WORK), JOB_NAME='shiba-go-ditch-api-project/prod',
                        BRANCH_NAME='prod', BUILD_NUMBER='21', GIT_COMMIT='a'*40, SOURCE_TREE='b'*40,
                        SOURCE_LIBRARY='c'*40, SOURCE_VERSION='1.2.3', SOURCE_RUN='d'*32)

    def test_prod(self):
        self.assertEqual(worker.identity(self.env)['build'], 21)

    def test_forbidden_dispatch(self):
        for key in ['NODE_NAME', 'WORKSPACE', 'JOB_NAME', 'BRANCH_NAME', 'BUILD_NUMBER', 'CHANGE_ID',
                    'HARBOR_PASS', 'RELEASE_SIGNING_KEY', 'DOCKER_HOST', 'BUILDKIT_HOST', 'HTTP_PROXY']:
            with self.subTest(key=key), self.assertRaises(ValueError):
                worker.identity(dict(self.env, **{key: 'other'}))

    @unittest.skipUnless(builder, 'cross-check requires the reviewed isolated-builder checkout')
    def test_compile_export(self):
        sys.path.insert(0, str(builder))
        self.addCleanup(sys.path.remove, str(builder))
        import test_export_context as fx
        b, x = fx.b, fx.x
        event = fx.Event('test_context')
        self.addCleanup(event.doCleanups)
        event.setUp()
        work = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='.app-compile-'))).resolve()
        (work / '.pipeline').mkdir()
        pack = work / '.pipeline/source.pack'
        commit = event.row['commit']
        ids = (commit + '\n' + event.git('rev-list', '--objects', '--no-object-names', 'HEAD^{tree}') + '\n')
        pack.write_bytes(subprocess.run(['/usr/bin/git', '-C', event.work, 'pack-objects', '--stdout', '--quiet'],
                        input=ids.encode(), capture_output=True, check=True, timeout=15,
                        env=dict(PATH='/usr/bin:/bin', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                                 GIT_ALLOW_PROTOCOL='')).stdout)
        (work / '.nexus-deps').mkdir()
        bundle = work / '.nexus-deps/bundle.tar'
        bundle.write_bytes(b'synthetic offline fixture')
        receipt = work / x.RECEIPT
        receipt.write_bytes(b.encode(dict(event.deps, bundle_sha256=b.checksum(bundle))))
        steps = []
        real = subprocess.run

        def fixture(args, **kwargs):
            if args[0] == '/usr/bin/git':
                return real(args, **kwargs)
            env = kwargs['env']
            self.assertEqual((env['DO_ARCHIVE_ARTIFACT_PUBLISH'], env['DO_ARCHIVE_GIT_TAG'],
                              env['SHIBA_CI_NEXUS_OFFLINE'], env['TEST_LEVEL']), ('false','false','1','coverage'))
            self.assertEqual(kwargs['cwd'], work)
            self.assertEqual(kwargs['umask'], 0o022)
            self.assertEqual(env['RELEASE_CANDIDATE_MODE'], 'controlled-compose-v2')
            self.assertIn(args[0], ['/bin/bash', '/usr/bin/python3'])
            if '--stage' in args:
                key = {'Test':'test','Fast Contract Test':'contract'}[args[4]]
                reports = work / '.pipeline/candidate-stages'
                reports.mkdir(exist_ok=True)
                (reports / (key+'.json')).write_bytes(b.encode(dict(stage=args[4],complete=True)))
                (reports / (key+'.log')).write_bytes(b'PASS')
            if args[-1] == 'restore':
                (work / '.nexus-deps/offline.env').write_bytes(b'offline')
                with (work / '.git/info/exclude').open('a') as stream:
                    stream.write('/coverage.out\n')
                steps.append('restore')
            elif args[-1] == worker.GO / 'go-build.sh':
                shutil.copytree(event.work / '.gobuild', work / '.gobuild')
                steps.append('build')
            elif args[-1] == worker.GO / 'go-test.sh':
                self.assertEqual(args[4], 'Test')
                report = work / 'reports/junit/go-tests.xml'
                report.parent.mkdir(parents=True)
                report.write_bytes(b'fixture')
                coverage = work / 'reports/coverage/index.html'
                coverage.parent.mkdir()
                coverage.write_bytes(b'<html></html>')
                unexpected = coverage.with_name('other.html')
                unexpected.write_bytes(b'not a generated report')
                self.assertIn(b'reports/coverage/other.html', x.git(work, 'status', '--porcelain', '-uall'))
                unexpected.unlink()
                self.assertEqual(x.git(work, 'status', '--porcelain'), b'')
                (work / 'coverage.out').write_bytes(b'mode: set\n')
                steps.append('test')
            elif args[-1] == worker.CONTRACT:
                self.assertEqual(args[4], 'Fast Contract Test')
                self.assertIn('bash tests/service-control-artifact.sh --ci', args[-1])
                shutil.copytree(event.work / 'dist', work / 'dist')
                steps.append('contract')
            elif args[-1] == worker.GO / 'go-archive.sh':
                shutil.copyfile(event.work / x.PACKAGE, work / x.PACKAGE)
                steps.append('archive')
            else:
                self.assertEqual(args[-1], 'manifest')
                shutil.copyfile(work / x.APP, work / '.pipeline/candidate-artifact')
                (work / '.pipeline/candidate.json').write_bytes(b'candidate')
                steps.append('manifest')

        with patch.object(worker, 'TOOLS', {k: b.sha(b'lock\n') for k in worker.TOOLS}), \
             patch.object(worker.subprocess, 'run', side_effect=fixture), \
             patch('app_go_cache.warm', return_value=0), \
             patch('socket.socket', side_effect=AssertionError('unexpected network')):
            def step(phase, previous='', pin=b.checksum(pack)):
                return worker.run_phase(x, work, event.row, pin, b.checksum(receipt), str(work), phase, previous)

            with self.assertRaises(ValueError):
                step('prepare', pin='f'*64)
            self.assertFalse((work / '.git').exists())
            previous = step('prepare')
            for phase in worker.PHASES[1:]:
                with self.assertRaises(ValueError):
                    step(phase, '0'*64)
                if phase == 'test':
                    binary = work / x.APP
                    original = binary.read_bytes()
                    binary.write_bytes(b'changed')
                    with self.assertRaises(ValueError):
                        step(phase, previous)
                    binary.write_bytes(original)
                before = previous
                previous = step(phase, before)
                with self.assertRaises(ValueError):
                    step(phase, before)
            path = work / '.pipeline/compilation.json'
            self.assertEqual(previous, b.checksum(path))
            result = b.document(path.read_bytes())
        self.assertEqual(steps, ['restore', 'build', 'test', 'contract', 'archive', 'manifest'])
        content = work / '.pipeline/context-export/export.json'
        self.assertFalse(result['release_authority'])
        self.assertEqual(result['export_sha256'], b.checksum(content))
        self.assertEqual(result['artifact_sha256'], event.sha)
        self.assertEqual(len(b.document(content.read_bytes())['files']), 14)


if __name__ == '__main__':
    unittest.main()
