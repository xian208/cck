# cck

[English](README.md) | 繁體中文

在終端機裡查看本機的 Claude Code 載入了什麼、占用多少 context，以及哪些 session
需要重啟。也可以在同一個畫面開關 plugin、skill 和 MCP server。

![cck 的專案畫面：開始時的 context 用量、plugin、skill 和 MCP server](docs/screenshot.png)

（圖中是示範用的假資料。cck 的介面是英文。）

- **什麼占用了 context**：系統提示、skill、MCP server、agent 和 `CLAUDE.md`
  各用多少 token，可以看專案或單一 session。
- **session 少了什麼**：啟動之後才改動的 skill 和 MCP server、載入之後才更新的 plugin（顯示它實際在跑的版本，不是已安裝的版本），以及它是不是還在跑舊版 Claude Code。新版已自動下載，重啟 session 就會換，不用先 `claude update`。
- **哪些可以關掉**：占用 token 但很少用到的 plugin、skill 和 MCP server。
- **磁碟用量**：Claude Code 的舊版本和舊專案資料。

## 安裝

需要 Linux、Python 3.9 以上，以及 [Claude Code](https://code.claude.com/docs)。
cck 不需要其他 Python 套件。

用 [uv](https://docs.astral.sh/uv/) 安裝：

```
uv tool install git+https://github.com/xian208/cck
```

或用 [pipx](https://pipx.pypa.io/)：

```
pipx install git+https://github.com/xian208/cck
```

| | uv | pipx |
|---|---|---|
| 更新 | `uv tool upgrade cck` | `pipx upgrade cck` |
| 移除 | `uv tool uninstall cck` | `pipx uninstall cck` |

移除後，快取和備份會留在 `~/.cache/cck/`，設定組合（profile）會留在 `~/.config/cck/`。
不需要的話請自行刪除這兩個資料夾。

## 快速開始

到專案資料夾執行：

```
cck
```

左邊是專案和 session，右邊是選取項目的內容。黃色的 `!` 表示有事情需要處理。
專案下面的藍色行（例如 `2 plugins turned off here`）表示這個專案的 plugin 開關和你的全域設定不同，
只是提醒，不用處理。

| 按鍵 | 作用 |
|---|---|
| `j` / `k` 或方向鍵 | 移動 |
| `tab` | 切換左右兩邊 |
| `enter` / `backspace` | 進入這一列／返回 |
| `/` | 搜尋 |
| `e` | 說明選取的這一列 |
| `o` | 開關 plugin、skill 或 MCP server |
| `U` | 復原上一次用 `o` 做的改動 |
| `R` | 在 session 上：重啟它；在其他地方：重啟 cck |
| `A` | 一次重啟所有空閒、標著 `!` 的 session（skill 或 MCP server 有變動，或跑舊版 plugin、舊版 Claude Code） |
| `t` | 跳到那個 session 的 tmux 窗格 |
| `?` | 全部按鍵和說明 |
| `q` | 離開 |

也有適合寫腳本的指令，例如 `cck sessions` 和 `cck tokens`，其中許多支援 `--json`。
`cck --help` 會列出全部指令。

### 不開畫面也能做

下面這些指令做的事和 `A`、`o` 一樣，適合寫進 script，或請 Claude 幫你執行。每個都會先列出
要做什麼、問你 `y`；加 `--yes` 不問，`--dry-run` 只列出不執行，`--json` 輸出 JSON。

```
cck restart                    # 和 A 一樣：重開所有空閒、標著 ! 的 session
cck restart docs               # 只看名稱或資料夾含 docs 的 session
cck skill off brainstorming    # 在這個資料夾關掉一個 skill
cck skill on brainstorming     # 再打開
cck mcp off github             # 在這個資料夾關掉一個 MCP server
cck mcp on github --yes        # 再打開，不問
```

結束代碼：完成或沒事可做是 0；有東西失敗、改不了，或你回答 no 是 1；需要問你、但不在終端機
執行時是 2（加 `--yes`）。plugin 裡的 skill 不能單獨關掉，要用 `claude plugin disable`
關掉整個 plugin。不開畫面更新 plugin：`claude plugin marketplace update`、
`claude plugin update <名稱>`，再 `cck restart`。

## 它會改動什麼

只是瀏覽，不會改動 Claude Code 的設定。下面這些操作才會改動，而且都會先問你：

| 操作 | 改動的內容 |
|---|---|
| 在 plugin 上按 `o` | Claude Code 的設定，透過 `claude plugin enable` / `disable` |
| 在 skill 上按 `o`，或 `cck skill on/off` | 專案的 `.claude/settings.local.json` |
| 在 MCP server 上按 `o`，或 `cck mcp on/off` | `~/.claude.json`，只影響那個資料夾 |
| 在 plugin 上按 `u` | 更新它，透過 `claude plugin update` |
| 在 session 上按 `R` | 停止後重新啟動，對話會保留 |
| 按 `A` 或 `cck restart` | 同上，套用到所有空閒、標著 `!` 的 session（忙碌中的會跳過） |
| 在 Disk usage 按 `x` | **永久刪除**選取的資料 |
| 在 remote-control session 上按 `p` | 儲存一份設定組合，也可以加進專案的 `.claude/settings.local.json` |

cck 自己修改設定檔之前，會先把原檔備份到 `~/.cache/cck/backup/`。備份是完整的檔案，
所以如果 `~/.claude.json` 裡有 MCP 金鑰，備份裡也會有。只有你的帳號能讀取這些備份。

為了計算 token，cck 會在背景執行 Claude Code 的 `/context`，不會呼叫模型，也不會留下
session。如果資料夾還沒有被你信任，又有自己的 Claude 設定，cck 會先問你。

## 不在 tmux 裡也能重啟

cck 沒辦法在不屬於它的終端機裡打字，所以不在 tmux 裡的 session 用下面兩種方式重啟：

```sh
alias claude='cck claude'      # 放進 ~/.bashrc：之後開的 claude 都能重啟
claude --permission-mode auto  # 用法和原本一樣
```

`cck claude` 在同一個終端機執行 claude 並等它結束。cck 要重啟時，它會停掉 claude，
在同一個終端機、同一個資料夾用 `--resume` 再開一次。其他用法（`claude remote-control`、
`claude -p`、`claude mcp` 這類子指令）會直接執行 claude，和沒設 alias 一樣：

```
cck: restarting claude: /home/you/.local/bin/claude --permission-mode auto --resume 1a2b3c4d-…
```

從 shell 開、不在 tmux 裡的 `claude remote-control`，重啟時會搬進一個新的 tmux
session，名稱是 `cck-<它的 --name>`，資料夾和環境變數都不變。原本的終端機回到
shell，並顯示它搬到哪裡；用 `tmux attach -t cck-myapp`（或在 cck 按 `t`）就能看到。
之後的重啟都在那個 tmux session 裡進行。用 shell 迴圈開的 remote-control
（`while :; do claude remote-control; done`）會被迴圈再開一次，請先停掉迴圈。

cck 無法重啟的 session（不在 tmux 裡、直接開的 `claude`），按 `R`、`A` 或執行
`cck restart` 時，會列出結束它之後要自己執行的指令：

```
To restart it yourself, quit it in its terminal, then run there:
  myapp:
    cd /home/you/code/myapp && claude --permission-mode auto --resume 1a2b3c4d-…
```

## 設定

`~/.config/cck/config.json`（可以不建立）：

```json
{"code_dirs": ["~/src", "~/work"]}
```

`code_dirs` 是放原始碼 checkout 的資料夾。cck 會先在 Claude Code 保存的
marketplace（`~/.claude/plugins/marketplaces`）找你 claude.ai 帳號裡的 plugin，找不到
再到這些資料夾找，有新版就提醒你；你上傳的 skill 也會到這裡找它的 repository，有新的
commit 就提醒你。沒設定 `code_dirs` 時，cck 不會去找你的任何資料夾。環境變數
`CCK_CODE_DIRS=~/src:~/work` 會取代設定檔裡的清單。

## 限制

- 為 Linux 設計。在 macOS 上找不到 remote-control session，也不能重啟 session，因為這些功能需要
  `/proc`；其他功能沒有測試過。
- 按 `t` 需要 session 在 tmux 裡執行。`R`、`A` 和 `cck restart` 能重啟在 tmux 裡的
  session、用 `cck claude` 開的 claude（見[不在 tmux 裡也能重啟](#不在-tmux-裡也能重啟)），
  以及從 shell 開的 remote-control（會搬進新的 tmux session）。不在 tmux 裡、直接開的
  `claude` 不能重啟。
- cck 讀取的檔案，有些不是 Claude Code 公開保證的格式。Claude Code 更新後，部分數值可能會顯示
  `unknown`。

## 開發

```
git clone https://github.com/xian208/cck
cd cck
./bin/cck                               # 不安裝直接執行
python3 -m unittest discover -s tests   # 測試
ruff check .                            # 檢查程式碼
python3 tools/screenshot/shoot.py       # 重新產生上面的截圖
```

## 授權

[MIT](LICENSE)
