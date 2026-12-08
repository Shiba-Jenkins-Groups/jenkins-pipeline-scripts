// Builds and signs only the native macOS owner bundle for one fixed App maintenance target.
def call(Map config = [:]) {
    def job = 'shiba-release-automation/shiba-go-ditch-api-project-owner-artifact-only'
    def targetDigest = 'acbaf17cb8dcea382f88b62a464bde95e5107838884bf7b48cc39fea3c8fbf71'
    def approver = 'claude-code-use'
    def attempts = currentBuild.getBuildCauses()
    if (env.JOB_NAME != job ||
        !(config.libraryRevision ==~ /[a-f0-9]{40}/) ||
        !(config.sourceCommit ==~ /[a-f0-9]{40}/) ||
        attempts.size() != 1 || attempts[0]._class != 'hudson.model.Cause$UserIdCause' ||
        attempts[0].userId != approver || params.EXPECTED_COMMIT != config.sourceCommit ||
        params.EXPECTED_TARGET_DIGEST != targetDigest) {
        error('Exact App owner maintenance source, target and authorized manual cause required')
    }

    properties([disableConcurrentBuilds(),
                buildDiscarder(logRotator(numToKeepStr: '5')),
                parameters([
                    string(name: 'EXPECTED_COMMIT', defaultValue: '', description: 'Exact reviewed maintenance source commit'),
                    string(name: 'EXPECTED_TARGET_DIGEST', defaultValue: '', description: '64-hex immutable digest of the existing PROD App 1.1.51')
                ])])

    timeout(time: 40, unit: 'MINUTES') {
        node('ci-untrusted') {
            dir("app-owner-candidate-${env.BUILD_NUMBER}") {
                try {
                    stage('Isolated Source Preflight') {
                        sh '''#!/usr/bin/env bash
set -euo pipefail
[[ "$(id -u)" != 0 ]]
[[ ! -S /var/run/docker.sock && ! -S /run/docker.sock ]]
[[ -z "${DOCKER_HOST:-}" ]]
[[ ! -e /var/jenkins_home && ! -e /Users/surpend/Developer ]]
'''
                    }
                    stage('Checkout Exact Maintenance Source') {
                        checkout([$class: 'GitSCM',
                                  branches: [[name: config.sourceCommit]],
                                  userRemoteConfigs: [[url: 'https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git',
                                                       credentialsId: 'github-scm-readonly',
                                                       refspec: '+refs/heads/codex/prod-app-once-restart:refs/remotes/origin/codex/prod-app-once-restart']],
                                  extensions: [[$class: 'CloneOption', honorRefspec: true, noTags: true]]])
                        writeFile file: 'reviewed-maintenance-source.txt', text: config.sourceCommit + '\n'
                        sh '''#!/usr/bin/env bash
set -euo pipefail
test "$(git rev-parse HEAD)" = "$(cat reviewed-maintenance-source.txt)"
test "$(cat VERSION)" = 1.1.51
test -z "$(git status --porcelain --untracked-files=no)"
'''
                    }
                    stage('Verify and Build Native Owner Candidate') {
                        sh '''#!/usr/bin/env bash
set -euo pipefail
export WORKSPACE="$PWD"
# The shared image's Go cache can be owned by another agent UID.
owner_go_root="$(mktemp -d "$WORKSPACE/.owner-go.XXXXXXXX")"
export GOPATH="$owner_go_root/gopath"
export GOCACHE="$owner_go_root/build"
export GOMODCACHE="$owner_go_root/modules"
mkdir -m 700 "$GOPATH" "$GOCACHE" "$GOMODCACHE"
# Keep downloaded module directories removable by the workspace cleanup.
export GOFLAGS="${GOFLAGS:+$GOFLAGS }-modcacherw"
. ./go-pipeline.env
go vet -mod=readonly ./cmd/service-control-owner ./internal/hostcontrol
go test -mod=readonly ./cmd/service-control-owner ./internal/hostcontrol
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -p 'service_control*test.py'
bash tests/service-control-artifact.sh --ci
go version -m dist/service-control/owner-darwin-arm64 | grep -F "vcs.revision=$(cat reviewed-maintenance-source.txt)"
'''
                        stash name: 'app-owner-candidate', includes: 'dist/service-control/*', useDefaultExcludes: true
                    }
                } finally {
                    deleteDir()
                }
            }
        }

        node('ci-image-builder') {
            dir("app-owner-issuer-${env.BUILD_NUMBER}") {
                try {
                    stage('Seal Verified Owner Maintenance Bundle') {
                        unstash 'app-owner-candidate'
                        writeFile file: 'app-owner-artifact.py', text: libraryResource('scripts/common/app-owner-artifact.py')
                        withEnv(["MAINTENANCE_LIBRARY=${config.libraryRevision}", "MAINTENANCE_SOURCE=${config.sourceCommit}",
                                 "MAINTENANCE_TARGET=${targetDigest}", "MAINTENANCE_ACTOR=${approver}"]) {
                            withCredentials([file(credentialsId: 'shiba-auto-release-receipt-key', variable: 'OWNER_SIGNING_KEY')]) {
                                sh '''#!/usr/bin/env bash
set -euo pipefail
umask 077
python3 -I -B app-owner-artifact.py seal \
  --source "$MAINTENANCE_SOURCE" --library "$MAINTENANCE_LIBRARY" \
  --target-digest "$MAINTENANCE_TARGET" --target-owner-build 125 --build-number "$BUILD_NUMBER" \
  --candidate dist/service-control --receipt-key "$OWNER_SIGNING_KEY" \
  --requested-by "$MAINTENANCE_ACTOR" --output signed
'''
                            }
                        }
                        archiveArtifacts artifacts: 'signed/owner-artifact.json,signed/owner-artifact.sig,signed/owner-artifact-key.der,signed/owner-bundle.tgz',
                                         allowEmptyArchive: false, onlyIfSuccessful: true
                    }
                    currentBuild.description = "Native owner bundle for current PROD App 1.1.51 only"
                } finally {
                    deleteDir()
                }
            }
        }
    }
}
