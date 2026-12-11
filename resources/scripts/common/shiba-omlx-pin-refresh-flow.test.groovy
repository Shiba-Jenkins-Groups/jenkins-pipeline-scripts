def library = new File(args[0])
def pipeline = new File(library, 'vars/shibaProdOmlxPinRefreshPipeline.groovy').text
def definition = new XmlSlurper().parse(new File(library, 'docs/shiba-prod-omlx-pin-refresh-job.xml'))
def job = 'shiba-release-automation/shiba-go-ditch-api-project-prod-omlx-pin-refresh'
def revision = 'd7eb7e12568fc06dea19c3134164670574bc7861'
def plan = 'fd5ce3d3959c708f00f3d2b287cbcdb120736e024bc72ae07695e064a651dee9'
def actor = 'claude-code-use'
def cause = [_class: 'hudson.model.Cause$UserIdCause', userId: actor]
def causeUpstream = [_class: 'hudson.model.Cause$UpstreamCause', userId: actor]
def accepted = [EXPECTED_COMMIT: revision, EXPECTED_PLAN_SHA256: plan]
def configuration = [libraryRevision: 'a' * 40]
def releaseNodes = [['node', 'ci-untrusted'], ['node', 'ci-image-builder'], ['node', 'shiba-prod-owner-macos']]

def execute = { Map context, List calls ->
    def build = [getBuildCauses: { context.causes }]
    def binding = new Binding([env: [JOB_NAME: context.job, BUILD_NUMBER: context.buildNumber],
                               params: context.parameters, currentBuild: build])
    binding.setVariable('error', { message -> throw new IllegalStateException(message) })
    ['node', 'stage', 'timeout', 'dir', 'withEnv', 'withCredentials'].each { name ->
        binding.setVariable(name, { value, Closure body ->
            calls << [name, value]
            body()
        })
    }
    ['checkout', 'deleteDir', 'archiveArtifacts', 'stash', 'unstash', 'writeFile', 'file'].each { name ->
        binding.setVariable(name, { parameters = null ->
            calls << [name, parameters]
            parameters
        })
    }
    binding.setVariable('libraryResource', { path ->
        calls << ['libraryResource', path]
        assert path == 'scripts/common/shiba-omlx-pin-refresh.py'
        'stand-in for the independently tested verifier'
    })
    binding.setVariable('input', { parameters ->
        calls << ['input', parameters]
        context.approver
    })
    binding.setVariable('sh', { command ->
        def script = command instanceof Map ? command.script : command
        calls << ['sh', script]
        def checker = new ProcessBuilder('/bin/bash', '-n', '-c', script).redirectErrorStream(true).start()
        assert checker.waitFor() == 0 : checker.inputStream.getText('UTF-8')
        if (script.contains('test_service_control_refresh_omlx_085') ||
            script.contains('scripts/tests/service_control_refresh_omlx_085_test.py')) {
            if (context.candidateFails) { throw new IllegalStateException('synthetic candidate failure') }
        }
        if (command instanceof Map) {
            assert command.returnStatus
            assert script.contains('shiba-omlx-pin-refresh.py apply --bundle signed')
            assert script.contains('--build "$JOB_NAME/$BUILD_NUMBER"')
            assert context.ownerExits : 'an unexpected apply step was attempted'
            return context.ownerExits.remove(0)
        }
    })
    new GroovyShell(binding).parse(pipeline).call(context.config)
    build
}

def request = [job: job, buildNumber: '1', parameters: accepted, config: configuration, causes: [cause], approver: actor]
[
    [job: job + '-copy'],
    [buildNumber: '2'],
    [parameters: accepted + [EXPECTED_COMMIT: 'b' * 40]],
    [parameters: accepted + [EXPECTED_PLAN_SHA256: 'b' * 64]],
    [config: [libraryRevision: 'main']],
    [causes: []],
    [causes: [causeUpstream]],
    [causes: [cause + [userId: 'somebody-else']]],
    [causes: [cause, causeUpstream]],
].each { rejected ->
    def calls = []
    try {
        execute(request + rejected, calls)
        assert false : "route admitted invalid request: ${rejected}"
    } catch (IllegalStateException expected) {
        assert expected.message.contains('One exact manually authorized')
        assert calls.isEmpty()
    }
}

def calls = []
try {
    execute(request + [candidateFails: true], calls)
    assert false : 'candidate failure admitted to signing'
} catch (IllegalStateException expected) {
    assert expected.message == 'synthetic candidate failure'
    assert calls.findAll { it[0] == 'node' } == [releaseNodes[0]]
    assert calls.findAll { it[0] == 'deleteDir' }.size() == 1
    assert !calls.any { it[0] in ['withCredentials', 'archiveArtifacts', 'stash'] }
}

def applySteps = { trace -> trace.findAll { it[0] == 'sh' && it[1].contains('shiba-omlx-pin-refresh.py apply') } }
def credentials = { trace -> trace.findAll { it[0] == 'withCredentials' } }

calls = []
def successfulBuild = execute(request + [ownerExits: [0]], calls)
assert calls.findAll { it[0] == 'node' } == releaseNodes
assert calls.findAll { it[0] == 'deleteDir' }.size() == 3
assert calls.findAll { it[0] == 'checkout' }.collect { it[1].branches[0].name } == [revision]
assert credentials(calls).size() == 1
assert credentials(calls)[0][1][0].credentialsId == 'shiba-auto-release-receipt-key'
assert applySteps(calls).size() == 1
assert !calls.any { it[0] == 'input' }
assert successfulBuild.description.contains('Service Control owner authenticated')

calls = []
execute(request + [ownerExits: [42, 0]], calls)
assert calls.findAll { it[0] == 'node' } == releaseNodes
assert credentials(calls).size() == 1
assert calls.findAll { it[0] == 'stash' }.collect { it[1].name } == ['verified-omlx-candidate', 'signed-omlx-maintenance']
assert calls.findAll { it[0] == 'input' }.collect { it[1].submitter } == [actor]
assert applySteps(calls).size() == 2
assert applySteps(calls)[0][1].contains('--output owner-registration.json')
assert applySteps(calls)[1][1].contains('--output owner-registration-after-confirmation.json')
def approvalIndex = calls.findIndexOf { it[0] == 'input' }
assert calls.findIndexOf { it[0] == 'archiveArtifacts' && it[1].artifacts == 'owner-registration.json' } < approvalIndex
assert calls.indexOf(applySteps(calls)[0]) < approvalIndex && approvalIndex < calls.indexOf(applySteps(calls)[1])

for (failure in [[expected: 'stopped (exit 19)', exits: [19], actor: actor, prompts: 0, attempts: 1],
                 [expected: 'original approver', exits: [42], actor: 'different-user', prompts: 1, attempts: 1],
                 [expected: 'stopped (exit 42)', exits: [42, 42], actor: actor, prompts: 1, attempts: 2]]) {
    calls = []
    try {
        execute(request + [ownerExits: failure.exits, approver: failure.actor], calls)
        assert false : "route accepted failure: ${failure.expected}"
    } catch (IllegalStateException expected) {
        assert expected.message.contains(failure.expected)
        assert calls.count { it[0] == 'input' } == failure.prompts
        assert applySteps(calls).size() == failure.attempts
        assert calls.findAll { it[0] == 'deleteDir' }.size() == 3
    }
}

assert definition.definition.'@class'.text() == 'org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition'
assert definition.definition.sandbox.text() == 'true'
assert definition.triggers.children().size() == 0
assert definition.properties.children().collect { it.name() }.containsAll([
    'org.jenkinsci.plugins.workflow.job.properties.DisableConcurrentBuildsJobProperty',
    'org.jenkinsci.plugins.workflow.job.properties.DisableResumeJobProperty',
])
assert definition.properties.'hudson.model.ParametersDefinitionProperty'.parameterDefinitions.children()
    .collect { it.name.text() } as Set == accepted.keySet()
assert definition.definition.script.text().contains("jenkins-pipeline@__LIBRARY_REVISION__")
assert !pipeline.contains('build(job:') && !pipeline.contains('docker compose') && !pipeline.contains('git push')
println 'PASS exact one-shot authorization, isolated verification/signing/owner nodes, same-build mode confirmation and no release downstreams'
