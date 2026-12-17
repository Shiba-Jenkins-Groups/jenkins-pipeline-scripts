# App 正式候選的離線編譯入口

[ciPipeline](../../../vars/ciPipeline.groovy) 只有在明確選用 `isolatedAppCandidate:true` 時才轉至 [獨立派工](../../../vars/isolatedAppCandidate.groovy)。限 App prod、受控單一候選、Nexus 取件、協調器掃描與容器驗證。缺件、未授權或逾時均中止。未選配的工作保持原路由。不得用此 checkout 取代已在 develop 使用的來源 Library 而遺失既有受限派工。

- 專屬 `shiba-app-prod-offline` 的工作區固定為 `/home/jenkins/agent/workspace/isolated-app-prod`。維運端從同一工作提供已核准的 `.pipeline/source.pack`、`.nexus-deps/{bundle.tar,receipt.json}` 及唯讀 `/run/shiba-app-compile/admission.json`。工作區須滿足 App 原有磁碟門檻。唯讀 `/opt/shiba/library/scripts` 及 `/opt/shiba/isolated-builder` 由受管端核對交付版本和所有檔案。
- [編譯器](isolated-app-build.py) 從限定輸入重建同一 Git 物件，在離線模式還原 SDK、執行 coverage、完整 Fast Contract、Owner 產物檢查與打包。保留受控候選、JUnit 和取件證據。任何階段失敗即停止，不能在此入口自行豁免、建立標籤或發布。
- 專屬 `shiba-app-prod-transfer` 只接收本次摘要、候選清單與 14 檔的受限封存。受管端在收到 `request.json` 後執行 managed-compose-config 的 `tools/isolated-builder/app_submit.exchange`。僅在獨立授權且 Registry 全部讀回通過後交付原格式 `image-ref.txt`。受管端契約見該目錄的 `app-candidate.md`。兩個節點必須按本次 queue、build 及 run 建立，完成或失敗皆由供應者回收。
- [協調器](release-evidence.py) 以本次 queue、受信 Library 與 App source pack 核對來源。舊流程的 Docker Build 改由 Independent BuildKit 產出封存。Runtime Image Verification 需核對獨立 VM 的非 root、空白資料庫、心跳、正常結束及清理回執，並確認 Registry 讀回相同的 manifest。只有既有專用協調器啟用 [隔離驗證規則](release-gate.py)。原本的三項正式掃描仍為必要條件。
- 正式接入需逐一登錄分支 Library、Jenkinsfile 和受管工具。來源驗證只證明 develop 派工。正式候選效能和推送結果須由下一次獲授權的正常發布回執核對。

## 各階段的執行邊界

| Jenkins 階段 | 實際執行 |
| --- | --- |
| App source admission | 綁定受管供應端交付的 Git pack。編譯節點全程離線。 |
| Secret Scan | 查驗與同次原始碼綁定的完整歷史掃描。 |
| Nexus dependencies | 在空白工作區校驗並展開 Git pack，核對 commit 和 tree，還原 SDK、相依套件與選配的唯讀 Go 套件快取。 |
| Offline App compilation | 保留全套件編譯檢查。以 CGO 關閉產出一次最終 App 執行檔。 |
| Test | 執行 vet、Go 測試與 coverage。測試固定使用 `-count=1`，產生 JUnit。 |
| Fast Contract Test | 執行完整契約測試及 Owner 成品驗證。 |
| Package / Publish / Tag | 重新核對最初的執行檔並封裝，發布與標籤權限仍歸協調器。 |
| Independent BuildKit | 只使用前一階段已核對的執行檔和同一份限定封存，映像內不再編譯。 |

Jenkins 保留上一階段回執的 SHA-256。下一階段執行前後均核對來源、輸入和已存在產物，拒絕略過、重播或置換。四路 Go 並行僅限指定的隔離 App 編譯節點。記憶體上限沿用 App 契約。未配置快取時從原套件編譯，指定快取損壞時中止。禁止跨工作共用可寫的編譯目錄或測試結果。

離線驗證使用 `python3 -IB resources/scripts/common/isolated-app-build.test.py --builder "$REVIEWED_ISOLATED_BUILDER"`，另以 Jenkins 所附 Groovy 與外掛 classpath 執行 `resources/scripts/common/isolated-app-ci.test.groovy` 以及原有 `release-candidate-ci.test.groovy`。這些測試使用暫時 Git 來源、合成編譯結果與模擬 Groovy DSL。
