# 共用 CI/CD 接入與受控發布準則

2026-12-17 修訂，適用共用 Shiba Jenkins 的新產品、既有產品、新分支及派工機制變更。產品倉庫的 `AGENTS.md` 應連到本準則及該產品自己的發布政策。平台規則管派工和隔離，產品政策管測試、可發布分支、觸發、交付、部署和回退。授權以當次明確範圍為限。

先讀目標 checkout 的 `AGENTS.md`、共用準則及產品政策。查明當次來源、Jenkinsfile、固定 Library、JCasC 和供應端是否屬於同一核准配置。先引用既有簽章及驗收回執。只有資料缺漏、已變動或互相矛盾時才做必要核對。若版本不合或新專案還沒有政策，先補齊接入，停止受影響的建置或發布。文件修改本身不觸發 CI 或授權改派。

## 目前可派工範圍

下表描述已交接的入口。版本以當次核准的精確 commit 為準。2026-12-15 交接使用的 Library 為 App `107a5c532aa5b8b1fe85231a9e12b107c8b9dc18` 與跨產品 `1f832c9495b4184453859a25d4ada6875ba0db2d`。這兩個值供核對歷史基線，升版要更新實際綁定和回退證據。

| 工作及分支 | 入口與驗證重點 |
|---|---|
| Shiba App `develop` | `restrictedAppDevelop()`。來源、Nexus 取件、離線靜態掃描、編譯與測試分開。成功只代表來源通過。 |
| Shiba App `prod` | 授權操作者選定成功的 develop build 與完整 commit，啟動固定 coordinator。promotion 後由 `ciPipeline` 的受限 `isolatedAppCandidate` 路徑執行。已接上候選與受管交付，舊 prod 索引保持禁止自動觸發。1.1.62 已完成正常入庫及部署驗收。 |
| Recognition `prod` | `restrictedProductPipeline`，保留手動 image CI、可達性掃描、不可變映像與本產品的 Manifest／Owner 契約。DEV 仍依產品政策處理。 |
| Claude `develop`、`main` | `restrictedProductPipeline`，分支獨立派工，保留 Maven、OWASP 與各自的驗證。 |
| Woof `main` | `restrictedProductPipeline`，沿用該產品的安裝腳本與 Dockerfile。 |
| Claude `prod`、Woof `develop`／`prod`、其他新增工作 | 即使 JCasC 可探索也未獲專用派工。不得借用其他分支。先走下節接入。 |

### 產品設定與共用檢查

1.1.62 的正常發布證據為 develop #457、候選 #272、協調器 #313、Owner #138。這組編號只供回歸驗證。後續派工須依該次工作、分支、來源、佇列和完整摘要決定。保留原始簽章、Nexus 首次入庫和 Owner 回執。

本版的 [Shiba App 設定](../src/shiba/products/ShibaApp.groovy) 集中保存來源識別、SCM 引用、分支、工作區、執行身分與受管節點。[分支准入](../src/shiba/source/ProductRoute.groovy) 只接受已登錄的組合。[交付核對](../src/shiba/delivery/CandidateEvidence.groovy) 根據可信設定驗證映像位置、實際工作、交接及執行身分。不得從產品工作區選憑證、代理或發布權限。不同產品須分別驗證和啟用。現用協調器與部署端仍由各自的固定版本與簽章政策管理。

Go 編譯可採經維運準備與獨立核准的唯讀依賴快取。輸入必須綁定產品、Worker 映像、平台、SDK、鎖檔和編譯選項。每次工作獨立還原，無匹配核准時冷建置。損毀或身分不符時停止。禁止從候選工作回收可寫快取、執行檔、覆蓋報告或測試結果。映像直接封裝本次核對過的執行檔，後續執行期驗證、掃描、簽章與部署沿用同一映像摘要。

### 新產品和分支的接入

開案先使用[新產品範本](../starter/README.md)。從精確的 Library checkout 執行 init 與 check，保存產品宣告和 Jenkinsfile 摘要。兩者只處理檔案。[受限來源入口](../vars/registeredProductSource.groovy) 另依受信任清單、Jenkins 與維運綁定決定是否派工，未登錄的工作在配置節點前拒絕。既有專案沿用已核准的分支與觸發條件，新產品不繼承舊專案的正式交付權。

1. 建立產品 `AGENTS.md`、發布政策及版本來源。登錄來源倉庫、可信分支、可執行的工作、語言與鎖檔、測試／掃描、健康契約、產物命名空間、必要的憑證引用、部署責任人及回退方式。產品沒有部署需求時保留純來源 CI。
2. 先核對受管入口是否支援該產品。舊版 `ciPipeline()` 仍可能要求已撤除的 `ci-image-builder` 或 `ci-untrusted`。禁止複製舊範例、浮動 `@main`、App 專用旗標、例外、憑證或任意節點標籤。新增跨產品路徑時，同步審查 `ProductDispatch`、`ProductInbox`、主機端 `ProductDispatchGuard`、各階段的節點及憑證範圍。僅改 Jenkinsfile 或加入 JCasC 清單不會取得派工權。
3. 固定經審查的完整 40 位 Shared Library commit。依產品契約核對 job、SCM 來源身分、分支、Jenkinsfile 摘要、精確來源與 Git tree、queue／build 和受管供應端。映像採核准 digest。版本更新須配套更新受影響的驗證、派工及回退設定。控制器全域預設值不能作為核准證明。
4. 依下節完成 JCasC 與 Job DSL 渲染。未核准的工作保持不派工。以無發布權限的隔離工作驗證正確派工、錯派拒絕、節點撤回及回退。相同機制沿用有效驗收，只補差異。不推進產品分支、不使用真實發布進行試跑。
5. 核准後才由受管入口啟用，讀回有效的工作、觸發條件、受限節點、簽章綁定及無意外建置。分開記錄「已設定」「已隔離驗收」「已切換」及「正常發布已驗收」。新產品不得僅因探測到語言就自動獲得交付或部署權限。

### 不可退回的邊界

- Controller 維持零 executor、`EXCLUSIVE`、無 Docker Cloud、無共用引擎 socket 或遠端引擎設定。只負責協調及准入。重建後要確認新身分及各供應端的綁定。回退保留隔離原則。
- 相依套件、SDK、基底映像及掃描資料由受管入口透過 Nexus 供應。編譯與測試節點離線，沒有共用 Docker 控制權、部署或簽章憑證。SCM、Jenkins 控制通道、Harbor 交付與維運更新各按核准用途處理。取件失敗不得直接改走公網。
- 映像交給獨立受管建置端。跨產品工作分開使用 `compile-offline`、`image-relay`、`delivery`。編譯及移交證據指向同一來源與候選。限專用交付節點依產品授權取得必要憑證，禁止讓來源程式在此接觸憑證。部署端只接收核准成品。
- 候選只建一次。掃描、交付與部署核對同一 digest。環境設定於執行期注入。Trivy 使用受管刷新且仍有效的同批唯讀漏洞庫，不允許停用掃描或放寬資料時效。共用 Harbor 全部出口是否已受控須另看網路切換回執。
- Harbor 持續在線，由維運獨立管理。版本發布、取消和失敗收尾都不得自動啟停整套 Harbor。依賴不可用時停止受影響的工作，保留掃描器歸還、派工恢復及必要的健康查驗。臨時節電指示只限當次維護。Harbor 寫入帳號由維運獨立管理。發布準備自動評估可用期限，續期需有本次維運授權。Jenkins 不取得 Harbor 管理權。
- 依產品政策保留原始結果。`UNSTABLE` 僅能由授權審核入口處理，禁止自行改判。失敗、必要證據不足或身分不符時停止相依動作。修復、重試與回退依現有授權範圍及次數辦理。

## 產品 CI/CD、主機維運與執行期邊界

| 責任方 | 職責 |
| --- | --- |
| 產品 Jenkins CI/CD | 建置、測試、掃描及打包應用程式。計算產品自有成品的 SHA-256，將成品、指紋清單及交付證據上傳 Nexus。測試使用隔離環境、測試資料或服務替身，結果與任何部署目標主機的狀態無關。 |
| 基礎設施維運 | 專案範圍外主機服務（Out-of-Scope Host Services）由系統管理員依組織政策獨立安裝、更新及核准。包括外部推論引擎（如 oMLX）、OS 套件、驅動程式、主機端 Agent 及獨立維運的共用服務。這些服務及其版本、成品與指紋均在產品 Git 程式碼與建置依賴範圍之外。 |
| 產品執行期 | 若組織政策要求在啟動或重啟時查驗某項外部服務，僅可在執行期量測實際使用的檔案 SHA-256，向指定的單一事實來源即時查詢，例如 Nexus API。查到完全相符的核准指紋才放行該次須查驗的啟動。 |

- Jenkinsfile、Shared Library、CI/CD 掃描、建置腳本和建置參數嚴禁查詢、監控、快取、追蹤、寫死或鎖定專案範圍外主機服務的版本或 SHA-256。產品 Pipeline 不負責此類服務的核准或續簽。產品映像與執行檔須保持與主機服務版本無關（Environment-Agnostic）。外部主機服務的更新或查驗結果不得觸發產品重新建置、打包或發布。
- 採用 Nexus 時，由維運將核准檔案放入專用核准庫，採用 Nexus 依檔案內容計算的 SHA-256。產品對外部主機指紋的設定只保留 API 查詢入口。執行期查驗使用維運管理的唯讀存取權限，靜態設定不得保存外部服務的版本或指紋白名單。
- 現行產品的來源、鎖檔、隨成品交付的相依套件、建置工具鏈及產品基底映像仍可固定版本或 digest。發版證據可以固定自有成品的 SHA-256 與 OCI digest。

## 版控及責任

Shared Library 的受管來源為 `https://github.com/Shiba-Jenkins-Groups/jenkins-pipeline-scripts.git`。Jenkinsfile、Library、JCasC、節點供應程式及 Owner 是分開的版控邊界。每項只交付核准的差異並記錄其生效版本。舊 checkout、本機鏡像或文件所在分支都不能取代核准的執行版本。

## Jenkins JCasC 註冊

新專案不會因為存在 Jenkinsfile 就自動成為受管理 job。必須在 `jenkins-config/system/jenkins.yaml` 的 multibranch registry 加入明確項目：

```groovy
[
    name: 'new-project',
    owner: 'GitHubOwner',
    repo: 'new-project',
    includes: 'develop',
    discoverPR: false,
    scriptPath: 'Jenkinsfile',
    scmCredentials: 'github-new-project-scm-status'
]
```

套用前須通過 JCasC 結構檢查及 Job DSL 渲染。檢查任何受簽章保護的設定檔摘要變更並配套換綁。先在隔離 Jenkins 驗證重啟後仍保留觸發、憑證引用、並行限制及保留規則。套用後讀回 job config，確認 repository、credential、branch discovery 與 Jenkinsfile path。feature／PR discovery 涉及不可信 Jenkinsfile 邊界，沒有 trusted remote Jenkinsfile provider 前不得只為方便而全域開啟。

## 產品交付終點與現行部署

```text
產品來源 → 建置、測試與掃描 → 打包與計算自有成品指紋 → Nexus 成品與交付證據
```

產品版號、source commit、build 與成品 digest 要能互相追溯。branch candidate 可依產品政策保留原始 `UNSTABLE` finding，由固定 coordinator 驗證後分類。`FAILURE`、`ABORTED`、缺必要證據、scanner 錯誤或未核准 finding 均不得放行該產品成品。

Shiba App 現有流程依產品準則執行 source CI、promotion、PROD 成品建置、掃描及 finalization，容器仍交付至既有 Harbor。後續 deployment request、專用 PROD owner job、部署入口、主機查驗與 runtime receipt 是現有受管部署路徑。主機服務由維運獨立管理，產品 CI 不負責其核准。發版成品完成以 Nexus 證據為準，實際部署完成以 owner 的 runtime receipt 為準。

## 目前的可重用性界線

新產品只能採用已完成接入的受限入口。Shiba App 的現行 auto-release／PROD owner 路徑是產品專用的既有實作。需要沿用或遷移這條路徑時，須考量以下限制。

- `autoReleasePipeline.groovy` 仍固定 Shiba App product、GitHub remote 與 job identity。
- release evidence、gate、promotion 與 finalization scripts 仍含產品 identity 驗證常數。
- JCasC 的 coordinator、prod-trigger suppression、folder credentials 與 owner deploy job 是產品專用定義。
- PROD runtime root、Docker engine、部署腳本、SQLite owner locking domain、健康檢查與 receipt 由部署端管理。產品 CI 測試使用自身的隔離環境。
- `GO-2026-5932` 是 Shiba App 的條件式不適用規則；任何新專案都不得繼承。

新專案完成受管登錄及驗收後才可執行對應的 branch CI。若要接入既有自動部署路徑，須先完成下一節的產品化條件，並遵守本文件的建置與執行期邊界。

## 沿用既有 auto-release 路徑時的產品化條件

1. 將 product、remote、branch jobs、deployment job 與 artifact namespace 改為顯式且經 allowlist 驗證的設定，不接受任意字串直接進 shell、URL 或 job path。
2. 每個產品建立獨立 release policy、folder-scoped credentials、approval/receipt keys 與持久 state directories；不同產品不得共用 claim、簽章或 finalization state。
3. 定義產品自己的唯一 runtime owner、deploy entry、lock、backup/migration、health、smoke 與 rollback 授權邊界。
4. 對 prod branch 套用持久化的 trigger suppression，確保 PROD CI 只能由 coordinator 觸發一次。
5. 用至少第二個產品 fixture 執行 Shared Library tests，證明沒有 Shiba 名稱、remote、credential、路徑或漏洞例外洩漏。
6. 先建立 disabled coordinator／owner jobs，完成無正式 merge／PROD 權限的隔離 rehearsal，再經該產品明確授權啟用。
7. 專案根目錄 `AGENTS.md` 必須連到自身 CI/CD policy；該 policy 需明定授權、queue/build 綁定、UNSTABLE 分類、immutable identity、唯一 deploy entry、失敗停止與發布後驗證。

這些是安全接入條件，不是可以略過的安裝步驟。Shared Library 的通用化屬 Pipeline/JCasC 工程變更，需獨立審查與授權。

## 產品 CI 驗收清單

- [ ] Jenkinsfile 明確引用核准的完整 Library commit，實際解析值及受管派工綁定相符。
- [ ] 受限節點可領用及撤回，未授權分支與錯誤來源被拒。Controller 和編譯節點均無共用引擎控制權。
- [ ] 取件走核准入口。Nexus 中斷且未命中時停止，保留掃描與交付權限分離。
- [ ] JCasC check 通過；live multibranch config 與版控設定一致。
- [ ] develop queue item 綁定到唯一 build，checkout exact commit。
- [ ] 產品建置、測試、掃描及成品證據完整。隔離驗證依產品契約執行，測試與目標主機無關。
- [ ] GitHub status 使用產品專屬最小權限 credential，pending/final 回寫無 403。
- [ ] 採用 K3D 隔離測試時，建立 namespace 前完成該隔離環境的容量檢查。
- [ ] Nexus 產品成品、指紋清單及交付證據綁定同一組 version、commit 與 build。
- [ ] Jenkinsfile、建置腳本和共用 Library 無外部主機指紋查詢、追蹤、快取或硬編碼。維運更新相容套件時，產品成品可沿用。

### 既有受控路徑的交接證據

- [ ] App coordinator 只接受授權操作者指定的成功 develop build 與完整 commit，或另行授權的事故續接入口。PROD build 取用 promotion 的 exact merge commit。
- [ ] owner 依適用的產品準則驗證簽章 request，並在唯一 owner locking domain 執行受管部署。
- [ ] 部署結果以 runtime 身分、健康與該產品要求的驗收回執判定。暫存資源及鎖按原流程回收。

### 下一次正常發布的入庫驗收

Shiba App 以 `nexus-delivery-evidence.json` 中 `payload.status=VERIFIED` 且 `payload.disposition=published` 為首次正常自動入庫的證據。對照同一次版本、source／promotion commit、PROD build、digest 及 SHA-256，確認 Pipeline 已讀回成品和含 `SHA256SUMS`、原始 `promotion.json`、`finalization.json` 的封存。`already-present` 只證明既有封存可讀。缺件、身分不符或歸檔為 `UNSTABLE` 時記錄待修，獨立列出 Owner 結果。禁止補發測試版本。正式驗收後才從已驗證的版本抽取 Starter Template 並納入技術檢查。

## 參考實作位置

- App 來源與候選使用 `vars/restrictedAppDevelop.groovy`、`vars/isolatedAppCandidate.groovy`。
- 跨產品使用 `vars/restrictedProductPipeline.groovy`、`src/shiba/source/ProductDispatch.groovy` 和 `src/shiba/source/ProductInbox.groovy`。

- `vars/ciPipeline.groovy` 在此 App 版本只保留隔離候選入口。既有跨產品工作依各自的固定版本和受管入口執行。
- branch policy：`resources/scripts/common/branch-policy.sh`
- candidate evidence：`resources/scripts/common/release-candidate.py`
- trusted evidence collection：`resources/scripts/common/release-evidence.py`
- release gate：`resources/scripts/common/release-gate.py`
- promotion：`resources/scripts/common/release-promotion.py`
- finalization：`resources/scripts/common/release-finalization.py`
- coordinator：`vars/autoReleasePipeline.groovy`
- owner deployment：`vars/prodDeploymentPipeline.groovy`
- Shiba App 特定啟用與風險紀錄：`docs/auto-release-local.md`
- Jenkins jobs/Shared Library source：`jenkins-config/system/jenkins.yaml`

新接入或切換須先證明實作符合本文件。既有發布沿用已生效的產品準則與受控驗證。發現與新邊界不符時，記錄待解耦項目，依授權修正及驗收後再切換，文件更新不代表實作已生效。
