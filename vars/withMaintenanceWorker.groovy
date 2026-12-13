import shiba.maintenance.MaintenanceWindow

def call(Closure body) {
    String id = MaintenanceWindow.begin(currentBuild.rawBuild)
    try {
        timeout(time:55, unit:'MINUTES') { body() }
    } finally {
        MaintenanceWindow.close(currentBuild.rawBuild, id)
        timeout(time:3, unit:'MINUTES') {
            waitUntil(initialRecurrencePeriod:2000, quiet:true) {
                MaintenanceWindow.finish(currentBuild.rawBuild, id)
            }
        }
    }
}
