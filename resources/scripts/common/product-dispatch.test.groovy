// No Jenkins client. Check the library and the independently installed owner together.
def loader = new GroovyClassLoader(getClass().classLoader)
def router = loader.parseClass(new File('src/shiba/source/ProductDispatch.groovy'))
def guard = loader.parseClass(new File(args[0]))
def fails = { Closure call ->
    try { call(); false } catch (IllegalArgumentException e) { true }
}
def names = [] as Set
guard.WORK.each { job, prefix ->
    def id = [job:job, build:3, queue:13L, branch:job.split('/')[1],
       source:job.startsWith('shiba-') ? 'shiba-receipt-recognition-github' : job.split('/')[0]+'-github',
       commit:'a'*40, library:'b'*40, script:'c'*64]
    def one = { purpose, task, digest ->
        String node=router.worker(id,purpose)
        assert names.add(node)
        def req=router.request(id,purpose,task)
        assert guard.accepts(req,node,node)
        assert !guard.accepts(req,node,'ci-image-builder')
        req+[node:node,worker:digest*64,run:'d'*32,tree:'e'*40,artifact:'f'*64,evidence:('123'+digest)*16,
             shared_engine:false, writer_credentials:false,withdrawn:true]
    }
    def build=one('compile-offline',14L,'1')
    def image=one('image-relay',15L,'2')+[manifest:'sha256:'+'4'*64, compiler_evidence:build.evidence]
    assert router.pair(id,build,image).release_authority==false
    for (wrong in [[shared_engine:true],[writer_credentials:true],[withdrawn:false],[job:'other/main'],
                   [worker:build.worker],[tree:'9'*40],[compiler_evidence:'2'*64],[manifest:'sha256:'+'0'*64],
                   [artifact:'8'*64],[run:'e'*32],[queue:7],[task:14L],[node:build.node],
                   [evidence:build.evidence],[library:'main'],[commit:'0'*40],[script:'5'*64],[extra:true]]) {
        assert fails { router.pair(id,build,image+wrong) }
    }
    for (bad in [[job:'claude-project/prod'],[job:'woof-woof-project/develop'],[job:'woof-woof-project/prod'],
                 [job:'shiba-go-ditch-api-project/prod'],[library:'main'],[branch:'feature'],[source:'other'],
                 [queue:-1],[script:'d'*63],[commit:'0'*40]]) {
        assert fails { router.worker(id+bad,'compile-offline') }
    }
    assert fails { router.worker(id,'sign') }
    assert fails { router.request(id,'compile-offline',13L) }
    assert fails { router.pair(id,image,build) }
}
assert names.size()==8
println '4 routes, 8 workers and cross-scope rejection PASS'
