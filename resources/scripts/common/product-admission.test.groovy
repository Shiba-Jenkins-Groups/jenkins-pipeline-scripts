import shiba.delivery.CandidateEvidence
import groovy.json.JsonOutput
// Offline JARs only. Reject unregistered jobs before acquiring a worker.
import shiba.products.ShibaApp
import shiba.source.ProductRoute
import shiba.source.AppSourceWindow
import com.cloudbees.groovy.cps.CpsTransformer
import org.codehaus.groovy.control.CompilerConfiguration

def tested = ['registeredProductSource', 'ciPipeline', 'isolatedAppCandidate', 'withAppSourceWorkers']
def config = new CompilerConfiguration()
config.addCompilationCustomizers(new CpsTransformer())
def cps = new GroovyClassLoader(this.class.classLoader,config)
for(name in tested) assert cps.parseClass(new File("vars/"+name+".groovy")).name == name
assert AppSourceWindow.PROJECT == 'shiba-go-ditch-api-project'
assert AppSourceWindow.JOB == ShibaApp.SOURCE_JOB
assert AppSourceWindow.SUPPLY == 'shiba-nexus-download'
assert AppSourceWindow.ROLES == ['shiba-app-source-scm','shiba-app-sast-offline','shiba-app-source-offline']
assert ShibaApp.REMOTE == 'https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git'
assert ShibaApp.SCM_READER == 'github-shiba-app-scm-status'
assert ShibaApp.MIRROR == 'http://source-read:8081/ShibaDev2026/shiba-go-ditch-api-project.git'
def job = ShibaApp.SOURCE_JOB
def env = [JOB_NAME:job,BRANCH_NAME:'develop']
def run = [fullProjectName:job]
int calls = 0
def reject = { Closure body ->
    boolean caught = false
    try { body() } catch(IllegalStateException ex) { caught=true }
    assert caught
}
def binding = new Binding([env:env,currentBuild:run,restrictedAppDevelop:{ -> calls++ },
                           error:{ s -> throw new IllegalStateException(s) }])
def shell = new GroovyShell(binding)
def source = shell.parse(new File('vars/registeredProductSource.groovy'))
source.call()
assert calls==1
for (bad in [[JOB_NAME:'other/develop'],[JOB_NAME:ShibaApp.CANDIDATE_JOB],
             [BRANCH_NAME:'prod'],[TAG_NAME:'v1'],[CHANGE_TARGET:'main'],[CHANGE_ID:'77']]) {
    binding.env = env + bad
    reject { source.call() }
}
binding.env = env
run.fullProjectName='other/develop'
reject { source.call() }
assert calls==1
def candidate=shell.parse(new File('vars/ciPipeline.groovy'))
for (jobName in ['other/prod',job,'shiba-go-ditch-api-project/prod']) {
    binding.env=[JOB_NAME:jobName,BRANCH_NAME:'prod']
    reject { candidate.call([:]) }
    reject { candidate.call([isolatedAppCandidate:false]) }
}
assert !ProductRoute.candidate('other/prod','prod')
assert !ProductRoute.source('example-media/develop','develop')
println 'PASS: source profile parity, unregistered jobs, rejected fallback and CPS compilation'

// A different fixture can use the common readback format without acquiring any
// real worker, project credential, exception or release permission.
def product='example-media'
def digest='sha256:'+('3'*64)
def sha='a'*64
def fixture=[job:product+'/prod',queue:60,build:6,commit:'4'*40,library:'8'*40]
String ref="IMAGE_REF=registry.internal:5000/example-media/prod/2.5.3:6\n" +
           "APP_NAME=example-media\nBRANCH=prod\nAPP_VERSION=2.5.3\nBUILD_NUMBER=6\nIMAGE_DIGEST=$digest\n"
def image={ String s -> CandidateEvidence.image(s,'registry.internal:5000',product,'prod','2.5.3',fixture) }
assert image(ref)==digest
for (bad in [ref.replace(product,ShibaApp.PRODUCT),ref.replace(':6\n',':8\n'),
             ref.replace('registry.internal', 'other'),ref+'EXTRA=1\n']) reject { image(bad) }
def live=[status:'PASS',user:'101:102',network:'none',manifest:digest,binary_verified:true,bootstrap_empty:true,
          host_mounts:0,health:'PASS',shutdown:'PASS',cleanup:'PASS',exit_code:0,oom_killed:false]
def receipt=[queue:60,status:'CANDIDATE_READ_BACK',handoff_sha256:sha,image_digest:digest]
def verify={ Map load, Map observed ->
    def raw=JsonOutput.toJson(fixture+[isolated_load:load,candidate:[manifest:digest]])
    CandidateEvidence.runtime(raw, JsonOutput.toJson(observed),image(ref),fixture,sha,'101:102')
}
verify(live,receipt)
for (bad in [[manifest:'sha256:'+('9'*64)],[user:'0:0'],[binary_verified:false],[cleanup:'FAIL'],
             [host_mounts:1],[network:'bridge'],[bootstrap_empty:false]]) reject { verify(live+bad,receipt) }
for (bad in [[queue:61],[handoff_sha256:'b'*64],[image_digest:'sha256:'+('0'*64)]]) reject { verify(live,receipt+bad) }
println 'PASS: independent product fixture and immutable image handoff checks'
