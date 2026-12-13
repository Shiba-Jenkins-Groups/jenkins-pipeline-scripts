import shiba.source.AppSourceWindow

def call(String commit, Closure body) {
    String nonce=AppSourceWindow.begin(currentBuild.rawBuild,commit)
    try {
        timeout(time:70,unit:'MINUTES') { body() }
    } finally {
        AppSourceWindow.close(currentBuild.rawBuild,nonce)
        timeout(time:3,unit:'MINUTES') {
            waitUntil(initialRecurrencePeriod:2000, quiet:true) {
                AppSourceWindow.finish(currentBuild.rawBuild,nonce)
            }
        }
    }
}
