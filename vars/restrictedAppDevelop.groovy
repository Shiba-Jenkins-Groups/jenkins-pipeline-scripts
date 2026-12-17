import shiba.products.ShibaApp
import shiba.source.ProductRoute
import com.cloudbees.groovy.cps.NonCPS
import jenkins.scm.api.SCMRevisionAction
import org.jenkinsci.plugins.workflow.multibranch.BranchJobProperty

// No commit, label, branch, worker URL or release options from the Jenkinsfile.
def call() {
    String commit = developRevision()
    withAppSourceWorkers(commit) {
        restrictedAppSourceStages(commit)
    }
}

String developRevision() {
    String job = ShibaApp.SOURCE_JOB
    if (currentBuild.fullProjectName != job || !ProductRoute.source(env.JOB_NAME, env.BRANCH_NAME) ||
            env.CHANGE_ID || env.CHANGE_BRANCH ||
            env.CHANGE_TARGET || env.TAG_NAME || !(env.BUILD_NUMBER ==~ /[1-9][0-9]*/) ||
            env.BUILD_NUMBER != currentBuild.number.toString()) {
        error('Expected the App develop branch run')
    }
    def causes = currentBuild.getBuildCauses()
    if (causes.size() != 1 || !permittedCause(causes[0])) {
        error('Expected a branch event, SCM poll or authenticated manual source build')
    }
    return revisionOf(currentBuild.rawBuild, job, env.BUILD_NUMBER)
}

private boolean permittedCause(def cause) {
    if (cause._class == 'hudson.model.Cause$UserIdCause') {
        return cause.userId?.trim() && !(cause.userId in ['anonymous', 'SYSTEM'])
    }
    return cause._class in ['jenkins.branch.BranchEventCause', 'jenkins.branch.BranchIndexingCause',
                            'hudson.triggers.SCMTrigger$SCMTriggerCause', 'com.cloudbees.jenkins.GitHubPushCause']
}

// Only return a serializable SHA. A Library SCM action is not a product revision.
@NonCPS
private String revisionOf(def run, String job, String number) {
    String source = ShibaApp.SOURCE_ID
    def branch = run.parent.getProperty(BranchJobProperty)?.branch
    def actions = run.getActions(SCMRevisionAction).findAll { it.sourceId == source }
    if (!run.isBuilding() || run.parent.fullName != job || run.number.toString() != number ||
            branch?.sourceId != source || branch.head.name != 'develop' || actions.size() != 1) {
        throw new IllegalStateException('App SCM revision absent or ambiguous')
    }
    def revision = actions[0].revision
    if (revision?.getClass()?.name != 'jenkins.plugins.git.AbstractGitSCMSource$SCMRevisionImpl' ||
            !revision.deterministic || revision.head != branch.head || !(revision.hash ==~ /[a-f0-9]{40}/)) {
        throw new IllegalStateException('Wrong SCM revision type, head or commit')
    }
    return revision.hash
}
