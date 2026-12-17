// Offline Groovy DSL mock only. No builds, nodes, credentials or network.
import groovy.json.JsonOutput

def job = 'shiba-go-ditch-api-project/prod'
def config = [isolatedAppCandidate:true, controlledReleaseCandidate:true, nexusDependencies:true,
              runtimeVerification:'container', scanAuthority:'coordinator', releaseFinalizeAfterVerification:true]
def actual = [job:job, build:12, queue:25, commit:'a'*40, library:'b'*40]
def pin = actual + [schema:'app-compiler-dispatch/v1', run:'c'*32, tree:'d'*40, version:'2.3.4',
                    source_pack_sha256:'e'*64, dependency_sha256:'f'*64, secret_scan_sha256:'a'*64]
def fail = { String msg -> throw new IllegalStateException(msg) }
def fails = { Closure fn ->
    try { fn() } catch (IllegalStateException expected) { return true }
    false
}
def env = [JOB_NAME:job, BRANCH_NAME:'prod', BUILD_NUMBER:'12']
def used = []
def binding = new Binding([env:env,error:fail,isolatedAppCandidate:{ -> used << 'restricted' }])
def shell = new GroovyShell(binding)
def pipeline = shell.parse(new File('vars/ciPipeline.groovy'))
pipeline.call(config)
assert used == ['restricted']
for (bad in [[isolatedAppCandidate:'true'], [scanAuthority:'none'], [nexusDependencies:false],
             [runtimeVerification:'engine'], [controlledReleaseCandidate:false], [ciStages:[test:false]]]) {
    assert fails { pipeline.call(config + bad) }
}
env.CHANGE_ID = '27'
assert fails { pipeline.call(config) }
env.remove('CHANGE_ID')
assert used == ['restricted']

def lane = shell.parse(new File('vars/isolatedAppCandidate.groovy'))
def invoke = lane.class.getDeclaredMethod('dispatch', Map)
invoke.accessible = true
def work = ''
def calls = []
def imageDigest = 'sha256:' + ('b'*64)
def load = [manifest:imageDigest, binary_verified:true, bootstrap_empty:true, health:'PASS', shutdown:'PASS',
            cleanup:'PASS', status:'PASS', user:'65532:65532', host_mounts:0, network:'none', exit_code:0,
            oom_killed:false]
def response = "IMAGE_REF=localhost:9290/shiba-go-ditch-api-project/prod/2.3.4:12\n" +
               "APP_NAME=shiba-go-ditch-api-project\nBRANCH=prod\nAPP_VERSION=2.3.4\nBUILD_NUMBER=12\n" +
               "IMAGE_DIGEST=sha256:" + ('b'*64) + "\n"
binding.setVariable('node', { String role, Closure c -> env.NODE_NAME=role; calls << role; c() })
binding.setVariable('ws', { String path, Closure c -> work=path; c() })
binding.setVariable('pwd', { -> work })
for (def fn in ['timeout','waitUntil']) {
    binding.setVariable(fn, { def value, Closure c -> c() })
}
def active = ''
def inputs = []
def phases = []
def broken = false
binding.setVariable('stage', { String value, Closure c -> active = value; c() })
binding.setVariable('withEnv', { List value, Closure c ->
    inputs << value.find { it.startsWith('APP_PRIOR_SHA256=') }
    c()
})
binding.setVariable('sh', { def spec ->
    String cmd = spec instanceof Map ? spec.script : spec.toString()
    calls << cmd
    if (cmd.startsWith('/usr/bin/python3 -IB /opt/shiba/library/scripts/common/isolated-app-build.py ')) {
        assert spec.returnStdout && spec.label
        phases << [active,cmd.tokenize(' ').last()]
        return broken ? 'bad' : ('a'*64 + '\n')
    }
    return ''
})
binding.setVariable('junit', { Map args -> calls << args.testResults })
binding.setVariable('readFile', { String name ->
    if (name == '/run/shiba-app-compile/admission.json') return JsonOutput.toJson(pin)
    if (name == '/run/shiba-app-compile/gitleaks-report.json') return '[]'
    if (name.startsWith('.pipeline/candidate-stages/')) {
        return JsonOutput.toJson(actual + [complete:true, outcome:'PASS', exit_code:0,
                    stage:name.endsWith('/test.json') ? 'Test' : 'Fast Contract Test'])
    }
    if (name == 'reply/qualified.sha256') return 'a'*64
    if (name == 'reply/handoff.json') return JsonOutput.toJson(actual + [isolated_load:load, candidate:[manifest:imageDigest]])
    if (name == 'reply/submission.json') return JsonOutput.toJson([status:'CANDIDATE_READ_BACK', handoff_sha256:'a'*64,
                                                                 queue:actual.queue, image_digest:imageDigest])
    if (name in ['reply/image-ref.txt','image-ref.txt']) return response
    throw new IllegalStateException('unapproved read')
})
binding.setVariable('fileExists', { String name -> name != 'reply/failed' })
binding.setVariable('archiveArtifacts', { Map data -> calls << data.artifacts })
binding.setVariable('writeFile', { Map data -> calls << data.file })
binding.setVariable('stash', { Map data -> calls << data.name })
binding.setVariable('unstash', { String data -> calls << data })
invoke.invoke(lane, actual)
assert calls[0] == 'shiba-app-prod-offline'
assert phases == [['Nexus dependencies','prepare'],['Offline App compilation','compile'],['Test','test'],
                  ['Fast Contract Test','contract'],['Package / Publish / Tag','package']]
assert inputs == ['APP_PRIOR_SHA256='] + (['APP_PRIOR_SHA256=' + 'a'*64] * 4)
assert calls.count('app-compile') == 2
assert calls.contains('shiba-app-prod-transfer')
assert calls.last() == 'image-ref.txt,reply/submission.json,reply/handoff.json'
assert !calls.any { it =~ /docker|ci-image-builder|withCredentials|deploy|buildx/ }
def rejects = {
    try { invoke.invoke(lane, actual) }
    catch (java.lang.reflect.InvocationTargetException e) {
        assert e.cause instanceof IllegalStateException
        return true
    }
    false
}
broken = true
assert rejects()
broken = false
pin.queue = 26
assert rejects()
pin.queue = actual.queue
binding.setVariable('fileExists', { String name -> true })
assert rejects()
binding.setVariable('fileExists', { String name -> name != 'reply/failed' })
load.oom_killed = true
assert rejects()
load.oom_killed = false
response = response.replace(':12\n', ':13\n')
assert rejects()
println 'PASS: isolated prod routing, handoff and rejection without shared engine fallback'
