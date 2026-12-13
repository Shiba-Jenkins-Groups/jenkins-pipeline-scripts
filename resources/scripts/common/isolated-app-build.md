# App 正式候選的離線編譯入口

[ciPipeline](../../../vars/ciPipeline.groovy) 只有在明確選用 `isolatedAppCandidate:true` 時才轉至 [獨立派工](../../../vars/isolatedAppCandidate.groovy)。限 App prod、受控單一候選、Nexus 取件、協調器掃描與容器驗證。缺件、未授權或逾時均中止。未選配的工作保持原路由。不得用此 checkout 取代已在 develop 使用的來源 Library 而遺失既有受限派工。

- 專屬 `shiba-app-prod-offline` 的工作區固定為 `/home/jenkins/agent/workspace/isolated-app-prod`。維運端從同一工作提供已核准的 `.pipeline/source.pack`、`.nexus-deps/{bundle.tar,receipt.json}` 及唯讀 `/run/shiba-app-compile/admission.json`。工作區須滿足 App 原有磁碟門檻。唯讀 `/opt/shiba/library/scripts` 及 `/opt/shiba/isolated-builder` 由受管端核對交付版本和所有檔案。
- [編譯器](isolated-app-build.py) 從限定輸入重建同一 Git 物件，在離線模式還原 SDK、執行 coverage、完整 Fast Contract、Owner 產物檢查與打包。保留受控候選、JUnit 和取件證據。任何階段失敗即停止，不能在此入口自行豁免、建立標籤或發布。
- 專屬 `shiba-app-prod-transfer` 只接收本次摘要、候選清單與 14 檔的受限封存。受管端在收到 `request.json` 後執行 managed-compose-config 的 `tools/isolated-builder/app_submit.exchange`。僅在獨立授權且 Registry 全部讀回通過後交付原格式 `image-ref.txt`。受管端契約見該目錄的 `app-candidate.md`。兩個節點必須按本次 queue、build 及 run 建立，完成或失敗皆由供應者回收。
- [協調器](release-evidence.py) 以本次 queue、受信 Library 與 App source pack 核對來源。舊流程的 Docker Build 改由 Independent BuildKit 產出封存。Runtime Image Verification 需核對獨立 VM 的非 root、空白資料庫、心跳、正常結束及清理回執，並確認 Registry 讀回相同的 manifest。只有既有專用協調器啟用 [隔離驗證規則](release-gate.py)。原本的三項正式掃描仍為必要條件。
- 本候選尚未啟用，受管派工、節點供應、獨立簽章、Registry 寫入及共用環境驗收仍待交付。它不會部署 App。禁止把模擬回執列為共用環境切換依據。

離線驗證使用 `python3 -IB resources/scripts/common/isolated-app-build.test.py --builder "$REVIEWED_ISOLATED_BUILDER"`，另以 Jenkins 所附 Groovy 與外掛 classpath 執行 `resources/scripts/common/isolated-app-ci.test.groovy` 以及原有 `release-candidate-ci.test.groovy`。這些測試使用暫時 Git 來源、合成編譯結果與模擬 Groovy DSL。
