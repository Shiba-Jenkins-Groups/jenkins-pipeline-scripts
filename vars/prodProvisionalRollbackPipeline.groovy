import com.cloudbees.groovy.cps.NonCPS
import groovy.json.JsonSlurperClassic

@NonCPS
def parseRollbackJson(String raw) {
    new JsonSlurperClassic().parseText(raw)
}

// Standalone, manually authorized incident job. No coordinator dispatch,
// runtime prerequisites setup, release retry or fallback deploy.
def call(Map config = [:]) {
    def job = 'shiba-release-automation/shiba-go-ditch-api-project-prod-provisional-rollback'
    def runtime = '/Users/surpend/Developer/01_project/shiba-go-ditch-api-project'
    if (config.enabled != true || env.JOB_NAME != job) { error('Provisional rollback job is disabled or misrouted') }
    ['nodeLabel', 'stateDirectory', 'dockerEngineId', 'receiptKeyCredentials', 'scmCredentials', 'libraryRevision', 'approver'].each { key ->
        if (!(config[key] instanceof String) || !config[key].trim() || config[key] != config[key].trim()) {
            error("Missing trusted provisional rollback setting ${key}")
        }
    }
    if (!(config.libraryRevision ==~ /[0-9a-f]{40}/) || !config.stateDirectory.startsWith('/')) {
        error('Provisional rollback requires a pinned Library and existing absolute owner state directory')
    }
    def causes = currentBuild.getBuildCauses()
    if (causes.size() != 1 || causes[0]._class != 'hudson.model.Cause$UserIdCause' || causes[0].userId != config.approver) {
        error('Provisional rollback requires the configured incident approver and a single manual cause')
    }
    def review = params.INCIDENT_REVIEW_JSON?.toString() ?: ''
    def reviewSha = params.EXPECTED_REVIEW_SHA256?.toString() ?: ''
    def operation = params.EXPECTED_OPERATION_ID?.toString() ?: ''
    if (!review.trim() || review.size() > 65536 || !(reviewSha ==~ /[0-9a-f]{64}/) ||
        !(operation ==~ /[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}/) ||
        !(env.BUILD_NUMBER ==~ /[1-9][0-9]{0,8}/)) {
        error('Exact incident review, canonical SHA-256 and operation UUID required')
    }

    timeout(time: 25, unit: 'MINUTES') {
        node(config.nodeLabel) {
            dir("provisional-rollback-${env.BUILD_NUMBER}") {
                try {
                    ['release-provisional-rollback-job.py', 'release-deploy.py', 'release-promotion.py', 'release-gate.py',
                     'release-rebuild.py', 'release-evidence.py', 'release-app-binding.py', 'release-app-binding-rollback.py',
                     'release-owner-predecessor.py', 'release-omlx-admission.py', 'release-omlx-rollback-1164.py',
                     'xml_limits.py'].each { name ->
                        writeFile file: "control/${name}", text: libraryResource("scripts/common/${name}")
                    }
                    writeFile file: 'operator-review.json', text: review
                    withEnv(["RELEASE_ROLLBACK_AUTHOR=${config.approver}", "RELEASE_ROLLBACK_OPERATION=${operation}",
                             "RELEASE_ROLLBACK_REVIEW_SHA=${reviewSha}", "RELEASE_LIBRARY_REVISION=${config.libraryRevision}",
                             "RELEASE_RUNTIME_ROOT=${runtime}", "RELEASE_STATE=${config.stateDirectory}",
                             "RELEASE_ENGINE=${config.dockerEngineId}", 'PYTHONDONTWRITEBYTECODE=1', 'INCIDENT_REVIEW_JSON=']) {
                        stage('Qualify Exact Incident and Predecessor') {
                            withCredentials([file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                                sh '''set -e
set +x
umask 077
python3 control/release-provisional-rollback-job.py issue \
    --job "$JOB_NAME" --build "$BUILD_NUMBER" --author "$RELEASE_ROLLBACK_AUTHOR" \
    --operation "$RELEASE_ROLLBACK_OPERATION" --library-revision "$RELEASE_LIBRARY_REVISION" \
    --review operator-review.json --review-sha256 "$RELEASE_ROLLBACK_REVIEW_SHA" \
    --key-file "$RECEIPT_KEY_FILE" --state-directory "$RELEASE_STATE" --engine-id "$RELEASE_ENGINE" \
    --qualification qualification.json --grant grant.json
'''
                            }
                        }
                        def admission = parseRollbackJson(readFile('qualification.json')).payload
                        if (!(admission.source_commit ==~ /[0-9a-f]{40}/) || admission.operation_id != operation ||
                            admission.library_revision != config.libraryRevision || admission.operator_review_sha256 != reviewSha) {
                            error('Signed qualification did not identify this exact incident')
                        }
                        stage('Checkout Exact Failed Deployment Driver') {
                            dir('source') {
                                checkout([$class: 'GitSCM', branches: [[name: admission.source_commit]],
                                    userRemoteConfigs: [[url: 'https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git',
                                        credentialsId: config.scmCredentials]]])
                            }
                        }
                        stage('Single Managed Rollback and Runtime Verification') {
                            withCredentials([file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                                sh '''set -e
set +x
umask 077
python3 control/release-deploy.py rollback-provisional --request grant.json --key-file "$RECEIPT_KEY_FILE" \
    --source source --runtime-root "$RELEASE_RUNTIME_ROOT" --state-directory "$RELEASE_STATE" \
    --docker-engine-id "$RELEASE_ENGINE" --library-revision "$RELEASE_LIBRARY_REVISION" --output rollback-receipt.json
python3 control/release-provisional-rollback-job.py verify-result \
    --job "$JOB_NAME" --build "$BUILD_NUMBER" --author "$RELEASE_ROLLBACK_AUTHOR" \
    --operation "$RELEASE_ROLLBACK_OPERATION" --library-revision "$RELEASE_LIBRARY_REVISION" \
    --key-file "$RECEIPT_KEY_FILE" --qualification qualification.json --receipt rollback-receipt.json
'''
                            }
                        }
                        currentBuild.description = "Provisional App rollback ${operation}"
                    }
                } finally {
                    try {
                        archiveArtifacts artifacts: 'qualification.json,rollback-receipt.json,app-binding-failure.json',
                            allowEmptyArchive: true
                    } finally {
                        deleteDir()
                    }
                }
            }
        }
    }
}
