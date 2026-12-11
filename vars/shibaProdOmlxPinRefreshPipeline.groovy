// One approved receipt binds the existing PROD owner and exact oMLX update.
def call(Map config = [:]) {
    def job = 'shiba-release-automation/shiba-go-ditch-api-project-prod-omlx-pin-refresh'
    def source = 'd7eb7e12568fc06dea19c3134164670574bc7861'
    def plan = 'fd5ce3d3959c708f00f3d2b287cbcdb120736e024bc72ae07695e064a651dee9'
    def operator = 'claude-code-use'
    def causes = currentBuild.getBuildCauses()
    if (env.JOB_NAME != job || env.BUILD_NUMBER != '1' ||
        !(config.libraryRevision ==~ /[a-f0-9]{40}/) ||
        causes.size() != 1 || causes[0]._class != 'hudson.model.Cause$UserIdCause' ||
        causes[0].userId != operator || params.EXPECTED_COMMIT != source || params.EXPECTED_PLAN_SHA256 != plan) {
        error('One exact manually authorized PROD oMLX pin refresh is required')
    }

    timeout(time: 40, unit: 'MINUTES') {
        node('ci-untrusted') {
            dir('omlx-pin-refresh-candidate-1') {
                try {
                    stage('Verify Exact oMLX Maintenance Source') {
                        checkout([$class: 'GitSCM',
                                  branches: [[name: source]],
                                  userRemoteConfigs: [[url: 'https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git',
                                                       credentialsId: 'github-scm-readonly',
                                                       refspec: '+refs/heads/codex/omlx-managed-pin-refresh:refs/remotes/origin/codex/omlx-managed-pin-refresh']],
                                  extensions: [[$class: 'CloneOption', honorRefspec: true, noTags: true]]])
                        withEnv(["EXPECTED_MAINTENANCE_SOURCE=${source}"]) {
                            sh '''#!/usr/bin/env bash
set -euo pipefail
test "$(id -u)" != 0
test ! -S /var/run/docker.sock
test ! -S /run/docker.sock
test -z "${DOCKER_HOST:-}"
test ! -e /var/jenkins_home
test "$(git rev-parse HEAD)" = "$EXPECTED_MAINTENANCE_SOURCE"
test -z "$(git status --porcelain)"
python3 -B scripts/tests/service_control_refresh_omlx_085_test.py -v
mkdir -p candidate/scripts/lib
cp scripts/service-control-refresh-omlx-085.py scripts/service-control-setup.py candidate/scripts/
cp scripts/lib/service-control-artifact.py scripts/lib/service-consumer-admission.py candidate/scripts/lib/
'''
                        }
                        stash name: 'verified-omlx-candidate', includes: 'candidate/**'
                    }
                } finally {
                    deleteDir()
                }
            }
        }
        node('ci-image-builder') {
            dir('omlx-pin-refresh-signer-1') {
                try {
                    stage('Sign Exact oMLX Owner Maintenance Payload') {
                        unstash 'verified-omlx-candidate'
                        writeFile file: 'shiba-omlx-pin-refresh.py', text: libraryResource('scripts/common/shiba-omlx-pin-refresh.py')
                        withCredentials([file(credentialsId: 'shiba-auto-release-receipt-key', variable: 'OWNER_SIGNING_KEY')]) {
                            sh '''#!/usr/bin/env bash
set -euo pipefail
umask 077
python3 -I -B shiba-omlx-pin-refresh.py seal --candidate candidate \
  --signing-key "$OWNER_SIGNING_KEY" --build "$JOB_NAME/$BUILD_NUMBER" --output signed
'''
                        }
                        archiveArtifacts artifacts: 'signed/**', allowEmptyArchive: false, fingerprint: true
                        stash name: 'signed-omlx-maintenance', includes: 'signed/**'
                    }
                } finally {
                    deleteDir()
                }
            }
        }
        node('shiba-prod-owner-macos') {
            dir('omlx-pin-refresh-owner-1') {
                try {
                    stage('Verify Signature and Refresh PROD Owner Pins') {
                        unstash 'signed-omlx-maintenance'
                        writeFile file: 'shiba-omlx-pin-refresh.py', text: libraryResource('scripts/common/shiba-omlx-pin-refresh.py')
                        def applyStatus = sh returnStatus: true, script: '''#!/usr/bin/env bash
set -euo pipefail
umask 077
/usr/bin/python3 -I -B shiba-omlx-pin-refresh.py apply --bundle signed \
  --build "$JOB_NAME/$BUILD_NUMBER" --trusted-key signed/owner-artifact-key.der \
  --output owner-registration.json
'''
                        if (applyStatus == 42) {
                            archiveArtifacts artifacts: 'owner-registration.json', allowEmptyArchive: false
                            def approval = input id: 'confirm-omlx-python-mode',
                                message: 'macOS App Management blocked the exact Python chmod before registration. Confirm the same executable has been changed to mode 0755.',
                                ok: 'Verify mode and continue', submitter: operator,
                                submitterParameter: 'OPERATOR'
                            if (approval != operator) {
                                error('The original approver must confirm the Python permissions')
                            }
                            applyStatus = sh returnStatus: true, script: '''#!/usr/bin/env bash
set -euo pipefail
umask 077
/usr/bin/python3 -I -B shiba-omlx-pin-refresh.py apply --bundle signed \
  --build "$JOB_NAME/$BUILD_NUMBER" --trusted-key signed/owner-artifact-key.der \
  --output owner-registration-after-confirmation.json
'''
                        }
                        if (applyStatus != 0) {
                            error("PROD oMLX owner maintenance stopped (exit ${applyStatus})")
                        }
                    }
                    currentBuild.description = 'PROD oMLX 0.8.5 pins registered; Service Control owner authenticated'
                } finally {
                    archiveArtifacts artifacts: 'owner-registration*.json', allowEmptyArchive: true
                    deleteDir()
                }
            }
        }
    }
}
