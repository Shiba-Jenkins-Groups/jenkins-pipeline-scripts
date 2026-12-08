"""Bounded XML parsing for release evidence and Jenkins routing checks."""
import importlib.util
import json
import os
from pathlib import Path
import resource
from subprocess import DEVNULL, PIPE, TimeoutExpired, run as run_parser
import sys

JUNIT_BYTES = 2 * 1024 * 1024
BRANCH_XML_BYTES = 64 * 1024
OWNER_XML_BYTES = 1024 * 1024
CPU_SECONDS = (2, 3)
WALL_SECONDS = 5
ROUTES = {
    "candidate-junit": (JUNIT_BYTES, "release-candidate.py", "_junit_failures"),
    "gate-junit": (JUNIT_BYTES, "release-gate.py", "_junit_failures"),
    "prod-routing": (BRANCH_XML_BYTES, "release-evidence.py", "_prod_routing"),
    "owner-routing": (OWNER_XML_BYTES, "release-evidence.py", "_owner_library_routing"),
}


def read_limited(stream, limit, error_type=ValueError):
    raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise error_type(f"XML exceeds the {limit}-byte input limit")
    return raw


def read_file(path, limit, error_type=ValueError):
    if not path.is_file():
        raise error_type("XML evidence must be a regular file")
    with path.open("rb") as stream:
        return read_limited(stream, limit, error_type)


def validate(kind, raw, error_type=ValueError, *args):
    limit, _, _ = ROUTES[kind]
    if not isinstance(raw, (str, bytes)):
        raise error_type("XML input must be bytes or text")
    if len(raw) > limit:
        raise error_type(f"XML exceeds the {limit}-byte input limit")
    representation = "text" if isinstance(raw, str) else "bytes"
    if representation == "text":
        try:
            raw = raw.encode("utf-8")
        except UnicodeEncodeError:
            raise error_type("XML contains invalid text") from None
        if len(raw) > limit:
            raise error_type(f"XML exceeds the {limit}-byte input limit")
    command = [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), kind, representation, *args]
    try:
        result = run_parser(
            command, input=raw, stdout=PIPE, stderr=DEVNULL, timeout=WALL_SECONDS,
            env={"PATH": os.defpath, "LC_ALL": "C"},
        )
    except TimeoutExpired:
        raise error_type("XML parsing exceeded the wall-clock limit") from None
    except OSError:
        raise error_type("XML parser could not start") from None
    if result.returncode < 0:
        raise error_type("XML parser was stopped by a resource limit")
    if result.returncode:
        raise error_type("XML syntax or evidence checks failed")
    try:
        value = json.loads(result.stdout)
    except ValueError:
        raise error_type("XML parser returned an invalid result") from None
    if kind in {"candidate-junit", "gate-junit"}:
        if type(value) is not int or value < 0:
            raise error_type("XML parser returned an invalid result")
    elif value is not None:
        raise error_type("XML parser returned an invalid result")
    return value


def worker(kind, representation, args):
    inherited = resource.getrlimit(resource.RLIMIT_CPU)
    limits = tuple(cap if current == resource.RLIM_INFINITY else min(cap, current)
                   for cap, current in zip(CPU_SECONDS, inherited))
    resource.setrlimit(resource.RLIMIT_CPU, limits)
    limit, script, function = ROUTES[kind]
    raw = read_limited(sys.stdin.buffer, limit)
    if representation == "text":
        raw = raw.decode("utf-8")
    spec = importlib.util.spec_from_file_location("xml_schema", Path(__file__).with_name(script))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    print(json.dumps(getattr(module, function)(raw, *args)))


if __name__ == "__main__":
    try:
        worker(sys.argv[1], sys.argv[2], sys.argv[3:])
    except Exception:
        sys.exit(2)
