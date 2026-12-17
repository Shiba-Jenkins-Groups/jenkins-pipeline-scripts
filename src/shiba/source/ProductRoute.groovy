package shiba.source

import com.cloudbees.groovy.cps.NonCPS
import shiba.products.ShibaApp

/**
 * Resolve the exact registered job before any node allocation. Never allow
 * labels, credentials or release permission to come from a caller. SCM, CPS,
 * queue, provider, sandbox and digest checks remain at the worker boundary.
 */
final class ProductRoute {
    private ProductRoute() {}

    @NonCPS
    static boolean source(String actual, String branch) {
        return actual == ShibaApp.SOURCE_JOB && branch == 'develop'
    }

    @NonCPS
    static boolean candidate(String actual, String branch) {
        return actual == ShibaApp.CANDIDATE_JOB && branch == 'prod'
    }

    @NonCPS
    static void checkSource(String job, String actual, String branch, boolean changeOrTag) {
        if (!actual || job != actual || changeOrTag || !source(actual, branch)) {
            throw new IllegalStateException('Unregistered source job, branch or change request')
        }
    }
}
