# Shiba 1.1.64 原生 Owner 交付

此變更提供[獨立交付查驗與簽發函式](../resources/scripts/common/release-omlx-owner-delivery.py)，尚未接上現場的受管簽發服務。沒有直接執行入口，不能用它啟動 Jenkins、切換 App、安裝 Owner 或執行回退。共用派工遵循[共用契約](/Users/surpend/Developer/jenkins/pipeline-scripts/docs/CI-CD.md)及[本次產品準則](/Users/surpend/.codex/worktrees/omlx-offline-1219/shiba-go-ditch-api-project/docs/standards/ci-cd-release-operation-policy.md)第 2.4 節。

## 交付條件

1. 限本次 Shiba App 來源、前一個 PROD 提交及已鎖定的兩個 Library。原部署簽章、promotion、finalization 和本次完整交付證據均須通過。只離線核對已封存的產品入庫回執，不查詢主機服務或讀取其核准設定。無法分辨普通發布、補登、重用、復原或重驗時拒絕簽發。
2. 隔離供應者須從同一建置取得原始 OCI 包的唯讀副本並驗明來源，保留到交付查驗結束。禁止由已發布映像另行匯出、重建或重新封裝。比對整包大小與 SHA-256、manifest、config、各層和 Docker 相容清單，核對 Linux App 與同包 macOS Owner 的內容和身分。核對原 #4 的公開簽章和已審核的九個產品隨附腳本。舊版共用程式不能覆蓋新版。
3. 供應者須持有獨立核准的簽發 Library 完整提交與審核摘要，限定唯一工作、同次上游、佇列與建置，提供不可重用的受管授權。受管方以完整工作清單排除其他類型及混合模式，交出原本的兩份回執。這些值、金鑰與簽發函式不能來自產品、使用者建置參數或未驗證的工作目錄。簽發器只能存取本次產品交付所需證據，沒有 Docker、部署或主機設定權限。
4. 簽發方須以原 Ed25519 交付信任根，在持久化記錄單次請求後簽發。失敗、逾時及不明結果都保留紀錄，禁止重簽。每次回讀驗簽。簽章只證明成品交付，不含啟用或回退權限。主機端另以獨立啟用信任根核准設定、共用程式切換與前版保存。
5. 目前正常排空窗口只接受原候選與部署兩個下游。新增簽發工作須先完成受管供應端、完整派工清單、隔離正反驗收、重啟持久性、撤回及回退驗收。既有工作與綁定不變。若上游版本或 Library 改變，必須同步審核本次固定值。

## 離線測試

在本版本根目錄執行 `python3 -IB resources/scripts/common/release-omlx-owner-delivery.test.py`。測試使用不可執行的合成內容。測試不持有交付私鑰，不會送出簽章或部署。
