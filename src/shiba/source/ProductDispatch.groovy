package shiba.source

import com.cloudbees.groovy.cps.NonCPS
import hudson.model.Cause
import jenkins.scm.api.SCMRevisionAction
import org.jenkinsci.plugins.workflow.cps.replay.ReplayCause
import org.jenkinsci.plugins.workflow.job.WorkflowRun
import org.jenkinsci.plugins.workflow.libs.LibrariesAction
import org.jenkinsci.plugins.workflow.multibranch.BranchJobProperty
import org.jenkinsci.plugins.workflow.multibranch.SCMBinder
import java.security.MessageDigest

/** Pair the two unprivileged stages of one trusted multibranch build.
 * No label parameter, checkout, credential binding or product publishing capability.
 * The operator independently verifies both receipts and the actual bytes.
 */
final class ProductDispatch {
    private static final Map WORK = [
        'shiba-go-ditch-recognition-project/prod':'shiba-recognition',
        'claude-project/develop':'shiba-claude-develop',
        'claude-project/main':'shiba-claude-main',
        'woof-woof-project/main':'shiba-woof-main'
    ].asImmutable()

    @NonCPS
    private static void need(boolean ok) {
        if (!ok) throw new IllegalArgumentException('Unverified product worker handoff')
    }

    @NonCPS
    private static boolean hex(Object value, int width) {
        value instanceof String && value.length()==width && value ==~ /[a-f0-9]+/ && value != '0'*width
    }

    @NonCPS
    private static boolean number(Object value) {
        (value instanceof Long || value instanceof Integer) && value>0
    }

    @NonCPS
    static Map identify(WorkflowRun run) {
        String job = run.parent.fullName
        need(WORK.containsKey(job) && run.isBuilding() && !run.parent.disabled &&
            !run.getCause(ReplayCause) && run.execution?.sandbox && run.parent.definition?.class==SCMBinder &&
            run.parent.parent.projectFactory?.scriptPath=='Jenkinsfile')
        def branch=run.parent.getProperty(BranchJobProperty)?.branch
        def refs=run.getActions(SCMRevisionAction)
        def libs=run.getActions(LibrariesAction)
        need(branch?.head?.class?.name=='org.jenkinsci.plugins.github_branch_source.BranchSCMHead' &&
             refs.size()==1 && refs[0].sourceId==branch.sourceId &&
             refs[0].revision?.class?.name=='jenkins.plugins.git.AbstractGitSCMSource$SCMRevisionImpl' &&
             refs[0].revision.deterministic && refs[0].revision.head==branch.head &&
             libs.size()==1 && libs[0].libraries.size()==1)
        def lib=libs[0].libraries[0]
        String script=run.execution.script
        need(lib.trusted && lib.name=='jenkins-pipeline' && hex(lib.version,40) &&
            script.count("@Library('jenkins-pipeline@"+lib.version+"') _")==1)
        need(run.causes && run.causes.every { cause ->
            (cause.class==Cause.UserIdCause && cause.userId) || (!job.startsWith('shiba-go-ditch-') &&
                cause.class.name in ['jenkins.branch.BranchEventCause','jenkins.branch.BranchIndexingCause'])
        })
        Map identity=[job:job, build:run.number, queue:run.queueId, branch:branch.head.name,
            source:branch.sourceId, commit:refs[0].revision.hash, library:lib.version,
            script:MessageDigest.getInstance('SHA-256').digest(script.getBytes('UTF-8')).encodeHex().toString()]
        worker(identity,'compile-offline')
        identity
    }

    @NonCPS
    static String worker(Map id,String stage) {
        need(id?.keySet()==(['job','build','queue','source','branch','commit','library','script'] as Set) &&
             WORK.containsKey(id.job) && stage in ['compile-offline','image-relay'] &&
             id.branch==id.job.split('/')[1] && number(id.build) && number(id.queue) &&
             hex(id.commit,40) && hex(id.library,40) && hex(id.script,64))
        String scm=id.job.startsWith('shiba-go-ditch-') ?
            'shiba-receipt-recognition-github' : id.job.split('/')[0]+'-github'
        need(id.source==scm)
        WORK[id.job]+'-'+stage
    }

    @NonCPS
    static Map request(Map id, String purpose, long task) {
        worker(id,purpose)
        need(task>id.queue)
        (id.findAll { k,v -> k!='branch' })+[purpose:purpose,task:task]
    }

    /** The two records must be retrieved by the owner, never from a job parameter.
     * A receipt is only a reference to the underlying checks and never replaces them.
     */
    @NonCPS
    static Map pair(Map id, Map compile, Map relay) {
        Map proof=[:]
        for (String stage : ['compile-offline','image-relay']) {
            Map row=stage=='compile-offline' ? compile : relay
            String name=worker(id,stage)
            need(number(row?.task) && hex(row.run,32) && hex(row.tree,40) &&
                hex(row.worker,64) && hex(row.artifact,64) && hex(row.evidence,64))
            Map expected=request(id,stage,row.task)+[node:name,worker:row.worker,run:row.run,
                tree:row.tree,artifact:row.artifact,evidence:row.evidence,
                shared_engine:false,writer_credentials:false,withdrawn:true]
            if (stage=='image-relay') {
                need(row.task>compile.task && row.worker!=compile.worker && row.tree==compile.tree &&
                    row.run==compile.run && row.artifact==compile.artifact && row.evidence!=compile.evidence &&
                    row.manifest instanceof String && row.manifest.startsWith('sha256:') &&
                    hex(row.manifest.substring(7),64))
                expected += [compiler_evidence:compile.evidence,manifest:row.manifest]
            }
            need(row==expected)
            proof[stage]=row.evidence
        }
        [identity:id.clone(),tree:compile.tree,artifact:compile.artifact,manifest:relay.manifest,
         references:proof,release_authority:false]
    }
}
