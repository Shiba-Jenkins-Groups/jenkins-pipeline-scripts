#!/usr/bin/env python3
"""Offline deployment contracts; Docker, network and source execution are fakes."""
import copy
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("deploy_runner", Path(__file__).with_name("release-deploy.py"))
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class Deployment(unittest.TestCase):
    def setUp(self):
        # These owner contracts never inspect the actual host installation.
        self.binding_patch = patch.object(runner, 'begin_app_binding', return_value=None)
        self.binding_begin = self.binding_patch.start()
        self.addCleanup(self.binding_patch.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.real_final_identity = runner.final_identity
        (self.root / '.env.prod').touch()
        (self.root / 'data/db/app').mkdir(parents=True)
        (self.root / 'state').mkdir()
        self.key = b'offline-only-receipt-test-key-00000'
        self.now = dt.datetime.now(dt.timezone.utc)
        self.commit, self.digest = 'b' * 40, 'sha256:' + 'c' * 64
        self.product = runner.gate.PRODUCT
        promotion = {'kind': 'promotion', 'status': 'MERGED', 'product': self.product,
                     'source_commit': 'a' * 40, 'merge_commit': self.commit, 'version': '1.0.32',
                     'develop_job': self.product + '/develop'}
        self.request = {'schema_version': 2, 'kind': 'deployment', 'product': self.product,
                        'commit': self.commit, 'version': '1.0.32', 'digest': self.digest,
                        'image': f'localhost:9290/{self.product}/prod/1.0.32@{self.digest}',
                        'prod_job': self.product + '/prod', 'prod_build': 103,
                        'decision': {'decision': 'PASS'}, 'created_at': self.now.isoformat(),
                        'expires_at': (self.now + dt.timedelta(minutes=15)).isoformat(),
                        'promotion': runner.control.sign(promotion, self.key)}
        self.request['evidence_sha256'] = 'e' * 64
        self.request['finalization'] = runner.control.sign({'kind': 'finalization', 'status': 'SUCCESS', 'product': self.product,
            'commit': self.commit, 'digest': self.digest, 'version': '1.0.32', 'evidence_sha256': 'e' * 64}, self.key)
        self.container = {'Id': 'fake-container', 'Image': 'sha256:fake-image-id',
            'Config': {'Labels': {'com.docker.compose.project': runner.PROJECT, 'com.docker.compose.service': 'app'},
                       'Env': ['APP_ENV=prod', 'STORAGE_BUCKET=shiba-prod', 'APP_VERSION=1.0.32', 'BRANCH=prod']},
            'State': {'Running': True, 'Health': {'Status': 'healthy'}},
            'Mounts': [{'Type': 'bind', 'RW': True, 'Destination': runner.DB_DESTINATION,
                        'Source': str(self.root / 'data/db/app')}],
            'NetworkSettings': {'Ports': {'8090/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '8090'}]}}}
        self.image = {'Id': self.container['Image'], 'RepoDigests': [self.request['image']],
            'Config': {'Labels': {'org.opencontainers.image.revision': self.commit, 'app.version': '1.0.32',
                                 'app.branch': 'prod', 'app.name': self.product}}}

    def signed(self):
        return runner.control.sign(self.request, self.key)

    def test_valid_request_requires_matching_nested_promotion(self):
        self.assertEqual(runner.request_identity(self.signed(), self.key, self.now)['commit'], self.commit)
        self.request['promotion']['payload']['merge_commit'] = 'f' * 40
        with self.assertRaises(ValueError):
            runner.request_identity(self.signed(), self.key, self.now)

    def test_tampered_request_blocks(self):
        signed = self.signed()
        signed['payload']['version'] = '1.0.33'
        with self.assertRaises(ValueError):
            runner.request_identity(signed, self.key, self.now)

    def test_missing_failed_or_mismatched_finalization_blocks(self):
        for field, value in [('status', 'FAILED'), ('commit', 'f' * 40), ('evidence_sha256', '0' * 64)]:
            final = dict(self.request['finalization']['payload'], **{field: value})
            signed = runner.control.sign(dict(self.request, finalization=runner.control.sign(final, self.key)), self.key)
            with self.subTest(field=field), self.assertRaises(ValueError):
                runner.request_identity(signed, self.key, self.now)
        old = runner.control.sign(dict(self.request, schema_version=1), self.key)
        with self.assertRaises(ValueError): runner.request_identity(old, self.key, self.now)

    def test_expired_future_and_overlong_handoff_block(self):
        for now in [self.now - dt.timedelta(seconds=1), self.now + dt.timedelta(minutes=15)]:
            with self.subTest(now=now), self.assertRaises(ValueError):
                runner.request_identity(self.signed(), self.key, now)
        self.request['expires_at'] = (self.now + dt.timedelta(hours=1)).isoformat()
        with self.assertRaises(ValueError):
            runner.request_identity(self.signed(), self.key, self.now)

    def test_wrong_repo_tag_only_dev_job_and_missing_decision_block(self):
        original = copy.deepcopy(self.request)
        for field, value in [('image', 'registry.invalid/app@' + self.digest), ('image', 'app:latest'),
                             ('prod_job', self.product + '/develop'), ('prod_build', True),
                             ('decision', {'decision': 'NEEDS_APPROVAL'})]:
            self.request = dict(original, **{field: value})
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                runner.request_identity(self.signed(), self.key, self.now)

    def test_owner_classification_rejects_missing_ambiguous_stopped_wrong_mount(self):
        self.assertEqual(runner.target_container([self.container], self.root)['Id'], 'fake-container')
        for containers in [[], [self.container, self.container]]:
            with self.assertRaises(ValueError):
                runner.target_container(containers, self.root)
        self.container['State']['Running'] = False
        with self.assertRaises(ValueError):
            runner.target_container([self.container], self.root)
        self.container['State']['Running'] = True
        self.container['Mounts'][0]['Source'] = str(self.root / 'data/db/dev')
        with self.assertRaises(ValueError):
            runner.target_container([self.container], self.root)

    def test_other_active_container_mounting_parent_blocks(self):
        other = copy.deepcopy(self.container)
        other['Id'] = 'other'
        other['Config']['Labels'] = {}
        other['Mounts'][0]['Source'] = str(self.root / 'data')
        with self.assertRaises(ValueError):
            runner.target_container([self.container, other], self.root)

    def test_host_open_fds_and_inventory_errors_fail_closed(self):
        for rc, out, err in [(0, 'p123\ncsqlite3\n', ''), (1, '', 'permission denied'), (2, '', '')]:
            with patch.object(runner.subprocess, 'run', return_value=types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)):
                with self.assertRaises(ValueError):
                    runner.no_host_writer(self.root)
        with patch.object(runner.subprocess, 'run', return_value=types.SimpleNamespace(returncode=1, stdout='', stderr='')):
            runner.no_host_writer(self.root)

    def test_docker_vm_file_descriptors_are_the_validated_owner_domain(self):
        allowed = '/Applications/Docker.app/Contents/MacOS/com.docker.backend services\n'
        def process(command, **kwargs):
            if command[0] == 'lsof':
                return types.SimpleNamespace(returncode=0, stdout='p123\nccom.docke\n', stderr='')
            return types.SimpleNamespace(returncode=0, stdout=allowed, stderr='')
        with patch.object(runner.subprocess, 'run', side_effect=process):
            runner.no_host_writer(self.root)

    def test_image_commit_version_branch_and_digest_are_required(self):
        with patch.object(runner, 'docker_json', return_value=[self.image]):
            self.assertEqual(runner.image_identity(self.request), self.container['Image'])
        for field in ['org.opencontainers.image.revision', 'app.version', 'app.branch', 'app.name']:
            image = copy.deepcopy(self.image)
            image['Config']['Labels'][field] = 'wrong'
            with patch.object(runner, 'docker_json', return_value=[image]), self.assertRaises(ValueError):
                runner.image_identity(self.request)
        self.image['RepoDigests'] = []
        with patch.object(runner, 'docker_json', return_value=[self.image]), self.assertRaises(ValueError):
            runner.image_identity(self.request)

    def test_final_verification_needs_actual_image_version_health_and_port(self):
        for key, value in [('Image', 'old'), ('State', {'Running': True, 'Health': {'Status': 'starting'}}),
                           ('NetworkSettings', {'Ports': {'8090/tcp': [{'HostIp': '0.0.0.0', 'HostPort': '8090'}]}})]:
            container = dict(self.container, **{key: value})
            with patch.object(runner, 'containers', return_value=[container]), \
                 patch.object(runner, 'image_identity', return_value=self.container['Image']), self.assertRaises(ValueError):
                runner.final_identity(self.request, self.container['Image'], self.root)

    def test_static_candidate_has_no_health_claim_and_final_verification_pins_container(self):
        self.container['Id'] = '1' * 64
        self.container['State']['Health']['Status'] = 'starting'
        image_id = self.container['Image']
        with patch.object(runner, 'containers', return_value=[self.container]), \
             patch.object(runner, 'image_identity', return_value=image_id), \
             patch.object(runner.urllib.request, 'urlopen') as heartbeat:
            observed = runner.final_identity(self.request, image_id, self.root, require_health=False)
            self.assertEqual(observed['container_id'], self.container['Id'])
            self.assertNotIn('heartbeat', observed)
            self.container['State']['Health']['Status'] = 'healthy'
            with self.assertRaisesRegex(ValueError, 'container changed'):
                runner.final_identity(self.request, image_id, self.root, expected_container='2' * 64)
            heartbeat.assert_not_called()

    def test_phase_opt_in_reads_only_regular_exact_signed_source_marker(self):
        path = runner.DEPLOY_CONTRACT_PATH
        entry = f"100644 blob {'7' * 40}\t{path}"
        with patch.object(runner.control, 'git', return_value='') as git, patch.object(runner.subprocess, 'run') as show:
            self.assertFalse(runner.uses_owner_startup_contract(self.root, self.commit))
            git.assert_called_once_with(self.root, 'ls-tree', self.commit, '--', path)
            show.assert_not_called()
            git.return_value = entry.replace('100644', '120000')
            with self.assertRaisesRegex(ValueError, 'invalid signed deployment contract'):
                runner.uses_owner_startup_contract(self.root, self.commit)
            git.return_value = entry
            marker = (runner.OWNER_STARTUP_CONTRACT + '\n').encode()
            show.return_value = types.SimpleNamespace(returncode=0, stdout=marker)
            self.assertTrue(runner.uses_owner_startup_contract(self.root, self.commit))
            show.assert_called_once_with(['git', 'show', f'{self.commit}:{path}'], cwd=self.root,
                                         capture_output=True, timeout=15)
            for changed in (marker.rstrip(), marker + b'\n'):
                show.return_value.stdout = changed
                with self.assertRaisesRegex(ValueError, 'unsupported signed deployment contract'):
                    runner.uses_owner_startup_contract(self.root, self.commit)

    def execution_patches(self, rc=0, head=None):
        def git(source, *args):
            if args[0] == 'remote':
                return runner.control.REMOTE
            if args[0] == 'rev-parse':
                return self.commit
            return ''
        patches = [patch.object(runner.sys, 'platform', 'darwin'), patch.object(runner.control, 'git', side_effect=git),
            patch.object(runner.control, 'heads', return_value=('a' * 40, head or self.commit)),
            patch.object(runner, 'run', return_value='fake-engine'), patch.object(runner, 'containers', return_value=[self.container]),
            patch.object(runner, 'no_host_writer'), patch.object(runner, 'image_identity', return_value=self.image['Id']),
            patch.object(runner, 'final_identity', return_value={'commit': self.commit, 'digest': self.digest}),
            patch.object(runner.subprocess, 'run', return_value=types.SimpleNamespace(returncode=rc))]
        mocks = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        return mocks[-1]

    def execute(self, output='receipt.json'):
        return runner.execute(self.signed(), self.key, self.root, self.root, runner.control.State(self.root / 'state'),
                              'fake-engine', self.now, self.root / output)

    def test_success_receipt_and_duplicate_never_redeploys(self):
        process = self.execution_patches()
        with patch.dict(runner.os.environ, {'SHIBA_DEPLOY_PHASE': 'finalize', 'SHIBA_DEPLOY_EXPECTED_CONTAINER': 'inherited'}):
            receipt = self.execute()
        self.assertEqual(runner.control.verify(receipt, self.key)['status'], 'SUCCESS')
        kwargs = process.call_args.kwargs
        self.assertTrue(kwargs['pass_fds'])
        self.assertEqual(kwargs['env']['SHIBA_EXPECTED_COMMIT'], self.commit)
        self.assertNotIn('SHIBA_DEPLOY_PHASE', kwargs['env'])
        self.assertNotIn('SHIBA_DEPLOY_EXPECTED_CONTAINER', kwargs['env'])
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.execute('again.json')
        self.assertEqual(process.call_count, 1)

    def test_wrong_preload_signature_stops_before_claim_and_binding(self):
        process = self.execution_patches()
        state = runner.control.State(self.root / 'state')
        with self.assertRaisesRegex(ValueError, 'invalid receipt signature'):
            runner.execute(self.signed(), self.key, self.root, self.root, state, 'fake-engine', self.now,
                           self.root / 'receipt.json', preload=runner.control.sign({}, b'x' * 32))
        self.assertFalse(state.exists(self.commit))
        self.binding_begin.assert_not_called()
        process.assert_not_called()

    def test_deployment_records_verified_preload_evidence(self):
        self.image['Id'] = 'sha256:' + 'f' * 64
        self.request['library_revision'] = 'd' * 40
        prior = {'image_id': self.container['Image']}
        signed = self.signed()
        proof = runner.control.sign(dict(
            schema_version=1, kind='owner-image-preload', status='SUCCESS', action='pulled',
            product=self.product, target_engine_id='fake-engine', library_revision=self.request['library_revision'],
            request_sha256=hashlib.sha256(runner.gate.canonical(signed)).hexdigest(),
            image=self.request['image'], image_id=self.image['Id'], previous=prior,
            verified_at=self.now.isoformat()), self.key)
        process = self.execution_patches()
        with patch.object(runner, 'retained_image', return_value=prior) as verify_old:
            signed_result = runner.execute(signed, self.key, self.root, self.root,
                runner.control.State(self.root / 'state'), 'fake-engine', self.now, self.root / 'receipt.json',
                preload=proof)
        result = runner.control.verify(signed_result, self.key)
        self.assertEqual(result['image_preload_sha256'], hashlib.sha256(runner.gate.canonical(proof)).hexdigest())
        self.assertEqual(result['status'], 'SUCCESS')
        self.assertFalse(result['automatic_rollback'])
        verify_old.assert_called_once()
        process.assert_called_once()

    def test_busy_native_binding_blocks_before_claim_or_container_mutation(self):
        process = self.execution_patches()
        self.binding_begin.side_effect = ValueError('binding resource busy')
        with self.assertRaisesRegex(ValueError, 'binding resource busy'):
            self.execute()
        process.assert_not_called()
        self.assertFalse(list((self.root / 'state').glob('*.json')))

    def test_native_binding_descriptors_span_deploy_and_finish_before_success(self):
        process = self.execution_patches()
        binding = Mock()
        binding.env_for_deploy.side_effect = lambda env: dict(env, SHIBA_BINDING_TEST_LEASE='bound')
        binding.pass_fds.return_value = (123, 456)
        binding.finish.return_value = {'state': 'committed', 'app_only': True}
        self.binding_begin.return_value = binding
        receipt = self.execute()
        self.assertEqual(process.call_args.kwargs['pass_fds'], (123, 456))
        self.assertEqual(process.call_args.kwargs['env']['SHIBA_BINDING_TEST_LEASE'], 'bound')
        binding.finish.assert_called_once_with({'commit': self.commit, 'digest': self.digest})
        binding.close.assert_called_once_with()
        self.assertEqual(runner.control.verify(receipt, self.key)['app_binding']['state'], 'committed')

    def phased_execution(self):
        process = self.execution_patches()
        self.container['Image'] = 'sha256:' + '2' * 64
        opted_in = patch.object(runner, 'uses_owner_startup_contract', return_value=True)
        opted_in.start()
        self.addCleanup(opted_in.stop)
        binding = Mock()
        binding.env_for_deploy.side_effect = [
            {"SHIBA_TEST_LEASE": "before"}, {"SHIBA_TEST_LEASE": "provisional"}, {"SHIBA_TEST_LEASE": "confirmed"},
        ]
        binding.pass_fds.side_effect = [(123, 456), (123, 789), (123, 789)]
        binding.activate_provisional.return_value = {'state': 'app-awaiting-health'}
        def finish(observed, *, persist):
            persist()
            return {'state': 'committed'}
        binding.finish.side_effect = finish
        self.binding_begin.return_value = binding
        candidate = {'container_id': '1' * 64, 'image_id': self.image['Id'], 'commit': self.commit,
                     'digest': self.digest, 'compose_project': runner.PROJECT, 'version': self.request['version']}
        observed = dict(candidate, heartbeat=200)
        runner.final_identity.side_effect = [candidate, observed]
        return process, binding, candidate, observed

    def test_phases_hold_locks_publish_provisional_claim_and_finish_exact_candidate(self):
        process, binding, candidate, observed = self.phased_execution()
        state = runner.control.State(self.root / 'state')

        def deploy(command, **kwargs):
            claim = runner.control.verify(state.read(self.commit), self.key)
            phase = kwargs['env']['SHIBA_DEPLOY_PHASE']
            self.assertEqual(claim['deployment_phase'], phase)
            self.assertEqual(claim['status'], 'CLAIMED')
            self.assertEqual(command[-1], self.request['image'])
            for path in (self.root / 'data/locks/prod.lock', self.root / 'state/promotion.lock'):
                fd = os.open(path, os.O_RDWR)
                try:
                    with self.assertRaises(BlockingIOError):
                        runner.fcntl.flock(fd, runner.fcntl.LOCK_EX | runner.fcntl.LOCK_NB)
                finally:
                    os.close(fd)
            if phase == 'bootstrap':
                self.assertEqual(kwargs['pass_fds'], (123, 456))
                self.assertEqual(kwargs['env']['SHIBA_TEST_LEASE'], 'before')
                self.assertNotIn('SHIBA_DEPLOY_EXPECTED_CONTAINER', kwargs['env'])
                binding.activate_provisional.assert_not_called()
            else:
                self.assertEqual(kwargs['pass_fds'], (123, 789))
                self.assertEqual(kwargs['env']['SHIBA_TEST_LEASE'], 'provisional' if phase == 'finalize' else 'confirmed')
                self.assertEqual(kwargs['env']['SHIBA_DEPLOY_EXPECTED_CONTAINER'], candidate['container_id'])
                self.assertEqual(claim['bootstrap_candidate'], candidate)
                self.assertEqual(claim['provisional_app_binding']['state'], 'app-awaiting-health')
                binding.activate_provisional.assert_called_once_with(candidate)
                if phase == 'finalize':
                    binding.finish.assert_not_called()
                else:
                    self.assertEqual(phase, 'commit')
                    self.assertEqual(binding.finish.call_args.args, (observed,))
            return types.SimpleNamespace(returncode=0)

        process.side_effect = deploy
        result = runner.control.verify(self.execute(), self.key)
        self.assertEqual(result['status'], 'SUCCESS')
        self.assertEqual(result['deployment_phase'], 'complete')
        self.assertEqual(result['observed'], observed)
        self.assertEqual([call.kwargs for call in runner.final_identity.call_args_list],
                         [{'require_health': False}, {'expected_container': candidate['container_id']}])
        binding.finish.assert_called_once()
        self.assertEqual(binding.finish.call_args.args, (observed,))
        binding.close.assert_called_once_with()
        self.assertEqual(process.call_count, 3)

    def test_failed_finalize_keeps_signed_provisional_evidence_and_stops(self):
        process, binding, candidate, _ = self.phased_execution()
        process.side_effect = [types.SimpleNamespace(returncode=0), types.SimpleNamespace(returncode=1)]
        with self.assertRaisesRegex(ValueError, 'no automatic rollback'):
            self.execute()
        signed = json.loads((self.root / 'receipt.json').read_bytes())
        result = runner.control.verify(signed, self.key)
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(result['deployment_phase'], 'finalize')
        self.assertEqual(result['bootstrap_candidate'], candidate)
        self.assertIn('provisional_app_binding', result)
        self.assertNotIn('observed', result)
        binding.finish.assert_not_called()
        binding.close.assert_called_once_with()
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.execute('replay.json')
        self.assertEqual(process.call_count, 2)

    def test_opted_in_source_cannot_deploy_without_a_managed_binding(self):
        process, _, _, _ = self.phased_execution()
        self.binding_begin.return_value = None
        with self.assertRaisesRegex(ValueError, 'requires managed App binding'):
            self.execute()
        process.assert_not_called()
        self.assertFalse(list((self.root / 'state').glob('*.json')))

    def test_already_active_phased_image_never_pauses_owner_or_claims(self):
        process, _, _, _ = self.phased_execution()
        self.container['Image'] = self.image['Id']
        with self.assertRaisesRegex(ValueError, 'already active'):
            self.execute()
        self.binding_begin.assert_not_called()
        process.assert_not_called()
        self.assertFalse(list((self.root / 'state').glob('*.json')))

    def test_unchanged_bootstrap_container_never_binds_or_finalizes(self):
        process, binding, candidate, _ = self.phased_execution()
        self.container['Id'] = candidate['container_id']
        with self.assertRaisesRegex(ValueError, 'did not replace the previous App container'):
            self.execute()
        signed = json.loads((self.root / 'receipt.json').read_bytes())
        result = runner.control.verify(signed, self.key)
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(result['bootstrap_candidate'], candidate)
        binding.activate_provisional.assert_not_called()
        process.assert_called_once()

    def rollback_review_fixture(self):
        self.image['Id'] = 'sha256:' + '3' * 64
        process, binding, candidate, _ = self.phased_execution()
        previous_id = '2' * 64
        self.container['Id'] = previous_id
        binding.activate_provisional.return_value = {
            'kind': 'active-app-binding', 'status': 'provisional', 'transaction_id': '4' * 32,
            'binding_committed': True, 'admission_released': False, 'container_id': candidate['container_id'],
            'image_id': candidate['image_id'],
        }
        backup_path = self.root / 'data/backups/prod-predeploy/prod-predeploy-20261212-112233.db'
        backup_path.parent.mkdir(parents=True)

        def deploy(_command, **kwargs):
            if kwargs['env']['SHIBA_DEPLOY_PHASE'] == 'bootstrap':
                backup_path.write_bytes(b'synthetic exported snapshot')
                return types.SimpleNamespace(returncode=0)
            return types.SimpleNamespace(returncode=1)

        process.side_effect = deploy
        with self.assertRaisesRegex(ValueError, 'no automatic rollback'):
            self.execute()
        failed = json.loads((self.root / 'receipt.json').read_bytes())
        previous = {'schema_version': 1, 'kind': 'runtime-deployment', 'product': self.product,
                    'status': 'SUCCESS', 'automatic_rollback': False, 'commit': '8' * 40, 'digest': 'sha256:' + '8' * 64,
                    'version': '1.0.31', 'started_at': (self.now - dt.timedelta(minutes=2)).isoformat(),
                    'finished_at': (self.now - dt.timedelta(minutes=1)).isoformat()}
        previous['observed'] = {name: previous[name] for name in ('commit', 'digest', 'version')}
        previous['observed'].update(container_id=previous_id, image_id=self.container['Image'],
                                    compose_project=runner.PROJECT, heartbeat=200)
        old_request = copy.deepcopy(self.request)
        old_request.update({name: previous[name] for name in ('commit', 'digest', 'version')})
        old_request.update(image=f"localhost:9290/{self.product}/prod/{old_request['version']}@{old_request['digest']}",
                           created_at=(self.now - dt.timedelta(minutes=3)).isoformat(),
                           expires_at=(self.now + dt.timedelta(minutes=11)).isoformat())
        promotion = dict(old_request['promotion']['payload'], merge_commit=old_request['commit'], version=old_request['version'])
        finalization = dict(old_request['finalization']['payload'], **{name: old_request[name] for name in ('commit', 'digest', 'version')})
        old_request.update(promotion=runner.control.sign(promotion, self.key), finalization=runner.control.sign(finalization, self.key))
        signed_old_request = runner.control.sign(old_request, self.key)
        previous['request_sha256'] = hashlib.sha256(runner.gate.canonical(signed_old_request)).hexdigest()
        now = dt.datetime.now(dt.timezone.utc)
        review = {'schema_version': 1, 'kind': runner.ROLLBACK_REVIEW, 'product': self.product,
                  'authorized_by': 'isolated operator', 'created_at': now.isoformat(),
                  'expires_at': (now + dt.timedelta(minutes=5)).isoformat(), 'failed_receipt': failed,
                  'previous_receipt': runner.control.sign(previous, self.key),
                  'migration': {'disposition': 'prior-image-compatible', 'evidence_sha256': 'a' * 64},
                  'writer': {'engine_id': 'fake-engine', 'container_id': candidate['container_id'],
                             'status': 'exclusive-candidate', 'evidence_sha256': 'b' * 64},
                  'backup': {'path': str(backup_path), 'sha256': hashlib.sha256(backup_path.read_bytes()).hexdigest(),
                             'verification_evidence_sha256': 'c' * 64}}
        return process, candidate, previous, signed_old_request, review, now

    def test_failed_provisional_rollback_review_binds_prior_runtime_backup_migration_and_writer(self):
        process, candidate, previous, _, review, now = self.rollback_review_fixture()
        backup_path = Path(review['backup']['path'])
        key_file, request_file, output_file = [self.root / name for name in ('key', 'review.json', 'qualification.json')]
        key_file.write_bytes(self.key)
        request_file.write_bytes(runner.gate.canonical(runner.control.sign(review, self.key)))
        with patch.object(runner.sys, 'argv', ['release-deploy.py', 'qualify-rollback', '--request', str(request_file),
                                               '--key-file', str(key_file), '--output', str(output_file)]):
            self.assertEqual(runner.main(), 0)
        result = runner.control.verify(json.loads(output_file.read_bytes()), self.key)
        self.assertEqual(result['status'], 'REVIEW_QUALIFIED')
        self.assertFalse(result['runtime_changed'])
        self.assertEqual(result['previous'], previous['observed'])
        self.assertEqual(result['candidate'], candidate)
        self.assertEqual(result['transaction_id'], '4' * 32)
        cases = [('migration', 'disposition', 'incompatible', 'migration compatibility'),
                 ('writer', 'status', 'unknown', 'exclusive writer'),
                 ('writer', 'engine_id', 'foreign-docker', 'exclusive writer')]
        for section, field, value, reason in cases:
            wrong = copy.deepcopy(review)
            wrong[section][field] = value
            with self.subTest(section=section, field=field), self.assertRaisesRegex(ValueError, reason):
                runner.qualify_provisional_rollback(runner.control.sign(wrong, self.key), self.key, now)
        with self.assertRaisesRegex(ValueError, 'expired phased rollback review'):
            runner.qualify_provisional_rollback(runner.control.sign(review, self.key), self.key, now + dt.timedelta(minutes=5))
        backup_path.write_bytes(b'changed snapshot')
        with self.assertRaisesRegex(ValueError, 'reviewed rollback backup changed'):
            runner.qualify_provisional_rollback(runner.control.sign(review, self.key), self.key, now)
        self.assertEqual(runner.control.State(self.root / 'state').read(self.commit), review['failed_receipt'])
        self.assertEqual(process.call_count, 2)

    def rollback_executor_fixture(self):
        process, candidate, previous, signed_old_request, review, now = self.rollback_review_fixture()
        state = runner.control.State(self.root / 'state')
        state.root.chmod(0o700)
        state.write(previous['commit'], review['previous_receipt'])
        old_request = signed_old_request['payload']
        env_file = self.root / '.env.prod'
        original_env = f"STORAGE_BUCKET=shiba-prod\nAPP_IMAGE={old_request['image']}\n"
        env_file.write_text(original_env)
        grant = {'schema_version': 1, 'kind': runner.ROLLBACK_EXECUTION, 'product': self.product,
                 'created_at': now.isoformat(), 'expires_at': review['expires_at'], 'authorized_by': review['authorized_by'],
                 'operation_id': '12345678-1234-4abc-8abc-123456789abc', 'library_revision': '5' * 40,
                 'source_commit': candidate['commit'], 'runtime_root': str(self.root), 'state_directory': str(state.root),
                 'engine_id': 'fake-engine', 'holder': {'pid': 321, 'kernel_path': '/fixture/new-owner',
                                                       'binary_sha256': '7' * 64, 'uid_start': f'{os.getuid()} fixture'},
                 'owner': {'snapshot_id': '6' * 64, 'binary_sha256': '9' * 64}, 'binding_evidence': {'owner.json': 'a' * 64},
                 'rollback_review': runner.control.sign(review, self.key), 'previous_request': signed_old_request}
        inventory = [copy.deepcopy(self.container)]
        inventory[0].update(Id=candidate['container_id'], Image=candidate['image_id'],
                            State={'Status': 'restarting', 'Running': True, 'Restarting': True, 'Paused': False})
        restored_id = '7' * 64
        events = []
        runner.containers.side_effect = lambda: inventory
        runner.final_identity.side_effect = self.real_final_identity
        runner.image_identity.side_effect = lambda req: previous['observed']['image_id'] if req['commit'] == previous['commit'] else candidate['image_id']
        urlopen = patch.object(runner.urllib.request, 'urlopen')
        response = urlopen.start()
        response.return_value.__enter__.return_value.status = 200
        self.addCleanup(urlopen.stop)

        def command(argv, **kwargs):
            if argv[:2] == ['docker', 'info']:
                return 'fake-engine'
            self.assertEqual(argv, ['docker', 'stop', '--time', '70', candidate['container_id']])
            self.assertEqual(events, ['verified-predecessor'])
            events.append('stop-candidate')
            inventory[0]['State'].update(Status='exited', Running=False, Restarting=False)
            return candidate['container_id']

        def shell(argv, **kwargs):
            env = kwargs['env']
            self.assertEqual(argv, ['bash', 'scripts/deploy.sh', 'prod', 'deploy', old_request['image']])
            self.assertEqual(env['SHIBA_ROLLBACK_SOURCE_COMMIT'], candidate['commit'])
            self.assertEqual(env['SHIBA_EXPECTED_COMMIT'], previous['commit'])
            self.assertIn(int(env['SHIBA_LIFECYCLE_LOCK_FD']), kwargs['pass_fds'])
            self.assertNotEqual(env.get('DOCKER_HOST'), 'foreign-fixture')
            phase = env['SHIBA_DEPLOY_PHASE']
            if phase == 'rollback-create':
                self.assertEqual(events, ['verified-predecessor', 'stop-candidate'])
                self.assertEqual(env['SHIBA_DEPLOY_EXPECTED_CONTAINER'], candidate['container_id'])
                inventory[0].update(Id=restored_id, Image=previous['observed']['image_id'])
                inventory[0]['State'].update(Status='created', Running=False)
                inventory[0]['Config']['Env'][2] = 'APP_VERSION=' + old_request['version']
            else:
                self.assertEqual(events[-1], 'resumed-predecessor')
                self.assertEqual(phase, 'rollback-start')
                self.assertEqual(env['SHIBA_DEPLOY_EXPECTED_CONTAINER'], restored_id)
                inventory[0]['State'].update(Status='running', Running=True, Health={'Status': 'healthy'})
            events.append(phase)
            return types.SimpleNamespace(returncode=0)

        def rollback_native(actual_grant, qualified, previous_request, runtime, fd, *, stop_candidate,
                            assert_writer, prepare_previous, start_previous):
            self.assertEqual(actual_grant['owner'], grant['owner'])
            self.assertEqual(qualified['candidate'], candidate)
            self.assertEqual(previous_request['image'], old_request['image'])
            self.assertEqual(runtime, self.root)
            events.append('verified-predecessor')
            assert_writer(candidate['container_id'])
            stop_candidate(candidate['container_id'])
            admitted = {'SHIBA_SERVICE_CONTROL_JOB_ID': qualified['transaction_id'],
                        'SHIBA_SERVICE_CONTROL_CONSUMER_ID': 'app-lifecycle-prod', 'DOCKER_HOST': 'foreign-fixture'}
            prepared = prepare_previous(admitted, (fd,))
            self.assertEqual(prepared['container_id'], restored_id)
            self.assertNotIn('heartbeat', prepared)
            events.append('resumed-predecessor')
            healthy = start_previous(prepared, admitted, (fd,))
            return {'kind': 'app-provisional-rollback-binding', 'status': 'completed', 'transaction_id': qualified['transaction_id'],
                    'restored_container_id': restored_id, 'owner_binary_sha256': actual_grant['owner']['binary_sha256'],
                    'heartbeat': healthy['heartbeat'],
                    'prior_owner_verification': {'owner_config_sha256': 'f' * 64, 'source': 'nexus',
                                                 'expires_at': actual_grant['expires_at'], 'approval_sequence': 3,
                                                 'revocation_sequence': 3}}

        runner.run.side_effect = command
        process.side_effect = shell
        native = patch.object(runner, 'app_binding_class', return_value=types.SimpleNamespace(rollback_provisional=rollback_native))
        backend = native.start()
        self.addCleanup(native.stop)
        return grant, state, inventory, events, backend, process

    def test_separately_signed_rollback_starts_prior_app_only_after_native_owner_and_cannot_replay(self):
        grant, state, _, events, _, _ = self.rollback_executor_fixture()
        original_env = (self.root / '.env.prod').read_bytes()
        stamp = dt.datetime.now(dt.timezone.utc)
        result = runner.execute_provisional_rollback(runner.control.sign(grant, self.key), self.key, self.root, self.root, state,
                                                     grant['engine_id'], grant['library_revision'], stamp, self.root / 'rollback.json')
        payload = runner.control.verify(result, self.key)
        self.assertEqual(payload['status'], 'SUCCESS')
        self.assertEqual(payload['observed']['container_id'], '7' * 64)
        self.assertFalse(payload['database_restored'])
        self.assertEqual(events, ['verified-predecessor', 'stop-candidate', 'rollback-create', 'resumed-predecessor', 'rollback-start'])
        self.assertEqual((self.root / '.env.prod').read_bytes(), original_env)
        review = grant['rollback_review']['payload']
        self.assertEqual(state.read(self.commit), review['failed_receipt'])
        self.assertEqual(state.read('8' * 40), review['previous_receipt'])
        grant['operation_id'] = '12345678-1234-4abc-8abc-123456789abd'
        with self.assertRaisesRegex(ValueError, 'rollback already claimed'):
            runner.execute_provisional_rollback(runner.control.sign(grant, self.key), self.key, self.root, self.root, state,
                                                grant['engine_id'], grant['library_revision'], stamp, self.root / 'again-rollback.json')

    def test_live_rollback_writer_mismatch_preserves_incident_without_claim(self):
        grant, state, inventory, events, backend, _ = self.rollback_executor_fixture()
        foreign = copy.deepcopy(inventory[0])
        foreign['Id'] = '6' * 64
        foreign['Config']['Labels'] = {}
        inventory.append(foreign)
        with self.assertRaisesRegex(ValueError, 'another container shares PROD database tree'):
            runner.execute_provisional_rollback(runner.control.sign(grant, self.key), self.key, self.root, self.root, state,
                                                grant['engine_id'], grant['library_revision'], dt.datetime.now(dt.timezone.utc),
                                                self.root / 'blocked-rollback.json')
        backend.assert_not_called()
        self.assertEqual(events, [])
        self.assertEqual(len(list(state.root.glob('*.json'))), 2)

    def test_started_rollback_failure_keeps_old_receipts_and_consumes_exact_transaction(self):
        grant, state, _, events, _, process = self.rollback_executor_fixture()
        shell = process.side_effect

        def fail_start(argv, **kwargs):
            if kwargs['env']['SHIBA_DEPLOY_PHASE'] == 'rollback-start':
                return types.SimpleNamespace(returncode=1)
            return shell(argv, **kwargs)

        process.side_effect = fail_start
        signed = runner.control.sign(grant, self.key)
        now = dt.datetime.now(dt.timezone.utc)
        output = self.root / 'rollback-failed.json'
        with self.assertRaisesRegex(ValueError, 'no automatic rollback'):
            runner.execute_provisional_rollback(signed, self.key, self.root, self.root, state,
                                                grant['engine_id'], grant['library_revision'], now, output)
        failed = runner.control.verify(json.loads(output.read_bytes()), self.key)
        self.assertEqual(failed['status'], 'FAILED')
        self.assertEqual(failed['phase'], 'rollback-start')
        self.assertEqual(failed['restored_candidate']['container_id'], '7' * 64)
        self.assertFalse(failed['database_restored'])
        review = grant['rollback_review']['payload']
        self.assertEqual(state.read(self.commit), review['failed_receipt'])
        self.assertEqual(state.read('8' * 40), review['previous_receipt'])
        with self.assertRaisesRegex(ValueError, 'rollback already claimed'):
            runner.execute_provisional_rollback(signed, self.key, self.root, self.root, state,
                                                grant['engine_id'], grant['library_revision'], now, self.root / 'repeat-rollback.json')
        self.assertEqual(events, ['verified-predecessor', 'stop-candidate', 'rollback-create', 'resumed-predecessor'])

    def test_native_handoff_failure_cannot_issue_success_or_redeploy(self):
        process = self.execution_patches()
        binding = Mock()
        binding.env_for_deploy.side_effect = lambda env: env
        binding.pass_fds.return_value = (123,)
        binding.finish.side_effect = ValueError('binding commit preserved pending')
        self.binding_begin.return_value = binding
        with self.assertRaisesRegex(ValueError, 'binding commit preserved pending'):
            self.execute()
        receipt = json.loads((self.root / 'receipt.json').read_bytes())
        self.assertEqual(runner.control.verify(receipt, self.key)['status'], 'FAILED')
        self.assertEqual(process.call_count, 1)
        binding.close.assert_called_once_with()
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.execute('again.json')
        self.assertEqual(process.call_count, 1)

    def test_failed_deploy_leaves_signed_failed_state_without_rollback(self):
        process = self.execution_patches(rc=1)
        with self.assertRaisesRegex(ValueError, 'no automatic rollback'):
            self.execute()
        receipt = json.loads((self.root / 'receipt.json').read_bytes())
        payload = runner.control.verify(receipt, self.key)
        self.assertEqual(payload['status'], 'FAILED')
        self.assertFalse(payload['automatic_rollback'])
        self.assertEqual(process.call_count, 1)
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.execute('again.json')

    def test_advanced_prod_or_wrong_engine_never_starts_mutation(self):
        process = self.execution_patches(head='d' * 40)
        with self.assertRaisesRegex(ValueError, 'advanced'):
            self.execute()
        process.assert_not_called()
        self.assertFalse(list((self.root / 'state').glob('*.json')))

    def recovery_fixture(self):
        self.original_request = self.signed()
        self.container['Id'] = '1' * 64
        self.container['Image'] = 'sha256:' + '2' * 64
        self.image['Id'] = 'sha256:' + '3' * 64
        failed = {'schema_version': 1, 'kind': 'runtime-deployment', 'product': self.product,
            'status': 'FAILED', 'request_sha256': hashlib.sha256(runner.gate.canonical(self.original_request)).hexdigest(),
            'commit': self.commit, 'version': self.request['version'], 'digest': self.digest,
            'previous_container_id': self.container['Id'], 'previous_image_id': self.container['Image'],
            'automatic_rollback': False, 'mutation_may_have_started': True,
            'new_backup_and_migration_files': []}
        signed = runner.control.sign(failed, self.key)
        self.request['recovery'] = {'kind': 'failed-deployment-retry', 'attempt_id': '12345678-1234-4abc-8abc-123456789abc', 'coordinator_build': 54,
            'owner_build': 18, 'authorized_by': 'offline-explicit-owner-authorization', 'failed_receipt': signed}
        runner.control.State(self.root / 'state').write(self.commit, signed)
        return signed

    def archive_path(self, signed):
        digest = hashlib.sha256(runner.gate.canonical(signed)).hexdigest()
        return self.root / 'state/attempts' / f'{self.commit}-{digest}.json'

    def test_recovery_preserves_original_before_claim_and_runs_exactly_once_under_both_locks(self):
        failed = self.recovery_fixture()
        process = self.execution_patches()
        archive = self.archive_path(failed)
        state = runner.control.State(self.root / 'state')
        def deploy(*args, **kwargs):
            self.assertEqual(archive.read_bytes(), runner.gate.canonical(failed))
            self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
            self.assertEqual(archive.parent.stat().st_mode & 0o777, 0o700)
            claim = runner.control.verify(state.read(self.commit), self.key)
            self.assertEqual(claim['status'], 'CLAIMED')
            self.assertEqual(claim['recovery'], self.request['recovery'])
            self.assertEqual(claim['failed_receipt_sha256'], hashlib.sha256(archive.read_bytes()).hexdigest())
            self.assertEqual(claim['request_sha256'], hashlib.sha256(runner.gate.canonical(self.signed())).hexdigest())
            self.assertNotEqual(claim['request_sha256'], failed['payload']['request_sha256'])
            for path in (self.root / 'data/locks/prod.lock', self.root / 'state/promotion.lock'):
                fd = os.open(path, os.O_RDWR)
                try:
                    with self.assertRaises(BlockingIOError):
                        runner.fcntl.flock(fd, runner.fcntl.LOCK_EX | runner.fcntl.LOCK_NB)
                finally:
                    os.close(fd)
            return types.SimpleNamespace(returncode=0)
        process.side_effect = deploy
        receipt = self.execute()
        result = runner.control.verify(receipt, self.key)
        self.assertEqual(result['status'], 'SUCCESS')
        self.assertEqual(result['recovery']['failed_receipt'], failed)
        self.assertEqual(state.read(self.commit), receipt)
        self.assertEqual(archive.read_bytes(), runner.gate.canonical(failed))
        with self.assertRaisesRegex(ValueError, 'state changed'):
            self.execute('replay.json')
        self.assertEqual(process.call_count, 1)
        self.request.pop('recovery')
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.execute('original-replay.json')
        self.assertEqual(process.call_count, 1)

    def test_recovery_new_failure_preserves_original_and_blocks_all_automatic_replay(self):
        failed = self.recovery_fixture()
        process = self.execution_patches(rc=1)
        with self.assertRaisesRegex(ValueError, 'no automatic rollback'):
            self.execute()
        new = runner.control.State(self.root / 'state').read(self.commit)
        payload = runner.control.verify(new, self.key)
        self.assertEqual(payload['status'], 'FAILED')
        self.assertEqual(payload['recovery']['failed_receipt'], failed)
        self.assertEqual(self.archive_path(failed).read_bytes(), runner.gate.canonical(failed))
        with self.assertRaisesRegex(ValueError, 'state changed'):
            self.execute('repeat.json')
        self.request['recovery']['failed_receipt'] = new
        with self.assertRaisesRegex(ValueError, 'recursive'):
            self.execute('recursive.json')
        self.assertEqual(process.call_count, 1)

    def test_recovery_contract_rejects_invalid_authorization_coordinates_and_envelope(self):
        self.recovery_fixture()
        good = copy.deepcopy(self.request['recovery'])
        cases = [('kind', 'retry'), ('attempt_id', ''), ('attempt_id', '12345678-1234-4ABC-8ABC-123456789ABC'),
                 ('attempt_id', '12345678-1234-1abc-8abc-123456789abc'), ('attempt_id', None),
                 ('coordinator_build', 0), ('coordinator_build', True),
                 ('owner_build', -1), ('owner_build', '18'), ('authorized_by', ''),
                 ('authorized_by', ' '), ('authorized_by', 'owner\n'), ('authorized_by', '\x00owner'),
                 ('failed_receipt', {}), ('failed_receipt', None)]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                self.request['recovery'] = dict(good, **{field: value})
                with self.assertRaises(ValueError):
                    runner.request_identity(self.signed(), self.key, self.now)
        for value in (None, {}, dict(good, extra='not-authorized')):
            self.request['recovery'] = value
            with self.assertRaises(ValueError):
                runner.request_identity(self.signed(), self.key, self.now)

    def test_recovery_failed_receipt_tamper_or_unsafe_identity_never_changes_state(self):
        original = self.recovery_fixture()
        process = self.execution_patches()
        original_bytes = runner.gate.canonical(original)
        cases = [('schema_version', True), ('status', 'SUCCESS'), ('status', 'CLAIMED'), ('kind', 'promotion'),
                 ('product', 'other'), ('commit', 'f' * 40), ('version', '1.0.99'),
                 ('digest', 'sha256:' + 'f' * 64), ('request_sha256', 'short'),
                 ('previous_container_id', 'short'), ('previous_image_id', 'app:latest'),
                 ('new_backup_and_migration_files', ['/backup/evidence']),
                 ('new_backup_and_migration_files', None), ('automatic_rollback', True),
                 ('recovery', None), ('failed_receipt_sha256', 'a' * 64)]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                bad = runner.control.sign(dict(original['payload'], **{field: value}), self.key)
                self.request['recovery']['failed_receipt'] = bad
                with self.assertRaises(ValueError):
                    self.execute()
                self.assertEqual((self.root / 'state' / (self.commit + '.json')).read_bytes(), original_bytes)
                self.assertFalse((self.root / 'state/attempts').exists())
        tampered = copy.deepcopy(original)
        tampered['payload']['previous_container_id'] = 'f' * 64
        self.request['recovery']['failed_receipt'] = tampered
        with self.assertRaisesRegex(ValueError, 'signature'):
            self.execute()
        process.assert_not_called()

    def test_recovery_missing_changed_or_ambiguous_claim_never_mutates(self):
        failed = self.recovery_fixture()
        process = self.execution_patches()
        state = runner.control.State(self.root / 'state')
        state.path(self.commit).unlink()
        with self.assertRaisesRegex(ValueError, 'state missing'):
            self.execute()
        for status in ('CLAIMED', 'SUCCESS', 'FAILED'):
            with self.subTest(status=status):
                different = runner.control.sign(dict(failed['payload'], status=status, request_sha256='f' * 64), self.key)
                state.write(self.commit, different)
                before = state.path(self.commit).read_bytes()
                with self.assertRaisesRegex(ValueError, 'state changed'):
                    self.execute()
                self.assertEqual(state.path(self.commit).read_bytes(), before)
        self.assertFalse((self.root / 'state/attempts').exists())
        process.assert_not_called()

    def test_recovery_changed_unhealthy_or_already_active_runtime_never_mutates(self):
        failed = self.recovery_fixture()
        original = copy.deepcopy(self.container)
        process = self.execution_patches()
        for field, value in [('Id', '4' * 64), ('Image', 'sha256:' + '4' * 64),
                             ('State', {'Running': True, 'Health': {'Status': 'starting'}}),
                             ('State', {'Running': False, 'Health': {'Status': 'healthy'}})]:
            with self.subTest(field=field, value=value):
                self.container.clear()
                self.container.update(copy.deepcopy(original))
                self.container[field] = value
                with self.assertRaises(ValueError):
                    self.execute()
        self.container.clear()
        self.container.update(original)
        with patch.object(runner, 'image_identity', return_value=self.container['Image']):
            with self.assertRaisesRegex(ValueError, 'already active'):
                self.execute()
        self.assertEqual(runner.control.State(self.root / 'state').read(self.commit), failed)
        self.assertFalse((self.root / 'state/attempts').exists())
        process.assert_not_called()

    def test_recovery_advanced_develop_or_prod_never_mutates(self):
        failed = self.recovery_fixture()
        process = self.execution_patches()
        for heads in (('f' * 40, self.commit), ('a' * 40, 'f' * 40)):
            with patch.object(runner.control, 'heads', return_value=heads), self.assertRaisesRegex(ValueError, 'advanced'):
                self.execute()
        self.assertEqual(runner.control.State(self.root / 'state').read(self.commit), failed)
        self.assertFalse((self.root / 'state/attempts').exists())
        process.assert_not_called()

    def test_recovery_archive_conflict_even_identical_or_symlink_never_overwrites(self):
        failed = self.recovery_fixture()
        process = self.execution_patches()
        archive = self.archive_path(failed)
        archive.parent.mkdir(mode=0o700)
        for data in (b'conflicting previous artifact', runner.gate.canonical(failed)):
            archive.write_bytes(data)
            with self.assertRaisesRegex(ValueError, 'archive already exists'):
                self.execute()
            self.assertEqual(archive.read_bytes(), data)
            self.assertEqual(runner.control.State(self.root / 'state').read(self.commit), failed)
        archive.unlink()
        target = self.root / 'immutable-target'
        target.write_bytes(b'untouched')
        archive.symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'archive already exists'):
            self.execute()
        self.assertEqual(target.read_bytes(), b'untouched')
        process.assert_not_called()

    def test_recovery_archive_fsync_failure_never_replaces_failed_claim(self):
        failed = self.recovery_fixture()
        process = self.execution_patches()
        with patch.object(runner.os, 'fsync', side_effect=OSError('synthetic sync failure')):
            with self.assertRaises(OSError):
                self.execute()
        self.assertEqual(runner.control.State(self.root / 'state').read(self.commit), failed)
        self.assertEqual(self.archive_path(failed).read_bytes(), runner.gate.canonical(failed))
        process.assert_not_called()

    def test_recovery_expired_while_waiting_for_owner_checks_never_claims(self):
        failed = self.recovery_fixture()
        process = self.execution_patches()
        late = self.now + dt.timedelta(minutes=15)
        class LateClock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return late
        with patch.object(runner.dt, 'datetime', LateClock), self.assertRaisesRegex(ValueError, 'expired'):
            self.execute()
        self.assertEqual(runner.control.State(self.root / 'state').read(self.commit), failed)
        self.assertFalse((self.root / 'state/attempts').exists())
        process.assert_not_called()

    def test_recovery_untrusted_archive_directory_never_follows_or_claims(self):
        failed = self.recovery_fixture()
        process = self.execution_patches()
        directory = self.root / 'state/attempts'
        external = self.root / 'outside'
        external.mkdir(mode=0o700)
        directory.symlink_to(external, target_is_directory=True)
        with self.assertRaises(OSError):
            self.execute()
        self.assertEqual(list(external.iterdir()), [])
        directory.unlink()
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'not private'):
            self.execute()
        self.assertEqual(runner.control.State(self.root / 'state').read(self.commit), failed)
        self.assertEqual(list(directory.iterdir()), [])
        process.assert_not_called()


if __name__ == '__main__':
    unittest.main()
