def call(Map config = [:]) {
    def sourceBranch = (env.CHANGE_BRANCH ?: env.BRANCH_NAME ?: env.GIT_BRANCH ?: '').replaceFirst('^origin/', '')
    def leanDevelop = config.developLeanFlow == true && !env.CHANGE_ID?.trim() &&
        sourceBranch == 'develop' && env.JOB_NAME == 'shiba-go-ditch-api-project/develop'
    if (config.developLeanFlow == true && sourceBranch == 'develop' && !leanDevelop) {
        error('Develop lean flow is App develop branch-only')
    }
    // Candidate mode never grants a waiver or publishes a release. Only this
    // product may opt in. Lean develop emits no release candidate; PROD retains
    // the complete candidate and trusted coordinator finalization contract.
    def candidateMode = config.controlledReleaseCandidate == true && !leanDevelop
    if (candidateMode && (!(env.JOB_NAME in ['shiba-go-ditch-api-project/develop', 'shiba-go-ditch-api-project/prod']) || env.CHANGE_ID)) {
        error('Controlled candidate mode is product branch-only')
    }
    if (candidateMode && (config.profile && config.profile != 'full' || config.ciStages || config.cdStages)) {
        error('Controlled candidates require the complete pipeline')
    }
    def composeVerification = config.runtimeVerification == 'container'
    def coordinatorScans = config.scanAuthority == 'coordinator'
    if (coordinatorScans && (!composeVerification || !config.controlledReleaseCandidate ||
            !(env.JOB_NAME in ['shiba-go-ditch-api-project/develop', 'shiba-go-ditch-api-project/prod']) || env.CHANGE_ID)) {
        error('Coordinator scans require the App controlled Compose flow')
    }
    if (composeVerification && ((env.CHANGE_ID?.trim() || !(sourceBranch in ['develop', 'prod'])) ||
            !(env.JOB_NAME in ['shiba-go-ditch-api-project/develop', 'shiba-go-ditch-api-project/prod',
                             'shiba-go-ditch-recognition-project/prod']))) {
        error('Container verification is restricted to Shiba trusted branches')
    }
    def candidateStage = { String name, String command ->
        if (!candidateMode) { sh command; return }
        def rc = sh(script: "python3 .pipeline/scripts/common/release-candidate.py --stage '${name}' run -- bash -c " +
            "'${command.replace("'", "'\\''")}'", returnStatus: true)
        if (rc == 10) { unstable("${name}: evidence requires exact release approval") }
        else if (rc != 0) { error("${name}: execution/evidence failure is not waivable") }
    }
    def githubCredentials = config.githubCredentials ?: error('githubCredentials is required')
    // release writer 與 SCM checkout 分權。未設定時沿用舊 credential，維持其他專案相容。
    def githubReleaseCredentials = config.githubReleaseCredentials ?: githubCredentials
    // harborCredentials：Harbor Robot Account Credential ID（Jenkins Credentials 中定義）
    def harborCredentials = config.harborCredentials ?: error('harborCredentials is required')
    // Harbor scan API 預設沿用 push robot；若組織採權限分離，可另給 scanner robot。
    def harborScanCredentials = config.harborScanCredentials ?: harborCredentials
    def harborScanReportEnabled = config.containsKey('harborScanReportEnabled') ? config.harborScanReportEnabled : true
    // docker push 的 localhost 是 host daemon 視角；Agent 容器內的 API 必須走 host gateway。
    // 雲端／非 Docker Desktop 環境可由 Jenkinsfile 明確覆寫 harborApiUrl。
    def harborApiUrl = config.harborApiUrl ?: 'http://host.docker.internal:9290'
    def harborApiInsecure = config.harborApiInsecure ?: false
    def harborScanTimeoutSeconds = (config.harborScanTimeoutSeconds ?: 600) as Integer
    // nexusCredentials：Nexus 部署帳號 Credential ID（改善計畫 #4a artifact 上傳）
    // 與 harbor 的 per-project robot 不同：全專案共用單一部署帳號，故給預設值免改各專案 Jenkinsfile
    def nexusCredentials = config.nexusCredentials ?: 'nexus-ci-deploy'
    // 同一 commit 的附加無狀態 image（opt-in）。格式：
    // additionalImages: [[name: 'receipt-recognition', dockerfile: 'Dockerfile-recognition']]
    // 未宣告時不增加任何 stage 行為，維持所有既有專案相容。
    def additionalImages = (config.additionalImages instanceof List) ? config.additionalImages : []
    def primaryImageEnabled = config.containsKey('primaryImageEnabled') ? config.primaryImageEnabled : true
    def trivyRawReportEnabled = config.trivyRawReportEnabled ?: false
    def additionalImagesSpec = additionalImages.collect { image ->
        "${image.name ?: ''}=${image.dockerfile ?: ''}"
    }.join(',')
    // Fail closed：只有三個明確可信 branch 可使用既有 trusted agent；PR 與所有未知 branch
    // 一律進 ci-untrusted。Lean develop 雖沿用 trusted agent 的可寫 Go cache，但下方會
    // 關閉所有 Docker、Harbor、K3D 與發布 credential stage。
    def trustedBranch = !env.CHANGE_ID?.trim() && ['develop', 'main', 'prod'].contains(sourceBranch)
    def selectedAgentLabel = trustedBranch ? 'ci-image-builder' : 'ci-untrusted'
    // Opt-in is restricted to this product's trusted release branches. Other
    // projects and PRs retain the existing build path and cannot request GC.
    def appCapacityBuilder = config.ciCapacityBuilder == true
    def nexusDependencies = config.nexusDependencies == true
    if (nexusDependencies && (!trustedBranch || !appCapacityBuilder || !composeVerification ||
            !coordinatorScans || !(leanDevelop || (candidateMode && sourceBranch == 'prod')) ||
            env.JOB_NAME != "shiba-go-ditch-api-project/${sourceBranch}")) {
        error('Nexus dependency handoff is limited to the trusted App release branches')
    }
    if (appCapacityBuilder && (!trustedBranch || !(env.JOB_NAME in [
            'shiba-go-ditch-api-project/develop', 'shiba-go-ditch-api-project/prod']))) {
        error('Dedicated CI builder is App trusted release branch-only')
    }

    // ── 1. Profile 預設矩陣 ──────────────────────────────────────────────────
    // 組織策略層：預定義 pipeline 規模，統一由 Shared Library 維護
    // ciStages：build / test / archive
    // cdStages：dockerBuild / imageScan / harborPush / harborReport / smokeTest / deploy
    def profiles = [
        // full：跑完所有 stage，適用 main / prod 正式交付
        'full'   : [ci: [build: true,  test: true, archive: true],
                    cd: [dockerBuild: true,  imageScan: true,  harborPush: true,  harborReport: true, smokeTest: true,  deploy: true]],
        // ci-only：僅 CI 階段，不含任何 CD stage，適用 PR 快速驗證、feature branch
        'ci-only': [ci: [build: true,  test: true, archive: true],
                    cd: [dockerBuild: false, imageScan: false, harborPush: false, harborReport: false, smokeTest: false, deploy: false]],
        // ci-cd：CI + Docker Build + Image Scan + Harbor Push，需要打包但不部署
        'ci-cd'  : [ci: [build: true,  test: true, archive: true],
                    cd: [dockerBuild: true,  imageScan: true,  harborPush: true,  harborReport: true, smokeTest: false, deploy: false]],
        // smoke：完整 CI/CD + Smoke Test，不 deploy，適用 staging 環境驗證
        'smoke'  : [ci: [build: true,  test: true, archive: true],
                    cd: [dockerBuild: true,  imageScan: true,  harborPush: true,  harborReport: true, smokeTest: true,  deploy: false]],
    ]

    // ── 2. 套用 profile（預設 full）──────────────────────────────────────────
    def profileName = leanDevelop ? 'ci-only' : (config.profile ?: 'full')
    def base        = profiles[profileName] ?: profiles['full']

    // 複製 profile 預設值（避免直接修改 profiles map）
    Map ciStages = [:] + base.ci
    Map cdStages = [:] + base.cd

    // ── 3. 專案級覆蓋（ciStages / cdStages 參數）──────────────────────────
    // 各專案可在 profile 基礎上針對個別 stage 做開關微調
    if (config.ciStages instanceof Map) ciStages.putAll(config.ciStages)
    if (config.cdStages instanceof Map) cdStages.putAll(config.cdStages)

    if (composeVerification) {
        cdStages.smokeTest = true
        cdStages.deploy = false
    }
    if (coordinatorScans) {
        cdStages.imageScan = false
        cdStages.harborReport = false
    }

    // ── 4. 強制依賴推導（自動，不需手動設定）──────────────────────────────
    // 上游 stage 關閉時，自動關閉所有依賴的下游 stage
    if (!ciStages.build)         ciStages.test           = false
    if (!ciStages.build)         ciStages.archive        = false
    if (!ciStages.archive)       cdStages.dockerBuild    = false
    if (!cdStages.dockerBuild) {
        cdStages.imageScan  = false   // image 不存在時無法掃描
        cdStages.harborPush = false
        cdStages.harborReport = false
        cdStages.smokeTest  = false
        cdStages.deploy     = false
    }
    if (!cdStages.harborPush) {
        cdStages.harborReport = false
        cdStages.smokeTest = false
    }
    // 注意：imageScan 與 harborPush 為獨立 flag，可各自關閉（不互相阻斷）

    // 初始化 log：Pipeline 啟動時輸出推導後的 stage 設定，方便 debug
    echo "[ciPipeline] profile  : ${profileName}"
    echo "[ciPipeline] ciStages : ${ciStages}"
    echo "[ciPipeline] cdStages : ${cdStages}"
    echo "[ciPipeline] agent   : ${selectedAgentLabel}"

    pipeline {
        agent {
            label "${selectedAgentLabel}"
        }

        options {
            timestamps()
            disableConcurrentBuilds()
            // Declarative Pipeline otherwise performs an implicit checkout before
            // Prepare/Checkout, producing a duplicate "Declarative: Checkout SCM" stage.
            skipDefaultCheckout(true)
        }

        stages {

            // ── Prepare（準備）群組 ──────────────────────────────────────────
            // Pipeline 基礎建設：取得程式碼、載入腳本、偵測語言
            // 永遠執行，不暴露 flag
            stage('Prepare（準備）') {
                stages {

                    stage('Checkout') {
                        steps {
                            script {
                                long checkoutStarted = leanDevelop ? System.currentTimeMillis() : 0
                                def scmVars = checkout scm
                                if (leanDevelop) {
                                    echo "[ci-timing] git_primary_checkout_ms=${System.currentTimeMillis() - checkoutStarted}"
                                }
                                // Multibranch checkout does not consistently persist these
                                // return values into env. Keep one checkout and publish its
                                // resolved identity for archive/image/deploy child scripts.
                                env.GIT_BRANCH = (scmVars.GIT_BRANCH ?: env.BRANCH_NAME ?: '')
                                    .replaceFirst('^origin/', '')
                                env.GIT_COMMIT = scmVars.GIT_COMMIT ?: env.GIT_COMMIT
                            }
                            // branch 政策旗標統一由 Detect stage 的 branch-policy.sh 推導
                            echo "[checkout] GIT_BRANCH: ${env.GIT_BRANCH}"
                        }
                    }

                    stage('Load Scripts') {
                        steps {
                            script {
                                loadDeliveryScripts(composeVerification || leanDevelop)
                            }
                        }
                    }

                    stage('Detect') {
                        steps {
                            script {
                                configureDeliveryEnvironment(config, [
                                    leanDevelop: leanDevelop,
                                    composeVerification: composeVerification,
                                    coordinatorScans: coordinatorScans,
                                    candidateMode: candidateMode,
                                    primaryImageEnabled: primaryImageEnabled,
                                    additionalImages: additionalImages,
                                    additionalImagesSpec: additionalImagesSpec,
                                    appCapacityBuilder: appCapacityBuilder])
                            }
                        }
                    }

                }
            }

            // ── Continuous Integration（持續整合）群組 ──────────────────────
            // 程式碼整合與驗證：編譯 → 測試 → 打包成 artifact
            stage('Continuous Integration（持續整合）') {
                stages {

                    stage('Secret Scan') {
                        // gitleaks 秘密掃描（Security Phase 2）；DO_SECRET_SCAN 由 branch-policy 決定（全 branch）
                        // 置於 Build 前 fail fast：發現秘密即擋，不浪費後續 build/test
                        when { expression { env.DO_SECRET_SCAN == 'true' } }
                        steps {
                            sh "bash .pipeline/scripts/common/secret-scan.sh"
                        }
                    }

                    stage('Nexus dependencies') {
                        when { expression { nexusDependencies } }
                        options { timeout(time: 15, unit: 'MINUTES') }
                        steps {
                            script {
                                def wheels = leanDevelop && config.semgrepSourceScan == true
                                def inputs = 'go.mod,go.sum,scripts/ci/nexus-deps.py,scripts/lib/ci-go-toolchain.py'
                                if (wheels) { inputs += ',scripts/ci/semgrep-requirements.txt' }
                                stash name: 'dependency-locks', includes: inputs
                                node('shiba-nexus-download') {
                                    deleteDir()
                                    try {
                                        unstash 'dependency-locks'
                                        sh(wheels ? 'python3 -B scripts/ci/nexus-deps.py prepare --wheels' :
                                                    'python3 -B scripts/ci/nexus-deps.py prepare')
                                        stash name: 'locked-downloads', includes: '.nexus-deps/bundle.tar,.nexus-deps/receipt.json'
                                    } finally {
                                        deleteDir()
                                    }
                                }
                                unstash 'locked-downloads'
                                sh 'python3 -B scripts/ci/nexus-deps.py restore'
                                archiveArtifacts artifacts: '.nexus-deps/receipt.json', allowEmptyArchive: false
                                env.SHIBA_CI_NEXUS_OFFLINE = '1'
                            }
                        }
                    }

                    stage('Semgrep SAST') {
                        when { expression { leanDevelop && config.semgrepSourceScan == true } }
                        options { timeout(time: 10, unit: 'MINUTES') }
                        steps {
                            script {
                                def sourceCommit = env.GIT_COMMIT
                                node('ci-untrusted') {
                                    deleteDir()
                                    try {
                                        long checkoutStarted = System.currentTimeMillis()
                                        def scanCheckout = checkout changelog: false, poll: false, scm: scm
                                        echo "[ci-timing] git_semgrep_checkout_ms=${System.currentTimeMillis() - checkoutStarted}"
                                        if (!sourceCommit || scanCheckout.GIT_COMMIT != sourceCommit) {
                                            error('Semgrep checkout does not match the build source commit')
                                        }
                                        if (nexusDependencies) {
                                            unstash 'locked-downloads'
                                            sh 'python3 -B scripts/ci/nexus-deps.py restore --wheels-only'
                                        }
                                        sh 'bash scripts/ci/semgrep-source-scan.sh'
                                        archiveArtifacts artifacts: 'reports/semgrep/semgrep.json,reports/semgrep/semgrep.sarif,reports/semgrep/receipt.json'
                                    } finally {
                                        deleteDir()
                                    }
                                }
                            }
                        }
                    }

                    stage('Early Capacity Admission') {
                        when { expression { appCapacityBuilder && !leanDevelop && ciStages.build } }
                        steps {
                            withCredentials([file(credentialsId: 'k3s-kubeconfig', variable: 'KUBECONFIG')]) {
                                sh 'python3 .pipeline/scripts/common/ci-capacity.py --builder "$CI_BUILDX_BUILDER" --capacity-script .pipeline/scripts/common/k3d-capacity.py --policy-config .pipeline/scripts/common/ci-builder.toml --output .pipeline/ci-capacity.json'
                            }
                            sh 'bash .pipeline/scripts/common/ci-builder-ensure.sh .pipeline/scripts/common/ci-builder.toml'
                        }
                    }

                    stage('Build') {
                        // ciStages.build = false 時跳過
                        when { expression { ciStages.build } }
                        steps {
                            sh "bash .pipeline/scripts/${env.LANGUAGE}/${env.LANGUAGE}-build.sh"
                        }
                    }

                    stage('Test') {
                        // ciStages.test = false 時跳過（build: false 時依賴推導自動關閉）
                        when { expression { ciStages.test } }
                        steps {
                            script { candidateStage('Test', "bash .pipeline/scripts/${env.LANGUAGE}/${env.LANGUAGE}-test.sh") }
                        }
                        post {
                            always {
                                // 語言中立報告契約（#2）：各語言 test 腳本統一產 JUnit 至 reports/junit/
                                script {
                                    if (!candidateMode) {
                                        junit allowEmptyResults: true, testResults: 'reports/junit/*.xml'
                                    }
                                }
                            }
                        }
                    }

                    stage('Fast Contract Test') {
                        when { expression { !leanDevelop && ciStages.test && config.fastContractCommand } }
                        steps {
                            // 命令來自 trusted Jenkinsfile；untrusted discovery 在具備中央固定
                            // Jenkinsfile 前保持關閉。此 stage 專注 API/config contract，不啟動 runtime。
                            script { candidateStage('Fast Contract Test', config.fastContractCommand.toString()) }
                        }
                    }

                    stage('Dependency Scan') {
                        // 語言分派：Go → govulncheck；Java/Maven → OWASP Dependency-Check。
                        // Go 保留既有「每個 branch 都掃」行為；其他語言由 DO_DEP_SCAN 政策控制。
                        // 置 Archive 前：prod 依賴含高危 CVE 時擋在打 tag／發佈 artifact 之前
                        when { expression { !leanDevelop && !coordinatorScans && (env.LANGUAGE == 'go' || env.DO_DEP_SCAN == 'true') } }
                        steps {
                            script {
                                // NVD key 只供 OWASP Dependency-Check 使用；Go govulncheck 不應取得此 credential。
                                if (env.LANGUAGE == 'java' && env.BUILD_TOOL == 'maven' && env.PIPELINE_TRUST == 'trusted') {
                                    withCredentials([string(credentialsId: 'nvd-api-key', variable: 'NVD_API_KEY')]) {
                                        sh "bash .pipeline/scripts/common/dependency-check.sh"
                                    }
                                } else {
                                    candidateStage('Dependency Scan', 'bash .pipeline/scripts/common/dependency-check.sh')
                                }
                            }
                        }
                    }

                    stage('Package / Publish / Tag') {
                        when {
                            allOf {
                                expression { ciStages.archive }
                                expression { env.DO_PACKAGE == 'true' }
                            }
                        }
                        steps {
                            script {
                                if (env.DO_ARCHIVE_ARTIFACT_PUBLISH == 'true' && env.DO_ARCHIVE_GIT_TAG == 'true') {
                                    withCredentials([
                                        usernamePassword(credentialsId: githubReleaseCredentials,
                                            usernameVariable: 'GITHUB_CREDENTIALS_USR', passwordVariable: 'GITHUB_CREDENTIALS_PSW'),
                                        usernamePassword(credentialsId: nexusCredentials,
                                            usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW')
                                    ]) {
                                        sh "bash .pipeline/scripts/${env.LANGUAGE}/${env.LANGUAGE}-archive.sh"
                                    }
                                } else if (env.DO_ARCHIVE_ARTIFACT_PUBLISH == 'true') {
                                    withCredentials([usernamePassword(credentialsId: nexusCredentials,
                                        usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW')]) {
                                        sh "bash .pipeline/scripts/${env.LANGUAGE}/${env.LANGUAGE}-archive.sh"
                                    }
                                } else if (env.DO_ARCHIVE_GIT_TAG == 'true') {
                                    withCredentials([usernamePassword(credentialsId: githubReleaseCredentials,
                                        usernameVariable: 'GITHUB_CREDENTIALS_USR', passwordVariable: 'GITHUB_CREDENTIALS_PSW')]) {
                                        sh "bash .pipeline/scripts/${env.LANGUAGE}/${env.LANGUAGE}-archive.sh"
                                    }
                                } else {
                                    // 無發布副作用，或 PROD release 已延後；只在 workspace 打包。
                                    sh "bash .pipeline/scripts/${env.LANGUAGE}/${env.LANGUAGE}-archive.sh"
                                }
                            }
                        }
                    }

                }
            }

            // ── Continuous Delivery（持續交付）群組 ────────────────────────
            // 交付流程：容器化 → 推送至 registry → 健康驗證 → 部署
            // 各 stage 受「profile flag（cdStages）＋ branch 政策旗標（branch-policy.sh）」雙重把關
            // 政策旗標由 Detect stage 推導注入 env；此處只讀，不自帶 branch 判斷
            stage('Continuous Delivery（持續交付）') {
                stages {

                    stage('Docker Build') {
                        // cdStages.dockerBuild = false 時跳過（archive: false 時依賴推導自動關閉）
                        when {
                            allOf {
                                expression { cdStages.dockerBuild }
                                expression { env.DO_DOCKER_BUILD == 'true' }
                            }
                        }
                        steps {
                            script {
                                if (primaryImageEnabled) {
                                    sh 'bash .pipeline/scripts/cd.sh docker-build'
                                }
                                if (env.ADDITIONAL_IMAGES) {
                                    sh 'bash .pipeline/scripts/common/additional-images.sh build'
                                }
                            }
                        }
                    }

                    stage('Image Scan') {
                        // Trivy 掃描 Docker Build 產生的本地 image
                        // exit-code 由政策表 SCAN_EXIT_CODE 決定：main=0（warn only）；prod=1（HIGH/CRITICAL fail）
                        // cdStages.imageScan = false 時跳過（dockerBuild: false 時依賴推導自動關閉）
                        when {
                            allOf {
                                expression { cdStages.imageScan }
                                expression { env.DO_SCAN == 'true' }
                            }
                        }
                        steps {
                            withEnv(["TRIVY_RAW_REPORT_ENABLED=${trivyRawReportEnabled}"]) {
                                script {
                                    if (primaryImageEnabled) {
                                        candidateStage('Image Scan', 'bash .pipeline/scripts/cd.sh image-scan')
                                    }
                                    if (env.ADDITIONAL_IMAGES) {
                                        sh 'bash .pipeline/scripts/common/additional-images.sh scan'
                                    }
                                }
                            }
                        }
                        // Trivy JUnit XML 已移至 pipeline post.always 統一收集
                    }

                    stage('Harbor Push') {
                        when {
                            allOf {
                                // branch 政策（branch-policy.sh 推導）
                                expression { env.DO_PUSH == 'true' }
                                // profile / 專案微調 flag
                                expression { cdStages.harborPush }
                            }
                        }
                        steps {
                            // Harbor Robot Account 憑證透過 withCredentials 注入環境變數
                            // HARBOR_USER / HARBOR_PASS 由 cd.sh harbor_push_if_needed() 使用
                            withCredentials([usernamePassword(
                                credentialsId: harborCredentials,
                                usernameVariable: 'HARBOR_USER',
                                passwordVariable: 'HARBOR_PASS'
                            )]) {
                                script {
                                    if (primaryImageEnabled) {
                                        sh 'bash .pipeline/scripts/cd.sh harbor-push'
                                    }
                                    if (env.ADDITIONAL_IMAGES) {
                                        sh 'bash .pipeline/scripts/common/additional-images.sh push'
                                    }
                                }
                            }
                            // ── 把 image 參照帶出 workspace ──────────────────────────
                            // ⚠ 時序陷阱：post.always 的 cleanWs() 早於 post.success 執行，
                            //   故不可在 success{} 裡 readFile——workspace 那時已清空。
                            //   在 stage 內讀進 env（env 跨 cleanWs 存活）並存檔，收尾才有東西可印。
                            script {
                                if (primaryImageEnabled && fileExists('image-ref.txt')) {
                                    // ⚠ 用 readFile 自行解析，**不要用 readProperties**——後者屬
                                    //   pipeline-utility-steps plugin，本 Jenkins 未安裝，會拋
                                    //   NoSuchMethodError 讓整個 Harbor Push stage 變紅
                                    //   （2026-07-20 build #28 實證）。readFile 是內建步驟。
                                    def props = [:]
                                    readFile('image-ref.txt').split('\n').each { line ->
                                        int i = line.indexOf('=')
                                        if (i > 0) { props[line.substring(0, i).trim()] = line.substring(i + 1).trim() }
                                    }
                                    env.BUILT_IMAGE_REF = props['IMAGE_REF'] ?: ''
                                    env.BUILT_IMAGE_DIGEST = props['IMAGE_DIGEST'] ?: ''
                                    // 讓 build 列表一眼看到版本，不必點進 console
                                    currentBuild.description = env.BUILT_IMAGE_REF
                                    archiveArtifacts artifacts: 'image-ref.txt', allowEmptyArchive: true
                                    archiveArtifacts artifacts: 'image-ref-*.txt', allowEmptyArchive: true
                                    def extraRefs = additionalImages.collect { image ->
                                        def path = "image-ref-${image.name}.txt"
                                        if (!fileExists(path)) { return null }
                                        readFile(path).readLines().find { it.startsWith('IMAGE_REF=') }?.substring('IMAGE_REF='.length())
                                    }.findAll { it }
                                    env.BUILT_ADDITIONAL_IMAGE_REFS = extraRefs.join('\n')
                                } else if (primaryImageEnabled) {
                                    echo '[ciPipeline] image-ref.txt 不存在（未 push？），略過參照輸出'
                                }
                                if (!primaryImageEnabled && additionalImages) {
                                    def firstPath = "image-ref-${additionalImages[0].name}.txt"
                                    if (fileExists(firstPath)) {
                                        def firstProps = [:]
                                        readFile(firstPath).split('\n').each { line ->
                                            int i = line.indexOf('=')
                                            if (i > 0) { firstProps[line.substring(0, i).trim()] = line.substring(i + 1).trim() }
                                        }
                                        env.BUILT_IMAGE_REF = firstProps['IMAGE_REF'] ?: ''
                                        env.BUILT_IMAGE_DIGEST = firstProps['IMAGE_DIGEST'] ?: ''
                                        currentBuild.description = env.BUILT_IMAGE_REF
                                    }
                                    def extraRefs = additionalImages.collect { image ->
                                        def path = "image-ref-${image.name}.txt"
                                        if (!fileExists(path)) { return null }
                                        readFile(path).readLines().find { it.startsWith('IMAGE_REF=') }?.substring('IMAGE_REF='.length())
                                    }.findAll { it }
                                    env.BUILT_ADDITIONAL_IMAGE_REFS = extraRefs.join('\n')
                                    archiveArtifacts artifacts: 'image-ref-*.txt', allowEmptyArchive: false
                                }
                            }
                        }
                    }

                    stage('Harbor Vulnerability Report') {
                        when {
                            allOf {
                                expression { env.DO_PUSH == 'true' }
                                expression { cdStages.harborPush }
                                expression { cdStages.harborReport }
                                expression { harborScanReportEnabled }
                            }
                        }
                        steps {
                            script {
                                def refArgs = []
                                if (primaryImageEnabled) {
                                    refArgs << '--image-ref-file image-ref.txt'
                                }
                                additionalImages.each { image ->
                                    refArgs << "--image-ref-file image-ref-${image.name}.txt"
                                }
                                if (!refArgs) {
                                    echo '[ciPipeline] 沒有 pushed image，略過 Harbor vulnerability report'
                                } else {
                                    // Harbor 掃描是非同步工作。API/權限/timeout 問題標成 UNSTABLE，
                                    // 不抹掉前一個 stage 已成功 push 的 image；原始錯誤仍保留在 log。
                                    catchError(buildResult: 'UNSTABLE', stageResult: 'UNSTABLE') {
                                        timeout(time: harborScanTimeoutSeconds + 60, unit: 'SECONDS') {
                                            withCredentials([usernamePassword(
                                                credentialsId: harborScanCredentials,
                                                usernameVariable: 'HARBOR_USER',
                                                passwordVariable: 'HARBOR_PASS'
                                            )]) {
                                                withEnv([
                                                    "HARBOR_API_URL=${harborApiUrl}",
                                                ]) {
                                                    def insecureArg = harborApiInsecure ? '--insecure' : ''
                                                    candidateStage('Harbor Vulnerability Report', """python3 .pipeline/scripts/common/harbor-vulnerability-report.py scan \\
                                                        ${refArgs.join(' ')} \\
                                                        --output-dir reports/harbor-scan \\
                                                        --timeout ${harborScanTimeoutSeconds} ${insecureArg}""")
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    stage('Smoke Test') {
                        when {
                            allOf {
                                // Smoke Test 驗證的是已 push 的 image，故跟隨 DO_PUSH 政策
                                expression { env.DO_PUSH == 'true' }
                                // harborPush: false 時依賴推導自動關閉
                                expression { cdStages.smokeTest && !composeVerification }
                            }
                        }
                        steps {
                            // Harbor Push 後自動驗證 image 可正常啟動
                            // Java：起臨時容器輪詢 Actuator health，UP 才算通過
                            // Node / Python：空殼，尚未實作
                            sh 'bash .pipeline/scripts/smoke-test.sh'
                        }
                    }

                    stage('Runtime Image Verification') {
                        when {
                            allOf {
                                expression { composeVerification && !leanDevelop }
                                expression { env.DO_PUSH == 'true' && cdStages.harborPush }
                            }
                        }
                        steps {
                            sh 'python3 .pipeline/scripts/common/runtime-image-verify.py'
                            archiveArtifacts artifacts: 'reports/runtime-image.json', allowEmptyArchive: false
                        }
                    }

                    stage('Deployment Verification — k3s') {
                        when {
                            allOf {
                                expression { env.DO_DEPLOY == 'true' }
                                expression { cdStages.deploy }
                            }
                        }
                        steps {
                            script {
                                // 人工確認閘由政策表 DEPLOY_INPUT_GATE 決定（prod=true，防止誤觸）
                                if (env.DEPLOY_INPUT_GATE == 'true') {
                                    input message: "Deploy ${env.JOB_NAME} #${env.BUILD_NUMBER} to ${env.DEPLOY_NAMESPACE} namespace?",
                                          ok: "Deploy to ${env.DEPLOY_NAMESPACE}"
                                }
                            }
                            // KUBECONFIG 只授權 trusted lane 操作共用驗證池；Harbor Robot Account
                            // 僅建立目標 project 的 imagePullSecret，不把 Harbor admin 權限放入 k3d。
                            withCredentials([
                                file(credentialsId: 'k3s-kubeconfig', variable: 'KUBECONFIG'),
                                usernamePassword(credentialsId: harborCredentials,
                                    usernameVariable: 'HARBOR_USER', passwordVariable: 'HARBOR_PASS')
                            ]) {
                                script {
                                    try {
                                        sh 'bash .pipeline/scripts/cd.sh deploy'
                                    } finally {
                                        // cleanup 不得遮蔽 deploy 原始失敗；孤兒 namespace 另由全域 janitor 兜底。
                                        def cleanupStatus = sh(script: 'bash .pipeline/scripts/cd.sh cleanup', returnStatus: true)
                                        if (cleanupStatus != 0) {
                                            if (candidateMode) { error('Candidate verification cleanup failed; release is blocked') }
                                            echo "[k3d-pool] WARN: namespace cleanup failed (status=${cleanupStatus}); janitor will retry"
                                        }
                                    }
                                }
                            }
                        }
                    }

                    stage('Release Finalization — Artifact / Git Tag') {
                        when {
                            allOf {
                                expression { !candidateMode }
                                expression { !composeVerification || currentBuild.currentResult == 'SUCCESS' }
                                expression { env.DEFER_RELEASE_FINALIZATION == 'true' }
                                expression { env.DO_PROD_DEPLOY == 'true' }
                                expression { env.DO_GIT_TAG == 'true' }
                                expression { composeVerification || env.DO_K3S_VERIFY == 'true' }
                                expression { composeVerification || cdStages.deploy }
                            }
                        }
                        steps {
                            withCredentials([
                                usernamePassword(credentialsId: githubReleaseCredentials,
                                    usernameVariable: 'GITHUB_CREDENTIALS_USR', passwordVariable: 'GITHUB_CREDENTIALS_PSW'),
                                usernamePassword(credentialsId: nexusCredentials,
                                    usernameVariable: 'NEXUS_CRED_USR', passwordVariable: 'NEXUS_CRED_PSW')
                            ]) {
                                sh 'bash .pipeline/scripts/common/release-finalize.sh'
                            }
                            archiveArtifacts artifacts: '.pipeline/release-manifest.env', allowEmptyArchive: false
                        }
                    }

                }
            }

        }

        post {
            always {
                // ── Build 摘要（Shiba 與 Claude Code 均可快速掃描）─────────────
                echo "╔══════════════════════════════════════════════╗"
                echo "║  BUILD SUMMARY                               ║"
                echo "╠══════════════════════════════════════════════╣"
                echo "║  Job     : ${env.JOB_NAME}"
                echo "║  Build   : #${env.BUILD_NUMBER}"
                echo "║  Result  : ${currentBuild.currentResult}"
                echo "║  Duration: ${currentBuild.durationString}"
                echo "║  URL     : ${env.BUILD_URL}"
                echo "╚══════════════════════════════════════════════╝"

                // ── 報告保存（順序：archive → publishHTML → junit → cleanWs）──
                // archiveArtifacts 必須在 cleanWs 之前，否則檔案已被清除
                // allowEmptyArchive: true — 報告不存在時（無 secret scan）不 fail
                archiveArtifacts artifacts: 'gitleaks-report.json',
                                 allowEmptyArchive: true
                archiveArtifacts artifacts: 'trivy-results*.xml,trivy-results-raw*.json',
                                 allowEmptyArchive: true
                archiveArtifacts artifacts: 'reports/harbor-scan/**/*',
                                 allowEmptyArchive: true
                archiveArtifacts artifacts: '.pipeline/k3d-capacity-preflight.json',
                                 allowEmptyArchive: true
                archiveArtifacts artifacts: '.pipeline/ci-capacity*.json,.pipeline/ci-capacity*.jsonl,.pipeline/ci-capacity*.log',
                                 allowEmptyArchive: true
                script {
                    if (candidateMode) {
                        // A partial/failed collection cannot produce a release candidate.
                        sh 'PYTHONDONTWRITEBYTECODE=1 python3 .pipeline/scripts/common/release-candidate.py manifest'
                        archiveArtifacts artifacts: '.pipeline/candidate.json,.pipeline/candidate-artifact,.pipeline/candidate-stages/*,reports/junit/*.xml', allowEmptyArchive: false
                    }
                }

                // 語言中立 Coverage HTML 契約（#2）：各語言 test 腳本統一產至 reports/coverage/index.html
                // （Java=JaCoCo、Go=go tool cover）；coverage 檔位才產生，allowMissing 避免其他 branch fail
                // 同下方 OWASP 的理由：coverage 僅在 TEST_LEVEL=coverage 時產生，
                // 不存在時 publishHTML 會印紅色 ERROR（純噪音）。故先判存在再發佈。
                script {
                    if (fileExists('reports/coverage/index.html')) {
                        publishHTML(target: [
                            allowMissing          : true,
                            alwaysLinkToLastBuild : false,
                            keepAll               : true,
                            reportDir             : 'reports/coverage',
                            reportFiles           : 'index.html',
                            reportName            : 'Coverage Report'
                        ])
                    }
                }
                // OWASP Dependency-Check HTML。
                // ⚠ 只在報告真的存在時才發佈：allowMissing:true 雖不會讓 build 失敗，
                //   但 reportDir 不存在時 publishHTML 仍會印一行紅色
                //   「ERROR: Specified HTML directory '…/target' does not exist.」——
                //   Go/Node/Python 專案每次 build 都出現（它們沒有 target/，OWASP 走的是
                //   dependency-check-maven，僅 java/maven 適用）。那是純噪音，卻讓人誤以為
                //   掃描壞了，也會淹沒真正的錯誤（2026-07-20 稽核）。
                script {
                    if (fileExists('target/dependency-check-report.html')) {
                        publishHTML(target: [
                            allowMissing          : true,
                            alwaysLinkToLastBuild : false,
                            keepAll               : true,
                            reportDir             : 'target',
                            reportFiles           : 'dependency-check-report.html',
                            reportName            : 'OWASP Dependency-Check Report'
                        ])
                    }
                }
                script {
                    if (fileExists('reports/harbor-scan/index.html')) {
                        publishHTML(target: [
                            allowMissing          : true,
                            alwaysLinkToLastBuild : false,
                            keepAll               : true,
                            reportDir             : 'reports/harbor-scan',
                            reportFiles           : 'index.html',
                            reportName            : 'Harbor Vulnerability Report'
                        ])
                    }
                }
                // Trivy JUnit XML（main / prod branch 才產生，allowEmptyResults 避免其他 branch fail）
                script {
                  if (!candidateMode) {
                    junit allowEmptyResults: true, testResults: 'trivy-results*.xml'
                    // Harbor API 回收結果：HIGH/CRITICAL 轉成 failure 供 Test Result 與趨勢圖顯示。
                    junit allowEmptyResults: true, testResults: 'reports/harbor-scan/*-junit.xml'
                  }
                }

                // ── 交出「這次產出哪一顆 image」──────────────────────────────
                // 原本 ref 只散落在中段 stage 的 log（Tagging/Pushing/smoke/Deploy 各一次），
                // 收尾不重述 ⇒ 要換版的人得自己翻 log 拼五個欄位，實務上高頻出錯。
                //
                // 放在 always 而非 success：develop 的 Trivy 政策是 warn（SCAN_EXIT_CODE=0），
                // CVE 會進 JUnit XML 使 build 例行變 UNSTABLE——放 success{} 的話，
                // 最需要這個參照的日常 develop build 反而印不出來（2026-07-20 claude-project #87）。
                // BUILT_IMAGE_REF 只在 Harbor Push 成功後才有值，故此區塊本身即是「有推上去」的守衛。
                // env 由 stage 內讀入，不受下方 cleanWs() 影響。
                script {
                    if (env.BUILT_IMAGE_REF) {
                        echo """
╔══════════════════════════════════════════════════════════╗
║  BUILT IMAGE                                             ║
╠══════════════════════════════════════════════════════════╣
  ${env.BUILT_IMAGE_REF}
${env.BUILT_IMAGE_DIGEST ? "  digest: ${env.BUILT_IMAGE_DIGEST}" : ''}
  拉取：docker pull ${env.BUILT_IMAGE_REF}
  （此為 host 端可用的參照；Deploy stage 印的 host.docker.internal 形式是 k3s 視角，
    複製那個到 host 會因 insecure-registry 不匹配而失敗）
  完整產出物：${env.BUILD_URL}artifact/image-ref.txt
╚══════════════════════════════════════════════════════════╝"""
                    }
                    if (env.BUILT_ADDITIONAL_IMAGE_REFS) {
                        echo "ADDITIONAL BUILT IMAGES:\n${env.BUILT_ADDITIONAL_IMAGE_REFS}"
                    }
                }

                // ── Docker dangling image 清理（無 tag 殘留層，每次 build 後自動清除）──
                script {
                    // 共享 host Docker daemon 上的全域 prune 可能刪除其他專案的 dangling image。
                    // 預設保留既有專案行為；需要隔離的專案可明確關閉，改由 host janitor 管理。
                    def dockerPruneEnabled = config.containsKey('dockerPruneEnabled') ? config.dockerPruneEnabled : true
                    if (env.DO_IMAGE_BUILD == 'true' && dockerPruneEnabled) {
                        sh 'docker image prune -f'
                    }
                }

                cleanWs()
            }
            failure {
                // ── 失敗診斷提示（快速指引查錯方向）────────────────────────────
                echo "╔══════════════════════════════════════════════╗"
                echo "║  FAILURE DIAGNOSIS                           ║"
                echo "╠══════════════════════════════════════════════╣"
                echo "║  1. Stage View: 確認哪個 Stage 標紅          ║"
                echo "║  2. Console Log: 搜尋 [ERROR] 或 PIPELINE    ║"
                echo "║     ERROR 框線區塊                           ║"
                echo "║  3. 報告: Build Artifacts 下載各項報告       ║"
                echo "║  Console: ${env.BUILD_URL}console            ║"
                echo "╚══════════════════════════════════════════════╝"
            }
            unstable {
                echo "[BUILD UNSTABLE] 部分 Stage 回報警告，請檢查 Stage View 與 Test Results。"
            }
            success {
                echo "Pipeline SUCCESS — ${env.JOB_NAME} #${env.BUILD_NUMBER}"
            }
        }
    }
}


def loadDeliveryScripts(boolean compact) {
    // Shared Library scripts 在 Controller，Agent 無法直接存取
    // 用 libraryResource() 讀取後寫入 Agent workspace 的 .pipeline/
    //
    // 慣例載入（OCP）：新增語言＝LANGUAGES 加一個字串＋依慣例放好檔案
    //   scripts/{lang}/{lang}-{build,test,archive,smoke-test}.sh
    //   dockerfiles/Dockerfile-{lang}
    // 慣例之外的語言特例檔以 LANG_EXTRAS 收斂
    // 缺檔＝結構錯誤：libraryResource() 直接 fail，不靜默跳過
    def LANGUAGES   = compact ? ['go'] : ['go', 'java', 'node', 'python']
    def LANG_STEPS  = ['build', 'test', 'archive', 'smoke-test']
    def LANG_EXTRAS = [go: ['go-env.sh'], java: ['java-env.sh']]

    def resources = [
        'scripts/detect.sh',
        'scripts/ci.sh',
        'scripts/cd.sh',
        'scripts/smoke-test.sh',
        'scripts/common/error-handler.sh',
        'scripts/common/docker.sh',
        'scripts/common/additional-images.sh',
        'scripts/common/git-tag.sh',
        'scripts/common/version.sh',
        'scripts/common/branch-policy.sh',
        'scripts/common/nexus-upload.sh',
        'scripts/common/secret-scan.sh',
        'scripts/common/dependency-check.sh',
        'scripts/common/k3d-verify.sh',
        'scripts/common/k3d-capacity.py',
        'scripts/common/ci-capacity.py',
        'scripts/common/ci-builder-ensure.sh',
        'scripts/common/ci_builder_remote.py',
        'scripts/common/ci-builder.toml',
        'scripts/common/harbor-vulnerability-report.py',
        'scripts/common/release-finalize.sh',
        'scripts/common/release-candidate.py',
        'scripts/common/release-evidence.py',
        'scripts/common/release-gate.py',
        'scripts/common/xml_limits.py',
        'scripts/common/runtime-image-verify.py',
    ]
    for (lang in LANGUAGES) {
        for (step in LANG_STEPS) {
            resources << "scripts/${lang}/${lang}-${step}.sh".toString()
        }
        for (extra in (LANG_EXTRAS[lang] ?: [])) {
            resources << "scripts/${lang}/${extra}".toString()
        }
        resources << "dockerfiles/Dockerfile-${lang}".toString()
    }

    for (path in resources) {
        writeFile file: ".pipeline/${path}", text: libraryResource(path)
    }

    sh 'find .pipeline/scripts -name "*.sh" -exec chmod +x {} +'
}


def configureDeliveryEnvironment(Map config, Map mode) {
    def leanDevelop = mode.leanDevelop
    def composeVerification = mode.composeVerification
    def coordinatorScans = mode.coordinatorScans
    def candidateMode = mode.candidateMode
    def primaryImageEnabled = mode.primaryImageEnabled
    def additionalImages = mode.additionalImages
    def additionalImagesSpec = mode.additionalImagesSpec
    def appCapacityBuilder = mode.appCapacityBuilder
    env.PROJECT_MAIN_ENABLED = (config.containsKey('projectMainEnabled') ? config.projectMainEnabled : true).toString()
    // detect.sh：語言偵測；branch-policy.sh：branch 政策旗標（單一真相表）
    // 兩者皆以 KEY=VALUE 輸出，統一解析後注入 env，供 when 條件與下游腳本讀取
    def output = sh(
        script: 'bash .pipeline/scripts/detect.sh && bash .pipeline/scripts/common/branch-policy.sh',
        returnStdout: true
    ).trim()
    output.split('\n').each { line ->
        def parts = line.split('=', 2)
        if (parts.size() == 2) {
            env[parts[0].trim()] = parts[1].trim()
        }
    }
    // 專案參數只能收緊中央 policy，不能把 feature/hotfix/PR 的 false
    // 放寬為 true；避免 branch-controlled Jenkinsfile 取得發布憑證。
    if (config.containsKey('artifactPublishEnabled') && config.artifactPublishEnabled == false) {
        env.DO_ARTIFACT_PUBLISH = 'false'
    }
    if (config.containsKey('gitTagEnabled') && config.gitTagEnabled == false) {
        env.DO_GIT_TAG = 'false'
    }
    if (config.developGitTagEnabled == false && env.POLICY_NAME == 'develop') {
        env.DO_GIT_TAG = 'false'
    }
    if (leanDevelop) {
        // Develop proves source integration only. All publishing, scanners that
        // require release policy, Docker/Harbor/K3D and finalization run once on PROD.
        env.APP_DEVELOP_CI_TIMINGS = 'true'
        env.DO_DEP_SCAN = 'false'
        env.DO_ARTIFACT_PUBLISH = 'false'
        env.DO_GIT_TAG = 'false'
        env.DO_IMAGE_BUILD = 'false'
        env.DO_IMAGE_SCAN = 'false'
        env.DO_IMAGE_PUSH = 'false'
        env.DO_K3S_VERIFY = 'false'
        env.DO_RUNTIME_DEPLOY = 'false'
        env.DO_PROD_DEPLOY = 'false'
        env.DO_DOCKER_BUILD = 'false'
        env.DO_SCAN = 'false'
        env.DO_PUSH = 'false'
        env.DO_DEPLOY = 'false'
        env.DEPLOY_NAMESPACE = ''
    }

    // shiba 的 PROD release 必須等 strict scan、image 與 k3s verification
    // 全數通過後才發布 artifact/tag。其他專案預設維持既有時序。
    if (composeVerification) {
        env.DO_K3S_VERIFY = 'false'
        env.DO_DEPLOY = 'false'
    }
    if (coordinatorScans) { env.DO_DEP_SCAN = 'false' }
    env.RELEASE_CANDIDATE_MODE = coordinatorScans ? 'controlled-compose-v2' : 'controlled-candidate-v1'
    env.DEFER_RELEASE_FINALIZATION = (config.releaseFinalizeAfterVerification == true).toString()
    def deferThisRelease = env.DEFER_RELEASE_FINALIZATION == 'true' && env.DO_PROD_DEPLOY == 'true'
    env.DO_ARCHIVE_ARTIFACT_PUBLISH = (env.DO_ARTIFACT_PUBLISH == 'true' && !deferThisRelease).toString()
    env.DO_ARCHIVE_GIT_TAG = (env.DO_GIT_TAG == 'true' && !deferThisRelease).toString()
    if (candidateMode) {
        if (env.LANGUAGE != 'go' || !config.fastContractCommand || !primaryImageEnabled || additionalImages) {
            error('Controlled candidate requires the complete single Go App contract')
        }
        env.DO_ARCHIVE_ARTIFACT_PUBLISH = 'false'
        env.DO_ARCHIVE_GIT_TAG = 'false'
    }

    if (env.CHANGE_ID) {
        def forbidden = [
            DO_ARTIFACT_PUBLISH: env.DO_ARTIFACT_PUBLISH,
            DO_GIT_TAG: env.DO_GIT_TAG,
            DO_IMAGE_BUILD: env.DO_IMAGE_BUILD,
            DO_IMAGE_PUSH: env.DO_IMAGE_PUSH,
            DO_K3S_VERIFY: env.DO_K3S_VERIFY,
            DO_RUNTIME_DEPLOY: env.DO_RUNTIME_DEPLOY,
            DO_PROD_DEPLOY: env.DO_PROD_DEPLOY,
        ].findAll { key, value -> value == 'true' }
        if (forbidden) {
            error("PR policy invariant violated: ${forbidden.keySet().join(', ')}")
        }
    }

    // k3d 是跨專案共用的驗證池：每個 build 自動建立隔離 namespace，
    // Service 在套用前統一轉為 ClusterIP，再由 kubectl port-forward 驗證。
    // 因此不再要求各專案保留固定 NodePort，也不會發生跨專案撞 port。
    if (env.DO_DEPLOY == 'true') {
        // Detect 階段尚未載入 Archive 的 build.env，APP_NAME 不一定存在；
        // JOB_NAME 含 multibranch project/branch，可提供跨專案唯一性。
        def appSlug = (env.JOB_NAME ?: env.JOB_BASE_NAME ?: 'app').toLowerCase()
            .replaceAll('[^a-z0-9-]+', '-')
            .replaceAll('^-+|-+$', '')
        def buildSlug = (env.BUILD_NUMBER ?: '0').replaceAll('[^0-9]+', '') ?: '0'
        def shaSlug = (env.GIT_COMMIT ?: 'unknown').take(7).toLowerCase()
            .replaceAll('[^a-z0-9]+', '')
        def suffix = "-${buildSlug}-${shaSlug}"
        def prefix = "ci-${env.DEPLOY_NAMESPACE}-"
        def appLimit = Math.max(1, 63 - prefix.length() - suffix.length())
        env.CI_VERIFY_NAMESPACE = "${prefix}${appSlug.take(appLimit)}${suffix}"
        env.DEPLOY_ENV = env.DEPLOY_NAMESPACE
        env.NODE_PORT = ''
        if (config.containsKey('devNodePort') || config.containsKey('prodNodePort') || config.containsKey('deployTeardown')) {
            echo '[detect] devNodePort/prodNodePort/deployTeardown 已棄用；共用 K3D 驗證池改用 ClusterIP 與 finally 回收。'
        }
    }

    env.ADDITIONAL_IMAGES = additionalImagesSpec
    if (env.ADDITIONAL_IMAGES) {
        echo "[detect] Additional images: ${env.ADDITIONAL_IMAGES}"
    }

    // Pipeline verification 一律使用 ci-* 臨時 namespace，finally 會整個回收；
    // 既有 dev/prod 常駐 namespace 不在回收範圍，故不再需要專案 opt-in。
    env.DEPLOY_TEARDOWN = 'true'
    if (appCapacityBuilder && !leanDevelop) {
        env.CI_BUILDX_BUILDER = 'shiba-ci-components-buildkit'
        env.CI_BUILDX_PLATFORM = 'linux/arm64'
        // The existing Docker agent cache volume survives agent
        // replacement; builder metadata must use the same path.
        env.BUILDX_CONFIG = '/home/jenkins/.cache/shiba-ci-components-buildkit-buildx'
    }

    // 人工確認閘的專案級覆蓋（deployInputGate: false 可關掉 prod 那道 input）。
    // 適用情境：pod 部署本身不碰生產（只是驗證閘），真正動生產是管線之外
    // 的另一道人工步驟——此時管線內的 input 守的是一個不碰生產的步驟，
    // 只剩「發版時要坐等點按鈕」的摩擦。未宣告即沿用政策表預設（prod=true）。
    if (config.containsKey('deployInputGate')) {
        env.DEPLOY_INPUT_GATE = config.deployInputGate.toString()
    }

    // build tags 依部署環境注入（如 develop→devseed：dev 專屬 admin token）。
    // 專案未宣告 devBuildTags 即不帶 tag；prod／main 分支一律不帶（編譯期隔離）。
    if (env.DO_DEPLOY == 'true' && env.DEPLOY_NAMESPACE == 'dev' && config.devBuildTags) {
        env.GO_BUILD_TAGS = config.devBuildTags.toString()
    }

    echo "[detect] Language: ${env.LANGUAGE}, BuildTool: ${env.BUILD_TOOL}"
    echo "[detect] Policy: event=${env.PIPELINE_EVENT}, trust=${env.PIPELINE_TRUST}, package=${env.DO_PACKAGE}, publish=${env.DO_ARTIFACT_PUBLISH}, tag=${env.DO_GIT_TAG}, " +
         "image=${env.DO_IMAGE_BUILD}/${env.DO_IMAGE_PUSH}, k3s=${env.DO_K3S_VERIFY}, runtime=${env.DO_RUNTIME_DEPLOY}, prod=${env.DO_PROD_DEPLOY}, " +
         "env=${env.DEPLOY_NAMESPACE}, verify_ns=${env.CI_VERIFY_NAMESPACE ?: '(none)'}, TEST_LEVEL=${env.TEST_LEVEL}, GO_BUILD_TAGS=${env.GO_BUILD_TAGS ?: '(none)'}"
}
