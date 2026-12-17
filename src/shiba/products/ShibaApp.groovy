package shiba.products

/**
 * Trusted branch-side binding, independent of the candidate workspace.
 * Changes require a reviewed Library pin and matching owner enrollment.
 * The coordinator and deployment Owner have separate protected definitions.
 */
final class ShibaApp {
    static final String PRODUCT = 'shiba-go-ditch-api-project'
    static final String ORGANIZATION = 'ShibaDev2026'
    static final String SOURCE_ID = PRODUCT + '-github'
    static final String SOURCE_JOB = PRODUCT + '/develop'
    static final String CANDIDATE_JOB = PRODUCT + '/prod'
    static final String REMOTE = 'https://github.com/' + ORGANIZATION + '/' + PRODUCT + '.git'
    static final String MIRROR = 'http://source-read:8081/' + ORGANIZATION + '/' + PRODUCT + '.git'
    static final String SCM_READER = 'github-shiba-app-scm-status'
    static final String RUNTIME_USER = '65532:65532'
    static final String REGISTRY = 'localhost:9290'
    static final String INBOX = 'shiba-app-source'
    static final String SCM = 'shiba-app-source-scm'
    static final String SUPPLY = 'shiba-nexus-download'
    static final String SAST = 'shiba-app-sast-offline'
    static final String TEST = 'shiba-app-source-offline'
    static final String COMPILER = 'shiba-app-prod-offline'
    static final String TRANSFER = 'shiba-app-prod-transfer'
    static final String HOME = '/home/jenkins/agent'
    static final String SOURCE_WORK = HOME + '/workspace/isolated-compile'
    static final String COMPILE_WORK = HOME + '/workspace/isolated-app-prod'
    static final String TRANSFER_WORK = HOME + '/workspace/isolated-app-transfer'
    static final String ADMISSION = '/run/shiba-app-compile'
    private ShibaApp() {}
}
