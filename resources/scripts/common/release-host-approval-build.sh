#!/usr/bin/env bash
# This credential-free worker runs only in the isolated source build workspace.
set -euo pipefail
umask 077

checkout_shallow_source() {
    local source_archive="$1" revision="$2" target="$3"
    mkdir -m 700 "${target}"
    python3 -I -B - "${source_archive}" "${target}" <<'PY'
from pathlib import PurePosixPath
import sys
import tarfile

with tarfile.open(sys.argv[1], 'r:gz') as source:
    members = source.getmembers()
    paths = [PurePosixPath(item.name) for item in members]
    if len(paths) != len(set(paths)) or any(not path.parts or path.parts[0] != '.git' or '..' in path.parts
            or path.is_absolute() or not (item.isfile() or item.isdir())
            or path.parts[:2] == ('.git', 'hooks') or path == PurePosixPath('.git/objects/info/alternates')
            for item, path in zip(members, paths)):
        raise SystemExit('Invalid shallow source inventory')
    source.extractall(sys.argv[2], members=members, filter='data')
PY
    [[ "$(git -C "${target}" rev-parse --is-shallow-repository)" == true ]]
    [[ "$(git -C "${target}" remote)" == '' ]]
    git -C "${target}" --no-replace-objects fsck --strict
    git -C "${target}" -c core.hooksPath=/dev/null -c core.fsmonitor=false -c advice.detachedHead=false checkout --detach "${revision}"
    [[ "$(git -C "${target}" rev-parse HEAD)" == "${revision}" ]]
    [[ -z "$(git -C "${target}" status --porcelain)" ]]
}

workspace="$(pwd -P)"
checkout_shallow_source "${workspace}/inputs/app-source.git.tar.gz" "${DELIVERY_APP_SOURCE}" app
checkout_shallow_source "${workspace}/inputs/library-source.git.tar.gz" "${DELIVERY_IMPLEMENTATION_LIBRARY}" library
mkdir -m 700 -p outgoing/context/.gobuild outgoing/context/config outgoing/context/dist/service-control reports

gitleaks git app --redact --no-banner --exit-code 1 --report-format json --report-path reports/gitleaks-app.json
gitleaks git library --redact --no-banner --exit-code 1 --report-format json --report-path reports/gitleaks-library.json

cd "${workspace}/app"
[[ "$(cat VERSION)" == 1.1.58 ]]
[[ "$(cat scripts/prod-deploy-contract)" == owner-startup-verification-v1 ]]
export WORKSPACE="${PWD}"
export GOWORK=off GOPATH="${workspace}/go-cache/path" GOCACHE="${workspace}/go-cache/build" GOMODCACHE="${workspace}/go-cache/modules"
mkdir -m 700 -p "${GOPATH}" "${GOCACHE}" "${GOMODCACHE}"
export GOFLAGS=-modcacherw
# shellcheck disable=SC1091
source ./go-pipeline.env
go vet -mod=readonly -tags=nodynamic ./cmd/app/server ./cmd/service-control-owner ./internal/...
go test -mod=readonly -tags=nodynamic ./cmd/app/server ./cmd/service-control-owner ./internal/...
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -mod=readonly -tags=nodynamic -trimpath -ldflags '-s -w' \
    -o .gobuild/app ./cmd/app/server
go version -m .gobuild/app | grep -F "vcs.revision=${DELIVERY_APP_SOURCE}"
bash tests/ci-go-budget.sh
bash tests/recognition-boundary.sh
bash tests/model-runtime-dependency.sh
bash tests/notification-dependency.sh
bash tests/runtime-architecture.sh --artifact .gobuild/app
bash tests/service-control-artifact.sh --ci
go version -m dist/service-control/owner-darwin-arm64 | grep -F "vcs.revision=${DELIVERY_APP_SOURCE}"
python3 -I -B tests/lifecycle-lock.py
python3 -I -B tests/controlled-deploy.py
bash scripts/tests/paired-backup.sh
# The OCR artifact fixtures assert an exact 0555/0444 install mode.
# Keep the workspace private and apply their normal umask only to tests.
(umask 022; PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -p '*_test.py')

# Keep the already reviewed shared helper byte-identical for this Owner handoff.
# The App source keeps its own separate deployment-script helper.
printf '%s  %s\n' "${DELIVERY_INCUMBENT_HELPER_SHA256}" "${workspace}/inputs/incumbent-consumer-admission.py" | sha256sum -c
cp "${workspace}/inputs/incumbent-consumer-admission.py" dist/service-control/service-consumer-admission.py
python3 -I -B scripts/lib/service-control-artifact.py manifest --directory dist/service-control \
    --source "${DELIVERY_APP_SOURCE}" --version 1.1.58 --dirty false
python3 -I -B scripts/lib/service-control-artifact.py verify --directory dist/service-control \
    --source "${DELIVERY_APP_SOURCE}" --version 1.1.58
cp .gobuild/app "${workspace}/outgoing/context/.gobuild/app"
cp Dockerfile-go "${workspace}/outgoing/context/"
cp config/container.yaml "${workspace}/outgoing/context/config/"
cp dist/service-control/* "${workspace}/outgoing/context/dist/service-control/"
tar -czf "${workspace}/outgoing/owner-bundle.tgz" -C dist/service-control \
    owner-darwin-arm64 app.sh minio.sh notify.sh ocrsvc.sh ollama.sh omlx.sh recognition.sh \
    service-consumer-admission.py service-control-prepare-ocr-migration.py manifest.json

# Preserve raw native Go findings and the identical Linux build package graphs
# used by the product's existing GO-2026-5932 condition. The signing lane reads
# those reports as data and applies the checked release policy before signing.
mkdir -m 700 "${workspace}/scanner-bin"
GOBIN="${workspace}/scanner-bin" go install golang.org/x/vuln/cmd/govulncheck@v1.10.0
GOVULNDB=https://vuln.go.dev GOOS=linux GOARCH=arm64 CGO_ENABLED=0 \
    "${workspace}/scanner-bin/govulncheck" -json -tags nodynamic ./... > "${workspace}/reports/govulncheck.jsonl"
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go list -mod=readonly -deps -test -tags nodynamic ./... > "${workspace}/reports/prod-tests.packages"
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go list -mod=readonly -deps -test -tags devseed,nodynamic ./... > "${workspace}/reports/dev-tests.packages"
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go list -mod=readonly -deps -tags nodynamic ./cmd/app/server > "${workspace}/reports/prod-runtime.packages"
go version > "${workspace}/reports/go-version.txt"
[[ -z "$(git status --porcelain --untracked-files=no)" ]]

cd "${workspace}/library"
for contract in release-gate release-deploy release-app-binding release-app-binding-rollback release-owner-predecessor release-recovery; do
    # The CLI tests launch child interpreters that do not inherit -B.
    PYTHONDONTWRITEBYTECODE=1 python3 -B "resources/scripts/common/${contract}.test.py"
done
library_status="$(git status --porcelain)"
if [[ -n "${library_status}" ]]; then
    printf 'Library checkout changed during verification:\n%s\n' "${library_status}" >&2
    exit 1
fi
cp "${workspace}/inputs/library-source.git.tar.gz" "${workspace}/outgoing/"
