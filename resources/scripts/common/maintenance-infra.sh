#!/usr/bin/env bash
# Consume only the host owner's snapshot of the Agent and running Harbor images.
set -euo pipefail
test "$#" = 1 && test "$1" = reports/infra-scan
mkdir -p "$1"
source_dir=/home/jenkins/agent/inputs
n=0
rc=0
while IFS=$'\t' read -r image digest; do
    [[ "$image" =~ ^(shiba-docker-jenkins-agent-dev|goharbor/[a-z0-9._-]+:[a-z0-9._-]+)$ ]]
    [[ "$digest" =~ ^[0-9a-f]{64}$ ]]
    archive="$source_dir/$n.tar"
    echo "$digest  $archive" | sha256sum --check --status
    target="$1/trivy-$(tr '/:' '__' <<<"$image").xml"
    echo "[infra-scan] $image"
    if ! trivy image --input "$archive" --offline-scan --exit-code 0 \
        --severity HIGH,CRITICAL --scanners vuln --cache-dir "$source_dir/trivy" \
        --format template --template "@/usr/local/share/trivy/templates/junit.tpl" \
        --output "$target" --skip-version-check --quiet || [[ ! -s "$target" ]]; then
        rm -f "$target"
        echo "[infra-scan] report unavailable for $image" >&2
        rc=1
    fi
    n=$((n + 1))
done < "$source_dir/images.tsv"
(( n > 0 ))
exit "$rc"
