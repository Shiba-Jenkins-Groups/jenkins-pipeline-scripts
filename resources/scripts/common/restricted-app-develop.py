#!/usr/bin/env python3
"""Use the reviewed offline worker in the App multibranch develop job only."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile

JOB = 'shiba-go-ditch-api-project/develop'
WORKER_HASH = '64066d6a8ba3981304d186e3a0cb406d599c10eaaabf16b70d253d5f44fefa47'


def worker_for(env, path):
    if (env.get('JOB_NAME') != JOB or env.get('BRANCH_NAME') != 'develop'
            or env.get('GIT_BRANCH') != 'develop'
            or not re.fullmatch('[1-9][0-9]*', env.get('BUILD_NUMBER', ''))
            or not re.fullmatch('[0-9a-f]{40}', env.get('GIT_COMMIT', ''))
            or any(env.get(k) for k in ('CHANGE_ID', 'CHANGE_BRANCH', 'CHANGE_TARGET', 'TAG_NAME'))):
        raise ValueError('App develop run required')
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError('unexpected worker source')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != WORKER_HASH:
        raise ValueError('unreviewed offline worker')
    worker = importlib.util.module_from_spec(importlib.util.spec_from_file_location('offline_worker', path))
    exec(compile(raw, str(path), 'exec'), worker.__dict__)
    # One isolated interpreter and one job per phase. All existing node, digest,
    # SDK, no-network, binary stamp, JUnit and nonpublication checks still apply.
    worker.JOBS = (JOB,)
    return worker


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('phase', choices=('semgrep', 'build', 'test', 'archive'))
    phase = parser.parse_args().phase
    if not sys.flags.isolated or not sys.dont_write_bytecode or sys.flags.optimize:
        raise ValueError('isolated interpreter required')
    work = Path.cwd()
    worker = worker_for(os.environ, work / '.pipeline/scripts/common/restricted-develop.py')
    with tempfile.TemporaryDirectory(dir=worker.ROOT, prefix='offline-') as home:
        result = worker.run_worker(work, os.environ, home, phase)
    if phase == 'archive':
        version = (work / 'VERSION').read_text().strip()
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) or result['version'] != version:
            raise ValueError('source version differs from package')
        with (work / 'reports/source-worker.json').open('x') as stream:
            json.dump(result, stream, sort_keys=True)
            stream.write('\n')


if __name__ == '__main__':
    main()
