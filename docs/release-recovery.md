# App release recovery

The normal path remains develop branch CI, trusted coordinator verification,
prod merge and CI, then the signed PROD owner deployment job.

The macOS deployment agent is managed by launchd. The trusted
`resources/scripts/common/install-prod-owner-agent.py` supports the explicit
`render`, `install`, `status`, `start`, and `stop` actions; the legacy `--install`
flag remains accepted. Supply the existing `--java` executable and `--agent-root`. It preserves
the existing private JNLP, refuses differing installed configuration, and does
not change Jenkins node identity or credentials. This is a user LaunchAgent:
logout stops it; a deployment requires that this user be logged in.

For an authorized retry after an infrastructure issue, submit SOURCE_BUILD and
EXPECTED_COMMIT to the fixed auto-release job. Both fields are required together.
Only a configured approver with a UserIdCause may use this path. The coordinator
loads the exact completed develop build and rejects a differing commit before
promotion. It still rechecks evidence freshness, every stage, scanners, approvals,
release state and signed deployment receipts. It never promotes an arbitrary
commit supplied by the caller, and does not turn failed CI into success.

The fixed job must expose these two String parameters before its first recovery
run; the Pipeline maintains them thereafter. Update the trusted library pin in
the managed job configuration when deploying this change. Normal upstream
triggers leave both parameters empty.

When both recovery parameters are supplied, the coordinator uses the `recover`
promotion command. If no claim exists, it performs the normal promotion. If a
claim exists, it may reuse only a correctly signed `MERGED` receipt whose source
commit, version, merge parents, and current remote develop/prod heads still
match. The eligible recovery build must be the original or a newer complete
build of that exact commit, so an expired candidate can be revalidated without
rewriting its original signed claim. `PREPARING`/`PUSHING` claims, older builds,
moved branches, existing release tags, or invalid signatures remain fail-closed.

Verification: run release-pipelines.test.groovy with the existing Groovy runtime
and CPS annotation jar; run each release-*.test.py directly (their dotted names
are not discovered by unittest discovery). Confirm launchd and Jenkins agree
that the single deployment node is running and online across separate sessions.

## Finalized artifact, failed owner deployment

This separate lane requires all four exact parameters: SOURCE_BUILD,
EXPECTED_COMMIT, RECOVER_COORDINATOR_BUILD and RECOVER_OWNER_BUILD. A unique
UserIdCause belonging to a configured approver is mandatory; Replay and mixed
causes are rejected. It supports only a first failed owner attempt with no new
backup/migration files and the original healthy runtime still present.

The coordinator authenticates the original native build chain and signed
promotion/finalization/request/FAILED receipt. It evaluates both complete
original evidence bundles at the actual current time under unchanged security
policy. Existing release heads, merge parents, peeled tag, published binary hash
and immutable image identity are rechecked. No merge, build, publication or
tagging occurs. Only clean PASS gates are supported; exceptions and stale
evidence fail closed. The new request expires at the earliest original evidence
or scan deadline, or fifteen minutes, whichever comes first.

The original coordinator may have been triggered by the native develop upstream
or by the existing exact-source operator retry lane. The latter requires one
configured approver's UserIdCause and matching SOURCE_BUILD/EXPECTED_COMMIT;
duplicate, unknown, rebuild, recursive recovery, Replay, and mixed causes are
rejected. PROD and owner still require their exact native upstream links, and
all archived artifacts remain bound to the original signed receipts. Develop
is inspected as lean SUCCESS evidence; PROD retains complete candidate evidence.

The existing owner job receives the new signed request through a native
coordinator handoff. While holding both lifecycle and state locks, it requires
the exact signed FAILED state, healthy original container/image, unchanged
branches, engine and owner DB domain. It creates and fsyncs an immutable private
attempt archive before recording the new claim. It never deletes the prior
receipt or pretends the previous failure was a success. Replays, ambiguous state,
changed runtime, existing attempt archives and recursive recovery are blocked.
Failure preserves the new attempt too; rollback remains separately authorized.

If the one-hour original evidence window expires, stop. This lane does not
refresh timestamps or permit rebuilding an already finalized version.

## Restore the narrow predecessor of a failed provisional App

`prodProvisionalRollbackPipeline` is an independent incident entry for the
signed `owner-startup-verification-v1` deployment contract. Prepare the trusted
job `shiba-release-automation/shiba-go-ditch-api-project-prod-provisional-rollback`
with triggers absent and disabled until reviewed. Pin the Shared Library and
`libraryRevision` to the same approved commit. Use the existing App deployment
macOS node, exact Docker engine, deployment state directory, App release receipt
credential, and read-only App SCM credential. The job has a single configured
incident approver and requires exactly that manual Jenkins user cause. The
automatic coordinator and ordinary production job never dispatch this entry.

Before the first native Owner cutover, its authorized installer calls
`release-owner-predecessor.py` under the existing lifecycle and native locks.
The installer checks the approved installed baseline and preserves its private
`handoff-owner-baseline-<snapshot_id>` under the native root. Retain the
published `snapshot_id` and `binary_sha256` from its cutover receipt and retain
the exact installed predecessor artifacts. Preserve the previous App's signed
deployment request, its signed successful runtime receipt, and the exact
registry digest already present in the managed Docker engine. If that Owner
uses legacy signed oMLX enforcement, preserve a currently valid online Nexus
approval and revocation record until the rollback window closes. Recovery
verifies the prior Owner's actual configured policy before starting the App.

After an incident, this job accepts only an explicitly authorized review of a
failure in `finalize`, where the candidate has the committed provisional
binding and runtime persistence has yet to occur. Authorization must identify
the exact failed and prior successful App, compatible DB migration outcome,
independently verified exported snapshot, and exclusive writer. An uncertain
writer, incompatible migration, or lack of verified backup stops this route.

The text parameter `INCIDENT_REVIEW_JSON` is a schema version 1 object with kind
`app-provisional-rollback-operator-review`. Its other fields are:

| Field | Reviewed value |
| --- | --- |
| `authorized_by`, `operation_id` | Configured incident operator and a newly authorized UUID v4. |
| `failed_receipt`, `previous_receipt`, `previous_request` | Exact signed original Owner FAILED receipt, prior Owner SUCCESS receipt, and historical deployment request that produced the prior SUCCESS. |
| `migration` | `disposition` equal to `prior-image-compatible` and `evidence_sha256` of the reviewed compatibility evidence. |
| `writer` | `status` equal to `exclusive-candidate`, `engine_id`, exact failed `container_id`, and `evidence_sha256` of the writer review. |
| `backup` | Exact inactive export `path`, its byte `sha256`, and `verification_evidence_sha256` of its completed verification. |
| `holder` | Recorded provisional Owner `pid`, `kernel_path`, `binary_sha256`, and `uid_start` from that transaction's `owner-resumed.json`. |
| `owner` | Exact predecessor `snapshot_id` and `binary_sha256` from the authorized native Owner cutover receipt. |
| `binding_evidence` | Raw SHA-256 pins of the exact `BACKUP_FILES` in [`release-app-binding-rollback.py`](../resources/scripts/common/release-app-binding-rollback.py), plus `candidate-state.json` and `consumer-job.json`. The latter are the live candidate resource intent and admitted consumer job for that transaction. The review contains hashes only for these native records. |

The string parameters are `EXPECTED_OPERATION_ID` and `EXPECTED_REVIEW_SHA256`.
Compute the latter over the complete reviewed JSON using the same canonical
encoding as the release gate. The SHA-256 presented for incident approval and
supplied to Jenkins must identify the same review.

```sh
python3 -c 'import sys,json,hashlib; print(hashlib.sha256(json.dumps(json.load(sys.stdin),sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest())' < operator-review.json
```

The managed job qualifies the signed source evidence and exact private files
before issuing a grant valid for at most fifteen minutes. It checks out only
the failed signed deployment's source and runs the existing rollback under
the App lifecycle and native resource locks. The rollback checks that there
is no competing writer, stops the exact failed candidate, prepares the prior
App stopped, and restores and verifies the exact prior native Owner before
starting that App. It only accepts a final signed receipt with the restored
App identity, Docker health, heartbeat 200, and predecessor verification. An
attempt is consumed once per provisional transaction, including after failure.
Any uncertain outcome retains the incident evidence for separate review.

This route performs no App rebuild, automatic rollback, automatic retry,
database restore, or oMLX stop/start. Jenkins archives signed qualification,
rollback receipt and any public native failure receipt. The input and temporary
grant are confined to the protected job and its disposable workspace. Ordinary
releases and their retry and disaster rebuild entries use their existing paths.

## Published PROD disaster rebuild (2026-09-16)

An explicitly authorized operator may submit `REBUILD_PROD_COMMIT` and
`PUBLISHED_COORDINATOR_BUILD` to the pinned coordinator. This is separate from
failed-attempt recovery and rejects mixed parameters, Replay and non-approvers.
The original successful coordinator and signed promotion/finalization/request
prove publication; the current prod head and immutable version tag must still
match. No develop run, promotion, tag overwrite or old evidence timestamp refresh
occurs. The prod branch executes its full CI once, then all native evidence,
package graphs and scanners are revalidated under the existing gate policy.

New binary bytes use the new build-specific Nexus path; the old published binary
and tag remain intact. A schema 3 signed deployment handoff binds fresh evidence,
new image digest, source, operator and the configured restored Docker engine.
Only the existing owner job may consume it. The owner requires the original
signed successful deployment record, missing PROD app containers, the existing
nonempty PROD DB file, and no competing database owner. It calls the original
source's `scripts/deploy.sh prod deploy` under both existing locks. Normal schema
2 deployment and failed-attempt recovery guards remain unchanged.

The disaster attempt gets a deterministic separate state key derived from prod
commit and restored engine ID. The original successful receipt is not replaced.
A claimed/failed/successful disaster attempt blocks another attempt on the same
engine; reconciliation needs separately scoped repair. Automatic rollback and
empty-database bootstrap are forbidden. There are 3 focused offline data/owner
contract tests and 7 mocked normal/rebuild control-flow checks, with no product
DB, model execution or live deployment in those checks.

## App 1.1.61 partial finalization, coordinator 309

The only continuation is coordinator 310 with the original develop commit and
the approved source receipt. It verifies the signed promotion, retains the
failed finalization and exclusively claims the incident. It accepts only the
successful prod 271 from coordinator 309. The deployment owner remains gated
on the original build lifetime. Fresh scan evidence is reused byte for byte.
Expired scans may be replaced once on the original digest, under unchanged
policy. An expired product build stops the continuation.

The original binary must already match in Nexus. The release tag must be
absent and the branches unchanged. The coordinator may create and verify the
missing annotated tag, archive signed evidence in Nexus and dispatch one
owner deployment. The delivery receipt must report a verified new archive.
Keep the original failure, incident plan, incident result, automatic archive
receipt and owner result together. A partial write requires separate review.

## 1.1.61 已入庫、尚未領取部署的單次續接

僅限固定協調器 #311、原 #310、Owner #135、來源 #456 和 prod #271。先由 Jenkins 查驗原排程、原始簽章、當時的政策判定、原始時間、成功入庫及沒有部署回執。#135 失敗在部署狀態登記之前，故沒有可用的已領取失敗簽章。該特例不可用於已領取、已啟動切換或不明狀態。

[專用驗證入口](../resources/scripts/common/release-preclaim-135.py) 保留原提交、合併、候選、入庫和失敗紀錄。只讀 Git 分支和標籤、Nexus 原二進位檔與封存，核對同一 Harbor 摘要及其 OCI 設定。以受限節點、受管漏洞庫執行 Trivy、govulncheck 和 Harbor。三份本次報告須全部通過，無豁免。使用原簽章時間檢查歷史判定，禁止拿歷史簽章授權目前部署。另簽本次查驗回執，效期取十五分鐘、掃描時效和本批供應期限三者的最早截止。持久化單次領取回執後只可交給 #136。任一項失敗即停，保留原紀錄。不得重建、推送、改標籤、改寫原證據或調整正常時效門檻。

### 已入庫 #271 於 Owner #136 啟動前檢失敗

僅 #312 能使用來源 #456、原協調器 #311 與 Owner #136 的 FAILED 回執續接一次。先比對 #310 的簽章與發布當時判定、#311 的核准及預載、#136 的原容器與失敗記錄，並確認舊的核准已到期。原 App 的維護必須已結案。對同一映像摘要執行原有三項掃描，唯讀核對 Git、二進位檔及 Nexus 封存。任一證據不符即停止。禁止重建、推送、寫入 Nexus、重新合併或變更標籤。

獨立簽章綁定這次的嘗試 ID、原時間、前次失敗摘要及新掃描期限。只交給 #137，沿用失敗部署的雙鎖與原子歸檔流程。保留前次簽章，拒絕重複續接及遞迴重試。本入口沒有常態發布權限。
