package shiba.maintenance

import com.cloudbees.groovy.cps.NonCPS
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic
import hudson.model.Node
import hudson.model.Queue
import hudson.model.Slave
import hudson.model.labels.LabelAtom
import hudson.model.queue.CauseOfBlockage
import hudson.model.queue.QueueListener
import hudson.model.queue.QueueTaskDispatcher
import hudson.slaves.EphemeralNode
import hudson.slaves.JNLPLauncher
import jenkins.model.Jenkins
import org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition
import org.jenkinsci.plugins.workflow.cps.replay.ReplayCause
import org.jenkinsci.plugins.workflow.job.WorkflowRun
import org.jenkinsci.plugins.workflow.libs.LibrariesAction
import org.jenkinsci.plugins.workflow.support.steps.ExecutorStepExecution.PlaceholderTask
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.StandardCopyOption
import java.security.MessageDigest

class MaintenanceWorker extends Slave implements EphemeralNode {
    MaintenanceWorker(String name) {
        super(name, '/home/jenkins/agent', new JNLPLauncher())
        setMode(Node.Mode.EXCLUSIVE)
        setNumExecutors(1)
        setLabelString('')
    }
    @NonCPS Node asNode() { this }
    @NonCPS Slave.SlaveDescriptor getDescriptor() { DESCRIPTOR }
    static final Slave.SlaveDescriptor DESCRIPTOR = new Info()
    static class Info extends Slave.SlaveDescriptor {
        @NonCPS String getDisplayName() { 'Single-use maintenance worker' }
        @NonCPS boolean isInstantiable() { false }
    }
}

class ReservedWorker extends CauseOfBlockage {
    @NonCPS String getShortDescription() { 'Reserved for the verified maintenance task' }
}

class MaintenanceDemand extends QueueListener {
    MaintenanceWindow window
    @NonCPS void onEnterWaiting(Queue.WaitingItem item) {
        if (item.id > 0 && !window.request.task && window.owns(item.task)) window.request.claim(item.id)
    }
}

/** Single writer, serialized by the Jenkins queue lock. A stale file is never adopted. */
class MaintenanceRequest {
    final File root, active
    final Map binding
    final int build
    final long queue, expires
    final String id
    volatile long task = 0L
    volatile boolean closing = false

    MaintenanceRequest(File dir, Map b, int number, long queueId) {
        root = dir
        active = new File(dir,'active.json')
        binding = b
        build = number
        queue = queueId
        id = UUID.randomUUID().toString().replace('-', '')
        expires = System.currentTimeMillis().intdiv(1000L) + 3600L
    }

    @NonCPS String json() {
        JsonOutput.toJson([schema:'maintenance/v1',job:binding.job,library:binding.library,script:binding.script,
            build:build,queue:queue,task:task,id:id,expires:expires,phase:closing ? 'closing' : 'working'])
    }

    @NonCPS boolean current() {
        active.canonicalFile == active.absoluteFile && active.isFile() && active.length() <= 2048L &&
            active.getText('UTF-8') == json()
    }

    @NonCPS boolean available() {
        !closing && System.currentTimeMillis() < expires * 1000L
    }

    @NonCPS boolean allows(long queueItem) {
        task > 0L && task == queueItem && available() && current() &&
            MaintenanceWindow.profile(root, binding.job) == binding
    }

    @NonCPS void start() {
        MaintenanceWindow.need(available() && task == 0L && Files.notExists(active.toPath(), LinkOption.NOFOLLOW_LINKS) &&
            MaintenanceWindow.profile(root, binding.job) == binding, 'request already exists or binding changed')
        publish()
    }

    @NonCPS void claim(long queueItem) {
        MaintenanceWindow.need(task == 0L && queueItem > 0L && available() && current() &&
            MaintenanceWindow.profile(root, binding.job) == binding, 'request changed')
        task = queueItem
        publish()
    }

    @NonCPS void close() {
        MaintenanceWindow.need(!closing && current(), 'request changed')
        closing = true
        publish()
    }

    @NonCPS private void publish() {
        def tmp = Files.createTempFile(root.toPath(), 'request-', '.tmp')
        try {
            Files.write(tmp, json().getBytes('UTF-8'))
            Files.move(tmp, active.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
        } finally {
            Files.deleteIfExists(tmp)
        }
    }
}

/** One inline Pipeline, one top-level node(), one non-reusable request per role.
 * Jenkins objects stay in controller extensions and never cross a CPS suspension. */
class MaintenanceWindow extends QueueTaskDispatcher {
    static final Map ROLES = [
        'shiba-macos-scan':'macos', 'infra-security-scan':'infra',
        'harbor-vulnerability-sync':'harbor', 'k3d-pool-maintenance':'k3d'
    ].asImmutable()
    final WorkflowRun run
    final String name
    final MaintenanceRequest request
    final MaintenanceDemand demand
    final MaintenanceWorker worker

    MaintenanceWindow(WorkflowRun r, File dir, Map b) {
        run = r
        name = 'shiba-maint-' + ROLES[b.job]
        request = new MaintenanceRequest(dir, b, r.number, r.queueId)
        demand = new MaintenanceDemand(window:this)
        worker = new MaintenanceWorker(name)
    }

    @NonCPS static void need(boolean ok, String why) {
        if (!ok) throw new IllegalStateException('Maintenance worker: ' + why)
    }

    @NonCPS static Map profile(File dir, String job) {
        File f = new File(dir,'binding.json')
        need(ROLES.containsKey(job) && dir.name == ROLES[job] && f.canonicalFile == f.absoluteFile &&
             f.isFile() && f.length() <= 2048L, 'no managed binding')
        def b = new JsonSlurperClassic().parseText(f.getText('UTF-8'))
        need(b instanceof Map && b.keySet() == (['schema','job','library','script','enabled'] as Set) &&
             b.schema == 'maintenance/v1' && b.job == job && b.enabled == true &&
             b.library instanceof String && b.library ==~ /[a-f0-9]{40}/ &&
             b.script instanceof String && b.script ==~ /[a-f0-9]{64}/, 'invalid binding')
        b
    }

    @NonCPS static void verifyScript(Map b, String script, List actions) {
        def libs = actions.size() == 1 ? actions[0].libraries : null
        need(libs?.size() == 1 && libs[0].trusted && libs[0].name == 'jenkins-pipeline' &&
             libs[0].version == b.library &&
             script.trim().startsWith("@Library('jenkins-pipeline@" + b.library + "') _"), 'wrong library')
        String digest = MessageDigest.getInstance('SHA-256').digest(script.getBytes('UTF-8')).encodeHex().toString()
        need(digest == b.script, 'wrong script')
    }

    @NonCPS static void verify(WorkflowRun r, Map b) {
        def j = Jenkins.get()
        def d = r.parent.definition
        need(j.useSecurity && !j.quietingDown && j.numExecutors == 0 && r.building && r.queueId > 0 &&
             r.parent.fullName == b.job && j.getItemByFullName(b.job)?.is(r.parent) &&
             d?.class == CpsFlowDefinition && d.sandbox && r.execution?.sandbox &&
             !r.getCause(ReplayCause) && r.execution.script == d.script, 'wrong job or definition')
        verifyScript(b, r.execution.script, r.getActions(LibrariesAction))
    }

    @NonCPS boolean dedicated(Node n) {
        n.is(worker) && n.nodeName == name && n.mode == Node.Mode.EXCLUSIVE && n.numExecutors == 1 &&
            n.remoteFS == '/home/jenkins/agent' && n.launcher.class == JNLPLauncher &&
            n.labelString in ['',name] && n.assignedLabels*.name == [name] &&
            Jenkins.get().getNode(name)?.is(n)
    }

    @NonCPS boolean owns(Queue.Task t) {
        request.available() && run.building &&
            t instanceof PlaceholderTask && t.ownerTask?.is(run.parent) && t.run()?.is(run) &&
            t.assignedLabel instanceof LabelAtom && t.assignedLabel.name == name
    }

    @NonCPS CauseOfBlockage canTake(Node node, Queue.BuildableItem item) {
        try {
            def t = item.task
            if (node.nodeName != name && (!(t instanceof PlaceholderTask) || !t.ownerTask?.is(run.parent))) return null
            if (owns(t) && dedicated(node) && request.allows(item.id)) return null
        } catch (Exception ignored) { /* fail closed */ }
        new ReservedWorker()
    }

    @NonCPS static boolean drained(def computer) {
        // A temporarily offline computer can still have a live remoting channel.
        computer != null && !computer.online && !computer.connected && !computer.connecting && computer.idle
    }

    @NonCPS void remove() {
        def j = Jenkins.get()
        if (j.getNode(name)) {
            need(j.getNode(name).is(worker) && drained(worker.toComputer()), 'worker not drained')
            j.removeNode(worker)
        }
        j.getExtensionList(QueueListener).remove(demand)
        j.getExtensionList(QueueTaskDispatcher).remove(this)
        if (request.current()) Files.delete(request.active.toPath())
    }

    @NonCPS static String begin(WorkflowRun run) {
        def j = Jenkins.get()
        String job = run.parent.fullName
        need(ROLES.containsKey(job), 'unknown job')
        File dir = new File(j.rootDir, 'shiba-maintenance/' + ROLES[job])
        def b = profile(dir, job)
        verify(run, b)
        def w = new MaintenanceWindow(run, dir, b)
        Queue.withLock({
            need(profile(dir, job) == b && Files.notExists(new File(dir,'active.json').toPath(), LinkOption.NOFOLLOW_LINKS) &&
                 !j.getNode(w.name) && !j.nodes.any { n -> n.assignedLabels.any { it.name == w.name } } &&
                 !j.getExtensionList(QueueTaskDispatcher).any { it.class.name == MaintenanceWindow.name && it.name == w.name },
                 'role already in use')
            try {
                j.getExtensionList(QueueTaskDispatcher).add(w)
                j.getExtensionList(QueueListener).add(w.demand)
                j.addNode(w.worker)
                need(w.dedicated(w.worker), 'wrong worker binding')
                w.request.start()
            } catch (Exception e) {
                w.request.closing = true
                w.remove()
                throw e
            }
        } as Runnable)
        w.request.id
    }

    @NonCPS static def lookup(WorkflowRun run, String id) {
        def list = Jenkins.get().getExtensionList(QueueTaskDispatcher).findAll {
            it.class.name == MaintenanceWindow.name && it.request.id == id && it.run.is(run)
        }
        need(list.size() == 1 && list[0].request.current(), 'window changed')
        list[0]
    }

    @NonCPS static void close(WorkflowRun run, String id) {
        Queue.withLock({
            def w = lookup(run, id)
            w.request.close()
        } as Runnable)
    }

    @NonCPS static boolean finish(WorkflowRun run, String id) {
        boolean done = false
        Queue.withLock({
            def w = lookup(run, id)
            need(w.request.closing, 'not closing')
            if (drained(w.worker.toComputer())) {
                w.remove()
                done = true
            }
        } as Runnable)
        done
    }
}
