import groovy.json.JsonOutput

def root = new File(args ? args[0] : '.').canonicalFile
def product = 'shiba-go-ditch-api-project'
def coordinator = 'shiba-release-automation/' + product + '-auto-release'
def deployment = 'shiba-release-automation/' + product + '-prod-deploy'
def source = 'a' * 40
def commit = 'b' * 40
def digest = 'sha256:' + 'c' * 64
def image = "localhost:9290/${product}/prod/1.1.60@${digest}"
def config = [enabled: true, preparedReleaseEnabled: true, approvers: ['release-user'],
    libraryRevision: 'd' * 40, deploymentJob: deployment]
['jenkinsApiUrl', 'jenkinsReadCredentials', 'harborCredentials', 'harborApiUrl', 'scmCredentials',
 'mergeCredentials', 'approvalKeyCredentials', 'receiptKeyCredentials', 'stateDirectory', 'builderLabel',
 'deploymentNodeLabel', 'finalizationStateDirectory', 'finalizationWriterCredentials', 'nexusCredentials',
 'nexusBaseUrl'].each { config[it] = 'fixture-' + it }

def run = { String mode, Map options = [:] ->
    def calls = [], errors = []
    def binding = new Binding()
    binding.setVariable('env', [JOB_NAME: coordinator, BUILD_NUMBER: '51'])
    binding.setVariable('params', [PROD_RELEASE_MODE: mode, PREPARED_COORDINATOR_BUILD: mode == 'resume' ? (options.preparedBuild ?: '50') : '',
        RELEASE_DEVELOP_BUILD: '43', RELEASE_DEVELOP_COMMIT: source])
    binding.setVariable('currentBuild', [getBuildCauses: { ->
        [[_class: 'hudson.model.Cause$UserIdCause', userId: options.user ?: 'release-user']]
    }])
    binding.setVariable('error', { String message -> throw new IllegalStateException(message) })
    ['node', 'dir', 'withEnv', 'withCredentials', 'timeout'].each { name ->
        binding.setVariable(name, { Object value, Closure body -> body() })
    }
    binding.setVariable('withEnv', { List values, Closure body -> calls.addAll(values.collect { it.toString() }); body() })
    binding.setVariable('stage', { String name, Closure body -> calls << name; body() })
    binding.setVariable('pwd', { -> '/fixture/workspace' })
    ['usernamePassword', 'file', 'text', 'string', 'checkout', 'writeFile', 'publishHTML'].each { name ->
        binding.setVariable(name, { Map values -> values })
    }
    binding.setVariable('archiveArtifacts', { Map values -> calls << 'artifact:' + values.artifacts })
    binding.setVariable('libraryResource', { String path ->
        def resource = new File(root, 'resources/' + path)
        assert resource.isFile()
        resource.getText('UTF-8')
    })
    binding.setVariable('readFile', { String path ->
        if (path.endsWith('identity.json')) {
            return JsonOutput.toJson([commit: path.startsWith('/fixture/workspace/develop') ? source : commit])
        }
        if (path.endsWith('review.json')) {
            return JsonOutput.toJson([decision: options.needsApproval && path.contains('/prod/') ? 'NEEDS_APPROVAL' : 'PASS'])
        }
        if (path == 'promotion.json') {
            return JsonOutput.toJson([payload: [merge_commit: commit]])
        }
        if (path == 'source-status.json') {
            return JsonOutput.toJson([decision: 'NEW'])
        }
        if (path == 'resumed-candidate.json') {
            return JsonOutput.toJson([prod_build: 45, commit: commit, digest: digest, image: image])
        }
        if (path == 'prod/evidence/evidence.json') {
            return JsonOutput.toJson([image_digest: options.changedDigest ? 'sha256:' + 'e' * 64 : digest,
                immutable_image: image])
        }
        if (path == 'deployment-request.json') {
            return 'fixture-signed-deployment'
        }
        throw new IllegalStateException('Unexpected fixture file ' + path)
    })
    binding.setVariable('sh', { String command ->
        calls << command
        if (options.archiveFails && command.contains('python3 control/release-nexus-evidence.py')) {
            throw new IllegalStateException('fixture Nexus archive unavailable')
        }
        if (options.finalizationFails && command.contains('python3 control/release-finalization.py')) {
            throw new IllegalStateException('fixture finalization failed')
        }
    })
    binding.setVariable('deleteDir', { -> calls << 'cleanup' })
    binding.setVariable('catchError', { Map settings, Closure body ->
        try {
            body()
        } catch (IllegalStateException failure) {
            assert settings.buildResult == 'SUCCESS' && settings.stageResult == 'UNSTABLE'
            assert settings.catchInterruptions == false
            calls << 'unstable:' + failure.message
        }
    })
    binding.setVariable('build', { Map request ->
        calls << 'build:' + request.job
        [result: request.job == deployment && options.deployFails ? 'FAILURE' : 'SUCCESS', number: 45]
    })
    try {
        new GroovyShell(binding).parse(new File(root, 'vars/autoReleasePipeline.groovy')).call(config + (options.config ?: [:]))
    } catch (IllegalStateException problem) {
        errors << problem.message
    }
    [calls: calls, errors: errors]
}

def prepare = run('prepare')
assert !prepare.errors
assert prepare.calls.any { it.endsWith(' --configuration-only') }
assert prepare.calls.contains('Seal Candidate for Later Authorized Deployment')
assert prepare.calls.contains('build:' + product + '/prod')
assert !prepare.calls.contains('Finalize Revalidated PROD Candidate')
assert !prepare.calls.contains('Archive Nexus Product Delivery Evidence')
assert !prepare.calls.contains('Authorize Deployment Handoff')
assert !prepare.calls.contains('build:' + deployment)

def resume = run('resume')
assert !resume.errors
assert !resume.calls.any { it.endsWith(' --configuration-only') }
assert resume.calls.contains('Load Exact Prepared Candidate')
assert !resume.calls.contains('Promote Verified Commit')
assert !resume.calls.contains('build:' + product + '/prod')
def finalization = resume.calls.find { it.contains('python3 control/release-finalization.py') }
assert finalization.indexOf('chmod 700 "$GIT_ASKPASS"') in 0..<finalization.indexOf('python3 control/release-finalization.py')
assert resume.calls.contains('Authorize Deployment Handoff')
assert resume.calls.count('build:' + deployment) == 1

def fallback = [coordinatorBuild: '50', developBuild: '43', sourceCommit: source, libraryRevision: 'f' * 40,
    prodBuild: '45', prodCommit: commit, digest: digest]
def previous = run('resume', [config: [priorPreparation: fallback]])
assert !previous.errors && previous.calls.contains('PREPARED_LIBRARY=' + fallback.libraryRevision)
assert previous.calls.count('build:' + deployment) == 1
def different = run('resume', [preparedBuild: '49', config: [priorPreparation: fallback]])
assert !different.errors && different.calls.contains('PREPARED_LIBRARY=' + config.libraryRevision)
def wrongSource = run('resume', [config: [priorPreparation: fallback + [sourceCommit: 'e' * 40]]])
assert wrongSource.errors == ['Prior prepared release differs from its trusted source']
assert !wrongSource.calls
def wrongImage = run('resume', [config: [priorPreparation: fallback + [digest: 'sha256:' + 'e' * 64]]])
assert wrongImage.errors == ['Prior prepared release differs from its trusted PROD candidate']
assert !wrongImage.calls.contains('Authorize Deployment Handoff') && !wrongImage.calls.contains('build:' + deployment)

def changed = run('resume', [changedDigest: true])
assert changed.errors == ['The freshly verified PROD image differs from the prepared candidate']
assert !changed.calls.contains('Authorize Deployment Handoff')
assert !changed.calls.contains('build:' + deployment)

def blocked = run('prepare', [needsApproval: true])
assert blocked.errors == ['Candidate preparation requires a passing gate without a new vulnerability exception']
assert !blocked.calls.contains('Seal Candidate for Later Authorized Deployment')
assert !blocked.calls.contains('build:' + deployment)

def normal = run('')
assert !normal.errors
assert normal.calls.contains('Promote Verified Commit')
assert normal.calls.contains('build:' + product + '/prod')
assert normal.calls.count('build:' + deployment) == 1

def unauthorized = run('prepare', [user: 'other'])
assert unauthorized.errors == ['Normal release requires one authorized user, exact develop build and full commit']
assert !unauthorized.calls
println 'Prepared coordinator route: 10 cases passed.'

def assertArchiveBeforeHandoff = { calls ->
    def finalized = calls.indexOf('Finalize Revalidated PROD Candidate')
    def archived = calls.indexOf('Archive Nexus Product Delivery Evidence')
    def handoff = calls.indexOf('Authorize Deployment Handoff')
    def owner = calls.indexOf('build:' + deployment)
    assert finalized >= 0 && finalized < archived && archived < handoff && handoff < owner
    def cmd = calls.find { it.contains('python3 control/release-nexus-evidence.py') }
    assert cmd.contains('--promotion promotion.json --finalization finalization.json')
    assert !cmd.contains('deployment-request.json') && !cmd.contains('runtime-receipt.json')
}

['', 'resume'].each { mode ->
    def delivered = run(mode)
    assert !delivered.errors
    assertArchiveBeforeHandoff(delivered.calls)
    assert delivered.calls.indexOf('artifact:nexus-delivery-evidence.json') in
        (delivered.calls.indexOf('Archive Nexus Product Delivery Evidence') + 1)..<delivered.calls.indexOf('Authorize Deployment Handoff')

    def ownerUnavailable = run(mode, [deployFails: true])
    assert ownerUnavailable.errors == ['PROD runtime deployment failed; inspect its receipt']
    assertArchiveBeforeHandoff(ownerUnavailable.calls)
    assert ownerUnavailable.calls.contains('artifact:nexus-delivery-evidence.json')

    def archiveUnavailable = run(mode, [archiveFails: true])
    assert !archiveUnavailable.errors
    assertArchiveBeforeHandoff(archiveUnavailable.calls)
    assert archiveUnavailable.calls.contains('unstable:fixture Nexus archive unavailable')
    assert !archiveUnavailable.calls.contains('artifact:nexus-delivery-evidence.json')

    def finalizationUnavailable = run(mode, [finalizationFails: true])
    assert finalizationUnavailable.errors == ['fixture finalization failed']
    assert !finalizationUnavailable.calls.contains('Archive Nexus Product Delivery Evidence')
    assert !finalizationUnavailable.calls.contains('build:' + deployment)
}
println 'Nexus product archive route: 8 cases passed across normal and prepared-resume releases.'
