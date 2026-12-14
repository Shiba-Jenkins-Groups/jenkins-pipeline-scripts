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
