def call() {
pipeline {
  agent { label 'shiba-maint-macos' }
  triggers { cron('TZ=Asia/Taipei\n20 9 * * *') }
  options {
    skipDefaultCheckout()
    disableConcurrentBuilds()
    timeout(time: 25, unit: 'MINUTES')
    buildDiscarder(logRotator(daysToKeepStr: '30', numToKeepStr: '40'))
  }
  stages {
    stage('Mac package CVE report') {
      steps {
        deleteDir()
        script {
          def outcome = sh(label: 'Validate the Mac snapshot and scan installed language packages', returnStatus: true, script: $/
python3 -I -B - <<'PY'
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path

source = '/home/jenkins/agent/inputs/latest.zip'
output = Path('reports')
output.mkdir()
metadata = {'snapshot': 'unavailable', 'trivy': []}
required = {'summary.txt', 'homebrew.json', 'receipt.json', 'npm.cdx.json'}
total_limit = 16 * 1024 * 1024

def console(value):
    return ''.join(c for c in str(value) if c.isprintable() or c in ('\n', '\t'))

def normalize(name, ecosystem):
    return re.sub(r'[-_.]+', '-', name).lower() if ecosystem == 'pypi' else name

def scan(mode, target, label, ecosystem, expected):
    result = {'target': label, 'expected': len(expected), 'status': 'error'}
    metadata['trivy'].append(result)
    report = output / ('trivy-' + label + '.json')
    try:
        command = ['trivy', mode, '--scanners', 'vuln', '--list-all-pkgs',
                   '--format', 'json', '--exit-code', '0', '--no-progress',
                   '--cache-dir', '/home/jenkins/agent/inputs/trivy', '--offline-scan', '--skip-version-check', '--timeout', '2m', '--output', str(report), str(target)]
        with (output / ('trivy-' + label + '.log')).open('wb') as log:
            subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=150)
        scan_result = json.loads(report.read_bytes())
        results = scan_result.get('Results') or []
        packages = {(normalize(item['Name'], ecosystem), item['Version'])
                    for scanned in results for item in (scanned.get('Packages') or [])}
        missing = sorted(expected - packages)
        advisories = [item for scanned in results for item in (scanned.get('Vulnerabilities') or [])]
        result.update(status='coverage_gap' if missing else 'scanned',
                      scanned=len(packages), missing=missing, findings=len(advisories))
        for advisory in advisories:
            print(console(' | '.join(str(advisory.get(field) or '-') for field in
                          ('VulnerabilityID', 'Severity', 'PkgName', 'InstalledVersion', 'FixedVersion'))))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        result['error'] = type(exc).__name__
    print('Trivy %s: %s, %s findings' % (label, result['status'], result.get('findings', 'unknown')))

try:
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        age = time.time() - info.st_mtime
        if not stat.S_ISREG(info.st_mode) or info.st_size > total_limit or not -300 <= age <= 7200:
            raise ValueError('Mac snapshot missing, invalid or older than two hours')
        raw = stream.read(total_limit + 1)
    if len(raw) > total_limit:
        raise ValueError('Mac snapshot exceeds its size bound')
    with zipfile.ZipFile(io.BytesIO(raw)) as snapshot:
        entries = snapshot.infolist()
        names = {entry.filename for entry in entries}
        if not required <= names or len(names) != len(entries) or not 5 <= len(entries) <= 12:
            raise ValueError('Missing, duplicate or excessive Mac snapshot entries')
        if sum(entry.file_size for entry in entries) > total_limit:
            raise ValueError('Uncompressed Mac snapshot exceeds its size bound')
        for entry in entries:
            file_type = stat.S_IFMT(entry.external_attr >> 16)
            if file_type not in (0, stat.S_IFREG) or entry.file_size > 5 * 1024 * 1024:
                raise ValueError('Unsupported snapshot member type or size')
            if entry.filename not in required and not re.fullmatch(
                    r'python/[a-zA-Z0-9_.-]{1,64}/requirements[.]txt', entry.filename):
                raise ValueError('Unexpected Mac snapshot filename')
            if any(part in ('.', '..') for part in entry.filename.split('/')):
                raise ValueError('Relative path in Mac snapshot')
        payload = {entry.filename: snapshot.read(entry) for entry in entries}

    homebrew = json.loads(payload['homebrew.json'])
    receipt = json.loads(payload['receipt.json'])
    npm = json.loads(payload['npm.cdx.json'])
    summary = payload['summary.txt'].decode('utf-8')
    if not isinstance(homebrew, dict) or not isinstance(receipt, dict) or npm['bomFormat'] != 'CycloneDX':
        raise ValueError('Unsupported Mac snapshot JSON')
    expected_npm = {(item['name'], item['version']) for item in npm['components']
                    if item.get('purl', '').startswith('pkg:npm/')}
    if not expected_npm or len(expected_npm) > 2000:
        raise ValueError('No bounded npm package inventory in snapshot')
    expected_python = {}
    for name, contents in payload.items():
        if name not in required:
            packages = set()
            for line in contents.decode('utf-8').splitlines():
                match = re.fullmatch(r'([a-zA-Z0-9_.-]+)==([a-zA-Z0-9_.+!-]+)', line.strip())
                if not match:
                    raise ValueError('Expected exact Python name and installed version')
                packages.add((normalize(match[1], 'pypi'), match[2]))
            if not packages or len(packages) > 2000:
                raise ValueError('No bounded Python package inventory in snapshot')
            expected_python[name] = packages

    for name, contents in payload.items():
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(contents)
    (output / 'mac-snapshot.zip').write_bytes(raw)
    metadata.update(snapshot='validated', age_seconds=int(age),
                    homebrew_complete=homebrew.get('complete') is True)
    homebrew_findings = sum(len(entry.get('vulnerabilities') or []) for entry in (homebrew.get('findings') or []))
    metadata['homebrew_findings'] = homebrew_findings
    print(console(summary[:16000]))
    for name, expected in sorted(expected_python.items()):
        path = output / name
        scan('fs', path.parent, 'python-' + path.parent.name, 'pypi', expected)
    scan('sbom', output / 'npm.cdx.json', 'npm', 'npm', expected_npm)
    incomplete = not metadata['homebrew_complete'] or any(
        item['status'] != 'scanned' or item['findings'] for item in metadata['trivy'])
    sys.exit(10 if incomplete or homebrew_findings else 0)
except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, RuntimeError) as exc:
    metadata['error'] = type(exc).__name__
    print('Mac snapshot validation failed: %s' % type(exc).__name__)
    sys.exit(20)
finally:
    (output / 'scan-status.json').write_text(json.dumps(metadata, indent=2, sort_keys=True) + '\n')
PY
/$)
          if (outcome == 10) {
            unstable('CVE findings or a scanner coverage gap. See reports/scan-status.json.')
          } else if (outcome != 0) {
            error('Mac snapshot could not be validated. See reports/scan-status.json.')
          }
        }
      }
    }
  }
  post {
    always {
      archiveArtifacts artifacts: 'reports/**/*', allowEmptyArchive: true, onlyIfSuccessful: false
    }
    cleanup { deleteDir() }
  }
}
}
