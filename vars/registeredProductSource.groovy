import shiba.source.ProductRoute

// The source adapter repeats the run, SCM and binding checks on the real job.
def call() {
    ProductRoute.checkSource(env.JOB_NAME, currentBuild.fullProjectName, env.BRANCH_NAME,
            (env.CHANGE_ID || env.CHANGE_BRANCH || env.CHANGE_TARGET || env.TAG_NAME) as boolean)
    restrictedAppDevelop()
}
