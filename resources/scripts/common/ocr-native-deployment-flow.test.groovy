// Offline fixed-job flow: failures must still archive owner evidence.
def root=new File(args[0])
def source=new File(root,'vars/ocrNativeDeploymentPipeline.groovy').text
def cfg=[enabled:true,libraryRevision:'a'*40,sourceCommit:'b'*40,approvers:['operator'],
         plan:'/Users/surpend/review/plan.json',planSHA256:'c'*64,
         ciReceipt:'/Users/surpend/review/ci.json',ciReceiptSHA256:'d'*64,
         artifactDirectory:'/Users/surpend/review/artifacts']
def lastCalls=[]
def runCase={ boolean failMutation, Object input=cfg ->
 def calls=[]
 lastCalls=calls
 def binding=new Binding([env:[JOB_NAME:'shiba-release-automation/apple-vision-native-deploy',BUILD_NUMBER:'1'],
 currentBuild:[getBuildCauses:{[[_class:'hudson.model.Cause$UserIdCause',userId:'operator']]}],params:[:]])
 binding.setVariable('error',{message->throw new IllegalStateException(message)})
 ['properties','disableConcurrentBuilds','buildDiscarder','logRotator','pipelineTriggers','deleteDir','checkout','archiveArtifacts','writeFile'].each{name->binding.setVariable(name,{Object... values->calls<<[name,values.toList()];[:]})}
 binding.setVariable('sh',{Object... values->calls<<['sh',values.toList()];if(failMutation)throw new IllegalStateException('owner mutation unknown');[:]})
 ['timeout','node','dir','stage'].each{name->binding.setVariable(name,{value,Closure body->calls<<[name,value];body()})}
 def failure=null
 try{new GroovyShell(binding).parse(source).call(input)}catch(IllegalStateException error){failure=error.message}
 [calls:calls,failure:failure]
}
def success=runCase(false)
assert success.failure==null
assert success.calls.findAll{it[0]=='archiveArtifacts'}.size()==1
assert success.calls.find{it[0]=='timeout'}[1] == [time:20,unit:'MINUTES']
assert source.contains('subprocess.run(command,check=True,timeout=960)')
assert source.contains("receipt['state']=='succeeded'")&&source.contains("receipt['owner_reactivated'] is True")
def unknown=runCase(true)
assert unknown.failure=='owner mutation unknown'
assert unknown.calls.findAll{it[0]=='archiveArtifacts'}.size()==1
assert unknown.calls.find{it[0]=='archiveArtifacts'}[1][0].allowEmptyArchive==false
println 'PASS deployment owner failures retain archival and cannot turn into success'
def encodedConfig=groovy.json.JsonOutput.toJson(cfg).getBytes('UTF-8').encodeBase64().toString()
assert runCase(false,encodedConfig).failure==null
['%', 'a', '====', '/w==', 'W10=', 'e30=\n', 'A' * 65540].each { bad ->
 try{runCase(false,bad);assert false:'invalid encoded input passed'}catch(IllegalArgumentException expected){}
 assert lastCalls.isEmpty():'invalid encoding reached a Pipeline side effect'
}
println 'PASS trusted deployment entry: bounded base64 decoded only in Library before Pipeline effects'

// Exercise the actual Pipeline shell and receipt predicate with an isolated
// fake owner program that only copies canned JSON. No Docker/runtime calls.
def receiptGate = success.calls.find { it[0]=='sh' }[1][0]
def json = groovy.json.JsonOutput
def copy = { new groovy.json.JsonSlurperClassic().parseText(json.toJson(it)) }
def sha = { bytes -> java.security.MessageDigest.getInstance('SHA-256').digest(bytes).encodeHex().toString() }
def fixture = java.nio.file.Files.createTempDirectory('shiba-native-deploy-receipt-test-').toFile()
try {
 def sourceDir = new File(fixture,'source/scripts')
 assert sourceDir.mkdirs()
 new File(sourceDir,'ocr_release_session.py').text = '''import pathlib, shutil, sys
shutil.copyfile(pathlib.Path("stub-receipt.json"), sys.argv[sys.argv.index("--output")+1])
'''
 def fakeGit = new File(fixture,'git')
 fakeGit.text = '#!/bin/sh\ncase "$*" in "rev-parse HEAD") echo '+cfg.sourceCommit+';; "status --porcelain") ;; *) exit 79;; esac\n'
 assert fakeGit.setExecutable(true)
 def frozen = new File(fixture,'handoff.json')
 frozen.text = json.toJson([context:[current_revision:11]])
 def planFile = new File(fixture,'plan.json')
 def request = [source_commit:cfg.sourceCommit, plan:planFile.path, ci_receipt:cfg.ciReceipt,
                ci_receipt_sha256:cfg.ciReceiptSHA256, artifact_directory:cfg.artifactDirectory]
 def op = 'release-operation'
 def pair = [path:request.ci_receipt,sha256:request.ci_receipt_sha256]
 def handoffPin = [path:frozen.path,sha256:sha(frozen.bytes)]
 def plan = [schema:'managed-recognition-binding-refresh/v1',schema_version:1,operation_id:op,
             target_config:[sha256:'0'*64],new_intent:[sha256:'1'*64],handoff_receipt:handoffPin,
             expected_authority:'recognition-authority',expected_revision:12,expected_manifest_sha256:'2'*64,
             expected_source_commit:'3'*40,expected_container_id:'4'*64,expected_image:'image@sha256:'+('5'*64),
             expected_image_id:'sha256:'+('6'*64),expected_started_at:'2026-12-08T12:00:00Z']
 def refresh = [operation_id:op,state:'binding_committed',binding_committed:true,file_mutated:true,
                platform_mutated:false,maintenance_released:true,receipt_directory:'/test/receipt']
 def checkpoint = [schema_version:1,operation_id:op,state:'binding_committed',
                   target_config_sha256:plan.target_config.sha256,new_intent_sha256:plan.new_intent.sha256]
 def hashField = 'authenticated_api_response_canonical_json_sha256'
 def validation = [schema:'recognition-signed-handoff-validation/v1',operation_id:op,handoff_receipt:handoffPin,
                   native_ci_receipt:pair,authority_id:plan.expected_authority,prior_revision:11,target_revision:12,
                   target_manifest_sha256:plan.expected_manifest_sha256,target_source_commit:plan.expected_source_commit,
                   observed_recognition:[id:plan.expected_container_id,image:plan.expected_image,image_id:plan.expected_image_id,
                                         running:true,started_at:plan.expected_started_at],
                   (hashField):['/v1/manifests/current':'7'*64,'/v1/capabilities':'8'*64,'/readyz':'9'*64]]
 def common = [schema:'ocr-native-deployment-v1',state:'succeeded',owner_reactivated:true,
               job_name:'shiba-release-automation/apple-vision-native-deploy',build_number:1,
               ci_receipt_sha256:cfg.ciReceiptSHA256]
 def good = common + [route:'recognition_handoff_binding',ocr_replacement_submitted:false,operation_id:op,
                      recognition_refresh:refresh,binding_checkpoint:checkpoint,recognition_status:[contract_health:'ready'],
                      handoff_binding_validations:[validation,copy(validation)]]
 good.handoff_binding_validations[1][hashField]['/readyz']='a'*64

 def execute = { Map candidatePlan, Map ownerReceipt, boolean accepted ->
  planFile.text = json.toJson(candidatePlan)
  def pinnedPlan = sha(planFile.bytes)
  new File(fixture,'request.json').text = json.toJson(request + [plan_sha256:pinnedPlan])
  new File(fixture,'stub-receipt.json').text = json.toJson(ownerReceipt + [plan_sha256:pinnedPlan])
  def process = new ProcessBuilder('/bin/bash','-c',receiptGate).directory(fixture).redirectErrorStream(true)
  process.environment().PATH = fixture.path+':'+process.environment().PATH
  process.environment().BUILD_NUMBER = '1'
  process.environment().remove('PYTHONOPTIMIZE')
  def started = process.start()
  def output = started.inputStream.getText('UTF-8')
  assert (started.waitFor()==0)==accepted : output
 }
 execute(plan,good,true)
 [
  { it.route='recognition_runtime_binding' },
  { it.ocr_replacement_submitted=true },
  { it.recognition_refresh.state='binding_committed_unready';it.binding_checkpoint.state='binding_committed_unready' },
  { it.recognition_status.contract_health='unready' },
  { it.binding_checkpoint.readiness=[status:200,sha256:'a'*64] },
  { it.binding_checkpoint.target_config_sha256='f'*64 },
  { it.handoff_binding_validations.remove(0) },
  { it.handoff_binding_validations[0].native_ci_receipt.sha256='f'*64 },
  { it.handoff_binding_validations[0].handoff_receipt.sha256='f'*64 },
  { it.handoff_binding_validations[0].prior_revision=10 },
  { it.handoff_binding_validations[1].target_revision=13 },
  { it.handoff_binding_validations[0].target_source_commit='a'*40 },
  { it.handoff_binding_validations[0].observed_recognition.id='a'*64 },
  { it.handoff_binding_validations[1].observed_recognition.started_at='2026-12-08T12:01:00Z' },
  { it.handoff_binding_validations[1][hashField]['/readyz']='not-a-digest' },
  { it.handoff_binding_validations[1][hashField].remove('/v1/capabilities') }
 ].each { alter -> def rejected=copy(good);alter(rejected);execute(plan,rejected,false) }
 frozen.text = json.toJson([context:[current_revision:10]])
 execute(plan,good,false)

 def v1 = [schema:'managed-recognition-runtime-binding-refresh/v1',operation_id:op]
 def old = common + [route:'recognition_runtime_binding',ocr_replacement_submitted:false,operation_id:op,
                       recognition_refresh:refresh + [state:'binding_committed_unready'],
                       binding_checkpoint:[state:'binding_committed_unready',readiness:[status:503,sha256:'b'*64]]]
 execute(v1,old,true)
 def v2 = v1 + [schema:'managed-recognition-runtime-binding-refresh/v2',schema_version:2,restart_continuity:[extra:'reviewed']]
 def continuity = [operation_id:op,restart_continuity:v2.restart_continuity,native_ci_receipt:pair]
 def reboot = old + [recognition_refresh:refresh,binding_checkpoint:checkpoint,recognition_status:[contract_health:'ready'],
                     restart_continuity_validations:[continuity,continuity],recognition_refresh_continuity_observations:
                        [path:refresh.receipt_directory+'/continuity-observations.json',sha256:'b'*64]]
 execute(v2,reboot,true)
 execute(v2,reboot+[recognition_status:[contract_health:'unready']],false)
 execute([schema:'managed-ocr-replacement/v1'],common+[replacement:[state:'succeeded']],true)
} finally {
 assert fixture.deleteDir()
}
println 'PASS owner receipt gate accepts only exact handoff proofs and preserves previous binding and OCR routes'

if (args.length > 1) {
 def configuration = new org.codehaus.groovy.control.CompilerConfiguration()
 configuration.addCompilationCustomizers(new com.cloudbees.groovy.cps.CpsTransformer())
 new GroovyClassLoader(this.class.classLoader, configuration).parseClass(source, 'ocrNativeDeploymentPipeline.groovy')
 println 'PASS actual deployment Pipeline source compiled with Jenkins CPS'
}
