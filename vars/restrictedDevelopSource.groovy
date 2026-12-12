// A separate, nonpublishing qualification job. The shared multibranch
// Jenkinsfile and its promotion evidence remain unchanged until cutover.
def call(Map config = [:]) {
    String job = 'shiba-local-artifacts/restricted-source-qualification'
    String commit = config.commit
    if (config.keySet().toList() != ['commit'] || !(commit ==~ /[a-f0-9]{40}/) ||
            env.JOB_NAME != job || currentBuild.fullProjectName != job ||
            currentBuild.number.toString() != env.BUILD_NUMBER || !(env.BUILD_NUMBER ==~ /[1-9][0-9]*/) ||
            env.CHANGE_ID || env.CHANGE_BRANCH || env.TAG_NAME || env.BRANCH_NAME) {
        error('Dedicated qualification job and exact develop source required')
    }
    def causes = currentBuild.getBuildCauses()
    if (causes.size() != 1 || causes[0]._class != 'hudson.model.Cause$UserIdCause' ||
            !causes[0].userId?.trim() || causes[0].userId in ['anonymous','SYSTEM']) {
        error('Single authorized manual qualification required')
    }
    timeout(time: 70, unit: 'MINUTES') {
        withEnv(["GIT_COMMIT=${commit}", 'GIT_BRANCH=develop']) {
            def source = checkoutSource(commit)
            String pin = downloadBundle()
            withEnv(["SOURCE_PACK_SHA256=${source.pack}", "SOURCE_TREE=${source.tree}",
                     "DEPENDENCY_RECEIPT_SHA256=${pin}"]) {
                consumeOffline(true)
                consumeOffline(false)
            }
        }
    }
}

private void onWorker(String label, Closure action) {
    node(label) {
        if (env.NODE_NAME != label) { error('Wrong source node') }
        if (label == 'shiba-app-source-offline') {
            // Match the build context path used by the isolated image assembler.
            String fixed = '/home/jenkins/agent/workspace/isolated-compile'
            ws(fixed) {
                if (env.WORKSPACE != fixed) { error('Compilation workspace already in use') }
                useEmptyWorkspace(action)
            }
        } else {
            useEmptyWorkspace(action)
        }
    }
}

private void useEmptyWorkspace(Closure action) {
    sh '''
        set -eu
        test "$(id -u)" = 1000
        test ! -e /var/run/docker.sock
        test ! -e /run/buildkit/buildkitd.sock
        test ! -e /run/containerd/containerd.sock
        test ! -e /run/secrets
        test -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${BUILDKIT_HOST:-}${CONTAINER_HOST:-}"
        test -z "$(find . -mindepth 1 -maxdepth 1 -print -quit)"
    '''
    try { action() }
    finally { deleteDir() }
}

private Map checkoutSource(String commit) {
    Map source = [:]
    onWorker('shiba-app-source-scm') {
        stage('Checkout') {
            def scmResult = checkout([
                $class:'GitSCM', branches:[[name:'refs/remotes/origin/develop']],
                // The operator supplies one verified, read-only develop snapshot.
                // The agent has no external route and receives no SCM credential.
                userRemoteConfigs:[[url:'http://source-read:8081/ShibaDev2026/shiba-go-ditch-api-project.git',
                    refspec:'+refs/heads/develop:refs/remotes/origin/develop']],
                extensions:[[$class:'CloneOption', shallow:false, noTags:true, honorRefspec:true]]
            ])
            if (scmResult.GIT_COMMIT != commit) { error('Develop tip moved') }
            sh '''
                set -eu
                test "$(git rev-parse HEAD)" = "$GIT_COMMIT"
                test "$(git rev-parse refs/remotes/origin/develop)" = "$GIT_COMMIT"
                test "$(git rev-parse --is-shallow-repository)" = false
                test -z "$(git status --porcelain)"
                for path in .pipeline source.pack .nexus-deps gitleaks-report.json; do
                    test ! -e "$path" && test ! -L "$path" || exit 1
                done
                for path in go.mod go.sum scripts/ci/nexus-deps.py scripts/lib/ci-go-toolchain.py scripts/ci/semgrep-requirements.txt; do
                    case "$(git ls-tree HEAD -- "$path")" in
                        '100644 blob '*|'100755 blob '*) ;;
                        *) exit 1 ;;
                    esac
                done
            '''
            source.tree = sh(script: 'git rev-parse HEAD^{tree}', returnStdout:true).trim()
        }
        stage('Load Scripts') {
            for (name in ['detect.sh','common/error-handler.sh','common/secret-scan.sh','common/branch-policy.sh']) {
                writeFile file: ".pipeline/scripts/${name}", text: libraryResource("scripts/${name}")
            }
        }
        stage('Detect') {
            sh '''#!/bin/bash
                set -euo pipefail
                bash .pipeline/scripts/detect.sh | grep -qx LANGUAGE=go
                source .pipeline/scripts/common/branch-policy.sh
                derive_branch_policy develop
                [[ "$POLICY_NAME" == develop && "$PIPELINE_TRUST" == trusted && "$DO_SECRET_SCAN" == true ]]
                [[ "$TEST_LEVEL" == unit && "$DO_PACKAGE" == true ]]
            '''
        }
        stage('Secret Scan') {
            sh 'SECRET_SCAN_EXIT_CODE=1 bash .pipeline/scripts/common/secret-scan.sh'
            archiveArtifacts artifacts:'gitleaks-report.json', allowEmptyArchive:false
            // Transfer one tree and its commit. The receiving worker gets no
            // Git remote, credentials, hooks, checkout cache, or checkout tar.
            sh '''#!/bin/bash
                set -euo pipefail
                git diff --quiet HEAD --
                { git rev-parse HEAD; git rev-list --objects --no-object-names "HEAD^{tree}"; } |
                    git pack-objects --stdout --quiet > .pipeline/source.pack
            '''
            source.pack = sh(script:'sha256sum .pipeline/source.pack', returnStdout:true).take(64)
            stash name:'restricted-source', includes:'.pipeline/source.pack'
            stash name:'restricted-locks', includes:'go.mod,go.sum,scripts/ci/nexus-deps.py,scripts/lib/ci-go-toolchain.py,scripts/ci/semgrep-requirements.txt'
        }
    }
    return source
}

private String downloadBundle() {
    String receipt = ''
    stage('Nexus dependencies') {
        onWorker('shiba-nexus-download') {
            unstash 'restricted-locks'
            sh '''
                set -eu
                test "$SHIBA_CI_NEXUS_ONLY" = 1
                sha256sum -c <<'PINS'
bf605149007f60a832393b2cd339d01542ed5a5a7b6837e27605f7ce38b23685  scripts/ci/nexus-deps.py
ce36046ef821d894955acedebb8c0ac25536186aa368431da69e6640694016a1  scripts/lib/ci-go-toolchain.py
PINS
                /usr/bin/python3 -I -B scripts/ci/nexus-deps.py prepare --wheels
            '''
            receipt = sh(script:'sha256sum .nexus-deps/receipt.json',returnStdout:true).take(64)
            archiveArtifacts artifacts:'.nexus-deps/receipt.json', allowEmptyArchive:false
            stash name:'restricted-packages', includes:'.nexus-deps/bundle.tar,.nexus-deps/receipt.json'
        }
    }
    return receipt
}

private void consumeOffline(boolean scan) {
    onWorker(scan ? 'shiba-app-sast-offline' : 'shiba-app-source-offline') {
        unstash 'restricted-source'
        unstash 'restricted-packages'
        def files = ['common/restricted-develop.py']
        if (!scan) {
            files += ['common/error-handler.sh','common/branch-policy.sh','common/version.sh','common/git-tag.sh',
                      'common/nexus-upload.sh','go/go-env.sh','go/go-build.sh','go/go-test.sh','go/go-archive.sh']
        }
        for (name in files) {
            writeFile file:".pipeline/scripts/${name}", text:libraryResource("scripts/${name}")
        }
        if (scan) {
            stage('Semgrep SAST') {
                sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-develop.py semgrep'
                archiveArtifacts artifacts:'reports/semgrep/receipt.json,reports/semgrep/semgrep.json,reports/semgrep/semgrep.sarif',
                                 allowEmptyArchive:false
            }
        } else {
            String binary = ''
            stage('Build') {
                sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-develop.py build'
                binary = sh(script:'sha256sum .gobuild/app', returnStdout:true).take(64)
            }
            withEnv(["SOURCE_BINARY_SHA256=${binary}"]) {
                String report = ''
                stage('Test') {
                    sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-develop.py test'
                    junit allowEmptyResults:false, testResults:'reports/junit/go-tests.xml'
                    report = sh(script:'sha256sum reports/junit/go-tests.xml', returnStdout:true).take(64)
                }
                stage('Package / Publish / Tag') {
                    withEnv(["SOURCE_JUNIT_SHA256=${report}"]) {
                        sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-develop.py archive'
                    }
                    archiveArtifacts artifacts:'reports/source-worker.json', allowEmptyArchive:false
                }
            }
        }
    }
}
