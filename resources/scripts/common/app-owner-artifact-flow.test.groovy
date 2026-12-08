def library = new File(args[0])
def source = new File(library, 'vars/appOwnerArtifactPipeline.groovy').text
def config = [sourceCommit: 'a' * 40, libraryRevision: 'b' * 40]
def job = 'shiba-release-automation/shiba-go-ditch-api-project-owner-artifact-only'
def digest = 'acbaf17cb8dcea382f88b62a464bde95e5107838884bf7b48cc39fea3c8fbf71'
def cause = [_class: 'hudson.model.Cause$UserIdCause', userId: 'claude-code-use']
def approved = [EXPECTED_COMMIT: config.sourceCommit, EXPECTED_TARGET_DIGEST: digest]

def runCase = { String jobName, Map pins, List causes, Map request, List calls, boolean failCandidate = false ->
    def binding = new Binding([env: [JOB_NAME: jobName, BUILD_NUMBER: '17'], params: request,
                              currentBuild: [getBuildCauses: { causes }]])
    binding.setVariable('error', { message -> throw new IllegalStateException(message) })
    ['node', 'stage', 'timeout', 'dir', 'withEnv', 'withCredentials'].each { name ->
        binding.setVariable(name, { value, Closure body -> calls << [name, value]; body() })
    }
    ['archiveArtifacts', 'buildDiscarder', 'checkout', 'deleteDir', 'disableConcurrentBuilds', 'file', 'logRotator',
     'parameters', 'properties', 'stash', 'string', 'unstash', 'writeFile'].each { name ->
        binding.setVariable(name, { Object... values -> calls << [name, values.toList()]; [:] })
    }
    binding.setVariable('libraryResource', { path -> new File(library, "resources/${path}").text })
    binding.setVariable('sh', { command ->
        calls << ['sh', command]
        def syntax = new ProcessBuilder('/bin/bash', '-n', '-c', command.toString()).redirectErrorStream(true).start()
        def output = syntax.inputStream.getText('UTF-8')
        assert syntax.waitFor() == 0 : output
        if (failCandidate && command.contains('go test')) {
            throw new IllegalStateException('synthetic candidate failure')
        }
    })
    new GroovyShell(binding).parse(source).call(pins)
}

for (entry in [[job + '-copy', config, [cause], approved], [job, config, [], approved],
               [job, config, [cause + [userId: 'other']], approved],
               [job, config, [cause + [_class: 'hudson.model.Cause$UpstreamCause']], approved],
               [job, config, [cause, cause], approved],
               [job, config + [sourceCommit: 'develop'], [cause], approved],
               [job, config, [cause], approved + [EXPECTED_TARGET_DIGEST: 'd' * 64]]]) {
    def calls = []
    try {
        runCase(entry[0], entry[1], entry[2], entry[3], calls)
        assert false : 'invalid artifact job request accepted'
    } catch (IllegalStateException expected) {
        assert !calls
    }
}

def failure = []
try {
    runCase(job, config, [cause], approved, failure, true)
    assert false : 'failed candidate admitted to signing'
} catch (IllegalStateException expected) {
    assert failure.findAll { it[0] == 'node' } == [['node', 'ci-untrusted']]
    assert !failure.any { it[0] in ['stash', 'withCredentials', 'archiveArtifacts'] }
}

def calls = []
runCase(job, config, [cause], approved, calls)
assert calls.findAll { it[0] == 'node' } == [['node', 'ci-untrusted'], ['node', 'ci-image-builder']]
assert calls.findAll { it[0] == 'checkout' }.size() == 1
assert calls.find { it[0] == 'checkout' }[1][0].branches[0].name == config.sourceCommit
assert calls.find { it[0] == 'checkout' }[1][0].userRemoteConfigs[0].refspec.contains('refs/heads/codex/prod-app-once-restart')
assert calls.findAll { it[0] == 'withCredentials' }.size() == 1
assert calls.findIndexOf { it[0] == 'unstash' } < calls.findIndexOf { it[0] == 'withCredentials' }
assert calls.findIndexOf { it[0] == 'withCredentials' } < calls.findIndexOf { it[0] == 'archiveArtifacts' }
assert calls.findAll { it[0] == 'deleteDir' }.size() == 2
assert !source.contains('build(job:') && !source.contains('docker build') && !source.contains('git push')
println 'PASS exact manual App owner-only route, isolated build, unprivileged failure and shell syntax'
