# cck 設計文件(第六版)

日期:2026-12-08

第五版依五個角色(Claude Code 機制、TUI 體驗、安全、產品範圍、文件一致性)的審查修訂。主要變更:第一版縮成**唯讀**;依唯讀查證結果修正事實與實測項目;補上成功標準;統一標示與用語。

第六版依實測 1(部分)、4、5、6 的結果修訂:`skillOverrides` 的規則改為實測所見(plugin 內的 skill 完全不受影響);新增「編進 Claude Code 的 skill」來源層(`bundled`,畫面 `bndl`);「最新版本」改從本機的 marketplace 副本算出;`claude plugin details` 改為並行呼叫。

第一輪審查後的修訂(行為與用詞):解釋只把「真的出現在 `skill_listing` 中」的名稱歸為 `bundled`;session 的版本改取最後一筆 user / assistant 記錄;總覽摘要依決定層計數並列出可更新數;專案列加上 `+1P -1x` 標記;session 詳情標題的數字可加總;解釋的分層表加上標題並標出決定層;搜尋涵蓋編進 Claude Code 的 skill;差異原因先寫結論;`r` 鍵統一稱 reload。

第二輪審查後的修訂(行為與用詞):內建與帳號同步 plugin 也套用三層設定檔的 `enabledPlugins`(Claude Code 本來就如此),由設定層決定時 `src` 寫該層、總覽摘要照該層計數、解釋標出 `<- decides`;新增標示 `[-]`(唯讀且關)與 `[!]`(在 `enabledPlugins` 中但未安裝);總覽摘要把需要處理的數字(可更新、未安裝、unknown)放在最前;`claude plugin list` 失敗時 session 的待生效差異為 `pending unk`,且同一次執行只呼叫失敗一次;MCP 狀態逐鍵取最後一筆有該鍵的記錄;使用者、帳號同步、編進 Claude Code 的 skill 列顯示該目錄的 `skillOverrides`;`cck overview` 輸出這三組 skill;`--dir` 可放在子指令前;說明頁加上欄位說明;未比對的名稱與原因由同一處計算並出現在 JSON 與 `cck sessions`。

第三輪審查後的修訂(行為與用詞):總覽、搜尋與解釋以同一個判斷認定「編進 Claude Code 的 skill」(每份對話紀錄以其自身版本的執行檔比對);`claude plugin list` 只有逾時或執行檔無法執行時才讓整次執行的其他目錄直接視為 `unknown`,其他失敗只記在該目錄;搜尋把查詢依空白拆成多個詞,全部出現才算符合,比對時 `-`、`_`、`:` 視同空白;`cck search` 的文字輸出加上 `skillOverrides` 值、plugin 的 `src` 與圖例;plugin 指令(`commands/*.md`)已列入 plugin 的 skill,「not compared」原因改寫;plugin skill 只在設有 `skillOverrides` 時才附「對 plugin skill 無效」的說明,plugin 已關時不再建議關掉 plugin;解釋的決定層改以列首 `> ` 標示。

第四輪審查後的修訂(行為與用詞):帳號同步與內建 plugin(未由設定層開啟者)的 skill 若完全不在 session 最後一筆完整 `skill_listing`(`isInitial`)中,且該 plugin 在那筆清單之前已安裝(安裝時間取 `<安裝目錄>.meta.json` 與 `skills/` 較早的 mtime)、安裝時間不明,或同類 plugin 中有較早安裝的也沒載入,這些 skill 不再算成 `+`,改列為「not compared」並說明此 session 的種類或版本可能不載入這類 plugin;session 詳情的 `/` 篩選與搜尋用同一套多詞比對;讀取 JSON 與文字檔時只接受不超過 64 MiB 的一般檔案(以非阻塞方式開啟後檢查),指向裝置或 FIFO 的 symlink 視為 `unknown`;畫面輸出除 C0 控制字元外,也去掉 C1 控制字元(含 U+009B)與雙向文字控制字元(U+200E、U+200F、U+202A–U+202E、U+2066–U+2069)。

第五輪審查後的修訂(行為與用詞):編進 Claude Code 的 skill 的比對改為也接受 2.1.339 起不加引號的字串表——名稱後緊接說明前綴算找到,說明前綴單獨出現且至少 32 字也算找到(較短者只算「probably bundled」),不加引號的名稱單獨出現仍不算;快取的戳記加上比對規則的版本號,舊規則的結果會重新比對;session 自身版本的執行檔不在時,改用 `~/.local/share/claude/versions/` 中最接近的版本(不低於它的最小版本,沒有則取低於它的最大版本),都沒有才用 `PATH` 上的 `claude`;對話紀錄只讀一般檔案(FIFO、裝置、斷掉的 symlink 逐一略過,以非阻塞方式開啟後檢查),不再讓單一壞項目卡住或清空整個目錄;60–77 欄的 plugin 圖例保留所有標示與 `*`。

第六輪審查後的修訂(行為與用詞):執行檔比對也認 UTF-16LE 形式的說明前綴(與「名稱後緊接說明前綴」),因為 2.1.339 起含非 Latin-1 字元(如破折號)的字串整串以 UTF-16LE 存放,比對規則版本號因此加一;`skill_listing` 的 `content` 列也接受帶別名的 `- 名稱 (別名): 說明`;session 詳情標題在 `pending` 之後加上「N not compared」(窄欄 `N n/c`,仍是先省略 MCP),左窗 SESSIONS 中該 session 下方也加一列同樣的計數,詳情清單中 not compared 的列緊接在 `+`/`-`/`?` 列之後;`Session.pending` 不變;CLI 文字輸出(`overview`、`sessions`、`explain`、`search`)的每一列都去掉控制字元與雙向文字控制字元(保留換行與 tab),與畫面相同;JSON 輸出不變。

第七輪審查後的修訂(行為與用詞):plugin 的說明在 `claude plugin list` 沒有給(`summary` / `description`)時,改取 `<installPath>/.claude-plugin/plugin.json` 的 `description`,再沒有則取本機 marketplace 副本 `marketplace.json` 中該 plugin 項目的 `description`,所以沒有 skill 的 plugin(MCP、LSP、hook)也能依說明搜尋到;`cck search` 的文字輸出在 plugin 列下方寫出其說明與 MCP server;plugin 帶來的 MCP server 名稱取 `claude plugin list` 的 `mcpServers`,沒有時取 `<installPath>/.mcp.json`(或 `plugin.json` 的 `mcpServers` 物件),寫在 plugin 的解釋第一行與說明列(`MCP servers it brings: …`)與總覽 JSON(`mcp_servers`);`cck explain` 對查不到的名稱會查對話紀錄 `skill_listing` 中的別名(`- ship-local (ship): …`),寫成 `ship: alias of ship-local. ` 加上正式名稱的解釋;沒有版本字串的 plugin 只有內建者以 Claude Code 執行檔(路徑、大小、mtime)為 `plugin details` 快取鍵,其他(版本為 `unknown` 的本機或開發中 plugin)只在行程內記住、不寫磁碟快取,reload 即重新讀取;plugin 之下的 skill 列,名稱至少保留可用寬度的 60%(名稱較短則全留),`skillOverrides` 值先截斷;session 詳情標題在省略 MCP 後仍放不下時,再把 `loaded N (…)` 的拆分省略為 `loaded N`,使 `pending` 與 `N n/c` 留在畫面上;左窗 SESSIONS 的資訊列放不下 24 欄時改用 `N n/c`;圖例寫明 `unk` 的意思(`unk=unknown ·=n/a`,窄版 `unk=? ·=n/a`;`~` 的圖例為 `[G]on here [ ]off [=]r/o [-]r/o off [!]miss *=upd unk=?`),session 圖例改為 `+ appears  - disappears  ? no known source  bndl=bundled  unk=unknown  ·=n/a` 以放進 77 欄。

第八輪審查後的修訂(行為與用詞):執行檔比對改為每個比對字串以其中最少見的位元組為錨點(不取最後三個位元組、不取 NUL),整個執行檔只跑一次以錨點位元組開頭、後接零寬前瞻的正規表示式,再於 Python 中核對錨點前的位元組;結果與逐字串搜尋相同(重疊的字串也都算到),428 MB 的執行檔由約 8–18 秒降到約 1.5–2.5 秒,快取規則版本號隨之加一;總覽、搜尋與 TUI 在 `claude plugin list` 執行的同時於背景執行緒先比對執行檔,同一時間只有一個比對(後到者等前者寫入快取再讀)。`claude` 改在自己的 session(process group)中執行,逾時時整個 process group 以 SIGKILL 結束,不留下它啟動的子行程。`~` 的解釋附註改為「In the home directory the project settings file is the user settings file, so the project layer adds nothing here; only local settings (~/.claude/settings.local.json) can make ~ differ from user settings.」,不再暗示 user 層不能改。內建或帳號同步 plugin 沒有任何設定層提到時,解釋寫出狀態來自 `claude plugin list`、`cck` 中唯讀,以及在 user、project 或 local 設定(`~` 中為 user 或 local)把 `enabledPlugins["<id>"]` 設為 `true` / `false` 可以打開或關掉它。每種 plugin 圖例都寫明 `unk` 與 `·`(完整 `unk=unknown ·=n/a`,77 欄版 `unk=unkn ·=n/a`);60 欄的 plugin 與 `~` 圖例放不下時,`unk=unknown ·=n/a` 寫在底框上;不再用 `unk=?`(`?` 在 session 圖例是「沒有已知來源」);session 窄版圖例為 `+appear -disappear ?no source bndl=bundled unk=unkn ·=n/a`。`cck overview`、`cck search`、`cck sessions` 的文字輸出在圖例後加一列 `src` 縮寫說明。說明頁加上 session 詳情的 `d` 欄、`not compared`(`n/c`,不計入 pending,原因在說明列)與 session 狀態縮寫(`busy`、`idle`、`wait`、`blkd`)。

第十輪審查後的修訂(行為與用詞):`disableBundledSkills` 的值不是布林(或設定檔讀不到)時,bundled skill 一律視為 `unknown`,不再當成開啟:解釋的生效與決定層為 `unknown`,總覽與搜尋寫 `simplify (disableBundledSkills unknown)`(互動介面 `unk (disableBundledSkills)`,`src` 為 `unk`),session 中已載入的 bundled skill 列為 not compared 並附原因;各層讀值改由同一個函式 `_bundled_off_value` 負責。以 `~/.local/share/claude/versions/` 中最新的版本(沒有時取 `PATH` 上的 `claude` 版本)為「目前版本」:session 的版本較舊時,`cck sessions` 的版本欄寫 `2.1.317 (current 2.1.339)` 並在表後加一句「Older sessions: bundled skills and account-synced plugin loading depend on the Claude Code version; a restart moves it to 2.1.339.」,互動介面的 session 下方加一列 `v2.1.317 < 2.1.339`、詳情標題寫 `v2.1.317 (current 2.1.339)`、說明列附同一句;帳號同步/內建 plugin 的 not compared 原因寫出目前版本(`a restart on the current version (2.1.339) may`)。總覽、搜尋與解釋中的 bundled skill,若此目錄最新的對話紀錄沒有載入,標出它在哪個版本與目錄出現過(`artifact-design (seen in 2.1.317, ~/service/hpc-arena-server)`;互動介面 `seen in 2.1.317`,說明列寫全;解釋加「The newest session in this directory did not load it; it was seen in …」),不再看起來像此目錄都會載入;session 詳情不與其他 session 比較。同名的 skill 與指令依「個人優先於專案、skill 優先於指令」只載入一個(見「設定應載入」),其餘在總覽與搜尋中標 `(shadowed by user skill)`(互動介面 `shadowed`,說明列寫明),解釋加「Also: <來源> of the same name, not loaded because the <勝出來源> takes precedence.」。`~` 也有專案列標記:只比較 local 層與 user 層(計數方式與其他目錄相同)。清單與浮動視窗(說明、解釋、tmux)加上翻頁與跳轉鍵:`PgDn` / `PgUp`(浮動視窗另有空白鍵與 `b`)一次一頁,`Home` / `End` 與 `g` / `G` 到第一或最後一列。

啟動速度的修訂(行為與用詞):互動介面不再先顯示整頁 `loading...`。啟動後約 0.04 秒就畫出完整框架:專案清單(只讀檔案系統)與專案標記立即顯示,其餘資料在背景執行緒(daemon)載入,各欄位先放佔位文字,資料到了就重畫;標題列在 `┌ cck` 後顯示轉動的指示符與尚在載入的項目(`⠸ loading sessions, diffs, plugins, skills, tokens`,ASCII 模式為 `|/-\`;是否用 ASCII 模式依 `setlocale` 後的 `nl_langinfo(CODESET)` 判斷,即 curses 實際輸出的字元集,不用 `getpreferredencoding()`,因為 C locale 下 Python 的 UTF-8 模式會讓後者回報 utf-8,框線與標記字元就成了空白)。載入順序:session 清單(`claude agents --json`,約 0.05 秒;左欄 SESSIONS 先寫 `loading…`)→ 各 session 的差異(左欄每個 session 先寫 `pending …`,右欄 `loading skills…`、摘要 `loading…`、說明列 `MCP: loading…`)、該目錄的 plugin 表(右欄 `loading plugins…`、摘要 `loading…`)→ 使用者 / 帳號同步 / bundled skill 分組(表末 `loading skills…`)→ `tok` 欄(`claude plugin details` 跑完一個就填一個,尚未跑完者顯示 `…`,不得顯示 `0` 或 `unk`;說明頁的 Columns 一節註明)。載入期間主迴圈每 100 毫秒醒來一次重畫(按鍵照常處理,`q` 立即離開,不等背景工作;仍在執行的 `claude` 子行程則對其行程群組送 SIGTERM,因為離開後已沒有執行緒替它們計算逾時,卡住的 `claude` 會一直留著;實測 `claude` 收到 SIGTERM 會清掉自己的 `.in_use` 項目),全部載入後改為等待按鍵。`r` 也改為立即重畫、背景重新載入。`claude plugin list --json` 每次執行只跑一次:其輸出隨 cwd 改變的只有 `projectEnabled`(`cck` 不用)與 `enabled`(`cck` 只在沒有任何設定層提到該 plugin 時採用,此時所有沒有該設定的目錄結果相同),所以改在固定的中立目錄 `/`(`LIST_CWD`,本身沒有 `.claude/`)執行一次供所有目錄使用;只有在某目錄的 project / local 設定檔讀不到或 `enabledPlugins` 有非布林值(此時要靠在該目錄執行的 `enabled`)、`installed_plugins.json` 有非 user scope 的安裝紀錄或讀不到、或 `/.claude` 存在時,才改在該目錄執行(仍各只一次)。同時呼叫的執行緒等待同一次呼叫的結果;reload 不等待進行中的呼叫,reload 之後的呼叫也不等它(每次 reload 換用新的鎖),其結果也不寫入新的記憶。`claude plugin details` 同一 plugin 同時只跑一次(其他執行緒等它的結果)。不做 `plugin list` 的磁碟快取:實測在 `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` 下它由約 0.57 秒降到 0.06 秒,但少了 3 個內建 plugin(`cc-plugin-easel`、`cc-plugin-telemetry`、`cc-plugin-you-should-know`),可見內建 plugin 清單取決於 Claude Code 從網路取得的功能旗標,以檔案的 mtime / 大小為快取鍵不足以保證正確。互動介面一啟動就在背景執行 `plugin list`,接著對清單中每個 plugin 執行 `plugin details`(內建 plugin 優先,因為每個目錄都需要它們的 skill 清單);`cck sessions` 也在讀 `agents` 與對話紀錄的同時執行 `plugin list`。執行檔比對改為每 1 MB 一段呼叫正規表示式(每段多讀最長比對字串的長度供前瞻使用,起點落在下一段者留給下一段),結果不變,但比對期間其他執行緒(含畫面)不會被卡住數秒。設定 `CCK_TIMING=1` 時,互動介面把各項資料就緒與首次畫面、全部載入的時間(自載入 `cck.tui` 起算的秒數)附加到 `~/.cache/cck/timing.log`。

Session 檢視樹狀化與說明列的修訂(行為與用詞):**說明列只寫功能**:選中 skill 時,說明列一律寫「它做什麼」,不再有時寫功能、有時寫狀態或原因。來源依序為:該 session 對話紀錄 `skill_listing` 中的說明(只用於已載入的 skill)、`SKILL.md` / 指令 frontmatter 的 `description`、所屬 plugin 的說明(`plugin.json`,寫成 `plugin <名稱>: …`)、近期 `skill_listing` 給編進 Claude Code 的 skill 的說明;都沒有時寫 `(no description)`(`resolve.skill_description`)。plugin 列寫 `<id>: <說明>`(帶來的 MCP server 也算功能,照寫),不再寫 `_plugin_summary` 的開關狀態;總覽中 skill 列的 `Override:`、`Off: disableBundledSkills…`、`Shadowed:`、`seen in …` 與使用次數也移出說明列。**狀態放在欄位**(使用者決定):session 檢視的欄位為 `d skill act exp src status`,新增 8 欄寬的 `status` 欄,以短碼寫出原因的要點,配合 `src` 欄的決定層即可讀懂(如 `plug off` + `locl`:plugin 被 local 設定關掉;`override` + `user`:被 user 設定的 `skillOverrides` 隱藏;`old CC`:這個 session 的 Claude Code 較舊,可能不載入帳號同步 plugin);完整句子在 `e`(解釋視窗第一行 `Session: …`;總覽 skill 列為狀態句,plugin 列為 `_plugin_summary`,與解釋摘要相同時省略)。短碼:`not yet`(開著但尚未載入,`+`)、`override`、`plug off`、`uninst`、`bndl off`、`unsynced`、`no src`(`?`)、`old CC`、`kind/ver`(session 種類或版本可能不載入)、`ovr unk`、`bndl unk`、`src unk`、`plug unk`、`unlisted`、`list unk`(`resolve.STATUS_TEXT`,說明頁 Columns 一節列出全部)。評估過「說明列改兩行(第一行功能、第二行狀態)」:原因句多在 100–200 字,80 欄下第二行仍會截斷,且會讓 24 列畫面少一列清單;短碼加 `src` 已能說出要點,所以採「只用欄位」,說明列維持一行。**Session 檢視改為三層樹**(`resolve.session_tree`,每層縮排 2 欄,`▾` 展開 / `▸` 收合,ASCII 模式為 `v` / `>`):最上方 `NEEDS ATTENTION (N)` 只在有 `+` / `-` / `?` / `n/c` 時出現,平列這些項目(帶 plugin 前綴,依 `+ - ? n/c` 排序),回答「這個 session 為什麼不同」;其下依「由誰控制」分組,組標題附 `已載入/應載入` 計數(n/c 計入應載入):1. `Bundled with Claude Code <版本>`(`bndl`,版本為 session 執行的版本,一律顯示,不能解除安裝;窄欄寫 `Bundled (CC <版本>)`);2. `Plugins`:第二層為每個 plugin(標記、名稱、版本、計數,帳號同步的 `anthropic-skills:*` 歸在 `anthropic-skills` 之下,內建與帳號同步 plugin 也在這裡,`src` 為 `acct` / `bltn`),第三層為其 skill(只寫冒號後的短名);3. `Your skills & commands`:第二層為 `~/.claude/skills`、`<dir>/.claude/skills`、`~/.claude/commands`、`<dir>/.claude/commands`,第三層為 skill;另有 `Other (no known home)` 收沒有已知來源的已載入名稱(只在非空時出現)。每個節點內需要注意的 skill 排在前面。預設:組與目錄展開,`Bundled` 組與 plugin 收合(見「Session 檢視樹狀化後的審查修訂」);收合的列在 `status` 欄寫出其下需要注意的計數(`+2 -1 n/c9`,放不下 8 欄時去掉空白),計數欄寫 `k/n`,所以收合不會藏住重點。按鍵:`enter` / 空白鍵切換展開,`→` 展開、`←` 收合(在 skill 或已收合的節點上按 `←` 移到上一層節點;`h` 已是說明,所以不用 h/l),`z` 全部展開(有任何收合時)或全部收合(選取停在原節點,被收起時移到最近的上層節點);`/` 搜尋時依名稱或說明比對(與搜尋相同的規則),只留相符的 skill 並自動展開其上層。總覽中 `→` / `←` / `z` 同樣作用於 plugin 與分組列。`e` 在 plugin 節點解釋該 plugin,在其他節點列出該組的用途、計數與其下每個需要注意項目的完整原因。`cck sessions` 的文字輸出用同樣的形狀:session 列之下,組縮排 2 欄、plugin 與目錄縮排 4 欄(附 `k/n loaded`、`[src]` 與需要注意的計數),`NEEDS ATTENTION` 之下沿用依原因分組的差異列與 `not compared:` 列(原因縮排 8 欄);plugin 與目錄之下的 skill 不列出(如同介面中收合),bundled 組列出名稱。`sessions --json` 原有鍵不變,每個 session 另加 `tree`(節點含 `key`、`kind`、`title`、`src`、`children`、`loaded`、`expected`,plugin 另有 `mark`、`version`,skill 另有 `diff`、`act`、`exp`、`status`、`reason`、`description`),`diffs` 與 `not_compared` 的項目另加 `status`。

Session 檢視樹狀化後的審查修訂(行為與用詞):**完整說明在 `e`**:說明列只有一行,大多數 skill 的說明會被截斷,所以 `e` 的解釋視窗第一行寫 `What it does: <完整說明>`(依視窗寬度折行),適用於總覽的 plugin 與 skill 列、session 檢視的 skill 列與 plugin 節點;說明列中 plugin 內的 skill 只寫冒號後的短名(列上已看得到 plugin),留更多寬度給說明。**`Bundled` 組與 plugin 預設收合**:編進 Claude Code 的 skill 一律載入、最不需要處理,展開時在 24 列畫面上會佔滿第一頁,把 plugin 清單擠到下一頁;plugin 中需要注意的項目都已列在 `NEEDS ATTENTION`,自動展開只是重複。所以預設只有 `NEEDS ATTENTION`、`Plugins`、`Your skills & commands` 與其中的目錄展開,`Bundled` 與每個 plugin 收合(列上仍有 `k/n` 計數與需要注意的計數),第一頁即可看到需要注意的項目、一列 bundled 摘要與 plugin 清單。**背景工作失敗不再讓按鍵失效**:session 清單或差異的背景工作拋出例外時,左欄 SESSIONS 視為 `unknown`(或 session 詳情無資料),例外訊息寫在說明列(`error loading sessions: …`),其他按鍵與 `q` 照常;主迴圈中按鍵處理拋出的例外也寫在說明列(`error: …`,`q` 仍離開);`curses` 之外的例外印出 traceback、結束碼 1,且一律先對仍在執行的 `claude` 送 SIGTERM 再結束。**離開時不再啟動新的 `claude`**:`stop_running()` 設下旗標,之後的 `claude` 呼叫直接視為失敗(`unknown`)而不啟動;在檢查與啟動之間啟動者,登記時看到旗標即對其行程群組送 SIGTERM,所以背景執行緒在被停止的呼叫之後不會再留下新的 `claude`。**`plugin.enabled` 的意義**:`plugin list` 多半在 `/` 執行(見「啟動速度的修訂」),所以總覽 JSON 的 `states[].plugin.enabled` 是 `claude plugin list` 在 `/` 回報的值(該目錄改在自身執行時為該目錄的值),不是此目錄的狀態;此目錄的狀態看 `effective` 與 `mark`(兩者依三層設定計算,只在沒有任何設定層提到該 plugin 時採用 `enabled`,此時各目錄的值相同)。

第二階段第一輪審查後的修訂(行為與用詞):**Ctrl-C**:CLI 子指令被 Ctrl-C 中斷時,對仍在執行的 `claude` 行程群組送 SIGTERM(`claude` 在自己的 session 中,收不到終端機的 SIGINT,且已沒有執行緒替它計算逾時),stderr 只寫 `cck: interrupted`,結束碼 130,不印 traceback。**reload 停掉舊的 `claude`**:`reset_memo` 對 reload 之前啟動、結果會被丟棄的 `claude`(`plugin list`、`agents`、`plugin details`)的行程群組送 SIGTERM(不設 `stop_running` 的旗標),連按 `r` 不再累積行程;被停掉的呼叫視為失敗,其結果不寫入新一輪的記憶,新一輪的同名呼叫也不等它。**`--dir` 不存在**:`cck` 寫 `cck: no such directory: <dir>` 到 stderr,結束碼 2(含互動介面)。**`cck explain anthropic-skills`**:不再說「source is unknown」,改為說明帳號同步 skill 這一組(`account-synced skills from claude.ai (~/.claude/skills/synced/<id>), N skills, read-only in cck`,列出每個 skill 與此目錄生效的 `skillOverrides`;讀不到時寫 unknown;JSON 的 `kind` 為 `group`);session 樹中該節點按 `e` 也得到這段說明。**「seen in」依原因措辭**:此目錄沒有對話紀錄時寫「No session has run in this directory yet; it was seen in X.」,對話紀錄讀不到時寫「Whether the newest session here loaded it is unknown; it was seen in X.」,只有讀得到且沒有載入時才寫「The newest session in this directory did not load it; …」;原因存在 `seen_in["why"]`(`no session` / `unreadable` / `not loaded`),解釋與互動介面用同一個函式(`resolve.seen_sentence`)產生;總覽 skill 列按 `e` 時,狀態句中已出現在解釋摘要的句子(seen in、使用次數)不再重複。**`skillUsage` 沒有該鍵**:`skillUsage` 只記錄用過的 skill,所以檔案讀得到但沒有該鍵時,skill 的使用次數為 `none`(新 sentinel `NONE_RECORDED`;CLI `[none]`,解釋寫「no use recorded in skillUsage」,搜尋圖例與說明頁 Columns 註明),不是 `unknown`,也不寫成 0;`pluginUsage` 會列出 0 次者,所以 plugin 缺鍵仍為 `unknown`。**skill 列的標示**:CLI 與互動介面由同一個函式(`resolve.skill_label_parts`)取得依序的標示(override 或 ignored、disableBundledSkills、shadowed、seen in);CLI 全寫,互動介面只放得下一個,但被遮蔽(shadowed)者優先於不隱藏 skill 的 `on` / `name-only` override(否則看不出它沒有載入)。**`cck overview`** 在摘要下一列列出索引超過 7 天的 marketplace(`stale marketplace index: knowledge-work-plugins (44d)`),JSON 另有 `stale_indexes`;欄位格式不變。**`cck sessions`** 每個 session 列下方加一列 MCP 狀態(與說明列相同的句子,如 `MCP pending: playwright; failed: context7.`)。**`cck search`** 的說明依終端機寬度截斷(skill 列至少 30 欄),不再固定 70 / 74 欄。**互動介面**:`r` 記住選中的專案或 session 與右欄的列,資料載入後若仍存在就選回;狀態列先寫 `reloading…`,載入完才寫 `reloaded`。互動 session 有名稱時,右欄標題寫 `session ubuntu-77 (7a1c0de2) v…`,說明列寫 `ubuntu-77 / 7a1c0de2 (interactive, busy)…`。session 樹的展開狀態改為每個 session 各自記住(總覽不變),在一個 session 展開 `Bundled` 或按 `z` 不影響其他 session 的第一頁。session 樹的 plugin 節點放不下版本時省略版本,不再留下 `1…` 之類的殘段。總覽的 skill 分組列加上展開 / 收合標記(`▸ account skills (19)`),plugin 列把標記放在原本空白的第一欄(`▸[G] superpowers`,名稱寬度不變;搜尋結果不加標記)。在總覽的分組列按 `e` 顯示該組的用途、數量與 skill 名稱。搜尋輸入中查詢可佔標題列大部分寬度,過長時從左邊截斷(`/ search: …<結尾>_`),游標與最後的字都看得到。

## 要解決的問題

1. 每個新 session 實際用到的 skill 不一樣,不知道為什麼。
2. 看不到這台電腦有哪些專案與執行中的 session,各自啟用了哪些 plugin / skill / MCP、版本、是否最新。
3. skill 太多,找不到想要的;希望每個 session 能選擇用 global 的,或只用自己需要的。

第一版回答問題 1、2;問題 3 先做到「找得到」(搜尋),「能切換」放第二版。

## 是什麼

`cck`:一支以互動介面為主的終端機工具(Python 3 標準庫,不需額外安裝套件),用來檢視(第二版起可切換)上述項目。介面文字一律英文。另提供非互動子指令輸出 JSON,方便測試與腳本使用。

## 核心想法

- **Global 基本組 + 專案調整**:global 只留到處都用的;其餘保留安裝但關閉,由各專案加開。每個 plugin 對一個專案有四種可切換狀態,外加一種唯讀狀態:

  | 標示 | 意思 |
  |---|---|
  | `[G]` | global 開,此專案也開 |
  | `[P]` | global 關,只在此專案開 |
  | `[x]` | global 開,但此專案關掉 |
  | `[ ]` | 關 |
  | `[=]` | 唯讀,開(帳號同步或內建,`cck` 不能切換) |
  | `[-]` | 唯讀,關 |
  | `[!]` | 在某層 `enabledPlugins` 中,但沒有安裝 |

  「唯讀」只表示 `cck` 不切換它;Claude Code 仍以三層設定檔的 `enabledPlugins` 決定內建與帳號同步 plugin 的開關(local > project > user)。有一層設定它時,`src` 為該層;都沒設定時以 `claude plugin list` 的 `enabled` 為準,`src` 為 `bltn` / `acct`。設定檔讀不到時,開關仍取 `claude plugin list`(在該目錄執行),決定層為 `unknown`。

  判斷方式:`cck` 自己讀 user、project、local 三層設定檔的 `enabledPlugins`。**不使用** `claude plugin list` 的 `projectEnabled`,因為 `false` 只代表「此層沒有設定」,不代表「關掉」。

- **家目錄專案**:`~` 的 project 層設定檔就是 global 設定檔(`~/.claude/settings.json`),所以 `~` 只有 `[G]` / `[ ]` / `[=]` / `[-]` / `[!]`,專案層調整只能經 local 層(`~/.claude/settings.local.json`)。畫面需明示此情況。

- **比對「實際載入」與「設定應載入」**:每個執行中的 session 顯示兩者的差異,列出**哪些 skill**、**由哪一層造成**。這直接回答問題 1。第一版比對 skill;MCP 的載入狀態可由對話紀錄的 `deferred_tools_delta`(`pendingMcpServers`、`failedMcpServers`)取得,第一版只顯示,不做比對。多數 `deferred_tools_delta` 記錄不含這兩個鍵,所以每個鍵各取「最後一筆含該鍵的記錄」;沒有任何記錄含某鍵時,該值為 `unknown`(畫面 `mcp unknown` 或 `mcp: 1 pend unk fail`),不得顯示 `mcp ok`。

- **用量當參考,不當結論**:顯示 Claude Code 自己記的使用次數,加上每個 plugin 佔用的 token 估計。次數的單位不一致(hook 與語言伺服器每次觸發都算一次;skill 只有幾次),畫面上兩者並列。

- **查不到就說查不到**:任何讀不到、解析失敗或不確定的值一律顯示 `unknown`(窄欄可縮寫為 `unk`),不得顯示成 `0`、`ok`、「無差異」。`unknown` 不參與比較、不觸發任何動作。欄位「不適用」(例如語言伺服器沒有 token 估計)顯示 `·`,與 `unknown` 區分。

## 第一版(唯讀)

| 功能 | 說明 |
|---|---|
| 總覽 | 專案 × plugin × 狀態 × 已安裝版本 × 最新版本(取自本機 marketplace 副本,不連網)× 用量 × token 估計 × 來源層 |
| Session 清單 | 本機所有 session(互動與背景):目錄、名稱、種類、狀態、Claude Code 版本(低於目前版本時寫 `2.1.317 (current 2.1.339)`,目前版本為 `~/.local/share/claude/versions/` 中最新者)、tmux 位置、待生效的 skill 差異數 |
| Session 詳情 | 選中 session 時,右欄列出「實際載入 vs 設定應載入」的 skill 名稱,每項附來源層與原因 |
| 搜尋 | 依名稱與說明即時篩選 plugin 與 skill;符合的 skill 顯示在所屬 plugin 之下。查詢依空白拆成多個詞,每個詞都出現在名稱、id 或說明中才算符合(plugin 可由自身欄位與其 skill 的欄位合起來符合);比對時 `-`、`_`、`:` 視同空白(`code review` 找得到 `code-review`)。`cck search` 的文字輸出每個 skill 附 `skillOverrides` 值(或 `ignored <值>`)與 `[使用次數]`,plugin 附 `src`,下方附其說明與 MCP server,有結果時最後附圖例 |
| 解釋 | 某個 plugin 或 skill 在此目錄為何生效或不生效,由哪一層決定 |

第一版**不寫入任何檔案、不對其他 session 送任何訊息或按鍵、不執行任何 `claude plugin enable|disable|update|install`**。唯一會執行的外部指令是唯讀的 `claude plugin list --json`、`claude plugin details`、`claude agents --json`,皆有逾時,失敗時對應欄位顯示 `unknown`。`cck` 本身只寫入 `~/.cache/cck/`;但被呼叫的 `claude` CLI(`plugin list`、`plugin details`)會在 `~/.claude/plugins/cache/…/<版本>/.in_use/`、`~/.claude/plugins/synced/…/.in_use/` 建立又刪除 pid 項目,使這些目錄的 mtime 變動。這是 `claude` 本身的副作用,不改動任何設定檔(`~/.claude.json`、`settings*.json` 不變),視為可接受。另以唯讀方式讀取 Claude Code 執行檔的內容(只做字串比對,不執行)來辨認編進 Claude Code 的 skill。

**寫入的例外(目前的完整清單,2026-12-09 第三輪更新)**:`cck` 大部分只讀。除了寫入自己的快取 `~/.cache/cck/`(含 `context/`、`remote/`、`backup/`;`backup/` 存的是 `~/.claude.json`、專案 `.claude/settings.local.json` 與被取代的 profile 的完整複本,**含其中的登入資訊等機密**,權限 0600,每種只保留最新 20 份),只有下表這些寫入或會改變東西的執行。開關 plugin、刪除、開關 MCP server、套用 profile 都要使用者先看過要改什麼並按鍵確認;執行 `/context` 不需每次確認(2026-12-09 使用者核准),但只在受信任或沒有專案層設定的資料夾自動執行。CLI 子指令只讀,例外是 `context-start`、`tokens`、`remote --measure`(會跑 `/context`)與 `profile suggest --save`、`profile apply`(存 profile、按 `y` 後合併):

| 例外 | 怎麼做 | 一律不做的情況 |
|---|---|---|
| 開關 plugin(`o` / `O`) | 執行 `claude plugin enable\|disable <id> --scope user\|project\|local --json`(`set_plugin_enabled`);開關 plugin 時 `cck` 不自己改設定檔,由 `claude` 指令寫入 | 唯讀 plugin(帳號同步、內建);不執行 `claude plugin update` / `install` |
| 刪除(Disk usage 中的 `x`,只有按 `y` 才刪,其他任何鍵取消) | 舊版執行檔 `~/.local/share/claude/versions/<ver>`:`os.remove`;plugin 快取舊版目錄 `~/.claude/plugins/cache/<market>/<plugin>/<ver>`:`shutil.rmtree`;某專案的 Claude Code 資料:`claude purge <path> --yes`(`purge_project`,也會刪掉該專案的 `memory/`,確認畫面寫出 `includes memory/ (N files)`) | `~/.local/bin/claude` 指向的版本、執行中 session 用的版本;`installed_plugins.json` 記錄的版本、`.in_use/` 有存活 pid 的目錄;有執行中 session 的專案;`other` 列。按 `y` 時重新檢查這些條件,狀況改變就寫 `in use now, nothing deleted`。路徑先 `realpath`,必須在上述根目錄內、深度正確;符號連結不跟隨也不刪除 |
| 量測開始時的 context(`/context`) | 在專案目錄執行 `claude -p --no-session-persistence --output-format stream-json --verbose --settings '{"disableAllHooks": true}' /context`(`sources.context_start`,逾時 60 秒;`--settings` 的 JSON 是單一 argv 元素,不經 shell):不呼叫模型、不計費、不存 session,不執行任何 hook(2026-12-09 起;總數因此不含 hook 注入的內容)。只在資料夾受信任或沒有專案層設定時自動執行(見下方「信任」);其餘需使用者按 `m` 看過警告後按 `y`,或 CLI 加 `--allow-untrusted`。Claude Code 會建立空的 `~/.claude/projects/<編碼路徑>/memory`(目錄是新的也會建立該專案目錄);`cck` 在執行前記下這兩個目錄是否存在,執行後(含逾時、失敗,以及互動介面在測量中離開:`finish_context` 在 `stop_running` 之後最多等 3 秒讓 `claude` 結束再清理)只對原本不存在者以 `os.rmdir` 移除 | 目錄不是空的(期間有 session 寫入)、是符號連結或位於符號連結之下、原本就存在:一律不動。結果快取於 `~/.cache/cck/context/`,失敗、逾時、無法解析時為 `unknown`,不快取、不寫成 0 |
| 量測 remote-control session(第三輪 Task 5) | 對**執行中**的 remote-control session,在它的資料夾執行同一個 `/context`,加上 `--mcp-config <它的 mcp.json> --strict-mcp-config`,有與沒有 `--append-system-prompt-file` 各 3 次(`remote.measure`);信任規則同上(否則 `m` 警告後按 `y`,CLI `cck remote --measure --allow-untrusted`)。只讀 `/proc/<pid>/cmdline` 與 cwd、bridge 檔的大小與 server/header 名稱。結果(只有 tool 名稱與數字、設定檔雜湊)快取在 `~/.cache/cck/remote/` | 已結束的 session;寫入、移動或刪除 `~/.claude/bridge-spawn` 裡的任何檔案;顯示或快取 url、header 值、session id |
| 開關 MCP server(MCP server 列按 `o` / `O`,只有按 `y` 才改;第三輪 Task 3) | 只在這個資料夾:在 `~/.claude.json` 的 `projects["<資料夾>"].disabledMcpServers` 加入或移除名稱(與 `/mcp` 的「Disable」寫的是同一處;`cck/mcpswitch.py`)。保護:先備份到 `~/.cache/cck/backup/`、只以文字方式改這一個清單、寫暫存檔再 rename、rename 前確認 size/mtime/inode 沒變(變了重讀重試一次,否則放棄並告知)、寫完讀回驗證。改完提示哪些 session 要重開 | `~/.claude.json` 的其他鍵(含登入資訊);外掛本身的開關(用外掛列的 `o`);claude.ai 連接器在所有資料夾停用屬帳號設定,只顯示網址 `https://claude.ai/customize/connectors` 與步驟 |
| profile(第三輪 Task 5) | 存成 `~/.config/cck/profiles/<名稱>.json`(只允許 `enabledPlugins`、`permissions.deny`、`env`)。Token usage 中按 `p` 看過差異後按 `y`(或 `cck profile apply` 後輸入 `y`)合併進專案的 `<資料夾>/.claude/settings.local.json`,保護同上(備份、暫存檔 + rename、檢查、讀回);profile 沒提到的鍵原樣保留,deny 規則只加不刪。`c` 只顯示 `claude remote-control --settings <profile>` 指令並警告會失去 auto-compact 與 auto mode | `env` 的值不顯示;不改 `.claude/settings.json`、user 設定或 claude.ai 帳號設定 |

其他規則照舊:除了上表的 `~/.claude.json` `disabledMcpServers` 與專案的 `.claude/settings.local.json`,不編輯任何設定檔;不執行 `claude plugin update`,不對其他 session 送訊息或按鍵,不動 claude.ai 帳號設定。

**開始時的 context(2026-12-09)**:專案頁以 Claude Code 自己的 `/context` 顯示一個新 session 在該目錄開始時的 token 數。
- **執行與快取**:互動介面在顯示某專案頁時於背景執行(不出現在載入轉圈中,群組列寫 `measuring…`),測試用的 `Loader` 預設不執行。快取鍵為目錄與指紋(`context_fingerprint`):三層設定檔、`.mcp.json`、`installed_plugins.json` 的內容雜湊,`~/.claude.json` 只取 MCP 相關鍵(`mcpServers` 與該專案的 `mcpServers`、`enabledMcpjsonServers`、`disabledMcpjsonServers`、`disabledMcpServers`、`enableAllProjectMcpServers`;其餘欄位 Claude Code 隨時改寫,不納入),skill / agent / command 目錄與 CLAUDE.md 的 stat,`claude` 執行檔。指紋相同就讀快取;`r` 對之後開啟的每個專案強制重跑一次。帳號 claude.ai connector 的變動與 skill 目錄內單一檔案的修改不在指紋內,需按 `r`。
- **解析**:優先讀 stream-json 中 assistant 紀錄的 `context_usage`(精確整數、每個 category 的 `kind`)與 init 紀錄的 `mcp_servers`(名稱與狀態);沒有時讀 result 的 markdown(數字經四捨五入,如 `18.8k`、`~120`、`< 20` 取 20;`exact` 為 false);表格依表頭讀取。hook 紀錄略過。總數或 category 表讀不到即為 `unknown`;明細表中讀不到的列略過並計數(`e` 會註明)。
- **哪些 MCP tool 在開始時載入**:`/context` 的 MCP Tools 表沒有標出 deferred,只有 category 的兩個總數。`cck` 只在「恰好一組 tool 的 token 加總等於已載入總數」時才採用該分法(精確數字、子集合和唯一;一方為 0 時為全部載入或全部 deferred);實機樣本(152 個 tool、已載入 1570)有多組解,所以 server 的 at start 多半是 `unk`,all tools 一律精確。對話紀錄的 `deferred_tools_delta` 因 session 而異,與 `/context` 的總數對不上,不採用。
- **畫面**:專案頁最後(MCP servers 之後)一個可收合的 `Context at start (18.8k / 400k)`,展開為每個 category 一列(tokens 在 tokens 欄、百分比在 used 欄;deferred 者寫 `loaded when used`),`Custom agents` 可再展開列出每個 agent。MCP servers 群組展開時有欄名列(`all` / `start` / `last`):all tools 在 used 欄、at start 在 tokens 欄、上次 session 狀態在 source 欄;`/context` 列出 tool 的 server 可展開,列出每個 tool 的 tokens 與 `at start` / `deferred`。`/context` 有而 MCP 表沒有的 server(未被最新 session 記錄的 claude.ai connector 等)也列出。skill 列的 tokens 欄為該 skill 在 `/context` skill listing 中的 tokens(帳號同步 skill 也以短名比對;沒有列出則留白)。這些新列的說明面板沿用專案說明面板的三列格式:第一列是什麼、第二列重點、第三列(dim)其他事實,細節放在 `e`。專案頁所有列(plugin、skill 與 skill 分組、Hooks 群組與 hook、MCP servers 群組與 server,含 `/context` 測量中或失敗時)的說明面板都用此格式,最多三列(畫面 30 列以上也不用第四列);需要處理的事(plugin 未安裝或狀態不明、`skillOverrides` 對 plugin skill 無效、skill 被遮蔽、MCP server 被標為需要登入、上次連線失敗、`.mcp.json` 未核准、檔案讀不到)才放在第二列並加 `! `(warn 色),其餘事實(token、上次 session 狀態、更新、說明)放在第三列。區段列與註記列(`On (3)`、`(no skills)` 等)顯示專案本身的面板。
- **plugin 的 tokens 欄**:有 MCP server 的 plugin(`claude plugin details` 無法計算 MCP,原本是 `unk`)在此目錄開啟時改用 `/context`:skills + agents + 開始時載入的 MCP tools;開始時載入哪些 tool 不明時仍為 `unk`,但寫成 `≤N`(N = skills + agents + 全部 MCP tools,上限),排序時仍視為 unknown。沒有 MCP 的 plugin 保留 `plugin details` 的數字(關閉的 plugin 也有、不需執行 `/context`,且兩者估法不同),`e` 同時列出 `/context` 的 skills / agents 數字。
- **CLI**:`cck context-start [--dir DIR] [--refresh] [--allow-untrusted] [--json]`;讀不到時結束碼 1、文字寫 unknown;資料夾未受信任時結束碼 1、寫 `not measured: folder not trusted` 與原因(JSON 為 `{"dir", "context": "not measured: folder not trusted", "trusted_by", "project_settings"}`),`--allow-untrusted` 照樣執行並在 stderr 印警告。`cck overview` 不執行 `/context`。
- **信任(第三輪 Task 1,2026-12-09)**:`claude -p` 不問是否信任資料夾,所以 `sources.context_trust` 決定能否自動量測:資料夾本身或任一上層資料夾在 `~/.claude.json` 的 `projects[...]` 為 `hasTrustDialogAccepted: true`(只沿資料夾的**真實路徑**往上找:Claude Code 在符號連結的資料夾裡以真實路徑工作,連結所在的上層受信任不算;2026-12-09 審查後修正,見實測紀錄),或沒有專案層設定,才自動執行。專案層設定的範圍:`.mcp.json` 看資料夾本身**與所有上層**(Claude Code 也會讀上層的 `.mcp.json`,見實測紀錄);`.claude/settings.json`、`.claude/settings.local.json` 只看資料夾本身(Claude Code 只從啟動的資料夾讀這兩個檔;`~/.claude/settings.json` 是 user 設定,不算)。其餘情況群組列寫 `Context at start (not measured: folder not trusted)`(窄於 55 欄時 `not trusted: m`),說明欄第二列為 `! m measures anyway (it warns first): MCP servers here may start`,`r` 也不會執行;`m` 顯示會讀到的設定檔與警告,只有 `y` 執行。之前手動量過的結果仍從快取顯示(不重跑)。快取版本升為 2(舊快取是在 hook 開著時量的)。
- **Token usage(第三輪 Task 2,2026-12-09)**:左欄 TOOLS 的 `Token usage`,把佔用上下文的東西每項一列:skill、MCP server(enter 展開成各 tool)、agent、CLAUDE.md(/context 的 memory files)、system prompt / system tools / MCP server instructions。欄位 `item`、`kind`(右欄 70 欄以上才顯示;80 欄終端機時省略,說明欄第一行有)、`at start`、`when used`(deferred:用到才載入)、`state`(文字)。依 at start + when used 由大到小,沒有數字的排最後。第一列 `for project ~/x` / `for session <name> (<folder>)`,enter 展開可選任一專案或 session;預設為上次在右欄開過的專案或 session,否則啟動的資料夾。資料:沿用專案頁的 `/context` 快取與信任閘門(`sources.context_start`、`context_trust`;未受信任時寫 `not measured: folder not trusted`,`m` 照舊),解析沿用既有的 stream-json `context_usage`(不另解析文字表;memory file 另保留 `type`)。專案模式:/context 只給 MCP 已載入與 deferred 的總數,`loaded_tools` 找不到唯一分法時,server 與 tool 的 state 為 `split unknown`(窄欄 `not split`),數字放在 when used,說明欄與 `e` 寫原因;`.mcp.json` / `~/.claude.json` 中 `alwaysLoad: true` 的 server 寫 `inferred at start`。session 模式:數字用該 session 資料夾的 /context(新 session 的數字),標記取自對話紀錄(`resolve.session_token_parts`):skill listing、agent listing(內建 agent 不列)、mcp_instructions_delta、prompt_snapshot(最後一筆有 tools 者:開場就有完整定義的 MCP tool)與 deferred_tools_delta(addedNames − removedNames;surfacedNames 視為開場)。state:`loaded`、`not loaded`、`when used`、`changed`(CLAUDE.md 在 session 讀取後改過,說明欄第二行 `! ...`)、`file gone`、`not recorded`(紀錄沒有這類資料)。/context 沒列出、但 session 有的項目以字元數估算(`~`,每 token 約 3.0 字元,見實測紀錄)。只保留名稱與長度,不讀定義內容、CLAUDE.md 內文、session_context(含 email)。CLI:`cck tokens [--dir D | --session NAME] [--json]`。
- **MCP server 開關(第三輪 Task 3,2026-12-09)**:專案頁 MCP servers 群組的 server 列按 `o`(`O` 相同)= 只對這個資料夾停用或重新啟用該 server,做法與 `/mcp` 的「Disable in this project」相同:改 `~/.claude.json` 的 `projects["<資料夾>"].disabledMcpServers`(`cck/mcpswitch.py`)。所有種類一律如此,包含外掛的 server(名稱為 `plugin:<外掛>:<server>`,`resolve.mcp_switch_name`);外掛 server 的確認畫面另外說明「整個外掛(含 skill)要關,請到外掛列按 o」。不呼叫任何 `claude` 指令(`claude mcp` 沒有開關指令)。確認畫面列出:會加入/移除的名稱、只影響這個資料夾(子資料夾不繼承)、備份位置、這個資料夾裡正在執行的 session 名稱(要重開才生效;`/mcp` Reconnect 是否有效未實測);claude.ai 連接器另附帳號層級的步驟(打開 https://claude.ai/customize/connectors,找到該連接器按「Disconnect」;cck 不寫入、也未開過該頁)。只有 `y` 才寫入。寫入保護:先把讀到的位元組存到 `~/.cache/cck/backup/claude.json.<時間>`(0600,保留最新 20 份);以文字方式只改那一個清單(或新增該鍵/該資料夾項目),其他位元組完全不動(Claude Code 的格式:JSON.stringify 縮排 2、檔尾無換行、部分字串內的 `\uXXXX` 跳脫都保留),改完先解析並與預期資料比對;寫到同目錄暫存檔、`fsync`、沿用原檔權限,`os.replace` 前再比對 size、mtime、inode,變了就重讀重試一次,仍變就放棄並告知(不覆蓋);寫完讀回比對清單。`~/.claude.json` 是符號連結或不是一般檔案時拒絕。列上狀態欄寫 `off here`,說明欄第二行 `turned off for this folder only (in ~/.claude.json); o turns it back on`;停用清單中有、但其他來源都沒列出的名稱(新 session 不再記錄的連接器、已關的外掛的 server)仍列出(來源依名稱:`plugin <外掛>`、`claude.ai connector`、`turned off here`),才能再開回來。`/context` 以全名列出已停用的外掛 server 時不重複成另一列。

### 資料來源

| 資料 | 來源 |
|---|---|
| 專案清單 | `~/.claude/projects/` 目錄名稱(以 `-` 編碼的路徑),還原後存在的目錄;加上 `~/.claude.json` 的 `projects` 鍵。編碼有歧義(`-` 可能是 `/`、`-`、`_`、`.`),所以先取該目錄對話紀錄中記錄的 `cwd`(每份只讀開頭 1 MB,最多看最新 3 份;`encode_path(cwd)` 等於目錄名稱且目錄存在才採用),沒有時才逐層還原;逐層還原時同一層先找完全相符者,再進入前綴相符的子目錄(`/w/my-proj` 優先於 `/w/my/proj`) |
| plugin 安裝與版本 | `claude plugin list --json`(`id`、`version`、`scope`、`installPath`、`enabled`、`summary`、`mcpServers`;說明與 MCP server 缺少時補自 `<installPath>/.claude-plugin/plugin.json`、`<installPath>/.mcp.json` 與 marketplace 項目)。內建以 `@builtin` 後綴辨識,帳號同步為 `scope: synced`。每次執行只在中立目錄 `/` 執行一次,供所有目錄使用(例外與理由見「啟動速度的修訂」)。同一次執行中只要逾時一次,或 `claude` 執行檔無法執行,其餘目錄直接視為 `unknown`,不再逐一等待逾時;其他失敗(非零結束碼、無法進入該目錄、輸出不是 JSON 清單)只記在該目錄,不影響其他目錄(互動介面 reload 時都重設) |
| plugin 開關 | 三層設定檔的 `enabledPlugins`:user `~/.claude/settings.json`;project `<dir>/.claude/settings.json`;local `<dir>/.claude/settings.local.json` |
| plugin 內的 skill | `<installPath>/skills/*/SKILL.md` 的 frontmatter(`name`、`description`),完整名稱為 `<plugin>:<skill>`;plugin 指令 `<installPath>/commands/*.md` 也出現在 `skill_listing`,一併列入,完整名稱為 `<plugin>:<檔名去掉 .md>` |
| 使用者 skill | `~/.claude/skills/*/SKILL.md`(可為 symlink);名稱不帶前綴 |
| 專案 skill | `<dir>/.claude/skills/*/SKILL.md`;名稱不帶前綴,只在該目錄生效(`<dir>` 為 `~` 時即使用者 skill,不重複列) |
| 自訂指令 | user 層 `~/.claude/commands/*.md`、專案層 `<dir>/.claude/commands/*.md`(只讀第一層);在 `skill_listing` 中以不帶前綴的名稱出現,名稱為檔名去掉 `.md`;說明取 frontmatter 的 `description`,沒有時取內文第一個非空行 |
| 帳號同步 skill | `~/.claude/skills/synced/` 之下;唯讀 |
| skill 個別設定 | 各層設定檔的 `skillOverrides`(`on` / `name-only` / `user-invocable-only` / `off`);第一版只讀取,依實測 4、5 的規則算進「設定應載入」並在解釋中顯示 |
| 編進 Claude Code 的 skill | 對話紀錄中不帶前綴、又查不到其他來源的名稱,到 Claude Code 執行檔中以位元組比對(名稱加引號、說明前 48 字;2.1.339 起字串表不加引號,改認「名稱後緊接說明前綴」或至少 32 字的說明前綴單獨出現,不加引號的名稱單獨出現不算;含非 Latin-1 字元的字串整串以 UTF-16LE 存放,所以說明前綴與「名稱後緊接說明前綴」也以 UTF-16LE 形式比對);執行檔取 `~/.local/share/claude/versions/<對話紀錄的 version>`,不存在時取該目錄中最接近的版本(不低於它的最小版本,沒有則取低於它的最大版本),目錄中沒有任何版本時才改用 `PATH` 上的 `claude`,並在說明中寫出「checked against <搜尋的版本>; session ran <session 的版本>」。對話紀錄的 version 取檔尾最後一筆 user / assistant 記錄(或 `skill_listing` 記錄)的值,略過 system 等記錄(可能由別的 Claude Code 行程寫入)。結果依比對規則版本、執行檔路徑、大小、`mtime_ns` 快取於 `~/.cache/cck/bundled/`,快取中格式不符的項目一律捨棄。同一個名稱在不同對話紀錄中說明不同時,每組(名稱, 說明)各自是一個快取項目;`cck sessions`、總覽/搜尋與 `cck explain` 都先收集所有待比對的組合,每個執行檔只搜尋一次。只認比對得到的名稱,其餘仍為 `?`。`cck explain` 只對**曾出現在 `skill_listing` 中**的名稱做此比對(先查該目錄的對話紀錄,再查總覽與搜尋所用的「各目錄最新對話紀錄」,每份都以其自身版本的執行檔比對,所以三者結果一致),因為常見單字一定以字串形式存在於執行檔中,只比對到名稱不能證明什麼 |
| 最新版本 | `~/.claude/plugins/known_marketplaces.json`(`installLocation`、`lastUpdated`)、`<installLocation>/.claude-plugin/marketplace.json`(`plugins[]`、`renames`)、`<installLocation>/<source>/.claude-plugin/plugin.json` 的 `version`、`installed_plugins.json` 的 `gitCommitSha`;marketplace 的 commit 取 `.gcs-sha`,或 `.git/HEAD` → `refs/…` → `packed-refs`。`cache/` 下的舊版目錄與遠端快取(`plugin-directory-cache-v2.json`、`plugin-catalog-cache.json`)不用來判斷最新版本 |
| 用量 | `~/.claude.json` 的 `pluginUsage`、`skillUsage` |
| token 估計 | `claude plugin details <name>`,最多 8 個同時執行(第一個先單獨執行,失敗就改為逐一執行,維持單次逾時與失敗總時間上限;同一 plugin 同時只執行一次);互動介面在背景執行,尚未取得者 `tok` 欄顯示 `…`;結果快取於 `~/.cache/cck/`(這是 `cck` 唯一會寫的位置,不屬於 Claude Code),以名稱與版本為鍵;內建 plugin 沒有版本,以 Claude Code 執行檔為鍵;其他沒有版本的 plugin 不寫磁碟快取 |
| session | 以 `claude agents --json` 為主(含背景 session、`state` / `status`);互動 session 再以 `~/.claude/sessions/<pid>.json` 補上 `version`、`tmux`、`procStart`、`updatedAt` |
| 實際載入的 skill | 對話紀錄 `~/.claude/projects/<編碼後 cwd>/<sessionId>.jsonl` 中 `attachment.type == "skill_listing"` 的記錄;`isInitial` 為真者是完整清單,其後為增量。逐行串流讀取,先以字串比對過濾,不得把整個檔案載入記憶體(單檔可達 180 MB) |

### 來源層名稱對照

| 來源層名稱(JSON、解釋) | 畫面 `src` 欄 | 意思 | `claude plugin list` 的 `scope` |
|---|---|---|---|
| `user` | `user` | `~/.claude/settings.json` | `user` |
| `project` | `proj` | `<dir>/.claude/settings.json` | `project` |
| `local` | `locl` | `<dir>/.claude/settings.local.json` | `local` |
| `account` | `acct` | 帳號同步 | `synced` |
| `builtin` | `bltn` | 內建 | `user` + `@builtin` 後綴 |
| `skills` | `skls` | `~/.claude/skills/` 下的使用者 skill | (無) |
| `project-skills` | `pskl` | `<dir>/.claude/skills/` 下的專案 skill | (無) |
| `user-commands` | `ucmd` | `~/.claude/commands/*.md` 自訂指令 | (無) |
| `project-commands` | `pcmd` | `<dir>/.claude/commands/*.md` 自訂指令 | (無) |
| `bundled` | `bndl` | 編進 Claude Code 執行檔的 skill(如 `simplify`、`loop`);解釋寫明「bundled with Claude Code <版本>」,只有加引號的名稱或不足 32 字的說明前綴比對到時寫「probably bundled」 | (無) |

畫面上「global」一詞只用來描述 user 層的開關狀態(`[G]`)。JSON 與解釋文字用第一欄的來源層名稱;畫面、CLI 文字輸出與說明頁的 `src` 欄一律用第二欄的 4 字縮寫(`model.SRC_ABBR`)。

### 「設定應載入」的計算

對 session 的 cwd:啟用中 plugin 的 skill + 使用者 skill + 專案 skill + user 層與專案層自訂指令 + 帳號同步 skill,扣掉被 `skillOverrides` 隱藏者(同一個不帶前綴的名稱只算一次:依序為啟用中內建 plugin 的 skill、使用者 skill、專案 skill、user 層自訂指令、專案層自訂指令,先出現者勝出,即個人優先於專案、skill 優先於同名指令;依 Claude Code 文件,未實測。其餘同名者在總覽與搜尋中標 `(shadowed by <來源>)`,解釋中以「Also: …」說明)。專案 skill 或自訂指令目錄存在卻讀不到時,不帶前綴的已載入名稱一律記為 not compared。內建 plugin 的 skill 清單取自 `claude plugin details`(只有名稱,說明取最新對話紀錄 `skill_listing` 中的文字);無法得知時標為 `unknown`,不列入差異。`claude plugin list` 失敗時無法算出 plugin 的差異,session 的待生效差異顯示 `pending unk`,不得顯示 `pending none`。實際載入但無法判斷的名稱(來源的 skill 清單不明、plugin 開啟但 `skills/` 與 `commands/*.md` 都沒有該名稱(可能是 agent、巢狀指令,或 session 開始後 plugin 有變動)等)記為「not compared」並附原因,出現在 session 詳情、`cck sessions` 與 JSON(`not_compared`)。設定應載入但未載入的帳號同步或內建 plugin skill,若可能是此 session 根本不載入該類 plugin(規則見第四輪修訂說明),也記為「not compared」,不計入 `pending` 的 `+`。差異分三類:`+`(重新載入後會多出)、`-`(會消失)、`?`(實際載入了但查不到來源)。

`skillOverrides` 依實測 4、5(2.1.337)的規則:

| skill 種類 | 規則 | 依據 |
|---|---|---|
| marketplace plugin 的 skill(`plugin:skill`) | 完全不受 `skillOverrides` 影響;要隱藏只能關掉 plugin(`enabledPlugins`) | 實測(project、local、`--settings`);user 層為推測 |
| 使用者 skill、編進 Claude Code 的 skill | 以不帶前綴的名稱為鍵,合併各層:local > project > user,較後的層勝出(local `on` 可蓋掉 project `off`) | 實測(project、local);user 層為推測 |
| 帳號同步 skill、內建 plugin 的 skill | 暫照上一列(以 `:` 之後的名稱為鍵,例如 `anthropic-skills:docs` 用 `docs`),解釋中註明未實測 | 未實測 |
| 專案 skill、自訂指令(user 層與專案層) | 照使用者 skill 的規則,解釋中註明未實測 | 未實測 |
| 帳號同步 plugin 的 skill | 暫照 plugin 規則,解釋中註明未實測 | 未實測 |

plugin skill 的解釋只在 `skillOverrides` 設有其鍵(因而被忽略)時才附「skillOverrides has no effect on plugin skills …」;plugin 已關時不再加「Turn the plugin off instead.」。

值的效果:`off` 與 `user-invocable-only` 都不出現在 `skill_listing`(從清單無法區分);`name-only` 仍在清單中,但沒有說明;`on` 為一般列。policy 與 `--settings`(flag)層 `cck` 讀不到,不列入。

`disableBundledSkills`:執行檔文字寫明編進 Claude Code 的 skill 可由「`disableBundledSkills` 設定或 `CLAUDE_CODE_DISABLE_BUNDLED_SKILLS` 環境變數」關閉。`cck` 讀三層設定的 `disableBundledSkills`(local > project > user,較後的層勝出;值不是布林時為 `unknown`)。結果為 `unknown`(值不是布林或設定檔讀不到)且未被 `skillOverrides` 隱藏時,bundled skill 不當成開啟:解釋的生效與決定層為 `unknown`,總覽與搜尋寫 `simplify (disableBundledSkills unknown)`(互動介面 `unk (disableBundledSkills)`,`src` 為 `unk`),session 中已載入者記為 not compared。為 `true` 時,總覽與搜尋的 bundled skill 列標為 off(CLI 寫 `simplify (off: disableBundledSkills in local)`,互動介面寫 `off (disableBundledSkills)`,`src` 欄為決定層),解釋寫明由該層關閉,並附「效果推自執行檔文字,未實測」;session 中已載入的 bundled skill 列為 `-`。環境變數 `cck` 看不到,bundled skill 的解釋一律附註此事。

編進 Claude Code 的 skill 無法事先列出,所以只在 session 詳情中歸類:實際載入且在執行檔中找到者標 `bndl`,不算差異;若被 `skillOverrides` 隱藏,列為 `-`。搜尋與總覽另有「bundled skills」一組,取自各目錄最新對話紀錄的 `skill_listing`,只列在執行檔中找到的名稱;沒有 session 載入過的名稱搜尋不到(畫面註明)。這一組是各目錄的聯集,所以此目錄最新對話紀錄沒有載入的名稱標出出現過的版本與目錄(`artifact-design (seen in 2.1.317, ~/service/hpc-arena-server)`;解釋同樣寫出)。`cck explain` 遇到同時是 plugin(或 plugin 內 skill)名稱與編進 Claude Code 的 skill 的不帶前綴名稱時,附註「Also: bundled skill …」。

Session 詳情的標題把實際載入數拆開,使數字可加總:`loaded 70 (53 expected + 17 bundled + N other), pending none, 10 not compared, mcp ok`(沒有 not compared 的名稱時省略該段;窄欄縮為 `exp`、`bndl`、`10 n/c`,放不下時省略 MCP,MCP 仍見於說明列;再放不下時省略拆分,只寫 `loaded 70`)。「not compared」不計入 `pending`,但兩個只差在 not compared 名稱的 session 由此可看出不同;左窗 SESSIONS 中 session 下方的資訊列同樣寫出(`pending +2 -1, 10 not compared` 或單獨 `10 not compared`;超過 24 欄時寫成 `10 n/c`)。詳情清單為三層樹(見「Session 檢視樹狀化與說明列的修訂」):最上方 `NEEDS ATTENTION` 依序列出 `+`/`-`/`?` 差異列與 not compared(`n/c`)列,其下的組與 plugin 內同樣先列需要注意者、再列其餘相符的列。差異原因先寫結論:`appears after reload: …`、`disappears after reload: …`、`no known source: …`。`sessions --json` 中「設定應載入」的 plugin skill,其 `source` 為決定該 plugin 開啟的層。

### 畫面

**第四輪(2026-12-09)起**:左欄選對象(專案、session、remote-control session),右側永遠是同一個逐層點進去的畫面(像 ncdu),取代原本的 Project、Session、Token usage 三種畫面;左欄 TOOLS 只剩 `Unused plugins` 與 `Disk usage`,remote-control session 列在 SESSIONS(右端寫 `remote`)。右側固定 4 行開頭:

1. `Project · <名稱> · <資料夾>`(session 為 `Session`,remote-control 為 `Remote session`),右端 `/ search`;資料夾放不下時整段省略,不截斷。
2. context 用量與長條:專案為 `at start`(新 session 在此資料夾開始時的大小,來自 `/context`,hooks 關閉),session 為 `now`(最後一則回覆);沒有數字時寫原因(`tokens at start: not measured: folder not trusted (m measures)`、`tokens now: not recorded: no reply in this session yet`),不寫 `unk`。
3. 一個重點(`Inventory.headline`);需要處理時以 `! ` 開頭、用警告色。放不下時從後面的 `: …` 子句去掉。
4. 欄名 `name | state | tokens`(加長條;寬時再加 `note`);排序所依的欄名加 `▲`(由小到大、a 到 z)或 `▼`(由大到小、z 到 a),tokens 欄靠右對齊,記號放在字前(`▼tokens`)。

每一層預設依 tokens 由大到小排序(沒有數字的 `·` 在最後),可改用任一欄排序(見下方「排序」);有下一層的列前面是 `▸`,其後一欄是開關記號(見下方「開關記號」)。`enter` / `→` 進入,`←` / Backspace 回上一層(原本那一列仍選中),在最上層回左欄。進入後第一列是路徑列 `‹ MCP servers › claude.ai Notion`,寫該節點的合計;該層每一列都相同的狀態只在路徑列寫一次(`all when used`),各列的 state 欄留空。80 欄時先拿掉 note 欄、再縮短長條,名稱在常見情況不截斷;state 放不下時改用短的寫法(`state_short`),再去掉後面的子句。`/` 搜尋整棵樹(每個節點一次,列出所在位置),在結果上按 `enter` 跳到該處。

```
┌ cck ─────────────────────────────────────────────────────────────────────────┐
│ PROJECTS               │ Session · plugin-toggle-scope-display · ~   / search│
│   ~                    │ 202.4k of 400k now  ████████████▋░░░░░░░░░░░░  51%  │
│   ~/cck                │ ! 2 need attention: 2 to check                      │
│   ~/s/hpc-arena-runner │  name                state              tokens      │
│   ~/s/hpc-arena-server │> Needs attention (2) restart needed          ·      │
│    superpowers off here│▸ MCP servers (8)     8 loaded          ~146.7k █████│
│                        │▸ System (6)          always in context  ~24.1k ▉    │
│ SESSIONS               │▸ Skills (19)         65 loaded           ~9.4k ▍    │
│   hpcjudge-d… ! blocked│▸ Agents (10)         10 loaded             241 ▏    │
│ > plugin-tog… ! working│▸ CLAUDE.md (1)       1 changed             171 ▏    │
│                        │▸ Hooks (13)          ran 0 times             ·      │
│ TOOLS                  │▸ Plugins (33)        26 on, 7 off            ·      │
│   Unused plugins (1)   │                                                     │
│   Disk usage           │                                                     │
├────────────────────────┴─────────────────────────────────────────────────────┤
│ Needs attention (2)                                                          │
│ ! 2 need attention: 2 to check                                               │
│ enter: 2 items  ·  e explains it                                             │
├──────────────────────────────────────────────────────────────────────────────┤
│ enter/→ open ← back e explain t tmux / search tab pane r reload ? help q quit│
└──────────────────────────────────────────────────────────────────────────────┘
```

(取自真實 HOME 的 80 欄截圖,2026-12-09,省略了空白列。)

- **分組**:`Needs attention`(有事時在最上面)、`MCP servers`(→ 各 server → 各 tool)、`Skills`(→ 各 plugin 或 skill 資料夾,含 `Bundled with Claude Code` 與被同名者蓋過的 skill / command → 各 skill)、`Agents`、`CLAUDE.md`、`System`(system prompt、system tools、MCP server instructions、Autocompact buffer、session 中各 hook 注入的內容)、`Hooks`、`Plugins`(各 plugin 與此處的設定)、`Conversation`(只有 session,見下)。
- **`Conversation (N turns)`(第四輪 Step 3)**:只有 session 模式。一個 turn = Claude 的一次回覆(主線上 `message.id` 相同的多筆 assistant 紀錄算一次)。分組列的 state 是 `now 209.9k, 52% of limit, peak 209.9k, 1 compaction`(窄時只留前段);tokens 是「現在的 context − 資料夾 `/context` 的開場總量 − System 裡 hook 注入的量」(`~`),也就是對話本身大約佔多少;量不到開場時沒有數字並寫原因。底下兩項,順序固定(這個分組內不依 tokens 排序):
  - `Context over time`:每次回覆一列,依時間:`  12 14:03 user message, 2 more`(編號、當地時間、這一輪做了什麼:使用者訊息 / 斜線指令 / 背景通知與呼叫的工具名稱,超過約 16 字元寫 `N more`)、state 為比上一列多或少(`up 3.2k`、`down 51k`,窄時 `+3.2k`)、tokens 為當時 context(input + cache read + cache creation),長條以這一層的最大值為滿格;壓縮的位置是一列 `     15:59 compacted (auto)`(或 `(/compact)`),tokens 為壓縮後大小、state 為減少多少。note 欄(寬時)列出工具與對象。說明列第 2 行寫「Reply 12 of 108 at Dec 09 14:03: the context was 63,700 tokens」。
  - `Largest tool results`:依長度前 20 名,名稱為工具與對象(`Read app.py`、`Bash git status`、MCP 工具為 `notion-fetch (Notion)`),state 為 `turn 12` 或 `turn 12, compacted away`(窄時 `compacted`),tokens 為字元 ÷ 3.0(`~`,與其他估算相同的 `resolve.CHARS_PER_TOKEN`)。被最後一次壓縮保留的訊息(`compactMetadata.preservedMessages`)不算 compacted away。圖片不量,說明頁寫張數。分組 tokens 是仍在 context 中的工具結果總和。
  - 子代理(Agent 工具)有自己的 context:`isSidechain` 為 true 的紀錄不算(現在的版本子代理紀錄另存在 `<session>/subagents/`),分組與兩項的說明頁都寫明。
  - 隱私:只保存名稱、數字與短的對象標籤(檔名、Bash 指令前幾個一般字詞——遇到含 `=`、引號或其他符號的字詞就停,`cd … &&` 之後的那段;網址只取主機名;搜尋字串與問題不顯示);不保存訊息或工具結果的內文;控制字元一律去掉;含 `"session_context"` 的行在解析前略過。只在記憶體快取(依路徑;檔案變大時從上次讀到的位置接著讀),不寫磁碟。
- **第 3 行的用詞(第四輪 Step 3 修正)**:不再寫「2 need attention: 2 to check」,而是說明是什麼:`restart needed: MEMORY.md changed, 2 skills not loaded, 1 skill turned off but still loaded; check: 1 skill with no known source`;放不下時依序改用較短的寫法 `restart needed: MEMORY.md changed, adds 2 skills, drops 1 skill; check: …`、`restart: MEMORY.md changed, adds 2 skills, drops 1 skill; 1 to check`(`Inventory.headline_forms`)。(2026-12-09 起依下一條的規則:MEMORY.md 與來源不明的 skill 不再出現在這一行。)
- **「需要注意」的規則(使用者 2026-12-09 核准)**:`Needs attention` 與第 3 行的 `! `(警示色)只放使用者能處理的事:設定改過、重開會增減 skill、agent、MCP server 或 plugin;MCP server 啟動失敗或沒載入且能處理;session 跑的 Claude Code 比已安裝的最新版舊(`Needs attention` 中的 `Claude Code <版本>` 列,state `older version: restart`,第 3 行 `restart needed: old Claude Code 2.1.339`,窄時 `restart: old version`);設定中有但沒安裝的 plugin。**不算**:(1) CLAUDE.md / 記憶檔(含 auto-memory 的 MEMORY.md,常是 session 自己寫的)改過:列上 state 寫 `changed since the session started`(窄時 `changed`),暗色,沒有 restart 字樣;選中時說明列第 2 行(不加 `! `)寫 `the session still has the version from its start; a new session reads the new text`,`e` 頁同義。(2) cck 找不到來源的已載入 skill:先改進偵測——該 session 的 Claude Code 執行檔找不到時,再查 `~/.cache/cck/bundled/*.json` 中 cck 檢查過的**其他版本**的快取結果(只讀快取,不再掃描執行檔;`sources.bundled_elsewhere`,名稱相符且 evidence 為 desc/name 即算,取最新版、desc 優先),找到就歸入 `Bundled with Claude Code`,state `built in (Claude Code), loaded`(窄時 `built in`),note 開頭 `found in another version's program file`,`e` 頁寫出是哪一版(`resolve.elsewhere_text`,`Bundled.found_in`);都找不到才寫 `loaded, source not found`(窄時 `not found`),暗色,放在 `Source not found` 來源組,說明列與 `e` 頁寫原因(沒有已安裝的 plugin、skill 資料夾或檢查過的 Claude Code 版本有它,重開也不會改變)。CLI 一致:`cck sessions` 的 `pending` 欄不再計 `?N`(重開不會改變),`NEEDS ATTENTION` 不列這些名稱,改在 `Source not found` 組下列出原因;session 圖例為 `?=source not found`;舊的 session 摘要與說明列用 `1 skill: source not found` / `1 source not found`,不再用警示色。
- **`Skills (75)`**:括號內是 skill 數(不是來源數),state 寫 `75 on, from 18 sources`(session:`65 loaded, from 19 sources`)。名稱欄的文字由 `inventory.label` 決定(`Node.label`)。
- **Hooks 的執行次數**:Claude Code 2.1.34x 的 `hook_success` 與 `stop_hook_summary` 紀錄把指令寫成佔位字 `command hook N`,無法對應到設定中的 hook,所以原本的 session 一律顯示 `ran 0 times`。改為:分組 state 為紀錄中的總執行次數(`48 runs recorded`:每次 Stop 一筆 `stop_hook_summary`,`hookCount` 為執行的 hook 數;其他事件只有 hook 有輸出時才有 `hook_success`);沒有 matcher 的 Stop hook 寫 `on, ran 23 times`(每次 Stop 都會跑);其他有紀錄但分不出是哪個 hook 的事件寫 `on, runs not counted per hook`;沒有紀錄的寫 `on, no output recorded`。
- **下方說明列**:每一列最多三行(是什麼與在哪、一個重點、tokens 與按鍵),`! ` 只用在需要處理時。plugin、MCP server、專案的 skill、session 的 skill / agent、hook 沿用原本的詳細寫法(`plugin_panel`、`mcp_panel`、`skill_panel`、`sskill_panel`、`hook_panel`),其他節點用共用的 `node_panel`。「not split: totals only」只在 server 的路徑列或說明列出現,tool 列的 state 欄留空或短字。
- **session 一律用名稱,不顯示 id(使用者 2026-12-09:「把所有 session hash 改成名稱」)**:畫面上(左欄、右側標題、說明列、`e` 說明頁、`t`、確認畫面、狀態列、Disk usage 的 `kept: used by session …` 與其說明)與 CLI 文字輸出(含說明文字)一律用同一個名稱,由共用的 `resolve.label_sessions` / `resolve.session_display` 產生(TUI 的 `session_label` 與 CLI 都呼叫它):有名稱就用名稱(`pick_session_name`);沒有名稱時不單寫 `untitled`,寫 `untitled · <資料夾末段> · started 10:32`(不是今天則 `started Dec 08 10:32`,資料夾為家目錄寫 `~`),窄時依序改用 `untitled · cck · 10:32`、`10:32 in cck`;兩個 session 同名時加資料夾,仍相同再加開始時間,還是相同才加 ` (2)`。說明列不再有 `id …` 事實,`e` 頁不再有 `Session id:` 一行,`cck sessions` 沒有 id 欄,`cck hooks` / `context` / `mcp` 原本的 `transcript: <路徑>` 改為 `session: <名稱>`(路徑含 id,只留在 `--json`)。只在機器讀的地方保留 id:`--json`(另加 `name` / `label` 欄位)、快取鍵、內部鍵與檔案路徑。CLI 的 `--session` / `SESSION` 除了 id 與 id 前綴,也接受名稱或 cck 顯示的標籤(完全相符;先找執行中的 session,再找已結束 session 的標題);同名多個時報錯並列出各自的標籤(含資料夾與開始時間)。
- **`e`**:每個節點都有說明頁(種類、位置、狀態、tokens 與拆分、`~` 的意思、下一層的列表),再接原本各種列的完整說明(設定層表、MCP server 的來源與停用方式、hook 的完整指令、`System` 分組接 `/context` 的總表與信任規則、skill 的狀態句)。
- **開關記號(使用者 2026-12-09 核准:不必選取就看得出每一列能不能用 `o` 開關)**:右側每一列在 `▸` 欄之後多一欄記號,再空一格才是名稱(`INV_LEAD` = 3):`◉` = 現在是開,`o` 會關掉;`○` = 現在是關,`o` 會打開;空白 = 這裡不能開關(選中時說明列寫原因,按 `o` 的狀態列也寫原因)。說明頁(`?`)的圖例:`◉ on, ○ off: o switches it; no mark: cannot be switched here`。能開關的列與 `o` / `O` 接受的完全相同,由同一個函式決定(`tui.node_switch` / `tui.plugin_switch`,`o` / `O` 的處理與按鍵列的 `o` 也呼叫它):plugin 節點(`Plugins` 分組、`Skills` 下的 plugin、`Needs attention` 中的 plugin),`Node.actions` 有 `o`(不是唯讀:內建、帳號同步;設定讀得到),且開關狀態已知(未安裝的 plugin 只在設定為開時可關);開關狀態為此資料夾的實際狀態(未安裝時為設定值)。MCP server 節點:有 `disabledMcpServers` 的名稱(`resolve.mcp_switch_name`)且清單讀得到(`Node.switch_on`:不在清單 = 開,在清單 = `off here`;讀不到 = 無記號,`o` 也拒絕);tool 列、只出現在 /context 的 server(例如 remote-control 自己的 server)沒有記號。`Unused plugins` 的 plugin 表同樣在 `▸` 之後加這一欄(`o` 在那裡是「到處都關」,所以都是 `◉`);CLI 的 plugin 表(`words=False`)不加。沒有 Unicode 的終端機(`ascii_terminal`)與其他符號一樣改成 `+` / `-`(`BOX_ASCII`)。為了 80 欄時名稱不被截斷:逐層畫面多出的 1 欄由 state 欄讓出;Unused plugins 展開後的 skill 名稱可借用 `used` 欄左邊的空白(保留一格)。測試 `tests/test_tui_switch_mark.py`:所有 fixture 的每一列「有記號」==「按 `o` 會動作」,且方向一致、按鍵列有 `o` 也一致。
- **按鍵在每一層意義相同**:`o` / `O` 在 plugin 節點(`Plugins`、`Skills` 下的 plugin、`Needs attention` 中的 plugin)開關該 plugin,在 MCP server 節點開關該 server(沿用 `y` 確認、備份、讀回檢查);在 tool 列按 `o` 只提示回上一層選 server。`m` 在未信任的資料夾量測、`p` 在 remote-control 的 claude-code-remote / claude-artifacts 節點、`t` 在 session、`x` 只在 Disk usage、`s` / `S` 在每個表格排序(見下)、`z` 只在 Unused plugins。寫入規則與確認畫面全部沿用。
- **排序(使用者 2026-12-09:「每一個 column 都要可以正序與倒序」)**:右側每個表格都能依任一欄、正反兩個方向排序。`s` 換到下一欄(依畫面上欄位的順序,只走目前寬度看得到的欄;數字欄從大到小開始、文字欄從 a 到 z 開始),`S` 同一欄反向;點欄名依該欄排序,再點一次反向。欄名上的 `▲` / `▼` 標出目前的欄與方向,狀態列寫 `sorted by state, a to z (s next column, S reverses)`。表格種類與各自的欄、預設:
  - 逐層畫面(含搜尋結果):`name`、`state`、`tokens`、`note`;預設 tokens ▼。最上層的 `Needs attention` 不論怎麼排都在最上面。
  - `Context over time`:`turn`(名稱欄,即時間順序;壓縮列依時間夾在中間)、`state`(依比上一列增減的數值,不是字串)、`tokens`、`note`;預設 turn ▲(舊到新)。
  - `Largest tool results`:`name`、`state`(依 turn 編號)、`tokens`、`note`(依字元數);預設 tokens ▼。選擇:不論怎麼排,仍在 context 中的一律排在 `compacted away` 之前(固定的第一排序鍵),狀態列寫 `still in context first, then compacted away`。
  - `Disk usage`:`size`、`kind`、`item`、`note`;預設 size ▼。舊的 `disk_sort`(size / name)仍會被讀成 size ▼ / item ▲。
  - `Unused plugins`:`state`、`plugin`、`version`、`newest`、`used`、`tokens`、`source`;預設 tokens ▼。
  - `Conversation` 分組底下的兩項順序固定,按 `s` 只提示進入其中一項再排。
  - 數字依數值排序(`2.4k` 在 `82.9k` 前,`~` 估計值依其數值);文字不分大小寫,其中的數字依數值(`turn 9` 在 `turn 10` 前、`2.1.9` 在 `2.1.10` 前);state 欄依文字。沒有數字或值的列(`·`、讀不到大小、沒有 note)正反兩個方向都排在最後;值相同時保持預設順序(tokens 再名稱)。
  - 選擇依表格種類分別記住(逐層、Context over time、Largest tool results、Disk usage、Unused plugins),存在 `~/.cache/cck/tui.json` 的 `sorts`(`{"inventory": ["name", "asc"], ...}`),重開 cck 後沿用。
  - 重新排序後選中的列仍是同一列(依列的鍵,`_keep_sel`),`o` / `O` / `x` 不會作用到別列。
  - 按鍵列在 `e explain` 之後寫 `s/S sort`(點它等於按 `s`);寬度不夠時與 `/ search` 一樣較早被省略。
- **TOOLS 的兩個畫面**也用同樣的 4 行開頭(標題、合計、一句說明、欄名)。Disk usage 讀不到大小的列 size 欄寫 `?`、note 欄寫 `not readable`,不寫 `unk`。

以下各點描述 plugin 表、session 樹與 CLI 輸出;第四輪起互動介面只在 Unused plugins 使用 plugin 表,session 樹的欄位只用於 `cck sessions` 文字輸出。

- **總覽摘要**:需要處理的數字放最前面(窄欄截斷時仍看得到):本機 marketplace 副本有較新版本時 `N update(s) available`、在 `enabledPlugins` 中但未安裝者 `N not installed`(即 `[!]` 列)、狀態不明者 `N unknown`;其後開啟的 plugin 依決定層計數(`2 user + 1 local on`),內建與帳號同步 plugin 由設定層決定時也算進該層的 on / `off here` / `off`;其餘唯讀者計為 `N read-only`,其中關閉的寫 `(M off)`。`cck overview` 的文字輸出在 plugin 表之後列出使用者、帳號同步、編進 Claude Code 的 skill(每組一列,附該目錄生效的 `skillOverrides`,如 `simplify (off)`),最後附圖例;`--json` 另有 `skill_groups`(`user` / `project` / `user_commands` / `project_commands` / `account` / `bundled`)。文字輸出與互動介面的分組依序為 user skills、project skills、user commands、project commands、account skills、bundled skills。
- **skill 列的 `skillOverrides`**:plugin 內 skill、使用者 skill、帳號同步 skill、編進 Claude Code 的 skill 的列都顯示該目錄生效的值(`off`、`name-only` 等;plugin skill 為 `(ignored …)`);互動介面依目錄分別計算。
- **`~` 的 `[G]`**:在 `~` 中 `[G]` 的意思是「此處開」(可能由 user 層或 `~/.claude/settings.local.json` 決定;`~` 下方的標記計數由 local 層打開 `+P` 或關掉 `-x` 者,說明頁與說明列亦註明);`~` 的圖例改為 `[G]on here [ ]off [=]r/o [-]r/o off [!]missing *=update unk=unknown ·=n/a`(60 欄為 `[G]on here [ ]off [=]r/o [-]r/o off [!]miss *=upd`,`unk=unknown ·=n/a` 寫在底框上),說明頁亦註明。
- **專案列標記**:左欄專案下方顯示 `+1P -1x`(此專案被 project / local 層打開 `[P]`、關掉 `[x]` 的 plugin 數),與 user 層相同者不顯示。`~` 只比較 local 層(`~/.claude/settings.local.json`)與 user 層,計數方式相同(該處的 plugin 列仍只有 `[G]` / `[ ]`,標記說明哪些由 local 層造成)。只讀設定檔與 `installed_plugins.json` 計算,不呼叫 `claude`。不在 `installed_plugins.json` 中的 marketplace plugin(未安裝)不計,與總覽摘要的 `off here` 一致;內建與帳號同步 plugin 被 project / local 層關掉時計入 `-x`,在 user 層關、被打開時計入 `+P`。
- **解釋的分層表**:每組前加標題(`enabledPlugins[<id>]:`、`skillOverrides[<鍵>]:`),未設定的列寫明鍵名(`enabledPlugins not set`),決定結果的列以 `> ` 開頭(放在列首,窄畫面折行時不會與該列分開),表末一行註明 `(> marks the layer that decides)`;`cck explain` 與互動介面的 `e` 相同。非 plugin skill 的 `skillOverrides` 判斷與解釋列使用同一個鍵(不帶前綴的名稱)。
- **`cck sessions` 文字輸出**:有欄位標題列;`pending` 欄在 `cwd` 之前(`cwd` 寬度不定,放最後使各欄對齊);每個 session 之下為與互動介面相同的分組(縮排 2 / 4 欄):`NEEDS ATTENTION` 之下差異依原因分組(同一 plugin 的 skill 合為一列,原因縮排寫在下一列),未比對的名稱以 `not compared: …` 依原因分組;其後 bundled、plugins、your skills & commands 各組與 plugin、目錄的 `k/n loaded` 計數;最後附圖例。
- **Session 詳情的 `exp` 欄**:差異列依種類決定:`+` 為 `yes`,`-`、`?` 為 `no`(被 `skillOverrides` 隱藏的編進 Claude Code 的 skill 也是 `no`);`n/c` 為 `unk`。被 `skillOverrides` 隱藏、未載入的 skill 也列出(`act no exp no`,`status` 為 `override`,`src` 為決定層)。`d` 欄 3 欄寬,not compared 列寫 `n/c`。
- **說明頁**:除快捷鍵與標示外,另有「Columns」一節說明 `st`、`ver`、`latest`、`uses`、`tok`、`act`、`exp`、`status`(含全部短碼)、節點的 `k/n` 計數與 `src` 的各縮寫(決定層 `user` / `proj` / `locl`,或來源 `acct` / `bltn` / `skls` / `pskl` / `ucmd` / `pcmd` / `bndl`)。「Session detail」一節以畫面上的 `n/c` 為標籤:「not compared: a skill the diff cannot judge (loaded with no checkable source, or expected but possibly not loaded by this session kind or version); not counted as pending; select the row to see why」。Session 圖例為 `+appear -disappear ?no source n/c=not compared bndl=bundled unk=unknown ·=n/a`(57 欄內為 `+appear -vanish ?no src n/c=not compared unk=unkn ·=n/a`)。
- **Session 的說明列**:有 not compared 的名稱時,在 MCP 與版本之前先寫一句摘要(80 欄內可見),例如 `10 account-synced plugin skills not loaded (session kind or version 2.1.317 may not load them); select a row for details.`;已載入但無法判斷者寫 `N loaded skills not compared (no checkable source)`。
- **專案的說明列(2026-12-09)**:左欄選中專案時,說明列最多三行,不截斷:第一行為路徑、`home` / `project` / `folder gone` 與此目錄的 session 數,以 `  ·  ` 分隔;第二行只寫一個重點,需要處理時以 `! ` 開頭、用警告色(設定檔讀不到、`enabledPlugins` 中有未安裝的 plugin、此目錄有需要重開的 session),否則寫此目錄與 user 設定的差異(`pyright-lsp on here, frontend-design off here`;`~` 為 `local settings: context7 off here`)或 `plugins here follow user settings`;第三行(暗色)放其餘待處理事項、差異與可更新的 plugin 數,放不下的從最不重要的去掉,名稱改為數量。原本的長句(`~` 的設定檔說明、`enter opens the list` 等提示)移到 `e`:左欄專案按 `e` 顯示完整說明(設定層、差異、未安裝、可更新版本、各 session 的事項)。差異改由該專案自己的資料取得,不再讀左欄下方的列(原本會把下一個專案的差異算進來)。
- **`cck explain` 的斜線**:名稱開頭的一個 `/`(以斜線指令的形式輸入,如 `/ship`、`/simplify`)在查詢與別名解析前去掉,輸出保留輸入的寫法(`/ship: alias of ship-local. …`、`/simplify: looked up as simplify. …`;查不到時寫 `'/ship'`)。

快捷鍵(第四輪):`↑↓` / `k j` 移動,`PgDn` / `PgUp` 一次一頁(說明、解釋、tmux 浮動視窗另有空白鍵 / `b`),`Home` / `End` 與 `g` / `G` 到第一或最後一列,`tab` 切換窗格,`enter` / `→` 進入選中的列(沒有下一層時顯示說明),`←` / Backspace 回上一層(最上層回左欄),`z` 在 Unused plugins 全部展開或收合,`/` 搜尋(`esc` 結束,`enter` 跳到結果),`e` 解釋選中項目,`o` / `O`、`m`、`p`、`x` 見上,`s` 依下一欄排序、`S` 反向(每個表格),`t` 顯示選中 session 的 tmux 位置,`r` 重新讀取(畫面寫 `reload`),`h` / `?` 說明,`q` 離開。滑鼠:點一列選中,再點一次(或點 `▸`)進入,點 `‹` 列回上一層,點欄名依該欄排序(再點一次反向)。

啟動與重新讀取時不等資料:先畫出框架與佔位文字(第 1 行標題、右側 `loading…`、左欄 `loading…`),標題列以轉動的指示符列出尚在載入的項目,資料到了就重畫;載入期間按鍵照常有效,`q` 立即離開(見「啟動速度的修訂」)。

### 非互動子指令

`cck tokens --session NAME --turns | --results [--top N] [--json]`(session 的每輪 context 與最大的工具結果,同 Conversation 分組)、`cck overview [--dir DIR] [--json]`、`cck sessions [--json]`、`cck explain NAME [--dir DIR] [--json]`、`cck search QUERY... [--dir DIR] [--json]`(多個詞不必加引號,以空白合併為一個查詢);不帶子指令時啟動互動介面(`cck [--dir DIR]`)。`--dir` 也可放在子指令之前(`cck --dir X overview`);兩處都給時以子指令後者為準;都沒給時為目前目錄。輸出與互動介面使用同一套計算。

### 成功標準(第一版完成的定義)

1. 在這台機器上,`cck sessions --json` 列出 `claude agents --json` 中的所有 session(包含背景 session)。
2. 對任一有對話紀錄的 session,列出實際載入與設定應載入的 skill 差異,每項附來源層;單一 180 MB 的對話紀錄在 5 秒內處理完,記憶體不超過 200 MB。(第六版:這台機器兩個 session 的 `?` 各 17 個,全部歸類為 `bndl`;搜尋 428 MB 執行檔約 1.5–5 秒,有快取後不再搜尋。)
3. 三個專案的 plugin 狀態與從三層設定檔手算的結果一致;`~` 正確顯示為只有 `[G]` / `[ ]` / `[=]` / `[-]` / `[!]`(沒有 `[P]`、`[x]`)。
4. `cck explain` 對任一 plugin 或 skill 說出由哪一層決定。(第六版:plugin 另說明最新版本、依據與索引新舊;編進 Claude Code 的 skill 說明「bundled with Claude Code <版本>」。)
5. 任何資料來源缺失或格式不符(檔案不存在、JSON 壞掉、指令逾時)時不當掉,對應欄位顯示 `unknown`。
6. 執行前後,`~/.claude/`、`~/.claude.json` 與各專案 `.claude/` 的內容與修改時間不變(以自動測試驗證)。
7. 測試以假的 HOME 目錄與假的 `claude` 指令執行,不依賴這台機器的實際狀態。(第六版:假 HOME 另含假的 Claude Code 執行檔、快照式與 git 式 marketplace 副本、`installed_plugins.json`。)
8. (第六版)清空 `~/.cache/cck` 後首次執行 `cck overview --dir ~ --json` 由約 24.5 秒降到約 5.3 秒;有快取時約 0.8 秒。(第八版:第六輪加入 UTF-16LE 比對字串後實測首次執行約 20.7 秒,其中兩個版本的執行檔比對各約 8 秒;改為錨點比對並與 `claude plugin list` 同時執行後,這台機器(4 核、另有 Claude Code session 在跑)實測首次執行約 6.7 秒,其中執行檔比對約 1.5–2.3 秒/版本,其餘主要是 `claude plugin list` 與 `plugin details`;有快取時約 0.7 秒。)(啟動速度修訂:這台機器有快取時,互動介面由「約 2.1 秒的整頁 `loading...` 後才出現畫面」改為約 0.06 秒畫出框架、約 0.12 秒列出 session、約 0.7 秒全部資料就緒,其中約 0.57 秒是 `claude plugin list` 本身;`cck sessions` 由約 1.5 秒降到約 0.67 秒(`plugin list` 由每個 session 目錄各一次改為一次,並與 `agents` 及對話紀錄讀取同時進行)。清空 `~/.cache/cck` 後,互動介面仍約 0.06 秒畫出框架、約 0.1 秒列出 session,全部(含 29 個 `plugin details` 與兩個版本的執行檔比對)約 5 秒就緒(原本約 12 秒後才出現第一個畫面);`cck sessions` 約 6.8 → 6.0 秒,`cck overview --dir ~` 約 6.4 → 5.2 秒。)

## 第二版(寫入,需先完成對應實測)

| 功能 | 依賴的實測 |
|---|---|
| 開關 plugin(四種狀態,對 user 或單一專案;寫入 local 或 project 層由使用者在確認畫面選擇,預設 local) | 實測 1 |
| 開關個別 skill(只對非 plugin 的 skill 有效;plugin 內的 skill 只能整個 plugin 開關) | 實測 4(已完成) |
| 套用到執行中的 session(重新載入) | 實測 3 |
| 開新 session,含「只對這一次套用」(`--settings` 對非 plugin 的 skill 有效) | 實測 5(已完成) |

寫入類功能的共同規則:

- **先暫存、後確認**:勾選只先在畫面標 `*`,按儲存鍵時一次顯示完整差異,確認一次後才寫入。
- **寫入 `skillOverrides`**(唯一由 `cck` 直接寫設定檔的地方):寫入前重讀檔案並比對雜湊,不一致就中止並重新顯示差異;只改這一個鍵;以暫存檔加 rename 原子寫入;寫完重新解析驗證。備份放在 `~/.cache/cck/backups/`,帶時間戳,保留最近 20 份,提供 `cck restore`。
- **送給其他 session**:只對狀態為 `idle` 且 `waitingFor` 為空者送;送出前一刻重讀狀態與 `updatedAt`,有變就放棄;優先使用 session 的通訊通道(`messagingSocketPath`),改用 tmux 送鍵時,先確認窗格中的行程 PID 與 `procStart` 相符。判斷不了一律不送,改為顯示請使用者在該 session 執行的指令。
- **「只對這一次套用」的 session** 標示 `override`,不算入待生效差異,也不在批次套用之列。
- **批次**:逐項記錄成功、失敗、跳過,結束時列出結果;多專案開關可依紀錄回滾。

## 之後再做

- 更新 plugin(`claude plugin update` 已可用;第一版只顯示是否最新)
- 兩種批次(多個 session 重新載入、多個專案同一開關)
- 跳到 tmux 窗格
- 組合(一次加選一組 plugin 的捷徑)
- 首次執行時依用量建議基本組
- 重開 session(重新載入不夠用時的備案)
- 其他電腦上的 Claude Code

### 其他同樣難管理的東西(之後擴充的候選,皆先做唯讀總覽)

1. **MCP 與連接器的登入狀態**:這台有 7 個待授權,全來自使用次數為 0 的 `design` 與 `context7`;另有 5 個 claude.ai 帳號連接器。
2. **Hook**:global、專案、各 plugin 都能掛,沒有一處能看到有哪些在跑。`security-guidance` 已觸發約 4800 次。
3. **CLAUDE.md 與記憶檔**:每層目錄都能有,會佔用每個 session 的上下文(這台有 55 KB 與 29 KB 的檔案)。
4. **各 session 的 Claude Code 版本不一致**:長時間開著的 session 會停在舊版。
5. **對話紀錄與磁碟用量**:目前約 300 MB,只增不減;Claude Code 有 `claude purge` 可清。
6. **排程與背景工作**:定時任務、背景 session、常駐程序是否還在跑。
7. **權限規則與自動模式設定**:散在多層設定。
8. **子代理與自訂指令**:來源分層與 skill 相同。

## 不可以發生的事

| 規則 | 驗證方式 |
|---|---|
| 第一版寫入 `~/.cache/cck/` 以外的任何位置 | 測試:執行前後比對假 HOME 下所有檔案的雜湊與修改時間 |
| 第一版執行唯讀清單以外的 `claude` 子指令 | 測試:假的 `claude` 指令記錄收到的參數,只允許清單內的組合 |
| 把不確定的事顯示成確定 | 測試:每個資料來源缺失或損毀時,對應欄位為 `unknown` |
| 介面出現中文 | 測試:掃描原始碼中的字串常數不含 CJK 字元 |
| (第二版)未經確認就改動設定或動到其他 session | 第二版另訂 |
| (第二版)打斷忙碌中、正在輸入、或停在確認對話框的 session | 第二版另訂 |
| (第二版)覆蓋 Claude Code 同時寫入的設定、送鍵到錯誤目標、失敗後留下半套狀態 | 第二版另訂 |

## 動手前要先實測的事

結果不如預期且會改變使用者看到的行為時,先回報再繼續。建議順序:7、2(已答)→ 第一版 → 1、4 → 開關 → 3 → 套用 → 5 → 開新 session。

1. **Global 關閉、專案開啟時,該 plugin 是否只在該專案載入;能否從別的目錄對某個專案下開關指令。** 已知:`claude plugin list` 的結果隨 cwd 變,以子行程設定 cwd 即可查任一專案;`enable` 是否也能這樣用仍待實測。**部分已答(唯讀部分)**:反方向已實測,project 層 `enabledPlugins {"frontend-design@claude-plugins-official": false}` 讓 global 開啟的 plugin 只在該專案消失(`skillCount` 77 → 76,只少 `frontend-design:frontend-design`;紀錄 `~/.claude/projects/-tmp-claude-1000-s-088334076445-scratchpad-cck-exp-g/f7fce63c-….jsonl`)。「global 關、專案開」與從別的目錄下 `enable` 仍待實測。
2. **專案是 `~` 時** — 已以唯讀方式回答:project 層就是 user 層(在 `~` 執行 `plugin list`,18 個全為 `projectEnabled: true`;在 hpc-arena-server 全為 `false`)。處理方式見核心想法。
3. **重新載入**:涵蓋範圍(hook、MCP、語言伺服器、個別 skill 開關);`messagingSocketPath` 能否送 `/reload-plugins`;「正在輸入」無對應欄位,如何避免打斷;不在 tmux 裡的 session 怎麼辦。
   - **`/reload-plugins` 與 skill 清單(第二輪 Task 1,2026-12-08,Claude Code 2.1.339,已實測)**:在私有 tmux server(`tmux -L`)中,以暫存 HOME 複本(`~/.claude/plugins`、`skills`、`settings.json` 去掉 `hooks`、`~/.claude.json` 只留暫存工作目錄的專案項目、`.credentials.json` 去掉 refresh token 以免輪替真實 HOME 的憑證;以 `env -i` 啟動,模型 haiku)開一個互動 session。步驟:(1) 問「`frontend-design:frontend-design` 是否在可用 skill 清單中」→ `Yes`;(2) 在暫存 HOME 執行 `claude plugin disable frontend-design@claude-plugins-official --scope user`(真實 HOME 的設定未變,事後確認仍為 `true`);(3) 在 session 中執行 `/reload-plugins`,畫面回報 `Reloaded: 15 plugins · 27 skills · 10 agents · 11 hooks · 1 plugin MCP server · 6 plugin LSP servers`;(4) 再問同一題 → 仍為 `Yes`。對話紀錄:(a) 模型**仍看得到**該 skill;(b) reload 之後的下一回合**沒有**新的 `skill_listing`(全檔只有開頭一筆 `isInitial: true`、66 個名稱),這次也沒有 `deferred_tools_delta` 或 `agent_listing_delta`(該 plugin 不帶 agent 或 MCP)。reload 的紀錄格式:先一筆 `isMeta: true` 的 user 記錄(`<local-command-caveat>…`),接著一筆 user 記錄,其 `message.content` 是**字串**,開頭為 `<command-name>/reload-plugins</command-name>`,再一筆 `type: system`、`subtype: local_command`、`commandRun: {"command": "reload-plugins"}` 的記錄(內容為上述畫面輸出)。使用者自己打的提示,其 `content` 是內容區塊的清單。**結論(保守分支)**:`/reload-plugins` 不會讓已關掉的 plugin 的 skill 從模型的清單消失,所以 `cck` 保留差異,不清空;只在 reload 發生在最後一筆完整 `skill_listing` 之後、且仍有 `+` / `-` 差異時,左欄加一列 `reloaded 18:35, skills need restart`(左欄寬 32 時為 `reloaded 18:35, need restart`,24 欄時為 `reloaded 18:35`),說明列與 `cck sessions` 寫 `reloaded 18:35, skills need restart: /reload-plugins applied the plugin change but does not re-list skills; the model still sees the old skill list.`,JSON 的 session 詳情與 session 多一個 `reloaded_at`(ISO 時間或 `null`)。判斷只比對指令名稱(`sources.last_plugin_reload`)。實測結束後已關閉 tmux server 並刪除暫存 HOME。
   - **子代理(agent)清單(第二輪 Task 8,2026-12-08,Claude Code 2.1.339,已實測)**:以暫存 HOME 複本(`~/.claude/plugins` 複製後把 `installed_plugins.json`、`known_marketplaces.json` 中的路徑改指暫存 HOME,`settings.json` 去掉 `hooks`,`~/.claude.json` 去掉 `mcpServers` 且只留暫存工作目錄的專案項目,`.credentials.json` 去掉 refresh token;以 `env -i` 執行)在暫存工作目錄跑 3 次 `claude -p "Reply with the single word OK." --model haiku --max-turns 1`,讀對話紀錄的 `agent_listing_delta`。每次都只有一筆 `isInitial: true` 的紀錄,鍵為 `addedTypes`、`addedLines`、`builtInTypes`、`builtInPluginTypes`(皆為空)、`removedTypes`(空)、`showConcurrencyNote`。(1) 基準(在暫存 HOME 打開 code-simplifier):`addedTypes` 有 `code-simplifier:code-simplifier`、`feature-dev:code-architect` 等 3 個、內建 6 個;`-p` 的內建型別為 `claude`、`Explore`、`general-purpose`、`Plan`、`statusline-setup`、`web-fetch`,與互動 session 的內建清單不同(互動 session 有 `claude-code-guide`、沒有 `web-fetch`),所以內建型別只能取自紀錄本身,不能自行推算。(2) 在暫存 HOME 的 `settings.json` 關掉 code-simplifier,另放 `~/.claude/agents/xfile.md`(`name: x-user-agent`)、沒有 frontmatter 的 `~/.claude/agents/nofm.md`、`<dir>/.claude/agents/yfile.md`(`name: y-proj-agent`):`code-simplifier:code-simplifier` **消失**(agent 受 `enabledPlugins` 控制);出現 `x-user-agent`、`y-proj-agent`(**不帶前綴,用 frontmatter 的 `name`,不是檔名**);`nofm.md` 沒有出現(沒有 frontmatter 的檔案不算 agent)。(3) 再放 `<dir>/.claude/agents/xdup.md`(`name: x-user-agent`,說明不同),並把暫存複本中 feature-dev 的 `code-reviewer.md` 的 `name` 改為 `cr-renamed`:清單只有一個 `x-user-agent`,說明是專案那份(**同名時專案層勝過使用者層**);plugin agent 變成 `feature-dev:cr-renamed`(plugin agent 也用 frontmatter 的 `name`)。另外,本 session 先前已實測 `/reload-plugins` 會送出 `isInitial: false` 的 delta,`removedTypes` 含被關掉的 plugin 的 agent,也就是 agent 清單會隨 reload 更新(與 skill 清單不同)。未實測:plugin.json 自訂 `agents` 路徑、`agents/` 下的子目錄、類似 `skillOverrides` 的 agent 個別開關。**結果用於 cck**:`sources.loaded_agents` 以最後一筆 `isInitial` 為起點加減後續 delta;預期清單 = 生效中 plugin 的 `<plugin>:<name>` + `~/.claude/agents` + `<dir>/.claude/agents`(frontmatter `name`);內建型別直接採用紀錄中的 `builtInTypes` / `builtInPluginTypes`,不做比對。差異併入 session 的 pending(`SkillDiff.item = "agent"`)。實測結束後已刪除暫存 HOME,真實 HOME 的設定與 plugin 快取未變(事後確認 code-simplifier 仍為 `false`、`code-reviewer.md` 的 `name` 未變、`~/.claude/agents` 不存在)。
4. **個別 skill 開關** — **已實測**(2.1.337,每案在獨立暫存目錄執行 `claude -p "reply ok" --model claude-haiku-5-5 --max-turns 1`,讀 `skill_listing` 的 `names` 與 `content`;基準 77 個 skill)。紀錄在 `~/.claude/projects/-tmp-claude-1000-s-088334076445-scratchpad-cck-exp-<案>/`:
   - a、b、c、d、e:對 `superpowers:brainstorming` 在 project、local(完整名稱與不帶前綴)、`--settings` 設 `off`,或對 plugin skill 設 `name-only`、`user-invocable-only`:**全部無效**,仍為 77 個且附說明(如 a 案 `d549699f-….jsonl`)。執行檔中 plugin 內的 skill 只在 plugin 屬官方 repository 且功能開關開啟或標 `followsSyncedSkillState` 時才查 `skillOverrides`(解讀屬推測),這台機器不符合。
   - f:local 層 `{"vercel-react-best-practices":"off"}`(使用者 skill)**有效**,76 個(`ec209d82-….jsonl`)。
   - i:project `{vercel:"off","update-config":"user-invocable-only",simplify:"name-only"}` 加 local `{vercel:"on"}`:vercel 仍在(local `on` 勝過 project `off`);`update-config` 消失;`simplify` 只剩名稱(`d4cd09e5-….jsonl`)。
   - 值的效果:`off`、`user-invocable-only` 都從清單消失(無法區分);`name-only` 留在 `names`,`content` 只有 `- <name>`。
   - 規則:非 plugin 的 skill 依合併後設定,鍵為不帶前綴的名稱,user < project < local < flag < policy;plugin 內的 skill 在各層都無效。未實測:user 層、帳號同步 skill、內建 plugin 的 skill、專案 skill 與自訂指令、`disableBundledSkills`(第九輪起 `cck` 依執行檔文字推測其效果並讀取,見「設定應載入」)。
5. **開新 session 時以啟動參數臨時覆蓋** — **已實測**:h 案 `--settings '{"skillOverrides":{"vercel-react-best-practices":"name-only","loop":"off"}}'` 有效(76 個,`loop` 消失,vercel 只剩名稱;`9c1bf6cb-….jsonl`);e 案以同法關 plugin 內的 skill 無效(`0158f5cc-….jsonl`)。只對該次 session 有效;`cck` 看不到 flag 層。
6. **「最新版本」從哪裡取得、多新** — **已答(唯讀)**:`plugin list --available` 共 4365 筆,不含已安裝的 plugin,也沒有版本欄位,不用。改用本機 marketplace 副本(見資料來源):
   - 來源為 marketplace 內的目錄(字串):最新版本取 `plugin.json` 的 `version`,沒有時取 marketplace 項目的 `version`;兩者不同時取 `plugin.json` 並標中等信心;都沒有時版本即 marketplace commit 前 12 碼,以 `gitCommitSha` 與 marketplace commit 比對。marketplace 移動但版本相同(如 commit-commands:`a7ba5b9` 對 `99f40fd`,都是 1.0.1)算最新。
   - 來源為物件且有 `sha`:與 `gitCommitSha` 相同即最新;不同時取項目 `version`,沒有就只說「有更新,版本不明」。沒有 `sha`(只有 `ref`、npm、pip):有項目 `version` 才比對,否則 `unknown`(需連網)。
   - 版本號以數字 tuple 比較,無法解析時只說「不同」,不說「較新」。
   - 新舊:`known_marketplaces.json` 的 `lastUpdated`(缺時用 `.git/logs/HEAD` 最後一行的時間),超過 7 天標 `stale`。
   - 這台機器 18 個全部為最新;knowledge-work-plugins 的索引已 44–45 天未更新(stale)。帳號同步、內建 plugin 的最新版本顯示 `·`。
7. **對話紀錄是否足以算出 session 目前載入的 skill** — 大致可行:`skill_listing` 含 `isInitial`、`skillCount`、`names`,首筆為完整清單;續接對話時可能重複,取最後一筆 `isInitial` 之後的記錄累加。

## 已在這台機器查證的事實

Claude Code 2.1.337。這些不是公開穩定的介面,讀不到時要顯示 `unknown` 而不是出錯。未執行過任何 `claude plugin` 開關或重新載入;`skillOverrides` 與 project 層 `enabledPlugins` 的行為已在暫存目錄以設定檔實測(實測 1、4、5),其餘只來自說明文字與執行檔內容。

- 3 個專案,都沒有專案層設定(hpc-arena-server 的 `.claude/` 是空目錄);18 個 marketplace plugin 全部在 user 層啟用,其中 10 個使用次數為 0。
- `claude plugin list --json` 列出已安裝 plugin 的 `id`、`version`、`scope`、`enabled`、`installPath`、`projectEnabled`。內建的 7 個回報為 `scope: user`、`version: unknown`,以 `@builtin` 後綴辨識;帳號同步的 4 個為 `scope: synced`。
- `pluginUsage` 有 34 筆,含 `plugin list` 看不到的隱藏內建 plugin(如 `cc-plugin-tips`)。`skillUsage` 只有 7 筆;使用次數為 0 者的「最後使用時間」其實是安裝時間。
- `claude plugin enable|disable --scope user|project|local` 可開關 plugin;沒有指定目錄的參數。
- `claude plugin details <name>` 提供 plugin 的內容清單與 token 估計。
- 設定中有 `skillOverrides`,值為 `on` / `name-only` / `user-invocable-only` / `off`。沒有對應的命令列指令,只有 session 內的 `/skills` 對話框。實測:對 plugin 內的 skill 無效;對使用者 skill 與編進 Claude Code 的 skill 有效(見實測 4、5)。
- `skill_listing` 的 `names` 是結構化名稱清單,`content` 每列為 `- 名稱: 說明`(`name-only` 只有 `- 名稱`;有別名時為 `- 名稱 (別名): 說明`,如 `- ship-local (ship): …`);沒有標示來源。編進 Claude Code 的 skill 一律不帶 `:`,plugin 的 skill 一律為 `plugin:skill`。每筆紀錄帶 `"version"`。
- Claude Code 是單一 ELF 執行檔(Bun 編譯,約 428 MB),位於 `~/.local/share/claude/versions/<版本>`(這台有 2.1.318、2.1.330、2.1.337 並存),`~/.local/bin/claude` 指向 2.1.337。內建 skill 的名稱與說明以字串存在其中,沒有可直接讀的清單;各版本不同(如 `claude-approvals` 只在 2.1.337,`ship-local`、`steward` 自 2.1.330 起)。兩個 session 的 17 + 17 個無來源名稱全部在執行檔中找到(`workflow-authoring`、`ship-local`、`artifact-design` 只比對到名稱);使用者 skill `vercel-react-best-practices` 找不到(對照組)。
- `~/.claude/plugins/installed_plugins.json` 記錄每個 plugin 的 `version`、`gitCommitSha`;版本為 commit 雜湊的 plugin(context7、playwright)其版本是 `gitCommitSha` 前 12 碼。claude-plugins-official 為快照副本(`.gcs-sha`),knowledge-work-plugins 為 git 副本(只有 `packed-refs` 或 `refs/heads/main`,沒有 `FETCH_HEAD`)。
- 清空快取後首次執行 `cck overview --dir ~`(29 次 `claude plugin details`)逐一呼叫約 24.5 秒,並行後約 5.3 秒。
- 有 `/reload-plugins` 與 `/reload-skills`;`claude plugin update` 的說明寫明更新後需重開。
- `claude agents --json` 列出互動與背景 session;狀態值有 `idle`、`busy`、`waiting`、`blocked`,另有 `waitingFor`。目前有一個互動 session(`~`)與一個背景 session(hpc-arena-server,`blocked`,無對應行程)。
- `~/.claude/sessions/<pid>.json` 只涵蓋互動 session,記錄目錄、名稱、狀態、版本、tmux 窗格、`procStart`、`updatedAt`、`messagingSocketPath`。
- 使用者 skill:`~/.claude/skills/vercel-react-best-practices`(symlink),在 `skill_listing` 中以不帶前綴的名稱出現,plugin 指令管不到。約 20 個帳號同步的 skill 在 `~/.claude/skills/synced/` 下,不在 `enabledPlugins` 裡。
- MCP 來自 plugin、claude.ai 帳號連接器,以及內建 plugin(`easel`、`claude-artifacts`)。沒有獨立設定的 MCP server。
- 對話紀錄共約 300 MB,最大單檔 180,526,651 bytes。
- 啟動參數有 `--settings`、`--plugin-dir`、`--setting-sources`、`--strict-mcp-config`。
- **`/context` 與信任(2026-12-09,Claude Code 2.1.340,第三輪 Task 1)**:真實 HOME 中 `~` 為 `hasTrustDialogAccepted: false`、`~/cck` 沒有紀錄,但兩者都沒有專案層設定(`~/.claude/settings.json` 是 user 設定),所以仍自動量測;hpc-arena-server、hpc-arena-runner 本身受信任。`~/cck` 加上 `--settings '{"disableAllHooks": true}'` 後實測:總數 18,849 → 17,361 token,其中 `Messages` 由 1,498 降到 10(SessionStart hook 注入的內容不再計入);執行後 `~/.claude/projects/-home-ubuntu-cck/memory` 照舊(原本就存在)。以空的暫存 HOME 實測(`claude mcp list`):上層資料夾的 `.mcp.json` 會被讀到(子資料夾中列出 `Pending approval`);上層資料夾 `.claude/settings.json` 的 `enabledMcpjsonServers` 在子資料夾**不生效**(仍為 `Pending approval`),在該資料夾本身(已標為受信任)則生效、server 被啟動。所以 `.mcp.json` 看所有上層,設定檔只看資料夾本身。
- **Token usage 的量測(2026-12-09,Claude Code 2.1.340,第三輪 Task 2)**:真實 HOME 的 /context 快取中 MCP 的分法全部量不到(`~`:MCP tools 1,562 已載入、136,067 deferred,152 個 tool,子集合和不唯一),所以專案模式為 `split unknown`。session 0cbf0cb1(`~`)的對話紀錄:deferred_tools_delta 的 surfacedNames 有 4 個(claude.ai Claude Docs 3 個 + Notion notion-get-context),token 合計 150+216+322+874 = 1,562,正好等於 /context 的 `MCP tools`;prompt_snapshot 另有 7 個 claude-artifacts tool(不在 /context 中,以定義長度估約 9k)。字元/token 比:MCP tool 定義 JSON 2.8–3.6(4 個),skill listing 行 2.87(57 個 skill),取 3.0。prompt_snapshot 第一筆的 tools 為空,要取最後一筆有 tools 者。/context 把帳號同步的 skill 寫成 `agent-handoff:agent-handoff` 或不帶前綴的 `docs`,skill listing 則寫 `anthropic-skills:agent-handoff`,比對時以最後一段名稱對應(`resolve._same_skill`);對應後該 session 只剩 `ship-local`、`steward` 兩個 /context 沒列的 skill,以 listing 行長度估算(`~`)。hpc-arena-server 的 /context:CLAUDE.md 23.8k 排第一。
- **排序的冒煙測試(2026-12-09,私有 tmux,真實 HOME 只讀)**:80 欄終端機時右側 53 欄,逐層畫面不顯示 note 欄,所以 `s` 只在 name → state → tokens 之間循環;120 欄時含 note。`S`、點欄名(tmux 送 X10 滑鼠序列)都正確反向,選取的列不變(CLAUDE.md、Largest tool results 的 turn 4440 那列)。4,448 turns 的 session 中 Context over time 反向(newest first)後選取的壓縮列移到最後並仍選中。使用者原本的 `disk_sort: "name"` 讀成 `item ▲`。測試後已還原 `~/.cache/cck/tui.json`。
- **MCP server 的停用位置(2026-12-09,Claude Code 2.1.340,第三輪 Task 3)**:在暫存 HOME 複本的私有 tmux 中用 `/mcp` 停用各種 server 實測:`.mcp.json` 的 server、user scope 的 server、claude.ai 連接器(如 `claude.ai Google Drive`)、內建外掛的 server(`easel`,不帶前綴)、動態加入的 `claude-artifacts`,一律寫入 `~/.claude.json` 的 `projects["<絕對路徑 cwd>"].disabledMcpServers`(顯示名稱的陣列,依點選順序),設定檔不變。重新啟用只移除該名稱,鍵保留;`/exit` 後仍有效。`claude mcp` 沒有 enable/disable 子指令(只有 add、add-from-claude-desktop、add-json、get、list、login、logout、remove、reset-project-choices、serve);`claude mcp list/get` 顯示 `Disabled for this project (re-enable via /mcp)`。沒有 session 執行時直接改檔有效:`claude mcp list` 與 `-p /context` 都照辦,改回 `[]` 即恢復。只看完全相同的資料夾鍵,子資料夾**不繼承**。核准 `.mcp.json` 的 server 寫的是 `<專案>/.claude/settings.local.json` 的 `enabledMcpjsonServers`;信任對話框寫 `hasTrustDialogAccepted: true`。連接器設定頁網址取自執行檔文字:`https://claude.ai/customize/connectors`(「To manage them, open the Connectors page on claude.ai」),未用瀏覽器開過。連接器選單另有「Clear authentication」,cck 一律不碰。另於 2026-12-09 以 `claude mcp list` 補測 marketplace 外掛的 server:`disabledMcpServers: ["playwright"]` **無效**(仍 `Connected`),`["plugin:playwright:playwright"]` 才顯示 `Disabled for this project`,所以外掛 server 的名稱是 `plugin:<外掛>:<server>`;只含 `{"disabledMcpServers": [...]}` 的新專案項目也有效。cck 的寫入路徑在暫存 HOME 複本中端對端實測:連接器與 playwright 停用後 `claude mcp list` 顯示 `Disabled for this project`,再按 `o`、`y` 恢復後不再顯示停用;備份與原檔位元組相同、權限不變。未實測:執行中的 session 是否看得到外部改動(推測要重開或 `/mcp` Reconnect)。
- **符號連結的資料夾用哪個鍵(2026-12-09,Claude Code 2.1.340,第三輪審查項目 3、6)**:在沒有登入資訊的暫存 HOME 中,建立 `w/real` 與指向它的符號連結 `w/link`,從 `w/link` 裡(`$PWD` 是連結路徑)執行:`claude mcp list` 只列出 `projects["…/w/real"].mcpServers` 的 local server,不列 `projects["…/w/link"]` 的;`disabledMcpServers` 只有放在真實路徑鍵下才顯示 `Disabled for this project`;`claude mcp add -s local` 從連結內執行也寫到真實路徑鍵(`[project: …/w/real]`)。信任:私有 tmux 中從另一個連結 `w2/via → w/real` 啟動互動式 `claude`(不需登入就先出現信任對話框),只有 `w2` 受信任時仍跳出「Accessing workspace: …/w/real」的信任詢問;改成 `w`(真實路徑的上層)受信任則不再詢問、直接進入 `.mcp.json` server 的核准。所以 cck 讀寫 `projects` 一律用真實路徑鍵(`mcpswitch.project_key`、`sources.disabled_mcp_servers`、local server 與 `alwaysLoad`),信任只沿真實路徑往上找(`sources.context_trust`)。`claude mcp list` 列 local server 不需要登入。

- **remote-control session 的量測（2026-12-09，Claude Code 2.1.340，第三輪 Task 5）**:實作時這台機器沒有執行中的 remote-control session(`~/.claude/bridge-spawn` 不存在),所以以暫存 HOME 與一個帶 `--mcp-config <暫存 HOME>/.claude/bridge-spawn/<id>/mcp.json --append-system-prompt-file … --allowedTools=…` 參數的假行程(`python3 -c "time.sleep(…)" …`)端對端實測,mcp.json 指向本機 stub(`tools/mcp-measure/stub.py`),沒有連到任何遠端。發現:(1) `--mcp-config <configs...>` 會吃掉後面所有非選項參數,`--mcp-config <檔> /context` 會把 `/context` 當成第二個設定檔而失敗(`MCP config file not found: /context`,exit 1),所以 `--mcp-config` 後面要接別的選項;(2) **名稱為 `claude-code-remote` 的 server 在 `-p` 執行時被默默略過**:同一個 stdio stub 叫 `stub` 時 init 記錄列出 `connected`、`/context` 有 10 個 tool(總數 17,771);叫 `claude-code-remote` 時 server 清單為空、0 個 tool(總數 12,572);http 型別、網址 `http://127.0.0.1:9/mcp` 也一樣(換名為 `other-remote` 則列為 `failed`)。所以「用 `-p /context --mcp-config <它的 mcp.json>` 量出 claude-code-remote 每個工具」在 remote-control 啟動的 session 之外做不到(真實 bridge 設定是否同樣被略過,待有執行中的 session 時實測);cck 改以該 session 對話紀錄的 prompt_snapshot 定義長度估算(`~`),沒有紀錄時寫明原因。(3) 附加 prompt 以「有 / 沒有 `--append-system-prompt-file`」各 3 次的總數中位數相減:8,100 字元的測試 prompt = 2,700 token(15,272 − 12,572),3 次完全相同。(4) `tools/mcp-measure/compare3.sh run.sh <always.json> s_deny3.json` 用本機 stub 跑 3 次:MCP 數字 3 次相同,但第一次的 `System tools` 是 11k、之後兩次是 2.4k,所以比較時要取多次結果(cck 取中位數)。另外確認 `claude remote-control --settings <file>` 的說明:「Read once, at start…Keep it where sessions can't write. With it, sessions started from a project don't get auto-compact, or auto mode ahead of this computer's own settings」。cck 的寫入路徑(`p` → `y` 建立新的 `.claude/settings.local.json`、`cck profile apply` 合併既有檔並備份到 `~/.cache/cck/backup/settings.local.json.<資料夾雜湊>.<時間>`)只在暫存 HOME 與暫存專案資料夾測試;真實 HOME 只做唯讀冒煙測試,`~/.config/cck`、`~/.cache/cck/remote` 都沒有產生。
- **hook 注入與 session 目前 context 大小(2026-12-09,Claude Code 2.1.339–2.1.340,第四輪 Step 1)**:以唯讀方式掃真實 HOME 最近 17 份對話紀錄,只讀 attachment 類型、鍵名、名稱與長度(含 `"session_context"` 的行一律在解析前略過,不讀內文)。發現:(1) 回傳 `hookSpecificOutput.additionalContext` 的 hook 記為 `hook_additional_context` attachment:`{hookName: "SessionStart", hookEvent, hookKinds, content: [字串], toolUseID}`,`hookKinds` 是 `["OfficialPluginHookText superpowers@claude-plugins-official"]` 或 `null`(較舊的紀錄);superpowers 每次 3,405 字元。同一個 hook 的 `hook_success` 紀錄 `content` 為空(stdout 3,604 字元是 JSON 外殼)。(2) 直接印純文字的 SessionStart hook(learning-kit 的 `bash session-start.sh`,hookKinds `PluginHookText plugin_01…@claude_ai`,外掛 id 不透明)沒有 `hook_additional_context`,內容在 `hook_success` 的 `content`(365 字元)。(3) Stop、PostToolUse hook 有 stdout 但 `content` 為空;PostToolUse 也可能有 `hook_additional_context`(見到 1 筆,325 字元)。所以「注入 context」= `hook_additional_context` 的 content + `hook_success` 非空的 content,兩者不重複。(4) 壓縮(`system` 紀錄 `subtype: "compact_boundary"`,`compactMetadata.preTokens/postTokens`)之後 SessionStart hook 以 `SessionStart:compact` 再跑一次、再注入一次;壓縮後的 `hook_success` 有時 `command` 是佔位字 `command hook 3`,cck 以同一個 hookKinds id 在其他紀錄中比對到的指令來命名。(5) session 目前大小 = 最後一筆主線(`isSidechain` 非 true)assistant 紀錄的 `usage.input_tokens + cache_read_input_tokens + cache_creation_input_tokens`;例:本工作 session 135,866、上限 400k(上限取自資料夾的 `/context`)。cck 只存長度與名稱;`transcript_version` 也改為在解析前略過 `session_context` 行。
- **第四輪 Step 2 畫面的冒煙測試(2026-12-09,Claude Code 2.1.340)**:真實 HOME、私有 `tmux -L cck-r4s2`,從 `~` 啟動,只按方向鍵、enter、`?`、Esc、q,80 與 120 欄各截圖(專案頁、MCP servers 一層、claude.ai Slack 的 tool 一層、session 頁、說明頁)。`~` 的專案頁:`17.5k of 400k at start`(4%),MCP servers 137.6k 最大(claude.ai Notion 82.9k、Slack 34.5k、Google Drive 10.7k、playwright 7.4k、Claude Docs 2.2k;claude-artifacts、claude.ai Miro、easel 沒有數字,note 寫 `seen in session; not in /context` 或 `claude.ai connector`),System 22.9k(另有 33k 保留給壓縮),Skills 9.1k(75 個開啟),Agents 241、CLAUDE.md 171。session `plugin-toggle-scope-display`(`~`):`202.4k of 400k now`(51%),2 個需要注意。兩種寬度的前 4 行與各列都沒有 `unk`,80 欄時列名沒有被 `…` 截斷(只有左欄的長名稱照舊截斷),note 欄只在 120 欄出現,tool 層的長條縮為 5 格。第一次測試誤從暫存資料夾啟動,cck 依規則在那裡跑了一次 `/context`,結束後 `~/.claude/projects/` 沒有留下該資料夾的目錄;`~/.config/cck` 沒有產生。
- **Conversation 分組與 hook 次數(2026-12-09,Claude Code 2.1.339–2.1.340,第四輪 Step 3)**:以唯讀方式掃真實 HOME 的對話紀錄(只讀鍵名、類型、數字、工具名稱與長度;含 `"session_context"` 的行一律略過)。(1) 一次回覆寫成多筆 assistant 紀錄,`message.id` 與 `usage` 相同:session 0cbf0cb1 有 187 筆、108 個不同 id;hpc-arena-server 的 dd3e603b(180,526,651 bytes)有 11,278 筆、4,448 次回覆、7,082 個工具結果、33 次壓縮,第一筆紀錄就是一次壓縮(接續之前的對話)。(2) 主對話檔中沒有 `isSidechain: true` 的紀錄,子代理紀錄另存在 `<session>/subagents/`;仍照樣略過。(3) `compact_boundary` 的 `compactMetadata` 有 `trigger`(auto / manual)、`preTokens`、`postTokens`、`preservedMessages.allUuids`;dd3e603b 的峰值 967.2k(當時上限大於現在資料夾 `/context` 的 400k)。(4) tool_result 的 content 是字串(6,904)或區塊陣列(text 83、image 78、tool_reference 43)。(5) user 紀錄另有 `isMeta`(skill 內容等)、`isCompactSummary`(壓縮摘要),兩者不算使用者訊息;斜線指令同時寫成 `<command-name>` 與一般訊息。(6) hook:`stop_hook_summary` 每次 Stop 一筆(`hookCount`、`hookInfos[].command` 為 `command hook 1` 這類佔位字);`hook_success` 只在有輸出時才有,`command` 也常是佔位字;所以 0cbf0cb1 原本 13 個 hook 全部對不上、顯示 `ran 0 times`,實際有 23 次 Stop × 2 個 hook + 2 筆 SessionStart = 48 次紀錄。(7) 速度:`sources.conversation` 讀 180 MB 約 0.75 秒(Python 3.15),之後檔案變大只讀新增部分;`cck inventory --session dd3e603b` 共約 4.3 秒;4,481 列的 Context over time 一層 `inv_rows` 約 0.1 秒,TUI 保留最近幾次的列。冒煙測試:真實 HOME、私有 `tmux -L cck-r4s3`,從 `~` 啟動,只按方向鍵、Tab、enter、End、PgUp、e、Esc、q,80 與 120 欄截圖(session plugin-toggle-scope-display 與 hpcjudge-deploy-systemtest-prep 的 Conversation 兩層);沒有 `unk`,80 欄時列名沒有被 `…` 截斷(左欄的 session 名照舊;工具對象標籤本身最長 24 字元,過長時在標籤內以 `…` 結尾,如 `Bash cat scoring.yaml board.…`),`~/.config/cck` 沒有產生。
- **第四輪審查修正的實測（2026-12-09，Claude Code 2.1.340）**：真實 HOME 只讀。最大的對話紀錄（dd3e603b，180,526,651 bytes，51,445 行）：`api-request` / `api-request-blob` 記錄約 8,000 行、36 MB，每行開頭都是 `{"type":"api-request`，含 `"user"` 字樣，原本會被當成使用者訊息解析，現以開頭位元組略過；attachment 行約 3,290 行、20 MB。一次建出一個 session 的右側資料原本整檔掃約 12 次（約 3.6–4.2 秒），改為一次建立行索引（記每行位置與長度，不存內文）＋一次 conversation 掃描後約 1.3 秒，再建一次約 0.12 秒；在 TUI 中選到這個 session 到右側出現約 0.85–1.1 秒，數字全部到齊約 1.1–1.9 秒（修正前同一量法約 5 秒，審查者在真實 TUI 量到約 20 秒，原因是同一處同時跑 4–5 個建置）。對話紀錄中 assistant 的 `message.model` 不帶 `[1m]`：這個 session 有 4,155 輪 `claude-opus-5-5`、293 輪 `claude-fable-5-2`（最後一輪），最高 967,247 tokens，而資料夾的 /context 量的是 `claude-opus-5-5`、上限 400k，所以 session 的上限不能拿資料夾的 /context；現在模型不同或超過上限時不顯示百分比並寫原因。專案 hpc-arena-server 的 /context 總數 39,818 = 各 `used` 類別相加（deferred 與 Autocompact buffer 不算），其中 Messages 10 不屬任何分組。
- **第三輪收尾的冒煙測試(2026-12-09,Claude Code 2.1.340,Task 4)**:真實 HOME、私有 `tmux -L cck-t4`,只按移動、enter、`?`、Esc、q,80 與 120 欄各截圖(專案頁、MCP servers、session 頁、Token usage 專案與 session 模式、說明頁)。Token usage 選 `~` 的 session 時自動跑了一次 `~` 的 `/context`(`~` 沒有專案層設定,依 Task 1 規則允許)。`~/.config/cck` 沒有產生。仍看得到的問題:plugin 表 version / used / tok 欄與 MCP server 列的 start / last 欄在兩種寬度都顯示 `unk`;80 欄時 plugin 名稱、MCP server 名稱與 from 欄、session 頁的 skill 名稱常被 `…` 截斷;session 頁 NEEDS ATTENTION 列在 120 欄仍是代碼 `?1 n/c6`、80 欄 reason 欄是 `old CC`、`n/c1`。
- **session 名稱取代 id 的冒煙測試(2026-12-09,Claude Code 2.1.340)**:真實 HOME、私有 `tmux -L cck-names`,從 `~` 啟動,只按方向鍵、enter、←、`e`、`G`、`t`、Esc、q,80 與 120 欄截圖(session 說明列、session 的 `e`、右側分組的 `e`、`t`、Disk usage 的 `kept: used by session plugin-toggle-scope-display` 與其 `e`;存於 `~/.claude/jobs/7e3ff9eb/tmp/names/`)。所有截圖與 `cck sessions` / `disk` / `hooks --session <名稱>` / `context <名稱>` / `mcp` / `remote` 的輸出都找不到任何 session id 的前 8 碼或 uuid。真實 HOME 的兩個 session 都有名稱,沒有 untitled 的實例(untitled 與同名只用測試驗證)。名稱查詢找不到時掃全部對話紀錄的標題約 0.45 秒(391 MB,只解析含標題字樣的行)。Disk usage 的 note 欄放不下名稱時改寫 `used by a session` / `in use`,名稱在說明列與 `e`。
- **開關記號的冒煙測試(2026-12-09,Claude Code 2.1.340)**:真實 HOME、私有 `tmux -L cck-marks`,只按方向鍵、Tab、Home、Enter、←、q(沒有按 o/O/x/p/m),80 與 120 欄,截圖在 `~/.claude/jobs/7e3ff9eb/tmp/marks/`(`before-*` / `after-*`,另有 `LC_ALL=C` 的 `ascii-80-*`)。`~` 的 Plugins 分組 34 列:可開關的 `◉`(superpowers、feature-dev、frontend-design…)與 `○`(modern-web-guidance、claude-md-management、commit-commands),帳號同步與內建(learning-kit、teaching-materials-style…)無記號;MCP servers 8 個都是 `◉`(`~` 沒有 disabledMcpServers);Skills 下只有 plugin 擁有者(superpowers、frontend-design)有記號,`anthropic-skills`、`Bundled with Claude Code`、`~/.claude/skills` 與唯讀 plugin 沒有;Unused plugins 的 code-review 為 `◉`。80 欄時名稱都沒有截斷(最長 `cc-plugin-plugin-authoring` 26 字)。多出的一欄原本會讓 80 欄 MCP 層的 `7.4k when used` 與 120 欄最上層的 `137.6k more when used` 消失,改為:放不下時用量寫在 tokens 欄、後接 `when used`(80 欄現在 5 個 server 都看得到,之前只有 2 個);note 差一兩欄時從長條借(長條最多少 2 欄)。`LC_ALL=C` 時記號為 `+` / `-`,與其他符號一樣由 `BOX_ASCII` 轉換。
- **「需要注意」規則的實測(2026-12-09/10,Claude Code 2.1.339–2.1.340)**:真實 HOME 只讀,session plugin-toggle-scope-display(跑 2.1.339)。`~/.cache/cck/bundled/` 有 5 個快取檔(2.1.318、2.1.330、2.1.337、2.1.339、2.1.340);`workflow-authoring` 在 2.1.318 / 2.1.330 / 2.1.337 的結果為 `name`,2.1.339 為 `null`,2.1.340 的快取沒有這個名稱。改動前第 3 行為 `! restart needed: MEMORY.md changed; check: 1 skill with no known source`,`Needs attention` 有 MEMORY.md 與 workflow-authoring;改動後 workflow-authoring 為 `built in (Claude Code), loaded`(找到的版本取最新的 2.1.337),MEMORY.md 為 `changed since the session started`,兩者都不在 `Needs attention`;因為已安裝 2.1.340,第 3 行改為 `! restart needed: old Claude Code 2.1.339`(左窗原本就因舊版本標 `!`,現在兩邊一致)。

### Task 5:cck 的角色與要向 Claude Code 回報的事

cck 負責量測(唯讀:`/proc/<pid>/cmdline` 與 cwd、bridge 檔的大小與 server/header 名稱,在背景跑 `/context`)、建議(標出沒有預先核准的工具與擋掉後能省多少;量不到的寫原因)、在使用者看過差異並按 `y` 後套用 profile(合併進專案的 `.claude/settings.local.json`,先備份),或印出 `claude remote-control --settings <profile>` 並警告會失去 auto-compact 與 auto mode。不攔截 remote-control、不寫入或移動 `~/.claude/bridge-spawn` 裡的任何檔案、不動 claude.ai 帳號設定;url、header 值與 session id 不顯示也不快取。claude-artifacts 量不到(不在 mcp.json 也不在附加 prompt,推測經 `--sdk-url` 在執行時加入),只提供 deny,並警告擋掉後不能發布 artifact。

cck 做不到、要向 Claude Code 回報的事(也列在 TUI 的 `e` 說明頁與 `cck remote`):

1. remote-control 強制把 claude-code-remote 設成 alwaysLoad,沒有選項可以關。
2. 附加的 system prompt 是寫給雲端容器的,不適合自架機器。
3. server 的工具全被擋掉後,instructions 仍然保留。
4. `/context` 沒有標出哪些工具是開場就載入的。
5. `claude mcp` 沒有 disable 指令。
6. claude.ai 的「Installed locally」開關不會寫回本機。
7. claude-artifacts 的來源與開關方式沒有文件。

## 考慮過但沒採用

| 做法 | 沒採用的原因 |
|---|---|
| 每個專案一張完整的開關清單 | 新裝的 plugin 會自動出現在所有專案 |
| 以設定檔修改時間判斷 session 是否過期 | 會誤判:無關的設定變更也會改到時間 |
| plugin 開關也由 `cck` 自行讀寫設定檔 | Claude Code 已有對應指令 |
| 砍掉重開 session 來套用變更 | 可能丟失進行中的工作 |
| 以 `projectEnabled` 判斷專案層狀態 | `false` 只代表沒有設定 |
| 以 `~/.claude/sessions/` 為 session 唯一來源 | 不含背景 session |
| 第一版就做寫入 | 一半功能取決於實測結果;唯讀版已能回答問題 1、2 |
