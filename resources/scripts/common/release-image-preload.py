#!/usr/bin/env python3
"""Optional signed Owner preloading. No deploy, rebuild, database or runtime mutation."""
import argparse
import base64
from contextlib import closing
import datetime as dt
import fcntl
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
import urllib.parse

spec = importlib.util.spec_from_file_location("owner_deploy", Path(__file__).with_name("release-deploy.py"))
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)
require, control, gate = owner.require, owner.control, owner.gate


class LocalEngine(http.client.HTTPConnection):
    """Use only a local Unix endpoint, never a URL, proxy, or Docker credential store."""
    def __init__(self, endpoint):
        super().__init__("localhost", timeout=120)
        require(endpoint.startswith("unix:///"), "local Docker socket required")
        self.path = Path(endpoint[7:]).resolve(strict=True)
        require(stat.S_ISSOCK(self.path.stat().st_mode), "Docker endpoint is not a socket")

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def engine_request(engine, method, path, status, headers=None):
    engine.request(method, path, headers=headers or {})
    response = engine.getresponse()
    require(response.status in status, "unexpected local engine response")
    body = response.read(4 * 1024 * 1024 + 1)
    require(len(body) <= 4 * 1024 * 1024, "oversized local engine response")
    return response.status, body


def ensure_image(request, engine_id, user, password):
    endpoint = owner.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
    with closing(LocalEngine(endpoint)) as engine:
        version = json.loads(engine_request(engine, "GET", "/version", {200})[1])["ApiVersion"]
        require(re.fullmatch(r"1\.[0-9]{2,3}", version), "invalid Docker API version")
        prefix = "/v" + version
        def check_engine():
            info = json.loads(engine_request(engine, "GET", prefix + "/info", {200})[1])
            require(info["ID"] == engine_id and engine_id, "preload Docker engine mismatch")
        check_engine()
        image = request["image"]
        code, _ = engine_request(engine, "GET", prefix + "/images/" + image + "/json", {200, 404})
        if code == 200:
            return "reused"
        require(user and password, "missing Harbor pull credentials")
        auth = {"username": user, "password": password, "serveraddress": "localhost:9290"}
        header = base64.urlsafe_b64encode(gate.canonical(auth)).decode("ascii")
        query = urllib.parse.urlencode({"fromImage": image.split("@")[0], "tag": request["digest"]})
        check_engine()
        _, stream = engine_request(engine, "POST", prefix + "/images/create?" + query, {200},
                                   {"X-Registry-Auth": header})
        events = [json.loads(x) for x in stream.splitlines() if x.strip()]
        require(events and all(isinstance(x, dict) and "error" not in x and "errorDetail" not in x
                               for x in events), "Harbor digest preload failed")
        check_engine()
        return "pulled"


def preload(signed, key, runtime, state, engine_id, revision, output, user, password):
    def current():
        return owner.request_identity(signed, key, dt.datetime.now(dt.timezone.utc))
    request = current()
    require(sys.platform == "darwin" and runtime.is_absolute() and runtime.resolve() == runtime
            and runtime.is_dir(), "preload requires fixed macOS owner")
    require(request["schema_version"] == 2 and ("recovery" not in request or "retry_136" in request) and "mode" not in request
            and request["library_revision"] == revision and gate.SHA.fullmatch(revision)
            and request["deployment_script_revision"] == request["commit"], "unauthorized preload route")
    require(engine_id and owner.run(["docker", "info", "--format", "{{.ID}}"]) == engine_id,
            "preload Docker engine mismatch")
    # Use the existing lifecycle and state locks. No database file is opened.
    with os.fdopen(os.open(runtime / "data/locks/prod.lock", os.O_RDWR | os.O_NOFOLLOW), "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with state.lock(create_missing=False):
            if "retry_136" in request:
                failed = owner.failed_recovery_identity(request, key)
                require(state.exists(request["commit"]) and failed["target_engine_id"] == engine_id
                        and gate.canonical(state.read(request["commit"])) ==
                        gate.canonical(request["recovery"]["failed_receipt"]), "prior claim changed")
            else:
                require(not state.exists(request["commit"]), "deployment already claimed")
            require(not output.exists() and not output.is_symlink(), "preload evidence already exists")
            def prior():
                target = owner.target_container(owner.containers(), runtime)
                return owner.retained_image(target, runtime, state, key, engine_id)
            old = prior()
            if "retry_136" in request:
                require(old["container_id"] == failed["previous_container_id"] and
                        old["image_id"] == failed["previous_image_id"], "prior runtime changed after #136")
            current()
            action = ensure_image(request, engine_id, user, password)
            candidate = owner.image_identity(request)
            require(gate.DIGEST.fullmatch(candidate) and candidate != old["image_id"],
                    "invalid or already active candidate")
            require(old == prior(), "prior runtime changed during preload")
            current()
            proof = dict(schema_version=1, kind="owner-image-preload", status="SUCCESS",
                         product=gate.PRODUCT, action=action, target_engine_id=engine_id,
                         library_revision=revision, image=request["image"], image_id=candidate,
                         request_sha256=hashlib.sha256(gate.canonical(signed)).hexdigest(),
                         previous=old, verified_at=dt.datetime.now(dt.timezone.utc).isoformat())
            with output.open("xb") as stream:
                stream.write(gate.canonical(control.sign(proof, key)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("request", "key-file", "runtime-root", "state-directory", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("docker-engine-id", "library-revision"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    user = os.environ.pop("PRELOAD_HARBOR_USER", "")
    password = os.environ.pop("PRELOAD_HARBOR_PASSWORD", "")
    try:
        preload(json.loads(args.request.read_bytes()), args.key_file.read_bytes(), args.runtime_root,
                control.State(args.state_directory), args.docker_engine_id, args.library_revision,
                args.output, user, password)
    except Exception as exc:
        print("BLOCKED: " + (str(exc) if isinstance(exc, gate.InvalidEvidence) else "owner image preload failed"),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
