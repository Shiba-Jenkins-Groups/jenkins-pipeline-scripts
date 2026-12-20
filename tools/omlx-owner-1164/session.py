"""One Jenkins issuer reservation inside the signed operator's closed window.

Both managed job completion and verification of its exact original outputs
are required. A failed or ambiguous operation has no retry or resume path.
"""
import datetime as dt
import hashlib
import json
import os
import stat
import time


def need(ok):
    if not ok:
        raise ValueError("unconfirmed Shiba issuer session")


def encoded(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def cutoff(operation, auth):
    end=dt.datetime.fromisoformat(operation["expires_at"])
    need(end.utcoffset()==dt.timedelta())
    if operation["role"]=="delivery":
        need(auth is None)
        return end
    need(operation["role"]=="activation" and type(auth) is dict)
    start=dt.datetime.fromisoformat(auth["issued_at"])
    expiry=dt.datetime.fromisoformat(auth["expires_at"])
    need(start.utcoffset()==expiry.utcoffset()==dt.timedelta()
         and start<=dt.datetime.now(dt.timezone.utc)<expiry<=end)
    return expiry


def read(root, name):
    path = root/name
    meta = path.lstat()
    need(path.resolve(strict=True)==path and meta.st_uid==os.getuid() and meta.st_nlink==1
         and stat.S_ISREG(meta.st_mode) and stat.S_IMODE(meta.st_mode)==0o600 and 0<meta.st_size<=65536)
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        need(os.path.samestat(meta,os.fstat(f.fileno())))
        raw=f.read(65537)
        need(len(raw)==meta.st_size and os.path.samestat(meta,path.lstat()))
    return raw


def proof(reader, root, operation, auth):
    """Verify a worker output with the same pinned public roots used by the deployment job."""
    need({p.name for p in root.iterdir()}=={"claim.json","envelope.json"})
    role=operation["role"]
    raw=read(root,"envelope.json")
    need(role in ("delivery","activation"))
    body=reader.signed(raw,reader.DELIVERY if role=="delivery" else reader.ACTIVATION)
    claim={k:operation[k] for k in ("role","operation_id","request_sha256","admission_sha256")}
    claim["message_sha256"]=sha(encoded(body))
    need(read(root,"claim.json")==encoded(claim) and body["rollback_execution_authorized"] is False)
    if role=="delivery":
        need(auth is None and body["kind"]=="shiba/native-owner-offline-delivery/v1"
             and body["source"]==reader.SOURCE and body["prod_build"]==274
             and body["version"]==reader.VERSION and body["environment"]=="prod"
             and body["activation_authorized"] is False and body["scope"]=="artifact-delivery-only"
             and body["product"]=="shiba-go-ditch-api-project" and encoded(body["issuer"])==encoded(dict(
                job="shiba-release-automation/shiba-host-approval-sign-only/omlx-owner-1164",
                build=1,coordinator_build=316,library_revision=operation["library"],mode="normal",
                request_sha256=operation["request_sha256"],review_sha256=operation["review_sha256"])))
    else:
        fields={k:operation[k] for k in ("operation_id","scope","plan_sha256")}
        expected=dict(fields,kind="shiba/native-owner-offline-activation/v1",authorization_sha256=sha(encoded(auth)),
                      issued_at=auth["issued_at"],expires_at=auth["expires_at"],rollback_execution_authorized=False)
        need(encoded(body)==encoded(expected))
    now=dt.datetime.now(dt.timezone.utc)
    need(dt.datetime.fromisoformat(body["issued_at"])<=now<cutoff(operation,auth))
    return raw, body


def transact(*, node, worker, workers, network, worker_id, client, registration, registration_pin, operator,
             outer, lease, expires, admission, operation, output, reader, authorization, upstream, accept):
    """The managed caller owns upstream checks, claim storage and the install barrier.

    accept verifies the complete authenticated chain. During activation it
    returns only after the locked installer has confirmed the new Owner and
    sealed fallback. No effect is triggered from an untrusted file or CLI.
    """
    # Capture caller-owned records before any operation can alter their identity.
    registration,outer,admission,operation,authorization=json.loads(encoded(
        [registration,outer,admission,operation,authorization]))
    role=admission["role"]
    need(operation["role"]==role and sha(encoded(admission))==operation["admission_sha256"]
         and admission["coordinator_queue_id"]==outer["queue"] and role in ("delivery","activation")
         and operation["library"]==upstream["issuer"] and registration["library"]==upstream["coordinator"]
         and registration["source"]==operation["source"] and not any(output.iterdir()))
    args=dict(outer=outer,child_queue=admission["queue_id"],task=admission["task_id"],
              worker=worker_id,lease=lease,expires=expires)
    need(type(expires) is int and 0<expires-int(time.time()*1000)<=300000 and expires<=outer["expires"]
         and expires<=int(cutoff(operation,authorization).timestamp()*1000))
    # Pre-render the one matching withdrawal before bind. The controller checks the
    # original operator and all IDs under its queue lock, including on a lost reply.
    withdraw,identity=node.form(registration,registration_pin,role,"withdraw",**args)
    expected=dict(run=outer["run"],build=1,queue=args["child_queue"],task=args["task"],
                  worker=worker_id,lease=lease,guard=identity["guard"])
    need(encoded(identity)==encoded(expected))
    binding=False
    concluding=False

    def check():
        need(int(time.time()*1000)<expires)

    def call(action, **extras):
        nonlocal binding,concluding
        scope={**args,**extras}
        if action=="withdraw":
            need(binding and not concluding)
            script=withdraw
        else:
            script,current=node.form(registration,registration_pin,role,action,**scope)
            need(encoded(current)==encoded(expected))
            check()
            if action=="bind":
                binding=True
            elif action=="finish":
                concluding=True
        reply=workers.queue._post(client,script)
        row=node.verify_reply(reply,registration,registration_pin,role,action,operator=operator,**scope)
        need(encoded(row["admission"])==encoded(admission))
        return row

    agent=None
    network.validate()
    try:
        call("bind")
        call("readback")
        network.validate()
        call("open")
        agent=worker.start_agent(network,workers,client,role,worker_id)
        url="/computer/"+admission["node"]+"/api/json?tree=displayName,numExecutors,assignedLabels[name],offline"
        deadline=time.monotonic()+45
        while True:
            check()
            need(time.monotonic()<deadline and agent.poll() is None)
            view=workers.b.document(client.get(url))
            need(view["displayName"]==admission["node"] and view["assignedLabels"]==[dict(name=admission["node"])]
                 and type(view["numExecutors"]) is int and view["numExecutors"]==1 and type(view["offline"]) is bool)
            if not view["offline"]:
                break
            time.sleep(2)
        network.validate()
        call("arm")
        while True:
            need(agent.poll() is None)
            state=call("state")["status"]
            if state=="complete":
                break
            time.sleep(3)
        # A placeholder finishing precedes the Jenkins Run reaching a terminal state.
        deadline=time.monotonic()+30
        while True:
            check()
            need(time.monotonic()<deadline and agent.poll() is None)
            location="/job/"+admission["job"].replace("/","/job/")+"/1/api/json?tree=number,queueId,building,result"
            job=workers.b.document(client.get(location))
            need(job["number"]==1 and job["queueId"]==args["child_queue"] and type(job["building"]) is bool)
            if job["building"] is False:
                need(job["result"]=="SUCCESS")
                break
            time.sleep(2)
        network.validate()
        raw,payload=proof(reader,output,operation,authorization)
        check()
        need(accept(raw,payload) is True)
        need(proof(reader,output,operation,authorization)[0]==raw)
        check()
        result=call("finish",receipt_sha256=sha(raw))
        return result["proof"]
    finally:
        # Unknown finish cannot be repeated. No second bind or release.
        try:
            if binding and not concluding:
                call("withdraw")
        finally:
            if agent is not None:
                worker.reap(agent)
