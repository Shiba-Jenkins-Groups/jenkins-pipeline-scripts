import com.cloudbees.groovy.cps.NonCPS
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic

@NonCPS
def parseReleaseJson(String raw) {
    new JsonSlurperClassic().parseText(raw)
}

// Called only from the centrally managed product coordinator job, never from a
// branch Jenkinsfile. Installing/enabling the job is a separate release gate.
// JCasC defines the coordinator's manual parameters and concurrency policy.
def call(Map config = [:]) {
    def product = 'shiba-go-ditch-api-project'
    def releaseFolder = 'shiba-release-automation'
    if (config.enabled != true) { error('App release is not enabled') }
    ['jenkinsApiUrl', 'jenkinsReadCredentials', 'harborCredentials', 'harborApiUrl',
     'scmCredentials', 'mergeCredentials', 'approvalKeyCredentials', 'receiptKeyCredentials',
     'stateDirectory', 'builderLabel', 'deploymentJob', 'deploymentNodeLabel', 'libraryRevision',
     'finalizationStateDirectory', 'finalizationWriterCredentials', 'nexusCredentials', 'nexusBaseUrl'].each { key ->
        if (!config[key]?.toString()?.trim()) { error("Missing trusted release configuration: ${key}") }
    }
    if (!(config.approvers instanceof List) || !config.approvers) { error('Explicit approvers are required') }
    if (!(config.libraryRevision ==~ /[0-9a-f]{40}/)) { error('Pin the trusted library revision') }
    if (config.deploymentJob != "${releaseFolder}/${product}-prod-deploy") { error('Unexpected deployment job') }
    if (env.JOB_NAME != "${releaseFolder}/${product}-auto-release") { error('Coordinator job identity mismatch') }
    def allCauses = currentBuild.getBuildCauses()
    def authorizedUser = allCauses.size() == 1 &&
        allCauses[0]._class == 'hudson.model.Cause$UserIdCause' &&
        config.approvers.contains(allCauses[0].userId) ? allCauses[0].userId.toString() : ''
    def releaseBuild = params.RELEASE_DEVELOP_BUILD?.toString() ?: ''
    def releaseCommit = params.RELEASE_DEVELOP_COMMIT?.toString() ?: ''
    def normalRelease = releaseBuild || releaseCommit
    def releaseMode = params.PROD_RELEASE_MODE?.toString() ?: ''
    def preparedCoordinator = params.PREPARED_COORDINATOR_BUILD?.toString() ?: ''
    // This one-release route is not an alias for prepared releases or incident work.
    def offlineOwner = releaseCommit == 'fe66855f494d6c9ed33ef61de96b20fd2a124ab6'
    if (offlineOwner && (releaseMode || preparedCoordinator || releaseBuild != '460' || env.BUILD_NUMBER != '316')) {
        error('Shiba 1.1.64 requires the reviewed normal source and original coordinator')
    }
    def prepareOnly = releaseMode == 'prepare'
    def resumePrepared = releaseMode == 'resume'
    def priorPreparation = config.priorPreparation
    def usesPriorPreparation = resumePrepared && priorPreparation?.coordinatorBuild == preparedCoordinator
    if (!(releaseMode in ['', 'prepare', 'resume']) ||
        (releaseMode && (!normalRelease || config.preparedReleaseEnabled != true)) ||
        (resumePrepared && !(preparedCoordinator ==~ /[1-9][0-9]{0,8}/)) ||
        (!resumePrepared && preparedCoordinator)) {
        error('Prepared release requires an enabled, explicit prepare or exact resume request')
    }
    def requestedBuild = params.SOURCE_BUILD?.toString()?.trim() ?: ''
    def requestedCommit = params.EXPECTED_COMMIT?.toString()?.trim() ?: ''
    def recoverCoordinator = params.RECOVER_COORDINATOR_BUILD?.toString()?.trim() ?: ''
    def recoverOwner = params.RECOVER_OWNER_BUILD?.toString()?.trim() ?: ''
    def deploymentRecovery = recoverCoordinator || recoverOwner
    if (params.REVALIDATE_FINALIZED_IMAGE?.toString()?.trim()) {
        error('Same-image revalidation is outside this reviewed binding maintenance scope')
    }
    def recoveryApprover = ''
    Integer sourceBuild
    def rebuildCommit = params.REBUILD_PROD_COMMIT?.toString()?.trim() ?: ''
    def publishedBuild = params.PUBLISHED_COORDINATOR_BUILD?.toString()?.trim() ?: ''
    def rebuilding = rebuildCommit || publishedBuild
    def rebuildAuthor = ''
    def repairCoordinator = params.APP_BINDING_REPAIR_COORDINATOR_BUILD?.toString()?.trim() ?: ''
    def repairOwner = params.APP_BINDING_REPAIR_OWNER_BUILD?.toString()?.trim() ?: ''
    def repairPins = params.APP_BINDING_REPAIR_PINS?.toString()?.trim() ?: ''
    def bindingRepair = repairCoordinator || repairOwner || repairPins
    def observe105 = params.APP_BINDING_105_OBSERVE?.toString()?.trim() ?: ''
    def review105 = params.APP_BINDING_105_REVIEW?.toString()?.trim() ?: ''
    def committed105 = observe105 || review105
    def committed105Author = ''
    def repairAuthor = ''
    if (normalRelease) {
        if (committed105 || bindingRepair || rebuilding || requestedBuild || requestedCommit || deploymentRecovery) {
            error('Normal release and incident recovery parameters cannot be combined')
        }
        if (!authorizedUser || !(releaseBuild ==~ /[1-9][0-9]{0,8}/) || !(releaseCommit ==~ /[0-9a-f]{40}/)) {
            error('Normal release requires one authorized user, exact develop build and full commit')
        }
        sourceBuild = releaseBuild as Integer
        if (usesPriorPreparation &&
            (priorPreparation.developBuild != releaseBuild || priorPreparation.sourceCommit != releaseCommit ||
             !(priorPreparation.libraryRevision ==~ /[0-9a-f]{40}/))) {
            error('Prior prepared release differs from its trusted source')
        }
    } else if (committed105) {
        if (config.binding105Enabled != true || !(config.binding105DriverSha256 ==~ /[0-9a-f]{64}/) ||
            !(config.binding105Approver instanceof String) || !config.binding105Approver.trim() ||
            config.binding105Approver != config.binding105Approver.trim() || !config.approvers.contains(config.binding105Approver) ||
            (observe105 && (observe105 != '105' || review105)) || review105.size() > 65536 ||
            bindingRepair || rebuilding || requestedBuild || requestedCommit || deploymentRecovery ||
            allCauses.size() != 1 || allCauses[0]._class != 'hudson.model.Cause$UserIdCause' ||
            allCauses[0].userId != config.binding105Approver) {
            error('#105 requires its fixed admission, one authorized user and one exact observation or review input')
        }
        committed105Author = allCauses[0].userId.toString()
    } else if (bindingRepair) {
        if (!(repairCoordinator ==~ /[1-9][0-9]{0,8}/) || !(repairOwner ==~ /[1-9][0-9]{0,8}/) ||
            !repairPins || repairPins.size() > 4096 || rebuilding || requestedBuild || requestedCommit ||
            deploymentRecovery || allCauses.size() != 1 ||
            allCauses[0]._class != 'hudson.model.Cause$UserIdCause' || !config.approvers.contains(allCauses[0].userId)) {
            error('App binding repair requires one authorized user, exact successful builds and binding hashes')
        }
        repairAuthor = allCauses[0].userId.toString()
    } else if (rebuilding) {
        if (!(rebuildCommit ==~ /[0-9a-f]{40}/) || !(publishedBuild ==~ /[1-9][0-9]{0,8}/) ||
            requestedBuild || requestedCommit || deploymentRecovery || allCauses.size() != 1 ||
            allCauses[0]._class != 'hudson.model.Cause$UserIdCause' || !config.approvers.contains(allCauses[0].userId) ||
            !(config.rebuildDockerEngineId ==~ /[0-9a-f-]{36}/)) {
            error('Published PROD rebuild requires one authorized user, exact publication and fixed restored Docker engine')
        }
        rebuildAuthor = allCauses[0].userId.toString()
    } else if (requestedBuild || requestedCommit || deploymentRecovery) {
        if (!authorizedUser || !(requestedBuild ==~ /[1-9][0-9]{0,8}/) || !(requestedCommit ==~ /[0-9a-f]{40}/)) {
            error('Recovery requires one authorized user, exact develop build and full commit')
        }
        if (deploymentRecovery) {
            if (!(recoverCoordinator ==~ /[1-9][0-9]{0,8}/) || !(recoverOwner ==~ /[1-9][0-9]{0,8}/)) {
                error('Deployment recovery requires a unique authorized user and four exact recovery fields')
            }
            recoveryApprover = authorizedUser
        }
        sourceBuild = requestedBuild as Integer
        def upstreamRun = waitForBuild(runId: "${product}/develop#${sourceBuild}", propagate: false)
        if (upstreamRun.result != 'SUCCESS') { error('Develop build must complete with SUCCESS before promotion') }
    } else {
        error('Select a completed develop build and its full commit to authorize a normal release')
    }

    def isolated = config.builderLabel == 'shiba-app-release-coordinator'
    boolean incident309 = !normalRelease && !deploymentRecovery && requestedCommit == 'b3786a47f6157ce0f6f8a734e89e20ba18e9bbc5'
    if ((incident309 || env.BUILD_NUMBER == '310') && !(incident309 && isolated && env.BUILD_NUMBER == '310' &&
        requestedBuild in ['456', '457'] && authorizedUser == 'claude-code-use')) {
        error('Only the reviewed #309 continuation may reuse #271')
    }
    if ((env.BUILD_NUMBER == '311' || recoverCoordinator == '310' || recoverOwner == '135') &&
        !(isolated && env.BUILD_NUMBER == '311' && deploymentRecovery && recoverCoordinator == '310' &&
          recoverOwner == '135' && authorizedUser == 'claude-code-use' && requestedBuild == '456' &&
          requestedCommit == 'b3786a47f6157ce0f6f8a734e89e20ba18e9bbc5')) {
        error('The pre-claim continuation requires the exact original release and owner')
    }
    if ((env.BUILD_NUMBER == '312' || recoverCoordinator == '311' || recoverOwner == '136') &&
        !(isolated && env.BUILD_NUMBER == '312' && deploymentRecovery && recoverCoordinator == '311' &&
          recoverOwner == '136' && authorizedUser == 'claude-code-use' && requestedBuild == '456' &&
          requestedCommit == 'b3786a47f6157ce0f6f8a734e89e20ba18e9bbc5')) {
        error('Only #311 and its failed #136 claim are eligible for #312')
    }
    if (isolated && config.harborApiUrl != 'http://host.docker.internal:9290') {
        error('Unexpected isolated Harbor endpoint')
    }
    node(config.builderLabel.toString()) {
      if (isolated != (env.NODE_NAME == 'shiba-app-release-coordinator')) {
          error('Wrong coordinator worker')
      }
      withEnv(isolated ? ['SHIBA_APP_TRANSPORT=registry-v1'] : []) {
        dir("auto-release-${env.BUILD_NUMBER}") {
          try {
            def root = pwd()
            def control = "${root}/control"
            // Pull is isolated from scan/write credentials and all signing operations.
            def fetchCandidate = { String identity ->
                if (isolated) {
                    withCredentials([usernamePassword(credentialsId: 'shiba-app-release-harbor-pull',
                          usernameVariable: 'REGISTRY_USER', passwordVariable: 'REGISTRY_PASSWORD')]) {
                        withEnv(["ISOLATED_IDENTITY=${identity}"]) {
                            sh 'python3 -IB control/release-isolated.py --identity "$ISOLATED_IDENTITY"'
                        }
                    }
                }
            }
            loadTrustedControls(config, product, isolated, bindingRepair, committed105, prepareOnly, resumePrepared)

            if (committed105) {
                writeFile file: 'binding-105-review.json', text: observe105 ? JsonOutput.toJson([intent: 'observe']) : review105
                withEnv(["COMMIT_AUTHOR=${committed105Author}", "COMMIT_LIBRARY=${config.libraryRevision}",
                         "COMMIT_DRIVER_SHA=${config.binding105DriverSha256}", "RELEASE_JENKINS_URL=${config.jenkinsApiUrl}",
                         'PYTHONDONTWRITEBYTECODE=1']) {
                    stage('Authorize Exact #105 Owner Handoff') {
                        withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                                usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN'),
                                file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                            sh '''python3 control/release-app-binding-committed-job.py collect --policy control/policy.json \
    --key-file "$RECEIPT_KEY_FILE" --jenkins-url "$RELEASE_JENKINS_URL" \
    --library-revision "$COMMIT_LIBRARY" --driver-sha256 "$COMMIT_DRIVER_SHA" \
    --job "$JOB_NAME" --current-build "$BUILD_NUMBER" --author "$COMMIT_AUTHOR" \
    --review binding-105-review.json --output deployment-request.json --history-output binding-105-history.json'''
                        }
                        archiveArtifacts artifacts: 'binding-105-review.json,binding-105-history.json,deployment-request.json', allowEmptyArchive: false
                    }
                    stage('Exact #105 Managed Owner Handoff') {
                        def continued = build(job: config.deploymentJob, wait: true, propagate: false, parameters: [
                            text(name: 'SIGNED_RELEASE_REQUEST', value: readFile('deployment-request.json')),
                            text(name: 'APP_BINDING_105_HISTORY', value: readFile('binding-105-history.json'))
                        ])
                        if (continued.result != 'SUCCESS') {
                            error("#105 owner build #${continued.number} failed; preserve its receipt and pending evidence")
                        }
                        withEnv(["COMMIT_OWNER_BUILD=${continued.number}"]) {
                            withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                                    usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN'),
                                    file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                                sh '''python3 control/release-app-binding-committed-job.py verify-owner --policy control/policy.json \
    --key-file "$RECEIPT_KEY_FILE" --jenkins-url "$RELEASE_JENKINS_URL" \
    --library-revision "$COMMIT_LIBRARY" --driver-sha256 "$COMMIT_DRIVER_SHA" \
    --coordinator-build "$BUILD_NUMBER" --owner-build "$COMMIT_OWNER_BUILD" \
    --request deployment-request.json --output binding-105-owner-receipt.json'''
                            }
                        }
                        archiveArtifacts artifacts: 'binding-105-owner-receipt.json', allowEmptyArchive: false
                        currentBuild.description = "#105 App binding ${observe105 ? 'observation' : 'finalization'}; owner #${continued.number}"
                    }
                }
                return
            }

            if (bindingRepair) {
                writeFile file: 'binding-repair-pins.json', text: repairPins
                stage('Authorize Existing App Binding Repair') {
                    withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                            usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN'),
                            file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                        withEnv(["REPAIR_COORDINATOR=${repairCoordinator}", "REPAIR_OWNER=${repairOwner}",
                                 "REPAIR_CURRENT_BUILD=${env.BUILD_NUMBER}", "REPAIR_AUTHOR=${repairAuthor}",
                                 "RELEASE_JENKINS_URL=${config.jenkinsApiUrl}", 'PYTHONDONTWRITEBYTECODE=1']) {
                            sh '''python3 control/release-binding-repair.py collect --policy control/policy.json \
    --key-file "$RECEIPT_KEY_FILE" --jenkins-url "$RELEASE_JENKINS_URL" \
    --coordinator-build "$REPAIR_COORDINATOR" --owner-build "$REPAIR_OWNER" \
    --current-build "$REPAIR_CURRENT_BUILD" --author "$REPAIR_AUTHOR" \
    --pins binding-repair-pins.json --output deployment-request.json'''
                        }
                    }
                }
                archiveArtifacts artifacts: 'binding-repair-pins.json,deployment-request.json', allowEmptyArchive: false
                stage('Repair Existing Native App Binding') {
                    def repaired = build(job: config.deploymentJob, wait: true, propagate: false,
                        parameters: [text(name: 'SIGNED_RELEASE_REQUEST', value: readFile('deployment-request.json'))])
                    if (repaired.result != 'SUCCESS') { error('App binding repair failed; preserve its receipt and pending state') }
                    currentBuild.description = "App binding maintenance: owner #${repairOwner}; repair #${repaired.number}"
                }
                return
            }

            if (deploymentRecovery && (recoverOwner in ['135','136'])) {
                revalidatePublished271(config, control.toString(), fetchCandidate, recoverOwner == '136')
                return
            }
            if (deploymentRecovery) {
                // A finalized artifact is never rebuilt, re-promoted or re-tagged.
                // Original gates and their original expiration remain in force.
                withEnv(["RECOVERY_COORDINATOR=${recoverCoordinator}", "RECOVERY_OWNER=${recoverOwner}",
                         "RECOVERY_SOURCE_BUILD=${sourceBuild}", "RECOVERY_SOURCE_COMMIT=${requestedCommit}",
                         "RECOVERY_APPROVER=${recoveryApprover}", "RELEASE_JENKINS_URL=${config.jenkinsApiUrl}",
                         "NEXUS_BASE_URL=${config.nexusBaseUrl}", "GIT_ASKPASS=${control}/release-askpass.sh",
                         'GIT_TERMINAL_PROMPT=0', 'PYTHONDONTWRITEBYTECODE=1']) {
                    stage('Revalidate Original Finalized Release') {
                        withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                            usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN'),
                            file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                            sh '''python3 control/release-recovery.py collect --root recovery --policy control/policy.json \
                                --receipt-key-file "$RECEIPT_KEY_FILE" --jenkins-url "$RELEASE_JENKINS_URL" \
                                --coordinator-build "$RECOVERY_COORDINATOR" --owner-build "$RECOVERY_OWNER" \
                                --source-build "$RECOVERY_SOURCE_BUILD" --expected-commit "$RECOVERY_SOURCE_COMMIT"'''
                        }
                    }
                    def recovered = parseReleaseJson(readFile('recovery/recovery-identity.json'))
                    stage('Verify Existing Published Artifact') {
                        fetchCandidate('recovery/prod/evidence/evidence.json')
                        dir('recovery-source') {
                            checkout([$class: 'GitSCM', branches: [[name: recovered.commit]],
                                userRemoteConfigs: [[url: 'https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git',
                                    credentialsId: config.scmCredentials]]])
                        }
                        withCredentials([file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE'),
                            usernamePassword(credentialsId: config.scmCredentials,
                                usernameVariable: 'RELEASE_GIT_USER', passwordVariable: 'RELEASE_GIT_PASSWORD'),
                            usernamePassword(credentialsId: config.nexusCredentials,
                                usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW')]) {
                            sh '''chmod 700 "$GIT_ASKPASS"
python3 control/release-recovery.py handoff --root recovery --source recovery-source --policy control/policy.json \
    --receipt-key-file "$RECEIPT_KEY_FILE" --approver "$RECOVERY_APPROVER" --output deployment-request.json'''
                        }
                        archiveArtifacts artifacts: 'deployment-request.json,recovery/**/*.json', allowEmptyArchive: false
                    }
                    stage('PROD Runtime Deployment') {
                        def deployed = build(job: config.deploymentJob, wait: true, propagate: false,
                            parameters: [text(name: 'SIGNED_RELEASE_REQUEST', value: readFile('deployment-request.json'))])
                        if (deployed.result != 'SUCCESS') { error('Recovered runtime deployment failed; preserve both receipts') }
                        currentBuild.description = "recovered coordinator #${recoverCoordinator}; prod ${recovered.commit.take(12)}; deploy #${deployed.number}"
                    }
                }
                return
            }

            def verifyPhase = phaseVerifier(config, root, control, prepareOnly, fetchCandidate, incident309)

            if (rebuilding) {
                stage('Load Successful Published PROD Provenance') {
                    withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                        usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN'),
                        file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                        withEnv(["REBUILD_JENKINS_URL=${config.jenkinsApiUrl}", "REBUILD_PUBLISHED=${publishedBuild}",
                                 "REBUILD_COMMIT=${rebuildCommit}"]) {
                            sh 'python3 control/release-rebuild.py collect --root published --jenkins-url "$REBUILD_JENKINS_URL" --coordinator-build "$REBUILD_PUBLISHED" --expected-commit "$REBUILD_COMMIT" --receipt-key-file "$RECEIPT_KEY_FILE"'
                        }
                    }
                    archiveArtifacts artifacts: 'published/published.json', allowEmptyArchive: false
                }
                def rebuilt
                stage('Rebuild Published PROD Through Full CI/CD') {
                    rebuilt = build(job: "${product}/prod", wait: true, propagate: false, quietPeriod: 0)
                    if (!(rebuilt.result in ['SUCCESS', 'UNSTABLE'])) { error('Rebuilt PROD CI/CD failed; no deployment') }
                }
                verifyPhase('prod', rebuilt.number as Integer, rebuildCommit)
                stage('Authorize Published PROD Rebuild Handoff') {
                    withCredentials([usernamePassword(credentialsId: config.scmCredentials,
                        usernameVariable: 'RELEASE_GIT_USER', passwordVariable: 'RELEASE_GIT_PASSWORD'),
                        usernamePassword(credentialsId: config.nexusCredentials,
                        usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW'),
                        file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE'),
                        file(credentialsId: config.approvalKeyCredentials, variable: 'APPROVAL_KEY_FILE')]) {
                        withEnv(["REBUILD_APPROVER=${rebuildAuthor}", "REBUILD_ENGINE=${config.rebuildDockerEngineId}",
                                 "NEXUS_BASE_URL=${config.nexusBaseUrl}", "GIT_ASKPASS=${control}/release-askpass.sh",
                                 'GIT_TERMINAL_PROMPT=0']) {
                            sh '''#!/usr/bin/env bash
set -euo pipefail
chmod 700 "$GIT_ASKPASS"
approval=()
if [[ -f prod/approval.json ]]; then approval=(--approval prod/approval.json); fi
python3 control/release-rebuild.py handoff --root published --source prod/source \
    --evidence prod/evidence/evidence.json --policy control/policy.json \
    --receipt-key-file "$RECEIPT_KEY_FILE" --approval-key-file "$APPROVAL_KEY_FILE" \
    --approver "$REBUILD_APPROVER" --engine-id "$REBUILD_ENGINE" "${approval[@]}" --output deployment-request.json
'''
                        }
                    }
                    archiveArtifacts artifacts: 'deployment-request.json', allowEmptyArchive: false
                }
                stage('PROD Runtime Disaster Restore') {
                    def deployed = build(job: config.deploymentJob, wait: true, propagate: false,
                        parameters: [text(name: 'SIGNED_RELEASE_REQUEST', value: readFile('deployment-request.json'))])
                    if (deployed.result != 'SUCCESS') { error('Published PROD restore failed; preserve the new attempt') }
                    currentBuild.description = "rebuilt prod ${rebuildCommit.take(12)}; CI #${rebuilt.number}; deploy #${deployed.number}"
                }
                return
            }

            verifyPhase('develop', sourceBuild, normalRelease ? releaseCommit : requestedCommit)
            if (normalRelease) {
                writeFile file: 'release-authorization.json', text: JsonOutput.toJson([
                    authorized_by: authorizedUser, source_job: "${product}/develop", source_build: sourceBuild,
                    source_commit: releaseCommit, coordinator_job: env.JOB_NAME, coordinator_build: env.BUILD_NUMBER
                ])
                archiveArtifacts artifacts: 'release-authorization.json', allowEmptyArchive: false
                if (!resumePrepared) {
                    stage('Deduplicate Release Source') {
                        withCredentials([
                            usernamePassword(credentialsId: config.mergeCredentials,
                                usernameVariable: 'RELEASE_GIT_USER', passwordVariable: 'RELEASE_GIT_PASSWORD'),
                            file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                            withEnv(["RELEASE_STATE=${config.stateDirectory}",
                                     "GIT_ASKPASS=${control}/release-askpass.sh", 'GIT_TERMINAL_PROMPT=0']) {
                                sh '''chmod 700 "$GIT_ASKPASS"
    python3 control/release-promotion.py status --source develop/source --state-directory "$RELEASE_STATE" \
        --evidence develop/evidence/evidence.json --policy control/policy.json \
        --receipt-key-file "$RECEIPT_KEY_FILE" --output source-status.json'''
                            }
                        }
                        archiveArtifacts artifacts: 'source-status.json', allowEmptyArchive: false
                    }
                    def sourceStatus = parseReleaseJson(readFile('source-status.json'))
                    if (sourceStatus.decision != 'NEW') {
                        currentBuild.description = "${sourceStatus.decision.toString().toLowerCase()} ${sourceStatus.source_commit.take(12)}"
                        return
                    }
                }
            }
            stage('Prepare Managed Release Prerequisites') {
                if (isolated) {
                    sh 'python3 -IB control/scanner-db-manager.py --isolated --output scanner-db-receipt.json'
                } else {
                    sh 'python3 control/scanner-db-manager.py --local-cache "$HOME/.cache/shiba-release-trivy" --output scanner-db-receipt.json'
                }
                archiveArtifacts artifacts: 'scanner-db-receipt.json', allowEmptyArchive: false
            }
            if (resumePrepared) {
                stage('Load Exact Prepared Candidate') {
                    withCredentials([
                        usernamePassword(credentialsId: config.jenkinsReadCredentials,
                            usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN'),
                        file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                        withEnv(["PREPARED_COORDINATOR=${preparedCoordinator}", "PREPARED_SOURCE_BUILD=${sourceBuild}",
                                 "PREPARED_SOURCE_COMMIT=${releaseCommit}", "PREPARED_LIBRARY=${usesPriorPreparation ? priorPreparation.libraryRevision : config.libraryRevision}",
                                 "PREPARED_JENKINS_URL=${config.jenkinsApiUrl}", 'PYTHONDONTWRITEBYTECODE=1']) {
                            sh '''python3 control/release-prepared.py load --receipt-key-file "$RECEIPT_KEY_FILE" \
    --coordinator-build "$PREPARED_COORDINATOR" --source-build "$PREPARED_SOURCE_BUILD" --source-commit "$PREPARED_SOURCE_COMMIT" \
    --library-revision "$PREPARED_LIBRARY" --jenkins-url "$PREPARED_JENKINS_URL" --promotion promotion.json --output resumed-candidate.json'''
                        }
                    }
                    archiveArtifacts artifacts: 'resumed-candidate.json,promotion.json', allowEmptyArchive: false
                    if (usesPriorPreparation) {
                        def resumed = parseReleaseJson(readFile('resumed-candidate.json'))
                        if (resumed.prod_build.toString() != priorPreparation.prodBuild ||
                            resumed.commit != priorPreparation.prodCommit || resumed.digest != priorPreparation.digest) {
                            error('Prior prepared release differs from its trusted PROD candidate')
                        }
                    }
                }
            } else {
                stage('Promote Verified Commit') {
                    def promotionCommand = normalRelease ? 'promote' : 'recover'
                    withCredentials([
                        usernamePassword(credentialsId: config.mergeCredentials,
                            usernameVariable: 'RELEASE_GIT_USER', passwordVariable: 'RELEASE_GIT_PASSWORD'),
                        file(credentialsId: config.approvalKeyCredentials, variable: 'APPROVAL_KEY_FILE'),
                        file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                        withEnv(["RELEASE_ROOT=${root}", "RELEASE_STATE=${config.stateDirectory}",
                                 "GIT_ASKPASS=${control}/release-askpass.sh", 'GIT_TERMINAL_PROMPT=0']) {
                            sh '''#!/usr/bin/env bash
set -euo pipefail
chmod 700 "$GIT_ASKPASS"
approval=()
if [[ -f develop/approval.json ]]; then approval=(--approval develop/approval.json); fi
python3 control/release-promotion.py ''' + promotionCommand + ''' --source develop/source --state-directory "$RELEASE_STATE" \
    --evidence develop/evidence/evidence.json --policy control/policy.json \
    --approval-key-file "$APPROVAL_KEY_FILE" --receipt-key-file "$RECEIPT_KEY_FILE" \
    "${approval[@]}" --output promotion.json
'''
                        }
                    }
                    archiveArtifacts artifacts: 'promotion.json', allowEmptyArchive: false
                }
            }
            def promotion = parseReleaseJson(readFile('promotion.json'))
            Integer formalProdBuild
            if (incident309) {
                if (promotion.payload.merge_commit != '1f6a4121d23d26f4600da70c9c76cc346c2ad088') {
                    error('Original promotion changed')
                }
                stageIncident309()
                formalProdBuild = 271
            } else if (resumePrepared) {
                formalProdBuild = parseReleaseJson(readFile('resumed-candidate.json')).prod_build as Integer
            } else {
                stage('Run PROD CI/CD') {
                    def prodRun = build(job: "${product}/prod", wait: true, propagate: false, quietPeriod: 0)
                    if (!(prodRun.result in ['SUCCESS', 'UNSTABLE'])) { error('PROD CI/CD failed; no deployment authorized') }
                    formalProdBuild = prodRun.number as Integer
                }
            }
            verifyPhase('prod', formalProdBuild, promotion.payload.merge_commit.toString())
            if (resumePrepared) {
                def resumed = parseReleaseJson(readFile('resumed-candidate.json'))
                def verified = parseReleaseJson(readFile('prod/evidence/evidence.json'))
                if (verified.image_digest != resumed.digest || verified.immutable_image != resumed.image) {
                    error('The freshly verified PROD image differs from the prepared candidate')
                }
            }
            if (prepareOnly) {
                stage('Seal Candidate for Later Authorized Deployment') {
                    withCredentials([file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                        withEnv(["PREPARED_SOURCE_BUILD=${sourceBuild}", "PREPARED_SOURCE_COMMIT=${releaseCommit}",
                                 "PREPARED_LIBRARY=${config.libraryRevision}", 'PYTHONDONTWRITEBYTECODE=1']) {
                            sh '''python3 control/release-prepared.py seal --receipt-key-file "$RECEIPT_KEY_FILE" \
    --coordinator-build "$BUILD_NUMBER" --source-build "$PREPARED_SOURCE_BUILD" --source-commit "$PREPARED_SOURCE_COMMIT" \
    --library-revision "$PREPARED_LIBRARY" --promotion promotion.json --evidence prod/evidence/evidence.json --output prepared-candidate.json'''
                        }
                    }
                    archiveArtifacts artifacts: 'prepared-candidate.json', allowEmptyArchive: false
                    currentBuild.description = "PROD candidate prepared ${promotion.payload.merge_commit.take(12)}"
                }
                return
            }
            if (offlineOwner && (formalProdBuild != 274 || promotion.payload.version != '1.1.64' ||
                promotion.payload.previous_prod_commit != '8a81c616a91f782a1268cfd55a9491cd9e4c2750' ||
                promotion.payload.source_commit != releaseCommit || promotion.payload.library_revision != config.libraryRevision)) {
                error('Shiba 1.1.64 promotion differs from the registered operation')
            }
            finalizeRelease(config, control, incident309)
            stage('Archive Nexus Product Delivery Evidence') {
                boolean archived = false
                catchError(buildResult: 'SUCCESS', stageResult: 'UNSTABLE', catchInterruptions: false,
                    message: 'Nexus evidence archive incomplete; use archive-only backfill with the original signed receipts') {
                    writeFile file: 'control/release-nexus-evidence.py',
                        text: libraryResource('scripts/common/release-nexus-evidence.py')
                    withCredentials([
                        usernamePassword(credentialsId: config.nexusCredentials,
                            usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW'),
                        file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                        withEnv(["NEXUS_BASE_URL=${config.nexusBaseUrl}", 'PYTHONDONTWRITEBYTECODE=1']) {
                            sh '''python3 control/release-nexus-evidence.py \
    --promotion promotion.json --finalization finalization.json \
    --receipt-key-file "$RECEIPT_KEY_FILE" --output nexus-delivery-evidence.json'''
                        }
                    }
                    archiveArtifacts artifacts: 'nexus-delivery-evidence.json', allowEmptyArchive: false
                    archived = true
                }
                if (offlineOwner && !archived) { error('Missing original candidate publication receipt') }
                if (incident309) {
                    if (!archived) { error('Incident must have an automatic Nexus archive') }
                    checkIncidentArchive309()
                }
            }
            stage('Authorize Deployment Handoff') {
                withCredentials([file(credentialsId: config.approvalKeyCredentials, variable: 'APPROVAL_KEY_FILE'),
                                 file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                    sh '''#!/usr/bin/env bash
set -euo pipefail
approval=()
if [[ -f prod/approval.json ]]; then approval=(--approval prod/approval.json); fi
python3 control/release-promotion.py handoff --promotion promotion.json --finalization finalization.json \
    --evidence prod/evidence/evidence.json --policy control/policy.json \
    --approval-key-file "$APPROVAL_KEY_FILE" --receipt-key-file "$RECEIPT_KEY_FILE" \
    "${approval[@]}" --output deployment-request.json
'''
                }
                archiveArtifacts artifacts: 'deployment-request.json', allowEmptyArchive: false
            }
            if (offlineOwner) {
                issueOfflineOwner()
            }
            def deployed
            try {
                stage('PROD Runtime Deployment') {
                    deployed = build(job: config.deploymentJob, wait: true, propagate: false,
                        parameters: [text(name: 'SIGNED_RELEASE_REQUEST', value: readFile('deployment-request.json'))])
                    if (deployed.result != 'SUCCESS') { error('PROD runtime deployment failed; inspect its receipt') }
                    currentBuild.description = (incident309 ? 'Incident #309 / original prod #271; ' : '') + "prod ${promotion.payload.merge_commit.take(12)}; deploy #${deployed.number}"
                }
            } finally {
                if (normalRelease && deployed != null) {
                    stage('Release Summary') {
                        catchError(buildResult: 'SUCCESS', stageResult: 'UNSTABLE', catchInterruptions: false,
                            message: 'Release summary unavailable; use the original build evidence') {
                            writeFile file: 'control/release-summary.py',
                                text: libraryResource('scripts/common/release-summary.py')
                            withEnv(["RELEASE_JENKINS_URL=${config.jenkinsApiUrl}", "SUMMARY_SOURCE_BUILD=${sourceBuild}",
                                     "SUMMARY_PROD_BUILD=${formalProdBuild}", "SUMMARY_OWNER_BUILD=${deployed.number}",
                                     "SUMMARY_OWNER_RESULT=${deployed.result}"]) {
                                withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                                    usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN')]) {
                                    sh '''python3 - <<'PY'
import os
import runpy
from pathlib import Path

get = runpy.run_path("control/release-evidence.py")["jenkins_get"]
root = Path("summary-input")
root.mkdir(exist_ok=True)
source = int(os.environ["SUMMARY_SOURCE_BUILD"])
owner = int(os.environ["SUMMARY_OWNER_BUILD"])
base = os.environ["RELEASE_JENKINS_URL"]
assert source > 0 and owner > 0
for name, path in (
    ("semgrep-receipt", f"/job/shiba-go-ditch-api-project/job/develop/{source}/artifact/reports/semgrep/receipt.json"),
    ("owner-receipt", f"/job/shiba-release-automation/job/shiba-go-ditch-api-project-prod-deploy/{owner}/artifact/runtime-receipt.json"),
):
    try:
        data = get(base, path, max_xml_bytes=256 * 1024)
    except (OSError, ValueError):
        print(f"Release summary: {name} unavailable")
        continue
    (root / f"{name}.json").write_bytes(data)
PY'''
                                }
                                sh '''python3 control/release-summary.py --root . --build-url "$BUILD_URL" \
    --source-build "$SUMMARY_SOURCE_BUILD" --prod-build "$SUMMARY_PROD_BUILD" \
    --owner-build "$SUMMARY_OWNER_BUILD" --owner-result "$SUMMARY_OWNER_RESULT" \
    --output reports/release-summary/index.html'''
                            }
                            archiveArtifacts artifacts: 'reports/release-summary/index.html', allowEmptyArchive: false
                            publishHTML target: [reportDir: 'reports/release-summary', reportFiles: 'index.html',
                                reportName: '發布摘要', includes: 'index.html', keepAll: true,
                                alwaysLinkToLastBuild: false, allowMissing: false]
                        }
                    }
                }
            }
          } finally {
            stage('Archive Evidence and Release Workspace') {
                // Preserve only release evidence, never source checkouts, scanner
                // caches or credential files. If archival fails, retain the
                // workspace for diagnosis instead of destroying the only copy.
                if (committed105) {
                    archiveArtifacts artifacts: 'binding-105-review.json,binding-105-history.json,binding-105-owner-receipt.json,deployment-request.json', allowEmptyArchive: true
                } else {
                    archiveArtifacts artifacts: 'binding-repair-pins.json,control/policy.json,scanner-db-receipt.json,develop/identity.json,prod/identity.json,develop/review.json,prod/review.json,develop/revalidated-review.json,prod/revalidated-review.json,develop/approval-request-review.json,prod/approval-request-review.json,develop/approval-request-evidence/**,prod/approval-request-evidence/**,develop/approval.json,prod/approval.json,develop/evidence/*.json,develop/evidence/*.jsonl,prod/evidence/*.json,prod/evidence/*.jsonl,develop/evidence/.pipeline/candidate*,prod/evidence/.pipeline/candidate*,develop/evidence/.pipeline/candidate-stages/*,prod/evidence/.pipeline/candidate-stages/*,develop/evidence/reports/junit/*,prod/evidence/reports/junit/*,promotion.json,finalization.json,deployment-request.json,prod/source/.pipeline/release-manifest.env,recovery/**,published/**', allowEmptyArchive: true
                }
                // This dir is scoped to this exact build, not the agent root,
                // persistent dependency cache, release state or runtime data.
                deleteDir()
            }
          }
        }
      }
    }
}

// Separate CPS methods keep the coordinator within the JVM method size limit.
// Both stay inside the release workspace and the original credential scopes.
private def loadTrustedControls(Map config, product, isolated, bindingRepair, committed105, prepareOnly, resumePrepared) {
    stage('Load Trusted Release Controls') {
        ['release-gate.py', 'release-evidence.py', 'xml_limits.py', 'release-promotion.py', 'release-preflight.py',
         'release-finalization.py', 'release-finalize.sh', 'error-handler.sh', 'nexus-upload.sh', 'git-tag.sh',
         'harbor-vulnerability-report.py', 'release-askpass.sh', 'release-recovery.py', 'release-rebuild.py',
         'scanner-db-manager.py', 'release-isolated.py', 'release-registry.py',
         'release-deploy.py', 'release-app-binding.py', 'release-binding-repair.py'].each { name ->
            writeFile file: "control/${name}", text: libraryResource("scripts/common/${name}")
        }
        if (isolated && !(bindingRepair || committed105)) {
            withCredentials([usernamePassword(credentialsId: 'shiba-app-release-harbor-pull',
                  usernameVariable: 'REGISTRY_USER', passwordVariable: 'REGISTRY_PASSWORD')]) {
                sh 'set +x; test -n "$REGISTRY_USER" && test -n "$REGISTRY_PASSWORD"'
            }
        }
        if (prepareOnly || resumePrepared) {
            writeFile file: 'control/release-prepared.py', text: libraryResource('scripts/common/release-prepared.py')
        }
        if (committed105) {
            ['release-app-binding-committed.py', 'release-app-binding-committed-native.py',
             'release-app-binding-committed-job.py', 'release-app-binding-finalize.py',
             'release-app-binding-incident.py'].each { name ->
                writeFile file: "control/${name}", text: libraryResource("scripts/common/${name}")
            }
        }
        def commonStages = ['Checkout', 'Load Scripts', 'Detect', 'Early Capacity Admission', 'Secret Scan', 'Build', 'Test',
            'Fast Contract Test', 'Dependency Scan', 'Package / Publish / Tag', 'Docker Build',
            'Image Scan', 'Harbor Push', 'Harbor Vulnerability Report', 'Smoke Test',
            'Deployment Verification — k3s', 'Declarative: Post Actions']
        def developStages = ['Checkout', 'Load Scripts', 'Detect', 'Secret Scan', 'Build', 'Test',
            'Package / Publish / Tag', 'Declarative: Post Actions']
        writeFile file: 'control/policy.json', text: JsonOutput.toJson([
            schema_version: 1, product: product, library_revision: config.libraryRevision,
            jobs: [promotion: "${product}/develop", deployment: "${product}/prod"],
            candidate_mode: true, compose_candidate_v2: true, develop_mode: 'lean-success-v1',
            isolated_app_candidate_v1: isolated,
            waivable_stages: ['Test', 'Fast Contract Test', 'Dependency Scan', 'Image Scan'],
            required_stages: [promotion: developStages, deployment: commonStages],
            required_scanners: ['trivy', 'govulncheck', 'harbor'],
            max_evidence_age_seconds: 3600, max_build_age_seconds: 7200,
            not_applicable_advisories: [[id: 'GO-2026-5932',
                affected_package_prefix: 'golang.org/x/crypto/openpgp',
                required_package_graphs: ['linux-arm64-nodynamic-tests',
                    'linux-arm64-devseed-nodynamic-tests', 'linux-arm64-nodynamic-server'],
                require_no_govuln_affected_package_finding: true]],
            max_exception_seconds: 900, approvers: committed105 ? [config.binding105Approver] : config.approvers,
            revoked_approval_ids: config.revokedApprovalIds ?: []
        ])
        // Resolve every later credential before scanning or claiming a release.
        // Existence alone is insufficient for Secret File credentials: a
        // malformed XML import can bind successfully to an empty key file.
        if (bindingRepair || committed105) {
            withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                    usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN')]) {
                withEnv(["RELEASE_JENKINS_URL=${config.jenkinsApiUrl}", "RELEASE_DEPLOY_LABEL=${config.deploymentNodeLabel}", "RELEASE_LIBRARY_REVISION=${config.libraryRevision}"]) {
                    sh 'python3 control/release-evidence.py check-routing --jenkins-url "$RELEASE_JENKINS_URL" --deployment-label "$RELEASE_DEPLOY_LABEL" --library-revision "$RELEASE_LIBRARY_REVISION"'
                }
            }
        } else {
            withCredentials([
                usernamePassword(credentialsId: config.jenkinsReadCredentials,
                    usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN'),
                usernamePassword(credentialsId: config.harborCredentials,
                    usernameVariable: 'PREFLIGHT_HARBOR_USER', passwordVariable: 'PREFLIGHT_HARBOR_PASSWORD'),
                usernamePassword(credentialsId: config.scmCredentials,
                    usernameVariable: 'PREFLIGHT_SCM_USER', passwordVariable: 'PREFLIGHT_SCM_PASSWORD'),
                usernamePassword(credentialsId: config.mergeCredentials,
                    usernameVariable: 'PREFLIGHT_MERGE_USER', passwordVariable: 'PREFLIGHT_MERGE_PASSWORD'),
                usernamePassword(credentialsId: config.finalizationWriterCredentials,
                    usernameVariable: 'PREFLIGHT_WRITER_USER', passwordVariable: 'PREFLIGHT_WRITER_PASSWORD'),
                usernamePassword(credentialsId: config.nexusCredentials,
                    usernameVariable: 'PREFLIGHT_NEXUS_USER', passwordVariable: 'PREFLIGHT_NEXUS_PASSWORD'),
                file(credentialsId: config.approvalKeyCredentials, variable: 'APPROVAL_KEY_FILE'),
                file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
                withEnv(["RELEASE_JENKINS_URL=${config.jenkinsApiUrl}", "RELEASE_DEPLOY_LABEL=${config.deploymentNodeLabel}", "RELEASE_LIBRARY_REVISION=${config.libraryRevision}"]) {
                    sh 'python3 control/release-preflight.py'
                    def routingCheck = 'python3 control/release-evidence.py check-routing --jenkins-url "$RELEASE_JENKINS_URL" --deployment-label "$RELEASE_DEPLOY_LABEL" --library-revision "$RELEASE_LIBRARY_REVISION"'
                    sh (prepareOnly ? routingCheck + ' --configuration-only' : routingCheck)
                }
            }
        }
    }
}

private Closure phaseVerifier(Map config, root, control, prepareOnly, Closure fetchCandidate, boolean incident309) {
    return { String branch, Integer number, String expectedCommit ->
        def phase = "${root}/${branch}"
        withEnv(["RELEASE_PHASE=${phase}", "RELEASE_CONTROL=${control}",
                 "RELEASE_BRANCH=${branch}", "RELEASE_BUILD=${number}",
                 "RELEASE_JENKINS_URL=${config.jenkinsApiUrl}", "RELEASE_HARBOR_URL=${config.harborApiUrl}"]) {
            stage("${branch}: Complete Build Evidence") {
                sh 'mkdir -p "$RELEASE_PHASE"'
                withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                    usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN')]) {
                    if (branch == 'develop') {
                        sh '''python3 "$RELEASE_CONTROL/release-evidence.py" inspect \
                                    --jenkins-url "$RELEASE_JENKINS_URL" --branch develop \
                                    --build "$RELEASE_BUILD" --lean-develop --output "$RELEASE_PHASE/identity.json"'''
                    } else {
                        sh '''python3 "$RELEASE_CONTROL/release-evidence.py" inspect \
                                    --jenkins-url "$RELEASE_JENKINS_URL" --branch prod \
                                    --build "$RELEASE_BUILD" --candidate-root "$RELEASE_PHASE/evidence" --output "$RELEASE_PHASE/identity.json"'''
                    }
                }
                def identity = parseReleaseJson(readFile("${phase}/identity.json"))
                if (expectedCommit && identity.commit != expectedCommit) { error('Checkout differs from expected release commit') }
                dir("${phase}/source") {
                    checkout([$class: 'GitSCM', branches: [[name: identity.commit]],
                        userRemoteConfigs: [[url: 'https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git',
                            credentialsId: config.scmCredentials]]])
                }
                if (branch == 'develop') {
                    sh '''python3 "$RELEASE_CONTROL/release-evidence.py" bind-source \
                                --identity "$RELEASE_PHASE/identity.json" --source "$RELEASE_PHASE/source" \
                                --output "$RELEASE_PHASE/evidence"'''
                }
            }
            if (branch == 'prod') {
                stage("${branch}: All Severity Scans") {
                    boolean reuse = incident309 && reuseIncident309(config)
                    fetchCandidate('prod/identity.json')
                    try {
                      if (!reuse) {
                        withCredentials([usernamePassword(credentialsId: config.harborCredentials,
                        usernameVariable: 'HARBOR_USER', passwordVariable: 'HARBOR_PASS')]) {
                        sh '''python3 -IB "$RELEASE_CONTROL/release-evidence.py" scan \
                                    --identity "$RELEASE_PHASE/identity.json" --source "$RELEASE_PHASE/source" \
                                    --output "$RELEASE_PHASE/evidence" --harbor-url "$RELEASE_HARBOR_URL"'''
                        }
                      }
                    } finally {
                        archiveArtifacts artifacts: "${branch}/identity.json,${branch}/evidence/*.json,${branch}/evidence/*.jsonl,${branch}/evidence/.pipeline/candidate*,${branch}/evidence/.pipeline/candidate-stages/*,${branch}/evidence/reports/junit/*", allowEmptyArchive: true
                    }
                }
            }
            stage("${branch}: Release Gate") {
                sh '''python3 "$RELEASE_CONTROL/release-promotion.py" review \
                            --evidence "$RELEASE_PHASE/evidence/evidence.json" --policy "$RELEASE_CONTROL/policy.json" \
                            --output "$RELEASE_PHASE/review.json"'''
                archiveArtifacts artifacts: "${branch}/evidence/*.json,${branch}/review.json", allowEmptyArchive: false
                def review = parseReleaseJson(readFile("${phase}/review.json"))
                if (branch == 'develop') {
                    if (review.decision != 'PASS') { error('Lean develop SUCCESS gate blocked') }
                } else if (review.decision == 'NEEDS_APPROVAL') {
                    if (incident309) { error('Incident requires an unmodified passing gate') }
                    if (prepareOnly) { error('Candidate preparation requires a passing gate without a new vulnerability exception') }
                    sh '''rm -rf "$RELEASE_PHASE/approval-request-evidence"
cp -R "$RELEASE_PHASE/evidence" "$RELEASE_PHASE/approval-request-evidence"
cp "$RELEASE_PHASE/review.json" "$RELEASE_PHASE/approval-request-review.json"'''
                    archiveArtifacts artifacts: "${branch}/approval-request-review.json,${branch}/approval-request-evidence/**", allowEmptyArchive: false
                    def response
                    timeout(time: 90, unit: 'MINUTES') {
                        response = input(id: "${branch}-cve-exception", submitter: config.approvers.join(','),
                            submitterParameter: 'APPROVER', ok: 'Approve these exact findings',
                            message: "${branch} build #${number}: ${review.findings.size()} exact findings. Review the archived approval request. After approval the coordinator rescans the same immutable source/image; changed findings require a new request, and any signed exception then expires in 15 minutes.",
                            parameters: [text(name: 'REASON', defaultValue: '', description: 'Reason for accepting the listed findings')])
                    }
                    if (!response.REASON?.trim() || !config.approvers.contains(response.APPROVER)) {
                        error('Exception approval identity/reason is invalid')
                    }
                    // Approval is never signed against evidence that sat idle while
                    // waiting. Preserve the request, refresh all native scanner data,
                    // and require the exact same finding identities.
                    withCredentials([usernamePassword(credentialsId: config.harborCredentials,
                        usernameVariable: 'HARBOR_USER', passwordVariable: 'HARBOR_PASS')]) {
                        sh '''rm -f "$RELEASE_PHASE/evidence/trivy-native.json" \
    "$RELEASE_PHASE/evidence/govulncheck-stream.jsonl" \
    "$RELEASE_PHASE/evidence/govulncheck-native.json" \
    "$RELEASE_PHASE/evidence/package-graphs.json" \
    "$RELEASE_PHASE/evidence/harbor-native.json" \
    "$RELEASE_PHASE/evidence/trivy.json" \
    "$RELEASE_PHASE/evidence/govulncheck.json" \
    "$RELEASE_PHASE/evidence/harbor.json" \
    "$RELEASE_PHASE/evidence/evidence.json"
python3 -IB "$RELEASE_CONTROL/release-evidence.py" scan \
    --identity "$RELEASE_PHASE/identity.json" --source "$RELEASE_PHASE/source" \
    --output "$RELEASE_PHASE/evidence" --harbor-url "$RELEASE_HARBOR_URL"
python3 "$RELEASE_CONTROL/release-promotion.py" review \
    --evidence "$RELEASE_PHASE/evidence/evidence.json" --policy "$RELEASE_CONTROL/policy.json" \
    --output "$RELEASE_PHASE/revalidated-review.json"'''
                    }
                    def revalidated = parseReleaseJson(readFile("${phase}/revalidated-review.json"))
                    if (revalidated.decision == 'NEEDS_APPROVAL') {
                        if (review.findings.keySet().sort() != revalidated.findings.keySet().sort()) {
                            error('Exact findings changed during approval wait; a new review is required')
                        }
                    } else if (revalidated.decision != 'PASS') {
                        error('Revalidated release gate blocked')
                    }
                    archiveArtifacts artifacts: "${branch}/revalidated-review.json,${branch}/evidence/*.json,${branch}/evidence/*.jsonl", allowEmptyArchive: false
                    if (revalidated.decision == 'PASS') {
                        return
                    }
                    writeFile file: "${phase}/approval-identity.json", text: JsonOutput.toJson([
                        id: "${env.JOB_NAME}#${env.BUILD_NUMBER}:${branch}",
                        approver: response.APPROVER, reason: response.REASON
                    ])
                    withCredentials([file(credentialsId: config.approvalKeyCredentials, variable: 'APPROVAL_KEY_FILE')]) {
                        sh '''python3 "$RELEASE_CONTROL/release-promotion.py" approve \
                                    --evidence "$RELEASE_PHASE/evidence/evidence.json" --policy "$RELEASE_CONTROL/policy.json" \
                                    --identity "$RELEASE_PHASE/approval-identity.json" --approval-key-file "$APPROVAL_KEY_FILE" \
                                    --output "$RELEASE_PHASE/approval.json"'''
                    }
                    archiveArtifacts artifacts: "${branch}/approval.json", allowEmptyArchive: false
                } else if (review.decision != 'PASS') { error('Release gate blocked') }
            }
        }
        return parseReleaseJson(readFile("${phase}/identity.json"))
    }
}

private def finalizeRelease(Map config, control, boolean incident309) {
    stage('Finalize Revalidated PROD Candidate') {
      try {
        withCredentials([
            usernamePassword(credentialsId: config.scmCredentials, usernameVariable: 'RELEASE_GIT_USER', passwordVariable: 'RELEASE_GIT_PASSWORD'),
            usernamePassword(credentialsId: config.finalizationWriterCredentials, usernameVariable: 'GITHUB_CREDENTIALS_USR', passwordVariable: 'GITHUB_CREDENTIALS_PSW'),
            usernamePassword(credentialsId: config.nexusCredentials, usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW'),
            file(credentialsId: config.approvalKeyCredentials, variable: 'APPROVAL_KEY_FILE'),
            file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
            withEnv(["FINALIZATION_STATE=${config.finalizationStateDirectory}", "NEXUS_BASE_URL=${config.nexusBaseUrl}",
                     "GIT_ASKPASS=${control}/release-askpass.sh", 'GIT_TERMINAL_PROMPT=0']) {
                if (incident309) {
                    sh '''#!/usr/bin/env bash
set -euo pipefail
chmod 700 "$GIT_ASKPASS"
python3 -IB control/release-incident-309.py finalize
'''
                } else {
                sh '''#!/usr/bin/env bash
set -euo pipefail
chmod 700 "$GIT_ASKPASS"
approval=()
if [[ -f prod/approval.json ]]; then approval=(--approval prod/approval.json); fi
python3 control/release-finalization.py --source prod/source --state-directory "$FINALIZATION_STATE" \
    --evidence prod/evidence/evidence.json --policy control/policy.json \
    --approval-key-file "$APPROVAL_KEY_FILE" --receipt-key-file "$RECEIPT_KEY_FILE" \
    "${approval[@]}" --output finalization.json
'''
                }
            }
        }
      } finally {
        archiveArtifacts artifacts: 'incident-309-result.json,finalization.json,prod/source/.pipeline/release-manifest.env', allowEmptyArchive: true
      }
    }
}

// The trusted library can read only these files from the immediately preceding
// failed coordinator. No user-supplied run identifier, file name or URL.
@NonCPS
private static Map incident309Archive(org.jenkinsci.plugins.workflow.support.steps.build.RunWrapper wrapper) {
    def active = wrapper.rawBuild
    def job = active.parent
    def failed = job.getBuildByNumber(309)
    if (job.fullName != 'shiba-release-automation/shiba-go-ditch-api-project-auto-release' ||
        active.number != 310 || !active.isBuilding() || !job.lastBuild.is(active) ||
        failed == null || failed.isBuilding() || failed.queueId != 2707L || failed.result.toString() != 'FAILURE') {
        throw new IllegalStateException('Unexpected incident ancestry')
    }
    def prod = jenkins.model.Jenkins.get().getItemByFullName('shiba-go-ditch-api-project/prod').getBuildByNumber(271)
    def cause = prod?.getCause(hudson.model.Cause.UpstreamCause)
    if (prod == null || prod.isBuilding() || prod.queueId != 2710L || prod.result.toString() != 'SUCCESS' ||
        prod.causes.size() != 1 || cause?.upstreamProject != job.fullName || cause?.upstreamBuild != 309) {
        throw new IllegalStateException('Unexpected PROD run or cause')
    }
    def root = failed.artifactManager.root()
    for (String name in ['deployment-request.json', 'prepared-candidate.json', 'nexus-delivery-evidence.json',
                        'prod/source/.pipeline/release-manifest.env']) {
        if (root.child(name).exists()) {
            throw new IllegalStateException('Unexpected downstream receipt')
        }
    }
    Map result = [:]
    int total = 0
    for (String name in ['control/policy.json',
                       'finalization.json',
                       'prod/evidence/evidence.json',
                       'prod/evidence/govulncheck-native.json',
                       'prod/evidence/govulncheck-stream.jsonl',
                       'prod/evidence/govulncheck.json',
                       'prod/evidence/harbor-native.json',
                       'prod/evidence/harbor.json',
                       'prod/evidence/package-graphs.json',
                       'prod/evidence/trivy-native.json',
                       'prod/evidence/trivy.json',
                       'prod/identity.json',
                       'promotion.json']) {
        def file = root.child(name)
        if (!file.isFile() || file.length() < 1 || file.length() > 1048576L) {
            throw new IllegalStateException('Unexpected archive size')
        }
        byte[] data = file.open().withCloseable { input -> input.readNBytes(1048577) }
        total += data.length
        if (data.length != file.length() || total > 2097152) {
            throw new IllegalStateException('Incomplete or oversized archive')
        }
        result[name] = java.util.Base64.getEncoder().encodeToString(data)
    }
    return result
}

private def stageIncident309() {
    stage('Recover #309 Signed Receipts and Original Scan Records') {
        writeFile file: 'control/release-incident-309.py', text: libraryResource('scripts/common/release-incident-309.py')
        writeFile file: 'control/release-nexus-evidence.py', text: libraryResource('scripts/common/release-nexus-evidence.py')
        incident309Archive(currentBuild).each { name, data ->
            writeFile file: "incident-309/original/$name", text: data, encoding: 'Base64'
        }
    }
}

private boolean reuseIncident309(Map config) {
    def mode
    withCredentials([file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
        withEnv(["FINALIZATION_STATE=$config.finalizationStateDirectory"]) {
            mode = sh(returnStdout: true, script: 'python3 -IB control/release-incident-309.py prepare').trim()
        }
    }
    archiveArtifacts artifacts: 'incident-309-plan.json', allowEmptyArchive: false
    if (!(mode in ['reuse', 'refresh'])) { error('Missing incident evidence disposition') }
    return mode == 'reuse'
}

private def checkIncidentArchive309() {
    def receipt = parseReleaseJson(readFile('nexus-delivery-evidence.json')).payload
    if (receipt.status != 'VERIFIED' || receipt.disposition != 'published' || receipt.prod_build != 271 ||
        receipt.version != '1.1.61' || receipt.commit != '1f6a4121d23d26f4600da70c9c76cc346c2ad088' ||
        receipt.binary_sha256 != '4e92a53d8a587cb23d9865e8088f8a5910c10aced7fc60a7bd03ba9d44c8de8b' ||
        receipt.image_digest != 'sha256:66e15fa7825d76b024bdad7162f56a9fe3eeb31ea89b866ab785ba8d75f007c1') {
        error('Original product delivery was not archived and verified')
    }
}

// This check is limited to the published #271 which failed before #135 could claim it.
// Pull originals from the owning Jenkins artifact managers, never an operator-supplied URL.
@NonCPS
private static Map published271(org.jenkinsci.plugins.workflow.support.steps.build.RunWrapper wrapper, boolean retry136) {
    def active = wrapper.rawBuild
    def job = active.parent
    def j = jenkins.model.Jenkins.get()
    String app = 'shiba-go-ditch-api-project'
    def owner = j.getItemByFullName("shiba-release-automation/${app}-prod-deploy".toString())
    def prod = j.getItemByFullName(app + '/prod')
    def dev = j.getItemByFullName(app + '/develop')
    if (job.fullName != "shiba-release-automation/${app}-auto-release" || active.number != (retry136 ? 312 : 311) ||
        !active.isBuilding() || !job.lastBuild.is(active) || owner.nextBuildNumber != (retry136 ? 137 : 136) ||
        prod.nextBuildNumber != 272 || dev.nextBuildNumber != 457) {
        throw new IllegalStateException('Unexpected incident job coordinates')
    }
    def prior = job.getBuildByNumber(310)
    def failed = owner.getBuildByNumber(135)
    def history = [[job.getBuildByNumber(309),2707L,'FAILURE',0], [prior,2725L,'FAILURE',0],
                     [dev.getBuildByNumber(456),2700L,'SUCCESS',0], [prod.getBuildByNumber(271),2710L,'SUCCESS',309],
                     [failed,2730L,'FAILURE',310]]
    if (retry136) {
        history.add([job.getBuildByNumber(311),2742L,'FAILURE',0])
        history.add([owner.getBuildByNumber(136),2745L,'FAILURE',311])
    }
    for (def row in history) {
        def run = row[0]
        def cause = run?.getCause(hudson.model.Cause.UpstreamCause)
        if (run == null || run.isBuilding() || run.queueId != row[1] || run.result.toString() != row[2] ||
            (row[3] && (run.causes.size() != 1 || cause?.upstreamProject != job.fullName ||
                cause?.upstreamBuild != row[3]))) {
            throw new IllegalStateException('Incident ancestry mismatch')
        }
    }
    def root = prior.artifactManager.root()
    def child = failed.artifactManager.root()
    for (String name in ['runtime-receipt.json','image-preload.json','app-binding-failure.json']) {
        if (child.child(name).exists()) { throw new IllegalStateException('Original owner already ran') }
    }
    Map result = [:]
    int total = 0
    def files = ['control/policy.json',
                         'promotion.json',
                         'finalization.json',
                         'deployment-request.json',
                         'nexus-delivery-evidence.json',
                         'incident-309-result.json',
                         'prod/identity.json',
                         'develop/identity.json',
                         'develop/evidence/evidence.json',
                         'prod/evidence/evidence.json',
                         'prod/evidence/govulncheck-native.json',
                         'prod/evidence/govulncheck-stream.jsonl',
                         'prod/evidence/govulncheck.json',
                         'prod/evidence/harbor-native.json',
                         'prod/evidence/harbor.json',
                         'prod/evidence/package-graphs.json',
                         'prod/evidence/trivy-native.json',
                         'prod/evidence/trivy.json',
                         'owner/request.json',
                         'owner/identity.json']
    if (retry136) {
        files.addAll(['retry/control/policy.json', 'retry/deployment-request.json', 'retry/owner-135-revalidation.json', 'retry/owner-135-plan.json', 'retry/prod/evidence/evidence.json', 'retry/nexus-delivery-evidence.json', 'retry/owner/request.json', 'retry/owner/identity.json', 'retry/owner/image-preload.json', 'retry/owner/runtime-receipt.json'])
    }
    for (String name in files) {
        def file
        if (name.startsWith('retry/owner/')) {
            file = owner.getBuildByNumber(136).artifactManager.root().child(name.substring('retry/owner/'.length()))
        } else if (name.startsWith('retry/')) {
            file = job.getBuildByNumber(311).artifactManager.root().child(name.substring('retry/'.length()))
        } else {
            file = name.startsWith('owner/') ? child.child(name.substring(6)) : root.child(name)
        }
        if (!file.isFile() || file.length() < 1 || file.length() > 1048576L) {
            throw new IllegalStateException('Unexpected historical file')
        }
        byte[] data = file.open().withCloseable { input -> input.readNBytes(1048577) }
        total += data.length
        if (data.length != file.length() || total > 2097152) {
            throw new IllegalStateException('Incomplete historical archive')
        }
        result[name] = java.util.Base64.getEncoder().encodeToString(data)
    }
    return result
}

private def revalidatePublished271(Map config, String control, Closure fetchCandidate, boolean retry136) {
    def verifier = retry136 ? 'release-retry-136.py' : 'release-preclaim-135.py'
    def base = retry136 ? 'owner-136' : 'owner-135'
    def expectedOwner = retry136 ? 137 : 136
    stage('Verify published #271 and original owner evidence') {
        if (retry136) {
            writeFile file: "control/${verifier}", text: libraryResource("scripts/common/${verifier}")
        }
        ['release-preclaim-135.py','release-nexus-evidence.py'].each { name ->
            writeFile file: "control/${name}", text: libraryResource("scripts/common/${name}")
        }
        published271(currentBuild, retry136).each { name, content ->
            def file = name.startsWith('retry/') ? "owner-136/original/${name.substring(6)}" : "owner-135/original/${name}"
            writeFile file: file, text: content, encoding: 'Base64'
        }
        sh 'python3 -IB control/scanner-db-manager.py --isolated --output scanner-db-receipt.json'
        withCredentials([usernamePassword(credentialsId: config.jenkinsReadCredentials,
                usernameVariable: 'JENKINS_API_USER', passwordVariable: 'JENKINS_API_TOKEN')]) {
            withEnv(["RELEASE_JENKINS_URL=${config.jenkinsApiUrl}"]) {
                sh '''set -eu
mkdir -p develop prod
python3 -IB control/release-evidence.py inspect --jenkins-url "$RELEASE_JENKINS_URL" --branch develop --build 456 --lean-develop --output develop/identity.json
python3 -IB control/release-evidence.py inspect --jenkins-url "$RELEASE_JENKINS_URL" --branch prod --build 271 --candidate-root "$PWD/prod/evidence" --output prod/identity.json'''
            }
        }
        ['develop':'b3786a47f6157ce0f6f8a734e89e20ba18e9bbc5','prod':'1f6a4121d23d26f4600da70c9c76cc346c2ad088'].each { branch, commit ->
            if (parseReleaseJson(readFile("${branch}/identity.json")).commit != commit) { error('Published source changed') }
            dir("${branch}/source") {
                checkout([$class: 'GitSCM', branches: [[name: commit]], userRemoteConfigs: [
                    [url: 'https://github.com/ShibaDev2026/shiba-go-ditch-api-project.git', credentialsId: config.scmCredentials]]])
            }
        }
        sh 'python3 -IB control/release-evidence.py bind-source --identity "$PWD/develop/identity.json" --source "$PWD/develop/source" --output "$PWD/develop/evidence"'
        withCredentials([file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE')]) {
            withEnv(["FINALIZATION_STATE=${config.finalizationStateDirectory}"]) {
                sh "python3 -IB control/${verifier} prepare"
            }
        }
        archiveArtifacts artifacts: "${base}-plan.json,scanner-db-receipt.json", allowEmptyArchive: false
    }
    stage('Rescan original #271 digest') {
        fetchCandidate('prod/identity.json')
        withCredentials([usernamePassword(credentialsId: config.harborCredentials,
                usernameVariable: 'HARBOR_USER', passwordVariable: 'HARBOR_PASS')]) {
            withEnv(["RELEASE_HARBOR_URL=${config.harborApiUrl}"]) {
                sh 'python3 -IB control/release-evidence.py scan --identity "$PWD/prod/identity.json" --source "$PWD/prod/source" --output "$PWD/prod/evidence" --harbor-url "$RELEASE_HARBOR_URL"'
            }
        }
    }
    stage('Sign separate #271 revalidation and original archive readback') {
        withCredentials([file(credentialsId: config.receiptKeyCredentials, variable: 'RECEIPT_KEY_FILE'),
                usernamePassword(credentialsId: config.scmCredentials, usernameVariable: 'RELEASE_GIT_USER', passwordVariable: 'RELEASE_GIT_PASSWORD'),
                usernamePassword(credentialsId: config.nexusCredentials, usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW')]) {
            withEnv(["FINALIZATION_STATE=${config.finalizationStateDirectory}", "NEXUS_BASE_URL=${config.nexusBaseUrl}",
                     "GIT_ASKPASS=${control}/release-askpass.sh", 'GIT_TERMINAL_PROMPT=0']) {
                sh 'set -eu\nchmod 700 "$GIT_ASKPASS"'
                sh "python3 -IB control/${verifier} handoff"
            }
        }
        archiveArtifacts artifacts: "${base}-revalidation.json,deployment-request.json,promotion.json,finalization.json,nexus-delivery-evidence.json", allowEmptyArchive: false
    }
    stage("Preload and deploy signed #271 through owner #${expectedOwner}") {
        def deployed = build(job: config.deploymentJob, wait: true, propagate: false, parameters: [
            text(name: 'SIGNED_RELEASE_REQUEST', value: readFile('deployment-request.json'))])
        currentBuild.description = "1.1.61 prod #271 original digest, owner #${deployed.number}"
        if (deployed.number != expectedOwner || deployed.result != 'SUCCESS') { error('Owner did not confirm deployment') }
    }
}

// The owner provider reads the authenticated upstream archives. Neither the
// request nor a key is ever exported as a parameter to either signing job.
def issueOfflineOwner() {
    def jobs = ['shiba-host-approval-sign-only', 'shiba-native-owner-activation-authority']
    for (String folder : jobs) {
        stage("Shiba 1.1.64 " + folder) {
            def target = "shiba-release-automation/" + folder + "/omlx-owner-1164"
            def child = build(job: "/" + target, wait: true, propagate: false, quietPeriod: 0)
            if (child.fullProjectName != target || child.number != 1 || child.result != 'SUCCESS') {
                error('Controlled native Owner issuance failed')
            }
        }
    }
}
