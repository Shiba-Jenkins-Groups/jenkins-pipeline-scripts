"""Dedicated signing workers. Called only during the signed Shiba release lease.

No CLI, credential access, trigger, activation or deployment. The outer owner
must authorize the phase, witness the original queue and verify both outputs.
"""
from contextlib import contextmanager, ExitStack
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import subprocess
from xml.etree import ElementTree as ET


ROLES = ("delivery", "activation")
LABEL = "shiba.native-owner.1164"
AGENT = "sha256:0f07089e323348a464bdd4dc9914329a9628c32a4663307019edbbb2ff568446"
RELAY = "sha256:7db22640b020292f56a05da2a1ccdf7d44c1f321b71444ffca55192dae23f664"
WORKERS = "d85e81925f5ffe70d9f8a29d51a9d6d9b8fb29082e0ea7f0cd497078e2cb0bac"


def need(ok):
    if not ok:
        raise ValueError("invalid signing worker")


def name(role):
    need(role in ROLES)
    return "shiba-omlx-owner-"+role+"-1164"


def options(mounts, role, workers):
    # Keep the existing durable-task workspace in tmpfs. Never persist remoting data.
    archive = "/run/shiba/input/app.tar"
    names = {"/opt/shiba","/run/shiba/input","/run/shiba/trust","/run/shiba/output"}
    need(role in ROLES and set(mounts) == names | ({archive} if role == "delivery" else set()))
    folders = {}
    for target,(path,write) in mounts.items():
        need(write is (target == "/run/shiba/output") and path.resolve(strict=True) == path
             and path.stat().st_uid == os.getuid() and not any(c in str(path) for c in ',\n\r"'))
        if target == archive:
            need(path.is_file() and path.name=="app.tar" and path.stat().st_mode & 0o777 == 0o400)
        else:
            need(path.is_dir() and path.stat().st_mode & 0o777 == 0o700)
            folders[target] = (path, write)
    roots = [p for p,_ in mounts.values()]
    need(len(set(roots))==len(roots) and not any(a in b.parents for a in roots for b in roots))
    result = workers._options(folders)
    if role=="delivery":
        result += ["--mount","type=bind,source="+str(mounts[archive][0])+",target="+archive+",readonly"]
    return result


def check(config, role, mounts, networks, *, relay=False):
    meta = config["HostConfig"]
    need(role in ROLES and config["Image"]==(RELAY if relay else AGENT)
         and config["Config"]["User"]==("65532:65532" if relay else "1000:1000")
         and config["State"]["Running"] is True and meta["ReadonlyRootfs"] is True and meta["Privileged"] is False
         and meta["CapDrop"]==["ALL"] and meta["RestartPolicy"]["Name"]=="no"
         and meta["SecurityOpt"] in (["no-new-privileges"], ["no-new-privileges:true"])
         and not any(meta.get(k) for k in ("PortBindings","CapAdd","Devices","DeviceRequests","VolumesFrom",
                                           "Links","Binds","ExtraHosts","PidMode","UTSMode"))
         and (relay or meta["Dns"]==["127.0.0.1"]))
    nets = config["NetworkSettings"]["Networks"]
    need(set(nets)==set(networks))
    for key,(ident,cidr) in networks.items():
        need(nets[key]["NetworkID"]==ident and ipaddress.IPv4Address(nets[key]["IPAddress"]) in ipaddress.ip_network(cidr))
    expected = {} if relay else mounts
    actual = config["Mounts"]
    need(len(actual)==len(expected) and {p["Destination"] for p in actual}==set(expected))
    for entry in actual:
        path, write = expected[entry["Destination"]]
        source = entry["Source"]
        for prefix in ("/run/desktop/mnt/host", "/host_mnt"):
            if source.startswith(prefix + "/"):
                source = source[len(prefix):]
                break
        need(entry["Type"]=="bind" and entry["RW"] is write and entry["Propagation"]=="rprivate" and source==str(path))
    return nets[next(iter(networks))]["IPAddress"]


@contextmanager
def physical(workers, run, role, mounts, *, authorized_images):
    """Only one phase after candidate/transfer withdrawal. Original network ACL and no SCM relay."""
    node = name(role)
    need(authorized_images=={"worker":AGENT,"relay":RELAY} and re.fullmatch("[a-f0-9]{32}",run)
         and hashlib.sha256(Path(workers.__file__).read_bytes()).hexdigest()==WORKERS
         and workers.host.AGENT==AGENT and workers.host.RELAY==RELAY)
    workers.queue.reader._pinned(workers.SOURCE/"host.py",workers.HOST)
    template = workers.queue.reader._pinned(workers.SOURCE/"relay.conf.in",workers.CONF)
    probe = workers.queue.reader._pinned(workers.SOURCE/"probe.py",workers.PROBE)
    args = options(mounts,role,workers)
    lane,uplink = workers.worker_lanes(run,"transfer")
    host = workers.host

    class Network(host.Network):
        def info(self, kind, key):
            obj = workers.b.document(self.call(kind,"inspect",self.ids[kind,key]))[0]
            labels = obj["Config"]["Labels"] if kind=="container" else obj["Labels"]
            need(obj["Id"]==self.ids[kind,key] and labels.get(LABEL)==self.nonce)
            return obj

        def verify(self, key, lanes):
            targets = {self.nets[l]:(self.ids["network",l],host.subnet(run,l)) for l in lanes}
            return check(self.info("container",key),role,mounts,targets,relay=key!=role)

        def validate(self):
            for key in (lane,uplink):
                meta = self.info("network",key)
                need(meta["Name"]==self.nets[key] and meta["Driver"]=="bridge" and not meta["EnableIPv6"]
                     and meta["Internal"] is (key==lane) and meta["IPAM"]["Config"][0]["Subnet"]==host.subnet(run,key)
                     and (key!=lane or meta["Options"]["com.docker.network.bridge.gateway_mode_ipv4"]=="isolated"))
            self.verify(role,[lane])
            self.verify(proxy,[lane,uplink])
            self.members(lane,[role,proxy])
            self.members(uplink,[proxy])

    with ExitStack() as stack:
        network = Network(stack,run)
        network.tag = LABEL+"="+run
        network.cleaned()
        network.bridge(lane)
        network.bridge(uplink)
        proxy = role+"-relay"
        relay = network.container(proxy,uplink,RELAY,["--user","65532:65532","--pids-limit","64"],
            "sh","-ec","until test -f /tmp/ready; do sleep 0.25; done; exec nginx -c /tmp/relay.conf -g 'daemon off;'")
        outside = network.verify(proxy,[uplink])
        network.call("network","connect","--alias","remoting-only",network.nets[lane],relay)
        private = network.verify(proxy,[lane,uplink])
        conf = template.replace(b"__SCM_ONLY__",b"").replace(b"__PRIVATE_IP__",private.encode()).replace(b"__NODE__",node.encode())
        network.call("exec","-i",relay,"sh","-ec",
                     "umask 077; cat > /tmp/relay.conf; nginx -t -q -c /tmp/relay.conf; touch /tmp/ready",data=conf)
        network.call("exec",relay,"sh","-ec","until test -s /tmp/nginx.pid; do sleep 0.1; done",timeout=10)
        worker = network.container(role,lane,AGENT,args,"sleep","infinity")
        network.validate()
        proof = workers.b.document(network.call("exec","-i",worker,"/usr/bin/python3","-IB","-",role,outside,
                                               "192.0.2.3","unused",data=probe))
        need(proof["login"]==200 and proof["git_read"] is False and not proof["public_dns"] and not proof["github"]
             and len(proof["blocked"])==10 and len(proof["network_denials"])==4)
        yield network,worker


def reap(agent):
    """Bound the wait for this lease's local remoting subprocess only."""
    try:
        agent.wait(timeout=15)
    except subprocess.TimeoutExpired:
        agent.terminate()
        try:
            agent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            agent.kill()
            agent.wait(timeout=5)


def start_agent(network, workers, client, role, worker):
    """Only after exact-node bind, readback and open. Never put secrets in argv or logs."""
    node = name(role)
    network.validate()
    need(network.ids["container",role] == worker)
    raw = client.get("/computer/"+node+"/jenkins-agent.jnlp")
    need(type(raw) is bytes and 0<len(raw)<=131072 and not re.search(rb"<!|\x00",raw))
    doc = ET.fromstring(raw)
    items = doc.findall("application-desc/argument")
    need(doc.tag=="jnlp" and len(doc.findall(".//application-desc"))==1 and len(items)>=2
         and not list(items[0]) and not list(items[1]) and items[1].text==node and workers.x.hex_id(items[0].text))
    bootstrap = "import os\nos.umask(0o077)\n"+workers.queue.PIPE
    command = network.command+["exec","-i",worker,"/usr/bin/python3","-IB","-c",bootstrap,
             "java","-Djava.io.tmpdir=/home/jenkins/.jenkins","-jar","/usr/share/jenkins/agent.jar",
             "-url","http://remoting-only:8080/","-webSocket","-name",node,"-workDir",workers.WORK,
             "-secret","@/dev/stdin","-noReconnect"]
    agent = subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                             env=workers.host.ENV)
    try:
        with agent.stdin as stream:
            need(stream.write(items[0].text.encode("ascii"))==64)
    except BaseException:
        reap(agent)
        raise
    return agent
