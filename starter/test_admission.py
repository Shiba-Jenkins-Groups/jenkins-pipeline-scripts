"""Local-only file fixtures. No product onboarding or live checkout mutation."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent))
import admission as a


class Starter(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.dst=self.tmp/'candidate'
        self.lib='3'*40
        self.spec=dict(schema='jenkins-product/v1',product='example-media',
                       sourceId='example-media-github',sourceJob='example-media/develop',branch='develop',
                       repository='https://github.com/Example/example-media.git',
                       artifactNamespace='example-media',requiredTests=['unit','dependency','secret-scan'],
                       scmCredentialId='media-read',owner='media-owner',versionFile='VERSION',lockFiles=['go.sum'],
                       toolchainImage='registry.internal/media@sha256:'+'4'*64,delivery=None)
        self.delivery=dict(project='example-media',candidateJob='example-media/prod',
                           coordinatorJob='automation/example-media-release',ownerJob='automation/example-media-owner',
                           rollbackJob='automation/example-media-rollback',registry='registry.internal',
                           pullCredentialId='pull-media',pushCredentialId='push-media',evidenceCredentialId='evidence-media')

    def populated(self):
        a.initialize(self.dst,a.render(self.spec,self.lib))
        (self.dst/'VERSION').write_text('0.1.0\n')
        (self.dst/'go.sum').write_text('test input\n')

    def test_no_authority_and_exact_pin(self):
        self.populated()
        receipt=a.check(self.dst,self.spec,self.lib)
        self.assertFalse(receipt['release_authority'] or receipt['dispatch_authority'])
        self.assertEqual((self.dst/'Jenkinsfile').read_text(),
                         "@Library('jenkins-pipeline@"+self.lib+"') _\n\nregisteredProductSource()\n")
        with self.assertRaises(ValueError):
            a.initialize(self.dst,a.render(self.spec,self.lib))

    def test_unreviewed_input(self):
        for field,value in [('sourceJob','example-media/prod'),('branch','prod'),('owner',''),
                            ('repository','https://github.com/owner/wrong.git'),('artifactNamespace','other'),
                            ('lockFiles',['../secret']),('requiredTests',[]),('toolchainImage','r:x'),
                            ('scmCredentialId','user:secret'),('sourceId','other'),('unknown',True)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                a.render(dict(self.spec,**{field:value}),self.lib)
        for rev in ('main','HEAD','a'*12,'0'*40):
            with self.assertRaises(ValueError):
                a.render(self.spec,rev)
        with self.assertRaises(ValueError):
            a.parse(b'{"branch":"main","branch":"develop"}')

    def test_delivery_plan_is_never_permission(self):
        spec=dict(self.spec,delivery=self.delivery)
        self.assertEqual(a.render(spec,self.lib)['Jenkinsfile'],a.render(self.spec,self.lib)['Jenkinsfile'])
        for change in [dict(candidateJob='other/prod'),dict(pushCredentialId='pull-media'),dict(ownerJob=''),
                       dict(coordinatorJob='automation/example-media-owner'),dict(secret='x'),dict(project='other')]:
            with self.assertRaises(ValueError):
                a.validate(dict(spec,delivery=dict(self.delivery,**change)))

    def test_missing_lock_symlink_script_or_policy_substitution(self):
        self.populated()
        with self.assertRaises(ValueError):
            a.check(self.dst,self.spec,'4'*40)
        for name in ['go.sum','AGENTS.md',a.POLICY,'Jenkinsfile',a.PROFILE]:
            file=self.dst/name
            previous=file.read_bytes()
            file.unlink()
            file.symlink_to(self.dst/'VERSION')
            with self.assertRaises(ValueError):
                a.check(self.dst,self.spec,self.lib)
            file.unlink()
            if name=='Jenkinsfile':
                file.write_bytes(previous+b"node('legacy') {}\n")
                with self.assertRaises(ValueError):
                    a.check(self.dst,self.spec,self.lib)
            file.write_bytes(previous)


if __name__=='__main__':
    unittest.main()
