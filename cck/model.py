"""Data model shared by every cck module.

cck v1 is read-only. It never writes anywhere except ~/.cache/cck/ and only
runs three claude subcommands: "plugin list --json", "plugin details <name>",
"agents --json". Anything that cannot be read, parsed or determined is the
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
stop_running() -> None
    # SIGTERM the process group of every claude command still running
    # (the TUI calls it when it quits without waiting for its threads; the
    # CLI on Ctrl-C). reset_memo() does the same for commands started
    # before it, whose results it discards.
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
    # from ~/.claude.json pluginUsage / skillUsage; each UNKNOWN if unreadable.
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
loaded_skills(transcript_path: str) -> list[str] | UNKNOWN
    # Stream line by line; only json.loads lines containing '"skill_listing"';
    # re-check attachment.type == "skill_listing". Start over at every
    # isInitial == True record, then append names of later deltas (dedup,
    # keep order). UNKNOWN if the file is unreadable or has no initial record.
mcp_status(transcript_path: str) -> McpStatus | UNKNOWN
    # attachment.type == "deferred_tools_delta" records: pendingMcpServers and
    # failedMcpServers, each from the last record that has the key (UNKNOWN
    # if none has it). UNKNOWN if no such record. Same streaming rule.
listing_descriptions(transcript_path: str) -> dict[str, str] | UNKNOWN
    # name -> description from skill_listing "content" lines in any of the
    # forms "- name: desc", "- name (alias): desc", "- name" (name only,
    # description ""; e.g. skillOverrides 'name-only').
listing_aliases(transcript_path: str) -> dict[str, str] | UNKNOWN
    # alias -> skill name from "- name (alias): ..." lines.
last_full_listing_time(transcript_path: str) -> float | None
    # epoch seconds of the skill_listing record loaded_skills starts from
    # (the last readable isInitial one); None if unknown.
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
session_tree(detail: SessionDetail, ctx=None) -> list[TreeNode]
    # NEEDS ATTENTION (only when some leaf has a diff or n/c), "Bundled with
    # Claude Code <ver>", Plugins (one node per plugin; account-synced
    # skills under "anthropic-skills"), "Your skills & commands" (one node
    # per directory), Other (loaded names with no known home). Leaves carry
    # d / act / exp / src / status, the full reason and skill_description().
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
    # evidence; both versions when another executable was searched).
compare_versions(installed: str, latest: str) -> LATEST_* | UNKNOWN
latest_version(p: Plugin, mkts, recs) -> (latest, status, note)
    # from the local marketplace copy only (no network).
project_badge(dir: str) -> str
    # "+1P -1x" from the settings files only; "" when it matches user settings.
    # Ids missing from installed_plugins.json (not installed) are skipped.
    # In ~ only local settings are compared with user settings.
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
prefetch_tokens(states) -> None
    # "plugin details" for every installed plugin of states, concurrently.
cached_tokens(state: PluginState) -> (bool, int | NA | UNKNOWN)
    # (known, tokens) from fetched or disk-cached details; never runs claude.
to_json(obj) -> object                # same as model.to_jsonable

cck/cli.py  -- main(argv: list[str] | None = None) -> int
    # subcommands: overview [--dir DIR] [--json], sessions [--json],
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
}

MARK_GLOBAL = "G"      # on in user layer, on here
MARK_PROJECT = "P"     # off in user layer, on only here
MARK_OFF_HERE = "x"    # on in user layer, turned off here
MARK_OFF = " "         # off
MARK_READONLY = "="    # synced or builtin, on; cck cannot toggle it
MARK_READONLY_OFF = "-"  # synced or builtin, off (settings may still decide it)
MARK_MISSING = "!"     # named in enabledPlugins but not installed

DIFF_ADD = "+"         # would appear after reload
DIFF_REMOVE = "-"      # would disappear after reload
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


@dataclass
class NotCompared:
    """A name that the diff could not judge, and why: a loaded name from an
    unknown source, or an expected built-in / account-synced plugin skill
    that this session may never load."""
    name: str
    reason: str = ""               # English sentence
    status: str = ""               # short code for the status column (resolve.STATUS_TEXT)


@dataclass
class Session:
    session_id: str
    short_id: str                  # first 8 chars
    cwd: str
    name: Any = UNKNOWN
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


@dataclass
class TreeNode:
    """A node of the session tree: a group, a plugin, a skill directory or
    a skill (leaf). The NEEDS ATTENTION group holds the same leaf objects
    as the groups below it."""
    key: str                       # unique in a tree: "group:<name>", "plugin:<id>",
                                   # "dir:<layer>", "skill:<name>"
    kind: str                      # "group" | "plugin" | "dir" | "skill"
    title: str                     # group title, plugin name, directory path or
                                   # full skill name
    short: str = ""                # shorter title for narrow panes (or "")
    src: Any = None                # LAYER_* | UNKNOWN | None
    children: list = field(default_factory=list)   # list[TreeNode]
    loaded: int = 0                # leaves below with act "yes"
    expected: int = 0              # leaves below with exp "yes" or "unk" (n/c)
    mark: Any = None               # plugin: MARK_* | UNKNOWN | None
    version: Any = None            # plugin: installed version | UNKNOWN | None
    diff: str = ""                 # skill: "+", "-", "?", "n/c" or ""
    act: str = ""                  # skill: loaded now: "yes" | "no" | "unk"
    exp: str = ""                  # skill: expected from settings: "yes" | "no" | "unk"
    status: str = ""               # skill: short code (resolve.STATUS_TEXT) or ""
    reason: str = ""               # skill: English sentence (explain overlay)
    description: str = ""          # what it does (resolve.skill_description)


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
