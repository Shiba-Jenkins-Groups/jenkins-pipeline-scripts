# App owner 的受管映像預載

此變更預設關閉。只有固定版 [prodDeploymentPipeline](../vars/prodDeploymentPipeline.groovy) 的受管設定同時提供布林值 `imagePreload: true` 與 `harborPullCredentials` 專用唯讀憑證時，才會在一般 v2 部署前執行。使用原有 `dockerEngineId`、`libraryRevision`、`runtimeRoot` 及 `stateDirectory`。分支、建置參數、產品程式不能指定這些值。不得重用發行簽章、SCM 或 Registry 寫入帳號。共享環境仍需維運核實 Harbor 讀取權限、引擎到 Registry 及 token 服務的可信連線與出口限制。

## 操作契約

1. 既有 owner job 核對上游、簽章、Library 和精確來源後，將 [預載入口](../resources/scripts/common/release-image-preload.py) 放在受信任工作區。既有部署、事故重建、續接和回退不引入隱式取件。此入口不適用於首裝、前版停機或需要修復的使用情境。
2. 預載入口重驗簽章、時效、promotion／finalization、PROD 來源及固定儲存庫。握有生命週期鎖和既有部署狀態鎖時，核對未被領取的部署、原 App 健康狀態、前版已簽章成功回執、原容器、固定映像參照、引擎、RepoDigest、標籤及映像 ID。僅讀取容器掛載資訊，不開啟資料庫。
3. 只允許本地 Unix socket 的指定引擎。先查完整 `localhost:9290/shiba-go-ditch-api-project/prod/<version>@sha256:<digest>`。命中則比對後重用。僅當完整參照回覆 404，才以同一來源和指定 digest 呼叫引擎取件。憑證只在預載階段使用，以記憶體傳遞給本地引擎，不執行 Docker login。沒有標籤回退、重建、公開倉庫或自動重試。
4. 再核對候選、前版及時效後，簽出 `image-preload.json`。此時僅新增候選映像，不改執行中的容器，不領取部署。正式 [部署入口](../resources/scripts/common/release-deploy.py) 重新取得雙鎖，重驗部署要求、映像與該份預載回執，確認前版未變。通過後才進入既有 App 綁定與部署流程，將預載回執的 canonical SHA-256 納入簽章部署紀錄。
5. 異常時停止。保留原映像、紀錄及必要診斷。該入口不刪除候選或舊版，不自動回退。維運應在回退窗口內保留兩個版本，核對舊版映像 ID 和摘要仍可讀。事故回退仍走既有專用簽章、相容性檢查及人工授權，缺件或身分不符即停止。

## LOCAL 驗收範圍

以 Python 3.11 以上執行 `release-image-preload.test.py`、`release-deploy.test.py`、`release-recovery.test.py`、`release-app-binding-rollback.test.py`、`release-provisional-rollback-job.test.py` 和 `release-owner-library-routing.test.py`。測試檔均在 `resources/scripts/common`。暫存目錄使用目前帳號擁有的私人路徑，避免由其他使用者可寫入的上層目錄。以 Groovy 執行同目錄的 `release-normal-app-binding.test.groovy` 與 `release-provisional-rollback-job.test.groovy`，第一參數為 Library 根目錄。

2026-12-13 的一次性 Apple Virtualization.framework VM 使用無外部網卡的 LinuxKit、空白 Docker 引擎和迴圈 Registry v2，僅提供兩份合成 OCI 映像。以獨立測試簽章與臨時用戶驗證預載、重用、拒絕、正常停機及舊版映像原摘要重啟。由隔離測試器負責容器停啟。這只涵蓋映像交接，未經共用 Harbor、真實 App、資料庫或正式事故回退。精簡回執為本機 `validation/shared-cutover-readiness/owner-preload-local-20261213.json`。

### 已入庫候選的預載

受管設定將 App Owner 的預載與既有唯讀憑證綁定到同一份 JCasC 定義與工作設定。只有 [#135 領取前失敗](release-recovery.md#1161-已入庫尚未領取部署的單次續接) 這次額外允許由 #311 簽給 #136 的查驗。Owner 先驗簽，再以原摘要預載並核對 OCI 設定 ID、原版運作身分及部署尚未被領取。缺少預載回執時禁止領取。一般發布、已有失敗領取紀錄的復原及回退沿用各自原有契約。

#312 交付 #137 時，預載只接受已驗簽的 retry_136。原始狀態必須仍是 #136 的 FAILED，主機、舊容器、舊映像及新映像均須相符。沿用唯讀帳號與既有回退映像檢查。預載本身不領取部署，執行前須在鎖內重核上一筆狀態與新預載簽章。
