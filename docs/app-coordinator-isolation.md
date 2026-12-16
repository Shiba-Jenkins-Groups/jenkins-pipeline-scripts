# App 正式協調器隔離交接

目前為可離線驗證的候選。只有受管 Job DSL 的 App 協調器明確綁定 `shiba-app-release-coordinator`，且實際節點同名，才使用 `registry-v1`。節點須專用、一次只接一個受信工作。編譯、測試、Registry 寫入、Scanner 備料與部署由各自的受限身分承接。不得把來源節點重新命名後用來保管簽章金鑰。

## 交付前提

* 由維運方先在隔離 Jenkins 核對受信工作定義、無 Docker 或 BuildKit 控制權、代理限流、連線目的、狀態目錄及掛載。三個 App 協調、部署與回退工作同時固定新 Library，保留舊版三份定義及 JCasC。沒有健康且可回退的新供應者時維持原派工。
* [受限取件](../resources/scripts/common/release-registry.py) 只接受完整 App PROD 候選及固定的 Harbor 入口。用獨立的 `shiba-app-release-harbor-pull` 讀取該版 manifest、設定與全部層。拒絕轉址、換標籤、digest 或大小不符、平台及版本不合。Jenkins 應將此帳號限於受信任的發布資料夾，產品分支不得讀取。Harbor 本身只授予此 App project 的 pull。真實掃描 API 仍使用原掃描身分。
* [掃描器](../resources/scripts/common/scanner-db-manager.py) 在 `--isolated` 模式只接受當批受控維運掛載。根目錄 `/run/shiba-release-scanner` 是單一唯讀掛載。維運端提供 `refresh.json` 與兩套 Trivy 庫的實際讀回、Nexus 私有來源回執、受管 SDK、govulncheck、已展開的 Go 漏洞庫及相依快取。掛載的 go.mod、go.sum 摘要須與本次候選從 Jenkins 取得的相依回執吻合。過期、發行作業編號或掛載錯誤會停止，禁止改用舊引擎。
* [隔離掃描](../resources/scripts/common/release-isolated.py) 按完整摘要提供單一唯讀迴圈端點給 Trivy，掃描後即關閉。保留原生 RepoDigests、ImageID、各層資訊及 App 套件清單。Go 工具在核對後使用臨時 SDK 及指定離線資料，不向外下載。Harbor 掃描後重新核對批次、時效和實際 scanner 版本。三項原生報告及既有核准規則不變。
* Go SDK、編譯快取、`TMPDIR` 與 `GOTMPDIR` 均使用本次協調器工作區內獨立的私有目錄，放在來源目錄外，結束或失敗時清除。保留系統 `/tmp` 的容量和禁止執行限制、唯讀相依快取與工具雜湊檢查。隔離掃描若發生未分類例外，僅回報步驟與錯誤代碼，不輸出原始例外、路徑或憑證，也不繼續發布。
* 定版、受控重建與原成品續接前重新核對本次私有 OCI，原有簽章、時效、上游、來源、Nexus、部署及回退檢查仍適用。Owner 預載及實際部署需由現有 [部署入口](owner-image-preload.md) 另行檢查。完成即移除當次工作目錄。
* 既有綁定仍使用原路徑。正式切換後不允許自動切回，需由受管人員停止派工，核對完整舊定義和回退依據，依逆序成對復原。維運演練不觸發產品發布、簽章或下游。

## 驗收範圍

Python 測試涵蓋 OCI 輸入、單一端點、憑證分離、掃描工具、時效及錯誤路由。Groovy 離線模擬涵蓋一般、續接、重建與回退路徑。仍須在共用 Jenkins 供應專用節點，核對正式維運提供的唯讀材料，及以授權的無發布工作完成驗收。下次正常發布才驗收 Nexus 產品回執。
