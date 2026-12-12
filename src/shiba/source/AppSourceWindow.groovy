package shiba.source

import com.cloudbees.groovy.cps.NonCPS
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic
import hudson.model.*
import hudson.model.Queue
import hudson.model.labels.LabelAtom
import hudson.model.queue.CauseOfBlockage
import hudson.model.queue.QueueListener
import hudson.model.queue.QueueTaskDispatcher
import hudson.slaves.EphemeralNode
import hudson.slaves.JNLPLauncher
import jenkins.model.Jenkins
import jenkins.plugins.git.GitSCMSource
import jenkins.scm.api.SCMHead
import jenkins.scm.api.SCMRevisionAction
import org.jenkinsci.plugins.workflow.cps.replay.ReplayCause
import org.jenkinsci.plugins.workflow.job.WorkflowRun
import org.jenkinsci.plugins.workflow.libs.LibrariesAction
import org.jenkinsci.plugins.workflow.support.steps.ExecutorStepExecution.PlaceholderTask
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest

/** The controller fetches objects through the Git plugin. It never runs a branch script. */
class AppMirror extends GitSCMSource {
    AppMirror() { super('https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git') }

    @NonCPS String refresh(WorkflowRun run, String revision) {
        setOwner(run.parent.parent)
        setCredentialsId('github-shiba-app-scm-status')
        def latest = fetch(new SCMHead('develop'), TaskListener.NULL)
        AppSourceWindow.need(latest?.hash == revision, 'different source at fetch')
        String name = getCacheEntry()
        File cache = getCacheDir(name)
        AppSourceWindow.need(name ==~ /git-[0-9a-f]{32}/ && cache.canonicalFile ==
            new File(Jenkins.get().rootDir,'caches/'+name).absoluteFile &&
            new File(cache,'.git/objects').isDirectory(), 'unavailable Git object store')
        name
    }
}

class DailyWorker extends Slave implements EphemeralNode {
    DailyWorker(String name) {
        super(name, '/home/jenkins/agent', new JNLPLauncher())
        setMode(Node.Mode.EXCLUSIVE)
        setNumExecutors(1)
        setLabelString('')
    }
    @NonCPS Node asNode() { this }
    @NonCPS Slave.SlaveDescriptor getDescriptor() { DESCRIPTOR }
    static final Slave.SlaveDescriptor DESCRIPTOR = new Info()
    static class Info extends Slave.SlaveDescriptor {
        @NonCPS String getDisplayName() { 'App source, temporary' }
        @NonCPS boolean isInstantiable() { false }
    }
}

class OutsideBuild extends CauseOfBlockage {
    @NonCPS String getShortDescription() { 'Dedicated App source worker' }
}

class DownloadDemand extends QueueListener {
    AppSourceWindow window
    @NonCPS void onEnterWaiting(Queue.WaitingItem i) {
        def task=i.task
        if (!(task instanceof PlaceholderTask) || !task.ownerTask?.is(window.run.parent) || !window.owns(task)) return
        if (task.assignedLabel.name==AppSourceWindow.SUPPLY && !window.download) {
            window.download=i.id
            window.publish('supply')
        } else if (task.assignedLabel.name==AppSourceWindow.ROLES[1] && window.download) {
            window.publish('working')
        }
    }
    @NonCPS void onLeft(Queue.LeftItem i) {
        if (i.id==window.download && i.isCancelled()) window.publish('working')
    }
}

/** These objects live in Jenkins extensions only. No Jenkins object crosses a CPS pause. */
class AppSourceWindow extends QueueTaskDispatcher {
    static final String PROJECT='shiba-go-ditch-api-project'
    static final String JOB=PROJECT+'/develop'
    static final String SUPPLY='shiba-nexus-download'
    static final List<String> ROLES=['shiba-app-source-scm','shiba-app-sast-offline','shiba-app-source-offline'].asImmutable()
    final WorkflowRun run
    final String source, library, cache, id
    final long expiry
    final File root
    final Map workers=[:]
    final DownloadDemand demand
    final Node supplier
    volatile boolean closing=false
    volatile long download=0L

    AppSourceWindow(WorkflowRun r, String commit, String pin, String gitCache, File dir) {
        run=r
        source=commit
        library=pin
        cache=gitCache
        root=dir
        id=UUID.randomUUID().toString().replace('-','')
        expiry=System.currentTimeMillis().intdiv(1000L)+4800L
        demand=new DownloadDemand(window:this)
        supplier=Jenkins.get().getNode(SUPPLY)
    }

    @NonCPS static void need(boolean test, String why) {
        if (!test) throw new IllegalStateException('App source worker: '+why)
    }

    @NonCPS static String sha(String script) {
        MessageDigest.getInstance('SHA-256').digest(script.getBytes('UTF-8')).encodeHex().toString()
    }

    @NonCPS static Map profile(File dir) {
        File file=new File(dir,'binding.json')
        need(file.canonicalFile==file.absoluteFile && file.isFile() && file.length()<=2048L,'no managed binding')
        def b=new JsonSlurperClassic().parseText(file.getText('UTF-8'))
        need(b instanceof Map && b.keySet()==(['schema','library','script','enabled'] as Set) &&
            b.schema=='app-source/v1' && b.enabled==true && b.library==~ /[a-f0-9]{40}/ &&
            b.script==~ /[a-f0-9]{64}/, 'invalid binding')
        b
    }

    @NonCPS static void verify(WorkflowRun run, String commit, Map b) {
        def j=Jenkins.get()
        need(j.numExecutors==0 && !j.quietingDown && j.useSecurity && run.building && run.queueId>0 &&
            run.parent.fullName==JOB && j.getItemByFullName(JOB)?.is(run.parent) &&
            run.parent.definition?.class?.name=='org.jenkinsci.plugins.workflow.multibranch.SCMBinder' &&
            !run.getCause(ReplayCause) && run.execution?.sandbox && sha(run.execution.script)==b.script,
            'wrong job or script')
        def lib=run.getAction(LibrariesAction)?.libraries
        need(lib?.size()==1 && lib[0].trusted && lib[0].name=='jenkins-pipeline' && lib[0].version==b.library &&
             run.execution.script.contains("@Library('jenkins-pipeline@"+b.library+"') _"),'wrong library')
        def src=run.parent.parent.getSCMSource('shiba-go-ditch-api-project-github')
        need(src?.class?.name=='org.jenkinsci.plugins.github_branch_source.GitHubSCMSource' &&
            src.repoOwner=='ShibaDev2026' && src.repository==PROJECT && src.apiUri=='https://api.github.com',
            'wrong source')
        def a=run.getActions(SCMRevisionAction)
        need(a.size()==1 && a[0].sourceId==src.id && a[0].revision.head.name=='develop' &&
            a[0].revision.hash==commit && commit==~ /[a-f0-9]{40}/,'wrong revision')
    }

    @NonCPS static boolean dedicated(Node n) {
        n && n.mode==Node.Mode.EXCLUSIVE && n.numExecutors==1 && n.remoteFS=='/home/jenkins/agent' &&
            n.labelString in ['',n.nodeName] && n.launcher.class==JNLPLauncher &&
            Jenkins.get().getNode(n.nodeName)?.is(n)
    }

    @NonCPS boolean owns(Queue.Task task) {
        !closing && run.building && System.currentTimeMillis()<expiry*1000L &&
            task instanceof PlaceholderTask && task.run()?.is(run) && task.ownerTask?.is(run.parent) &&
            task.assignedLabel instanceof LabelAtom
    }

    @NonCPS CauseOfBlockage canTake(Node node, Queue.BuildableItem item) {
        boolean scoped=node.nodeName in ROLES
        def task=item.task
        if (!scoped && !(task instanceof PlaceholderTask)) return null
        try {
            if (!scoped && !task.ownerTask?.is(run.parent)) return null
            if (owns(task) && task.assignedLabel.name==node.nodeName && dedicated(node) &&
                (scoped ? node.is(workers[node.nodeName]) : node.is(supplier) && item.id==download)) return null
        } catch (Exception ignored) { }
        new OutsideBuild()
    }

    @NonCPS void publish(String phase) {
        File dest=new File(root,'active.json')
        if (dest.exists()) {
            def old=new JsonSlurperClassic().parseText(dest.getText('UTF-8'))
            need(old.id==id,'other run holds the request')
        }
        Map request=[schema:'app-source/v1',job:JOB,build:run.number,queue:run.queueId,id:id,expires:expiry,
                      source:source,library:library,cache:cache,phase:phase,download:download]
        def tmp=Files.createTempFile(root.toPath(),'request-', '.tmp')
        try {
            Files.write(tmp,JsonOutput.toJson(request).getBytes('UTF-8'))
            Files.move(tmp,dest.toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING)
        } finally {
            Files.deleteIfExists(tmp)
        }
    }

    @NonCPS void remove() {
        def j=Jenkins.get()
        need(workers.every { k,v -> !j.getNode(k) || (j.getNode(k).is(v) &&
             !v.toComputer().online && v.toComputer().idle) },'workers still busy')
        workers.each { k,v -> if (j.getNode(k)?.is(v)) j.removeNode(v) }
        j.getExtensionList(QueueListener).remove(demand)
        j.getExtensionList(QueueTaskDispatcher).remove(this)
        File active=new File(root,'active.json')
        if (active.exists() && new JsonSlurperClassic().parseText(active.getText('UTF-8')).id==id)
            Files.delete(active.toPath())
    }

    @NonCPS static String begin(WorkflowRun run, String commit) {
        def j=Jenkins.get()
        File dir=new File(j.rootDir,'shiba-app-source')
        def b=profile(dir)
        verify(run,commit,b)
        String cache=new AppMirror().refresh(run,commit)
        def w=new AppSourceWindow(run,commit,b.library,cache,dir)
        Queue.withLock({
            need(profile(dir)==b && !new File(dir,'active.json').exists() && dedicated(w.supplier) &&
                !w.supplier.toComputer().online && w.supplier.toComputer().idle &&
                ROLES.every { !j.getNode(it) } && !j.nodes.any { n -> n.assignedLabels.any { l ->
                    (l.name in ROLES || l.name==SUPPLY) && l.name!=n.nodeName
                } },'another work in progress')
            try {
                j.getExtensionList(QueueTaskDispatcher).add(w)
                j.getExtensionList(QueueListener).add(w.demand)
                ROLES.each { name ->
                    def node=new DailyWorker(name)
                    w.workers[name]=node
                    j.addNode(node)
                    need(dedicated(node),'worker binding failed')
                }
                w.publish('working')
            } catch (Exception e) {
                w.closing=true
                w.remove()
                throw e
            }
        } as Runnable)
        w.id
    }

    @NonCPS static void close(WorkflowRun run, String id) {
        def j=Jenkins.get()
        def list=j.getExtensionList(QueueTaskDispatcher).findAll { it.class.name==AppSourceWindow.name }
        need(list.size()==1 && list[0].id==id && list[0].run.is(run),'window changed')
        def w=list[0]
        Queue.withLock({
            w.closing=true
            w.publish('closing')
        } as Runnable)
    }

    @NonCPS static boolean finish(WorkflowRun run,String id) {
        def j=Jenkins.get()
        boolean done=false
        Queue.withLock({
            def list=j.getExtensionList(QueueTaskDispatcher).findAll { it.class.name==AppSourceWindow.name }
            need(list.size()==1 && list[0].id==id && list[0].run.is(run) && list[0].closing,'window changed')
            def w=list[0]
            if (w.workers.values().every { n -> !n.toComputer().online && n.toComputer().idle } &&
                   !w.supplier.toComputer().online) {
                w.remove()
                done=true
            }
        } as Runnable)
        done
    }
}
