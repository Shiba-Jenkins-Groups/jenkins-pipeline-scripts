package shiba.source

import com.cloudbees.groovy.cps.NonCPS
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic
import hudson.model.TaskListener
import jenkins.model.Jenkins
import jenkins.plugins.git.GitSCMSource
import jenkins.scm.api.SCMHead
import org.jenkinsci.plugins.workflow.job.WorkflowRun
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.StandardCopyOption
import java.nio.file.StandardOpenOption
import java.nio.file.attribute.PosixFilePermissions
import java.security.MessageDigest

// SCM access remains in Jenkins' Git plugin. No credential is sent to a worker.
class ProductMirror extends GitSCMSource {
    ProductMirror(String project) { super('https://github.com/ShibaDev2026/'+project+'.git') }
    @NonCPS String snapshot(WorkflowRun run, Map id) {
        setOwner(run.parent.parent)
        setCredentialsId('github-scm-readonly')
        def ref=fetch(new SCMHead(id.branch),TaskListener.NULL)
        String name=getCacheEntry()
        File cache=getCacheDir(name)
        if (!ref?.deterministic || ref.hash!=id.commit || !(name ==~ /git-[a-f0-9]{32}/) ||
            cache.canonicalFile!=new File(Jenkins.get().rootDir,'caches/'+name).absoluteFile ||
            !new File(cache,'.git/objects').isDirectory())
            throw new IllegalStateException('Unconfirmed product SCM head')
        name
    }
}

final class ProductInbox {
    @NonCPS private static void need(boolean valid) {
        if (!valid) throw new IllegalStateException('Product owner evidence unavailable or changed')
    }
    @NonCPS private static boolean digest(Object v) {
        v instanceof String && v ==~ /[a-f0-9]{64}/ && v!='0'*64
    }
    @NonCPS private static File root() {
        File dir=new File(Jenkins.get().rootDir,'shiba-product-dispatch')
        need(dir.isDirectory() && dir.canonicalFile==dir.absoluteFile &&
             Files.getPosixFilePermissions(dir.toPath())==PosixFilePermissions.fromString('rwx------'))
        dir
    }
    @NonCPS private static Map read(String name, boolean optional=false) {
        need(name ==~ /[a-z0-9-]+\.json/)
        File file=new File(root(),name)
        if (optional && Files.notExists(file.toPath(),LinkOption.NOFOLLOW_LINKS)) return null
        need(file.canonicalFile==file.absoluteFile && file.isFile() && file.length()>1 && file.length()<16384 &&
             Files.getPosixFilePermissions(file.toPath())==PosixFilePermissions.fromString('rw-------'))
        def data=new JsonSlurperClassic().parseText(file.getText('UTF-8'))
        need(data instanceof Map)
        data
    }
    @NonCPS private static String key(Map id) {
        MessageDigest.getInstance('SHA-256').digest(id.job.getBytes('UTF-8')).encodeHex().toString()+'-'+id.build
    }
    @NonCPS private static void post(String name,Map data) {
        def file=new File(root(),name).toPath()
        def tmp=file.resolveSibling(name+'.pending')
        need(Files.notExists(file,LinkOption.NOFOLLOW_LINKS))
        Files.createFile(tmp,PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString('rw-------')))
        try {
            Files.writeString(tmp,JsonOutput.toJson(data),StandardOpenOption.WRITE,StandardOpenOption.SYNC,
                              LinkOption.NOFOLLOW_LINKS)
            Files.move(tmp,file,StandardCopyOption.ATOMIC_MOVE)
        } finally { Files.deleteIfExists(tmp) }
    }
    @NonCPS static Map begin(WorkflowRun run) {
        Map id=ProductDispatch.identify(run)
        def j=Jenkins.get()
        def cfg=read('binding.json')
        need(j.useSecurity && !j.quietingDown && j.numExecutors==0 &&
             j.getItemByFullName(id.job)?.is(run.parent) && cfg.library==id.library &&
             cfg.scripts?.get(id.job)==id.script && digest(cfg.binding) && cfg.enabled==true)
        String cache=new ProductMirror(id.job.split('/')[0]).snapshot(run,id)
        need(id==ProductDispatch.identify(run))
        post(key(id)+'-source.json',[identity:id,binding:cfg.binding,cache:cache])
        [identity:id,binding:cfg.binding]
    }
    @NonCPS static Map reservation(Map context, String purpose, String node) {
        Map id=context.identity
        Map request=read('active.json')
        need(node==ProductDispatch.worker(id,purpose) && request.binding==context.binding &&
             request.run instanceof String && request.run==~ /[a-f0-9]{32}/ && request.run!='0'*32 &&
             request.expires instanceof Number && request.expires>System.currentTimeMillis() &&
             request.task instanceof Number && request==ProductDispatch.request(id,purpose,request.task as long)+
               [run:request.run,expires:request.expires,binding:context.binding])
        request
    }
    @NonCPS static Map withdrawn(Map context, Map request) {
        def id=context.identity
        def row=read(request.run+'-'+request.purpose+'.json',true)
        if (row==null) return null
        String node=ProductDispatch.worker(id,request.purpose)
        need(row.node==node && row.run==request.run && row.withdrawn==true &&
            row.shared_engine==false && row.writer_credentials==false &&
            !Jenkins.get().getNode(node) && !Jenkins.get().getComputer(node) &&
            row.subMap(ProductDispatch.request(id,request.purpose,request.task as long).keySet())==
                ProductDispatch.request(id,request.purpose,request.task as long))
        row
    }
    @NonCPS static Map pair(WorkflowRun run,Map context,Map compile,Map relay) {
        need(ProductDispatch.identify(run)==context.identity)
        def checked=ProductDispatch.pair(context.identity,compile,relay)
        def request=[binding:context.binding,run:compile.run,checked:checked]
        post(compile.run+'-pair.json',request)
        request
    }
    @NonCPS static String deliveryName(Map id) {
        ProductDispatch.worker(id,'image-relay').replaceFirst(/-image-relay$/, '-delivery')
    }
    @NonCPS static void delivering(WorkflowRun run, Map pair, String node) {
        Map id=ProductDispatch.identify(run)
        Map row=read('active.json')
        Map cfg=read('binding.json')
        need(node==deliveryName(id) && pair.checked.identity==id && pair.checked.release_authority==false &&
             cfg.enabled==true && cfg.library==id.library && cfg.scripts[id.job]==id.script &&
             pair.binding==cfg.binding && row.binding==cfg.binding && row.run==pair.run &&
             row.purpose=='delivery' && row.subMap(id.keySet()-['branch'])==id.findAll{k,v->k!='branch'} &&
             row.task instanceof Number && row.task>id.queue &&
             read(pair.run+'-pair.json')==pair && !read(pair.run+'-complete.json',true))
    }
    @NonCPS static Map completion(Map pair) {
        def outcome=read(pair.run+'-complete.json',true)
        if (outcome==null) return null
        validateCompletion(pair,outcome)
    }
    @NonCPS static Map validateCompletion(Map pair,Map outcome) {
        Map id=pair.checked.identity
        ProductDispatch.worker(id,'image-relay')
        need(outcome.request==pair && pair.checked.release_authority==false &&
             outcome.keySet()==(['request','receipts','status'] as Set) &&
             outcome.status in ['SUCCESS','UNSTABLE'] && outcome.receipts instanceof Map)
        def expected=['secret_scan','build','tests','dependency_scan','artifact','image_scan',
                      'harbor_push','harbor_report','smoke','nexus','tag'] as Set
        if (id.job.startsWith('claude-project/')) expected.add('owasp')
        if (id.job=='claude-project/main') expected.add('coverage')
        if (id.job=='claude-project/develop') expected.addAll(['k3s_verify','k3s_cleanup'])
        if (id.job=='shiba-go-ditch-recognition-project/prod') {
            expected.addAll(['govulncheck','fast_contract','runtime_verification','finalization'])
            need(outcome.status=='SUCCESS')
        }
        need(outcome.receipts.keySet()==expected && outcome.receipts.values().every { digest(it) })
        [status:outcome.status, manifest:pair.checked.manifest]
    }
}
