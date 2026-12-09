"""Data model shared by every cck module.

cck mostly reads. Everything it writes or runs that changes something is
in this list (the spec's "write exceptions" table says the same); nothing
else is ever written:

 1. Its own cache: ~/.cache/cck/ (context/, remote/, backup/, sort choice).
 2. Plugin on/off (TUI o / O): runs "claude plugin enable|disable <id>
    --scope user|project|local --json" (set_plugin_enabled). cck does not
    edit settings files for this; never "claude plugin update" or "install".
 3. Disk usage delete (TUI x, only y deletes) through disk.delete: an old
    version file in ~/.local/share/claude/versions/ (os.remove), an old
    plugin cache dir ~/.claude/plugins/cache/<mkt>/<plugin>/<ver>
    (rmtree), or a project's data via "claude purge <path> --yes"
    (purge_project; this deletes its memory/ too, and the data of every
    project under <path>, so a project with a session or another project
    at or under its path is kept). disk.delete lists the items again and
    deletes nothing if the row is kept by then; paths are checked after
    realpath to be at the right depth under the right root, and symlinks
    are never followed or deleted.
 4. /context runs, not asked for each time: to show a project's context at
    the start in tokens (the TUI's project view, cck context-start),
    sources.context_start runs Claude Code's own /context there ("claude -p
    --no-session-persistence --output-format stream-json --verbose
    /context": no model call, no session saved; all hooks off with
    --settings '{"disableAllHooks": true}'), and on its own only in a
    folder Claude Code trusts or one with no project settings
    (sources.context_trust; else the user measures with m after a warning,
    or cck context-start --allow-untrusted). Claude Code creates the empty
    ~/.claude/projects/<encoded dir>/memory dir (and that dir when new);
    cck removes each of them that did not exist before the run, with
    os.rmdir only (never when not empty, never a symlink or a dir behind
    one), also when the TUI quits while it runs: finish_context(), after
    stop_running(), waits briefly for claude to exit and cleans up. The
    result is cached in ~/.cache/cck/context by a fingerprint of the files
    it depends on. For a running remote-control session (cck/remote.py)
    the same /context also runs with only that session's --mcp-config
    (--strict-mcp-config), 3 times with its appended prompt and 3 without,
    same trust rule (else m then y); cached in ~/.cache/cck/remote.
 5. MCP server on/off for one folder (TUI o on an MCP server row, after y;
    cck/mcpswitch.py): adds or removes the name in ~/.claude.json
    projects["<folder>"].disabledMcpServers, the list /mcp writes. Guarded:
    backup in ~/.cache/cck/backup/, text edit of that one list only, temp
    file + rename, size/mtime/inode check just before the rename, read-back.
    Turning a claude.ai connector off for every folder is an account
    setting: cck only shows the claude.ai page and the steps.
 6. Profiles (cck/profiles.py): saved as ~/.config/cck/profiles/<name>.json
    (enabledPlugins, permissions.deny, env only); p then y in the TUI (or
    cck profile apply) merges one into <folder>/.claude/settings.local.json
    with the same guards as 5 (backup, temp file + rename, check,
    read-back); c only shows the "claude remote-control --settings
    <profile>" command.

Never: "claude plugin update" or "install"; any write, move or delete
under ~/.claude/bridge-spawn (remote.py only reads /proc/<pid>/cmdline and
cwd of running sessions, and the size and server/header names of their
--mcp-config and --append-system-prompt-file; never shows or caches a url,
header value or session id); claude.ai account settings; messages or keys
to other sessions. Every other CLI subcommand only reads.
Private content is never shown or cached: hook stdout/stderr, CLAUDE.md
text, MCP instructions and invoked skill content are reduced to names, counts,
lengths and paths when read. Anything that cannot be read, parsed or determined is the
UNKNOWN sentinel (shown as "unknown" / "unk"); a field that does not apply
is the NA sentinel (shown as a middle dot). Never substitute 0, "ok", False
or an empty list for an unknown value.

Modules and their public interfaces
====================================

All paths are absolute strings. HOME always comes from os.environ["HOME"]
(read at call time, never cached at import), so tests can redirect it.
"X | UNKNOWN" means the function returns the UNKNOWN sentinel on failure.

cck/sources.py -- raw collectors. No policy, no cross-source reasoning.
----------------------------------------------------------------------
home() -> str                         # os.environ["HOME"]
claude_dir() -> str                   # <home>/.claude
claude_json_path() -> str             # <home>/.claude.json
cache_dir() -> str                    # <home>/.cache/cck (only place cck writes)
claude_bin() -> str                   # os.environ.get("CCK_CLAUDE_BIN", "claude")
encode_path(path: str) -> str         # re.sub(r"[^A-Za-z0-9]", "-", path);
                                      # "/home/u/a-b" -> "-home-u-a-b" (lossy)
read_json(path: str) -> object | None | UNKNOWN
    # None if the file does not exist; UNKNOWN if unreadable or invalid JSON.
parse_frontmatter(text: str) -> dict[str, str]
    # YAML-ish "---" block; top-level "key: value" only, quotes stripped.
read_settings_layers(dir: str) -> dict[str, SettingsLayer]
    # Keys LAYER_USER, LAYER_PROJECT, LAYER_LOCAL.
    # user    = <home>/.claude/settings.json
    # project = <dir>/.claude/settings.json      (same file as user when dir == home)
    # local   = <dir>/.claude/settings.local.json
run_claude(args: list[str], cwd: str | None = None, timeout: float | None = None) -> str | UNKNOWN
    # stdout text when exit code is 0; UNKNOWN on non-zero exit, timeout,
    # missing executable or any OSError. Raises ValueError (without running
    # anything) if args is not one of ALLOWED_CLAUDE_COMMANDS shapes.
    # claude runs in its own session; on a timeout its whole process group
    # is killed (SIGKILL), so nothing it started is left running.
set_plugin_enabled(plugin_id: str, on: bool, scope: str, cwd: str) -> (bool, str)
    # Changes settings: "claude plugin enable|disable
    # <id> --scope user|project|local --json" in cwd, run by the TUI after the
    # user confirms. (ok, claude's message). Raises ValueError (without
    # running anything) for a bad id or scope.
purge_project(path: str) -> (bool, str)
    # Deletes a project's Claude Code data, memory/ included, and that of
    # every project under path (checked with --dry-run): "claude purge
    # <path> --yes" (timeout PURGE_TIMEOUT), run by disk.delete after the
    # user confirms with y. Raises ValueError (running nothing) unless path
    # is absolute.
context_start(dir: str, refresh: bool = False, allow_untrusted: bool = False)
        -> dict | UNKNOWN | NOT_TRUSTED
    # Claude Code's /context for a new session in dir (CONTEXT_START_ARGS,
    # hooks off, run in dir, timeout CONTEXT_TIMEOUT), parsed by
    # parse_context_output, plus "measured_at" and "cached". Cached in
    # cache_dir()/context/ under context_fingerprint(dir); runs claude only
    # without a cache entry or with refresh, and only when
    # context_trust(dir)["auto"] or allow_untrusted: else the cached result
    # (refresh ignored) or NOT_TRUSTED. Removes the memory/ dir (and project
    # dir) the run created when still empty. UNKNOWN (never cached) on
    # failure, timeout or unreadable output, or when dir is not a directory.
bridge_dir() -> str                     # ~/.claude/bridge-spawn (never written)
is_bridge_file(path) -> bool
    # an absolute, normalized path below bridge_dir(): the only paths cck
    # passes to claude ("<bridge-file>" in ALLOWED_CLAUDE_COMMANDS).
mcp_always_load(dir: str) -> set[str]
    # names of the MCP servers configured for dir (~/.claude.json user and
    # local, <dir>/.mcp.json) with "alwaysLoad": true; only that flag is read.
session_mcp_tools(transcript_path: str) -> dict | UNKNOWN
    # {"recorded", "start": {mcp tool: chars of its definition | None},
    # "deferred": set, "servers": {prefix: server name}} from the
    # prompt_snapshot (last one with tools) and deferred_tools_delta records
    # (addedNames - removedNames; surfacedNames count as at the start).
    # Names and lengths only.
context_trust(dir: str) -> dict
    # {"trusted_by": the folder (dir or one above it) whose ~/.claude.json
    # projects entry has hasTrustDialogAccepted true, or None; "settings":
    # project settings files: .mcp.json in dir and the folders above it
    # (Claude Code reads those too), .claude/settings.json and
    # .claude/settings.local.json in dir only (not the user's own
    # ~/.claude/settings.json); "auto": trusted_by or no settings}.
parse_context_output(text: str) -> dict | UNKNOWN
    # stream-json lines (the assistant record's context_usage: exact
    # numbers; else the result record's markdown) or plain markdown.
    # {"exact", "model", "total", "max", "categories" [{"name", "tokens",
    # "kind": used|deferred|free|buffer}], "tools" [{"name", "server",
    # "tokens"}], "agents" [{"name", "source", "tokens"}], "skills"
    # [{"name", "source", "plugin", "tokens"}], "memory_files", "servers"
    # [{"name", "status"}] | None, "skipped"}. Hook records are skipped.
parse_context_markdown(text: str) -> dict | UNKNOWN
    # the markdown /context prints; tables read by their headers; rounded
    # numbers ("18.8k", "~120", "< 20" -> 20), so exact is False.
context_fingerprint(dir: str) -> str
    # sha256 of: user/project/local settings, .mcp.json,
    # installed_plugins.json (contents), the MCP keys of ~/.claude.json
    # (not the rest, which Claude Code rewrites constantly), the skill /
    # agent / command dirs and CLAUDE.md files (stat), the claude binary.
ui_prefs() -> dict; save_ui_prefs(prefs: dict) -> None
    # The TUI's remembered choices (the plugin sort, the disk sort) in
    # cache_dir()/tui.json.
stop_running() -> None
    # SIGTERM the process group of every claude command still running
    # (the TUI calls it when it quits without waiting for its threads; the
    # CLI on Ctrl-C). reset_memo() does the same for commands started
    # before it, whose results it discards.
finish_context(wait: float | None = None) -> None
    # After stop_running: waits up to CONTEXT_STOP_WAIT s for claude to
    # exit, then removes the empty dirs a /context run still in progress
    # created (its loading thread never gets to; the TUI exits at once).
plugin_list(cwd: str | None = None) -> list[Plugin] | UNKNOWN
    # parses "claude plugin list --json"; run once per cwd per run (until
    # reset_memo); concurrent callers wait for the call in progress.
scoped_installs() -> bool
    # True if installed_plugins.json has a non-user-scope record or cannot
    # be read (then plugin list runs in each directory, see resolve).
plugin_manifest(install_path: str) -> (str, list[str])
    # (description, MCP server names) from .claude-plugin/plugin.json and
    # .mcp.json under install_path; "" / [] when absent or unreadable.
plugin_details(name: str, version: str | None = None, builtin: bool | None = None)
        -> PluginDetails | UNKNOWN
    # parses "claude plugin details <name>" (name without @marketplace);
    # raw text cached under cache_dir() keyed by name+version. A built-in
    # plugin (no version) is keyed on the claude binary; any other plugin
    # without a version is memoized in-process only (no disk cache).
parse_plugin_details(name: str, text: str) -> PluginDetails
    # parses the plain-text output of "claude plugin details <name>".
prefetch_plugin_details(requests: list[tuple]) -> None
    # runs plugin_details for [(name, version[, builtin])] concurrently and
    # memoizes; the first uncached call is a probe, and if it hangs or fails
    # the rest run one at a time (bounded by the per-call timeout and the
    # total failure budget).
reset_memo() -> None
    # forget in-process memos (the TUI calls it on reload).
agents() -> list[dict] | UNKNOWN
    # raw entries of "claude agents --json"
session_files() -> dict[str, dict]
    # sessionId -> raw ~/.claude/sessions/<pid>.json; broken files skipped.
usage() -> dict[str, dict[str, Usage] | UNKNOWN]
    # {"plugins": {plugin_id: Usage}, "skills": {skill_name: Usage}}
    # from ~/.claude.json pluginUsage / skillUsage (usageCount, lastUsedAt as
    # epoch ms and as an ISO time); each UNKNOWN if unreadable.
plugin_skills(install_path: str | None, plugin_name: str) -> list[Skill] | UNKNOWN
    # <install_path>/skills/*/SKILL.md and <install_path>/commands/*.md
    # (plugin commands also appear in skill_listing); full name
    # "<plugin_name>:<skill or command file stem>".
    # UNKNOWN if install_path is None or not a directory.
user_skills() -> list[Skill] | UNKNOWN
    # <home>/.claude/skills/*/SKILL.md (entries may be symlinks); skips
    # "synced" and dot-dirs; name has no prefix; source LAYER_SKILLS.
    # UNKNOWN if the skills directory cannot be read.
project_skills(dir: str) -> list[Skill] | UNKNOWN
    # <dir>/.claude/skills/*/SKILL.md; bare name; source LAYER_PROJECT_SKILLS.
    # [] when dir is the home directory (that is the user skills directory).
user_commands() / project_commands(dir: str) -> list[Skill] | UNKNOWN
    # ~/.claude/commands/*.md and <dir>/.claude/commands/*.md; bare name =
    # file name without .md; source LAYER_USER_COMMANDS / LAYER_PROJECT_COMMANDS.
synced_skills() -> list[Skill] | UNKNOWN
    # <home>/.claude/skills/synced/<id>/<skill>/SKILL.md; full name
    # SYNCED_SKILL_PREFIX + ":" + <skill>; source LAYER_ACCOUNT; read-only.
projects() -> list[Project]
    # ~/.claude/projects/<encoded> dirs decoded to existing dirs, plus the
    # keys of ~/.claude.json "projects". Decoding is lossy ("-" may be "/",
    # "-", "_" or "."); match encoded names against known paths first.
transcript_path(cwd: str, session_id: str) -> str | None
    # <home>/.claude/projects/<encode_path(cwd)>/<session_id>.jsonl if it exists
transcript_started(path: str) -> int | UNKNOWN
    # epoch ms of the first timestamped record (the session start).
loaded_skills(transcript_path: str) -> list[str] | UNKNOWN
    # Stream line by line; only json.loads lines containing '"skill_listing"';
    # re-check attachment.type == "skill_listing". Start over at every
    # isInitial == True record, then append names of later deltas (dedup,
    # keep order). UNKNOWN if the file is unreadable or has no initial record.
parse_hooks(hooks) -> list[dict] | UNKNOWN
    # [{"event", "matcher", "if", "type", "command"}] from a settings or hooks.json
    # "hooks" object, as written ("${CLAUDE_PLUGIN_ROOT}" not expanded);
    # matcher "*" when absent. [] for None, UNKNOWN for another shape.
plugin_hooks(install_path: str) -> list[dict] | UNKNOWN
    # parse_hooks of <install_path>/hooks/hooks.json; [] without the file.
hook_events(transcript_path: str) -> list[dict] | UNKNOWN
    # hook_success attachments reduced to hookName, hookEvent, command,
    # exitCode, durationMs. stdout / stderr / content are never kept.
    # Claude Code records only hooks that printed something; how a failed
    # hook is recorded has not been seen.
mcp_status(transcript_path: str) -> McpStatus | UNKNOWN
    # attachment.type == "deferred_tools_delta" records: pendingMcpServers and
    # failedMcpServers, each from the last record that has the key (UNKNOWN
    # if none has it). UNKNOWN if no such record. Same streaming rule.
mcp_auth_cache() -> dict[str, str | UNKNOWN] | UNKNOWN
    # ~/.claude/mcp-needs-auth-cache.json: server key ("plugin:design:figma")
    # -> ISO UTC time Claude Code last flagged it as needing a login. {} when
    # absent, UNKNOWN when unreadable. .credentials.json is never opened.
project_mcp_entries(dir: str) -> list[dict]
    # [{"name", "scope", "approved"}]: local (~/.claude.json projects[dir].
    # mcpServers), project (<dir>/.mcp.json) and user (~/.claude.json
    # mcpServers) servers, first wins on a name. A .mcp.json server in
    # disabledMcpjsonServers (~/.claude.json project entry or a settings
    # file) is left out; approved True (enabledMcpjsonServers or
    # enableAllProjectMcpServers), None (not answered), UNKNOWN (a file that
    # could answer is unreadable). An unreadable file: one entry, name UNKNOWN.
project_mcp(dir: str) -> list[str]
    # the names of project_mcp_entries.
disabled_mcp_servers(dir: str) -> set[str] | UNKNOWN
    # ~/.claude.json projects[dir].disabledMcpServers (exact folder only:
    # subfolders do not inherit it); empty when absent, UNKNOWN unreadable.
    # Written only by cck/mcpswitch.py (o on a server row, after y).
mcp_instruction_names(transcript_path: str) -> set[str] | UNKNOWN
    # mcp_instructions_delta addedNames minus later removedNames (the only
    # local record of claude.ai connector names); addedBlocks (instruction
    # text) is never kept.
mcp_tool_servers(transcript_path: str) -> set[str] | UNKNOWN
    # the <server> of "mcp__<server>__<tool>" names in deferred_tools_delta
    # records (added minus removed).
mcp_tool_prefix(name: str) -> str
    # a server name as it appears in tool names (other than [A-Za-z0-9_-] -> _).
context_parts(transcript_path: str) -> list[dict] | UNKNOWN
    # [{"kind", "source", "chars"}], kind in CONTEXT_KINDS: "CLAUDE.md" (one
    # row per file of the LAST instructions record, source its path),
    # "skills" (skill_listing content: last initial + later deltas),
    # "MCP" (mcp_instructions_delta addedBlocks, minus removedNames),
    # "agents" (agent_listing_delta addedLines, last initial + deltas, minus
    # removedTypes). Lengths only: the text is never kept. A kind with no
    # record has no row. UNKNOWN if the file is unreadable.
text_chars(path: str) -> int | UNKNOWN
    # length of a text file trimmed of surrounding whitespace (as Claude
    # Code records CLAUDE.md); UNKNOWN when missing or unreadable.
hook_injections(transcript_path: str) -> dict | UNKNOWN
    # what hooks added to the context, sizes only: {"items": [{"event",
    # "hook", "owner" (plugin id of hookKinds | None), "command" (to match
    # hook_table; never shown), "chars", "segment" (compactions before)}],
    # "compacts": n}, from hook_additional_context records and non-empty
    # hook_success "content". session_context lines are never parsed.
context_now(transcript_path: str) -> dict | None | UNKNOWN
    # {"tokens", "at", "compacted"}: the context size at the last main-chain
    # reply (input + cache read + cache creation), or a later compaction's
    # postTokens; None when no reply is recorded.
hook_run_counts(transcript_path: str) -> dict | UNKNOWN
    # {"events": {event: times it fired with hooks}, "runs": hook runs
    # recorded, "exact": {event: True}}: Stop from stop_hook_summary records
    # (one per Stop, hookCount hooks), other events from hook_success /
    # hook_additional_context records (only when a hook printed). Claude
    # Code 2.1.34x names hooks "command hook N" there, so runs are counted
    # per event, not per hook. Sidechain records are skipped.
conversation(transcript_path: str) -> dict | UNKNOWN
    # A session's conversation by size: {"turns": [{"n", "at", "tokens"
    # (context of that reply: input + cache read + cache creation), "input",
    # "cache_read", "cache_made", "tools": [{"tool", "target"}], "asked",
    # "segment"}], "compacts": [{"at", "pre", "post", "trigger",
    # "after_turn", "kept"}], "results": [{"tool", "target", "chars",
    # "images", "turn", "segment", "uuid"}], "sidechain": n}. One turn per
    # main-chain reply (records sharing message.id are one reply); subagent
    # (sidechain) records skipped; session_context lines never parsed;
    # no message or tool-result text kept, only short target labels
    # (tool_target). Memoized in memory by path; a grown file is read on.
tool_target(name: str, input: dict) -> str
    # A short label of what a tool call worked on: file name, first plain
    # words of a Bash command (stops at a word with "=" or quotes), URL
    # host, agent type, skill; "" otherwise. Control characters removed.
tool_short(name: str) -> str
    # A tool's name as shown ("mcp__srv__tool" -> "tool").
tool_server(name: str) -> str
    # The MCP server of an MCP tool's name as people know it
    # ("mcp__claude_ai_Notion__x" -> "Notion"), "" for other tools.
listing_descriptions(transcript_path: str) -> dict[str, str] | UNKNOWN
    # name -> description from skill_listing "content" lines in any of the
    # forms "- name: desc", "- name (alias): desc", "- name" (name only,
    # description ""; e.g. skillOverrides 'name-only').
listing_aliases(transcript_path: str) -> dict[str, str] | UNKNOWN
    # alias -> skill name from "- name (alias): ..." lines.
last_full_listing_time(transcript_path: str) -> float | None
    # epoch seconds of the skill_listing record loaded_skills starts from
    # (the last readable isInitial one); None if unknown.
iso_ms(ms) -> str | UNKNOWN
    # epoch milliseconds as "YYYY-MM-DDTHH:MM:SSZ" (UTC); UNKNOWN if not an int.
invoked_skills(transcript_path: str) -> set[str] | UNKNOWN
    # skills[].name of every attachment.type == "invoked_skills" record (the
    # skills the session ran; names as in skill_listing). Only the names are
    # read, never the skill content. set() if none; UNKNOWN if unreadable.
transcript_titles(transcript_path: str) -> dict
    # {"custom" | "agent" | "ai": title}: the last custom-title (/rename),
    # agent-name and ai-title records; only the titles are kept. Streams the
    # file; a grown file is read from where the last call stopped.
last_plugin_reload(transcript_path: str) -> str | None
    # ISO time of the last /reload-plugins: a user record whose string content
    # starts with <command-name>/reload-plugins</command-name> (only the
    # command name is compared). None if none or unreadable. Live test
    # (2.1.339): /reload-plugins writes no new skill_listing and the model
    # still sees the skills of a plugin turned off before it, so the diff
    # stays; the UI says "reloaded HH:MM, skills need restart".
plugin_agents(install_path: str) -> list[str] | UNKNOWN
    # bare agent names of <installPath>/agents/*.md: the frontmatter "name"
    # (a file without one is not an agent); listed as "<plugin>:<name>".
    # [] without the directory; UNKNOWN if unreadable. Live test (2.1.339).
user_agents() -> list[str] | UNKNOWN
    # the same for ~/.claude/agents (listed bare).
project_agents(dir: str) -> list[str] | UNKNOWN
    # the same for <dir>/.claude/agents ([] in the home directory). A project
    # agent wins over a user agent of the same name (live test).
loaded_agents(transcript_path: str) -> (set[str] | UNKNOWN, set[str])
    # (agent types, built-in types) from agent_listing_delta records: the last
    # isInitial one plus addedTypes, minus removedTypes, of later ones
    # (/reload-plugins sends such a delta: agents, unlike skills, are
    # re-listed). Built-in = builtInTypes + builtInPluginTypes. (UNKNOWN,
    # set()) without an initial record or when unreadable.
recorded_cwd(transcript_dir: str) -> str | None
    # the cwd the transcripts of one ~/.claude/projects/<encoded> dir record
    # (it must encode to the folder name), even when that folder is gone.
dir_size(path: str, limit_s: float = DIR_SIZE_LIMIT) -> int | UNKNOWN
    # bytes of the regular files under path (os.scandir, symlinks never
    # followed); a file: its size; missing: 0. UNKNOWN when a directory
    # under it cannot be read or the walk takes longer than limit_s (never a
    # partial sum).
live_pids_in(in_use_dir: str) -> set[int] | UNKNOWN
    # pids named by the files of a plugin cache dir's .in_use/ whose process
    # is alive (os.kill(pid, 0); another user's process counts as alive).
    # set() without the dir; UNKNOWN if it cannot be read.
dir_transcripts(transcript_dir: str) -> list[str]
    # *.jsonl in one ~/.claude/projects/<encoded> dir, newest first; [] if
    # the directory cannot be read.
latest_transcript(cwd: str) -> str | None
    # most recently modified transcript of the directory cwd, or None.
newest_transcripts(limit: int = 30) -> list[str]
    # newest transcript of each ~/.claude/projects/<encoded> dir, newest first.
    # Only regular *.jsonl files count (FIFOs, devices and dangling links are
    # skipped); transcripts are opened non-blocking and must be regular files.
transcript_version(transcript_path: str) -> str | UNKNOWN
    # Claude Code "version" of the last user / assistant record or
    # skill_listing attachment (file tail); system records are skipped
    # because another Claude Code process may have written them.
versions_dir() -> str                 # <home>/.local/share/claude/versions
claude_executable(version: str | None) -> (path | None, version | UNKNOWN)
    # ~/.local/share/claude/versions/<version> if present, else the nearest
    # installed version there (smallest >= version, else largest below),
    # else the resolved "claude" on PATH.
current_version() -> str | UNKNOWN
    # the version a new session would run: the newest version in
    # versions_dir(), else that of the resolved "claude" on PATH.
version_older(version, than) -> bool
    # True when version is a lower x.y.z than than (False if unreadable).
transcript_project_dir(transcript: str) -> str | None
    # the directory a transcript belongs to (its recorded cwd, else the
    # decoded folder name).
bundled_evidence(exe: str, entries: dict[str, str]) -> dict[str, str | None] | UNKNOWN
    # Byte search of the executable for quoted bare names, description
    # prefixes and an unquoted name written directly before its description
    # (2.1.339 string table); cached in cache_dir()/bundled by
    # BUNDLED_SCHEMA + path + size + mtime_ns. One regex pass anchored on
    # each needle's rarest byte (_anchored); calls are serialised by a lock
    # so a background prefetch and a real call never scan twice.
bundled_evidence_pairs(exe: str, pairs) -> dict[str, str | None] | UNKNOWN
    # Batch form for [(bare name, description)], where one name may come
    # with several descriptions; keyed by _entry_key(name, description).
    # Every pair not yet cached is found in one scan of the executable.
bundled_elsewhere(names, exe: str | None = None) -> dict[str, tuple[str | UNKNOWN, str]]
    # Reads only the cached results of OTHER executables (cache_dir()/bundled):
    # name -> (version, evidence) for names another examined Claude Code
    # version had in its program file (newest version, "desc" first).
installed_records() -> dict[str, dict] | UNKNOWN
    # plugins/installed_plugins.json: plugin id -> first install record.
marketplaces() -> dict[str, MarketplaceInfo] | UNKNOWN
    # plugins/known_marketplaces.json + each local marketplace copy.
plugin_json_version(dir: str) -> str | None | UNKNOWN
    # "version" of <dir>/.claude-plugin/plugin.json.

cck/resolve.py -- combines sources into answers. Returns model objects.
----------------------------------------------------------------------
plugin_states(project_dir: str, with_tokens: bool = True) -> list[PluginState]
    # One entry per installed plugin (from plugin_list) plus ids that appear
    # only in enabledPlugins. Marks computed from the three settings layers
    # (never from projectEnabled), built-in and synced plugins included
    # (MARK_READONLY / MARK_READONLY_OFF; src is the deciding settings layer
    # if one names them). Not installed: MARK_MISSING. For project_dir ==
    # home MARK_PROJECT and MARK_OFF_HERE are not possible. with_tokens=False
    # skips "claude plugin details" for marketplace plugins (tokens UNKNOWN).
expected_skills(cwd: str) -> ExpectedSkills
session_list() -> list[Session] | UNKNOWN
    # The sessions of claude agents --json enriched by session_files(),
    # without diffs (pending UNKNOWN); fast, the TUI shows it first.
session_details(sessions: list[Session] | None = None) -> list[SessionDetail] | UNKNOWN
    # Entry point used by cli and tui: one SessionDetail per session of
    # session_list() (or the given list), with loaded and
    # expected skills, diffs, not_compared and Session.pending filled.
    # Expected skills of account-synced / built-in plugins that a session's
    # last full skill_listing does not load (see _deferred_plugins) go to
    # not_compared, not to the pending "+" count. Each detail's tree is
    # session_tree(detail, ctx).
session_tree(detail: SessionDetail, ctx=None, agents=None) -> list[TreeNode]
    # NEEDS ATTENTION (only when some leaf has a diff or n/c), "Bundled with
    # Claude Code <ver>", "Built-in agents (Claude Code <ver>)", Plugins (one
    # node per plugin; account-synced skills under "anthropic-skills"; a
    # plugin's agents under it), "Your skills & commands" (one node per
    # directory), "Your agents" (~/.claude/agents, <dir>/.claude/agents),
    # Other (loaded names with no known home). Leaves (kind "skill" or
    # "agent") carry d / act / exp / src / status, the full reason and
    # skill_description(). agents: the agent rows _finish computes from
    # loaded_agents (an agent diff is a SkillDiff / NotCompared with item
    # "agent", counted in pending); none without an agent_listing_delta.
count_text(node: TreeNode, short=False) -> str
    # "15/15" (skills), "1/1" (agents only) or "skills 15/15, agents 1/1";
    # short keeps the skills count of a mixed node (the TUI puts
    # ", agents 1/1" after a plugin's name instead).
skill_description(listed=None, frontmatter=None, plugin=None, bundled=None) -> str
    # the first non-empty of: the session's skill_listing description, the
    # SKILL.md / command frontmatter, "plugin <name>: <plugin.json
    # description>", the bundled listing description; else NO_DESCRIPTION.
sessions() -> list[Session] | UNKNOWN
    # Convenience wrapper: the sessions of session_details().
session_diff(session: Session) -> SessionDetail
    # Convenience wrapper: the detail of one session.
explain(name: str, dir: str) -> Explanation
    # name: plugin id, bare plugin name, or skill name (full or bare); one
    # leading "/" (a slash command as typed) is dropped for the lookup.
    # SYNCED_SKILL_PREFIX ("anthropic-skills") explains the account-synced
    # skills as a group (kind "group").
search(query: str, dir: str) -> list[SearchHit]
    # The query is split on whitespace into terms; text and terms are
    # lowercased with -, _ and : read as spaces. An item matches when every
    # term appears in its plugin or skill name + description (AND). Covers
    # plugins plus the user, project, command, account-synced and bundled
    # skill groups.
filter_hits(query: str, states: list[PluginState], groups: list) -> list[SearchHit]
    # search() over already-resolved data (the TUI filters with it);
    # groups as returned by extra_skill_groups().
query_terms(query: str) -> list[str]; matches(terms, *texts) -> bool
    # The same term-AND matching, used by the TUI session-pane filter.
extra_skill_groups(states=None, project_dir=None)
        -> [user, project skills, user commands, project commands, synced,
            bundled] (each may be UNKNOWN except bundled; see GROUP_SOURCES)
    # project skills and project commands are [] without project_dir.
    # bundled: bare names from recent skill_listings found in the executable.
    # With project_dir, each skill's effective skillOverrides value is set,
    # bundled skills get off_by (disableBundledSkills: layer or UNKNOWN) and
    # seen_in when that directory's newest transcript did not load them (or
    # it has none, or it cannot be read).
    # Skills shadowed by an earlier one of the same bare name (personal over
    # project, skill over command) get shadowed_by.
prefetch_list(details: bool = False) -> threading.Thread
    # starts "claude plugin list" in LIST_CWD in a daemon thread (session_details
    # and the TUI), so it overlaps agents and transcript reads; with details
    # (TUI) then "plugin details" of every listed plugin, built-in ones first.
prefetch_bundled() -> threading.Thread
    # starts the bundled-skill check in a daemon thread so the executable
    # search overlaps "claude plugin list"; join it before extra_skill_groups.
bundled_text(b: Bundled) -> str
    # "bundled with Claude Code <version>" ("probably ..." for name-only
    # evidence; both versions when another executable was searched;
    # elsewhere_text when Bundled.found_in is set).
elsewhere_text(b: Bundled) -> str
    # "built in (Claude Code): found in another version's program file
    # (Claude Code <found_in>), not in the program text of <version>".
compare_versions(installed: str, latest: str) -> LATEST_* | UNKNOWN
latest_version(p: Plugin, mkts, recs) -> (latest, status, note)
    # from the local marketplace copy only (no network).
project_badge(dir: str) -> str
    # "+1P -1x" from the settings files only; "" when it matches user settings.
    # Ids missing from installed_plugins.json (not installed) are skipped.
    # In ~ only local settings are compared with user settings.
project_badge_plugins(dir: str) -> (on names, off names) | "settings unk"
    # the plugins behind project_badge, by name (the TUI's left pane).
pick_session_name(live, live_source, titles) -> (name, source) | (None, None)
    # custom-title, then the live name unless derived, then agent-name,
    # ai-title, then a derived live name.
label_sessions(sessions, home=None, now=None) -> sessions
    # sets Session.label / label_short: the name; a name used twice gets
    # " · <folder>", then " · started <when>"; untitled sessions are
    # "untitled · <folder> · started 10:32" (short "untitled · <folder> ·
    # 10:32"); still equal: " (2)". Never a session id (UI rule).
session_display(session, short=False) -> str
    # the label, else the name / untitled form of one session alone.
transcript_session(transcript: str) -> Session
    # the running session of that transcript (session list), else one made
    # from the transcript alone (name, folder, start, label).
find_session(text: str) -> (transcript, None) | (None, why)
    # CLI --session: id or unique id prefix, else the exact name or label of
    # a running session, else the exact title of an ended one; several:
    # why lists their labels.
version_behind(version) -> str | None
    # current_version() when the session version is lower, else None.
version_text(version) -> str
    # "2.1.317 (current 2.1.339)" when behind, else the version.
shadow_text(src) -> str; seen_text(seen_in) -> str; seen_sentence(seen_in) -> str
    # "user skill", "project command", ...; "2.1.317, ~/dir"; the explain
    # sentence, worded by seen_in["why"].
stale_indexes(states) -> list[(marketplace, days)]; stale_text(stale) -> str
    # marketplaces whose local index is older than STALE_DAYS (cck overview
    # prints "stale marketplace index: <name> (44d)" under the summary).
skill_label_parts(skill) -> list[(kind, text)]
    # Ordered status marks of a skill row (override / ignored, bundled off,
    # shadowed, seen in), shared by the CLI and the TUI.
overview(dir: str, with_tokens: bool = True) -> Overview
    # "claude plugin list" runs once in LIST_CWD ("/") for every directory,
    # except in a directory whose project or local settings cannot be read
    # or when some install is not at user scope (resolve._list_cwd).
unused_candidates(dir: str) -> list[PluginState]
    # Cleanup candidates, not advice: plugins on in dir (effective True)
    # with pluginUsage count 0 that have a skill or tokens > 0. Account-synced
    # plugins and LSP-only plugins (no skills, no tokens) are left out. By
    # tokens, most first; unknown tokens last. Runs "plugin details".
unused_from_states(states) -> list[PluginState]
    # The same filter and order over already-resolved states (the TUI).
unused_total(candidates) -> (int, int)
    # (sum of the known tokens, number of candidates whose tokens are unknown).
hook_table(dir: str, transcript: str | None = None, states=None)
        -> list[(Hook, fired, avg_ms, failed)]
    # Hooks in effect in dir: the "hooks" of the user, project and local
    # settings (an unreadable file is one row with event UNKNOWN), then the
    # hooks/hooks.json of every plugin on in dir (effective True), by name.
    # fired / avg_ms from the hook_success records of transcript (default:
    # the newest transcript of dir), matched by event and command; no record
    # is UNKNOWN, not 0 (only hooks that print something are recorded). When
    # rows share an event and command the first one gets the count, the
    # others NA. failed is always UNKNOWN (no failure record seen yet).
    # states: plugin_states of dir if already resolved.
unmatched_hook_runs(rows, events) -> (int, int)
    # hook_events records that match no row: (no_command, unmatched).
    # no_command: Claude Code recorded the placeholder "command hook N"
    # instead of the command (seen for hooks of plugins that are on, too),
    # so no row can match them; unmatched: the rest (a hook removed or a
    # plugin turned off since).
matcher_text(hook) -> str
    # "Bash if Bash(git*commit*)": the matcher and the "if" condition.
command_text(hook) -> str | UNKNOWN
    # short_command of a command hook; "(prompt hook)" for another type.
hook_json(row) -> dict
    # a hook_table row as the JSON object of cck hooks --json (short command
    # only, as command_text gives it: arguments may hold paths or secrets;
    # fired, avg_ms, failed; never any output).
short_command(command) -> str
    # program name only: "node /x/y.js --k=v" -> "node …"; the full command
    # is shown only by e.
mcp_table(dir: str, transcript: str | None = None, states=None)
        -> list[(name, origin, auth, last_session)]
    # MCP servers for dir: those of the plugins on in dir ("plugin <name>";
    # name "<plugin>:<server>", or the server when it is the plugin's name),
    # then project_mcp_entries ("local (~/.claude.json)", "project (.mcp.json)"
    # with ", not approved" / ", approval unk", "user (~/.claude.json)"), then
    # names known only from transcript (default: the newest of dir):
    # "claude.ai connector" or "seen in session". auth: "needs auth (flagged
    # <date>)" from mcp_auth_cache (key "plugin:<plugin>:<server>" or the
    # name), "·", or "unk" when the cache is unreadable. last_session:
    # "failed" / "pending" (mcp_status), "loaded" (mcp_instruction_names or a
    # listed tool), else "unk" (no record is not "not loaded").
    # Then names in disabledMcpServers of dir that no row has ("plugin <p>"
    # for "plugin:<p>:<server>", "claude.ai connector", else "turned off
    # here"; last session "unk").
mcp_switch_name(row) -> str | None
    # the name Claude Code keeps in ~/.claude.json projects[dir].
    # disabledMcpServers for a mcp_table row: "plugin:<plugin>:<server>" for
    # a plugin's server, else the row's name; None for an unreadable entry.
mcp_json(row) -> dict
    # a mcp_table row as the JSON object of cck mcp --json (name, from, auth,
    # auth_flagged: date | null | "unknown", last_session).
context_table(session) -> list[(kind, source, chars, now_chars | None)] | UNKNOWN
    # context_parts of a Session (or transcript path), largest first;
    # now_chars (CLAUDE.md only) = text_chars of the file today. [] without
    # a transcript.
context_changed(row) -> bool
    # a CLAUDE.md row whose file length now differs from the recorded one.
context_total(rows) -> (int, int)
    # (sum of known chars, number of unknown sizes).
context_json(row) -> dict
    # a context_table row as cck context --json (kind, source, chars,
    # file_now, changed).
context_start(dir: str, refresh: bool = False, allow_untrusted: bool = False)
        -> ContextStart | UNKNOWN | NOT_TRUSTED
    # sources.context_start as a ContextStart: categories, MCP servers
    # (McpTokens, named as Claude Code's init record names them, most
    # tokens first; at_start UNKNOWN unless loaded_tools knows the split),
    # skills, agents, not_listed (servers with no tools in /context).
loaded_tools(data: dict) -> dict[str, bool] | UNKNOWN
    # which MCP tools of a parsed /context load at the start: /context
    # gives only the loaded and deferred totals, so this is the one set of
    # tools whose tokens add up to the loaded total; UNKNOWN when several
    # or none do, the numbers are rounded, or the search is too large
    # (SPLIT_LIMIT). All loaded / all deferred when one total is 0.
context_plugin(c: ContextStart, name: str) -> dict | None
    # {"skills", "agents", "mcp_start", "mcp_all", "start"} of a plugin
    # (start = skills + agents + MCP tools at start, UNKNOWN when the
    # split is not known); None when /context lists nothing of it.
context_skill_tokens(c, skill: Skill) -> int | None
    # a skill's listing tokens in /context (account skills also by bare
    # name), None when not listed.
context_server(c, row) -> McpTokens | None
    # the McpTokens of a mcp_table row (plugin servers by
    # "plugin_<plugin>_<server>", others by mcp_tool_prefix(name)).
context_category(c, name) -> (tokens, kind) | None
mcp_with_context(rows, c) -> list
    # mcp_table rows plus the servers /context names that no row is
    # ("claude.ai connector" / "seen by /context", last session "unk").
context_start_json(c) -> dict          # cck context-start --json
fmt_k(n) -> str                        # '812', '7.6k', '400k', '1.2M', 'unk'
session_token_parts(transcript) -> dict | UNKNOWN
    # what a session's transcript recorded for token_usage: skills
    # (loaded_skills), agents (loaded_agents), mcp (session_mcp_tools),
    # instructions (mcp_instruction_names), claude_md [(path, chars, now)].
token_usage(dir, ctx, session=None, parts=None) -> TokenUsage
    # TOOLS -> Token usage: one TokenRow per skill, MCP server (its tools as
    # children), agent, CLAUDE.md and system category, from the folder's
    # /context (ctx); session mode marks loaded / not loaded / when used /
    # changed from parts; estimates (~, CHARS_PER_TOKEN) only for items the
    # session had that /context does not list. Most tokens first, rows
    # without a number last (sort_token_rows).
remote_token_usage(dir, ctx, sess, entry, prev=None) -> TokenUsage
    # mode "remote": a running remote-control session (sess: remote.public
    # form): the folder's rows plus claude-code-remote (each tool
    # pre-approved / not pre-approved / denied), the "Remote-control prompt"
    # (its appended system prompt) and claude-artifacts (not measurable).
    # entry: remote.measure's result ({"why"} when not measured, None while
    # measuring); prev: the measurement before (before / after note).
sort_token_rows(rows) -> rows          # by at start + when used, unknown last
token_total(row) -> int | None
estimate_tokens(chars) -> int | None
token_usage_json(u) -> dict            # cck tokens --json
inventory(dir, ctx, session=None, **known) -> Inventory
    # the right pane's drill-down tree (cck/inventory.py build): top-level
    # Node groups Needs attention (only when not empty), MCP servers,
    # Skills, Agents, CLAUDE.md, System (incl. Autocompact buffer and, in a
    # session, hook injections), Hooks, Plugins; kind -> owner -> item,
    # every level by tokens (most first, no number last). known: states,
    # expected, detail, usage, parts, mcp, hooks, injections, now (passed in
    # so nothing runs twice). cck inventory [--dir D | --session NAME] [--json].
find_transcript(session_id: str) -> str | None
    # the transcript of a session id or unique id prefix, in any project.
prefetch_tokens(states) -> None
    # "plugin details" for every installed plugin of states, concurrently.
cached_tokens(state: PluginState) -> (bool, int | NA | UNKNOWN)
    # (known, tokens) from fetched or disk-cached details; never runs claude.
to_json(obj) -> object                # same as model.to_jsonable

cck/disk.py -- disk usage of Claude Code data, and the TUI's x delete.
----------------------------------------------------------------------
DiskItem(id, kind, label, path, size, deletable, why_not, detail, note, parts)
    # kind "version" | "plugin-cache" | "project" | "other"; size bytes |
    # UNKNOWN | None (not computed yet); why_not says why a row is kept
    # (see the disk module docstring); note "folder gone"; parts: the paths
    # whose sizes add up to size (a project: projects/<encoded> plus
    # file-history/<session id> of its sessions).
items(sizes: bool = True, sessions=None) -> list[DiskItem]
    # Claude Code versions, plugin cache version dirs, one row per
    # projects/<encoded> dir, then the rest of ~/.claude ("other", never
    # deletable). Kept conservatively: the version ~/.local/bin/claude points
    # to and the newest one, versions of running sessions, projects with a
    # running session at or under their path (everything, when the session
    # list cannot be read), projects with another project under their path
    # (claude purge would take it too), installed or in-use (.in_use/ live
    # pid) plugin versions, projects whose path is unknown. sizes False leaves size None for the TUI's background jobs.
item_size(item) -> int | UNKNOWN; sort_items(items, by="size"|"name", sizes=None)
    # size: largest first, unknown and not computed last; name: by label.
total(items, sizes=None) -> (int, int); fmt_size(n) -> str; note_text(item) -> str
    # (known bytes, items not known); "364 MB" / "1.1 GB" / "unk" / "…".
plan_delete(item, size=None) -> list[str]
    # the confirmation lines: "delete file ~/.local/share/claude/versions/
    # 2.1.330 (364 MB)", "delete directory ...", "claude purge <path>:
    # transcripts, tasks, file history, memory/ (3 files)" and its prompts
    # in ~/.claude/history.jsonl.
delete(item_id: str) -> (bool, str)
    # lists the items again; a row kept by now -> (False, "in use now,
    # nothing deleted") or (False, "kept (<why>), nothing deleted"); else
    # deletes it (version: os.remove; plugin-cache: shutil.rmtree; project:
    # sources.purge_project) once unsafe_reason(item) is None.
unsafe_reason(item) -> str | None
    # None when item.path is a real file/dir (no symlink in it below the
    # root, the parents included) whose realpath is
    # versions/<ver>, plugins/cache/<mkt>/<plugin>/<ver>, or (a project)
    # has a real projects/<encoded> dir; else why not.
memory_files(path) -> int | UNKNOWN   # files in projects/<encoded>/memory/

cck/cli.py  -- main(argv: list[str] | None = None) -> int
    # subcommands: overview [--dir DIR] [--json], sessions [--json],
    # unused [--dir DIR] [--json] (plugins on but never used),
    # hooks [--dir DIR] [--session ID] [--json] (hooks in effect, runs),
    # mcp [--dir DIR] [--json] (MCP servers: where from, auth, last session),
    # disk [--sort size|name] [--json] (disk usage; lists only, the
    # TUI's x deletes),
    # context SESSION [--json] (a session's context at the start, by size
    # in characters; never the text),
    # context-start [--dir DIR] [--refresh] [--allow-untrusted] [--json]
    # (what a new session in DIR holds at the start, in tokens, from
    # Claude Code's /context; exit 1 when unknown or not measured because
    # the folder is not trusted: --allow-untrusted runs it anyway),
    # explain NAME [--dir DIR] [--json], search QUERY... [--dir DIR] [--json]
    # (unquoted words are joined into one query);
    # no subcommand -> TUI ([--dir DIR] start directory).
cck/tui.py  -- run(start_dir: str) -> int   (curses, English only)
"""

from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, Optional


# ---------------------------------------------------------------- sentinels

class _Sentinel:
    """Singleton marker. Falsy; survives copy/deepcopy as itself."""

    __slots__ = ("_name", "text", "json")

    def __init__(self, name, text, json_value):
        self._name = name
        self.text = text
        self.json = json_value

    def __repr__(self):
        return self._name

    def __str__(self):
        return self.text

    def __bool__(self):
        return False

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    def __reduce__(self):
        return self._name


UNKNOWN = _Sentinel("UNKNOWN", "unknown", "unknown")
# Context at start not measured: "claude -p" never asks whether to trust a
# folder, so cck does not run /context on its own where the folder has
# project settings (.mcp.json, .claude/settings*.json) and neither it nor
# a folder above it was trusted in Claude Code (sources.context_trust).
NOT_TRUSTED = _Sentinel("NOT_TRUSTED", "not measured: folder not trusted",
                        "not measured: folder not trusted")
NA = _Sentinel("NA", "·", "n/a")
# A skill with no skillUsage entry although skillUsage was read: skillUsage
# only lists skills that were invoked. Not 0 (cck cannot tell that it was
# never used), and not UNKNOWN (the file was read).
NONE_RECORDED = _Sentinel("NONE_RECORDED", "none", "none")
UNKNOWN_SHORT = "unk"


# ---------------------------------------------------------------- constants

LAYER_USER = "user"
LAYER_PROJECT = "project"
LAYER_LOCAL = "local"
LAYER_ACCOUNT = "account"
LAYER_BUILTIN = "builtin"
LAYER_SKILLS = "skills"
LAYER_BUNDLED = "bundled"   # skill compiled into the Claude Code executable
LAYER_PROJECT_SKILLS = "project-skills"       # <dir>/.claude/skills/*/SKILL.md
LAYER_USER_COMMANDS = "user-commands"         # ~/.claude/commands/*.md
LAYER_PROJECT_COMMANDS = "project-commands"   # <dir>/.claude/commands/*.md
LAYER_USER_AGENTS = "user-agents"             # ~/.claude/agents/*.md
LAYER_PROJECT_AGENTS = "project-agents"       # <dir>/.claude/agents/*.md
SETTINGS_LAYERS = (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL)

SRC_ABBR = {
    LAYER_USER: "user",
    LAYER_PROJECT: "proj",
    LAYER_LOCAL: "locl",
    LAYER_ACCOUNT: "acct",
    LAYER_BUILTIN: "bltn",
    LAYER_SKILLS: "skls",
    LAYER_BUNDLED: "bndl",
    LAYER_PROJECT_SKILLS: "pskl",
    LAYER_USER_COMMANDS: "ucmd",
    LAYER_PROJECT_COMMANDS: "pcmd",
    LAYER_USER_AGENTS: "uagt",
    LAYER_PROJECT_AGENTS: "pagt",
}

MARK_GLOBAL = "G"      # on in user layer, on here
MARK_PROJECT = "P"     # off in user layer, on only here
MARK_OFF_HERE = "x"    # on in user layer, turned off here
MARK_OFF = " "         # off
MARK_READONLY = "="    # synced or builtin, on; cck cannot toggle it
MARK_READONLY_OFF = "-"  # synced or builtin, off (settings may still decide it)
MARK_MISSING = "!"     # named in enabledPlugins but not installed

DIFF_ADD = "+"         # a restart would add it
DIFF_REMOVE = "-"      # a restart would drop it
DIFF_UNEXPLAINED = "?"  # loaded but no known source

# Values that remove a skill from skill_listing (observed in 2.1.337: the model
# cannot invoke a user-invocable-only skill, so it is not listed either).
SKILL_OVERRIDE_HIDDEN = ("off", "user-invocable-only")

# Plugin.latest_status values.
LATEST_CURRENT = "current"      # installed == latest in the local marketplace copy
LATEST_OUTDATED = "outdated"    # the local marketplace copy has a newer version
LATEST_DIFFERENT = "different"  # differs, but cannot tell which is newer

# Bundled-skill evidence (Bundled.evidence).
EVIDENCE_DESC = "desc"   # description found in the executable (see sources._scan)
EVIDENCE_NAME = "name"   # only the quoted name or a short description: probably bundled

BUILTIN_SUFFIX = "@builtin"
SYNCED_SCOPE = "synced"
SYNCED_SKILL_PREFIX = "anthropic-skills"  # observed in skill_listing names

ALLOWED_CLAUDE_COMMANDS = (
    ("plugin", "list", "--json"),
    ("plugin", "details", "<name>"),  # exactly one name argument
    ("agents", "--json"),
    # Claude Code's own /context, printed without a model call and without
    # saving a session (sources.context_start; see CONTEXT_START_ARGS).
    # All hooks off (--settings): a project's hooks never run from cck.
    ("-p", "--no-session-persistence", "--output-format", "stream-json", "--verbose",
     "--settings", '{"disableAllHooks": true}', "/context"),
    # The same /context with only the MCP servers of a running remote-control
    # session's own --mcp-config, with and without its appended system prompt
    # (remote.measure; read-only: claude only reads these files). A
    # "<bridge-file>" is an absolute path under ~/.claude/bridge-spawn/.
    # --mcp-config takes several values, so another option must follow it
    # (else it would read "/context" as a second config: measured 2026-12-09).
    ("-p", "--no-session-persistence", "--output-format", "stream-json", "--verbose",
     "--strict-mcp-config", "--mcp-config", "<bridge-file>",
     "--settings", '{"disableAllHooks": true}', "/context"),
    ("-p", "--no-session-persistence", "--output-format", "stream-json", "--verbose",
     "--strict-mcp-config", "--mcp-config", "<bridge-file>",
     "--append-system-prompt-file", "<bridge-file>",
     "--settings", '{"disableAllHooks": true}', "/context"),
)


# ---------------------------------------------------------------- raw data

@dataclass
class SettingsLayer:
    layer: str                     # LAYER_USER / LAYER_PROJECT / LAYER_LOCAL
    path: str
    exists: bool
    data: Any = None               # parsed dict, None if missing, UNKNOWN if broken
    enabled_plugins: Any = field(default_factory=dict)   # dict[str,bool] | UNKNOWN
    skill_overrides: Any = field(default_factory=dict)   # dict[str,str] | UNKNOWN
    same_as_user: bool = False     # project layer of the home directory


@dataclass
class Usage:
    count: Any = UNKNOWN           # int | UNKNOWN
    last_used_ms: Any = UNKNOWN    # int (epoch ms) | UNKNOWN
    last: Any = UNKNOWN            # lastUsedAt as an ISO time ("...Z") | UNKNOWN; for
                                   # a plugin never used this is its install time


@dataclass
class Plugin:
    id: str                        # "name@marketplace", e.g. "superpowers@claude-plugins-official"
    name: str                      # "superpowers"
    marketplace: str               # "claude-plugins-official", "synced", "builtin"
    version: Any = UNKNOWN         # str | UNKNOWN (builtin reports "unknown")
    scope: Any = UNKNOWN           # "user" | "project" | "local" | "synced" | UNKNOWN
    install_path: Optional[str] = None
    enabled: Any = UNKNOWN         # bool from plugin list | UNKNOWN; the list runs in
                                   # resolve.LIST_CWD ("/") for most directories, so
                                   # this is the value there; the directory's state is
                                   # PluginState.effective
    installed: Any = True          # bool | UNKNOWN: False if only seen in
                                   # enabledPlugins; UNKNOWN if plugin list failed
    builtin: bool = False
    synced: bool = False
    description: str = ""
    latest: Any = UNKNOWN          # str | UNKNOWN | NA (from the local marketplace copy)
    latest_status: Any = UNKNOWN   # LATEST_* | UNKNOWN | NA
    latest_note: str = ""          # English: basis, confidence or why unknown
    index_updated: Any = UNKNOWN   # marketplace index lastUpdated str | UNKNOWN | NA
    mcp_servers: list = field(default_factory=list)   # server names


@dataclass
class Skill:
    name: str                      # full name as in skill_listing: "superpowers:brainstorming",
                                   # "vercel-react-best-practices", "anthropic-skills:docs"
    short: str                     # part after ":" (or name itself)
    description: str = ""
    source: str = LAYER_SKILLS     # one of the LAYER_* constants
    plugin_id: Optional[str] = None
    path: Optional[str] = None     # SKILL.md path
    override: Any = None           # skillOverrides value in effect, None if unset
    override_ignored: Any = None   # value set but ignored (plugin skills), else None
    off_by: Any = None             # bundled skills: settings layer whose
                                   # disableBundledSkills is true, UNKNOWN when
                                   # that value cannot be read or is not a
                                   # boolean, else None
    seen_in: Any = None            # bundled skills not loaded by the newest
                                   # transcript of the directory shown:
                                   # {"version": ..., "dir": ...} of the
                                   # transcript that loaded it, and "why":
                                   # "no session" (none here), "unreadable"
                                   # or "not loaded"; else None
    shadowed_by: Any = None        # LAYER_* of a skill or command with the same
                                   # bare name that takes precedence, else None
    usage: Any = field(default_factory=Usage)   # from skillUsage; count NONE_RECORDED
                                   # when skillUsage was read but has no entry,
                                   # UNKNOWN when it could not be read


@dataclass
class PluginDetails:
    name: str
    version: Any = UNKNOWN
    skills: Any = UNKNOWN          # list[str] | UNKNOWN
    always_on_tokens: Any = UNKNOWN  # int | UNKNOWN | NA (NA when no model context, e.g. LSP only)
    per_component: dict = field(default_factory=dict)  # name -> (always_on, on_invoke) strings
    lsp_servers: Any = UNKNOWN     # int | UNKNOWN
    mcp_servers: Any = UNKNOWN     # int | UNKNOWN
    hooks: Any = UNKNOWN           # int | UNKNOWN


@dataclass
class Bundled:
    """A loaded bare skill name found in the Claude Code executable."""
    name: str
    evidence: str                  # EVIDENCE_DESC | EVIDENCE_NAME
    version: Any = UNKNOWN         # Claude Code version of the executable searched
    exe: str = ""                  # executable path searched
    session_version: Any = None    # version the session ran, when a different
                                   # executable had to be searched; else None
    found_in: Any = None           # version whose program file had it, when the
                                   # searched executable did not (cached result of
                                   # another version: sources.bundled_elsewhere)


@dataclass
class MarketplaceInfo:
    """Local copy of a plugin marketplace (known_marketplaces.json entry)."""
    name: str
    location: Any = UNKNOWN        # installLocation str | UNKNOWN
    present: bool = False          # installLocation is a readable directory
    fresh: Any = UNKNOWN           # ISO time the copy was last refreshed | UNKNOWN
    commit: Any = UNKNOWN          # 40-hex commit of the copy | UNKNOWN
    index: Any = UNKNOWN           # parsed .claude-plugin/marketplace.json | UNKNOWN


@dataclass
class McpStatus:
    pending: Any = field(default_factory=list)   # list[str] | UNKNOWN (no record has the key)
    failed: Any = field(default_factory=list)    # list[str] | UNKNOWN


@dataclass
class Hook:
    """One configured hook command (resolve.hook_table)."""
    event: Any                     # "SessionStart", "Stop", ... | UNKNOWN (file unreadable)
    matcher: Any = "*"             # as written; "*" when absent | UNKNOWN
    command: Any = ""              # as written (${CLAUDE_PLUGIN_ROOT} not expanded);
                                   # "" for a hook that is not a command | UNKNOWN
    src: Any = UNKNOWN             # settings layer: the file's (settings hooks) or the
                                   # one deciding the plugin (plugin hooks) | UNKNOWN
    origin: str = ""               # plugin name, or the settings file name
                                   # ("settings.json", "settings.local.json")
    type: str = "command"          # the hook's "type" ("command", "prompt", ...)
    cond: str = ""                 # the hook's "if" condition, e.g. "Bash(git*commit*)"
    path: Optional[str] = None     # the file it is configured in


@dataclass
class Project:
    path: str
    encoded: str
    exists: bool
    is_home: bool = False
    in_claude_json: bool = False
    has_transcripts: bool = False


# ---------------------------------------------------------------- resolved data

@dataclass
class LayerReason:
    layer: str                     # LAYER_* constant
    path: Optional[str]            # file consulted, None for non-file layers
    value: Any                     # True / False / override string / None (not set) / UNKNOWN
    note: str = ""                 # English sentence for this layer
    key: str = ""                  # setting looked up, e.g. "enabledPlugins[x@m]"
    decides: bool = False          # this row decides the result


@dataclass
class PluginState:
    plugin: Plugin
    mark: Any                      # one of the MARK_* constants | UNKNOWN
    src: Any                       # deciding LAYER_* | UNKNOWN
    layers: list = field(default_factory=list)       # list[LayerReason], user/project/local
    usage: Usage = field(default_factory=Usage)
    tokens: Any = UNKNOWN          # int | UNKNOWN | NA
    skills: Any = field(default_factory=list)        # list[Skill] | UNKNOWN
    effective: Any = UNKNOWN       # bool | UNKNOWN
    configured: Any = None         # on/off the deciding layer sets (bool | UNKNOWN |
                                   # None), also for plugins that are not installed


@dataclass
class ExpectedSkills:
    cwd: str
    skills: list = field(default_factory=list)       # list[Skill] expected to load
    excluded: list = field(default_factory=list)     # list[Skill] hidden by skillOverrides
                                                     # (off / user-invocable-only)
    unknown_plugins: list = field(default_factory=list)  # plugin ids whose skills are UNKNOWN


@dataclass
class SkillDiff:
    name: str
    kind: str                      # DIFF_ADD / DIFF_REMOVE / DIFF_UNEXPLAINED
    src: Any = UNKNOWN             # LAYER_* | UNKNOWN
    reason: str = ""               # English sentence
    status: str = ""               # short code for the status column (resolve.STATUS_TEXT)
    item: str = "skill"            # "skill" | "agent" (agent_listing_delta type)


@dataclass
class NotCompared:
    """A name that the diff could not judge, and why: a loaded name from an
    unknown source, or an expected built-in / account-synced plugin skill
    that this session may never load."""
    name: str
    reason: str = ""               # English sentence
    status: str = ""               # short code for the status column (resolve.STATUS_TEXT)
    item: str = "skill"            # "skill" | "agent"


@dataclass
class Session:
    session_id: str
    short_id: str                  # first 8 chars
    cwd: str
    name: Any = UNKNOWN            # the name shown for it (resolve.pick_session_name)
                                   # | None (untitled) | UNKNOWN
    name_source: Any = None        # "custom-title" | "live" | "agent-name" |
                                   # "ai-title" | None
    kind: Any = UNKNOWN            # "interactive" | "background" | UNKNOWN
    state: Any = UNKNOWN           # idle / busy / waiting / blocked | UNKNOWN
    waiting_for: Any = NA
    version: Any = UNKNOWN         # Claude Code version (sessions/<pid>.json)
    tmux: Any = NA                 # "0:@0.%0" | NA | UNKNOWN
    pid: Any = NA
    proc_start: Any = NA
    started_at_ms: Any = UNKNOWN
    updated_at_ms: Any = UNKNOWN
    transcript: Optional[str] = None
    pending: Any = UNKNOWN         # dict {"+": n, "-": n, "?": n} | UNKNOWN
    pending_agents: Any = None     # dict {"+": n, "-": n}: the agents among the
                                   # pending counts (the rest are skills) | None
    reloaded_at: Optional[str] = None  # ISO time of the last /reload-plugins after
                                   # the last full skill_listing, or None
    label: Optional[str] = None    # what the screen calls it (resolve.label_sessions):
                                   # its name, made unique within the list, or
                                   # "untitled · <folder> · started <when>"; None: not set
    label_short: Optional[str] = None  # the same for narrow places


@dataclass
class SessionDetail:
    session: Session
    loaded: Any = UNKNOWN          # list[str] | UNKNOWN
    expected: Any = UNKNOWN        # ExpectedSkills | UNKNOWN
    diffs: Any = UNKNOWN           # list[SkillDiff] | UNKNOWN
    mcp: Any = UNKNOWN             # McpStatus | UNKNOWN
    bundled: dict = field(default_factory=dict)      # name -> Bundled
    not_compared: list = field(default_factory=list)  # list[NotCompared]
    tree: list = field(default_factory=list)  # list[TreeNode] (resolve.session_tree)
    reloaded_at: Optional[str] = None  # as Session.reloaded_at: /reload-plugins does
                                   # not re-list skills, so the diff stays
    invoked: Any = UNKNOWN         # sorted list[str] of skills the session ran
                                   # (sources.invoked_skills) | UNKNOWN
    agents: Any = UNKNOWN          # sorted list[str] of agent types the session
                                   # lists (sources.loaded_agents) | UNKNOWN
    builtin_agents: list = field(default_factory=list)  # the built-in ones among them


@dataclass
class TreeNode:
    """A node of the session tree: a group, a plugin, a skill directory or
    a skill (leaf). The NEEDS ATTENTION group holds the same leaf objects
    as the groups below it."""
    key: str                       # unique in a tree: "group:<name>", "plugin:<id>",
                                   # "dir:<layer>", "skill:<name>", "agent:<type>", "hook:<n>",
                                   # "ctx:<n>"
    kind: str                      # "group" | "plugin" | "dir" | "skill" | "agent" |
                                   # "hook" | "ctx"
    title: str                     # group title, plugin name, directory path or
                                   # full skill name
    short: str = ""                # shorter title for narrow panes (or "")
    src: Any = None                # LAYER_* | UNKNOWN | None
    children: list = field(default_factory=list)   # list[TreeNode]
    loaded: int = 0                # leaves below with act "yes"
    expected: int = 0              # leaves below with exp "yes" or "unk" (n/c)
    agents_loaded: Optional[int] = None    # agent leaves below with act "yes";
    agents_expected: Optional[int] = None  # ... with exp "yes" / "unk"; None
                                   # when there is no agent leaf below
                                   # (loaded / expected count skills only)
    mark: Any = None               # plugin: MARK_* | UNKNOWN | None
    version: Any = None            # plugin: installed version | UNKNOWN | None
    diff: str = ""                 # skill or agent: "+", "-", "?", "n/c" or ""
    used: bool = False             # skill: in the session's invoked_skills records
    act: str = ""                  # skill: loaded now: "yes" | "no" | "unk"
    exp: str = ""                  # skill: expected from settings: "yes" | "no" | "unk"
    status: str = ""               # skill: short code (resolve.STATUS_TEXT) or ""
    reason: str = ""               # skill: English sentence (explain overlay)
    description: str = ""          # what it does (resolve.skill_description)
    hook: Any = None               # hook leaf (kind "hook", TUI only): a
                                   # resolve.hook_table row
    context: Any = None            # context leaf (kind "ctx", TUI only): a
                                   # resolve.context_table row


@dataclass
class Explanation:
    name: str
    dir: str
    kind: str                      # "plugin" | "skill" | "group" (anthropic-skills) | "unknown"
    effective: Any = UNKNOWN       # bool | UNKNOWN
    decided_by: Any = UNKNOWN      # LAYER_* | UNKNOWN
    layers: list = field(default_factory=list)       # list[LayerReason]
    summary: str = ""              # one English line


@dataclass
class SearchHit:
    state: Optional[PluginState]   # owning plugin; None for user / synced skills
    plugin_matched: bool = False
    skills: list = field(default_factory=list)       # matching list[Skill]


@dataclass
class McpTokens:
    """One MCP server's tools in Claude Code's /context (resolve.context_start)."""
    name: str                      # the init record's name ("claude.ai Notion",
                                   # "plugin:context7:context7"), else prefix
    prefix: str                    # server part of its tool names ("claude_ai_Notion")
    plugin: Optional[str] = None   # plugin name of a "plugin:<p>:<server>" server
    status: Any = UNKNOWN          # init status ("connected", "pending") | UNKNOWN
    at_start: Any = UNKNOWN        # tokens of its tools loaded at the start | UNKNOWN
                                   # (which tools load is not known)
    all_tools: int = 0             # tokens of all its tools (deferred ones included)
    tools: list = field(default_factory=list)   # [(short name, tokens, loaded at
                                   # start: True | False | UNKNOWN)]


@dataclass
class ContextStart:
    """What a new session in dir holds at the start, from /context."""
    dir: str
    total: int                     # tokens used at the start
    max: int                       # context window
    model: Any = None              # str | None
    exact: bool = True             # False: parsed from rounded markdown numbers
    categories: list = field(default_factory=list)   # [(name, tokens, kind)], kind
                                   # used | deferred (loaded when used) | free | buffer
    servers: list = field(default_factory=list)      # [McpTokens], most tokens first
    skills: list = field(default_factory=list)       # [{"name", "source", "plugin", "tokens"}]
    agents: list = field(default_factory=list)       # [{"name", "source", "tokens"}]
    memory_files: list = field(default_factory=list)  # [{"name", "tokens"}]
    split_known: bool = False      # which MCP tools load at the start is known
    not_listed: list = field(default_factory=list)   # [(server name, status)] Claude
                                   # Code listed with no tools in /context
    measured_at: Any = UNKNOWN     # ISO time of the run
    cached: bool = False           # read from ~/.cache/cck/context
    skipped: int = 0               # rows /context printed that could not be read


@dataclass
class TokenRow:
    """One item of TOOLS -> Token usage (resolve.token_usage)."""
    key: str                       # unique: "<kind>:<name>"
    item: str                      # skill / server / tool / agent name, CLAUDE.md path,
                                   # or a /context category ("System prompt")
    kind: str                      # skill | MCP | MCP tool | agent | CLAUDE.md | system
    at_start: Any = None           # tokens in context from the start | None (none or
                                   # not measured: state and detail say which)
    when_used: Any = None          # tokens added only when it is used | None
    estimate: bool = False         # the numbers are estimated from characters (~)
    state: str = ""                # one word or two (resolve.TOKEN_STATES)
    detail: str = ""               # one English sentence: why this state, where from
    loaded: Any = None             # session mode: True (the session has it) | False |
                                   # None (project mode, or not recorded)
    children: list = field(default_factory=list)   # [TokenRow]: an MCP server's tools


@dataclass
class TokenUsage:
    """Everything that takes context in a project, or in one session."""
    mode: str                      # "project" | "session" | "remote" (a running
                                   # remote-control session: its folder + remote rows)
    dir: str
    context: Any = UNKNOWN         # the folder's ContextStart | NOT_TRUSTED | UNKNOWN
    session_id: Optional[str] = None
    transcript: Optional[str] = None
    recorded: bool = False         # session: its transcript recorded what it loaded
    rows: list = field(default_factory=list)       # [TokenRow], most tokens first,
                                   # those without a number last
    notes: list = field(default_factory=list)      # English sentences (e page, CLI)
    remote: Any = None             # remote mode: {"session": remote.public(...),
                                   # "entry": measurement | {"why"} | None (measuring),
                                   # "previous": the measurement before | None}


@dataclass
class Node:
    """One row of the right pane's drill-down (resolve.inventory): a kind
    (top-level group), an owner (plugin, skill directory, MCP server) or an
    item (skill, tool, agent, file, hook...). Every level is sorted by
    tokens, most first, rows without a number last; at the top the
    "Needs attention" group comes first. That group holds the same node
    objects as the groups below it."""
    key: str                       # unique in an inventory, path-like: "mcp",
                                   # "mcp/claude.ai Notion", "mcp/claude.ai Notion/notion-search"
    name: str                      # what the name column shows (full; the TUI may shorten)
    kind: str                      # "group" (top level) | "plugin" | "source" (a skill
                                   # directory, bundled, account sync) | "server" | "tool" |
                                   # "skill" | "agent" | "file" | "system" | "buffer" |
                                   # "injection" | "hook" | "part" (a Conversation
                                   # child) | "turn" | "compact" | "result"
    group: str                     # top-level group id: "attention" | "mcp" | "skills" |
                                   # "agents" | "claude-md" | "system" | "hooks" |
                                   # "plugins" | "conversation"
    state: str = ""                # setting and actual in words ("on, loaded", "off here,
                                   # still loaded: restart"); never a bare "unk"
    state_short: str = ""          # narrow form (<= 10 columns), "" = use state
    tokens: Optional[int] = None   # what it takes (at_start + when_used where both are
                                   # known); None: no number (note says why)
    estimate: bool = False         # tokens estimated from characters (~)
    at_start: Optional[int] = None   # part in context from the start, when known
    when_used: Optional[int] = None  # part loaded only when used, when known
    reserved: bool = False         # tokens are kept free, not used (Autocompact
                                   # buffer): not added to its group's total
    note: str = ""                 # one short English phrase (note column)
    detail: str = ""               # English sentences for the e page
    attention: str = ""            # why it needs attention ("" = it does not)
    children: list = field(default_factory=list)   # [Node], sorted
    actions: tuple = ()            # keys that apply: "o", "O" (on/off), "e" (explain),
                                   # "m" (measure), "p" (profile), "t" (tmux)
    target: Any = None             # what o/O act on: a PluginState (plugins) or a
                                   # resolve.mcp_table row (MCP servers); else None
    switch_on: Optional[bool] = None   # MCP servers: True = on here, False = off here
                                   # (disabledMcpServers), None = not readable (o then
                                   # does not switch it); plugins use target
    ref: Any = None                # the source data, for the e page: TokenRow, TreeNode,
                                   # hook_table row, PluginState, Skill or dict
    link: Optional[str] = None     # key of a related node (a hook -> its System
                                   # injection row, and back)
    label: str = ""                # the name column when it is not "name (count of
                                   # children)": "Skills (75)" counts skills, not their
                                   # sources; "Conversation (42 turns)"


@dataclass
class Inventory:
    """The right pane for one project or session (resolve.inventory)."""
    mode: str                      # "project" | "session" | "remote"
    dir: str
    name: str                      # project path, or the session's name / short id
    session_id: Optional[str] = None
    transcript: Optional[str] = None
    used: Optional[int] = None     # context tokens: at the start (project) or now
                                   # (session: its last reply)
    max: Optional[int] = None      # context window (/context), None when not measured
    used_when: str = ""            # "at start" | "now"
    used_why: str = ""             # why used / max are None, in words
    max_why: str = ""              # why max is None although /context measured one
                                   # (session: another model or a larger window), short
    headline: str = ""             # line 3: the one thing that matters most
    headline_forms: list = field(default_factory=list)   # the same in fewer words,
                                   # shortest last, for a narrower pane
    warn: bool = False             # headline asks for action ("! " in warn color)
    nodes: list = field(default_factory=list)      # [Node] top-level groups, sorted
    notes: list = field(default_factory=list)      # English sentences (e page, CLI)
    usage: Any = None              # the TokenUsage it was built from


@dataclass
class Overview:
    dir: str
    is_home: bool
    states: list = field(default_factory=list)       # list[PluginState]
    summary: str = ""              # e.g. "2 user + 1 project on, 1 off here"
    plugin_list_ok: bool = True    # False when "claude plugin list" failed


# ---------------------------------------------------------------- JSON

def to_jsonable(obj):
    """Convert model objects into JSON-safe values.

    UNKNOWN -> "unknown", NA -> "n/a", dataclasses -> dicts (shallow field
    walk, no deepcopy), tuples/sets -> lists.
    """
    if isinstance(obj, _Sentinel):
        return obj.json
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]
    return obj
