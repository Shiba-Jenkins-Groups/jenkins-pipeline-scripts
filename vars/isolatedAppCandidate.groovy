import com.cloudbees.groovy.cps.NonCPS
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic
import jenkins.scm.api.SCMRevisionAction
import org.jenkinsci.plugins.workflow.cps.replay.ReplayCause
import org.jenkinsci.plugins.workflow.libs.LibrariesAction
import org.jenkinsci.plugins.workflow.multibranch.BranchJobProperty

// The owner provisions two non-interchangeable, single-run workers. Only the
// compiler sees source. Only the transfer relay sees the owner mailbox.
// No parameter, static node fallback, writer credential or release action.
def call() {
    Map actual = revision(currentBuild.rawBuild)
    if (env.JOB_NAME != actual.job || env.BRANCH_NAME != 'prod' || env.CHANGE_ID || env.TAG_NAME ||
            env.CHANGE_BRANCH || env.CHANGE_TARGET || env.BUILD_NUMBER != actual.build.toString()) {
        error('Unbound App production build')
    }
    timeout(time: 100, unit: 'MINUTES') {
        dispatch(actual)
    }
}

@NonCPS
private Map revision(def run) {
    String job = 'shiba-go-ditch-api-project/prod'
    String source = 'shiba-go-ditch-api-project-github'
    def branch = run.parent.getProperty(BranchJobProperty)?.branch
    def actions = run.getActions(SCMRevisionAction).findAll { it.sourceId == source }
    def libs = run.getAction(LibrariesAction)?.libraries
    if (run.parent.fullName != job || !run.isBuilding() || run.number <= 0 || run.queueId <= 0 ||
            run.getCause(ReplayCause) || !run.execution?.sandbox || branch?.sourceId != source ||
            branch.head.name != 'prod' || actions.size() != 1 || libs?.size() != 1 ||
            !libs[0].trusted || libs[0].name != 'jenkins-pipeline' || !(libs[0].version ==~ /[a-f0-9]{40}/) ||
            !run.execution.script.contains("@Library('jenkins-pipeline@" + libs[0].version + "') _")) {
        throw new IllegalStateException('App branch, queue or trusted Library missing')
    }
    def scmRevision = actions[0].revision
    if (scmRevision?.getClass()?.name != 'jenkins.plugins.git.AbstractGitSCMSource$SCMRevisionImpl' ||
            !scmRevision.deterministic || scmRevision.head != branch.head ||
            !(scmRevision.hash ==~ /[a-f0-9]{40}/)) {
        throw new IllegalStateException('Wrong SCM revision')
    }
    return [job:job, build:run.number, queue:run.queueId, commit:scmRevision.hash, library:libs[0].version]
}

@NonCPS
private Map checked(String raw, Map actual) {
    def pin = new JsonSlurperClassic().parseText(raw)
    if (!(pin instanceof Map) || pin.schema != 'app-compiler-dispatch/v1' ||
            !actual.every { key, value -> pin[key] == value } || !(pin.run ==~ /[a-f0-9]{32}/) ||
            !(pin.version ==~ /[0-9]{1,10}\.[0-9]{1,10}\.[0-9]{1,10}/) ||
            !(pin.tree ==~ /[a-f0-9]{40}/) || !(pin.source_pack_sha256 ==~ /[a-f0-9]{64}/) ||
            !(pin.dependency_sha256 ==~ /[a-f0-9]{64}/) || !(pin.secret_scan_sha256 ==~ /[a-f0-9]{64}/)) {
        throw new IllegalStateException('Wrong owner admission')
    }
    return pin
}

private String compilerStep(Map pin, Map actual, String phase, String prior, String label) {
    String digest = ''
    withEnv(["GIT_COMMIT=$actual.commit", "SOURCE_TREE=$pin.tree", "SOURCE_RUN=$pin.run",
             "SOURCE_LIBRARY=$actual.library", "SOURCE_VERSION=$pin.version",
             "SOURCE_PACK_SHA256=$pin.source_pack_sha256", "DEPENDENCY_RECEIPT_SHA256=$pin.dependency_sha256",
             "APP_PRIOR_SHA256=$prior"]) {
        digest = sh(returnStdout:true, label:label,
                script:'/usr/bin/python3 -IB /opt/shiba/library/scripts/common/isolated-app-build.py ' + phase).trim()
    }
    if (!(digest ==~ /[a-f0-9]{64}/)) {
        error("Invalid receipt for App compiler step $phase")
    }
    return digest
}

private void dispatch(Map actual) {
    Map pin = [:]
    String worker = '/home/jenkins/agent/workspace/isolated-app-prod'
    node('shiba-app-prod-offline') {
        ws(worker) {
            String prior = ''
            stage('App source admission') {
                if (env.NODE_NAME != 'shiba-app-prod-offline' || pwd() != worker) {
                    error('Expected single-use App compiler')
                }
                // Applied by the trusted owner after source scan and Nexus retrieval.
                pin = checked(readFile('/run/shiba-app-compile/admission.json'), actual)
                sh label:'Verify Git source pack from the isolated supplier',
                   script:"echo '$pin.source_pack_sha256  .pipeline/source.pack' | sha256sum -c -"
            }
            stage('Secret Scan') {
                sh "echo '$pin.secret_scan_sha256  /run/shiba-app-compile/gitleaks-report.json' | sha256sum -c -"
                if (readFile('/run/shiba-app-compile/gitleaks-report.json').trim() != '[]') {
                    error('Missing clean full history scan')
                }
            }
            stage('Nexus dependencies') {
                sh "echo '$pin.dependency_sha256  .nexus-deps/receipt.json' | sha256sum -c -"
                prior = compilerStep(pin, actual, 'prepare', prior, 'Checkout offline Git pack and restore Nexus dependencies')
            }
            stage('Offline App compilation') {
                prior = compilerStep(pin, actual, 'compile', prior, 'Build the App binary')
            }
            stage('Test') {
                prior = compilerStep(pin, actual, 'test', prior, 'Run Go vet, tests and coverage')
                junit allowEmptyResults:false, testResults:'reports/junit/go-tests.xml'
                checkStage(readFile('.pipeline/candidate-stages/test.json'), 'Test', actual)
            }
            stage('Fast Contract Test') {
                prior = compilerStep(pin, actual, 'contract', prior, 'Check contracts and service control artifact')
                checkStage(readFile('.pipeline/candidate-stages/contract.json'), 'Fast Contract Test', actual)
            }
            stage('Package / Publish / Tag') {
                prior = compilerStep(pin, actual, 'package', prior, 'Package the verified binary for BuildKit')
                sh "echo '$prior  .pipeline/compilation.json' | sha256sum -c -"
                writeFile file:'.pipeline/prod-source.json', text:JsonOutput.toJson(pin)
                sh 'cp /run/shiba-app-compile/gitleaks-report.json gitleaks-report.json'
                archiveArtifacts artifacts: '.pipeline/prod-source.json,gitleaks-report.json,.pipeline/compilation.json,.pipeline/candidate.json,.pipeline/candidate-artifact,.pipeline/candidate-stages/*,reports/junit/go-tests.xml,.nexus-deps/receipt.json',
                                 allowEmptyArchive:false
                stash name:'app-compile', includes:'.pipeline/context-export/context.tar,.pipeline/context-export/export.json,.pipeline/compilation.json,.pipeline/candidate.json'
            }
        }
    }
    node('shiba-app-prod-transfer') {
        String relay = '/home/jenkins/agent/workspace/isolated-app-transfer'
        ws(relay) {
            if (env.NODE_NAME != 'shiba-app-prod-transfer' || pwd() != relay) {
                error('Expected isolated App relay')
            }
            String handoff = ''
            stage('Independent BuildKit') {
                sh 'test ! -e .pipeline && test ! -e request.json && test ! -e submit.sha256 && test ! -e reply'
                unstash 'app-compile'
                writeFile file:'request.pending', text:JsonOutput.toJson(pin)
                sh 'mv request.pending request.json'
                awaitOwner('reply/qualified.sha256')
                handoff = readFile('reply/qualified.sha256').trim()
                if (!(handoff ==~ /[a-f0-9]{64}/)) { error('Missing BuildKit handoff') }
            }
            stage('Harbor Push') {
                // Signals stage arrival only. Publication requires an independent
                // signed owner grant bound to this exact live queue and manifest.
                writeFile file:'submit.pending', text:handoff
                sh 'mv submit.pending submit.sha256'
                awaitOwner('reply/image-ref.txt')
                String image = readFile('reply/image-ref.txt')
                String prefix = "IMAGE_REF=localhost:9290/shiba-go-ditch-api-project/prod/$pin.version:$actual.build\n" +
                        "APP_NAME=shiba-go-ditch-api-project\nBRANCH=prod\nAPP_VERSION=$pin.version\n" +
                        "BUILD_NUMBER=$actual.build\nIMAGE_DIGEST=sha256:"
                if (!image.startsWith(prefix) || !(image.substring(prefix.length()) ==~ /[a-f0-9]{64}\n/)) {
                    error('Wrong Harbor readback')
                }
                writeFile file:'image-ref.txt', text:image
            }
            stage('Runtime Image Verification') {
                sh "echo '$handoff  reply/handoff.json' | sha256sum -c -"
                runtime(readFile('reply/handoff.json'), readFile('reply/submission.json'),
                        readFile('image-ref.txt'), actual, handoff)
                archiveArtifacts artifacts:'image-ref.txt,reply/submission.json,reply/handoff.json', allowEmptyArchive:false
            }
        }
    }
}

@NonCPS
private void checkStage(String raw, String name, Map actual) {
    def doc = new JsonSlurperClassic().parseText(raw)
    if (doc.stage != name || doc.complete != true || doc.outcome != 'PASS' || doc.exit_code != 0 ||
            doc.job != actual.job || doc.build != actual.build || doc.commit != actual.commit) {
        throw new IllegalStateException('Wrong App check evidence')
    }
}

@NonCPS
private void runtime(String raw, String observed, String ref, Map actual, String handoff) {
    def receipt = new JsonSlurperClassic().parseText(observed)
    def proof = new JsonSlurperClassic().parseText(raw)
    def load = proof.isolated_load
    if (receipt.status != 'CANDIDATE_READ_BACK' || receipt.handoff_sha256 != handoff ||
            receipt.queue != actual.queue || !ref.endsWith("IMAGE_DIGEST=$receipt.image_digest\n") ||
            proof.job != actual.job || proof.build != actual.build || proof.commit != actual.commit ||
            proof.library != actual.library || proof.candidate.manifest != receipt.image_digest ||
            load.manifest != receipt.image_digest || load.binary_verified != true || load.bootstrap_empty != true ||
            load.health != 'PASS' || load.shutdown != 'PASS' || load.cleanup != 'PASS' || load.status != 'PASS' ||
            load.user != '65532:65532' || load.host_mounts != 0 || load.network != 'none' ||
            load.exit_code != 0 || load.oom_killed != false) {
        throw new IllegalStateException('Runtime evidence does not match the uploaded candidate')
    }
}

private void awaitOwner(String target) {
    timeout(time: 20, unit: 'MINUTES') {
        waitUntil(initialRecurrencePeriod:2000, quiet:true) {
            if (fileExists('reply/failed')) { error('App candidate owner stopped') }
            fileExists(target)
        }
    }
}
