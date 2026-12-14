import shiba.source.ProductDispatch
import shiba.source.ProductInbox

// The service admits only the installed script digest. No job parameter
// selects a credential, a worker program, a delivery method or a node.
def call(Map config) {
    timeout(time:90,unit:'MINUTES') {
        def context = ProductInbox.begin(currentBuild.rawBuild)
        Map id = context.identity
        if (env.CHANGE_ID || env.TAG_NAME || env.BRANCH_NAME!=id.branch ||
                env.JOB_NAME!=id.job || currentBuild.number!=id.build ||
                config.harborCredentials!='harbor-robot-'+id.job.split('/')[0]) {
            error('Unexpected product branch or delivery identity')
        }
        Map compile,relay
        stage('Build, test and dependency scan') {
            compile=isolated(context,'compile-offline')
        }
        stage('Image handoff and verification') {
            relay=isolated(context,'image-relay')
        }
        stage('Verify managed delivery') {
            Map pair=ProductInbox.pair(currentBuild.rawBuild,context,compile,relay)
            deliver(pair)
            Map result
            waitUntil(initialRecurrencePeriod:1000,quiet:true) {
                result=ProductInbox.completion(pair)
                result!=null
            }
            if (result.status=='UNSTABLE') unstable('Managed delivery reported warnings')
            echo "Verified manifest ${result.manifest}"
        }
    }
}

// No checkout or product-supplied command runs with any of these bindings.
// The stop/inspect path for the provider does not enter this step.
private void deliver(Map pair) {
    Map id=pair.checked.identity
    String project=id.job.split('/')[0]
    String label=ProductInbox.deliveryName(id)
    String git=id.branch=='prod' ? 'github-release-writer' : 'github-credentials'
    node(label) {
        String work='/home/jenkins/agent/product'
        ProductInbox.delivering(currentBuild.rawBuild,pair,env.NODE_NAME)
        dir(work) {
            def tools=['error-handler.sh','git-tag.sh','nexus-upload.sh','release-finalize.sh',
                       'harbor-vulnerability-report.py']
            if (id.job=='claude-project/develop') {
                tools+=['k3d-capacity.py','k3d-verify.sh','docker.sh']
            }
            for (int i=0;i<tools.size();i++) {
                writeFile file:'common/'+tools[i],text:libraryResource('scripts/common/'+tools[i])
            }
            withEnv(['PRODUCT_RUN='+pair.run,'PRODUCT_DIGEST='+pair.checked.manifest,
                     'WORKSPACE='+work,'GIT_COMMIT='+id.commit,'PRODUCT_LIBRARY='+id.library,
                     'TMPDIR='+work+'/tmp','HOME='+work]) {
                sh 'umask 077; /usr/bin/python3 -IB entry.py prepare'
                if (id.job=='claude-project/develop') {
                    ProductInbox.delivering(currentBuild.rawBuild,pair,env.NODE_NAME)
                    withCredentials([file(credentialsId:'k3s-kubeconfig',variable:'KUBECONFIG')]) {
                        sh '/usr/bin/python3 -IB entry.py capacity'
                    }
                }
                ProductInbox.delivering(currentBuild.rawBuild,pair,env.NODE_NAME)
                withCredentials([usernamePassword(credentialsId:'harbor-robot-'+project,
                       usernameVariable:'HARBOR_USER',passwordVariable:'HARBOR_PASS')]) {
                    sh '/usr/bin/python3 -IB entry.py registry'
                }
                archiveArtifacts artifacts:'image-ref.txt,reports/harbor-scan/*,input/trivy.json,input/owasp.*',allowEmptyArchive:false
                if (id.job=='claude-project/develop') {
                    ProductInbox.delivering(currentBuild.rawBuild,pair,env.NODE_NAME)
                    withCredentials([file(credentialsId:'k3s-kubeconfig',variable:'KUBECONFIG'),
                         usernamePassword(credentialsId:'harbor-robot-claude-project',
                              usernameVariable:'HARBOR_USER',passwordVariable:'HARBOR_PASS')]) {
                        sh '/usr/bin/python3 -IB entry.py verify-dev'
                    }
                }
                ProductInbox.delivering(currentBuild.rawBuild,pair,env.NODE_NAME)
                withCredentials([usernamePassword(credentialsId:git, usernameVariable:'GITHUB_CREDENTIALS_USR',
                        passwordVariable:'GITHUB_CREDENTIALS_PSW'),usernamePassword(credentialsId:'nexus-ci-deploy',
                        usernameVariable:'NEXUS_CRED_USR',passwordVariable:'NEXUS_CRED_PSW')]) {
                    sh '/usr/bin/python3 -IB entry.py publish'
                }
                archiveArtifacts artifacts:'.pipeline/*manifest.env,delivery.json',allowEmptyArchive:false
            }
        }
    }
}

private Map isolated(Map context,String purpose) {
    Map request
    node(ProductDispatch.worker(context.identity,purpose)) {
        request=ProductInbox.reservation(context,purpose,env.NODE_NAME)
        sh(label:purpose,script:'''#!/bin/sh
set -eu
umask 077
test "$(id -u)" = 1000
test "$(id -g)" = 1000
test ! -e /var/run/docker.sock
test ! -e /run/containerd/containerd.sock
test -z "${DOCKER_HOST:-}"
test -z "${SSH_AUTH_SOCK:-}"
cd /home/jenkins/agent/product
test -f entry.py
test ! -L entry.py
exec /usr/bin/env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/jenkins/agent/product TMPDIR=/tmp LC_ALL=C /usr/bin/python3 -IB entry.py
''')
    }
    Map receipt
    waitUntil(initialRecurrencePeriod:1000,quiet:true) {
        receipt=ProductInbox.withdrawn(context,request)
        receipt!=null
    }
    receipt
}
