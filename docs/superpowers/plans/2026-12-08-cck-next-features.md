# cck 下一步功能提案

日期:2026-12-08
性質:提案文件,只供你決定要做哪些;文件中的項目都還沒有實作。

## 1. 摘要

cck 第一版(唯讀)已經能回答設計文件的問題 1、2:每個 session 載入的 skill 為什麼不同,以及各專案的 plugin 狀態、版本與來源層。這一輪審查**沒有延後任何重大變更**,所以第 2 節是空的。第 3 節列出 7 個新功能,全部維持唯讀,資料來源都已在這台機器上確認過。這些功能大多取自設計文件「其他同樣難管理的東西」那份清單,我依「能回答多少實際疑問、能沿用多少現有程式」排了順序。建議先做「Hook 總覽」與「skill 實際使用與清理候選」:兩者工作量都不大,而且直接接在現有的總覽與 session 檢視上。

## 2. 審查中延後的重大變更

這一輪審查交來的延後清單是空的(`[]`),所以沒有要你決定的延後項目。

設計文件「第二版(寫入)」與「之後再做」裡的項目,例如開關 plugin、`skillOverrides` 寫入、重新載入 session、跳到 tmux 窗格,在設計文件中已有規劃與實測順序,這裡不再重複。第 4 節只問一個相關問題:要不要先維持唯讀、繼續擴充檢視範圍。

## 3. 建議新增的功能

下表依優先順序排列。7 項**全部維持唯讀**:只讀檔案,只寫 `~/.cache/cck/`,不新增任何 `claude` 子指令呼叫。

| 序 | 功能 | 工作量 | 唯讀 |
|---|---|---|---|
| 1 | Hook 總覽與觸發紀錄 | 中 | 是 |
| 2 | skill / plugin 實際使用與清理候選 | 小~中 | 是 |
| 3 | MCP 與連接器狀態總覽 | 中 | 是 |
| 4 | Session 上下文組成(CLAUDE.md、MCP 說明、agent 清單) | 中 | 是 |
| 5 | 磁碟用量與可清理項目 | 小 | 是(只顯示建議指令,不執行) |
| 6 | 子代理(agent)來源分層與 session 比對 | 中~大 | 是 |
| 7 | 權限與自動模式設定的分層檢視 | 中 | 是 |

下面「已驗證」標出的路徑都在這台機器上實際讀過(2026-12-08)。

---

### 3.1 Hook 總覽與觸發紀錄(優先 1)

- **使用情境**:session 一開始就多出一段說明文字,或每回合結束都會跑某個指令,但不知道是誰掛上去的。設計文件也提到 `security-guidance` 已觸發數千次(`cck overview` 目前顯示 `5650x`)。
- **要回答的問題**:這個目錄生效的 hook 有哪些?各自來自哪一層(user / project / local / 哪個 plugin)?在某個 session 中實際觸發了幾次、花多少毫秒、有沒有失敗?
- **資料來源**:
  - 已驗證:`~/.claude/settings.json` 的 `hooks` 鍵(這台有 `Stop`、`Notification` 各 1 組,指令為 `node …/claude-ntfy.js`)。project 與 local 層是同一個鍵,沿用 `sources.read_settings_layers`。
  - 已驗證:`<installPath>/hooks/hooks.json`(`superpowers/7.0.2` 掛 `SessionStart`,matcher 為 `startup|clear|compact`;`security-guidance/2.0.23` 也有)。
  - 已驗證:對話紀錄的 `attachment.type == "hook_success"`(鍵:`hookName`、`hookEvent`、`command`、`exitCode`、`durationMs`、`stdout`、`stderr`,帳號同步 plugin 另有 `hookKinds`)與 `hook_additional_context`。所有對話紀錄合計各約 70 筆與 47 筆。
  - 未驗證:失敗的 hook 在對話紀錄中用什麼 type。這台的紀錄裡只看到 `hook_success`,所以失敗次數一律寫 `unknown`,等看到實際的失敗紀錄再加入。
- **UI/CLI 草圖**:
  ```
  $ cck hooks --dir ~/service/hpc-arena-server
  event          matcher                 src   from                 fired  avg ms
  SessionStart   startup|clear|compact   user  superpowers          33     87
  Stop           *                       user  security-guidance    33     146
  Stop           *                       user  settings.json        unk    ·
  Notification   *                       user  settings.json        unk    ·
  ```
  `fired` 取該目錄最新一份對話紀錄。互動介面的總覽在 plugin 列的說明列加 `hooks: SessionStart`;session 樹新增一組 `Hooks`。
- **實作規劃**:
  1. `sources.py` 新增 `plugin_hooks(install_path)` 與 `hook_events(transcript_path)`(沿用 `_attachments` 的串流過濾)。
  2. `resolve.py` 新增 `hook_table(dir)`,合併設定層與 plugin(只算生效中的 plugin)。
  3. `cli.py` 新增子指令 `hooks`(含 `--json`);`tui.py` 加說明列文字與 session 樹的分組。
  4. 測試:`tests/fixtures.py` 的假 HOME 加入 hooks 設定與含 `hook_success` 的對話紀錄;新增 `tests/test_hooks.py`。
- **工作量**:中。
- **風險/限制**:`stdout` 可能含私人內容,所以只顯示次數、耗時與結束碼,不顯示輸出內容。`command` 中的 `${CLAUDE_PLUGIN_ROOT}` 照原字串顯示,不展開。設定層的 hook 是否真的觸發,只有在對話紀錄有紀錄時才知道;不知道時寫 `unk`。

### 3.2 skill / plugin 實際使用與清理候選(優先 2)

- **使用情境**:設計文件的問題 3 是「skill 太多」。目前 `uses` 欄只有累計次數,看不出哪些 skill 從沒被叫用過卻佔了 token。
- **要回答的問題**:哪些 plugin 開著但從未使用,又佔多少 token?某個 session 實際叫用了哪些 skill?
- **資料來源**:
  - 已驗證:`~/.claude.json` 的 `pluginUsage`(`usageCount`、`lastUsedAt`)與 `skillUsage`(同上)。現有程式已讀取次數,還沒有用 `lastUsedAt`。
  - 已驗證:對話紀錄的 `attachment.type == "invoked_skills"`,`skills[]` 含 `name` 與 `path`(例如 `bundled:dataviz`)。最大的對話紀錄中有 33 筆。
  - 已有:`tok` 欄(`claude plugin details`,有快取)。
- **UI/CLI 草圖**:
  ```
  $ cck unused
  never used, on here (10):  tok  installed/last
    modern-web-guidance      696  2026-11-03
    claude-md-management     177  ...
  total: ~1.1k tokens per session from never-used plugins (+2 unknown)
  ```
  互動介面:總覽的 `uses` 欄可切換為「最後使用」日期;session 樹中叫用過的 skill 在 `d` 欄標 `u`。
- **實作規劃**:
  1. `sources.usage()` 一併回傳 `lastUsedAt`。
  2. `sources.py` 新增 `invoked_skills(transcript_path)`。
  3. `resolve.py` 新增 `unused_candidates(dir)`,依 token 排序。
  4. `cli.py` 新增 `unused` 子指令(或併入 `overview --unused`,見第 4 節的問題);`tui.py` 加標記。
  5. 測試:fixtures 加 `lastUsedAt` 與 `invoked_skills`。
- **工作量**:小~中。
- **風險/限制**:設計文件已記錄「使用次數為 0 者的最後使用時間其實是安裝時間」,所以欄名要寫 `installed/last`,不能寫成 `last used`。hook 與語言伺服器的次數單位與 skill 不同(設計文件「用量當參考」),所以清單只列有 skill 或 token 的 plugin,LSP 另列。只列候選,不給「該關掉」的結論。

### 3.3 MCP 與連接器狀態總覽(優先 3)

- **使用情境**:設計文件提到這台有 7 個 MCP 待授權,全來自從未使用的 `design` 與 `context7`。目前只有 session 說明列寫 pending / failed。
- **要回答的問題**:這個目錄會載入哪些 MCP server?各自來自哪個 plugin 或 claude.ai 連接器?哪些需要登入?哪些在 session 中失敗?
- **資料來源**:
  - 已驗證:`~/.claude/mcp-needs-auth-cache.json`,鍵如 `plugin:design:figma`、`plugin:context7:context7`,值為 `{timestamp}`,共 7 筆。
  - 已有:plugin 的 `mcpServers`(`plugin list`、`.mcp.json`、`plugin.json`),第七輪已讀取。
  - 已驗證:`~/.claude.json` 的 `projects[<dir>].mcpServers`、`enabledMcpjsonServers`、`disabledMcpjsonServers`。這台 3 個專案都是空的,所以需要用假 HOME 測試。
  - 已驗證:對話紀錄的 `mcp_instructions_delta.addedNames`(例如 `claude.ai Notion`、`claude.ai Google Drive`),這是唯一能看到 claude.ai 連接器名稱的本機來源。
  - 已有:`deferred_tools_delta` 的 pending / failed。
- **UI/CLI 草圖**:
  ```
  $ cck mcp --dir ~
  server                 from                 auth       last session
  design:figma           plugin design        needs auth pending
  context7               plugin context7      needs auth pending
  claude.ai Notion       claude.ai connector  ·          loaded
  ```
- **實作規劃**:`sources.py` 加 `mcp_auth_cache()`、`project_mcp(dir)`、`mcp_instruction_names(transcript)`;`resolve.py` 加 `mcp_table(dir)`;`cli.py` 加 `mcp` 子指令;`tui.py` 在總覽加一組 `MCP servers`。測試另外新增。
- **工作量**:中。
- **風險/限制**:`mcp-needs-auth-cache.json` 是 Claude Code 的內部快取,只有時間戳;過期與否無從判斷,要寫成「last flagged <日期>」。專案根目錄的 `.mcp.json` 這台沒有,也要支援,但只用假 HOME 驗證。不讀 `.credentials.json`。

### 3.4 Session 上下文組成(優先 4)

- **使用情境**:設計文件提到這台有 55 KB 與 29 KB 的 CLAUDE.md,會佔用每個 session 的上下文。想知道每個 session 開頭被塞了什麼、各多大。
- **要回答的問題**:某個 session 載入了哪些 CLAUDE.md(哪一層、多大)、哪些 MCP 說明區塊、多少 agent 說明?哪一個最大?
- **資料來源**:
  - 已驗證:對話紀錄的 `attachment.type == "instructions"`,`files[]` 含 `path`、`type`(如 `Project`)、`content`。
  - 已驗證:CLAUDE.md 實際檔案,例如 `~/service/hpc-arena-server/CLAUDE.md` 55,055 bytes、`~/service/hpc-arena-runner/CLAUDE.md` 29,049 bytes;`~/.claude/CLAUDE.md` 這台不存在。
  - 已驗證:`mcp_instructions_delta.addedBlocks`、`agent_listing_delta.addedLines`、`skill_listing.content`(可算字元數)。
- **UI/CLI 草圖**:
  ```
  $ cck context dd3e603b
  kind          source                                    size
  CLAUDE.md     ~/service/hpc-arena-server/CLAUDE.md      55.1 KB  (file now 55.1 KB)
  skills        skill_listing (79 entries)                 9.8 KB
  MCP           6 instruction blocks                       4.2 KB
  agents        12 agent types                             2.0 KB
  ```
  只顯示大小(字元或 bytes),不估算 token,也不顯示內容。
- **實作規劃**:`sources.py` 加 `context_parts(transcript)`(串流,只取長度與路徑);`resolve.py` 加比較「紀錄中的大小」與「檔案目前大小」(不同時標 `changed`);`cli.py` 加 `context`;`tui.py` 在 session 樹加一組 `Context`。
- **工作量**:中。
- **風險/限制**:`content` 是使用者的私人內容,cck 只取長度,不顯示也不寫進快取。同一份紀錄中有多筆 `instructions`(compact 後會重送),要取最後一筆。bytes 與 token 不同,畫面上要寫明單位。

### 3.5 磁碟用量與可清理項目(優先 5)

- **使用情境**:對話紀錄只增不減;Claude Code 舊版本執行檔每個約 428 MB。
- **要回答的問題**:Claude Code 在這台佔了多少空間、分在哪裡?哪些是可清掉的舊版本?
- **資料來源**(都已驗證):
  - `~/.claude/projects/`:312 MB,其中 `-home-ubuntu-service-hpc-arena-server` 213 MB、`-home-ubuntu` 96 MB;另有 `cck-exp-*` 實測目錄各約 0.3 MB。
  - `~/.local/share/claude/versions/`:1.4 GB,有 2.1.318、2.1.330、2.1.337、2.1.339 四版。
  - `~/.claude/plugins/cache/`:15 MB,有舊版並存,例如 `security-guidance` 2.0.21 與 2.0.23、`modern-web-guidance` 0.0.194 與 1.0.3、`context7` / `playwright` 各兩個 commit。
  - `~/.claude/file-history/`:32 MB。
- **UI/CLI 草圖**:
  ```
  $ cck disk
  area                          size    note
  transcripts                   312 MB  largest: ~/service/hpc-arena-server 213 MB
  Claude Code versions          1.4 GB  4 versions; sessions run 2.1.317 (not on disk), 2.1.339
  plugin cache, old versions    ~2 MB   security-guidance 2.0.21, …
  file history                  32 MB
  To reclaim: claude purge (see its help); cck does not delete anything.
  ```
- **實作規劃**:`sources.py` 加 `dir_size(path)`(`os.scandir`,不跟隨 symlink,設上限避免卡住);`resolve.py` 判斷「仍被某個執行中 session 使用的版本」(現有 session 版本資料)與「不是 `installed_plugins.json` 所記版本的 plugin cache 目錄」;`cli.py` 加 `disk`。互動介面先不加。
- **工作量**:小。
- **風險/限制**:清理建議必須保守。執行中 session 的版本、`.in_use/` 中有 pid 的 cache 版本一律標 `in use`。設計文件說 Claude Code 有 `claude purge`,但它的參數與行為未實測,所以只寫「see its help」,不寫出具體參數。

### 3.6 子代理(agent)來源分層與 session 比對(優先 6)

- **使用情境**:設計文件清單第 8 項提到,子代理的來源分層與 skill 相同。現在 cck 只比對 skill,agent 是否載入完全看不到。
- **要回答的問題**:這個 session 有哪些 agent 類型,各自來自 Claude Code 本身、哪個 plugin 或使用者目錄?設定改了之後重開會不會不同?
- **資料來源**:
  - 已驗證:對話紀錄的 `agent_listing_delta`(`isInitial`、`addedTypes`、`removedTypes`、`builtInTypes`、`builtInPluginTypes`、`addedLines`),結構與 `skill_listing` 很像。
  - 已驗證:plugin 的 `<installPath>/agents/`(`code-simplifier/1.0.0/agents`、`feature-dev/1.0.1/agents`)。
  - 未驗證:`~/.claude/agents/` 與 `<dir>/.claude/agents/` 在這台不存在,只能依文件推測並用假 HOME 測試,需要在設計文件中標註「未實測」。
- **UI/CLI 草圖**:session 樹在 `Plugins` 下的每個 plugin 計數改為 `skills 15/15, agents 1/1`;另加一組 `Built-in agents (Claude Code 2.1.339)`。`cck sessions` 的 `NEEDS ATTENTION` 加入 agent 的 `+` / `-`。
- **實作規劃**:`sources.py` 加 `plugin_agents()`、`loaded_agents(transcript)`(仿 `_read_listing`);`resolve.py` 擴充 `session_tree` 與差異計算(以 `kind` 區分 skill 與 agent);`cli.py` 與 `tui.py` 的計數欄位;JSON 加 `agents` 鍵。測試要擴充 `test_resolve_sessions.py` 與 `test_tui_session.py`。
- **工作量**:中~大。會動到 `session_tree` 這個核心結構,畫面計數的寬度也要重新排過。
- **風險/限制**:agent 的開關規則(是否受 `enabledPlugins`、有沒有類似 `skillOverrides` 的設定)都沒有實測,要先比照設計文件的實測 4 做一次,否則比對結果可能誤判。

### 3.7 權限與自動模式設定的分層檢視(優先 7)

- **使用情境**:設計文件清單第 7 項:權限規則與自動模式設定散在多層設定。
- **要回答的問題**:這個目錄生效的 allow / deny 規則、`autoMode` 設定、`allowedTools` 是哪一層給的?
- **資料來源**:
  - 已驗證:`~/.claude/settings.json` 有 `autoMode` 鍵,沒有 `permissions` 鍵。
  - 已驗證:`~/.claude.json` 的 `projects[<dir>].allowedTools`(這台 3 個專案都是 0 筆)。
  - project 與 local 層的 `permissions` 這台沒有實例,只能用假 HOME 測試。
- **UI/CLI 草圖**:`cck explain` 的分層表格式延伸到 `cck perms`,每條規則一列,附 `src`,以 `> ` 標出決定層。
- **實作規劃**:`resolve.py` 加 `permission_layers(dir)`(沿用 `read_settings_layers`);`cli.py` 加 `perms`。互動介面先不做。
- **工作量**:中(合併規則的語意需要查文件並實測)。
- **風險/限制**:這台幾乎沒有資料,做了也看不出價值;合併規則沒有實測,容易說錯。所以排最後。

## 4. 建議的順序

1. **3.2 skill / plugin 實際使用與清理候選**:最小,直接回應設計文件的問題 3,幾乎都沿用既有資料。
2. **3.1 Hook 總覽**:中等工作量,能看到目前完全看不到的東西,而且資料完整(設定、plugin、對話紀錄三處都有)。
3. **3.5 磁碟用量**:小,不碰既有畫面,可以和 1、2 並行。
4. **3.3 MCP 總覽**:接在既有的 MCP 欄位後面。
5. **3.4 Session 上下文組成**。
6. **3.6 子代理**:先做規則實測,結果確認後再決定要不要做比對。
7. **3.7 權限**:等這台真的有多層權限設定時再做。

做每一項之前,先在設計文件補上該項的資料來源列與「不可以發生的事」測試(唯讀、無 CJK、`unknown` 而不是 `0`),沿用現有的驗證方式。

## 5. 需要你決定的問題

1. **範圍**:是否同意先繼續擴充唯讀檢視(本文件第 3 節),把設計文件的「第二版(寫入)」往後延?
2. **子指令數量**:新功能各自一個子指令(`hooks`、`mcp`、`context`、`disk`、`unused`),還是併入現有指令(例如 `overview --hooks`、`sessions --context`)?各自一個比較清楚,但 `cck -h` 會變長。
3. **互動介面要不要跟上**:3.5 與 3.7 我建議只做 CLI;3.1、3.3、3.4 要不要進互動介面?每多一組,24 列畫面的第一頁就少一點空間。
4. **對話紀錄的內容**:3.1 與 3.4 會讀到 hook 輸出與 CLAUDE.md 內容。我的提案是只取長度、次數與路徑,不顯示內容。可以嗎?還是希望能在 `e` 中預覽前幾行?
5. **清理候選的措辭**:3.2 與 3.5 只列「候選」與「可執行的指令名稱」,不自動執行,也不說「應該刪」。這樣的分寸可以嗎?
6. **子代理的實測**:3.6 需要像實測 4 那樣,在暫存目錄跑幾次 `claude -p` 確認 agent 的載入規則。要排入嗎?
