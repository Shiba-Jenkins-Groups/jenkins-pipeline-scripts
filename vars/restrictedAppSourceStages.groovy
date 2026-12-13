import com.cloudbees.groovy.cps.NonCPS
import java.security.MessageDigest

// One declarative invocation inside the controller's per-run worker scope.
// No ambient checkout (or GitHub credential) is allowed on the SCM agent.
def call(String commit) {
    if (commit != restrictedAppDevelop.developRevision()) { error('SCM revision changed') }
    Map audit = [commit:commit, clean:[], artifacts:[:], scmOwned:false, checked:false]
    pipeline {
        agent { label 'shiba-app-source-scm' }
        options {
            timestamps()
            disableConcurrentBuilds()
            skipDefaultCheckout(true)
            timeout(time: 70, unit: 'MINUTES')
        }
        stages {
            stage('Prepare（準備）') {
                stages {
                    stage('Checkout') {
                        steps { script { checkoutSource(audit) } }
                    }
                    stage('Load Scripts') {
                        steps { script {
                            loadScripts(['detect.sh', 'common/error-handler.sh', 'common/secret-scan.sh',
                                         'common/branch-policy.sh'])
                        } }
                    }
                    stage('Detect') {
                        steps {
                            sh '''#!/bin/bash
                                set -euo pipefail
                                bash .pipeline/scripts/detect.sh | grep -x LANGUAGE=go >/dev/null
                                source .pipeline/scripts/common/branch-policy.sh
                                derive_branch_policy develop
                                [[ "$POLICY_NAME" == develop && "$PIPELINE_TRUST" == trusted ]]
                                [[ "$DO_SECRET_SCAN" == true && "$SECRET_SCAN_EXIT_CODE" == 1 ]]
                                [[ "$TEST_LEVEL" == unit && "$DO_PACKAGE" == true ]]
                            '''
                        }
                    }
                }
            }
            stage('Continuous Integration（持續整合）') {
                steps { script { integrate(audit) } }
            }
            stage('Validate source handoff') {
                steps { script {
                    if (restrictedAppDevelop.developRevision() != audit.commit ||
                            audit.clean != ['shiba-app-source-scm','shiba-nexus-download',
                                            'shiba-app-sast-offline','shiba-app-source-offline']) {
                        error('Source run or workspace cleanup mismatch')
                    }
                    verifyArchives(currentBuild.rawBuild, audit.artifacts)
                    audit.checked = true
                } }
            }
        }
        post {
            always {
                script {
                    if (audit.scmOwned) { cleanWorkspace(audit) }
                    if (currentBuild.currentResult == 'SUCCESS' && !audit.checked) {
                        error('Source handoff incomplete')
                    }
                    echo "[develop] source=${audit.commit} result=${currentBuild.currentResult} cleaned=${audit.clean}"
                }
            }
        }
    }
}

private void claim(String label) {
    if (env.NODE_NAME != label) { error('Wrong source node') }
    sh '''
        set -eu
        test "$(id -u)" = 1000
        test ! -e /var/run/docker.sock
        test ! -e /run/buildkit/buildkitd.sock
        test ! -e /run/containerd/containerd.sock
        test ! -e /run/secrets
        test -z "$(find . -mindepth 1 -maxdepth 1 -print -quit)"
        test -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${BUILDKIT_HOST:-}${CONTAINER_HOST:-}"
    '''
}

private void cleanWorkspace(Map audit) {
    deleteDir()
    if (fileExists('.')) { error('Source workspace retained') }
    audit.clean << env.NODE_NAME
}

private void useWorker(Map audit, String label, Closure body) {
    node(label) {
        if (env.NODE_NAME != label) { error('Wrong source node') }
        if (label == 'shiba-app-source-offline') {
            String fixed = '/home/jenkins/agent/workspace/isolated-compile'
            ws(fixed) {
                if (env.WORKSPACE != fixed) { error('Compilation workspace occupied') }
                claim(label)
                try { body() } finally { cleanWorkspace(audit) }
            }
        } else {
            claim(label)
            try { body() } finally { cleanWorkspace(audit) }
        }
    }
}

private void loadScripts(List files) {
    for (name in files) {
        writeFile file:".pipeline/scripts/${name}", text:libraryResource("scripts/${name}")
    }
}

private String sha(String path) {
    String pin = sh(script:"sha256sum -- '${path}'", returnStdout:true).take(64)
    if (!(pin ==~ /[a-f0-9]{64}/)) { error('Invalid file digest') }
    return pin
}

private void save(Map audit, String path) {
    String digest = sha(path)
    archiveArtifacts artifacts:path, allowEmptyArchive:false, followSymlinks:false
    audit.artifacts[path] = digest
}

private void checkoutSource(Map audit) {
    claim('shiba-app-source-scm')
    audit.scmOwned = true
    long started = System.currentTimeMillis()
    def checked = checkout(changelog:true, poll:false, scm:[
        $class:'GitSCM', branches:[[name:'refs/remotes/origin/develop']],
        userRemoteConfigs:[[url:'http://source-read:8081/ShibaDev2026/shiba-go-ditch-api-project.git',
            refspec:'+refs/heads/develop:refs/remotes/origin/develop']],
        extensions:[[$class:'CloneOption', shallow:false, noTags:true, honorRefspec:true]]
    ])
    echo "[ci-timing] git_primary_checkout_ms=${System.currentTimeMillis() - started}"
    if (checked.GIT_COMMIT != audit.commit) { error('Develop snapshot differs from SCM revision') }
    env.GIT_COMMIT = audit.commit
    env.GIT_BRANCH = 'develop'
    sh '''
        set -eu
        test "$(git rev-parse HEAD)" = "$GIT_COMMIT"
        test "$(git rev-parse refs/remotes/origin/develop)" = "$GIT_COMMIT"
        test "$(git rev-parse --is-shallow-repository)" = false
        test -z "$(git status --porcelain)"
        for path in .pipeline source.pack .nexus-deps gitleaks-report.json; do
            test ! -e "$path" && test ! -L "$path" || exit 1
        done
        for path in VERSION go.mod go.sum scripts/ci/nexus-deps.py scripts/lib/ci-go-toolchain.py scripts/ci/semgrep-requirements.txt; do
            case "$(git ls-tree HEAD -- "$path")" in
                '100644 blob '*|'100755 blob '*) ;;
                *) exit 1 ;;
            esac
        done
    '''
    audit.tree = sh(script:'git rev-parse HEAD^{tree}', returnStdout:true).trim()
    if (!(audit.tree ==~ /[a-f0-9]{40}/)) { error('Invalid source tree') }
}

private void integrate(Map audit) {
    stage('Secret Scan') {
        try {
            sh 'SECRET_SCAN_EXIT_CODE=1 bash .pipeline/scripts/common/secret-scan.sh'
        } finally {
            if (fileExists('gitleaks-report.json')) { save(audit, 'gitleaks-report.json') }
        }
        if (!audit.artifacts['gitleaks-report.json']) { error('Missing history scan') }
        sh '''#!/bin/bash
            set -euo pipefail
            git diff --quiet HEAD --
            { git rev-parse HEAD; git rev-list --objects --no-object-names "HEAD^{tree}"; } |
                git pack-objects --stdout --quiet > .pipeline/source.pack
        '''
        audit.pack = sha('.pipeline/source.pack')
        stash name:'restricted-source', includes:'.pipeline/source.pack'
        stash name:'restricted-locks', includes:'go.mod,go.sum,scripts/ci/nexus-deps.py,scripts/lib/ci-go-toolchain.py,scripts/ci/semgrep-requirements.txt'
        cleanWorkspace(audit)
        audit.scmOwned = false
    }
    stage('Nexus dependencies') {
        timeout(time:15, unit:'MINUTES') {
            useWorker(audit, 'shiba-nexus-download') {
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
                save(audit, '.nexus-deps/receipt.json')
                stash name:'restricted-packages', includes:'.nexus-deps/bundle.tar,.nexus-deps/receipt.json'
            }
        }
    }
    withEnv(["GIT_COMMIT=${audit.commit}", 'GIT_BRANCH=develop', "SOURCE_PACK_SHA256=${audit.pack}",
             "SOURCE_TREE=${audit.tree}", "DEPENDENCY_RECEIPT_SHA256=${audit.artifacts['.nexus-deps/receipt.json']}"]) {
        stage('Semgrep SAST') {
            timeout(time:10, unit:'MINUTES') {
                useWorker(audit, 'shiba-app-sast-offline') {
                    restore()
                    sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-app-develop.py semgrep'
                    for (name in ['receipt.json','semgrep.json','semgrep.sarif']) {
                        save(audit, "reports/semgrep/${name}")
                    }
                }
            }
        }
        useWorker(audit, 'shiba-app-source-offline') {
            restore()
            loadScripts(['common/error-handler.sh','common/branch-policy.sh','common/version.sh','common/git-tag.sh',
                         'common/nexus-upload.sh','go/go-env.sh','go/go-build.sh','go/go-test.sh','go/go-archive.sh'])
            String binary = ''
            stage('Build') {
                sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-app-develop.py build'
                binary = sha('.gobuild/app')
            }
            String report = 'reports/junit/go-tests.xml'
            withEnv(["SOURCE_BINARY_SHA256=${binary}"]) {
                stage('Test') {
                    try {
                        sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-app-develop.py test'
                    } finally {
                        if (fileExists(report)) {
                            save(audit, report)
                            junit allowEmptyResults:false, testResults:report
                        }
                    }
                    if (!audit.artifacts[report]) { error('Missing unit test report') }
                }
                stage('Package / Publish / Tag') {
                    withEnv(["SOURCE_JUNIT_SHA256=${audit.artifacts[report]}"]) {
                        sh '/usr/bin/python3 -I -B .pipeline/scripts/common/restricted-app-develop.py archive'
                    }
                    save(audit, 'reports/source-worker.json')
                }
            }
        }
    }
}

private void restore() {
    unstash 'restricted-source'
    unstash 'restricted-packages'
    loadScripts(['common/restricted-develop.py','common/restricted-app-develop.py'])
}

@NonCPS
private void verifyArchives(def build, Map expected) {
    def root = build.artifactManager.root()
    List names = ['gitleaks-report.json', '.nexus-deps/receipt.json', 'reports/semgrep/receipt.json',
                  'reports/semgrep/semgrep.json','reports/semgrep/semgrep.sarif',
                  'reports/junit/go-tests.xml','reports/source-worker.json']
    for (String name in names) {
        def file = root.child(name)
        if (!file.isFile() || file.length() <= 0 || file.length() > 64*1024*1024) {
            throw new IllegalStateException('Missing or invalid source archive: ' + name)
        }
        def hash = MessageDigest.getInstance('SHA-256')
        file.open().withCloseable { stream ->
            byte[] buffer = new byte[65536]
            int count
            while ((count = stream.read(buffer)) != -1) { hash.update(buffer, 0, count) }
        }
        if (hash.digest().encodeHex().toString() != expected[name]) {
            throw new IllegalStateException('Archive digest mismatch: ' + name)
        }
    }
}
