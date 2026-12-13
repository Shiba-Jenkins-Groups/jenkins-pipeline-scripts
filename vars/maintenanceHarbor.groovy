def call() {
    Map config = [:]
    // Job 在動態 Agent 容器內執行，localhost 並不是 Harbor 所在的 Docker host。
    def harborUrl = config.get('harborUrl', 'http://reports-only:9290')
    def insecure = config.get('insecure', false)
    def targets = (config.targets instanceof List) ? config.targets : [
        [project: 'claude-project',                    credentialsId: 'harbor-robot-claude-project'],
        [project: 'woof-woof-project',                 credentialsId: 'harbor-robot-woof-woof-project'],
        [project: 'shiba-go-ditch-api-project',        credentialsId: 'harbor-robot-shiba-go-ditch-api-project'],
        [project: 'shiba-go-ditch-recognition-project', credentialsId: 'harbor-robot-shiba-go-ditch-recognition-project'],
    ]

    pipeline {
        agent { label 'shiba-maint-harbor' }

        triggers { cron('H 5 * * *') }

        options {
            skipDefaultCheckout(true)
            timestamps()
            disableConcurrentBuilds()
            buildDiscarder(logRotator(numToKeepStr: '30'))
            timeout(time: 45, unit: 'MINUTES')
        }

        stages {
            stage('Load Script') {
                steps {
                    writeFile file: '.pipeline/scripts/common/harbor-vulnerability-report.py',
                              text: libraryResource('scripts/common/harbor-vulnerability-report.py')
                    sh 'chmod +x .pipeline/scripts/common/harbor-vulnerability-report.py'
                }
            }

            stage('Sync Harbor Reports') {
                steps {
                    script {
                        def insecureArg = insecure ? '--insecure' : ''
                        targets.each { target ->
                            def safeProject = target.project.replaceAll('[^a-zA-Z0-9_.-]', '-')
                            withCredentials([usernamePassword(
                                credentialsId: target.credentialsId,
                                usernameVariable: 'HARBOR_USER',
                                passwordVariable: 'HARBOR_PASS'
                            )]) {
                                sh """python3 .pipeline/scripts/common/harbor-vulnerability-report.py sync \\
                                    --harbor-url '${harborUrl.replace("'", "'\\''")}' \\
                                    --project '${target.project.replace("'", "'\\''")}' \\
                                    --output-dir 'reports/harbor-sync/${safeProject}' ${insecureArg}"""
                            }
                        }
                    }
                }
            }
        }

        post {
            always {
                archiveArtifacts artifacts: 'reports/harbor-sync/**/*', allowEmptyArchive: true
                junit allowEmptyResults: true, testResults: 'reports/harbor-sync/**/*-junit.xml'
                script {
                    targets.each { target ->
                        def safeProject = target.project.replaceAll('[^a-zA-Z0-9_.-]', '-')
                        def reportDir = "reports/harbor-sync/${safeProject}"
                        if (fileExists("${reportDir}/index.html")) {
                            publishHTML(target: [
                                allowMissing: true,
                                alwaysLinkToLastBuild: false,
                                keepAll: true,
                                reportDir: reportDir,
                                reportFiles: 'index.html',
                                reportName: "Harbor Vulnerabilities — ${target.project}"
                            ])
                        }
                    }
                }
                cleanWs()
            }
        }
    }
}
