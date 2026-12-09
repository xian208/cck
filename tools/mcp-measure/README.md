# mcp-measure: reproducible /context comparisons (2026-12-09)

Measures how MCP settings change Claude Code's `/context`, without a model call and
without saving a session (`claude -p --no-session-persistence ... /context`).

- `stub.py`: a stdio MCP server with 10 tools (~488 tokens each) and instructions.
- `plain.json` / `always.json`: MCP configs for the stub, without / with `"alwaysLoad": true`.
  Replace `STUB_PATH` with the absolute path of `stub.py` first.
- `s_none.json`, `s_deny3.json`, `s_denyall.json`: `--settings` files (hooks off; deny 3 tools; deny the whole server).
- `run.sh <mcp-config> <settings>`: isolated run (`--strict-mcp-config`), prints MCP rows.
- `run2.sh '<settings json>' [ENV=VAL]`: run with the real config, prints MCP rows and tools per server.
- `compare3.sh <run.sh|run2.sh> <args...>`: runs one setting 3 times and says whether the
  three outputs agree (diffs when not). Outputs are kept in `./wd/compare3/`.
- cck itself does the same for a running remote-control session: `cck remote --measure`
  (or Token usage in the TUI) runs `/context` 3 times with and 3 times without the
  session's appended prompt, with only its `--mcp-config`, and compares the totals.

Both scripts run in `./wd` (create it). Each run leaves an empty
`~/.claude/projects/<encoded wd>/memory`; remove it afterwards.
Connector lists vary between runs: run each setting 3 times before comparing
(`compare3.sh`).

Results measured 2026-12-09 (Claude Code 2.1.339) are in
docs/superpowers/plans/2026-12-09-cck-round3.md, Task 5.
