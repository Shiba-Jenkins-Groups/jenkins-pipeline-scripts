"""LOCAL only. No external requests, releases or controller changes."""
import copy
import contextlib
import errno
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch, Mock


spec = importlib.util.spec_from_file_location('isolated', Path(__file__).with_name('release-isolated.py'))
iso = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iso)
a = iso.load('release-evidence')


class Isolated(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name).resolve()
        self.root = self.home/'auto-release-2'
        self.root.mkdir()
        self.env = dict(JOB_NAME=iso.JOB, NODE_NAME=iso.NODE, BUILD_NUMBER='2',
                        WORKSPACE=str(self.home), SHIBA_APP_TRANSPORT='registry-v1')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(contextlib.chdir(self.root))
        self.enterContext(patch.object(iso,'__file__',str(self.root/'control'/'release-isolated.py')))
        self.enterContext(patch.object(os.path,'lexists',return_value=False))

    def test_context_and_wrong_controller(self):
        self.assertEqual(iso.workspace(),self.root)
        for key in self.env:
            with patch.dict(os.environ,{key:'wrong'}), self.assertRaises(ValueError):
                iso.workspace()
        with patch.dict(os.environ,{'DOCKER_HOST':'tcp://invalid'}), self.assertRaises(ValueError):
            iso.workspace()
        with patch.object(os.path,'lexists',return_value=True), self.assertRaises(ValueError):
            iso.workspace()

    def test_no_legacy_fallback(self):
        with patch.dict(os.environ,{'SHIBA_APP_TRANSPORT':'legacy'}), self.assertRaises(a.gate.InvalidEvidence):
            a.isolated_transport()
        with patch.dict(os.environ,{'SHIBA_APP_TRANSPORT':'test'}), self.assertRaises(a.gate.InvalidEvidence):
            a.isolated_transport()
        with patch.dict(os.environ,{},clear=True):
            self.assertIsNone(a.isolated_transport())

    def test_pull_never_uses_signing_credentials(self):
        (self.root/'prod').mkdir()
        (self.root/'prod/identity.json').write_text('{}')
        reader=Mock()
        with patch.object(iso,'load',return_value=reader), patch.dict(os.environ,REGISTRY_USER='test',REGISTRY_PASSWORD='test'):
            for key in ['APPROVAL_KEY_FILE','RECEIPT_KEY_FILE','HARBOR_PASS','RELEASE_GIT_PASSWORD','NEXUS_CRED_PSW']:
                with patch.dict(os.environ,{key:'unset'}), self.assertRaises(ValueError):
                    iso.prepare('prod/identity.json')
            with self.assertRaises(ValueError):
                iso.prepare('other/identity.json')
            reader.materialize.assert_not_called()
            iso.prepare('prod/identity.json')
            reader.materialize.assert_called_once_with({},iso.HARBOR,'test','test',self.root/'candidate-oci')

    def test_registry_exposes_only_selected_blobs_and_manifest(self):
        blobs = self.root/'blobs/sha256'
        blobs.mkdir(parents=True)
        def put(raw):
            digest = hashlib.sha256(raw).hexdigest()
            (blobs/digest).write_bytes(raw)
            return dict(digest='sha256:'+digest, mediaType='application/octet-stream')
        config,layer,other=map(put,[b'{}',b'layer',b'not in manifest'])
        data = json.dumps(dict(mediaType='application/vnd.oci.image.manifest.v1+json',config=config,layers=[layer])).encode()
        mf=put(data)['digest']
        with iso.readonly_registry(self.root,mf) as ref:
            def request(path,method='GET'):
                client=http.client.HTTPConnection(ref.split('/')[0],timeout=3)
                try:
                    client.request(method,path)
                    r=client.getresponse()
                    return r.status,r.getheader('Docker-Content-Digest'),r.read()
                finally:
                    client.close()
            self.assertTrue(ref.startswith('127.0.0.1:'))
            self.assertEqual(request('/v2/'),(200,None,b'{}'))
            path='/v2/candidate/manifests/'
            self.assertEqual(request(path+mf),(200,mf,data))
            self.assertEqual(request(path+mf,'HEAD'),(200,mf,b''))
            self.assertEqual(request(path+mf,'PUT')[0],501)
            self.assertEqual(request(path+'latest')[0],404)
            path='/v2/candidate/blobs/'
            self.assertEqual(request(path+layer['digest']),(200,layer['digest'],b'layer'))
            self.assertEqual(request(path+other['digest'])[0],404)
            self.assertEqual(request('/v2/_catalog')[0],404)

    def test_native_report_bound_to_every_layer(self):
        image=dict(Id='config',RootFS=dict(Layers=['diff']),Config=dict(Labels={'x':'y'}))
        doc=dict(SchemaVersion=2,ArtifactType='container_image',ArtifactName='ref',
                 Metadata=dict(RepoDigests=['ref'],ImageID='config',DiffIDs=['diff'],
                               Layers=[dict(Digest='blob',DiffID='diff')],ImageConfig={'config':image['Config']}),
                 Results=[dict(Type='gobinary',Target='/app/app',Packages=['go'])])
        def check(d):
            iso.check_trivy(json.dumps(d),'ref',image,{'layers':[{'digest':'blob'}]})
        check(doc)
        for k in ('RepoDigests','ImageID','DiffIDs','ImageConfig','Layers'):
            bad=copy.deepcopy(doc)
            bad['Metadata'][k]=[]
            with self.assertRaises((ValueError,TypeError)):
                check(bad)
        doc['Results'][0]['Packages']=[]
        with self.assertRaises(ValueError):
            check(doc)

    def test_postscan_revalidation_and_adapter_binding(self):
        batch=dict(batch_sha256='a',coordinator={},go={},harbor={'scanner_version':'0.76.2'})
        report={'scanner':{'version':'v0.76.2'}}
        with patch.object(a,'module') as manager:
            verify=manager.return_value.verify_isolated
            verify.return_value=batch
            a.verify_scan_end(batch,report)
            with self.assertRaises(a.gate.InvalidEvidence):
                a.verify_scan_end(batch,{'scanner':{'version':'v2.0'}})
            verify.return_value=dict(batch,batch_sha256='b')
            with self.assertRaises(a.gate.InvalidEvidence):
                a.verify_scan_end(batch,report)
            verify.side_effect=RuntimeError('expired')
            with self.assertRaisesRegex(RuntimeError,'expired'):
                a.verify_scan_end(batch,report)

    def test_go_only_uses_pinned_offline_material(self):
        tools=self.home/'tools'
        tools.mkdir()
        arc=tools/'go1.27.5.linux-arm64.tar.gz'
        with tarfile.open(arc,'w:gz') as tf:
            info=tarfile.TarInfo('go/bin/go')
            info.size=2
            tf.addfile(info,io.BytesIO(b'go'))
        scanner=tools/'govulncheck'
        scanner.write_bytes(b'scanner')
        sha=lambda f: hashlib.sha256(f.read_bytes()).hexdigest()
        pins=dict(go=dict(sdk='go1.27.5',sdk_sha256=sha(arc),govulncheck_sha256=sha(scanner),
                          govulncheck_version='v1.10.0'))
        calls=[]
        source = self.root/'prod'/'source'
        source.mkdir(parents=True)
        def run(cmd,cwd,env):
            calls.append(cmd)
            tmp = Path(env['HOME'])
            self.assertEqual(cwd, source)
            self.assertEqual(tmp.parent, self.root)
            self.assertEqual(tmp.stat().st_mode & 0o777, 0o700)
            self.assertEqual(Path(env['GOROOT']), tmp/'go')
            self.assertEqual(Path(env['GOCACHE']), tmp/'build')
            self.assertEqual(Path(env['GOMODCACHE']), self.home/'gomodcache')
            for name in ('TMPDIR', 'GOTMPDIR'):
                self.assertEqual(Path(env[name]), tmp)
            self.assertEqual(env['GOPROXY'],'off')
            self.assertEqual(env['GOVCS'],'*:off')
            self.assertEqual(env['GOTOOLCHAIN'],'local')
            self.assertNotIn('HARBOR_PASS',env)
            if cmd[1]=='version':
                return 'go version go1.27.5 linux/arm64'
            return '{}'
        def offline():
            return iso.offline_go(pins,source,run,a.GOVULNCHECK_PACKAGE)
        with (patch.object(iso,'MOUNT',self.home), patch.dict(os.environ,HARBOR_PASS='not-exported'),
              patch.object(tempfile, 'tempdir', str(self.home/'no-system-scratch'))):
            with offline() as (_,go,env,_):
                self.assertTrue(Path(go).is_file())
                self.assertEqual(calls[1][1:],['mod','verify'])
                self.assertEqual(calls[2][1:],['-db',env['GOVULNDB'],'-json','./...'])
            self.assertFalse(Path(go).exists())
            self.assertEqual(list(source.iterdir()), [])
            with patch.object(tarfile.TarFile, 'extract', side_effect=OSError(errno.ENOSPC, 'private')):
                with self.assertRaisesRegex(a.gate.InvalidEvidence, r'^isolated scan failed: offline-go \(ENOSPC\)$'):
                    with a.scan_step('offline-go'), offline():
                        self.fail('continued after failed extraction')
            self.assertEqual(len(calls), 3)
            self.assertEqual(set(self.root.iterdir()), {source.parent})
            scanner.write_bytes(b'changed')
            with self.assertRaises(ValueError), offline():
                pass
            self.assertEqual(set(self.root.iterdir()), {source.parent})

    def test_isolated_scan_never_prints_untrusted_errors_or_loses_gate_failure(self):
        for step, exc, code in (
            ('scanner-batch', KeyError('private'), 'invalid-input'),
            ('candidate-oci', ValueError('private'), 'invalid-input'),
            ('trivy', RuntimeError('private'), 'error'),
            ('offline-go', PermissionError(errno.EACCES, 'private', '/secret'), 'EACCES'),
        ):
            with self.subTest(step=step), self.assertRaises(a.gate.InvalidEvidence) as result:
                with a.scan_step(step):
                    raise exc
            self.assertEqual(str(result.exception), f'isolated scan failed: {step} ({code})')
        with self.assertRaisesRegex(a.gate.InvalidEvidence, '^scanner checkout mismatch$'):
            with a.scan_step('offline-go'):
                a.require(False, 'scanner checkout mismatch')


if __name__=='__main__':
    unittest.main()
