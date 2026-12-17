import shiba.source.ProductRoute

// Only this pinned App candidate is enrolled. Other products use their own
// immutable adapter. Never fall through to a shared engine or legacy worker.
def call(Map config = [:]) {
    if (!ProductRoute.candidate(env.JOB_NAME, env.BRANCH_NAME) ||
            config?.isolatedAppCandidate != true) {
        error('No admitted candidate route for this job and branch')
        return
    }
    if (env.CHANGE_ID || env.CHANGE_BRANCH || env.CHANGE_TARGET || env.TAG_NAME ||
            config.controlledReleaseCandidate != true || config.nexusDependencies != true ||
            config.runtimeVerification != 'container' || config.scanAuthority != 'coordinator' ||
            config.releaseFinalizeAfterVerification != true || (config.profile ?: 'full') != 'full' ||
            config.ciStages || config.cdStages || config.additionalImages) {
        error('Invalid isolated App candidate route')
        return
    }
    return isolatedAppCandidate()
}
