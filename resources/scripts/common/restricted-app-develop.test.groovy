// LOCAL only. Classpath is limited to static Jenkins/Groovy libraries.
// No controller, SCM, Docker or credential reader is started by these tests.
import com.cloudbees.groovy.cps.CpsTransformer
import jenkins.plugins.git.AbstractGitSCMSource.SCMRevisionImpl
import jenkins.scm.api.SCMHead
import jenkins.scm.api.SCMRevisionAction
import org.codehaus.groovy.control.CompilerConfiguration
import org.jenkinsci.plugins.workflow.multibranch.BranchJobProperty
import java.security.MessageDigest

class SyntheticProject {
    String fullName
    Map metadata
    Map getProperty(Class type) {
        assert type == BranchJobProperty
        return metadata
    }
}

File root = new File(args[0])
def names = ['restrictedAppDevelop','restrictedAppSourceStages']
def config = new CompilerConfiguration()
config.addCompilationCustomizers(new CpsTransformer())
def cps = new GroovyClassLoader(this.class.classLoader, config)
def plain = new GroovyClassLoader(this.class.classLoader)
def scripts = [:]
for (name in names) {
    File source = new File(root, "vars/${name}.groovy")
    assert cps.parseClass(source).name == name
    scripts[name] = plain.parseClass(source)
}
String job = 'shiba-go-ditch-api-project/develop'
String source = 'shiba-go-ditch-api-project-github'
def roles = ['shiba-app-source-scm','shiba-nexus-download','shiba-app-sast-offline','shiba-app-source-offline']
def order = ['Prepare（準備）','Checkout','Load Scripts','Detect','Continuous Integration（持續整合）',
             'Secret Scan','Nexus dependencies','Semgrep SAST','Build','Test','Package / Publish / Tag',
             'Validate source handoff','Declarative: Post Actions']
def fixture = '''
if (env.JOB_NAME == 'shiba-go-ditch-api-project/develop') {
    restrictedAppDevelop()
} else {
    ciPipeline(original)
}
'''
def cases = 0
def simulate = { Map change ->
    cases++
    String commit = change.commit ?: 'a'*40
    int number = change.number ?: 470
    def env = [BRANCH_NAME:'develop', JOB_NAME:job, BUILD_NUMBER:number.toString()] + (change.env ?: [:])
    def head = new SCMHead('develop')
    def revision = new SCMRevisionImpl(change.head ? new SCMHead(change.head) : head,commit)
    def action = [sourceId:change.actionId ?: source,revision:change.wrongType ? [hash:commit,head:head] : revision]
    def actions = [[sourceId:'unrelated-library',revision:revision]]
    if (!change.noRevision) actions << action
    if (change.duplicate) actions << action
    def project = new SyntheticProject(fullName:job,metadata:[branch:[sourceId:change.source ?: source,head:head]])
    def records = [:], stages = [], allocated = [], clean = [], phases = [], stored = []
    def rootArchive = [child:{ String path ->
        byte[] bytes = (change.tamper == path ? 'altered' : records[path] ?: '').bytes
        [isFile:{ records.containsKey(path) }, length:{ bytes.length }, open:{ new ByteArrayInputStream(bytes) }]
    }]
    def raw = [number:number, parent:project, isBuilding:{ !change.finished },
               getActions:{ Class type -> assert type == SCMRevisionAction; actions },
               artifactManager:[root:{ rootArchive }]]
    def current = [fullProjectName:job, number:number, currentResult:'SUCCESS', rawBuild:raw,
                   getBuildCauses:{ change.containsKey('causes') ? change.causes : [[_class:'jenkins.branch.BranchEventCause']] }]
    def digest = { String path -> MessageDigest.getInstance('SHA-256').digest(path.bytes).encodeHex().toString() }
    def binding = new Binding(env:env,currentBuild:current,original:[sentinel:true])
    for (name in names) {
        def obj = scripts[name].newInstance()
        obj.binding = binding
        binding.setVariable(name, obj)
    }
    boolean leased = false
    boolean released = false
    int fallback = 0
    def failure = null
    binding.setVariable('ciPipeline',{ Map original -> assert original == [sentinel:true]; fallback++ })
    binding.setVariable('withAppSourceWorkers',{ String sha, Closure body ->
        assert !leased && allocated.empty && sha == commit
        leased = true
        try { body() } finally { leased = false; released = true }
    })
    binding.setVariable('pipeline',{ Closure body ->
        assert leased && allocated.empty
        body()
        if (failure) throw failure
    })
    for (name in ['agent','options','steps','script','post']) {
        binding.setVariable(name,{ Closure body -> body() })
    }
    binding.setVariable('error',{ String why -> throw new IllegalStateException(why) })
    binding.setVariable('echo',{ String message -> assert !message.contains('secret') })
    binding.setVariable('timestamps',{ -> })
    binding.setVariable('disableConcurrentBuilds',{ -> })
    binding.setVariable('skipDefaultCheckout',{ boolean skip -> assert skip })
    binding.setVariable('timeout',{ Map opts, Closure body=null ->
        assert opts.unit == 'MINUTES' && opts.time in [70,15,10]
        if (body) body()
    })
    binding.setVariable('stage',{ String name, Closure body ->
        stages << name
        body()
    })
    binding.setVariable('always',{ Closure body -> stages << 'Declarative: Post Actions'; body() })
    int depth = 0
    binding.setVariable('stages',{ Closure body ->
        depth++
        try { body() } catch (IllegalStateException err) {
            current.currentResult = 'FAILURE'
            failure = err
            if (depth > 1) throw err
        } finally { depth-- }
    })
    binding.setVariable('label',{ String node ->
        assert leased && node == roles[0]
        allocated << node
        env.NODE_NAME = node
    })
    binding.setVariable('node',{ String node, Closure body ->
        assert leased && clean == allocated
        allocated << node
        env.NODE_NAME = change.wrongNode ?: node
        try { body() } finally { env.NODE_NAME = roles[0] }
    })
    binding.setVariable('ws',{ String path, Closure body ->
        assert env.NODE_NAME == roles[3] && path == '/home/jenkins/agent/workspace/isolated-compile'
        env.WORKSPACE = change.busy ? path+'@2' : path
        body()
    })
    binding.setVariable('fileExists',{ String path ->
        path == '.' ? !!change.retained : path != change.missing
    })
    binding.setVariable('deleteDir',{ -> clean << env.NODE_NAME })
    binding.setVariable('withEnv',{ List pairs, Closure body ->
        pairs.each { v -> def item = v.split('=',2); env[item[0]] = item[1] }
        body()
    })
    binding.setVariable('checkout',{ Map cfg ->
        assert cfg.changelog && !cfg.poll && env.NODE_NAME == roles[0]
        assert cfg.scm.userRemoteConfigs == [[url:'http://source-read:8081/ShibaDev2026/shiba-go-ditch-api-project.git',
                                              refspec:'+refs/heads/develop:refs/remotes/origin/develop']]
        assert cfg.scm.branches == [[name:'refs/remotes/origin/develop']]
        assert cfg.scm.extensions[0].honorRefspec && !cfg.scm.extensions[0].shallow
        [GIT_COMMIT:change.moved ? 'b'*40 : commit]
    })
    binding.setVariable('sh',{ def request ->
        String text = request instanceof Map ? request.script : request
        if (text.startsWith('git rev-parse')) return 'd'*40
        if (text.startsWith('sha256sum --')) return digest(text.tokenize("'")[1]) + '  file'
        if (text.contains('prepare --wheels')) {
            assert text.contains('sha256sum -c') && env.NODE_NAME == roles[1]
            if (change.download) throw new IllegalStateException('download failed')
        }
        if (text.contains('restricted-app-develop.py')) {
            String actionName = text.tokenize()[-1]
            phases << actionName
            assert env.NODE_NAME == (actionName == 'semgrep' ? roles[2] : roles[3])
            assert env.GIT_COMMIT == commit && env.GIT_BRANCH == 'develop'
            assert env.SOURCE_TREE == 'd'*40 && env.SOURCE_PACK_SHA256 == digest('.pipeline/source.pack')
            assert env.DEPENDENCY_RECEIPT_SHA256 == digest('.nexus-deps/receipt.json')
            if (actionName in ['test','archive']) assert env.SOURCE_BINARY_SHA256 == digest('.gobuild/app')
            if (actionName == 'archive') assert env.SOURCE_JUNIT_SHA256 == digest('reports/junit/go-tests.xml')
            if (change.fail == actionName) throw new IllegalStateException('failed phase')
        }
        assert !text.contains('docker run') && !text.contains('docker push')
    })
    binding.setVariable('stash',{ Map req ->
        if (req.name == 'restricted-locks') assert req.includes.tokenize(',').size() == 5
        if (req.name == 'restricted-source') assert req.includes == '.pipeline/source.pack'
        assert env.NODE_NAME == (req.name == 'restricted-packages' ? roles[1] : roles[0])
        stored << req.name
    })
    binding.setVariable('unstash',{ String name ->
        assert stored.contains(name)
        assert env.NODE_NAME == roles[1] ? name == 'restricted-locks' : name in ['restricted-source','restricted-packages']
    })
    binding.setVariable('libraryResource',{ String path ->
        assert env.NODE_NAME != roles[1]
        new File(root,'resources/'+path).text
    })
    binding.setVariable('writeFile',{ Map options -> assert options.file.startsWith('.pipeline/scripts/') })
    binding.setVariable('archiveArtifacts',{ Map cfg ->
        assert !cfg.allowEmptyArchive && !cfg.followSymlinks && !cfg.artifacts.contains('bundle.tar')
        records[cfg.artifacts] = cfg.artifacts
    })
    binding.setVariable('junit',{ Map cfg -> assert cfg.testResults == 'reports/junit/go-tests.xml' && !cfg.allowEmptyResults })
    try {
        new GroovyShell(binding).evaluate(fixture)
    } catch (IllegalStateException err) {
        assert change.reason && err.message.contains(change.reason) : err.message
        if (change.pre) assert !released && allocated.empty
        else assert released && !leased && stages.last() == 'Declarative: Post Actions'
        if (change.fail) assert phases.last() == change.fail && clean == allocated
        if (change.download) assert allocated == roles.take(2) && clean == allocated
        assert !fallback
        return
    }
    assert !change.reason
    if (change.fallback) {
        assert fallback == 1 && !released && allocated.empty
    } else {
        assert released && !leased && !fallback
        assert stages == order && allocated == roles && clean == roles
        assert phases == ['semgrep','build','test','archive'] && records.size() == 7
    }
}

simulate([:])
simulate(commit:'9'*40,number:910,causes:[[_class:'jenkins.branch.BranchIndexingCause']])
simulate(causes:[[_class:'hudson.model.Cause$UserIdCause',userId:'operator']])
simulate(env:[JOB_NAME:'shiba-go-ditch-api-project/prod',BRANCH_NAME:'prod'],fallback:true)
for (fields in [[BRANCH_NAME:'prod'],[BUILD_NUMBER:'0'],[BUILD_NUMBER:'471'],[TAG_NAME:'v1'],[CHANGE_ID:'9'],[CHANGE_TARGET:'dev']])
    simulate(env:fields,pre:true,reason:'Expected the App')
for (bad in ['hudson.model.Cause$UpstreamCause','org.jenkinsci.plugins.workflow.cps.replay.ReplayCause','hudson.model.Cause$UserIdCause'])
    simulate(causes:[[_class:bad,userId:'anonymous']],pre:true,reason:'Expected a branch')
for (bad in [[noRevision:true],[source:'other'],[actionId:'other'],[duplicate:true],[finished:true]])
    simulate(bad + [pre:true,reason:'absent or ambiguous'])
for (bad in [[wrongType:true],[head:'prod'],[commit:'HEAD']])
    simulate(bad + [pre:true,reason:'Wrong SCM'])
simulate(moved:true,reason:'snapshot differs')
simulate(wrongNode:'docker-agent',reason:'Wrong source node')
simulate(busy:true,reason:'workspace occupied')
simulate(download:true,reason:'download failed')
simulate(missing:'gitleaks-report.json',reason:'Missing history')
simulate(missing:'reports/junit/go-tests.xml',reason:'Missing unit')
simulate(tamper:'reports/source-worker.json',reason:'digest mismatch')
simulate(retained:true,reason:'workspace retained')
for (phase in ['semgrep','build','test','archive']) simulate(fail:phase,reason:'failed phase')
println "PASS: ${cases} local App develop cases, SCMRevisionImpl, both CPS scripts, 4 nodes, 13 stages, 7 archived reports"
