"""Data model shared by every cck module.

Write exceptions: cck only reads, except for these (nothing else is ever written):

 1. Its own cache ~/.cache/cck/ (context/, remote/, backup/, bundled/, tui.json).
 2. Plugin on/off (TUI o / O): "claude plugin enable|disable <id> --scope S --json"
    (sources.set_plugin_enabled); cck never edits settings for it.
 3. Disk delete (TUI x, then y; disk.delete): an old version file (os.remove), an old
    plugin cache version dir (rmtree) or "claude purge <path> --yes" (purge_project;
    also memory/ and every project under path, so such projects are kept). Rows are
    listed again first; realpath depth/root checked; symlinks never followed.
 4. /context runs (sources.context_start, remote.measure): "claude -p
    --no-session-persistence ... /context" with all hooks off; no model call, no
    session saved. Only in a trusted folder or one without project settings, else
    after m + y or --allow-untrusted. Empty memory/ (and project) dirs it creates are
    removed with os.rmdir, also on quit (finish_context).
 5. MCP server on/off for one folder (cck/mcpswitch.py, o after y): edits only
    ~/.claude.json projects["<folder>"].disabledMcpServers. Guarded: backup, temp file
    + rename, size/mtime/inode check, read-back.
 6. Profiles (cck/profiles.py): ~/.config/cck/profiles/<name>.json; apply (p + y)
    merges into <folder>/.claude/settings.local.json with the guards of 5.
 7. Skill on/off for one folder (TUI o on a non-plugin skill, after y;
    profiles.set_skill_overrides): skillOverrides.<name> in that settings.local.json,
    guards of 6. A batch writes each file once: skills, then 5, then 2 per plugin.
 8. Plugin update (TUI u on a marketplace plugin, after y; sources.update_plugin):
    "claude plugin marketplace update <marketplace>", then "claude plugin update <id>
    --json" (never -y: a marketplace-declared command it would ask about fails it).

Never: "claude plugin install", or an update without u + y; any write under ~/.claude/bridge-spawn
(read only: /proc cmdline and cwd, file sizes, server/header names; never a url,
header value or session id); claude.ai account settings; messages to other sessions.
Private content (hook output, CLAUDE.md text, MCP instructions, skill content) is
reduced to names, counts, lengths and paths. What cannot be read or determined is
UNKNOWN ("unknown" / "unk"); what does not apply is NA (a middle dot). Never 0, "ok",
False or [] for an unknown value.

Public interfaces
=================
Paths are absolute strings; HOME is read from os.environ at call time.
"X | UNKNOWN": UNKNOWN on failure.

cck/sources.py -- raw collectors, no policy.
--------------------------------------------
home() -> str; claude_dir(); claude_json_path(); cache_dir()   # ~, ~/.claude, ...
claude_bin() -> str                    # $CCK_CLAUDE_BIN or "claude"
encode_path(path) -> str               # non-alphanumerics -> "-" (lossy)
tilde(path, home_dir=None) -> str     # home folder spelled "~"
read_json(path) -> object | None | UNKNOWN     # None if missing
parse_frontmatter(text) -> dict[str, str]      # top-level "key: value" only
read_settings_layers(dir) -> dict[str, SettingsLayer]   # user, project, local
run_claude(args, cwd=None, timeout=None) -> str | UNKNOWN
    # ValueError unless args match ALLOWED_CLAUDE_COMMANDS; timeout kills the group
set_plugin_enabled(plugin_id, on, scope, cwd) -> (bool, str)   # write exception 2
plugin_id_ok(plugin_id) -> bool        # set_plugin_enabled would accept it
same_files(a, b, max_bytes, hidden=False) -> bool | UNKNOWN   # same files, same bytes
account_source(install_path) -> (marketplace, kind) | None   # of a synced plugin
plugin_source_version(marketplace, name) -> (version, path) | None   # marketplaces, then code_dirs
config_path() -> str                   # ~/.config/cck/config.json
code_dirs() -> list[str]               # $CCK_CODE_DIRS or config "code_dirs"; [] if neither
purge_project(path) -> (bool, str)     # write exception 3
update_plugin(plugin_id, marketplace, scope=None, cwd=None) -> (bool, str)   # exception 8
context_start(dir, refresh=False, allow_untrusted=False, model=None)
    -> dict | UNKNOWN | NOT_TRUSTED
    # cached by context_fingerprint and model; runs only when trusted (see 4)
session_model(transcript_path) -> str | None   # the model of its last reply
git_root(dir) / project_key(dir)       # Claude Code keys project settings by the repository
root_local_settings(dir) -> str | None # the repository's settings.local.json, also read
model_ok(model) -> bool; context_args(model=None) -> list   # /context with --model
bridge_dir() -> str                    # ~/.claude/bridge-spawn (never written)
is_bridge_file(path) -> bool           # normalized absolute path under bridge_dir()
mcp_always_load(dir) -> set[str]       # servers with "alwaysLoad": true
session_mcp_tools(transcript_path) -> dict | UNKNOWN   # MCP tool names and sizes
context_trust(dir) -> dict             # {"trusted_by", "settings", "auto"}
parse_context_output(text) -> dict | UNKNOWN   # stream-json or markdown /context
parse_context_markdown(text) -> dict | UNKNOWN # rounded numbers: exact False
context_fingerprint(dir) -> str        # sha256 of what /context depends on
ui_prefs() -> dict; save_ui_prefs(prefs) -> None   # cache_dir()/tui.json
stop_running() -> None                 # SIGTERM every running claude
finish_context(wait=None) -> None      # after stop_running: clean /context dirs
plugin_list(cwd=None) -> list[Plugin] | UNKNOWN   # memoized per cwd
scoped_installs() -> bool              # some install not at user scope (or unreadable)
plugin_manifest(install_path) -> (str, list[str])  # description, MCP server names
plugin_details(name, version=None, builtin=None) -> PluginDetails | UNKNOWN  # cached
parse_plugin_details(name, text) -> PluginDetails
prefetch_plugin_details(requests) -> None   # concurrent, probe first
reset_memo() -> None                   # forget in-process memos
agents() -> list[dict] | UNKNOWN       # "claude agents --json"
own_pids(now=None) -> set[int]         # claude commands cck started (OWN_PID_KEEP)
session_files() -> dict[str, dict]     # sessionId -> sessions/<pid>.json
usage() -> dict[str, dict[str, Usage] | UNKNOWN]   # pluginUsage / skillUsage
plugin_skills(install_path, plugin_name) -> list[Skill] | UNKNOWN
user_skills() -> list[Skill] | UNKNOWN
project_skills(dir) -> list[Skill] | UNKNOWN   # [] in home
user_commands() / project_commands(dir) -> list[Skill] | UNKNOWN
synced_skills() -> list[Skill] | UNKNOWN       # "anthropic-skills:<name>"
synced_manifest() -> dict[str, dict] | UNKNOWN # name -> source, own, updated, ...
repo_checkout(text, near=None, only=None) -> (str, str) | None
    # owner/name named in text, checked out in code_dirs() or next to near (.git config only)
commits_since(repo, since) -> int | UNKNOWN    # "git rev-list --count"; memoized by HEAD
projects() -> list[Project]
transcript_path(cwd, session_id) -> str | None
transcript_started(path) -> int | UNKNOWN      # epoch ms
loaded_skills(transcript_path) -> list[str] | UNKNOWN   # last initial listing + deltas
parse_hooks(hooks) -> list[dict] | UNKNOWN
plugin_hooks(install_path) -> list[dict] | UNKNOWN
hook_events(transcript_path) -> list[dict] | UNKNOWN    # never stdout/stderr
mcp_status(transcript_path) -> McpStatus | UNKNOWN
mcp_auth_cache() -> dict[str, str | UNKNOWN] | UNKNOWN  # never .credentials.json
project_mcp_entries(dir) -> list[dict]  # [{"name", "scope", "approved"}]
disabled_mcp_servers(dir) -> set[str] | UNKNOWN   # write exception 5
mcp_instruction_names(transcript_path) -> set[str] | UNKNOWN
mcp_tool_servers(transcript_path) -> set[str] | UNKNOWN
mcp_tool_prefix(name) -> str
tool_uses(transcript_path, key=None) -> dict | UNKNOWN  # skill / mcp / agent use counts
sum_uses(total, more) -> total
transcript_origin(path, key=None) -> (cwd | None, start ms | None)
context_parts(transcript_path) -> list[dict] | UNKNOWN  # sizes only
text_chars(path) -> int | UNKNOWN
context_now(transcript_path) -> dict | None | UNKNOWN
hook_scan(transcript_path) -> (injections, run counts) | UNKNOWNs   # sizes only
conversation(transcript_path) -> dict | UNKNOWN   # turns, compacts, results; no text
tool_target(name, input) -> str; tool_short(name) -> str; tool_server(name) -> str
listing_descriptions(transcript_path) -> dict[str, str] | UNKNOWN
    # "- name: desc", "- name (alias): desc" or "- name" (name only)
listing_aliases(transcript_path) -> dict[str, str] | UNKNOWN
last_full_listing_time(transcript_path) -> float | None
last_record_time(transcript_path) -> float | None   # its last timestamped record
cleared_from(transcript_path) -> str | None   # the transcript a /clear started it from
iso_ms(ms) -> str | UNKNOWN
iso_time(iso) -> datetime | None    # aware (UTC when no zone)
invoked_skills(transcript_path) -> set[str] | UNKNOWN   # names only
transcript_titles(transcript_path) -> dict  # custom / agent / ai title
last_plugin_reload(transcript_path) -> str | None   # a refused one does not count
pending_schedules(transcript_path, since_s, now_s=None) -> list[str] | UNKNOWN
    # /loop wakeups and session-only cron jobs still to come (Claude Code shows idle)
plugin_agents(install_path); user_agents(); project_agents(dir) -> list[str] | UNKNOWN
loaded_agents(transcript_path) -> (set[str] | UNKNOWN, set[str])
recorded_cwd(transcript_dir) -> str | None
dir_size(path, limit_s=DIR_SIZE_LIMIT) -> int | UNKNOWN   # never a partial sum
live_pids_in(in_use_dir) -> set[int] | UNKNOWN
plugin_marks(pid, proc_start) -> dict[str, float]   # copy dir -> its .in_use/<pid> mtime
dir_transcripts(transcript_dir) -> list[str]
dir_transcript_stats(transcript_dir) -> list[(path, size, mtime_ns)]
latest_transcript(cwd) -> str | None
newest_transcripts(limit=30) -> list[str]
transcript_version(transcript_path) -> str | UNKNOWN
versions_dir() -> str
claude_executable(version) -> (path | None, version | UNKNOWN)
current_version() -> str | UNKNOWN
version_older(version, than) -> bool
transcript_project_dir(transcript) -> str | None
bundled_evidence(exe, entries) -> dict[str, str | None] | UNKNOWN
bundled_evidence_pairs(exe, pairs) -> dict[str, str | None] | UNKNOWN
bundled_elsewhere(names, exe=None) -> dict[str, tuple]   # other versions' cache
installed_records() -> dict[str, dict] | UNKNOWN
installed_plugins_path() -> str        # Claude Code rewrites it on a plugin update
marketplaces() -> dict[str, MarketplaceInfo] | UNKNOWN
plugin_json_version(dir) -> str | None | UNKNOWN

cck/resolve.py -- combines sources into model objects.
------------------------------------------------------
plugin_states(project_dir, with_tokens=True) -> list[PluginState]
expected_skills(cwd) -> ExpectedSkills
session_list() -> list[Session] | UNKNOWN      # fast, no diffs, no own_pids
session_details(sessions: list[Session] | None = None) -> list[SessionDetail] | UNKNOWN
session_tree(detail, ctx=None, agents=None) -> list[TreeNode]   # flat, with owners
leaf_group(leaf) -> str; bundled_title(detail) -> str
count_text(leaves) -> str
session_plugins(leaves, states) -> dict[str, dict]   # the plugins owning leaves
plugin_loads(session, states) -> dict[str, dict]   # {loaded, installed, stale} per plugin
short_version(v); loaded_version_text(load); plugin_update_text(name, load) -> str
plugin_loads_lines(detail, unknown=True) -> list[str]
skill_description(listed=None, frontmatter=None, plugin=None, bundled=None) -> str
sessions() -> list[Session] | UNKNOWN; session_diff(session) -> SessionDetail
explain(name, dir) -> Explanation      # plugin, skill or "anthropic-skills" group
search(query, dir) -> list[SearchHit]
    # whitespace-split terms, case and -_: ignored; an item matches when every
    # term appears in its name + description
filter_hits(query, states, groups) -> list[SearchHit]
query_terms(query) -> list[str]; matches(terms, *texts) -> bool
extra_skill_groups(states=None, project_dir=None) -> list   # see GROUP_SOURCES
prefetch_list(details=False) -> threading.Thread
prefetch_bundled() -> threading.Thread
bundled_text(b) -> str; elsewhere_text(b) -> str
compare_versions(installed, latest) -> LATEST_* | UNKNOWN
latest_version(p, mkts, recs) -> (latest, status, note)   # local copy only
account_update_steps(p) -> list[str]; account_update_text(p) -> str   # synced plugins
project_badge_plugins(dir) -> (on, off) | "settings unk"
pick_session_name(live, live_source, titles) -> (name, source) | (None, None)
label_sessions(sessions, home=None, now=None) -> sessions   # never a session id
session_display(session, short=False) -> str
transcript_session(transcript) -> Session
find_session(text) -> (transcript, None) | (None, why)
version_behind(version) -> str | None; version_text(version) -> str
version_update(version) -> str | None
shadow_text(src); seen_text(seen_in); seen_sentence(seen_in) -> str
stale_indexes(states) -> list; stale_text(stale) -> str
skill_label_parts(skill) -> list[(kind, text)]
overview(dir, with_tokens=True) -> Overview
unused_candidates(dir) -> list[PluginState]; unused_from_states(states)
unused_total(candidates) -> (int, int)
hook_table(dir, transcript=None, states=None) -> list[(Hook, fired, avg_ms, failed)]
unmatched_hook_runs(rows, events) -> (int, int)
matcher_text(hook) -> str; command_text(hook) -> str | UNKNOWN
hook_json(row) -> dict; short_command(command) -> str   # program name only
mcp_table(dir, transcript=None, states=None) -> list[(name, origin, auth, last_session)]
mcp_switch_name(row) -> str | None; mcp_json(row) -> dict
skill_switch_key(skill) -> str | None  # skillOverrides key; None for plugin skills
synced_alias(s, loaded, expected) -> str | None
skill_switch_blocker(skill) -> str | None   # why o cannot switch it
skill_switch_plan(skill, dir, on, layers=None) -> dict | None   # {key, value, how, layer}
context_table(session) -> list | UNKNOWN; context_changed(row) -> bool
context_total(rows) -> (int, int); context_json(row) -> dict
context_start(dir, refresh=False, allow_untrusted=False, model=None)
    -> ContextStart | UNKNOWN | NOT_TRUSTED
loaded_tools(data) -> dict[str, bool] | UNKNOWN   # which MCP tools load at start
context_plugin(c, name) -> dict | None; context_skill_tokens(c, skill) -> int | None
context_server(c, row) -> McpTokens | None; context_category(c, name)
mcp_row_prefix(row) -> str; skill_names(skill) -> list   # names /context may use
mcp_with_context(rows, c) -> list
context_start_json(c) -> dict; fmt_k(n) -> str
session_token_parts(transcript) -> dict | UNKNOWN
token_usage(dir, ctx, session=None, parts=None) -> TokenUsage
remote_token_usage(dir, ctx, sess, entry, prev=None) -> TokenUsage
deny_forms(deny) -> list[str]          # what p saves by denying {tool: tokens}
kept_text(entry, allowed=None) -> str; nothing_to_deny_text(entry, allowed=None) -> str
remote_off_lines(pid, cwd) -> list[(text, command | None)]   # settings that take
    # claude-code-remote or a remote.KEEP tool from a remote-control session
sort_token_rows(rows); token_total(row); estimate_tokens(chars); token_usage_json(u)
tool_usage(dir) -> dict                # transcript use counts, "here" and "all"
switch_now(switch_id, dir, scope=None) -> bool | None   # setting in the files now
plugin_switch(state) / node_switch(node) / switch_id(node) / switchable_nodes(inv)
switches(dir, inventory) -> SwitchList
inventory(dir, ctx, session=None, **known) -> Inventory   # plugins in .plugins
prefetch_tokens(states) -> None; cached_tokens(state) -> (bool, int | NA | UNKNOWN)
to_json(obj) -> object                 # model.to_jsonable

cck/disk.py: DiskItem, items(), item_size, sort_items, total, fmt_size, note_text,
plan_delete, delete(item_id) (write exception 3), unsafe_reason, memory_files.
cck/cli.py: main(argv=None) -> int; cck/tui.py: run(start_dir) -> int.
cck/remote.py: input_box(tmux, pid=None) / parse_input_box(screen) -> BOX_EMPTY | BOX_TEXT
| None; socket_of(pid) -> str | None (its tmux server's socket, if this user owns it).
LOSES {tool: (few words, "cannot ...")}: what a session loses without it (the only place
these words are); KEEP: tools never suggested for a deny; deniable / kept(entry, allowed=None)
-> {tool: tokens}; denying(tools, cwd)
-> [(settings file, rules, tools denied)]; is_remote(pid) -> bool;
loss_lines(tools, head), rule_loss_lines(rules), server_off_lines(), loss_forms(tools).
cck/restarts.py: Rules(only, unattended, idle_minutes); reasons, needed, hold, plan_all,
run (a Skip result: held back at the last check, not a failure).
cck/restartcmd.py: main(args, out, err=None, inp=None) -> int; wait(query, rules, out,
sleep=time.sleep) -> int (cck restart --wait: one run at a time, flock in cache_dir()).
cck/trigger.py: main(args, out, err=None, run=_run) -> int (cck trigger install|remove|
status: systemd user units in $XDG_CONFIG_HOME/systemd/user, first line MARK; never
overwrites or deletes a unit without it; remove leaves linger alone).
"""

from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, Optional


class _Sentinel:
    """Falsy singleton; copy/deepcopy/pickle return itself."""

    __slots__ = ("_name", "json", "text")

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

    def __reduce__(self):
        return self._name


UNKNOWN = _Sentinel("UNKNOWN", "unknown", "unknown")
_UNTRUSTED = "not measured: folder not trusted"
NOT_TRUSTED = _Sentinel("NOT_TRUSTED", _UNTRUSTED, _UNTRUSTED)
NA = _Sentinel("NA", "·", "n/a")
# skillUsage was read but lists no entry (only invoked skills appear): not 0, not UNKNOWN
NONE_RECORDED = _Sentinel("NONE_RECORDED", "none", "none")
UNKNOWN_SHORT = "unk"

LAYER_USER = "user"
LAYER_PROJECT = "project"
LAYER_LOCAL = "local"
LAYER_ACCOUNT = "account"
LAYER_BUILTIN = "builtin"
LAYER_SKILLS = "skills"
LAYER_BUNDLED = "bundled"   # compiled into the Claude Code executable
LAYER_PROJECT_SKILLS = "project-skills"
LAYER_USER_COMMANDS = "user-commands"
LAYER_PROJECT_COMMANDS = "project-commands"
LAYER_USER_AGENTS = "user-agents"
LAYER_PROJECT_AGENTS = "project-agents"
SETTINGS_LAYERS = (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL)

SRC_ABBR = {
    LAYER_USER: "user", LAYER_PROJECT: "proj", LAYER_LOCAL: "locl",
    LAYER_ACCOUNT: "acct", LAYER_BUILTIN: "bltn", LAYER_SKILLS: "skls",
    LAYER_BUNDLED: "bndl", LAYER_PROJECT_SKILLS: "pskl", LAYER_USER_COMMANDS: "ucmd",
    LAYER_PROJECT_COMMANDS: "pcmd", LAYER_USER_AGENTS: "uagt", LAYER_PROJECT_AGENTS: "pagt",
}

MARK_GLOBAL = "G"      # on in user layer, on here
MARK_PROJECT = "P"     # off in user layer, on only here
MARK_OFF_HERE = "x"    # on in user layer, turned off here
MARK_OFF = " "
MARK_READONLY = "="    # synced or builtin, on; cck cannot toggle it
MARK_READONLY_OFF = "-"  # synced or builtin, off
MARK_MISSING = "!"     # in enabledPlugins but not installed

DIFF_ADD = "+"         # a restart would add it
DIFF_REMOVE = "-"      # a restart would drop it
DIFF_UNEXPLAINED = "?"  # loaded but no known source

# skillOverrides values that drop a skill from skill_listing (2.1.337)
SKILL_OVERRIDE_HIDDEN = ("off", "user-invocable-only")

LATEST_CURRENT = "current"
LATEST_OUTDATED = "outdated"
LATEST_DIFFERENT = "different"  # differs, cannot tell which is newer

EVIDENCE_DESC = "desc"   # description found in the executable

BUILTIN_SUFFIX = "@builtin"
SYNCED_SCOPE = "synced"
# marketplace_kind of a synced plugin's .meta.json (seen in 2.1.346)
ACCOUNT_MARKETPLACE = "account_marketplace"
ACCOUNT_UPLOADS = "account_uploads"
SYNCED_SKILL_PREFIX = "anthropic-skills"

_CONTEXT = ("-p", "--no-session-persistence", "--output-format", "stream-json", "--verbose")
_NO_HOOKS = ("--settings", '{"disableAllHooks": true}', "/context")
_BRIDGE_MCP = ("--strict-mcp-config", "--mcp-config", "<bridge-file>")
ALLOWED_CLAUDE_COMMANDS = (
    ("plugin", "list", "--json"),
    ("plugin", "details", "<name>"),  # exactly one name argument
    ("agents", "--json"),
    ("--help",),   # which options take values (remote.resume_argv)
    _CONTEXT + _NO_HOOKS,
    _CONTEXT + ("--model", "<model>") + _NO_HOOKS,   # a session's model (sources.model_ok)
    # a remote-control session's own files ("<bridge-file>": a path under
    # ~/.claude/bridge-spawn/); --mcp-config takes several values, so an
    # option must follow it
    _CONTEXT + _BRIDGE_MCP + _NO_HOOKS,
    _CONTEXT + _BRIDGE_MCP + ("--append-system-prompt-file", "<bridge-file>") + _NO_HOOKS,
)


@dataclass
class SettingsLayer:
    layer: str
    path: str
    exists: bool
    data: Any = None               # dict, None if missing, UNKNOWN if broken
    enabled_plugins: Any = field(default_factory=dict)
    skill_overrides: Any = field(default_factory=dict)
    same_as_user: bool = False     # project layer of the home directory
    root_path: Optional[str] = None   # local: the repository's file, also read (wins)


@dataclass
class Usage:
    count: Any = UNKNOWN
    last_used_ms: Any = UNKNOWN
    last: Any = UNKNOWN            # ISO time; a never-used plugin's install time


@dataclass
class Plugin:
    id: str                        # "name@marketplace"
    name: str
    marketplace: str
    version: Any = UNKNOWN
    scope: Any = UNKNOWN
    install_path: Optional[str] = None
    enabled: Any = UNKNOWN         # as plugin list says in LIST_CWD; see PluginState
    installed: Any = True          # False: only in enabledPlugins
    builtin: bool = False
    synced: bool = False
    description: str = ""
    latest: Any = UNKNOWN
    latest_status: Any = UNKNOWN   # LATEST_* | UNKNOWN | NA
    latest_note: str = ""
    index_updated: Any = UNKNOWN
    mcp_servers: list = field(default_factory=list)
    shadowed_by: Optional[str] = None   # synced: id of the same-named local plugin loaded instead
    account_source: Any = None     # synced: (marketplace name, its kind) on claude.ai


@dataclass
class Skill:
    name: str                      # full name as in skill_listing
    short: str                     # part after ":"
    description: str = ""
    source: str = LAYER_SKILLS
    plugin_id: Optional[str] = None
    path: Optional[str] = None
    override: Any = None           # skillOverrides value in effect
    override_ignored: Any = None   # set but ignored (plugin skills)
    off_by: Any = None             # bundled: layer with disableBundledSkills true
    seen_in: Any = None            # bundled, not loaded here: {"version", "dir", "why"}
    shadowed_by: Any = None        # LAYER_* of a same-named skill that wins
    usage: Any = field(default_factory=Usage)


@dataclass
class PluginDetails:
    name: str
    version: Any = UNKNOWN
    skills: Any = UNKNOWN
    always_on_tokens: Any = UNKNOWN  # NA when no model context (LSP only)
    per_component: dict = field(default_factory=dict)  # name -> (always_on, on_invoke)
    lsp_servers: Any = UNKNOWN
    mcp_servers: Any = UNKNOWN
    hooks: Any = UNKNOWN


@dataclass
class Bundled:
    name: str
    evidence: str                  # EVIDENCE_*
    version: Any = UNKNOWN
    exe: str = ""
    session_version: Any = None    # set when another executable was searched
    found_in: Any = None           # version whose cached search found it


@dataclass
class MarketplaceInfo:
    name: str
    location: Any = UNKNOWN
    present: bool = False
    fresh: Any = UNKNOWN
    commit: Any = UNKNOWN
    index: Any = UNKNOWN           # parsed marketplace.json


@dataclass
class McpStatus:
    pending: Any = field(default_factory=list)
    failed: Any = field(default_factory=list)


@dataclass
class Hook:
    event: Any                     # UNKNOWN: file unreadable
    matcher: Any = "*"
    command: Any = ""              # as written; "" when not a command hook
    src: Any = UNKNOWN
    origin: str = ""               # plugin name or settings file name
    type: str = "command"
    cond: str = ""                 # the "if" condition
    path: Optional[str] = None


@dataclass
class Project:
    path: str
    encoded: str
    exists: bool
    is_home: bool = False
    in_claude_json: bool = False
    has_transcripts: bool = False


@dataclass
class LayerReason:
    layer: str
    path: Optional[str]
    value: Any                     # True / False / override / None (unset) / UNKNOWN
    note: str = ""
    key: str = ""                  # e.g. "enabledPlugins[x@m]"
    decides: bool = False


@dataclass
class PluginState:
    plugin: Plugin
    mark: Any                      # MARK_* | UNKNOWN
    src: Any                       # deciding LAYER_*
    layers: list = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    tokens: Any = UNKNOWN
    skills: Any = field(default_factory=list)
    effective: Any = UNKNOWN       # on in this directory
    configured: Any = None         # what the deciding layer sets, installed or not


@dataclass
class ExpectedSkills:
    cwd: str
    skills: list = field(default_factory=list)
    excluded: list = field(default_factory=list)   # hidden by skillOverrides
    unknown_plugins: list = field(default_factory=list)


@dataclass
class SkillDiff:
    name: str
    kind: str                      # DIFF_*
    src: Any = UNKNOWN
    reason: str = ""
    status: str = ""               # resolve.STATUS_TEXT code
    item: str = "skill"            # or "agent"


@dataclass
class NotCompared:
    """A name the diff could not judge, and why."""
    name: str
    reason: str = ""
    status: str = ""
    item: str = "skill"


@dataclass
class Session:
    session_id: str
    short_id: str
    cwd: str
    name: Any = UNKNOWN            # None: untitled
    name_source: Any = None
    kind: Any = UNKNOWN
    state: Any = UNKNOWN
    waiting_for: Any = NA
    version: Any = UNKNOWN
    tmux: Any = NA
    pid: Any = NA
    proc_start: Any = NA
    started_at_ms: Any = UNKNOWN
    updated_at_ms: Any = UNKNOWN
    state_since_ms: Any = UNKNOWN  # statusUpdatedAt: when its status last changed
    transcript: Optional[str] = None
    pending: Any = UNKNOWN         # {"+": n, "-": n, "?": n}
    pending_agents: Any = None     # the agents among pending
    reloaded_at: Optional[str] = None  # last /reload-plugins after the full listing
    mcp_restart: list = field(default_factory=list)   # MCP servers off here but loaded
    plugin_restart: list = field(default_factory=list)  # "name 1.2.0 → 1.3.0": a restart
                                   # loads the installed copy (resolve.plugin_loads)
    plugin_restart_ids: list = field(default_factory=list)  # the plugin id of each
    relisting: bool = False        # restarted after its last skill list: the new one comes
                                   # with its next message (pending is UNKNOWN until then)
    label: Optional[str] = None    # unique display name (resolve.label_sessions)
    label_short: Optional[str] = None


@dataclass
class SessionDetail:
    session: Session
    loaded: Any = UNKNOWN
    expected: Any = UNKNOWN
    diffs: Any = UNKNOWN
    mcp: Any = UNKNOWN
    bundled: dict = field(default_factory=dict)
    not_compared: list = field(default_factory=list)
    leaves: list = field(default_factory=list)    # session_tree
    plugins: dict = field(default_factory=dict)   # session_plugins
    plugin_loads: dict = field(default_factory=dict)   # resolve.plugin_loads
    reloaded_at: Optional[str] = None
    invoked: Any = UNKNOWN
    agents: Any = UNKNOWN
    builtin_agents: list = field(default_factory=list)


@dataclass
class TreeNode:
    """A skill or agent of a session (resolve.session_tree), with its owner."""
    key: str                       # "skill:<name>" or "agent:<type>"
    kind: str                      # skill | agent
    title: str
    short: str = ""                # the name after "<plugin>:"
    src: Any = None
    owner: str = ""                # "plugin:<id>", "dir:<layer>", "bundled",
                                   # "builtin-agents" or "other"
    owner_title: str = ""          # the plugin's name, the directory, ...
    plugin: str = ""               # the owning plugin's id ("" if none)
    diff: str = ""                 # "+", "-", "?", "n/c" or ""
    used: bool = False
    act: str = ""                  # "yes" | "no" | "unk"
    exp: str = ""
    status: str = ""
    reason: str = ""
    description: str = ""


@dataclass
class Explanation:
    name: str
    dir: str
    kind: str                      # plugin | skill | group | unknown
    effective: Any = UNKNOWN
    decided_by: Any = UNKNOWN
    layers: list = field(default_factory=list)
    summary: str = ""


@dataclass
class SearchHit:
    state: Optional[PluginState]   # None for non-plugin skills
    plugin_matched: bool = False
    skills: list = field(default_factory=list)


@dataclass
class McpTokens:
    """One MCP server's tools in /context."""
    name: str
    prefix: str                    # server part of its tool names
    plugin: Optional[str] = None
    status: Any = UNKNOWN
    at_start: Any = UNKNOWN
    all_tools: int = 0             # deferred tools included
    tools: list = field(default_factory=list)   # [(short name, tokens, loaded)]


@dataclass
class ContextStart:
    """What a new session in dir holds at the start, from /context."""
    dir: str
    total: int
    max: int
    model: Any = None
    exact: bool = True             # False: rounded markdown numbers
    categories: list = field(default_factory=list)   # [(name, tokens, kind)]
    servers: list = field(default_factory=list)
    skills: list = field(default_factory=list)
    agents: list = field(default_factory=list)
    memory_files: list = field(default_factory=list)
    split_known: bool = False      # which MCP tools load at start is known
    not_listed: list = field(default_factory=list)   # servers with no tools listed
    measured_at: Any = UNKNOWN
    cached: bool = False
    skipped: int = 0               # unreadable rows


@dataclass
class TokenRow:
    key: str
    item: str
    kind: str                      # skill | MCP | MCP tool | agent | CLAUDE.md | system
    at_start: Any = None
    when_used: Any = None
    estimate: bool = False         # from characters (~)
    state: str = ""
    detail: str = ""
    loaded: Any = None             # session mode only
    children: list = field(default_factory=list)
    by_remote: bool = False        # added by remote-control


@dataclass
class TokenUsage:
    mode: str                      # project | session | remote
    dir: str
    context: Any = UNKNOWN         # ContextStart | NOT_TRUSTED | UNKNOWN
    session_id: Optional[str] = None
    transcript: Optional[str] = None
    recorded: bool = False
    rows: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    remote: Any = None             # remote-control: {"session", "entry", "previous"}


@dataclass
class Node:
    """A drill-down row (resolve.inventory): group, owner or item; sorted by
    tokens; "Needs attention" shares node objects with the groups."""
    key: str                       # path-like: "mcp/claude.ai Notion/notion-search"
    name: str
    kind: str
    group: str                     # top-level group id
    state: str = ""                # never a bare "unk"
    state_short: str = ""          # <= 10 columns
    tokens: Optional[int] = None
    estimate: bool = False
    at_start: Optional[int] = None
    when_used: Optional[int] = None
    reserved: bool = False         # kept free (Autocompact buffer): not summed
    note: str = ""
    detail: str = ""
    attention: str = ""
    children: list = field(default_factory=list)
    actions: tuple = ()            # applicable keys: "o", "O", "e", "m", "p", "t"
    target: Any = None             # what o/O act on: PluginState, mcp_table row, Skill
    switch_on: Optional[bool] = None   # MCP servers, skills; None: o does not switch
    ref: Any = None
    link: Optional[str] = None     # key of a related node
    label: str = ""                # name column override
    warn: str = ""                 # what needs doing that Needs attention does not list
    facts: list = field(default_factory=list)   # more for the bottom panel, in order
    source: str = ""               # synced skills: who made it ("uploaded by you")
    source_short: str = ""         # its narrow form ("you")
    updated: str = ""              # synced skills: YYYY-MM-DD of the manifest's updatedAt
    note_warn: str = ""            # said before the note, in the warn color


@dataclass
class Inventory:
    mode: str
    dir: str
    name: str
    session_id: Optional[str] = None
    transcript: Optional[str] = None
    used: Optional[int] = None     # context tokens at start / now
    max: Optional[int] = None
    used_when: str = ""
    used_why: str = ""
    max_why: str = ""
    headline: str = ""
    headline_forms: list = field(default_factory=list)   # shorter forms, shortest last
    warn: bool = False
    relisting: bool = False        # the session's Session.relisting
    nodes: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    usage: Any = None
    plugins: list = field(default_factory=list)    # one plugin Node each, not in nodes


@dataclass
class Switch:
    """A unit o turns on or off (resolve.switches); each token counted once.

    suggestion "everywhere": used in no project (at least SWITCH_MIN_SESSIONS
    sessions); "here": used elsewhere, not in this project (same minimum).
    MCP servers and skills can only be turned off per folder, so an unused
    one is suggested "here", never "everywhere"."""
    key: str                       # "plugin:<id>" | "mcp:<name>" | "skill:<key>"
    kind: str
    name: str
    at_start: Optional[int] = None   # None: not measured (why_none)
    when_used: Optional[int] = None
    used_here: Any = 0
    used_all: Any = 0
    suggestion: str = ""
    on: Optional[bool] = None      # node_switch; None: not readable
    why_none: str = ""             # free rows: why it costs nothing at start
    node: Any = None               # the inventory Node o switches


@dataclass
class SwitchList:
    dir: str
    project_name: str
    sessions_here: int = 0
    sessions_all: int = 0
    since: Optional[int] = None    # epoch ms the oldest transcript started
    rows: list = field(default_factory=list)   # suggested first, then at_start
    free: list = field(default_factory=list)   # nothing at start or when used
    skipped: int = 0               # unreadable transcripts
    readable: bool = True          # False: ~/.claude/projects unlistable


@dataclass
class Overview:
    dir: str
    is_home: bool
    states: list = field(default_factory=list)
    summary: str = ""
    plugin_list_ok: bool = True


def to_jsonable(obj):
    """Sentinels -> their json, dataclasses -> dicts, tuples/sets -> lists."""
    if isinstance(obj, _Sentinel):
        return obj.json
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]
    return obj
