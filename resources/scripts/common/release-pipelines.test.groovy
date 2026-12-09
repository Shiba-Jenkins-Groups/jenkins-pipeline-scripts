import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic

// Plain Groovy mocks only: sh, checkout, build, node and credentials NEVER run.
def root = new File(args ? args[0] : '.').canonicalFile
def product = 'shiba-go-ditch-api-project'
def releaseFolder = 'shiba-release-automation'
def sourceCommit = 'b' * 40
def releaseParams = [RELEASE_DEVELOP_BUILD: '188', RELEASE_DEVELOP_COMMIT: sourceCommit]
def userCause = [_class: 'hudson.model.Cause$UserIdCause', userId: 'reviewer']
def upstreamCause = [_class: 'hudson.model.Cause$UpstreamCause', upstreamProject: product + '/develop', upstreamBuild: 188]
def config = [enabled: true, approvers: ['reviewer'], jenkinsApiUrl: 'http://jenkins.invalid',
    jenkinsReadCredentials: 'read', harborCredentials: 'harbor', harborApiUrl: 'http://harbor.invalid',
    scmCredentials: 'scm', mergeCredentials: 'merge', approvalKeyCredentials: 'approval', receiptKeyCredentials: 'receipt',
    stateDirectory: '/fake/state', builderLabel: 'builder', deploymentJob: releaseFolder + '/' + product + '-prod-deploy',
    deploymentNodeLabel: 'mac-prod', nodeLabel: 'mac-prod', runtimeRoot: '/fake/runtime', dockerEngineId: 'fake-engine', libraryRevision: 'f' * 40,
    finalizationStateDirectory: '/fake/finalization', finalizationWriterCredentials: 'tag-writer', nexusCredentials: 'nexus', nexusBaseUrl: 'http://nexus.invalid']

def simulate = { String filename, Map options = [:] ->
    boolean deploy = filename == 'prodDeploymentPipeline.groovy'
    def calls = [], credentialGroups = [], inspectedBuilds = [], archives = [], written = [:]
    def releaseEnv = [:]
    def binding = new Binding()
    binding.setVariable('env', [JOB_NAME: releaseFolder + '/' + product + (deploy ? '-prod-deploy' : '-auto-release'), BUILD_NUMBER: '1'])
    def requested = options.containsKey('releaseParams') ? options.releaseParams :
        (deploy || options.recoveryParams ? [:] : releaseParams)
    binding.setVariable('params', [SIGNED_RELEASE_REQUEST: '{}'] + requested + (options.recoveryParams ?: [:]))
    def directCause = options.replay ? [_class: 'org.jenkinsci.plugins.workflow.cps.replay.ReplayCause', userId: 'reviewer'] :
        userCause + (options.badUser ? [userId: 'intruder'] : [:])
    def ownerCause = [_class: 'org.jenkinsci.plugins.workflow.support.steps.build.BuildUpstreamCause',
        upstreamProject: releaseFolder + '/' + product + '-auto-release', upstreamBuild: 188]
    def causes = options.containsKey('causes') ? options.causes :
        [options.wrongCause ? upstreamCause + [upstreamProject: 'untrusted'] : deploy ? ownerCause : directCause]
    if (options.multipleCause) { causes += [upstreamCause] }
    binding.setVariable('currentBuild', [getBuildCauses: { String type = null ->
        type ? causes.findAll { it._class == type } : causes
    }])
    binding.setVariable('error', { String message -> throw new IllegalStateException(message) })
    ['properties', 'archiveArtifacts', 'checkout', 'writeFile'].each { name ->
        binding.setVariable(name, { Object value ->
            calls << name
            if (name == 'writeFile') {
                written[value.file.toString()] = value.text
                calls << 'write:' + value.file
            }
            if (name == 'archiveArtifacts') {
                if (options.archiveFailure) { throw new IllegalStateException('archive unavailable') }
                archives.addAll(value.artifacts.toString().tokenize(','))
            }
        })
    }
    binding.setVariable('deleteDir', { -> calls << 'deleteDir' })
    ['disableConcurrentBuilds', 'pipelineTriggers', 'upstream', 'usernamePassword', 'file', 'text', 'string', 'parameters'].each { name ->
        binding.setVariable(name, { Object... value -> [step: name] })
    }
    ['node', 'dir', 'withCredentials', 'timeout'].each { name ->
        binding.setVariable(name, { Object value, Closure body -> body() })
    }
    binding.setVariable('withEnv', { List entries, Closure body ->
        def previous = releaseEnv.clone()
        entries.each { entry ->
            def (name, value) = entry.toString().split('=', 2)
            releaseEnv[name] = value
        }
        try { body() } finally { releaseEnv = previous }
    })
    ['usernamePassword', 'file'].each { name ->
        binding.setVariable(name, { Map value -> [step: name] + value })
    }
    binding.setVariable('withCredentials', { List values, Closure body ->
        def ids = values.collect { it.credentialsId }
        credentialGroups << ids
        if (options.missingCredential && ids.contains(options.missingCredential)) {
            throw new IllegalStateException('fake missing credential')
        }
        body()
    })
    binding.setVariable('stage', { String name, Closure body ->
        calls << name
        if (name == options.failStage) { throw new IllegalStateException('fake failed stage') }
        body()
    })
    binding.setVariable('pwd', { -> '/fake/workspace' })
    binding.setVariable('libraryResource', { String name -> '# fake trusted resource' })
    binding.setVariable('sh', { Object script ->
        calls << script.toString()
        if (options.preflightFailure && script.toString().contains('release-preflight.py')) {
            throw new IllegalStateException('fake invalid bound credential')
        }
        if (script.toString().contains('release-evidence.py" inspect')) {
            inspectedBuilds << [branch: releaseEnv.RELEASE_BRANCH, build: releaseEnv.RELEASE_BUILD]
            if (releaseEnv.RELEASE_BRANCH == 'develop' && options.evidenceFailure) {
                throw new IllegalStateException(options.evidenceFailure)
            }
        }
    })
    binding.setVariable('waitForBuild', { Map values ->
        assert values.runId == product + '/develop#188'
        calls << 'waitForBuild'
        [result: options.upstreamResult ?: 'SUCCESS']
    })
    binding.setVariable('build', { Map values ->
        calls << 'build:' + values.job
        [number: 103, result: options.prodResult ?: 'SUCCESS']
    })
    binding.setVariable('input', { Map values ->
        calls << 'input'
        [APPROVER: options.badApprover ? 'intruder' : 'reviewer', REASON: 'offline exact CVE review']
    })
    binding.setVariable('readFile', { String path ->
        if (path.endsWith('source-status.json')) { return JsonOutput.toJson([
            decision: options.sourceStatus ?: 'NEW', source_commit: 'b' * 40, merge_commit: 'c' * 40]) }
        if (path.endsWith('review.json')) { return JsonOutput.toJson([decision: options.review ?: 'PASS', findings: [fake: [:]]]) }
        if (path.endsWith('runtime-receipt.json')) { return JsonOutput.toJson([payload: [status: 'SUCCESS']]) }
        if (path.endsWith('promotion.json')) { return JsonOutput.toJson([payload: [merge_commit: 'b' * 40]]) }
        if (path.endsWith('identity.json')) {
            def commit = path.contains('/develop/') && options.wrongDevelopSha ||
                path.contains('/prod/') && options.wrongProdSha ? 'c' * 40 : sourceCommit
            return JsonOutput.toJson([commit: commit,
                                      version: '1.0.32', digest: 'sha256:' + 'd' * 64,
                                      library_revision: config.libraryRevision])
        }
        return '{}'
    })
    def failed = false
    try {
        def pipeline = new GroovyShell(binding).parse(new File(root, 'vars/' + filename))
        pipeline.call(config + (options.disabled ? [enabled: false] : [:]))
    } catch (IllegalStateException expected) {
        failed = true
    }
    assert !calls.contains('properties'): "${filename} must leave Job properties to JCasC"
    [calls: calls, credentialGroups: credentialGroups, inspectedBuilds: inspectedBuilds,
     written: written, archives: archives, failed: failed]
}

int tests = 0
def preflight = simulate('autoReleasePipeline.groovy')
assert !preflight.failed
def allCredentials = ['read', 'harbor', 'scm', 'merge', 'tag-writer', 'nexus', 'approval', 'receipt']
assert preflight.credentialGroups[0] == allCredentials
assert preflight.calls.indexOf('python3 control/release-preflight.py') < preflight.calls.indexOf('develop: Complete Build Evidence')
assert preflight.calls.findIndexOf { it.toString().contains('check-routing') } < preflight.calls.indexOf('develop: Complete Build Evidence')
tests++
for (options in allCredentials.collect { [missingCredential: it] } + [[preflightFailure: true]]) {
    def rejected = simulate('autoReleasePipeline.groovy', options)
    assert rejected.failed
    assert !rejected.calls.contains('develop: Complete Build Evidence')
    assert !rejected.calls.contains('checkout')
    assert !rejected.calls.any { it.toString().startsWith('build:') }
    tests++
}
for (options in [[:], [prodResult: 'FAILURE'], [review: 'BLOCKED'], [failStage: 'develop: Release Gate']]) {
    def cleaned = simulate('autoReleasePipeline.groovy', options)
    assert cleaned.calls.count('deleteDir') == 1
    assert cleaned.calls[-2] == 'archiveArtifacts'
    assert cleaned.calls[-1] == 'deleteDir'
    tests++
}
def retained = simulate('autoReleasePipeline.groovy', [archiveFailure: true])
assert retained.failed && !retained.calls.contains('deleteDir')
tests++
def recovery = [SOURCE_BUILD: '188', EXPECTED_COMMIT: 'b' * 40]
def recovered = simulate('autoReleasePipeline.groovy', [recoveryParams: recovery])
assert !recovered.failed
assert recovered.calls.count('waitForBuild') == 1
assert !recovered.archives.contains('release-authorization.json')
assert recovered.calls.any { it.toString().contains('release-promotion.py recover') }
assert !recovered.calls.any { it.toString().contains('release-promotion.py promote') }
tests++
def deploymentRecovery = recovery + [RECOVER_COORDINATOR_BUILD: '53', RECOVER_OWNER_BUILD: '19']
def deployedRecovery = simulate('autoReleasePipeline.groovy', [recoveryParams: deploymentRecovery])
assert !deployedRecovery.failed
assert !deployedRecovery.archives.contains('release-authorization.json')
assert deployedRecovery.calls.count('build:' + releaseFolder + '/' + product + '-prod-deploy') == 1
assert !deployedRecovery.calls.contains('build:' + product + '/prod')
assert !deployedRecovery.calls.contains('Promote Verified Commit')
assert !deployedRecovery.calls.contains('Finalize Revalidated PROD Candidate')
assert deployedRecovery.calls.any { it.toString().contains('release-recovery.py collect') }
assert deployedRecovery.calls.any { it.toString().contains('release-recovery.py handoff') }
tests++
for (options in [[recoveryParams: deploymentRecovery, badUser: true], [recoveryParams: deploymentRecovery, replay: true],
                 [recoveryParams: recovery + [RECOVER_COORDINATOR_BUILD: '53']],
                 [recoveryParams: [RECOVER_COORDINATOR_BUILD: '53', RECOVER_OWNER_BUILD: '19']],
                 [recoveryParams: deploymentRecovery, failStage: 'Revalidate Original Finalized Release'],
                 [recoveryParams: deploymentRecovery, failStage: 'Verify Existing Published Artifact']]) {
    def rejected = simulate('autoReleasePipeline.groovy', options)
    assert rejected.failed
    assert !rejected.calls.any { it.toString().startsWith('build:') }
    tests++
}
for (options in [[recoveryParams: recovery, badUser: true],
                 [recoveryParams: [SOURCE_BUILD: '188']],
                 [recoveryParams: [SOURCE_BUILD: '-1', EXPECTED_COMMIT: 'b' * 40]],
                 [recoveryParams: recovery, upstreamResult: 'FAILURE'],
                 [recoveryParams: [SOURCE_BUILD: '188', EXPECTED_COMMIT: 'c' * 40]]]) {
    def rejected = simulate('autoReleasePipeline.groovy', options)
    assert rejected.failed
    assert !rejected.calls.any { it.toString().contains('release-promotion.py promote') || it.toString().startsWith('build:') }
    tests++
}
def result = simulate('autoReleasePipeline.groovy')
assert !result.failed
assert !result.calls.contains('waitForBuild')
assert result.inspectedBuilds == [[branch: 'develop', build: '188'], [branch: 'prod', build: '103']]
assert result.archives.count('release-authorization.json') == 1
def authorization = new JsonSlurperClassic().parseText(result.written['release-authorization.json'])
assert authorization.authorized_by == 'reviewer'
assert authorization.source_job == product + '/develop' && authorization.source_build == 188
assert authorization.source_commit == sourceCommit
assert authorization.coordinator_job == releaseFolder + '/' + product + '-auto-release' && authorization.coordinator_build == '1'
assert result.calls.indexOf('develop: Release Gate') < result.calls.indexOf('write:release-authorization.json')
assert result.calls.indexOf('write:release-authorization.json') < result.calls.indexOf('Promote Verified Commit')
assert result.calls.count('build:' + product + '/prod') == 1
assert result.calls.count('build:' + releaseFolder + '/' + product + '-prod-deploy') == 1
assert !result.calls.contains('develop: All Severity Scans')
assert result.calls.any { it.toString().contains('--lean-develop') }
assert result.calls.any { it.toString().contains('bind-source') }
assert result.calls.indexOf('prod: Release Gate') < result.calls.indexOf('Finalize Revalidated PROD Candidate')
assert result.calls.indexOf('Finalize Revalidated PROD Candidate') < result.calls.indexOf('Authorize Deployment Handoff')
tests++
def selected = simulate('autoReleasePipeline.groovy', [releaseParams: releaseParams + [RELEASE_DEVELOP_BUILD: '123456789']])
assert !selected.failed && !selected.calls.contains('waitForBuild')
assert selected.inspectedBuilds.first() == [branch: 'develop', build: '123456789']
assert new JsonSlurperClassic().parseText(selected.written['release-authorization.json']).source_build == 123456789
tests++
def duplicate = simulate('autoReleasePipeline.groovy', [sourceStatus: 'FINALIZED_DUPLICATE'])
assert !duplicate.failed
assert !duplicate.calls.contains('Prepare Managed Release Prerequisites')
assert !duplicate.calls.contains('Promote Verified Commit')
assert !duplicate.calls.any { it.toString().startsWith('build:') }
tests++
for (options in [[disabled: true], [wrongCause: true],
                 [failStage: 'develop: Release Gate'], [review: 'BLOCKED'],
                 [review: 'NEEDS_APPROVAL', badApprover: true]]) {
    result = simulate('autoReleasePipeline.groovy', options)
    assert result.failed
    assert !result.calls.any { it.toString().contains('release-promotion.py promote') || it.toString().startsWith('build:') }
    tests++
}
def timerCause = [_class: 'hudson.triggers.TimerTrigger$TimerTriggerCause']
def rejectedCauses = [[], [upstreamCause], [timerCause], [userCause, upstreamCause],
                      [userCause, timerCause], [userCause, userCause]]
def invalidInputs = [[:], [RELEASE_DEVELOP_BUILD: '188'], [RELEASE_DEVELOP_COMMIT: sourceCommit],
    releaseParams + [RELEASE_DEVELOP_BUILD: '0'], releaseParams + [RELEASE_DEVELOP_BUILD: '0188'],
    releaseParams + [RELEASE_DEVELOP_BUILD: '1000000000'], releaseParams + [RELEASE_DEVELOP_COMMIT: 'b' * 39],
    releaseParams + [RELEASE_DEVELOP_COMMIT: sourceCommit.toUpperCase()],
    releaseParams + [RELEASE_DEVELOP_BUILD: ' 188'], releaseParams + [RELEASE_DEVELOP_COMMIT: sourceCommit + ' ']]
def mixedInputs = [recovery, deploymentRecovery, [RECOVER_OWNER_BUILD: '19'],
    [REBUILD_PROD_COMMIT: sourceCommit, PUBLISHED_COORDINATOR_BUILD: '74'],
    [APP_BINDING_REPAIR_OWNER_BUILD: '19'], [APP_BINDING_105_OBSERVE: '105'], [REVALIDATE_FINALIZED_IMAGE: 'false']]
for (options in rejectedCauses.collect { [causes: it] } + [[badUser: true], [replay: true]] +
                invalidInputs.collect { [releaseParams: it] } +
                mixedInputs.collect { [releaseParams: releaseParams, recoveryParams: it] }) {
    def rejected = simulate('autoReleasePipeline.groovy', options)
    assert rejected.failed && rejected.inspectedBuilds.empty && rejected.credentialGroups.empty
    assert !rejected.calls.contains('waitForBuild') && !rejected.calls.any { it.toString().startsWith('build:') }
    assert !rejected.written.containsKey('release-authorization.json')
    tests++
}
for (options in [[evidenceFailure: 'Jenkins build is still running'], [evidenceFailure: 'Jenkins build returned FAILURE'],
                 [evidenceFailure: 'Jenkins returned 404 for exact develop build'], [wrongDevelopSha: true],
                 [failStage: 'develop: Release Gate']]) {
    def rejected = simulate('autoReleasePipeline.groovy', options)
    assert rejected.failed && rejected.inspectedBuilds == [[branch: 'develop', build: '188']]
    assert !rejected.calls.contains('waitForBuild') && !rejected.calls.contains('Promote Verified Commit')
    assert !rejected.written.containsKey('release-authorization.json')
    assert !rejected.calls.any { it.toString().startsWith('build:') }
    tests++
}
for (options in [[prodResult: 'FAILURE'], [wrongProdSha: true], [failStage: 'prod: All Severity Scans'], [failStage: 'Finalize Revalidated PROD Candidate']]) {
    result = simulate('autoReleasePipeline.groovy', options)
    assert result.failed
    assert !result.calls.contains('build:' + releaseFolder + '/' + product + '-prod-deploy')
    tests++
}
result = simulate('autoReleasePipeline.groovy', [review: 'NEEDS_APPROVAL'])
assert result.failed && result.calls.count('input') == 0 // Lean develop cannot be waived into PROD.
tests++
assert !simulate('prodDeploymentPipeline.groovy').failed
tests++
for (options in [[disabled: true], [wrongCause: true], [multipleCause: true], [failStage: 'Verify Signed Deployment Request']]) {
    result = simulate('prodDeploymentPipeline.groovy', options)
    assert result.failed
    assert !result.calls.any { it.toString().contains('release-deploy.py deploy') }
    tests++
}
println "PASS: ${tests} offline Pipeline control-flow cases (not Jenkins CPS integration)"
