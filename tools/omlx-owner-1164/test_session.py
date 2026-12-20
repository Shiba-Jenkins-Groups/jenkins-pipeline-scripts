"""Only synthetic participants. Never opens a client, creates a real node or reads a secret."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import importlib.util
import json
import subprocess
import tempfile
import time
import unittest


def load(name):
    path=Path(__file__).with_name(name+".py")
    spec=importlib.util.spec_from_file_location(name,path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


s,w,i,m=map(load,("session","worker","issue","workspace"))
H="a"*64


class Test(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name).resolve()
        self.role="activation"
        self.admission=dict(role=self.role,node=w.name(self.role),job=i.JOBS[self.role],coordinator_queue_id=7,
                            queue_id=101,task_id=109,build=1,coordinator_build=316,coordinator_job=i.COORD,executor=0)
        self.op=dict(role=self.role,request_sha256=H,operation_id=H[:32],library=m.LIB,source=i.SOURCE,
                     admission_sha256=s.sha(s.encoded(self.admission)),mode="normal",plan_sha256=H,scope="shiba-prod-owner-1.1.64",
                     delivery_sha256=s.sha(b"synthetic"),expires_at=(datetime.now(timezone.utc)+timedelta(minutes=2)).isoformat())
        self.history=[]
        self.network=Mock()
        self.agent=Mock()
        self.agent.poll.return_value=None
        self.status="SUCCESS"
        def http(url):
            if "computer" in url:
                identity=self.admission["node"]
                return dict(displayName=identity,assignedLabels=[dict(name=identity)],numExecutors=1,offline=False)
            return dict(number=1,queueId=101,building=False,result=self.status)
        def post(client,action):
            self.history.append(action)
            return dict(admission=self.admission,status="complete" if action=="state" else action,proof="readback")
        def form(registration,pin,role,action,**kw):
            return action,dict(run=kw["outer"]["run"],build=1,queue=kw["child_queue"],task=kw["task"],
                               worker=kw["worker"],lease=kw["lease"],guard="f"*64)
        auth=dict(issued_at=datetime.now(timezone.utc).isoformat(),
                  expires_at=(datetime.now(timezone.utc)+timedelta(seconds=90)).isoformat())
        self.params=dict(node=NS(form=form,verify_reply=lambda reply,*a,**kw:reply),
                         worker=NS(start_agent=lambda *a:self.agent,reap=w.reap),workers=NS(queue=NS(_post=post),b=NS(document=lambda v:v)),
                         network=self.network,worker_id="5"*64,client=NS(get=http),registration=dict(library=m.UPSTREAM,source=i.SOURCE),
                         registration_pin=H,operator="fixture",outer=dict(run="e"*32,queue=7,expires=int(time.time()*1000)+70000),
                         lease=H,expires=int(time.time()*1000)+60000,admission=self.admission,operation=self.op,
                         output=self.folder,reader=None,authorization=auth,upstream=dict(issuer=m.LIB,coordinator=m.UPSTREAM),
                         accept=lambda raw,body:True)

    def test_finish(self):
        with patch.object(s,"proof",return_value=(b"fixture",{})):
            self.assertEqual(s.transact(**self.params),"readback")
        self.assertEqual(self.history,["bind","readback","open","arm","state","finish"])
        self.agent.wait.assert_called_once_with(timeout=15)

    def test_lost_bind_retracts_original_lease_only(self):
        node=self.params["node"]
        node.verify_reply=Mock(side_effect=node.verify_reply)
        post=self.params["workers"].queue._post
        def lose(client,phase):
            result=post(client,phase)
            if phase=="bind":
                self.params["outer"]["run"]="0"*32
                raise ValueError("lost bind")
            return result
        self.params["workers"].queue._post=lose
        with self.assertRaisesRegex(ValueError,"lost bind"):
            s.transact(**self.params)
        self.assertEqual(self.history,["bind","withdraw"])
        check=node.verify_reply.call_args
        self.assertEqual(check.args[-1],"withdraw")
        self.assertEqual(check.kwargs["outer"]["run"],"e"*32)
        self.assertEqual((check.kwargs["worker"],check.kwargs["child_queue"],check.kwargs["task"],
                          check.kwargs["lease"],check.kwargs["operator"]),("5"*64,101,109,H,"fixture"))
        self.agent.wait.assert_not_called()

    def test_different_lease_cannot_bind_or_withdraw(self):
        node=self.params["node"]
        original=node.form
        for phase in ("bind","withdraw"):
            def drift(*args,**kw):
                action,identity=original(*args,**kw)
                if action==phase:
                    identity["lease"]="b"*64
                return action,identity
            node.form=drift
            with self.assertRaises(ValueError):
                s.transact(**self.params)
            self.assertFalse(self.history)

    def test_lost_withdraw_reaps_agent(self):
        self.status="FAILURE"
        self.agent.wait.side_effect=[subprocess.TimeoutExpired("fixture",15),subprocess.TimeoutExpired("fixture",5),0]
        post=self.params["workers"].queue._post
        def fail(client,phase):
            result=post(client,phase)
            if phase=="withdraw":
                raise ValueError("unknown withdrawal")
            return result
        self.params["workers"].queue._post=fail
        with self.assertRaisesRegex(ValueError,"unknown withdrawal"):
            s.transact(**self.params)
        self.assertEqual(self.history,["bind","readback","open","arm","state","withdraw"])
        self.agent.terminate.assert_called_once()
        self.agent.kill.assert_called_once()
        self.assertEqual([c.kwargs["timeout"] for c in self.agent.wait.call_args_list],[15,5,5])

    def test_unsubmitted_finish_still_withdraws(self):
        node=self.params["node"]
        original=node.form
        def reject(*args,**kw):
            action,identity=original(*args,**kw)
            if action=="finish":
                raise ValueError("local failure")
            return action,identity
        node.form=reject
        with patch.object(s,"proof",return_value=(b"fixture",{})), self.assertRaisesRegex(ValueError,"local failure"):
            s.transact(**self.params)
        self.assertEqual(self.history[-1],"withdraw")
        self.assertNotIn("finish",self.history)
        self.agent.wait.assert_called_once()

    def test_ambiguous_finish(self):
        post=self.params["workers"].queue._post
        def fail(*args):
            result=post(*args)
            if args[1]=="finish":
                raise ValueError("unknown outcome")
            return result
        self.params["workers"].queue._post=fail
        with patch.object(s,"proof",return_value=(b"fixture",{})), self.assertRaises(ValueError):
            s.transact(**self.params)
        self.assertEqual(self.history,["bind","readback","open","arm","state","finish"])
        self.agent.wait.assert_called_once_with(timeout=15)

    def test_shorter_signed_activation_term(self):
        auth=self.params["authorization"]
        body={k:self.op[k] for k in ("operation_id","scope","plan_sha256")}
        body.update(auth,kind="shiba/native-owner-offline-activation/v1",authorization_sha256=s.sha(s.encoded(auth)),
                    rollback_execution_authorized=False)
        reader=NS(ACTIVATION=H,signed=lambda raw,pin:body)
        claim={k:self.op[k] for k in ("role","operation_id","request_sha256","admission_sha256")}
        def record():
            claim["message_sha256"]=s.sha(s.encoded(body))
            for file,raw in (("claim.json",s.encoded(claim)),("envelope.json",b"synthetic")):
                (self.folder/file).write_bytes(raw)
                (self.folder/file).chmod(0o600)
        record()
        self.assertEqual(s.proof(reader,self.folder,self.op,auth),(b"synthetic",body))
        body["expires_at"]=self.op["expires_at"]
        record()
        with self.assertRaises(ValueError):
            s.proof(reader,self.folder,self.op,auth)

    def test_lease_must_fit_activation_term(self):
        for seconds in (-1,30,180):
            self.params["authorization"]["expires_at"]=(datetime.now(timezone.utc)+timedelta(seconds=seconds)).isoformat()
            with self.assertRaises(ValueError):
                s.transact(**self.params)
            self.assertFalse(self.history)
        self.assertEqual(s.cutoff(dict(self.op,role="delivery"),None),datetime.fromisoformat(self.op["expires_at"]))

    def test_uncertain_run(self):
        for value in ("FAILURE","UNSTABLE",None):
            self.history=[]
            self.status=value
            with self.assertRaises(ValueError):
                s.transact(**self.params)
            self.assertEqual(self.history[-1],"withdraw")
            self.assertNotIn("finish",self.history)

    def test_install_denied_and_output_change(self):
        for decision,second in [(False,b"fixture"),(True,b"changed")]:
            self.history=[]
            self.params["accept"]=lambda *args:decision
            with patch.object(s,"proof",side_effect=[(b"fixture",{}),(second,{})]), self.assertRaises(ValueError):
                s.transact(**self.params)
            self.assertEqual(self.history[-1],"withdraw")
            self.assertNotIn("finish",self.history)

    def test_expiry_and_other_library(self):
        for changes in (dict(expires=1),dict(upstream=dict(issuer="x",coordinator=m.UPSTREAM))):
            with self.assertRaises(ValueError):
                s.transact(**dict(self.params,**changes))
        self.assertFalse(self.history)

    def test_staging(self):
        pub=bytes.fromhex("302a300506032b65700321002e74cb88b4faec52bdae1bdf350aa6c17132202f76c509f70e229b3d89531c17")
        code={k:k.encode() for k in m.COMMON|{"issue.py"}}
        inputs={k:b"synthetic" for k in m.INPUTS[self.role]}
        self.op["plan_sha256"]=s.sha(inputs["plan.json"])
        args=(self.folder,self.op,self.admission,inputs,pub,code,{k:s.sha(v) for k,v in code.items()})
        with m.stage(*args) as mounts:
            self.assertEqual([k for k,(_,write) in mounts.items() if write],["/run/shiba/output"])
            worker=NS(_options=lambda items:list(items))
            self.assertEqual(set(w.options(mounts,self.role,worker)),set(mounts))
            with self.assertRaises(ValueError):
                w.options(mounts,"delivery",worker)
            with self.assertRaises(ValueError):
                w.options(dict(mounts,**{"/opt/shiba":(mounts["/opt/shiba"][0],True)}),self.role,worker)
            with self.assertRaises(FileExistsError):
                m.reserve(self.folder,self.op)
        self.assertEqual(list(self.folder.iterdir()),[self.folder/self.role])
        self.assertTrue((self.folder/self.role/"reserved.json").is_file())

    def test_check_worker(self):
        view=dict(HostConfig=dict(ReadonlyRootfs=True,Privileged=False,CapDrop=["ALL"],SecurityOpt=["no-new-privileges"],
            RestartPolicy=dict(Name="no"),Dns=["127.0.0.1"]),Image=w.AGENT,State=dict(Running=True),
            Config=dict(User="1000:1000"),NetworkSettings=dict(Networks=dict(lane=dict(NetworkID=H,IPAddress="10.1.2.3"))),
            Mounts=[dict(Type="bind",RW=False,Propagation="rprivate",Destination="/opt/shiba",Source="/fixture")])
        args=(self.role,{"/opt/shiba":(Path("/fixture"),False)},dict(lane=(H,"10.1.2.0/28")))
        self.assertEqual(w.check(view,*args),"10.1.2.3")
        for edit in (dict(CapAdd=["ALL"]),dict(PidMode="host"),dict(Dns=[]),dict(Privileged=True),dict(ReadonlyRootfs=False)):
            with self.assertRaises(ValueError):
                w.check(dict(view,HostConfig=dict(view["HostConfig"],**edit)),*args)
        for source in ("/run/desktop/mnt/host/fixture","/host_mnt/fixture"):
            view["Mounts"][0]["Source"]=source
            self.assertEqual(w.check(view,*args),"10.1.2.3")
        view["Mounts"][0]["Source"]="/run/desktop/mnt/host/host_mnt/fixture"
        with self.assertRaises(ValueError):
            w.check(view,*args)
        view["Mounts"][0]["Source"]="/fixture"
        view["Mounts"][0]["RW"]=True
        with self.assertRaises(ValueError):
            w.check(view,*args)


if __name__=="__main__":
    unittest.main()
