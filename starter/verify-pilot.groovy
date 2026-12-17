// Offline consistency check on a previously approved App release. No mutable
// latest build, credential access, signature issuance or release authorization.
import shiba.products.ShibaApp
import shiba.delivery.CandidateEvidence
import groovy.json.JsonSlurperClassic
import java.security.MessageDigest
import java.nio.file.Files

assert args.length==2
def archive=new File(args[0])
def evidence=new File(args[1])
def text={ File root, String name ->
    def f=new File(root,name)
    assert f.canonicalFile==f.absoluteFile && f.isFile() && f.length()>0 && f.length()<131072
    new String(Files.readAllBytes(f.toPath()),'UTF-8')
}
def parse={ String data -> new JsonSlurperClassic().parseText(data) }
def sha={ String value ->
    MessageDigest.getInstance('SHA-256').digest(value.getBytes('UTF-8')).encodeHex().toString()
}
def source=parse(text(archive,'.pipeline/prod-source.json'))
def handoff=text(archive,'reply/handoff.json')
def observed=text(archive,'reply/submission.json')
def compile=text(archive,'.pipeline/compilation.json')
def submitted=parse(observed)
def deployed=parse(text(evidence,'runtime-evidence.json'))
def nexus=parse(text(evidence,'nexus-readback.json'))
def closed=parse(text(evidence,'normal-closeout.json'))
def image=CandidateEvidence.image(text(archive,'image-ref.txt'),ShibaApp.REGISTRY,
                                  ShibaApp.PRODUCT,'prod',source.version,source)
CandidateEvidence.runtime(handoff,observed,image,source,sha(handoff),ShibaApp.RUNTIME_USER)
assert source.dependency_sha256==sha(text(archive,'.nexus-deps/receipt.json'))
assert submitted.compilation_sha256==sha(compile)
assert submitted.candidate_sha256==parse(compile).candidate_sha256
assert submitted.identity==parse(compile).identity
for(k in ['commit','build','job','library','run','tree','version']) assert submitted.identity[k]==source[k]
assert deployed.commit==source.commit && deployed.prod==source.build && deployed.digest==image
assert deployed.heartbeat==200 && deployed.version==source.version && deployed.disposition=='published'
assert nexus.commit==deployed.commit && nexus.prod_build==deployed.prod && nexus.version==deployed.version
assert nexus.result=='PUBLISHED' && nexus.image_digest==image && nexus.coordinator_build==deployed.coordinator
assert nexus.binary_sha256==parse(compile).artifact_sha256 && nexus.binary_sha256==deployed.binary_sha256
assert closed.version==source.version && closed.admission=='normal' && closed.authority==false
assert closed.archive_sha256==nexus.archive_sha256 && closed.owner==deployed.owner && closed.digest==image
println "PASS: $source.version, candidate #$source.build, coordinator #$deployed.coordinator, owner #$deployed.owner, $image"
