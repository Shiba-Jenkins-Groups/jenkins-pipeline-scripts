# jenkins-pipeline-scripts

Jenkins Shared Library，統一管理所有專案的 CI/CD 流程。

新專案請先讀[共用準則](docs/CI-CD.md)，使用[開案範本](starter/README.md)。既有產品依核准工作、精確 Library 版本和受管供應端派工。下方歷史範例僅供維護既有程式參考，禁止用於新接入或恢復舊節點。

---

## 使用方式

在專案根目錄的 `Jenkinsfile` 加入以下內容即可：

```groovy
@Library('jenkins-pipeline@main') _

ciPipeline(
    githubCredentials: 'github-credentials',
    harborCredentials: 'harbor-robot-<project>',
    // 選用：同一 commit 產生額外的無狀態服務 image
    additionalImages: [[name: 'worker', dockerfile: 'Dockerfile-worker']],
    // 選用：保存未套 .trivyignore 的 HIGH/CRITICAL raw JSON；gate 仍看 filtered JUnit
    trivyRawReportEnabled: true,
    // 選用：預設為 Agent 可達的 http://host.docker.internal:9290
    harborApiUrl: 'https://harbor.example.com'
)
```

> 版本策略：`@main` 單一真相，各專案永遠追蹤最新 main（升級＝commit 到 main，無需改 Jenkinsfile）。

Go 多服務專案可在 `go-pipeline.env` 宣告
`GO_ADDITIONAL_BINARIES=worker=./cmd/worker`，並以同名 `additionalImages` 封裝第二顆 image。

---

## 目錄結構

```
jenkins-pipeline-scripts/
├── vars/
│   └── ciPipeline.groovy          # Shared Library 入口
└── resources/
    ├── scripts/
    │   ├── detect.sh              # 語言 / Build Tool 自動偵測
    │   ├── ci.sh                  # CI 入口
    │   ├── cd.sh                  # CD 入口（依政策旗標執行）
    │   ├── smoke-test.sh          # Smoke Test 入口（分派至各語言）
    │   ├── common/
    │   │   ├── error-handler.sh   # 共用錯誤處理（trap ERR）
    │   │   ├── docker.sh          # Docker Build 共通
    │   │   ├── git-tag.sh         # Git Tag 共通
    │   │   ├── nexus-upload.sh    # Nexus raw-artifacts 上傳 / 下載（產出物單一真相）
    │   │   ├── version.sh         # 跨語言版本號解析（單一版本契約）
    │   │   └── branch-policy.sh   # branch 政策單一真相表（旗標推導）
    │   ├── go/                    # go-env / build / test / archive / smoke-test
    │   ├── java/                  # java-env / build / test / archive / smoke-test
    │   ├── node/                  # build / test / archive / smoke-test
    │   └── python/                # build / test / archive / smoke-test（⏳ 佔位）
    └── dockerfiles/
        ├── Dockerfile-go          # Go 預設容器 image（debian bookworm-slim）
        ├── Dockerfile-java        # Java 預設容器 image
        ├── Dockerfile-node        # Node 預設容器 image
        └── Dockerfile-python      # ⏳ TODO
```

---

## 語言自動偵測

`detect.sh` 依專案根目錄的特定檔案自動判斷語言與建置工具：

| 偵測條件（依優先序）| Language | Build Tool |
|----------|----------|------------|
| `go.mod`（優先，Go 專案可能帶 package.json）| go | go |
| `pom.xml` | java | maven |
| `build.gradle` | java | gradle |
| `package.json` | node | npm / yarn |
| `requirements.txt` / `pyproject.toml` | python | pip |

---

## Pipeline Stages

```
Prepare（Checkout → Load Scripts → Detect）
  → CI（Build → Test → Archive）
  → CD（Docker Build → Image Scan → Harbor Push → Harbor Report → Smoke Test → Deploy）
```

| Stage | 說明 |
|-------|------|
| Checkout | 唯一一次 SCM checkout；全域停用 Declarative 預設 checkout，避免重複 fetch |
| Load Scripts | 透過 `libraryResource()` 將 scripts 寫入 Agent `.pipeline/` |
| Detect | 偵測語言、Build Tool、appName；`branch-policy.sh` 推導政策旗標注入 env |
| Build | 依語言執行建置 |
| Test | 依 `TEST_LEVEL` 政策旗標決定測試檔位 |
| Archive | 產出物命名、上傳 Nexus `raw-artifacts`（版本化路徑，單一真相），寫 build.env |
| Docker Build | 建置 Docker image（取檔 `ARTIFACT_LOCAL` → Nexus 下載；政策旗標控制）|
| Image Scan | Trivy 弱點掃描（exit code 依 branch 政策：main=warn、prod=fail）；opt-in 專案另封存未過濾 raw JSON。|
| Harbor Push | 推送 image 至 Harbor registry |
| Harbor Vulnerability Report | 以 immutable digest 觸發 Harbor scan，等待完成後下載原始 JSON，轉成 JUnit 與 HTML 發佈。API/timeout 問題標記 UNSTABLE，不抹掉已推送 image。|
| Smoke Test | 以 Harbor image 起容器驗證健康狀態 |
| Deploy | 從共用 K3D 池取得臨時 `ci-dev-*`／`ci-prod-*` namespace，驗證後釋放；prod 保留 input 人工閘 |

---

## Branch 政策（單一真相表）

所有「哪個 branch 做什麼」集中在 **`scripts/common/branch-policy.sh`**；
Detect stage 推導旗標注入 env，`ciPipeline.groovy` 的 `when` 與各腳本只讀旗標。
**改政策＝只改 branch-policy.sh 一處。**

| 旗標 | develop | main | prod | 其他 |
|------|---------|------|------|------|
| DO_DOCKER_BUILD | true | true | true | false |
| DO_SCAN（Trivy）| true | true | true | false |
| SCAN_EXIT_CODE | 0 | 0（warn）| 1（fail）| 0 |
| DO_PUSH（Harbor）| true | true | true | false |
| DO_DEPLOY（k3s）| true | false | true | false |
| DEPLOY_NAMESPACE | dev | — | prod | — |
| DEPLOY_INPUT_GATE（人工閘）| false | false | true | false |
| TEST_LEVEL | unit | coverage | coverage | unit |

> Integration（TODO）附掛於 coverage 檔位；Security scan（gitleaks / OWASP）
> 由 Phase 2（v1.7.x）以獨立政策旗標實作。

### K3D 共用驗證池

- `dev`／`prod` 是設定來源 namespace；每次 build 實際部署到獨立的 `ci-dev-*`／`ci-prod-*`。
- 跨專案併發時自動建立更多 namespace，數量由 Jenkins `ci-image-builder` agent 上限控制。
- 每個槽位自帶 LimitRange／ResourceQuota（最多 10 pods、requests 2 CPU/2Gi、limits 4 CPU/4Gi），
  防止單一專案耗盡共用 DEV 叢集。
- Service 在渲染後統一改成 ClusterIP，健康檢查使用臨時 `kubectl port-forward`，不保留 NodePort。
- Pipeline `finally` 無論成功或失敗都刪除 namespace；每 15 分鐘執行的全域 maintenance job
  兜底回收超過兩小時的異常孤兒。
- `devNodePort`、`prodNodePort`、`deployTeardown` 已棄用；舊 Jenkinsfile 傳入時只顯示提示，
  不再改變全域資源池行為。

### Harbor 掃描報告

- 預設啟用 `harborReport` stage；可用 `harborScanReportEnabled: false` 明確關閉。
- 本機 Docker Desktop 預設 API URL 為 `http://host.docker.internal:9290`；不可使用 image ref
  中 host daemon 視角的 `localhost:9290`。其他環境請用 `harborApiUrl` 覆寫。
- Harbor Robot Account 需有目標 project 的 `repository:pull/push/list`、`artifact:read/list`、
  `artifact-addition:read` 與 `scan:create/read`。如需權限分離，可傳入
  `harborScanCredentials` 使用另一組 Jenkins credential。
- `reports/harbor-scan/` 保存 Harbor 原始 v1.1 JSON、JUnit XML 與 HTML；JUnit 僅把
  HIGH/CRITICAL 轉為 failure，完整嚴重度仍可在 HTML／JSON 查看。
- `harbor-vulnerability-sync` 每日使用既有四組 per-project robot 讀取 Harbor auto-rescan
  的最新結果，形成獨立 Jenkins 趨勢；不修改或回填歷史專案 build。

---

## 產出物命名規則

| Branch | 範例（無 `v` 前綴）|
|--------|------|
| develop | `claude-project-dev-0.0.1-SNAPSHOT-42.jar` |
| main | `claude-project-main-0.0.1-RC-42.jar` |
| prod | `claude-project-prod-0.0.1.jar` |

| 語言 | 格式 | 範例 |
|------|------|------|
| Java | `.jar` | `claude-project-dev-0.0.1-SNAPSHOT-42.jar` |
| Node | `.zip` | `woof-woof-project-main-1.0.0-RC-14.zip` |
| Go | 無副檔名 binary | `{app}-dev-0.0.1-SNAPSHOT-42` |
| Python | `.zip` | `{app}-dev-0.0.1-SNAPSHOT-42.zip`（⏳ 佔位）|

產出物單一真相在 Nexus raw hosted repo `raw-artifacts`，路徑契約
`{app}/{branch}/{version}-{build}-{sha7}/{filename}`（Disable redeploy＝防覆蓋防競態）；
retention 由 cleanup policy 管理（`lastBlobUpdated > 90d`）。
本地 release/backup 輪替已於 v1.15.0 退役。

App 受控發布在成品 finalization 成功後、簽發 owner 交付前，追加
`delivery-evidence-<SHA-256>.tar` 到同版 App 執行檔所在的路徑。封存內含原始已簽章的
`promotion.json`、`finalization.json` 與一份
`SHA256SUMS`，可與同目錄的 App 執行檔一起核對。不收錄部署請求、主機核准或 runtime receipt。
固定路徑上的 App 執行檔先驗 SHA-256，再寫入並讀回封存；遇到不同內容時保留現有資產。
已驗簽的 `nexus-delivery-evidence.json` 記錄本次產品成品與封存的地址和指紋。

歸檔失敗時該階段標為 `UNSTABLE`，受控簽章交付仍可繼續。產品歸檔及 owner 部署
各自出具回執。補歸檔由受控 Jenkins 使用原成功 finalization 的兩份收據、既有 Nexus
寫入憑證與簽章驗證金鑰，呼叫 `release-nexus-evidence.py` 重核原始 App 執行檔和簽章。
同內容可安全重跑，並可另產出讀回回執。`raw-artifacts` 依本節的 `Disable redeploy` 和留存政策管理。

---

## Git Tag 策略

| Branch | Tag 來源 | 範例 |
|--------|----------|------|
| develop | Jenkins 自動 | `ci-dev-42` |
| main | Jenkins 自動 | `ci-main-42` |
| prod | 開發者手動 | `v0.0.1` |
| 其他 | Jenkins 自動 | `ci-feature-login-42` |

---

## Dockerfile 優先順序

`docker.sh` 依以下順序尋找 Dockerfile，優先使用專案自訂版本：

```
1. 專案根目錄 Dockerfile-{lang}        ← 自訂，優先使用
2. 專案根目錄 Dockerfile               ← 舊版相容
3. jenkins-pipeline-scripts 預設       ← 無自訂時使用
```

---

## 版本管理

**策略：`@main` 單一真相**（1-developer 環境）。各專案永遠引用 `@main`，升級＝commit 到 main。

```bash
# 1. 更新 CHANGELOG.md（變更歷史的單一真相）
# 2. commit 到 main → 所有專案下次 build 自動取得最新版
# 3. （選用）打 audit tag，僅供歷史查閱，不用於引用
git tag vX.Y.Z -m "vX.Y.Z - 說明" && git push origin main --tags
```

- 各專案 Jenkinsfile 引用 `@Library('jenkins-pipeline@main') _`，**無需**手動更新版本號。
- 變更歷史見 [`CHANGELOG.md`](./CHANGELOG.md)（本 README 不再重列版本表，避免多處漂移）。
- 應用程式（各專案）版本號由 `common/version.sh` 統一解析（`VERSION` 檔 > 語言原生 > CHANGELOG > git）。

---

## 相關專案

| 專案 | 說明 |
|------|------|
| [claude-project](https://github.com/ShibaDev2026/claude-project) | Spring Boot 後端，引用本 Library 的 CI/CD 範例 |
