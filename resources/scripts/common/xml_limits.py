"""Bounded JUnit parsing for the controlled Compose candidate builder."""
import importlib.util
import json
import os
from pathlib import Path
import resource
from subprocess import DEVNULL, PIPE, TimeoutExpired, run as run_parser
import sys

JUNIT_BYTES = 2 * 1024 * 1024
CPU_SECONDS = (2, 3)
WALL_SECONDS = 5


def read_limited(stream, error_type=ValueError):
    raw = stream.read(JUNIT_BYTES + 1)
    if len(raw) > JUNIT_BYTES:
        raise error_type(f"XML exceeds the {JUNIT_BYTES}-byte input limit")
    return raw


def read_file(path, error_type=ValueError):
    if not path.is_file():
        raise error_type("XML evidence must be a regular file")
    with path.open("rb") as stream:
        return read_limited(stream, error_type)


def validate(raw, error_type=ValueError):
    if not isinstance(raw, bytes):
        raise error_type("JUnit input must be bytes")
    if len(raw) > JUNIT_BYTES:
        raise error_type(f"XML exceeds the {JUNIT_BYTES}-byte input limit")
    command = [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve())]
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
    if type(value) is not int or value < 0:
        raise error_type("XML parser returned an invalid result")
    return value


def worker():
    inherited = resource.getrlimit(resource.RLIMIT_CPU)
    limits = tuple(cap if current == resource.RLIM_INFINITY else min(cap, current)
                   for cap, current in zip(CPU_SECONDS, inherited))
    resource.setrlimit(resource.RLIMIT_CPU, limits)
    raw = read_limited(sys.stdin.buffer)
    spec = importlib.util.spec_from_file_location(
        "xml_schema", Path(__file__).with_name("release-candidate.py"),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    print(json.dumps(module.junit_failures(raw)))


if __name__ == "__main__":
    try:
        worker()
    except Exception:
        sys.exit(2)
