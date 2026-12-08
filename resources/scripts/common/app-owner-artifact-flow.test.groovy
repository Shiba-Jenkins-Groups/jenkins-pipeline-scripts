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

// Execute the candidate shell twice with the image's inherited caches unusable.
def candidateShell = calls.find { it[0] == 'sh' && it[1].contains('go test') }[1]
def fixture = java.nio.file.Files.createTempDirectory('shiba-owner-cache-test-').toFile()
try {
    def blocked = new File(fixture, 'unusable-cache')
    blocked.text = 'not a directory\n'
    new File(fixture, 'reviewed-maintenance-source.txt').text = config.sourceCommit + '\n'
    new File(fixture, 'go-pipeline.env').text = '''\
[[ "$GOPATH" == "$WORKSPACE"/.owner-go.*/gopath && -w "$GOPATH" ]]
[[ "$GOCACHE" == "${GOPATH%/*}/build" && -w "$GOCACHE" ]]
[[ "$GOMODCACHE" == "${GOPATH%/*}/modules" && -w "$GOMODCACHE" ]]
[[ "$GOFLAGS" == "-trimpath -modcacherw" ]]
'''
    def scripts = new File(fixture, 'tests')
    assert scripts.mkdir()
    new File(scripts, 'service-control-artifact.sh').text = 'test -w "$GOMODCACHE"\n'
    def bin = new File(fixture, 'bin')
    assert bin.mkdir()
    def go = new File(bin, 'go')
    go.text = '''#!/bin/bash
set -eu
test -w "$GOCACHE"
if [[ "$1" == version ]]; then
    printf 'vcs.revision=%s\\n' "$(cat reviewed-maintenance-source.txt)"
fi
'''
    assert go.setExecutable(true)
    def python = new File(bin, 'python3')
    python.text = '#!/bin/bash\ntest -w "$GOMODCACHE"\n'
    assert python.setExecutable(true)
    2.times {
        def process = new ProcessBuilder('/bin/bash', '-c', candidateShell)
            .directory(fixture).redirectErrorStream(true)
        def environment = process.environment()
        ['GOPATH', 'GOCACHE', 'GOMODCACHE'].each { environment[it] = blocked.absolutePath }
        environment.GOFLAGS = '-trimpath'
        environment.PATH = bin.absolutePath + ':' + environment.PATH
        def running = process.start()
        def output = running.inputStream.getText('UTF-8')
        assert running.waitFor() == 0 : output
    }
    def caches = fixture.listFiles().findAll { it.name.startsWith('.owner-go.') }
    assert caches.size() == 2
    assert caches.every {
        java.nio.file.Files.getPosixFilePermissions(it.toPath()) ==
            java.nio.file.attribute.PosixFilePermissions.fromString('rwx------')
    }
    assert blocked.text == 'not a directory\n'
} finally {
    assert fixture.deleteDir()
}
println 'PASS per-run private Go caches override agent defaults before Go initialization'
