def call() {

    pipeline {
        agent {
            label 'shiba-maint-infra'
        }

        triggers { cron('H 3 * * 1') }

        options {
            skipDefaultCheckout(true)
            timestamps()
            buildDiscarder(logRotator(numToKeepStr: '30'))
            disableConcurrentBuilds()
            timeout(time: 45, unit: 'MINUTES')
        }

        stages {
            stage('Load Scripts') {
                steps {
                    script {
                        // 同 ciPipeline 慣例：Shared Library resources 在 Controller，
                        // Agent 無法直接存取，需 libraryResource() 讀出後寫入 workspace
                        writeFile file: '.pipeline/scripts/common/infra-scan.sh',
                                  text: libraryResource('scripts/common/maintenance-infra.sh')
                        sh 'chmod +x .pipeline/scripts/common/infra-scan.sh'
                    }
                }
            }

            stage('Infra Scan') {
                steps {
                    script {
                        if (sh(script: 'bash .pipeline/scripts/common/infra-scan.sh reports/infra-scan', returnStatus: true)) {
                            unstable('One or more infrastructure reports are unavailable')
                        }
                    }
                }
            }
        }

        post {
            always {
                // 報告路徑契約化（同 #2）：發布者只認 reports/ 下的產出
                junit allowEmptyResults: true, testResults: 'reports/infra-scan/*.xml'
                archiveArtifacts artifacts: 'reports/infra-scan/*.xml',
                                 allowEmptyArchive: true, fingerprint: false
            }
        }
    }
}
