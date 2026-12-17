// Offline Declarative-shaped mock. No sh/checkout/publish/credentials actually run.
def libraryRoot = new File(args ? args[0] : '.').canonicalFile
def simulate = { boolean enabled, Map options = [:] ->
    def calls = [], stack = []
    def branch = (options.branch ?: 'prod').toString()
    def environment = [JOB_NAME: options.job ?: "shiba-go-ditch-api-project/${branch}".toString(), BRANCH_NAME: branch, BUILD_NUMBER: '1',
                       BUILD_URL: 'http://offline/build/1/', GIT_COMMIT: 'b' * 40, CHANGE_ID: null]
    def current = [currentResult: 'SUCCESS', durationString: 'offline']
    def binding = new Binding([env: environment, currentBuild: current, scm: [:]])
    ['pipeline', 'stages', 'script', 'post', 'always', 'failure', 'unstable', 'success'].each { name ->
        binding.setVariable(name, { Object argument ->
            if (argument instanceof Closure) { argument() }
            else { calls << 'unstable'; current.currentResult = 'UNSTABLE' }
        })
    }
    binding.setVariable('stage', { String name, Closure body ->
        stack << [name: name, skip: false]
        body()
        stack.remove(stack.size() - 1)
    })
    binding.setVariable('steps', { Closure body -> if (!stack.any { it.skip }) { body() } })
    ['when', 'allOf'].each { name -> binding.setVariable(name, { Closure body -> body() }) }
    binding.setVariable('expression', { Closure condition -> if (!condition()) { stack[-1].skip = true } })
    ['agent', 'options'].each { name -> binding.setVariable(name, { Closure body -> }) }
    binding.setVariable('echo', { Object text -> })
    binding.setVariable('error', { String reason -> throw new IllegalStateException(reason) })
    binding.setVariable('checkout', { Object value -> calls << 'checkout'; [GIT_BRANCH: "origin/${branch}", GIT_COMMIT: 'b' * 40] })
    binding.setVariable('libraryResource', { String path -> 'offline resource' })
    binding.setVariable('writeFile', { Map value -> })
    binding.setVariable('archiveArtifacts', { Map value -> calls << 'archive:' + value.artifacts })
    binding.setVariable('junit', { Map value -> calls << 'junit' })
    binding.setVariable('publishHTML', { Map value -> })
    binding.setVariable('fileExists', { String path -> path == 'image-ref.txt' })
    binding.setVariable('readFile', { String path -> 'IMAGE_REF=localhost:9290/shiba-go-ditch-api-project/prod/1.0.32:1\nIMAGE_DIGEST=sha256:' + 'c' * 64 })
    binding.setVariable('cleanWs', { -> calls << 'clean' })
    ['withCredentials', 'withEnv', 'timeout', 'catchError'].each { name ->
        binding.setVariable(name, { Object value, Closure body -> body() })
    }
    binding.setVariable('file', { Map value ->
        calls << "credential-file:${value.credentialsId}:${value.variable}"
        value
    })
    ['usernamePassword', 'string'].each { name -> binding.setVariable(name, { Map value -> value }) }
    binding.setVariable('sh', { Object value ->
        def command = value instanceof Map ? value.script.toString() : value.toString()
        calls << command
        if (command.contains('detect.sh &&')) {
            return "LANGUAGE=go\nBUILD_TOOL=go\nPOLICY_NAME=${branch}\nDO_PROD_DEPLOY=${branch == 'prod'}\nDO_ARTIFACT_PUBLISH=true\nDO_GIT_TAG=true\nDO_PACKAGE=true\nDO_DOCKER_BUILD=true\nDO_SCAN=true\nDO_PUSH=true\nDO_DEPLOY=true\nDO_K3S_VERIFY=true\nDEPLOY_NAMESPACE=${branch == 'prod' ? 'prod' : 'dev'}\nPIPELINE_TRUST=trusted\nDO_SECRET_SCAN=true"
        }
        if (options.buildFailure && command.contains('/go-build.sh')) { throw new IllegalStateException('Build is not waivable') }
        if (command.contains("--stage 'Test'")) { return options.testResult ?: 0 }
        return 0
    })
    def failed = false
    def failureReason = ''
    try {
        new GroovyShell(binding).parse(new File(libraryRoot, 'vars/ciPipeline.groovy')).call([
            controlledReleaseCandidate: enabled, githubCredentials: 'offline-read', harborCredentials: 'offline-harbor',
            releaseFinalizeAfterVerification: true, fastContractCommand: "echo 'offline contract'", deployInputGate: false,
            dockerPruneEnabled: false, ciCapacityBuilder: options.ciBuilder ?: false,
            developLeanFlow: options.lean ?: false,
            profile: options.profile ?: 'full',
            runtimeVerification: options.compose ? 'container' : null, scanAuthority: options.compose && enabled ? 'coordinator' : null
        ])
    } catch (IllegalStateException expected) {
        failed = true
        failureReason = expected.message ?: expected.class.name
    }
    [calls: calls, failed: failed, failureReason: failureReason, environment: environment, result: current.currentResult]
}
// On this pin every former shared-engine call must be rejected before
// checkout, stage execution, a credential lookup, or a downstream action.
// Exercise the isolated positive route in isolated-app-ci.test.groovy.
def attempts = [
    [false,[:]], [true,[:]], [true,[ciBuilder:true]],
    [true,[branch:'develop', lean:true, ciBuilder:true]],
    [true,[testResult:10]],[true,[testResult:2]],[true,[buildFailure:true]],
    [true,[profile:'ci-only']], [true,[compose:true]], [true,[compose:true,ciBuilder:true]],
    [false,[compose:true,job:'shiba-go-ditch-recognition-project/prod']],
    [true,[compose:true,job:'unrelated/prod']]
]
for (attempt in attempts) {
    def result = simulate(attempt[0], attempt[1])
    assert result.failed && result.failureReason=='No admitted candidate route for this job and branch'
    assert result.calls.isEmpty()
}
println 'PASS: 12 retired shared-engine configurations refused without dispatch'
