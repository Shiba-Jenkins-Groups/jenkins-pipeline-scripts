#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TEST_ROOT="$(mktemp -d)"
trap 'rm -rf "${TEST_ROOT}"' EXIT

REMOTE="${TEST_ROOT}/remote.git"
WORKSPACE="${TEST_ROOT}/workspace"
BIN="${TEST_ROOT}/bin"
mkdir -p "${BIN}"
git init --bare -q "${REMOTE}"
git init -q -b prod "${WORKSPACE}"
git -C "${WORKSPACE}" config user.name test
git -C "${WORKSPACE}" config user.email test@example.invalid
printf 'release\n' > "${WORKSPACE}/app.txt"
git -C "${WORKSPACE}" add app.txt
git -C "${WORKSPACE}" commit -q -m release
git -C "${WORKSPACE}" remote add origin "${REMOTE}"
git -C "${WORKSPACE}" push -q -u origin prod
# 模擬拋棄式 Jenkins agent：checkout 可存在，但沒有任何 committer identity。
git -C "${WORKSPACE}" config --unset user.name
git -C "${WORKSPACE}" config --unset user.email
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

mkdir -p "${WORKSPACE}/.pipeline"
ARTIFACT="${TEST_ROOT}/app-prod-1.2.3"
printf 'binary\n' > "${ARTIFACT}"
cat > "${WORKSPACE}/.pipeline/build.env" <<EOF
APP_NAME=app
APP_VERSION=1.2.3
BASE_VERSION=1.2.3
BRANCH=prod
BUILD_NUMBER=7
ARTIFACT_LOCAL=${ARTIFACT}
EOF

# Nexus upload 只驗證呼叫契約，不連外。
cat > "${BIN}/curl" <<'EOF'
#!/usr/bin/env bash
if [[ -n "${TRACE:-}" ]]; then printf 'upload\n' >> "$TRACE"; fi
exit 0
EOF
chmod +x "${BIN}/curl"

export PATH="${BIN}:${PATH}"
export WORKSPACE GIT_COMMIT
export DO_PROD_DEPLOY=true DO_ARTIFACT_PUBLISH=true DO_GIT_TAG=true
export BUILT_IMAGE_REF='harbor.invalid/shiba/app/prod/1.2.3:7'
BUILT_IMAGE_DIGEST="sha256:$(printf 'a%.0s' {1..64})"
export BUILT_IMAGE_DIGEST
export NEXUS_CRED_USR=test NEXUS_CRED_PSW=test
export GITHUB_CREDENTIALS_USR=test GITHUB_CREDENTIALS_PSW=test
GIT_COMMIT="$(git -C "${WORKSPACE}" rev-parse HEAD)"

# 在拋棄式工作區實測協調器使用的 helper。模擬 /tmp 禁止執行及標籤查詢失敗。
CONTROL="$TEST_ROOT/trusted control"
mkdir "$CONTROL"
cp "$SCRIPT_DIR"/{release-finalize.sh,git-tag.sh,release-askpass.sh,error-handler.sh,nexus-upload.sh} "$CONTROL/"
chmod 700 "$CONTROL/release-askpass.sh"
export ORIGINAL_GIT="$(command -v git)" TRACE="$TEST_ROOT/events"
cat > "${BIN}/git" <<'EOF'
#!/usr/bin/env bash
set -eu
if [[ -n "${EXPECTED_HELPER:-}" && ( "$1" == ls-remote || "$1" == push ) ]]; then
    printf '%s\n' "$1" >> "$TRACE"
    [[ "${GIT_ASKPASS:-}" -ef "$EXPECTED_HELPER" ]] || exit 126
    [[ "$("$GIT_ASKPASS" "Username")" == test && "$("$GIT_ASKPASS" "Password")" == test ]] || exit 126
    if [[ "$1" == ls-remote && "${FAIL_LOOKUP:-}" == yes ]]; then exit 128; fi
    if [[ "$1" == ls-remote && "${FAIL_LOOKUP:-}" == second ]] && grep -q '^upload$' "$TRACE"; then exit 128; fi
fi
exec "$ORIGINAL_GIT" "$@"
EOF
chmod 700 "${BIN}/git"
(
    export GIT_ASKPASS="$CONTROL/release-askpass.sh" EXPECTED_HELPER="$CONTROL/release-askpass.sh"
    export RELEASE_GIT_USER=read-only RELEASE_GIT_PASSWORD=read-only
    chmod 600 "$GIT_ASKPASS"
    if bash "$CONTROL/release-finalize.sh" >"$TEST_ROOT/permission.log" 2>&1; then
        echo 'FAIL: non-executable helper was accepted' >&2
        exit 1
    fi
    test ! -e "$TRACE"
    chmod 700 "$GIT_ASKPASS"
    cp "$GIT_ASKPASS" "$WORKSPACE/release-askpass.sh"
    if GIT_ASKPASS="$WORKSPACE/release-askpass.sh" bash "$CONTROL/release-finalize.sh" >"$TEST_ROOT/path.log" 2>&1; then
        echo 'FAIL: helper from product checkout was accepted' >&2
        exit 1
    fi
    test ! -e "$TRACE"
    rm "$WORKSPACE/release-askpass.sh"
    if FAIL_LOOKUP=yes bash "$CONTROL/release-finalize.sh" >"$TEST_ROOT/failure.log" 2>&1; then
        echo 'FAIL: failed remote query was treated as absence' >&2
        exit 1
    fi
    [[ "$(cat "$TRACE")" == ls-remote ]] || { echo 'FAIL: lookup did not stop publication' >&2; exit 1; }
    test ! -e "$WORKSPACE/.pipeline/release-manifest.env"
    test -z "$(git --git-dir="$REMOTE" tag -l)"
    : > "$TRACE"
    if FAIL_LOOKUP=second bash "$CONTROL/release-finalize.sh" >"$TEST_ROOT/second.log" 2>&1; then
        echo 'FAIL: second lookup failed but publication continued' >&2
        exit 1
    fi
    [[ "$(cat "$TRACE")" == $'ls-remote\nupload\nls-remote' ]]
    test ! -e "$WORKSPACE/.pipeline/release-manifest.env"
    test -z "$(git --git-dir="$REMOTE" tag -l)"
    : > "$TRACE"
    bash "$CONTROL/release-finalize.sh"
    [[ "$(cat "$TRACE")" == $'ls-remote\nupload\nls-remote\npush' ]]
    test -x "$GIT_ASKPASS"
    test "$RELEASE_GIT_USER" = read-only
)
# 未使用協調器的呼叫端仍沿用原有方式。測試用相同 commit 的既有標籤。
export DO_ARTIFACT_PUBLISH=false
bash "${SCRIPT_DIR}/release-finalize.sh"
test "$(git --git-dir="${REMOTE}" rev-list -n 1 v1.2.3)" = "${GIT_COMMIT}"
test "$(git --git-dir="${REMOTE}" for-each-ref --format='%(taggername)' refs/tags/v1.2.3)" = 'Jenkins Release'
grep -q '^RELEASE_TAG=v1.2.3$' "${WORKSPACE}/.pipeline/release-manifest.env"
grep -q "^IMAGE_DIGEST=${BUILT_IMAGE_DIGEST}$" "${WORKSPACE}/.pipeline/release-manifest.env"

# 同版本若已屬於其他 commit，必須 fail closed 且不可移動 tag。
printf 'next\n' >> "${WORKSPACE}/app.txt"
git -C "${WORKSPACE}" -c user.name=test -c user.email=test@example.invalid commit -q -am next
if bash "${SCRIPT_DIR}/release-finalize.sh" >"${TEST_ROOT}/conflict.log" 2>&1; then
    echo 'FAIL: conflicting immutable tag was accepted' >&2
    exit 1
fi
test "$(git --git-dir="${REMOTE}" rev-list -n 1 v1.2.3)" = "${GIT_COMMIT}"
grep -q 'already belongs to' "${TEST_ROOT}/conflict.log"

echo 'release-finalize contract: PASS'
