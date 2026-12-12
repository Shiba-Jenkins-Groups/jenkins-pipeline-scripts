import groovy.json.JsonOutput

def root = new File(args ? args[0] : '.').canonicalFile
def job = 'shiba-release-automation/shiba-go-ditch-api-project-prod-provisional-rollback'
def manual = [[_class: 'hudson.model.Cause$UserIdCause', userId: 'reviewed-owner']]
def operation = '34567890-1234-4234-8234-000000000001'
def commit = 'b' * 40
def review = 'c' * 64
def config = [enabled: true, nodeLabel: 'fixture-owner', stateDirectory: '/fixture/state',
    dockerEngineId: 'fixture-engine', receiptKeyCredentials: 'receipt-key', scmCredentials: 'checkout-read',
    libraryRevision: 'a' * 40, approver: 'reviewed-owner']

def simulate = { Map options = [:] ->
    def calls = [], writes = [:], archives = []
    def binding = new Binding([env: [JOB_NAME: options.job ?: job, BUILD_NUMBER: '5'],
        params: [INCIDENT_REVIEW_JSON: '{}', EXPECTED_REVIEW_SHA256: options.review ?: review, EXPECTED_OPERATION_ID: operation],
        currentBuild: [getBuildCauses: { options.causes ?: manual }]])
    binding.setVariable('error', { String message -> throw new IllegalStateException(message) })
    ['timeout', 'dir', 'withEnv'].each { name -> binding.setVariable(name, { Object ignored, Closure body -> body() }) }
    binding.setVariable('node', { String label, Closure body -> assert label == config.nodeLabel; calls << 'owner-node'; body() })
    binding.setVariable('stage', { String name, Closure body -> calls << name; body() })
    binding.setVariable('file', { Map args -> args })
    binding.setVariable('withCredentials', { List credentials, Closure body ->
        assert credentials == [[credentialsId: 'receipt-key', variable: 'RECEIPT_KEY_FILE']]
        calls << 'trusted-key'
        body()
    })
    binding.setVariable('libraryResource', { String name ->
        def path = new File(root, 'resources/' + name)
        assert path.isFile()
        path.getText('UTF-8')
    })
    binding.setVariable('writeFile', { Map value -> writes[value.file] = value.text })
    binding.setVariable('readFile', { String file ->
        assert file == 'qualification.json' && calls.contains('qualified')
        JsonOutput.toJson([payload: [source_commit: options.badIdentity ? 'bad' : commit, operation_id: operation,
            library_revision: config.libraryRevision, operator_review_sha256: review]])
    })
    binding.setVariable('checkout', { Map value ->
        assert value.branches == [[name: commit]] && value.userRemoteConfigs[0].credentialsId == 'checkout-read'
        assert calls.contains('qualified')
        calls << 'exact-checkout'
    })
    binding.setVariable('archiveArtifacts', { Map value -> archives << value })
    binding.setVariable('deleteDir', { -> calls << 'workspace-cleaned' })
    binding.setVariable('sh', { String command ->
        assert new ProcessBuilder('/bin/bash', '-n', '-c', command).start().waitFor() == 0
        if (command.contains(' issue ')) {
            assert writes['control/release-owner-predecessor.py'] && writes['control/release-app-binding-rollback.py']
            assert writes['operator-review.json'] == '{}'
            if (options.badQualification) { throw new IllegalStateException('fixture qualification failed') }
            calls << 'qualified'
        } else {
            assert calls.contains('exact-checkout')
            assert command.contains('rollback-provisional --request grant.json') && command.contains('verify-result')
            calls << 'signed-rollback'
            if (options.badExecution) { throw new IllegalStateException('fixture rollback failed') }
        }
    })
    def failed = false
    try {
        new GroovyShell(binding).parse(new File(root, 'vars/prodProvisionalRollbackPipeline.groovy')).call(config + (options.config ?: [:]))
    } catch (IllegalStateException failure) {
        failed = true
    }
    [calls: calls, archives: archives, failed: failed]
}

def successful = simulate()
assert !successful.failed && successful.calls.count('signed-rollback') == 1
assert successful.calls.count('trusted-key') == 2 && successful.calls[-1] == 'workspace-cleaned'
assert successful.archives[0].artifacts.tokenize(',') == ['qualification.json', 'rollback-receipt.json', 'app-binding-failure.json']

def invalidInputs = [[config: [enabled: false]], [config: [libraryRevision: 'main']], [job: 'wrong/job'], [review: 'invalid'],
    [causes: [[_class: 'hudson.model.Cause$UserIdCause', userId: 'someone-else']]],
    [causes: [[_class: 'org.jenkinsci.plugins.workflow.cps.replay.ReplayCause']]],
    [causes: manual + [[_class: 'hudson.model.Cause$UpstreamCause']]]]
invalidInputs.each { options ->
    def rejected = simulate(options)
    assert rejected.failed && !rejected.calls && !rejected.archives
}
[[badQualification: true], [badIdentity: true]].each { options ->
    def rejected = simulate(options)
    assert rejected.failed && !rejected.calls.contains('exact-checkout') && !rejected.calls.contains('signed-rollback')
    assert rejected.calls[-1] == 'workspace-cleaned'
}
def failed = simulate(badExecution: true)
assert failed.failed && failed.calls.count('signed-rollback') == 1 && failed.calls[-1] == 'workspace-cleaned'
assert failed.archives[0].artifacts.contains('rollback-receipt.json')
println 'PASS 11 LOCAL Jenkins provisional rollback control cases'
