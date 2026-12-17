# 新產品 Jenkins 開案範本

這份範本從 Shiba App 1.1.62 的正常發布取出共用契約。當時使用來源 #457、候選 #272、協調器 #313 與 Owner #138。編號只說明證據來源。開案預設只有來源宣告，沒有派工、發布或部署權限。

## 建立和核對

1. 由維運取得已審核的 Shared Library 確切提交，使用乾淨的 checkout。另存 [profile.example.json](profile.example.json) 至目標目錄外，填妥產品、倉庫、來源、負責人、鎖檔、測試名稱、固定工具映像摘要和憑證 ID。絕不放入密碼、Token 或私鑰。
2. 從 Library 根目錄執行下列指令。由平台核准紀錄提供 APPROVED_LIBRARY_COMMIT。OWNER_PROFILE 是維運持有的檔案。NEW_PROJECT 是尚未存在的絕對路徑。初始化不會覆寫既有檔案。
3. 將產品的版本檔與鎖檔放入新目錄，依實際分工補上產品專有規則，再跑 check。將宣告與 Jenkinsfile 摘要附在派工審查中。若有既有專案，在新目錄產生範本供比對，保留該產品的現行政策和設定。

~~~sh
python3 -IB starter/admission.py init --profile "$OWNER_PROFILE" --library "$APPROVED_LIBRARY_COMMIT" --target "$NEW_PROJECT"
python3 -IB starter/admission.py check --profile "$OWNER_PROFILE" --library "$APPROVED_LIBRARY_COMMIT" --target "$NEW_PROJECT"
~~~

核對工具驗明實際 Library 版本、範本來源、政策路由、工作與倉庫、工具映像、版本檔及鎖檔。check 不建立 Jenkins 工作，不簽章，也不代表憑證已有效或產品已登錄。

## 欄位與交接

- product 使用小寫專案名稱。repository、sourceId、sourceJob 和 artifactNamespace 必須與專案一致。來源僅接受經審查的 main 或 develop。requiredTests 是檢查名稱，不是可執行的指令。
- 暫無交付需求時，delivery 留為 null。需要交付才填下列欄位。來源、讀取、寫入、證據四個身分須分離。交付宣告只列需求，產生的 Jenkinsfile 仍只會呼叫受限來源入口。
- 協調器與部署 Owner 由平台另案登錄。正式候選只建置一次，需核對來源、簽章、映像摘要、掃描、Nexus 讀回及部署回執。缺少專案自己的維運、回退與授權政策就不得啟用。
- 首次接入依[共用準則](../docs/CI-CD.md)審查固定 Library 中的允許清單、產品轉接程式、JCasC、節點供應端和憑證範圍。使用受限隔離派工驗證正常接續、拒絕錯派及回退後才可正式登錄。新專案無法借用既有專案的執行身分。

~~~json
{
  "project": "example-media",
  "candidateJob": "example-media/prod",
  "coordinatorJob": "operations/example-media-release",
  "ownerJob": "operations/example-media-owner",
  "rollbackJob": "operations/example-media-rollback",
  "registry": "registry.internal",
  "pullCredentialId": "example-media-pull",
  "pushCredentialId": "example-media-push",
  "evidenceCredentialId": "example-media-evidence"
}
~~~

## 驗證範圍

[檔案測試](test_admission.py)使用合成產品。[派工測試](../resources/scripts/common/product-admission.test.groovy)核對可信識別、拒絕案例、CPS 編譯與第二個合成產品的候選交接。[歷史交接驗證](verify-pilot.groovy)讀取指定的 Jenkins 產品封存和原發布驗收目錄，核對既有回執的一致性。正式驗簽與 Nexus 寫入讀回仍由原受管流程負責。
