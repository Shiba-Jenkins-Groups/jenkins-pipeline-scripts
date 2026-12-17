# Jenkins Shared Library 工作入口

先讀 [AGENTS.md](AGENTS.md)、[共用準則](docs/CI-CD.md)與適用的產品發布準則。新專案用[開案範本](starter/README.md)，不沿用歷史專案的節點、憑證或發布例外。維運端須核對受信任的完整 Library 提交與對應派工權限。既有專案維持各自登錄版本。

## 應用程式版本契約（各專案 artifact 命名用）

由 `common/version.sh` 的 `resolve_app_version` 統一解析，優先序：

```
1. VERSION 檔（專案根目錄，跨語言統一契約，opt-in 最高優先）
2. 語言原生來源（Java: pom.xml <version>；Node: package.json version；Go: 無）
3. CHANGELOG.md 首個 ## [x.y.z]
4. git describe --tags
5. 0.0.0（保底）
```

- **未放 `VERSION` 檔＝行為與舊版完全一致**（Java 走 pom.xml、Node 走 package.json、Go 走 CHANGELOG/git）。
- 要跨語言統一版本來源，只需在專案根目錄放一行版本號的 `VERSION` 檔。
- ⚠ Java 若採 `VERSION` 檔：pom.xml 需設 `<version>${revision}</version>` 並 `-Drevision=$(cat VERSION)` 建置，否則 artifact 命名會與 jar 內部版本分歧（SRP：命名歸命名、建置歸建置）。
