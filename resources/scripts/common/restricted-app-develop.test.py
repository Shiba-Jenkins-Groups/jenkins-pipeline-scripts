#!/usr/bin/env python3
"""Hermetic branch tests. No service startup, build, checkout or downloads."""
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
WORKER = HERE / 'restricted-develop.py'
APP = runpy.run_path(str(HERE / 'restricted-app-develop.py'))
JOB = APP['JOB']


class DailySource(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='shiba-daily-source-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = dict(JOB_NAME=JOB, GIT_BRANCH='develop', BRANCH_NAME='develop',
                        BUILD_NUMBER='169', GIT_COMMIT='1' * 40)

    def worker(self, **changes):
        return APP['worker_for']({**self.env, **changes}, WORKER)

    def test_reusable_source(self):
        for number, commit in [('1', 'f' * 40), ('98765', '9' * 40)]:
            worker = self.worker(BUILD_NUMBER=number, GIT_COMMIT=commit)
            self.assertEqual(worker.JOBS, (JOB,))
            self.assertEqual(worker.COMPILE_WORKSPACE, Path('/home/jenkins/agent/workspace/isolated-compile'))
        self.assertEqual(runpy.run_path(str(WORKER))['JOBS'], ('shiba-local-artifacts/restricted-source-qualification',))

    def test_other_route_refused(self):
        for key, value in [('JOB_NAME', 'shiba-local-artifacts/restricted-source-qualification'),
                           ('JOB_NAME', JOB.replace('develop', 'prod')), ('GIT_BRANCH', 'prod'),
                           ('BRANCH_NAME', 'prod'), ('GIT_COMMIT', 'HEAD'), ('BUILD_NUMBER', '0'),
                           ('CHANGE_ID', '1'), ('CHANGE_BRANCH', 'develop'), ('CHANGE_TARGET', 'develop'),
                           ('TAG_NAME', 'v1')]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.worker(**{key: value})

    def test_foreign_worker(self):
        source = self.root / 'worker.py'
        source.write_text("raise AssertionError('foreign source executed')\n")
        with self.assertRaisesRegex(ValueError, 'unreviewed'):
            APP['worker_for'](self.env, source)
        link = self.root / 'link.py'
        link.symlink_to(WORKER)
        with self.assertRaisesRegex(ValueError, 'unexpected'):
            APP['worker_for'](self.env, link)

    def test_bundle_bound_to_same_run(self):
        worker = self.worker()
        files = [self.root / name for name in ('.pipeline/source.pack', '.nexus-deps/bundle.tar',
                                              '.nexus-deps/receipt.json')]
        pack, bundle, receipt = files
        for file in files:
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(b'fixture')
        expected = dict(job=JOB, commit=self.env['GIT_COMMIT'], build_number=self.env['BUILD_NUMBER'],
                        schema=1, module_count=2, wheel_count=3, bundle_sha256=worker.digest(bundle),
                        inputs={name: worker.SDK_TOOLS.get(name, '4' * 64) for name in worker.LOCKS})
        receipt.write_text(json.dumps(expected))
        self.env.update(SOURCE_PACK_SHA256=worker.digest(pack), DEPENDENCY_RECEIPT_SHA256=worker.digest(receipt))
        self.assertEqual(worker.validate_receipt(self.env, self.root), expected)
        for key, value in [('GIT_COMMIT', 'c' * 40), ('BUILD_NUMBER', '170'), ('DEPENDENCY_RECEIPT_SHA256', '0' * 64),
                           ('SOURCE_PACK_SHA256', '1' * 64)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                worker.validate_receipt({**self.env, key: value}, self.root)
        bundle.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            worker.validate_receipt(self.env, self.root)

    def test_role_checks_precede_execution(self):
        worker = self.worker()
        for phase, node in [('semgrep', worker.NODE), ('build', worker.SCAN),
                            ('test', 'shiba-nexus-download'), ('archive', 'shiba-app-source-scm')]:
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, 'unexpected job or source'):
                worker.run_worker(self.root, {**self.env, 'NODE_NAME': node}, str(self.root), phase)

    def test_archive_preserves_version_and_no_release(self):
        worker = self.worker()
        worker.ROOT = self.root
        (self.root / 'reports').mkdir()
        result = dict(version='9.9.9', release_authority=False)
        worker.run_worker = lambda *_: result
        main = APP['main']
        with patch.dict(main.__globals__, worker_for=lambda *_: worker), patch.object(Path, 'cwd', return_value=self.root), \
                patch('sys.argv', ['fixture', 'archive']):
            (self.root / 'VERSION').write_text('9.9.8')
            with self.assertRaisesRegex(ValueError, 'source version'):
                main()
            (self.root / 'VERSION').write_text('9.9.9')
            main()
            report = self.root / 'reports/source-worker.json'
            self.assertEqual(json.loads(report.read_text()), result)
            with self.assertRaises(FileExistsError):
                main()


if __name__ == '__main__':
    unittest.main()
