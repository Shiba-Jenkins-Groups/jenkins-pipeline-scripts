// No Jenkins client. Check the library and the independently installed owner together.
def loader = new GroovyClassLoader(getClass().classLoader)
def router = loader.parseClass(new File('src/shiba/source/ProductDispatch.groovy'))
loader.parseClass(new File('src/shiba/source/ProductInbox.groovy'))
def inbox = loader.loadClass('shiba.source.ProductInbox')
loader.parseClass(new File('vars/restrictedProductPipeline.groovy'))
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
    def checked=router.pair(id,build,image)
    assert inbox.deliveryName(id)==prefix+'-delivery'
    assert names.add(inbox.deliveryName(id))
    assert checked.release_authority==false
    def pending=[binding:'7'*64,run:build.run,checked:checked]
    def gates=['secret_scan','build','tests','dependency_scan','artifact','image_scan','harbor_push',
               'harbor_report','smoke','nexus','tag']
    if (job.startsWith('claude-project/')) gates.add('owasp')
    if (job=='claude-project/main') gates.add('coverage')
    if (job=='claude-project/develop') gates+=['k3s_verify','k3s_cleanup']
    if (job.startsWith('shiba-')) gates+=['govulncheck','fast_contract','runtime_verification','finalization']
    def done=[request:pending,status:'SUCCESS',receipts:gates.collectEntries{[(it):'e'*64]}]
    assert inbox.validateCompletion(pending,done).manifest==image.manifest
    for (key in gates) {
        def bad=done+[receipts:done.receipts.findAll{k,v->k!=key}]
        try { inbox.validateCompletion(pending,bad); assert false } catch (IllegalStateException ignored) {}
    }
    try { inbox.validateCompletion(pending,done+[request:[:]]); assert false } catch (IllegalStateException ignored) {}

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
assert names.size()==12
println '4 routes, 8 isolated workers, 4 delivery roles and cross-scope rejection PASS'
