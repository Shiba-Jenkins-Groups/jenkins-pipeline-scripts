// Standalone manual job. Render only from the reviewed issuer Library revision.
def appSource = 'a9bb60c67235af957185d88be2a91bb62a50d9ac'
def implementationLibrary = '0e016fd206e3c3cbdfb0d900674a2e2574d19639'
def issuerLibrary = '__ISSUER_LIBRARY__'
def reviewSHA = '__REVIEW_SHA256__'
def priorOwnerKeySHA = '__PRIOR_OWNER_KEY_SHA256__'
def newOwnerKeySHA = '__OWNER_KEY_SHA256__'
def incumbentHelperSHA = '3f8fe5ea957b43611455cfdac12206cff2e8033a3e8e4c81595920c1855133ea'
def job = 'shiba-release-automation/shiba-host-approval-sign-only/delivery'
def nexus = 'http://shiba-docker-nexus-dev:8081'
def workerTable = __REVIEWED_WORKERS__
def causes = currentBuild.getBuildCauses()

if (env.JOB_NAME != job || causes.size() != 1 || causes[0]._class != 'hudson.model.Cause$UserIdCause' ||
    causes[0].userId != 'claude-code-use' || !(env.BUILD_NUMBER ==~ /[1-9][0-9]*/) ||
    !(issuerLibrary ==~ /[0-9a-f]{40}/) || [reviewSHA, priorOwnerKeySHA, newOwnerKeySHA].any { !(it ==~ /[0-9a-f]{64}/) } ||
    params.EXPECTED_APP_COMMIT != appSource || params.EXPECTED_LIBRARY_COMMIT != implementationLibrary ||
    params.EXPECTED_REVIEW_SHA256 != reviewSHA) {
    error('The exact approved manual sign-only job, input review and product revisions are required')
}

properties([disableConcurrentBuilds(), buildDiscarder(logRotator(numToKeepStr: '8')),
            parameters([string(name: 'EXPECTED_APP_COMMIT', defaultValue: ''),
                        string(name: 'EXPECTED_LIBRARY_COMMIT', defaultValue: ''),
                        string(name: 'EXPECTED_REVIEW_SHA256', defaultValue: '')])])

def writeControl = { List names ->
    sh 'mkdir -m 700 -p control'
    names.each { name ->
        def worker = workerTable[name]
        if (!worker || !(worker.sha256 ==~ /[0-9a-f]{64}/)) { error('Missing pinned sign-only control file') }
        writeFile(file: "control/${name}", text: worker.base64, encoding: 'Base64')
        withEnv(["DELIVERY_HELPER=${name}", "DELIVERY_HELPER_SHA256=${worker.sha256}"]) {
            sh '''#!/usr/bin/env bash
set -euo pipefail
printf '%s  %s\n' "$DELIVERY_HELPER_SHA256" "control/$DELIVERY_HELPER" | sha256sum -c
'''
        }
    }
}

def requireNoDocker = {
    sh '''#!/usr/bin/env bash
set -euo pipefail
[[ "$(id -u)" != 0 && ! -S /var/run/docker.sock && ! -S /run/docker.sock && -z "${DOCKER_HOST:-}" ]]
[[ ! -e /var/jenkins_home && ! -e /Users/surpend/Developer ]]
'''
}

def pins = ["DELIVERY_APP_SOURCE=${appSource}", "DELIVERY_IMPLEMENTATION_LIBRARY=${implementationLibrary}",
            "DELIVERY_ISSUER_LIBRARY=${issuerLibrary}", "DELIVERY_REVIEW_SHA256=${reviewSHA}",
            "DELIVERY_PRIOR_OWNER_KEY_SHA256=${priorOwnerKeySHA}", "DELIVERY_OWNER_KEY_SHA256=${newOwnerKeySHA}",
            "DELIVERY_INCUMBENT_HELPER_SHA256=${incumbentHelperSHA}", "DELIVERY_NEXUS=${nexus}"]
def sourceNode, imageNode

timeout(time: 90, unit: 'MINUTES') {
    withEnv(pins) {
        node('ci-untrusted') {
            sourceNode = env.NODE_NAME
            dir("host-approval-src-${env.BUILD_NUMBER}") {
                try {
                    deleteDir()
                    stage('Fetch pinned sign-only inputs') {
                        requireNoDocker()
                        writeControl(['release-host-approval-staging.py', 'release-host-approval-build.sh'])
                        withCredentials([usernamePassword(credentialsId: 'shiba-host-approval-input-reader',
                                usernameVariable: 'DELIVERY_NEXUS_USER', passwordVariable: 'DELIVERY_NEXUS_PASSWORD')]) {
                            sh '''#!/usr/bin/env bash
set -euo pipefail
set +x
umask 077
python3 -I -B control/release-host-approval-staging.py fetch --origin "$DELIVERY_NEXUS" --directory inputs \
    --review-sha256 "$DELIVERY_REVIEW_SHA256" --prior-owner-key-sha256 "$DELIVERY_PRIOR_OWNER_KEY_SHA256" \
    --incumbent-helper-sha256 "$DELIVERY_INCUMBENT_HELPER_SHA256"
'''
                        }
                        stash(name: 'pinned-sign-inputs', includes: 'inputs/*', useDefaultExcludes: true)
                    }
                    stage('Build and verify App, native Owner and Library') {
                        sh 'bash control/release-host-approval-build.sh'
                        stash(name: 'verified-source-candidate',
                              includes: 'outgoing/context/**/*,outgoing/owner-bundle.tgz,outgoing/library-source.git.tar.gz,reports/*',
                              useDefaultExcludes: true)
                    }
                } catch (failure) {
                    archiveArtifacts(artifacts: 'reports/gitleaks-*.json,reports/govulncheck.jsonl,reports/go-version.txt',
                                     allowEmptyArchive: true, onlyIfSuccessful: false)
                    throw failure
                } finally {
                    deleteDir()
                }
            }
        }

        node('ci-image-builder') {
            imageNode = env.NODE_NAME
            if (imageNode == sourceNode) { error('Candidate source and isolated image workspaces must use distinct agents') }
            dir("host-approval-image-${env.BUILD_NUMBER}") {
                try {
                    deleteDir()
                    stage('Verify staged local OCI App candidate') {
                        unstash('verified-source-candidate')
                        writeControl(['release-host-approval-image.py', 'release-evidence.py', 'release-gate.py',
                                      'xml_limits.py', 'runtime-image-verify.py'])
                        sh '''#!/usr/bin/env bash
set -euo pipefail
umask 077
app_sha="$(sha256sum outgoing/context/.gobuild/app | awk '{print $1}')"
builder="shiba-host-approval-${BUILD_NUMBER}-${DELIVERY_ISSUER_LIBRARY:0:12}"
if docker buildx inspect "$builder" >/dev/null 2>&1; then
    echo 'Unexpected existing sign-only image builder' >&2
    exit 1
fi
docker buildx create --name "$builder" --driver docker-container \
    --driver-opt image=moby/buildkit@sha256:28a898719c18a33f4e8000685287fa36fd0dd9560c6440227d3a732d79bb41d8 >/dev/null
trap 'docker buildx rm "$builder" >/dev/null || exit 1' EXIT
image="shiba-host-approval-stage:${BUILD_NUMBER}-${DELIVERY_ISSUER_LIBRARY:0:12}"
docker buildx build --builder "$builder" --platform linux/arm64 --network none --provenance=false --sbom=false \
    --build-arg APP_NAME=shiba-go-ditch-api-project --build-arg APP_VERSION=1.1.58 --build-arg BRANCH=prod \
    --build-arg "BUILD_NUMBER=$BUILD_NUMBER" --build-arg "GIT_TAG_NAME=sign-only-$BUILD_NUMBER-$DELIVERY_ISSUER_LIBRARY" \
    --build-arg "GIT_COMMIT=$DELIVERY_APP_SOURCE" --build-arg "ARTIFACT_SHA256=$app_sha" --build-arg ARTIFACT_FILE=.gobuild/app \
    --tag "$image" --output "type=oci,dest=$PWD/outgoing/app-image.tar,oci-mediatypes=true,name=$image" \
    --file outgoing/context/Dockerfile-go outgoing/context
python3 -I -B control/release-host-approval-image.py
tar -czf outgoing/source-scans.tar.gz -C reports govulncheck.jsonl package-graphs.json go-version.txt gitleaks-app.json gitleaks-library.json
app_archive_sha="$(sha256sum outgoing/app-image.tar | awk '{print $1}')"
owner_archive_sha="$(sha256sum outgoing/owner-bundle.tgz | awk '{print $1}')"
printf '{"schema_version":1,"app_source":"%s","implementation_library":"%s","app_archive_sha256":"%s","owner_archive_sha256":"%s","checks":{"app_tests":"passed","owner_tests":"passed","library_tests":"passed","isolated_app_startup":"passed"}}\n' \
    "$DELIVERY_APP_SOURCE" "$DELIVERY_IMPLEMENTATION_LIBRARY" "$app_archive_sha" "$owner_archive_sha" > outgoing/verification.json
'''
                        stash(name: 'verified-nexus-delivery',
                              includes: 'outgoing/app-image.tar,outgoing/owner-bundle.tgz,outgoing/library-source.git.tar.gz,outgoing/verification.json,outgoing/source-scans.tar.gz,outgoing/trivy-image.json,outgoing/isolated-startup.json',
                              useDefaultExcludes: true)
                    }
                } catch (failure) {
                    archiveArtifacts(artifacts: 'outgoing/trivy-image.json,outgoing/isolated-startup.json,reports/package-graphs.json,reports/govulncheck.jsonl',
                                     allowEmptyArchive: true, onlyIfSuccessful: false)
                    throw failure
                } finally {
                    deleteDir()
                }
            }
        }

        node('shiba-host-approval-signer') {
            if (env.NODE_NAME == sourceNode || env.NODE_NAME == imageNode) { error('Signing must use the dedicated isolated agent') }
            dir("host-approval-signer-${env.BUILD_NUMBER}") {
                try {
                    deleteDir()
                    stage('Seal sign-only delivery and exact predecessor proofs') {
                        requireNoDocker()
                        unstash('pinned-sign-inputs')
                        unstash('verified-nexus-delivery')
                        writeControl(['release-host-approval-delivery.py', 'release-host-approval-staging.py',
                                      'release-promotion.py', 'release-gate.py', 'xml_limits.py'])
                        withCredentials([file(credentialsId: 'shiba-auto-release-receipt-key', variable: 'DELIVERY_APP_KEY_FILE'),
                                string(credentialsId: 'shiba-host-approval-delivery-ed25519', variable: 'HOST_APPROVAL_SIGNING_KEY')]) {
                            sh '''#!/usr/bin/env bash
set -euo pipefail
set +x
umask 077
python3 -I -B control/release-host-approval-delivery.py seal --review inputs/review.json --review-sha256 "$DELIVERY_REVIEW_SHA256" \
  --app-source-archive inputs/app-source.git.tar.gz --library-archive outgoing/library-source.git.tar.gz --verification outgoing/verification.json \
  --app-archive outgoing/app-image.tar --owner-archive outgoing/owner-bundle.tgz --prior-app-receipt inputs/prior-app-receipt.json \
  --prior-owner-delivery inputs/prior-owner-delivery.json --prior-owner-manifest inputs/prior-owner-manifest.json \
  --prior-installed-baseline inputs/current-rollback-baseline.json \
  --prior-owner-public inputs/prior-owner-public.key --owner-public-key-sha256 "$DELIVERY_OWNER_KEY_SHA256" \
  --local-acceptance inputs/local-acceptance.json --app-key-file "$DELIVERY_APP_KEY_FILE" --issuer-library "$DELIVERY_ISSUER_LIBRARY" --output signed
'''
                        }
                    }
                    stage('Publish staged artifacts and verify Nexus readback') {
                        sh 'cp inputs/review.json outgoing/ && cp signed/* outgoing/'
                        withCredentials([usernamePassword(credentialsId: 'shiba-host-approval-delivery-writer',
                                usernameVariable: 'DELIVERY_NEXUS_USER', passwordVariable: 'DELIVERY_NEXUS_PASSWORD')]) {
                            sh '''#!/usr/bin/env bash
set -euo pipefail
set +x
umask 077
python3 -I -B control/release-host-approval-staging.py publish --origin "$DELIVERY_NEXUS" --directory outgoing \
    --issuer-library "$DELIVERY_ISSUER_LIBRARY" --output delivery-index.json
'''
                        }
                        archiveArtifacts(artifacts: 'signed/*.json,signed/owner-signing-public.der,delivery-index.json,outgoing/verification.json,outgoing/isolated-startup.json',
                                         allowEmptyArchive: false, onlyIfSuccessful: true)
                    }
                    currentBuild.description = "Sign-only candidate ${appSource.take(8)} / ${implementationLibrary.take(8)}"
                } catch (failure) {
                    archiveArtifacts(artifacts: 'signed/*.json,signed/owner-signing-public.der,delivery-index.json',
                                     allowEmptyArchive: true, onlyIfSuccessful: false)
                    throw failure
                } finally {
                    deleteDir()
                }
            }
        }
    }
}
