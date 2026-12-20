"""Prepare private one-use mounts inside the original managed operator lease."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile


LIB = "e60ad3440a81b5ea5a4320c7b460e910e2ab21c8"
UPSTREAM = "de6139fa02c429009034a99a56d89e5126832c34"
COMMON = {f"release-{name}.py" for name in (
    "omlx-owner-delivery", "nexus-evidence", "host-approval-delivery", "deploy", "promotion", "gate"
)} | {"xml_limits.py"}
INPUTS = {
    "delivery": {"deployment-request.json", "release-authorization.json", "nexus-delivery-evidence.json", "evidence.json"},
    "activation": {"delivery.json", "plan.json", "activation-request.json"},
}
TRUST = dict(delivery="owner-delivery.json", activation="owner-signing-public.der")


def need(value):
    if not value:
        raise ValueError("invalid issuer workspace")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def private(path):
    meta = path.lstat()
    need(path.resolve(strict=True) == path and stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid()
         and stat.S_IMODE(meta.st_mode) == 0o700)
    return meta


def write(folder, name, data):
    need(name == Path(name).name and type(data) is bytes and 0 < len(data) <= 4 << 20)
    with os.fdopen(os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), 0o400)
        os.fsync(f.fileno())


def reserve(parent, op):
    """The durable host reservation survives a lost worker, launch or signature."""
    private(parent)
    role = op["role"]
    need(role in INPUTS and op["library"] == LIB and op["operation_id"] == op["request_sha256"][:32])
    slot = parent / role
    slot.mkdir(mode=0o700)
    write(slot, "reserved.json", encode(op))
    out = slot / "output"
    out.mkdir(mode=0o700)
    for path in (slot, parent):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return out


@contextmanager
def stage(parent, op, admission, inputs, trust, code, script_pins, *, archive=None):
    """Caller authenticates the pins, archive snapshot, credentials ACL and queue first.

    The OCI is a single nested read-only file. Only the output folder survives.
    The caller must withdraw and verify deletion of the worker before exit.
    """
    role = op["role"]
    need(role in INPUTS and op["mode"] == "normal" and role == admission["role"]
         and sha(encode(admission)) == op["admission_sha256"]
         and set(inputs) == INPUTS[role] and set(code) == set(script_pins) == COMMON | {"issue.py"}
         and {k:sha(data) for k,data in code.items()} == script_pins)
    if role == "delivery":
        need(sha(inputs["deployment-request.json"]) == op["request_sha256"]
             and sha(trust) == "66ee05bed786f52b540bb37103dbf0eaae2c88b652702077afafcf79abb329f2")
        meta = archive.lstat()
        need(stat.S_ISREG(meta.st_mode) and archive.resolve(strict=True) == archive and meta.st_nlink == 1
             and stat.S_IMODE(meta.st_mode) == 0o400 and meta.st_uid == os.getuid()
             and 0 < meta.st_size <= 512 << 20 and archive.name == "app.tar")
    else:
        need(archive is None and len(trust) == 44 and trust[:12] == bytes.fromhex("302a300506032b6570032100")
             and sha(trust[12:]) == "8bc49ad1a0e6e66f10d91e3065400125b30a189f2eb6274056c559a2c99e0643"
             and sha(inputs["delivery.json"]) == op["delivery_sha256"]
             and sha(inputs["plan.json"]) == op["plan_sha256"])
    out = reserve(parent, op)
    original = private(out)
    scratch = Path(tempfile.mkdtemp(dir=parent, prefix=role+"-"))
    mounts = {"/opt/shiba": (scratch/"code",False), "/run/shiba/input": (scratch/"input",False),
              "/run/shiba/trust": (scratch/"trust",False), "/run/shiba/output": (out,True)}
    for name, records in {
        "code":code, "input":dict(inputs, **{"admission.json":encode(admission)}),
        "trust":{"operation.json":encode(op), TRUST[role]:trust}
    }.items():
        directory = scratch/name
        directory.mkdir(mode=0o700)
        for file, data in records.items():
            write(directory,file,data)
    if archive is not None:
        # Docker may not create a nested target below an already read-only parent.
        write(scratch/"input","app.tar",b"unmounted")
        mounts["/run/shiba/input/app.tar"] = (archive,False)
    # Retain staging on uncertainty. Never remove data under an active worker.
    yield mounts
    need(os.path.samestat(private(out), original))
    for name in ("code","input","trust"):
        directory = scratch/name
        private(directory)
        for path in directory.iterdir():
            st = path.lstat()
            need(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode)==0o400 and st.st_uid==os.getuid() and st.st_nlink==1)
            path.unlink()
        directory.rmdir()
    scratch.rmdir()
