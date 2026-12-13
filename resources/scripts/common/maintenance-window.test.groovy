// Offline: java -cp <Jenkins core, winstone and plugin JARs> groovy.ui.GroovyMain <this script> <repo>
import com.cloudbees.groovy.cps.CpsTransformer
import groovy.json.JsonOutput
import groovy.json.JsonSlurperClassic
import org.codehaus.groovy.control.CompilerConfiguration
import java.nio.file.Files
import java.security.MessageDigest

def root = new File(args[0])
def tmp = Files.createTempDirectory('maintenance-window-').toFile().canonicalFile
int rejected = 0
def reject = { Closure action ->
    try {
        action()
        assert false : 'invalid request accepted'
    } catch (IllegalStateException ex) {
        assert ex.message.startsWith('Maintenance worker: ')
        rejected++
    }
}
def roles = ['shiba-macos-scan':'macos', 'infra-security-scan':'infra',
             'harbor-vulnerability-sync':'harbor', 'k3d-pool-maintenance':'k3d']
def pin = 'a'*40
def script = "@Library('jenkins-pipeline@" + pin + "') _\nwithMaintenanceWorker { example() } // 驗證\n"
def digest = { String text -> MessageDigest.getInstance('SHA-256').digest(text.getBytes('UTF-8')).encodeHex().toString() }
def library = [name:'jenkins-pipeline',trusted:true,version:pin]
def actions = [[libraries:[library]]]
try {
    [false,true].each { cps ->
        def config = new CompilerConfiguration()
        if (cps) config.addCompilationCustomizers(new CpsTransformer())
        def loader = new GroovyClassLoader(this.class.classLoader,config)
        loader.parseClass(new File(root,'src/shiba/maintenance/MaintenanceWindow.groovy'))
        assert loader.parseClass(new File(root,'vars/withMaintenanceWorker.groovy')).name == 'withMaintenanceWorker'
        def guard = loader.loadClass('shiba.maintenance.MaintenanceWindow')
        def request = loader.loadClass('shiba.maintenance.MaintenanceRequest')
        assert guard.ROLES == roles
        def idle = [online:false,connected:false,connecting:false,idle:true]
        assert guard.drained(idle) && !guard.drained(null)
        [[online:true],[connected:true],[connecting:true],[idle:false]].each { changed ->
            assert !guard.drained(idle + changed)
        }
        roles.each { job, role ->
            def dir = new File(tmp,role)
            assert dir.mkdir()
            def file = new File(dir,'binding.json')
            def b = [schema:'maintenance/v1',job:job,library:pin,script:digest(script),enabled:true]
            def set = { Map changes -> file.setText(JsonOutput.toJson(b + changes),'UTF-8') }
            reject { guard.profile(dir,job) }
            [[job:'folder/'+job],[library:'main'],[library:pin+'1'],[script:pin],[script:1],
             [enabled:false],[enabled:'true'],[schema:'other'],[extra:true]].each { altered ->
                set(altered)
                reject { guard.profile(dir,job) }
            }
            set([:])
            assert guard.profile(dir,job) == b
            reject { guard.profile(dir,'another') }
            guard.verifyScript(b,script,actions)
            reject { guard.verifyScript(b,script.trim(),actions) }
            def floating = script.replace(pin,'main')
            reject { guard.verifyScript(b + [script:digest(floating)],floating,actions) }
            [[],actions + actions,[[libraries:[]]],[[libraries:[library,library]]],
                [[libraries:[library + [trusted:false]]]],[[libraries:[library + [name:'other']]]],
                [[libraries:[library + [version:'b'*40]]]]].each { altered ->
                reject { guard.verifyScript(b,script,altered) }
            }
            long before = System.currentTimeMillis().intdiv(1000L)
            def r = request.newInstance(dir,b,14,9876543210L)
            def competing = request.newInstance(dir,b,15,9876543211L)
            def read = { new JsonSlurperClassic().parseText(r.active.getText('UTF-8')) }
            r.start()
            def initial = read()
            assert initial == [schema:b.schema,job:job,library:pin,script:b.script,build:14,queue:9876543210L,
                               task:0,id:r.id,expires:r.expires,phase:'working']
            assert r.id ==~ /[0-9a-f]{32}/ && r.id != competing.id
            assert r.expires >= before + 3600L && r.expires <= System.currentTimeMillis().intdiv(1000L) + 3600L
            assert !r.allows(0L)
            reject { competing.start() }
            reject { r.claim(0L) }
            r.claim(9876543222L)
            assert read() == initial + [task:9876543222L]
            assert r.allows(9876543222L) && !r.allows(9876543223L)
            reject { r.claim(9876543223L) }
            set([library:'b'*40])
            assert !r.allows(9876543222L)
            set([:])
            r.active.setText(JsonOutput.toJson(initial),'UTF-8')
            assert !r.allows(9876543222L)
            reject { r.close() }
            r.active.setText(r.json(),'UTF-8')
            r.close()
            assert read() == initial + [task:9876543222L,phase:'closing']
            assert !r.allows(9876543222L)
            reject { competing.start() }
            assert (dir.list() as Set) == (['binding.json','active.json'] as Set)
            assert r.active.delete()
            competing.start()
            competing.close()
            assert read().task == 0 && read().phase == 'closing' && read().id == competing.id
            assert dir.deleteDir()
        }
    }
} finally {
    assert tmp.deleteDir() && !tmp.exists()
}
println "PASS maintenance window: four roles, plain + CPS, $rejected expected rejections, request lifecycle and cleanup"
