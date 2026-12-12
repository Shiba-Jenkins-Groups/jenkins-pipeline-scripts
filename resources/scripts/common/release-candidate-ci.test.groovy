// Offline Declarative-shaped mock. No sh/checkout/publish/credentials actually run.
def libraryRoot = new File(args ? args[0] : '.').canonicalFile
def simulate = { boolean enabled, Map options = [:] ->
    def calls = [], stack = []
    def branch = (options.branch ?: 'prod').toString()
    def environment = [JOB_NAME: options.job ?: "shiba-go-ditch-api-project/${branch}".toString(), BRANCH_NAME: branch, BUILD_NUMBER: '1',
                       BUILD_URL: 'http://offline/build/1/', GIT_COMMIT: 'b' * 40, CHANGE_ID: null]
    def current = [currentResult: 'SUCCESS', durationString: 'offline']
    def appScm = [:]
    def binding = new Binding([env: environment, currentBuild: current, scm: appScm])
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
    def scanWorkspace = false
    binding.setVariable('node', { String label, Closure body ->
        calls << "node:${label}".toString()
        scanWorkspace = true
        try { body() }
        finally { scanWorkspace = false }
    })
    binding.setVariable('checkout', { Object value ->
        if (scanWorkspace) {
            assert value.changelog == false && value.poll == false
            assert value.scm.is(appScm)
            calls << 'checkout-scan'
        } else {
            assert value.is(appScm)
        }
        [GIT_BRANCH: "origin/${branch}", GIT_COMMIT: (scanWorkspace && options.semgrepWrongSource ? 'c' : 'b') * 40]
    })
    binding.setVariable('deleteDir', { -> calls << 'clean-scan' })
    binding.setVariable('stash', { Map value -> calls << 'stash:' + value.name })
    binding.setVariable('unstash', { String name -> calls << 'unstash:' + name })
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
        if (options.prepareFailure && command.contains('nexus-deps.py prepare')) { throw new IllegalStateException('No Nexus') }
        if (options.buildFailure && command.contains('/go-build.sh')) { throw new IllegalStateException('Build is not waivable') }
        if (options.semgrepFailure && command.contains('/semgrep-source-scan.sh')) { throw new IllegalStateException('Semgrep failed') }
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
            nexusDependencies: options.nexus ?: false,
            semgrepSourceScan: options.semgrep ?: false,
            profile: options.profile ?: 'full',
            runtimeVerification: options.compose ? 'container' : null, scanAuthority: options.compose && enabled ? 'coordinator' : null
        ])
    } catch (IllegalStateException expected) {
        failed = true
        failureReason = expected.message ?: expected.class.name
    }
    [calls: calls, failed: failed, failureReason: failureReason, environment: environment, result: current.currentResult]
}
def original = simulate(false)
assert !original.failed
assert original.calls.any { it == 'bash .pipeline/scripts/common/release-finalize.sh' }
assert original.calls.contains('junit')
def candidate = simulate(true)
assert !candidate.failed
assert !candidate.calls.any { it == 'bash .pipeline/scripts/common/release-finalize.sh' }
assert !candidate.calls.contains('junit') // Raw reports archived; no post-stage misattribution.
assert candidate.environment.DO_ARCHIVE_ARTIFACT_PUBLISH == 'false'
assert candidate.environment.DO_ARCHIVE_GIT_TAG == 'false'
assert candidate.calls.any { it.contains('release-candidate.py manifest') }
def capacity = simulate(true, [ciBuilder: true])
assert !capacity.failed
assert capacity.calls.any { it.contains('ci-capacity.py --builder') }
assert capacity.calls.any { it.contains('ci-builder-ensure.sh') }
assert capacity.calls.any { it == 'credential-file:k3s-kubeconfig:KUBECONFIG' }
assert capacity.calls.indexOf(capacity.calls.find { it.contains('ci-capacity.py --builder') }) <
       capacity.calls.indexOf(capacity.calls.find { it.contains('/go-build.sh') })
assert capacity.environment.CI_BUILDX_BUILDER == 'shiba-ci-components-buildkit'
assert capacity.environment.BUILDX_CONFIG == '/home/jenkins/.cache/shiba-ci-components-buildkit-buildx'
assert candidate.environment.CI_BUILDX_BUILDER == null
def lean = simulate(true, [branch: 'develop', lean: true, ciBuilder: true])
assert !lean.failed
assert !lean.calls.any { it.contains('ci-capacity.py --builder') }
assert !lean.calls.any { it.contains('ci-builder-ensure.sh') }
assert lean.environment.CI_BUILDX_BUILDER == null
assert !lean.calls.any { it.contains('release-candidate.py') }
assert !lean.calls.any { it.contains('dependency-check.sh') }
assert !lean.calls.any { it == 'bash .pipeline/scripts/cd.sh docker-build' }
assert !lean.calls.any { it == 'bash .pipeline/scripts/cd.sh deploy' }
assert lean.calls.any { it.contains('/go-build.sh') }
assert lean.calls.any { it.contains('/go-test.sh') }
assert lean.environment.DO_ARTIFACT_PUBLISH == 'false'
assert lean.environment.DO_K3S_VERIFY == 'false'
assert lean.environment.APP_DEVELOP_CI_TIMINGS == 'true'

def semgrepCommand = 'bash scripts/ci/semgrep-source-scan.sh'
def semgrepArtifacts = 'archive:reports/semgrep/semgrep.json,reports/semgrep/semgrep.sarif,reports/semgrep/receipt.json'
assert !lean.calls.contains(semgrepCommand)
def scanned = simulate(true, [branch: 'develop', lean: true, semgrep: true])
assert !scanned.failed && scanned.result == 'SUCCESS'
def secretScan = scanned.calls.indexOf('bash .pipeline/scripts/common/secret-scan.sh')
def sourceScan = scanned.calls.indexOf(semgrepCommand)
def archiveScan = scanned.calls.indexOf(semgrepArtifacts)
def sourceBuild = scanned.calls.findIndexOf { it.contains('/go-build.sh') }
assert secretScan >= 0 && secretScan < sourceScan && sourceScan < archiveScan && archiveScan < sourceBuild
assert scanned.calls.indexOf('node:ci-untrusted') < scanned.calls.indexOf('checkout-scan')
assert scanned.calls.indexOf('checkout-scan') < sourceScan
assert scanned.calls.indexOf('clean-scan') < sourceScan && scanned.calls.lastIndexOf('clean-scan') > archiveScan
def scanFailure = simulate(true, [branch: 'develop', lean: true, semgrep: true, semgrepFailure: true])
assert scanFailure.failed && scanFailure.failureReason == 'Semgrep failed'
assert !scanFailure.calls.any { it.contains('/go-build.sh') || it == semgrepArtifacts }
assert scanFailure.calls.count('clean-scan') == 2
def wrongScanSource = simulate(true, [branch: 'develop', lean: true, semgrep: true, semgrepWrongSource: true])
assert wrongScanSource.failed && wrongScanSource.failureReason == 'Semgrep checkout does not match the build source commit'
assert !wrongScanSource.calls.any { it == semgrepCommand || it == semgrepArtifacts }
println 'PASS: optional Semgrep stage order, archiving, and tool failure on App develop'

def isolated = [branch: 'develop', lean: true, ciBuilder: true, compose: true, semgrep: true, nexus: true]
def dependencyBuild = simulate(true, isolated)
assert !dependencyBuild.failed && dependencyBuild.environment.SHIBA_CI_NEXUS_OFFLINE == '1'
assert dependencyBuild.calls.count('node:shiba-nexus-download') == 1
assert dependencyBuild.calls.count('unstash:locked-downloads') == 2
def expected = ['stash:dependency-locks', 'node:shiba-nexus-download', 'unstash:dependency-locks',
                'python3 -B scripts/ci/nexus-deps.py prepare --wheels', 'stash:locked-downloads',
                'python3 -B scripts/ci/nexus-deps.py restore', 'archive:.nexus-deps/receipt.json',
                'node:ci-untrusted', 'checkout-scan', 'python3 -B scripts/ci/nexus-deps.py restore --wheels-only', semgrepCommand]
def order = expected.collect { dependencyBuild.calls.indexOf(it) }
assert order.min() >= 0 && order == order.toSorted()
def noNexus = simulate(true, isolated + [prepareFailure: true])
assert noNexus.failed && noNexus.failureReason == 'No Nexus' && noNexus.calls.count('clean-scan') == 2
assert !noNexus.calls.any { it.contains('/go-build.sh') || it == semgrepCommand }
def restrictedCandidate = simulate(true, [ciBuilder: true, compose: true, nexus: true])
assert !restrictedCandidate.failed && restrictedCandidate.calls.contains('python3 -B scripts/ci/nexus-deps.py prepare')
assert restrictedCandidate.calls.count('unstash:locked-downloads') == 1
assert !restrictedCandidate.calls.any { it.contains('--wheels') }
assert simulate(false, [nexus: true]).failed
assert !scanned.calls.contains('node:shiba-nexus-download')
println 'PASS: isolated locks, per-run handoff and fail-closed dependency download'

candidate = simulate(true, [testResult: 10])
assert !candidate.failed && candidate.result == 'UNSTABLE'
assert candidate.calls.contains('bash .pipeline/scripts/cd.sh harbor-push')
assert candidate.calls.contains('bash .pipeline/scripts/cd.sh deploy') // ephemeral k3d, not runtime
for (options in [[testResult: 2], [buildFailure: true], [profile: 'ci-only']]) {
    def result = simulate(true, options)
    assert result.failed
    assert !result.calls.any { it == 'bash .pipeline/scripts/common/release-finalize.sh' }
}
println 'PASS: 8 offline candidate/lean-develop/legacy CI flow cases (not Jenkins CPS integration)'

def compose = simulate(true, [compose: true, semgrep: true])
assert !compose.failed
assert !compose.calls.contains(semgrepCommand) && !compose.calls.contains(semgrepArtifacts)
assert compose.environment.APP_DEVELOP_CI_TIMINGS == null
assert compose.calls.contains('python3 .pipeline/scripts/common/runtime-image-verify.py')
assert !compose.calls.any { it.contains('cd.sh deploy') || it.contains('smoke-test.sh') || it.contains("--stage 'Dependency Scan'") || it.contains("--stage 'Image Scan'") || it.contains("--stage 'Harbor Vulnerability Report'") }
assert compose.environment.RELEASE_CANDIDATE_MODE == 'controlled-compose-v2'
assert compose.environment.DO_K3S_VERIFY == 'false'
def recognition = simulate(false, [compose: true, job: 'shiba-go-ditch-recognition-project/prod'])
assert !recognition.failed
assert recognition.calls.contains('python3 .pipeline/scripts/common/runtime-image-verify.py')
assert recognition.calls.contains('bash .pipeline/scripts/common/release-finalize.sh')
assert recognition.calls.any { it.contains('cd.sh image-scan') }
assert !recognition.calls.any { it.contains('cd.sh deploy') || it.contains('input') }
assert simulate(true, [compose: true, job: 'unrelated/prod']).failed
println 'PASS: Compose App/Recognition flows and cross-product denial'
