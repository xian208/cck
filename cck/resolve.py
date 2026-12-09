"""Combine raw sources into answers: plugin marks, expected skills, session
diffs, explanations, search and the overview. Read-only; no writes.

Plugin marks come only from the enabledPlugins maps of the three settings
layers (never from projectEnabled). Precedence: local > project > user.

skillOverrides, as observed with Claude Code 2.1.337 (spec, tests 4 and 5):
- Plugin skills ("plugin:skill" from a marketplace plugin) ignore
  skillOverrides in every layer tested (project, local, --settings); only
  enabledPlugins hides them. The user layer was not tested (inferred).
- Other skills (user skills, bundled skills) use the merged settings with the
  plain skill name as key: local > project > user, so a local "on" beats a
  project "off". "off" and "user-invocable-only" both remove the skill from
  skill_listing; "name-only" keeps it, without a description.
- Not tested: the user layer for these skills, account-synced skills,
  synced-plugin and built-in-plugin skills, project skills
  (<dir>/.claude/skills) and commands (~/.claude/commands,
  <dir>/.claude/commands), which follow the plain rule. Explanations say so.
- disableBundledSkills (local > project > user) turns every bundled skill
  off; inferred from the executable's text, not tested. A value that is
  not a boolean (or an unreadable file) makes bundled skills unknown.
- One bare name from several sources loads once: built-in plugin skill,
  user skill, project skill, user command, project command (personal over
  project, skill over command); the others are shadowed.
- Policy and --settings (flag) layers are not visible to cck.
"""

import datetime
import os
import re
import shlex
import threading

from . import remote, sources
from .model import (
    BUILTIN_SUFFIX, DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED, EVIDENCE_DESC,
    LATEST_CURRENT, LATEST_DIFFERENT, LATEST_OUTDATED, LAYER_ACCOUNT,
    LAYER_BUILTIN, LAYER_BUNDLED, LAYER_LOCAL, LAYER_PROJECT,
    LAYER_PROJECT_COMMANDS, LAYER_PROJECT_SKILLS, LAYER_SKILLS, LAYER_USER,
    LAYER_USER_COMMANDS, LAYER_USER_AGENTS, LAYER_PROJECT_AGENTS, MARK_GLOBAL, MARK_MISSING, MARK_OFF, MARK_OFF_HERE,
    MARK_PROJECT, MARK_READONLY, MARK_READONLY_OFF, NA, NONE_RECORDED, NOT_TRUSTED, SETTINGS_LAYERS,
    SKILL_OVERRIDE_HIDDEN, SRC_ABBR, SYNCED_SCOPE, SYNCED_SKILL_PREFIX, UNKNOWN,
    UNKNOWN_SHORT, Bundled, ExpectedSkills, Explanation, Hook, LayerReason, NotCompared,
    Overview, Plugin, PluginState, SearchHit, Session, SessionDetail, Skill, SkillDiff,
    TreeNode, Usage, to_jsonable, ContextStart, McpTokens, TokenRow, TokenUsage,
)

PLUGIN_OVERRIDE_NOTE = ("skillOverrides has no effect on plugin skills (observed with "
                        "Claude Code 2.1.337 for project, local and --settings; the user "
                        "layer is inferred).")
TURN_OFF_HINT = " Turn the plugin off instead."
USER_LAYER_NOTE = ("A skillOverrides value from user settings is inferred to apply; "
                   "only the project and local layers were tested.")
UNTESTED_NOTE = "skillOverrides behavior for %s was not tested; this is inferred."
STALE_DAYS = 7
HOME_NOTE = ("In the home directory the project settings file is the user "
             "settings file, so the project layer adds nothing here; only local "
             "settings (~/.claude/settings.local.json) can make ~ differ from "
             "user settings.")

LAYER_TEXT = {LAYER_USER: "user settings", LAYER_PROJECT: "project settings",
              LAYER_LOCAL: "local settings", LAYER_ACCOUNT: "account sync",
              LAYER_BUILTIN: "built-in", LAYER_SKILLS: "user skills directory",
              LAYER_BUNDLED: "bundled with Claude Code",
              LAYER_PROJECT_SKILLS: "project skills directory (.claude/skills)",
              LAYER_USER_COMMANDS: "user commands directory (~/.claude/commands)",
              LAYER_PROJECT_COMMANDS: "project commands directory (.claude/commands)",
              LAYER_USER_AGENTS: "user agents directory (~/.claude/agents)",
              LAYER_PROJECT_AGENTS: "project agents directory (.claude/agents)"}

# extra_skill_groups() order; cli and tui name the groups from it.
GROUP_SOURCES = (LAYER_SKILLS, LAYER_PROJECT_SKILLS, LAYER_USER_COMMANDS,
                 LAYER_PROJECT_COMMANDS, LAYER_ACCOUNT, LAYER_BUNDLED)
BUNDLED_OFF_NOTE = ("The effect of disableBundledSkills is inferred from the Claude Code "
                    "executable's text and was not tested.")
BUNDLED_ENV_NOTE = ("The CLAUDE_CODE_DISABLE_BUNDLED_SKILLS environment variable can also "
                    "turn bundled skills off; cck cannot see a session's environment.")


def to_json(obj):
    return to_jsonable(obj)


# ---------------------------------------------------------------- helpers

def _norm(path):
    return os.path.abspath(os.path.expanduser(path))


def _is_home(path):
    try:
        return os.path.realpath(path) == os.path.realpath(sources.home())
    except OSError:
        return False


def _onoff(value):
    if value is UNKNOWN:
        return "unknown"
    return "on" if value else "off"


def _is_builtin(p):
    return p.builtin or p.id.endswith(BUILTIN_SUFFIX)


def _is_synced(p):
    return p.synced or p.scope == SYNCED_SCOPE


def _layer_value(layer, key, attr="enabled_plugins"):
    """Value of key in one layer: the value, None if not set, UNKNOWN."""
    if layer is None:
        return None
    m = getattr(layer, attr)
    if m is UNKNOWN or getattr(layer, "data", None) is UNKNOWN:
        return UNKNOWN
    if not isinstance(m, dict) or key not in m:
        return None
    value = m[key]
    # A value of the wrong type (null, "false", a list) is malformed: unknown.
    want = bool if attr == "enabled_plugins" else str
    return value if isinstance(value, want) else UNKNOWN


def _first_set(chain):
    """chain: [(layer_name, value)] highest priority first.
    Returns (value, layer_name); value None if nothing set; UNKNOWN if an
    unreadable layer sits before the first set value."""
    for name, value in chain:
        if value is UNKNOWN:
            return UNKNOWN, UNKNOWN
        if value is not None:
            return value, name
    return None, None


def _plugin_layer_reasons(pid, layers, home):
    out = []
    key = "enabledPlugins[%s]" % pid
    for name in (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL):
        layer = layers.get(name)
        value = _layer_value(layer, pid)
        path = layer.path if layer else None
        if name == LAYER_PROJECT and home:
            note = "same file as user settings (home directory)"
        elif value is UNKNOWN:
            note = "file could not be read"
        elif value is None:
            note = "enabledPlugins not set"
        else:
            note = "enabledPlugins sets it %s" % _onoff(value)
        out.append(LayerReason(name, path, value, note, key=key))
    return out


def _mark_decider(reasons, layer):
    """Mark the row of the deciding settings layer (if it is one)."""
    for r in reasons:
        r.decides = r.layer == layer
    return reasons


# ---------------------------------------------------------------- plugin marks

def _decide_mark(pid, layers, home, plugin):
    """Return (mark, src, effective) for a toggleable plugin."""
    user = _layer_value(layers.get(LAYER_USER), pid)
    chain = [(LAYER_LOCAL, _layer_value(layers.get(LAYER_LOCAL), pid))]
    if not home:
        chain.append((LAYER_PROJECT, _layer_value(layers.get(LAYER_PROJECT), pid)))
    chain.append((LAYER_USER, user))
    value, src = _first_set(chain)
    if value is UNKNOWN:
        return UNKNOWN, UNKNOWN, UNKNOWN
    if value is None:
        # Not set in any layer: fall back to what plugin list reports.
        value = plugin.enabled if isinstance(plugin.enabled, bool) else UNKNOWN
        if value is UNKNOWN:
            return UNKNOWN, UNKNOWN, UNKNOWN
        src, user = LAYER_USER, value
    here = value
    if user is UNKNOWN:
        return UNKNOWN, src, here
    glob = user is True   # not set in user settings counts as off there
    if home:
        return (MARK_GLOBAL if here else MARK_OFF), src, here
    if glob and here:
        mark = MARK_GLOBAL
    elif here:
        mark = MARK_PROJECT
    elif glob:
        mark = MARK_OFF_HERE
    else:
        mark = MARK_OFF
    return mark, src, here


def _is_readonly(p):
    return _is_builtin(p) or _is_synced(p)


def _decide_readonly(p, layers, home):
    """Return (mark, src, effective) for a built-in or account-synced plugin.

    cck never toggles these, but Claude Code still applies enabledPlugins
    from the settings layers (local > project > user) to them. When no layer
    names the plugin, plugin list's enabled flag decides (src built-in or
    account). When a layer cannot be read, plugin list (run in this
    directory) still knows the state, but the deciding layer is unknown."""
    origin = LAYER_BUILTIN if _is_builtin(p) else LAYER_ACCOUNT
    chain = [(LAYER_LOCAL, _layer_value(layers.get(LAYER_LOCAL), p.id))]
    if not home:
        chain.append((LAYER_PROJECT, _layer_value(layers.get(LAYER_PROJECT), p.id)))
    chain.append((LAYER_USER, _layer_value(layers.get(LAYER_USER), p.id)))
    value, src = _first_set(chain)
    listed = p.enabled if isinstance(p.enabled, bool) else UNKNOWN
    if value is UNKNOWN:
        eff, src = listed, UNKNOWN
    elif value is None:
        eff, src = listed, origin
    else:
        eff = value
    if eff is UNKNOWN:
        return UNKNOWN, src, UNKNOWN
    return (MARK_READONLY if eff else MARK_READONLY_OFF), src, eff


def _split_id(pid):
    name, _, mkt = pid.partition("@")
    return name, mkt


def _usage_of(table, key):
    if isinstance(table, dict) and key in table:
        return table[key]
    return Usage()


def _skill_usage(table, key):
    """Like _usage_of, for skillUsage, which only lists skills that were
    invoked: a missing key in a table that was read is NONE_RECORDED, not
    UNKNOWN. (pluginUsage lists unused plugins with 0, so there a missing
    key stays unknown.)"""
    if isinstance(table, dict) and key not in table:
        return Usage(count=NONE_RECORDED)
    return _usage_of(table, key)


def _builtin_skills(p, details):
    """Skills of a built-in plugin from "plugin details" (bare names, as in
    skill_listing), or UNKNOWN."""
    if details is UNKNOWN or not isinstance(details.skills, list):
        return UNKNOWN
    return [Skill(name=n, short=n, source=LAYER_BUILTIN, plugin_id=p.id)
            for n in details.skills]


def _fill_descriptions(skills):
    """Give skills without a description (built-in plugin skills: plugin
    details lists only names) the text of the newest skill_listing that has
    it, as for bundled skills."""
    want = {s.name for s in skills if not s.description}
    if not want:
        return
    found = {}
    for t in sources.newest_transcripts():
        descs = sources.listing_descriptions(t)
        if isinstance(descs, dict):
            for n in want - set(found):
                if descs.get(n):
                    found[n] = descs[n]
        if len(found) == len(want):
            break
    for s in skills:
        if not s.description and s.name in found:
            s.description = found[s.name]


# Where "claude plugin list" runs when its output cannot depend on the
# directory asked about (_list_cwd).
LIST_CWD = os.sep


def _list_cwd(d, layers):
    """Directory to run "claude plugin list" in for directory d. Its output
    depends on the cwd only through project and local settings (enabled,
    projectEnabled) and project- or local-scope installs. cck reads the
    settings files itself and uses enabled only when no layer names the
    plugin, where every directory without such a layer agrees, so one run
    in LIST_CWD (no .claude of its own) serves them all. d itself is used
    when one of its project or local settings files cannot be read or has a
    value that is not a boolean (then enabled, run in d, still knows the
    state) or when some install is not at user scope."""
    if not os.path.isdir(d):
        return LIST_CWD
    maps = [getattr(layers.get(n), "enabled_plugins", None)
            for n in (LAYER_PROJECT, LAYER_LOCAL)]
    unreadable = any(m is UNKNOWN or (isinstance(m, dict) and any(
        not isinstance(v, bool) for v in m.values())) for m in maps)
    if unreadable or sources.scoped_installs() or \
            os.path.lexists(os.path.join(LIST_CWD, ".claude")):
        return d
    return LIST_CWD


def prefetch_list(details=False):
    """Start "claude plugin list" in LIST_CWD in a daemon thread (about
    0.6 s, most of it waiting on Claude Code itself), so later calls find
    it memoized or wait for it instead of running it again. With details,
    the thread then runs "plugin details" for every listed plugin, built-in
    ones first (every directory needs their skill lists; the rest only give
    the tok column). Returns the thread."""
    def run():
        plist = sources.plugin_list(LIST_CWD)
        if details and plist is not UNKNOWN:
            sources.prefetch_plugin_details(sorted(
                (_details_args(p) for p in plist), key=lambda a: not a[2]))
    th = threading.Thread(target=run, daemon=True, name="cck-list")
    th.start()
    return th


def _states(project_dir, with_tokens=True):
    """Return (states, layers, home flag, plugin list ok) for a directory."""
    d = _norm(project_dir)
    home = _is_home(d)
    layers = sources.read_settings_layers(d)
    plist = sources.plugin_list(cwd=_list_cwd(d, layers))
    all_use = sources.usage()
    use = all_use.get("plugins", UNKNOWN)
    skill_use = all_use.get("skills", UNKNOWN)
    mkts = sources.marketplaces()
    recs = sources.installed_records()

    plugins = list(plist) if plist is not UNKNOWN else []
    known = {p.id for p in plugins}
    for name in (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL):
        m = getattr(layers.get(name), "enabled_plugins", None)
        if isinstance(m, dict):
            for pid in m:
                if pid not in known:
                    known.add(pid)
                    pname, mkt = _split_id(pid)
                    # Not in plugin list: not installed, or the list failed.
                    plugins.append(Plugin(
                        id=pid, name=pname, marketplace=mkt,
                        installed=False if plist is not UNKNOWN else UNKNOWN))

    sources.prefetch_plugin_details(
        [_details_args(p) for p in plugins
         if p.installed is True and (with_tokens or _is_builtin(p))])
    states, builtin_skills = [], []
    for p in plugins:
        reasons = _plugin_layer_reasons(p.id, layers, home)
        if _is_readonly(p):
            mark, src, eff = _decide_readonly(p, layers, home)
        else:
            mark, src, eff = _decide_mark(p.id, layers, home, p)
        configured = eff
        if p.installed is False:
            # Named in enabledPlugins but not installed: its own mark, so the
            # "N not installed" of the summary can be found in the list.
            mark, eff = MARK_MISSING, False
        elif p.installed is UNKNOWN and eff is True:
            eff = UNKNOWN
        _mark_decider(reasons, src)
        usage = _usage_of(use, p.id)
        _fill_latest(p, mkts, recs)
        _fill_description(p, mkts)
        det = UNKNOWN
        if p.installed is True and (with_tokens or _is_builtin(p)):
            det = sources.plugin_details(*_details_args(p))
        if p.installed is True and _is_builtin(p):
            skills = _builtin_skills(p, det)
            if skills is not UNKNOWN:
                builtin_skills.extend(skills)
        elif p.installed is True and p.install_path:
            skills = sources.plugin_skills(p.install_path, p.name)
        else:
            skills = UNKNOWN
        if skills is not UNKNOWN:
            for s in skills:
                s.plugin_id = p.id
                s.override, _, s.override_ignored = _effective_override(s, layers, home)
                s.usage = _skill_usage(skill_use, s.name)
        tokens = UNKNOWN
        if with_tokens and det is not UNKNOWN:
            tokens = det.always_on_tokens
        states.append(PluginState(plugin=p, mark=mark, src=src, layers=reasons,
                                  usage=usage, tokens=tokens, skills=skills,
                                  effective=eff, configured=configured))
    _fill_descriptions(builtin_skills)
    return states, layers, home, plist is not UNKNOWN


def plugin_states(project_dir, with_tokens=True):
    return _states(project_dir, with_tokens)[0]


def _details_args(p):
    return p.name, p.version if isinstance(p.version, str) else None, _is_builtin(p)


# ---------------------------------------------------------------- unused plugins

def _has_cost(st):
    """A skill, or always-on tokens above 0 (LSP-only plugins have neither:
    their uses count differently, so they are not listed)."""
    skills = st.skills if isinstance(st.skills, list) else []
    t = st.tokens
    return bool(skills) or (isinstance(t, int) and not isinstance(t, bool) and t > 0)


def unused_from_states(states):
    """Plugins on here (effective True) whose pluginUsage count is 0 and that
    have a skill or tokens > 0; built-in and account-synced plugins are left
    out (no settings file turns them on, and cck cannot turn them off).
    Most tokens first, unknown tokens last, then by name. Candidates only:
    cck does not say which to turn off."""
    def key(st):
        t = st.tokens
        known = isinstance(t, int) and not isinstance(t, bool)
        return (0, -t) if known else (1, 0), st.plugin.name.lower(), st.plugin.id
    out = [st for st in states
           if st.effective is True and not _is_readonly(st.plugin)
           and getattr(st.usage, "count", UNKNOWN) == 0
           and not isinstance(getattr(st.usage, "count", UNKNOWN), bool)
           and _has_cost(st)]
    return sorted(out, key=key)


def unused_candidates(dir):
    """unused_from_states of the overview of dir (with tokens)."""
    return unused_from_states(overview(dir).states)


def unused_total(cands):
    """(sum of the known tokens, number of candidates with unknown tokens)."""
    total = unknown = 0
    for st in cands:
        t = st.tokens
        if isinstance(t, int) and not isinstance(t, bool):
            total += t
        else:
            unknown += 1
    return total, unknown


# ---------------------------------------------------------------- hooks

def _settings_hooks(layers):
    """Hook rows of the user, project and local settings files."""
    out = []
    for name in SETTINGS_LAYERS:
        layer = layers.get(name)
        if layer is None or layer.same_as_user or not layer.exists:
            continue
        origin = os.path.basename(layer.path)
        data = layer.data
        found = sources.parse_hooks(data.get("hooks")) if isinstance(data, dict) \
            else UNKNOWN
        if found is UNKNOWN:
            out.append(Hook(event=UNKNOWN, matcher=UNKNOWN, command=UNKNOWN, src=name,
                            origin=origin, path=layer.path))
            continue
        for h in found:
            out.append(Hook(event=h["event"], matcher=h["matcher"], command=h["command"],
                            src=name, origin=origin, type=h["type"], cond=h["if"],
                            path=layer.path))
    return out


def _plugin_hooks(states):
    """Hook rows of the plugins on here (effective True), by plugin name."""
    out = []
    for st in sorted(states, key=lambda x: (x.plugin.name.lower(), x.plugin.id)):
        p = st.plugin
        if st.effective is not True or not p.install_path:
            continue
        path = os.path.join(p.install_path, "hooks", "hooks.json")
        found = sources.plugin_hooks(p.install_path)
        if found is UNKNOWN:
            out.append(Hook(event=UNKNOWN, matcher=UNKNOWN, command=UNKNOWN, src=st.src,
                            origin=p.name, path=path))
            continue
        for h in found:
            out.append(Hook(event=h["event"], matcher=h["matcher"], command=h["command"],
                            src=st.src, origin=p.name, type=h["type"], cond=h["if"],
                            path=path))
    return out


def _hook_runs(hooks, events):
    """[(hook, fired, avg_ms, failed)]: events matched by (event, command)."""
    runs = {}
    if events is not UNKNOWN:
        for e in events:
            key = (e.get("hookEvent"), e.get("command"))
            runs.setdefault(key, []).append(e.get("durationMs"))
    rows, taken = [], set()
    for h in hooks:
        key = (h.event, h.command)
        if events is UNKNOWN or h.event is UNKNOWN or not runs.get(key):
            fired = avg = UNKNOWN
        elif key in taken:
            fired = avg = NA   # same event and command as a row above: counted there
        else:
            taken.add(key)
            ms = [x for x in runs[key] if isinstance(x, int) and not isinstance(x, bool)]
            fired = len(runs[key])
            avg = round(sum(ms) / len(ms)) if ms else UNKNOWN
        rows.append((h, fired, avg, UNKNOWN))
    return rows


def hook_table(dir, transcript=None, states=None):
    """Hooks in effect in dir with their runs in transcript (default: the
    newest transcript of dir); see model.py."""
    d = _norm(dir)
    layers = sources.read_settings_layers(d)
    if states is None:
        states = plugin_states(d, with_tokens=False)
    if transcript is None:
        transcript = sources.latest_transcript(d)
    events = sources.hook_events(transcript) if transcript else UNKNOWN
    return _hook_runs(_settings_hooks(layers) + _plugin_hooks(states), events)


_PLACEHOLDER_COMMAND = re.compile(r"^command hook \d+$")


def unmatched_hook_runs(rows, events):
    """(no_command, unmatched): records of events (sources.hook_events)
    that match no row. no_command counts those whose command is Claude
    Code's placeholder "command hook N" (seen for hooks of a plugin that is
    on, too), which no row can match; unmatched counts the rest (a hook
    removed or a plugin turned off since)."""
    if not isinstance(events, list):
        return 0, 0
    keys = {(h.event, h.command) for h, *_ in rows}
    left = [e for e in events if (e.get("hookEvent"), e.get("command")) not in keys]
    blank = sum(1 for e in left if isinstance(e.get("command"), str)
                and _PLACEHOLDER_COMMAND.match(e["command"]))
    return blank, len(left) - blank


def matcher_text(h):
    """The matcher, and the "if" condition when the hook has one."""
    if h.matcher is UNKNOWN:
        return UNKNOWN
    return "%s if %s" % (h.matcher, h.cond) if h.cond else h.matcher


def command_text(h):
    """short_command of a command hook, "(prompt hook)" for another type."""
    if h.command is UNKNOWN:
        return UNKNOWN
    return short_command(h.command) if h.type == "command" else "(%s hook)" % h.type


def short_command(command):
    """The program name of a hook command, with "…" when anything was left
    out: arguments may hold paths or secrets, so only e shows the rest."""
    if not isinstance(command, str):
        return ""
    try:
        words = shlex.split(command)
    except ValueError:
        words = [w.strip("'\"") for w in command.split()]
    if not words:
        return ""
    first = words[0]
    name = os.path.basename(first.rstrip("/")) or first
    return name + " …" if len(words) > 1 or name != first else name


def hook_json(row):
    """A hook_table row as a JSON object (cck hooks --json). Only the
    short command: arguments may hold paths or secrets (the TUI's e shows
    the full one)."""
    h, fired, avg, failed = row
    return to_jsonable({"event": h.event, "matcher": h.matcher, "if": h.cond,
                        "type": h.type, "short": command_text(h),
                        "src": h.src, "from": h.origin, "file": h.path,
                        "fired": fired, "avg_ms": avg, "failed": failed})


# ---------------------------------------------------------------- MCP overview

MCP_CONNECTOR = "claude.ai connector"
MCP_SESSION_ONLY = "seen in session"
MCP_OFF_ONLY = "turned off here"
MCP_SCOPE_TEXT = {"local": "local (~/.claude.json)", "project": "project (.mcp.json)",
                  "user": "user (~/.claude.json)"}
MCP_UNREADABLE = {"local": "~/.claude.json", "project": ".mcp.json"}
MCP_NO_AUTH = "·"
MCP_STATES = ("loaded", "pending", "failed", "unk")


def _mcp_auth_text(cache, key):
    if cache is UNKNOWN:
        return UNKNOWN_SHORT
    if key not in cache:
        return MCP_NO_AUTH
    when = cache[key]
    return "needs auth (flagged %s)" % (when[:10] if isinstance(when, str) else UNKNOWN_SHORT)


def _mcp_servers(dir, states):
    """[(name, origin, auth key, names the session may use, tool prefixes)]
    of the servers configured for dir: plugins on here, then local, project
    and user servers (an unreadable file: one entry named UNKNOWN)."""
    out = []
    for st in sorted(states, key=lambda x: (x.plugin.name.lower(), x.plugin.id)):
        p = st.plugin
        if st.effective is not True:
            continue
        for s in p.mcp_servers or []:
            name = s if s == p.name else "%s:%s" % (p.name, s)
            key = "plugin:%s:%s" % (p.name, s)
            out.append((name, "plugin " + p.name, key, {name, s, key},
                        {sources.mcp_tool_prefix("plugin_%s_%s" % (p.name, s)),
                         sources.mcp_tool_prefix(s)}))
    for e in sources.project_mcp_entries(dir):
        name, scope = e["name"], e["scope"]
        if name is UNKNOWN:
            out.append((UNKNOWN, MCP_UNREADABLE.get(scope, scope), None, set(), set()))
            continue
        origin = MCP_SCOPE_TEXT.get(scope, scope)
        if e["approved"] is None:
            origin += ", not approved"
        elif e["approved"] is UNKNOWN:
            origin += ", approval unk"
        out.append((name, origin, name, {name}, {sources.mcp_tool_prefix(name)}))
    return out


def mcp_table(dir, transcript=None, states=None):
    """MCP servers for dir: [(name, origin, auth, last_session)]; see model.py."""
    d = _norm(dir)
    if states is None:
        states = plugin_states(d, with_tokens=False)
    if transcript is None:
        transcript = sources.latest_transcript(d)
    servers = _mcp_servers(d, states)
    cache = sources.mcp_auth_cache()
    status = names = tools = UNKNOWN
    if transcript:
        status = sources.mcp_status(transcript)
        names = sources.mcp_instruction_names(transcript)
        tools = sources.mcp_tool_servers(transcript)
    pending = getattr(status, "pending", UNKNOWN)
    failed = getattr(status, "failed", UNKNOWN)
    pending = set(pending) if isinstance(pending, list) else set()
    failed = set(failed) if isinstance(failed, list) else set()
    names = names if isinstance(names, set) else set()
    tools = tools if isinstance(tools, set) else set()

    def state(cands, prefixes):
        if cands & failed:
            return "failed"
        if cands & pending:
            return "pending"
        if cands & names or prefixes & tools:
            return "loaded"
        return UNKNOWN_SHORT

    rows, known = [], set()
    for name, origin, key, cands, prefixes in servers:
        known |= cands
        auth = UNKNOWN_SHORT if key is None else _mcp_auth_text(cache, key)
        rows.append((name, origin, auth, state(cands, prefixes)))
    # Servers known only from the session: claude.ai connectors (no other
    # local record has their names), built-in ones such as easel, and
    # pending or failed names that match no server above.
    extra = sorted((names | pending | failed) - known,
                   key=lambda n: (not n.startswith("claude.ai "), n.lower()))
    for name in extra:
        origin = MCP_CONNECTOR if name.startswith("claude.ai ") else MCP_SESSION_ONLY
        known.add(name)
        rows.append((name, origin, _mcp_auth_text(cache, name),
                     state({name}, {sources.mcp_tool_prefix(name)})))
    # Servers turned off for this folder that nothing above lists (a
    # connector newer sessions no longer record, a plugin turned off since):
    # kept so they can be turned back on.
    off = sources.disabled_mcp_servers(d)
    for name in sorted(off - known if isinstance(off, set) else (), key=str.lower):
        m = re.match(r"^plugin:([^:]+):(.+)$", name)
        if m:
            origin = "plugin " + m.group(1)
        elif name.startswith("claude.ai "):
            origin = MCP_CONNECTOR
        else:
            origin = MCP_OFF_ONLY
        rows.append((name, origin, _mcp_auth_text(cache, name), UNKNOWN_SHORT))
    return rows


def mcp_switch_name(row):
    """The name Claude Code keeps in disabledMcpServers for a mcp_table row
    (measured on 2.1.340): "plugin:<plugin>:<server>" for a marketplace
    plugin's server, the row's name for every other server (claude.ai
    connectors as "claude.ai <name>", easel, claude-artifacts, local,
    project and user servers). None for an unreadable entry."""
    name, origin = row[0], row[1]
    if not isinstance(name, str):
        return None
    if isinstance(origin, str) and origin.startswith("plugin ") \
            and not name.startswith("plugin:"):
        plugin = origin[len("plugin "):]
        server = name[len(plugin) + 1:] if name.startswith(plugin + ":") else name
        return "plugin:%s:%s" % (plugin, server)
    return name


def mcp_json(row):
    """A mcp_table row as a JSON object (cck mcp --json); auth_flagged is the
    flagged date, null when not flagged, "unknown" when the cache could not
    be read."""
    name, origin, auth, last = row
    if auth == MCP_NO_AUTH:
        flagged = None
    elif auth.startswith("needs auth (flagged ") and not auth.endswith(" unk)"):
        flagged = auth[len("needs auth (flagged "):-1]
    else:
        flagged = UNKNOWN
    return to_jsonable({"name": name, "from": origin, "auth": auth, "auth_flagged": flagged,
                        "last_session": "unknown" if last == UNKNOWN_SHORT else last})


def context_table(session):
    """The context parts of a session (a Session, or a transcript path) as
    [(kind, source, chars, now_chars | None)], largest first (unknown sizes
    last). now_chars is set for CLAUDE.md rows only: the file's length now
    (sources.text_chars; UNKNOWN when it is gone or unreadable). UNKNOWN
    when the transcript cannot be read; [] without a transcript."""
    transcript = getattr(session, "transcript", session)
    if not transcript:
        return []
    parts = sources.context_parts(transcript)
    if parts is UNKNOWN:
        return UNKNOWN
    rows = [(p["kind"], p["source"], p["chars"],
             sources.text_chars(p["source"]) if p["kind"] == "CLAUDE.md" else None)
            for p in parts]
    rows.sort(key=lambda r: (r[2] is UNKNOWN, -r[2] if isinstance(r[2], int) else 0,
                             sources.CONTEXT_KINDS.index(r[0]), str(r[1])))
    return rows


def context_changed(row):
    """True when a CLAUDE.md row's file now has another length than the
    session recorded (both known)."""
    _, _, chars, now = row
    return isinstance(chars, int) and isinstance(now, int) and chars != now


def context_total(rows):
    """(sum of the known chars, number of unknown sizes) of context_table rows."""
    known = [r[2] for r in rows if isinstance(r[2], int)]
    return sum(known), len(rows) - len(known)


def context_json(row):
    kind, source, chars, now = row
    return to_jsonable({"kind": kind, "source": source, "chars": chars,
                        "file_now": now, "changed": context_changed(row)})


# ---------------------------------------------------------------- context at start

CTX_LOADED = "MCP tools"              # /context category of the MCP tools loaded at start
CTX_DEFERRED = "MCP tools (deferred)"  # ... and of those loaded when used
SPLIT_LIMIT = 4000000                 # tools x target tokens the split search may take


def fmt_k(n):
    """'812', '7.6k', '400k', '1.2M'; 'unk' for anything but a count."""
    if not isinstance(n, int) or isinstance(n, bool):
        return UNKNOWN_SHORT
    if n < 1000:
        return str(n)
    big = n >= 999950
    v = "%.1f" % (n / (1000000.0 if big else 1000.0))
    return (v[:-2] if v.endswith(".0") else v) + ("M" if big else "k")


def loaded_tools(data):
    """{tool name: loaded at the start} for the MCP tools of a parsed
    /context, or UNKNOWN. /context gives per tool only its tokens and, per
    category, the total of the tools loaded at the start and of the
    deferred ones; the split is the one set of tools whose tokens add up to
    the loaded total. UNKNOWN when there is no such set, more than one, the
    numbers are rounded (markdown) or the search would take too long."""
    tools = data.get("tools") or []
    cats = {c["name"]: c["tokens"] for c in data.get("categories") or []}
    loaded, deferred = cats.get(CTX_LOADED), cats.get(CTX_DEFERRED)
    if not tools:
        return {}
    if not loaded and deferred is not None or not loaded and loaded is not None:
        return {t["name"]: False for t in tools}
    if not deferred and loaded:
        return {t["name"]: True for t in tools}
    if not data.get("exact") or loaded is None or deferred is None:
        return UNKNOWN
    w = [t["tokens"] for t in tools]
    if sum(w) != loaded + deferred:
        return UNKNOWN
    target, want_loaded = (loaded, True) if loaded <= deferred else (deferred, False)
    if len(w) * (target + 1) > SPLIT_LIMIT:
        return UNKNOWN
    mask = (1 << (target + 1)) - 1
    reach = [1]   # reach[i]: bit s set when the first i tools can add up to s
    for x in w:
        reach.append((reach[-1] | (reach[-1] << x)) & mask)
    ways = [1] + [0] * target   # ways to reach s, capped at 2
    for x in w:
        for s in range(target, x - 1, -1):
            if ways[s - x]:
                ways[s] = min(2, ways[s] + ways[s - x])
    if ways[target] != 1:
        return UNKNOWN
    chosen, s = set(), target
    for i in range(len(w) - 1, -1, -1):
        # With one way only, exactly one of "without tool i" and "with it" works.
        if not (reach[i] >> s) & 1:
            chosen.add(i)
            s -= w[i]
    return {t["name"]: (i in chosen) == want_loaded for i, t in enumerate(tools)}


def _server_plugin(name):
    parts = name.split(":")
    return parts[1] if len(parts) == 3 and parts[0] == "plugin" else None


def context_start(dir, refresh=False, allow_untrusted=False):
    """ContextStart of a new session in dir (sources.context_start), or
    UNKNOWN, or NOT_TRUSTED (not measured: see sources.context_trust).
    Servers are named as Claude Code's init record names them, most tokens
    (all tools) first."""
    d = _norm(dir)
    data = sources.context_start(d, refresh, allow_untrusted)
    if data is UNKNOWN or data is NOT_TRUSTED:
        return data
    split = loaded_tools(data)
    listed = {sources.mcp_tool_prefix(s["name"]): s for s in data.get("servers") or []}
    servers = {}
    for t in data["tools"]:
        pre = t["server"]
        m = servers.get(pre)
        if m is None:
            info = listed.get(pre)
            name = info["name"] if info else pre
            m = servers[pre] = McpTokens(
                name=name, prefix=pre, plugin=_server_plugin(name),
                status=info["status"] if info and info["status"] != UNKNOWN.json else UNKNOWN)
        head = "mcp__%s__" % pre
        short = t["name"][len(head):] if t["name"].startswith(head) else t["name"]
        on = UNKNOWN if split is UNKNOWN else split.get(t["name"], UNKNOWN)
        m.tools.append((short, t["tokens"], on))
        m.all_tools += t["tokens"]
    for m in servers.values():
        if all(on is not UNKNOWN for _, _, on in m.tools):
            m.at_start = sum(tok for _, tok, on in m.tools if on)
    return ContextStart(
        dir=d, total=data["total"], max=data["max"], model=data.get("model"),
        exact=bool(data.get("exact")),
        categories=[(c["name"], c["tokens"], c["kind"]) for c in data["categories"]],
        servers=sorted(servers.values(), key=lambda m: (-m.all_tools, m.name.lower())),
        skills=list(data.get("skills") or []), agents=list(data.get("agents") or []),
        memory_files=list(data.get("memory_files") or []),
        split_known=split is not UNKNOWN,
        not_listed=[(s["name"], s["status"]) for s in data.get("servers") or []
                    if sources.mcp_tool_prefix(s["name"]) not in servers],
        measured_at=data.get("measured_at", UNKNOWN), cached=bool(data.get("cached")),
        skipped=data.get("skipped", 0))


def context_category(c, name):
    """(tokens, kind) of a /context category, or None."""
    return next(((t, k) for n, t, k in c.categories if n == name), None)


def context_plugin(c, name):
    """A plugin's share of the context at start: {"skills", "agents",
    "mcp_start", "mcp_all", "start"} (start = skills + agents + MCP tools
    loaded at the start; UNKNOWN when the MCP split is not known), or None
    when /context lists nothing of it."""
    skills = [s for s in c.skills if s.get("plugin") == name
              or s.get("source") == "plugin" and s["name"].startswith(name + ":")]
    agents = [a for a in c.agents if a.get("source") == "plugin"
              and a["name"].startswith(name + ":")]
    pre = sources.mcp_tool_prefix("plugin_%s_" % name)
    servers = [m for m in c.servers if m.plugin == name
               or m.plugin is None and m.prefix.startswith(pre)]
    if not (skills or agents or servers):
        return None
    sk = sum(s["tokens"] for s in skills)
    ag = sum(a["tokens"] for a in agents)
    start = UNKNOWN if any(m.at_start is UNKNOWN for m in servers) \
        else sum(m.at_start for m in servers)
    return {"skills": sk, "agents": ag, "mcp_start": start,
            "mcp_all": sum(m.all_tools for m in servers),
            "start": UNKNOWN if start is UNKNOWN else sk + ag + start}


def context_skill_tokens(c, skill):
    """Tokens /context gives a skill's listing entry, or None when it does
    not list it (not loaded, or named differently). Account-synced skills
    are matched by their bare name too."""
    index = {s["name"]: s["tokens"] for s in c.skills}
    cands = [skill.name]
    if skill.source == LAYER_ACCOUNT:
        cands += [skill.short, "%s:%s" % (skill.short, skill.short)]
    return next((index[n] for n in cands if n in index), None)


def context_server(c, row):
    """The McpTokens of a mcp_table row, or None."""
    name, origin = row[0], row[1]
    if not isinstance(name, str):
        return None
    if origin.startswith("plugin "):
        plugin = origin[len("plugin "):]
        server = name.split(":", 1)[1] if ":" in name else name
        pre = sources.mcp_tool_prefix("plugin_%s_%s" % (plugin, server))
    else:
        pre = sources.mcp_tool_prefix(name)
    return next((m for m in c.servers if m.prefix == pre), None)


MCP_CONTEXT_ONLY = "seen by /context"


def mcp_with_context(rows, c):
    """mcp_table rows plus the servers /context names that no row is
    (claude.ai connectors the newest session did not record, built-in
    ones): (name, origin, auth, "unk")."""
    if not isinstance(c, ContextStart) or not isinstance(rows, list):
        return rows
    have = {id(m) for m in (context_server(c, r) for r in rows) if m is not None}
    names = {r[0] for r in rows} | {mcp_switch_name(r) for r in rows}
    cache = sources.mcp_auth_cache()
    out = list(rows)
    for name in [m.name for m in c.servers if id(m) not in have] + [n for n, _ in c.not_listed]:
        if name in names:
            continue
        names.add(name)
        origin = MCP_CONNECTOR if name.startswith("claude.ai ") else MCP_CONTEXT_ONLY
        out.append((name, origin, _mcp_auth_text(cache, name), UNKNOWN_SHORT))
    return out


def context_start_json(c):
    """A ContextStart as the JSON object of cck context-start --json."""
    out = to_jsonable(c)
    out["categories"] = [{"name": n, "tokens": t, "kind": k} for n, t, k in c.categories]
    out["servers"] = [dict(to_jsonable(m), tools=[
        {"name": n, "tokens": t, "at_start": to_jsonable(on)} for n, t, on in m.tools])
        for m in c.servers]
    out["not_listed"] = [{"name": n, "status": s} for n, s in c.not_listed]
    return out


# ---------------------------------------------------------------- token usage

# TOOLS -> Token usage: one row per thing that takes context (skill, MCP
# server with its tools, agent, CLAUDE.md, system prompt and tools), from
# the folder's /context (context_start); in session mode marked with what
# the session's transcript recorded (session_token_parts).
TOKEN_KINDS = ("system", "CLAUDE.md", "MCP", "skill", "agent", "MCP tool")
# state -> its narrow form (<= 10 columns); the e page explains each.
TOKEN_STATES = {
    "at start": "at start", "when used": "when used", "partly at start": "partly",
    "split unknown": "not split", "inferred at start": "inferred", "loaded": "loaded",
    "not loaded": "not loaded", "changed": "changed", "file gone": "file gone",
    "not recorded": "no record", "no tools": "no tools", "pending": "pending",
    "failed": "failed", "pre-approved": "approved", "not pre-approved": "unapproved",
    "denied": "denied", "not measurable": "no measure", "not measured": "unmeasured",
    "measuring": "measuring",
}
# Characters per token, measured 2026-12-09 against /context's own counts:
# MCP tool definitions (JSON) 2.8 to 3.6 (four tools), skill listing lines
# 2.87 (57 skills).
CHARS_PER_TOKEN = 3.0
SYSTEM_ROWS = (("System prompt", None), ("System tools", "System tools (deferred)"),
               ("MCP server instructions", None))


def estimate_tokens(chars):
    """Tokens of chars characters (CHARS_PER_TOKEN), or None."""
    if not isinstance(chars, int) or isinstance(chars, bool):
        return None
    return max(1, int(round(chars / CHARS_PER_TOKEN))) if chars else 0


def token_total(row):
    """at start + when used of a TokenRow (the numbers it has), or None
    when it has neither."""
    vals = [v for v in (row.at_start, row.when_used) if isinstance(v, int)]
    return sum(vals) if vals else None


def sort_token_rows(rows):
    """Most tokens first (at start + when used), rows without a number
    last; an MCP server's tools the same way."""
    rows.sort(key=lambda r: (token_total(r) is None, -(token_total(r) or 0),
                             TOKEN_KINDS.index(r.kind) if r.kind in TOKEN_KINDS else 99,
                             r.item.lower()))
    for r in rows:
        if r.children:
            sort_token_rows(r.children)
    return rows


def session_token_parts(transcript):
    """What a session's transcript recorded about its context, for
    token_usage: {"skills": names | UNKNOWN, "skill_chars": {name:
    characters of its listing line}, "agents": (types, built-in) |
    UNKNOWN, "mcp": sources.session_mcp_tools | UNKNOWN, "instructions":
    MCP servers that sent instructions | UNKNOWN, "claude_md": [(path,
    chars, chars now)] | UNKNOWN}. Names and lengths only: no text."""
    if not transcript:
        return UNKNOWN
    types, builtin = sources.loaded_agents(transcript)
    md = context_table(transcript)
    descs = sources.listing_descriptions(transcript)
    return {"skills": sources.loaded_skills(transcript),
            "skill_chars": {n: len("- %s: %s" % (n, v)) for n, v in descs.items()}
            if isinstance(descs, dict) else {},
            "agents": UNKNOWN if types is UNKNOWN else (types, builtin),
            "mcp": sources.session_mcp_tools(transcript),
            "instructions": sources.mcp_instruction_names(transcript),
            "claude_md": UNKNOWN if md is UNKNOWN else [
                (r[1], r[2], r[3]) for r in md if r[0] == "CLAUDE.md"]}


def _same_skill(ctx_name, listed):
    """Is /context's skill name the session listing's name? /context names
    an account-synced skill "docs" or "agent-handoff:agent-handoff" where
    the listing says "anthropic-skills:docs" (measured 2026-12-09)."""
    if ctx_name == listed:
        return True
    parts = ctx_name.split(":")
    bare = parts[0] if len(parts) == 1 else parts[1] if len(parts) == 2 \
        and parts[0] == parts[1] else None
    # Only the account-synced prefix: a bare "docs" is not "<plugin>:docs".
    return bare is not None and listed == "%s:%s" % (SYNCED_SKILL_PREFIX, bare)


def _skill_loaded(name, loaded):
    """Is a /context skill name in the session's listing (_same_skill)?"""
    return name in loaded or any(_same_skill(name, n) for n in loaded)


def _mark(row, loaded, recorded=True):
    """Session mode: set loaded and the state words of a row."""
    if not recorded:
        row.state = "not recorded"
        row.detail += (" The transcript has no record of this kind of item, so whether "
                       "the session loaded it is not known.")
        return row
    row.loaded = loaded
    row.state = "loaded" if loaded else "not loaded"
    if not loaded:
        row.detail += (" This session did not load it (its numbers are what a new session "
                       "in this folder would get).")
    return row


def _same_path(a, b):
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except (TypeError, ValueError, OSError):
        return a == b


def _system_rows(c, session):
    cats = {n: t for n, t, _ in c.categories}
    rows = []
    for name, deferred in SYSTEM_ROWS:
        if name not in cats and (deferred is None or deferred not in cats):
            continue
        r = TokenRow(key="system:" + name, item=name, kind="system",
                     at_start=cats.get(name), when_used=cats.get(deferred) if deferred else None,
                     state="loaded" if session else "at start",
                     detail="Claude Code's own %s, from /context." % name.lower())
        if deferred:
            r.detail = ("Claude Code's built-in tools: %s at the start, the deferred ones "
                        "(only their names at the start) when used." % fmt_k(r.at_start))
        elif name == "MCP server instructions":
            r.detail = ("The instructions MCP servers send, all servers together "
                        "(/context gives only the total).")
        rows.append(r)
    return rows


def _mcp_rows(c, d, mcp, instructions):
    """MCP server rows (with their tools as children). mcp: the session's
    sources.session_mcp_tools (None in project mode)."""
    session = mcp is not None
    recorded = session and mcp is not UNKNOWN and mcp["recorded"]
    always = set() if session else sources.mcp_always_load(d)
    cats = {n: t for n, t, _ in c.categories} if c else {}
    split_why = ("/context gives only totals (%s of all MCP tools at the start, %s when "
                 "used), not which tools: its tokens are shown under when used, where "
                 "most MCP tokens are." % (fmt_k(cats.get(CTX_LOADED)),
                                           fmt_k(cats.get(CTX_DEFERRED))))
    servers = {}    # prefix -> TokenRow
    names = {}      # prefix -> server name

    for m in c.servers if c else []:
        names[m.prefix] = m.name
    if recorded:
        for pre, name in mcp["servers"].items():
            names.setdefault(pre, name)
    for name in instructions if isinstance(instructions, set) else ():
        names.setdefault(sources.mcp_tool_prefix(name), name)

    def server(pre):
        if pre not in servers:
            name = names.get(pre, pre)
            servers[pre] = TokenRow(key="MCP:" + name, item=name, kind="MCP")
        return servers[pre]

    def tool_row(pre, short, full):
        return TokenRow(key="MCP tool:" + full, item=short, kind="MCP tool")

    seen = set()
    for m in c.servers if c else []:
        srv = server(m.prefix)
        for short, tok, on in m.tools:
            full = "mcp__%s__%s" % (m.prefix, short)
            seen.add(full)
            t = tool_row(m.prefix, short, full)
            if recorded:
                if full in mcp["start"]:
                    t.at_start, t.state, t.loaded = tok, "loaded", True
                    t.detail = "This session had its full definition from the start."
                elif full in mcp["deferred"]:
                    t.when_used, t.state, t.loaded = tok, "when used", True
                    t.detail = ("Deferred in this session: only its name was in context "
                                "until it was used.")
                else:
                    t.loaded, t.state = False, "not loaded"
                    t.at_start, t.when_used = (tok, None) if on is True else (None, tok)
                    t.detail = ("This session did not have it (a new session in this "
                                "folder would).")
            elif on is True:
                t.at_start, t.state = tok, "at start"
                t.detail = "Its definition is in context from the start."
            elif on is False:
                t.when_used, t.state = tok, "when used"
                t.detail = "Deferred: only its name is in context until it is used."
            elif m.name in always:
                t.at_start, t.state = tok, "inferred at start"
                t.detail = ("Its server is set to alwaysLoad, so its tools are inferred to "
                            "load at the start (/context does not say per tool).")
            else:
                t.when_used, t.state = tok, "split unknown"
                t.detail = split_why
            if session and not recorded:
                t.state = "not recorded"
                t.detail = ("The transcript has no tool records, so whether the session "
                            "loaded it is not known. " + t.detail)
            srv.children.append(t)
    if recorded:
        for full, chars in mcp["start"].items():
            if full in seen:
                continue
            parts = full.split("__")
            if len(parts) < 3:
                continue
            t = tool_row(parts[1], "__".join(parts[2:]), full)
            t.at_start, t.estimate = estimate_tokens(chars), chars is not None
            t.state, t.loaded = "loaded", True
            t.detail = ("This session had its full definition from the start; this folder's "
                        "/context does not list it, so its tokens are estimated from the "
                        "length of its definition." if chars is not None else
                        "This session had it from the start; its size was not recorded.")
            server(parts[1]).children.append(t)
            seen.add(full)
        for full in sorted(mcp["deferred"] - seen):
            parts = full.split("__")
            if len(parts) < 3:
                continue
            t = tool_row(parts[1], "__".join(parts[2:]), full)
            t.state, t.loaded = "when used", True
            t.detail = ("Deferred in this session: only its name was in context until "
                        "used. This folder's /context does not list it: size not measured.")
            server(parts[1]).children.append(t)
    if c:
        for name, status in c.not_listed:
            names.setdefault(sources.mcp_tool_prefix(name), name)
            srv = server(sources.mcp_tool_prefix(name))
            if not srv.children:
                srv.state = status if status in ("pending", "failed") else "no tools"
                srv.detail = ("Claude Code listed it with no tools in /context (%s): it was "
                              "still connecting or failed, so its size is not measured."
                              % status)
    if isinstance(instructions, set):
        for name in instructions:
            server(sources.mcp_tool_prefix(name))

    out = []
    for pre, srv in servers.items():
        kids = srv.children
        for attr in ("at_start", "when_used"):
            vals = [getattr(k, attr) for k in kids if isinstance(getattr(k, attr), int)]
            setattr(srv, attr, sum(vals) if vals else None)
        srv.estimate = any(k.estimate for k in kids)
        states = {k.state for k in kids}
        sent = isinstance(instructions, set) and srv.item in instructions
        if session:
            if any(k.state == "loaded" for k in kids) or sent:
                srv.loaded, srv.state = True, "loaded"
            elif any(k.loaded for k in kids):
                srv.loaded, srv.state = True, "when used"
            elif not recorded and not srv.state:
                srv.state = "not recorded"
            elif kids:
                srv.loaded, srv.state = False, "not loaded"
            srv.detail = srv.detail or "%s%s" % (sources._plural(len(kids), "tool"), (
                "; it sent instructions in this session." if sent else "."))
        elif kids:
            if len(states) == 1:
                srv.state = states.pop()
            elif states <= {"at start", "when used"}:
                srv.state = "partly at start"
            else:
                srv.state = "split unknown"
            n_start = sum(1 for k in kids if isinstance(k.at_start, int))
            srv.detail = "%s, %d at the start." % (sources._plural(len(kids), "tool"), n_start)
            if srv.state == "split unknown":
                srv.detail = "%s. %s" % (sources._plural(len(kids), "tool"), split_why)
            elif srv.state == "inferred at start":
                srv.detail = ("%s; alwaysLoad is set, so all are inferred to load at the "
                              "start." % sources._plural(len(kids), "tool"))
        out.append(srv)
    return out


def token_usage(dir, ctx, session=None, parts=None):
    """TokenUsage of dir (project mode), or of a session in it (session
    mode: session is its id, parts its session_token_parts). ctx: the
    folder's context_start (ContextStart, NOT_TRUSTED or UNKNOWN). Numbers
    come from /context; estimates (~) only where it does not list an item
    the session had. Never raises on missing parts: rows say why."""
    d = _norm(dir)
    c = ctx if isinstance(ctx, ContextStart) else None
    smode = session is not None
    p = parts if isinstance(parts, dict) else None
    out = TokenUsage(mode="session" if smode else "project", dir=d,
                     context=ctx if c or ctx is NOT_TRUSTED else UNKNOWN,
                     session_id=session, recorded=p is not None)
    rows = _system_rows(c, smode) if c else []

    # skills
    loaded = p["skills"] if p else UNKNOWN
    have = set(loaded) if isinstance(loaded, list) else None
    matched = set()
    for s in c.skills if c else []:
        r = TokenRow(key="skill:" + s["name"], item=s["name"], kind="skill",
                     at_start=s["tokens"], state="at start",
                     detail="Its name and description are listed from the start; its full "
                            "text loads when it runs (not measured).")
        if smode:
            _mark(r, have is not None and _skill_loaded(s["name"], have), have is not None)
            if have is not None:
                matched |= {n for n in have if _same_skill(s["name"], n)}
        rows.append(r)
    chars = p.get("skill_chars") or {} if p else {}
    for n in sorted((have or set()) - matched):
        est = estimate_tokens(chars.get(n))
        rows.append(TokenRow(key="skill:" + n, item=n, kind="skill", state="loaded",
                             at_start=est, estimate=est is not None, loaded=True,
                             detail="Listed in this session; this folder's /context does "
                             "not list it now, so %s." % (
                                 "its tokens are estimated from its listing line (%d "
                                 "characters)" % chars[n] if est is not None
                                 else "its size is not measured")))

    # agents
    ag = p["agents"] if p else UNKNOWN
    types, builtin = ag if ag is not UNKNOWN else (None, set())
    for a in c.agents if c else []:
        r = TokenRow(key="agent:" + a["name"], item=a["name"], kind="agent",
                     at_start=a["tokens"], state="at start",
                     detail="Its description is listed from the start; it runs in a "
                            "subagent's own context.")
        if smode:
            _mark(r, types is not None and a["name"] in types, types is not None)
        rows.append(r)
    for n in sorted((types or set()) - builtin - {a["name"] for a in (c.agents if c else [])}):
        rows.append(TokenRow(key="agent:" + n, item=n, kind="agent", state="loaded",
                             loaded=True, detail="Listed in this session; this folder's "
                             "/context does not list it now, so its size is not measured."))

    # CLAUDE.md and other memory files
    md = p["claude_md"] if p else UNKNOWN
    srows = md if isinstance(md, list) else []
    for f in c.memory_files if c else []:
        kind = " (%s)" % f["type"] if isinstance(f.get("type"), str) else ""
        r = TokenRow(key="CLAUDE.md:" + f["name"], item=f["name"], kind="CLAUDE.md",
                     at_start=f["tokens"], state="at start",
                     detail="A memory file%s read at the start." % kind)
        if smode:
            hit = next((x for x in srows if _same_path(x[0], f["name"])), None)
            _mark(r, hit is not None, isinstance(md, list))
            if hit is not None:
                _md_state(r, hit)
        rows.append(r)
    for path, chars, now in srows:
        if any(_same_path(path, f["name"]) for f in (c.memory_files if c else [])):
            continue
        r = TokenRow(key="CLAUDE.md:%s" % path, item=str(path), kind="CLAUDE.md",
                     at_start=estimate_tokens(chars), estimate=isinstance(chars, int),
                     loaded=True, state="loaded",
                     detail="Read at the start of this session; this folder's /context does "
                            "not list it now, so its tokens are estimated from its %s "
                            "characters." % ("{:,}".format(chars) if isinstance(chars, int)
                                             else "unknown"))
        _md_state(r, (path, chars, now))
        rows.append(r)

    rows += _mcp_rows(c, d, (p["mcp"] if p else UNKNOWN) if smode else None,
                      p["instructions"] if p else UNKNOWN)
    out.rows = sort_token_rows(rows)
    out.notes = _token_notes(out, ctx)
    return out


def _md_state(row, srow):
    """A CLAUDE.md row of a session: changed since the session read it?"""
    path, chars, now = srow
    if now is UNKNOWN:
        row.state = "file gone"
        row.detail += " The file is gone or cannot be read now."
    elif context_changed(("CLAUDE.md", path, chars, now)):
        row.state = "changed"
        row.detail += (" Changed since the session started: %s characters then, %s now "
                       "(the session still has the version from its start; a new "
                       "session reads the new text)." % (
                           "{:,}".format(chars), "{:,}".format(now)))


def _token_notes(u, ctx):
    notes = []
    if ctx is NOT_TRUSTED:
        notes.append("Numbers: not measured: folder not trusted (press m in the project "
                     "view, or cck context-start --allow-untrusted).")
    elif not isinstance(ctx, ContextStart):
        notes.append("Numbers: unknown: Claude Code's /context failed, timed out or printed "
                     "nothing cck can read here.")
    else:
        notes.append("Numbers: Claude Code's /context in %s (a new session there, hooks "
                     "off), %s tokens at the start." % (u.dir, fmt_k(ctx.total)))
        if not ctx.split_known and ctx.servers:
            notes.append("MCP: /context gives only the totals of the tools at the start and "
                         "when used, not which tools: in project view a server's tokens are "
                         "under when used, state 'split unknown' (session view knows from "
                         "the transcript).")
    if u.mode == "session":
        notes.append("Session marks: from the transcript (skill listing, agent listing, "
                     "MCP instructions, prompt snapshot and deferred tools records). "
                     "'not loaded': this session did not have it; 'changed': a CLAUDE.md "
                     "edited since the session read it." if u.recorded else
                     "Session marks: the transcript cannot be read.")
    if any(r.estimate or any(k.estimate for k in r.children) for r in u.rows):
        notes.append("~: estimated from characters (about %.1f per token), for items the "
                     "session had that /context does not list." % CHARS_PER_TOKEN)
    notes.append("when used: deferred tools (only their names at the start). A skill's "
                 "full text when it runs is not measured.")
    return notes


REMOTE_PROMPT = "Remote-control prompt"


def remote_token_usage(dir, ctx, sess, entry, prev=None):
    """TokenUsage of a running remote-control session (sess: remote.public
    form): the folder's rows (project mode) plus claude-code-remote with
    each tool marked pre-approved or not, the appended prompt, and
    claude-artifacts (not measurable). entry: remote.measure's result, or
    None while it runs; prev: the measurement before (before / after)."""
    u = token_usage(dir, ctx)
    u.mode = "remote"
    u.remote = {"session": sess, "entry": entry, "previous": prev}
    rows = [r for r in u.rows if r.item not in (remote.REMOTE_SERVER, REMOTE_PROMPT)]
    allowed = set(sess.get("allowed") or [])
    srv = TokenRow(key="MCP:" + remote.REMOTE_SERVER, item=remote.REMOTE_SERVER, kind="MCP")
    prompt = TokenRow(key="system:" + REMOTE_PROMPT, item=REMOTE_PROMPT, kind="system")
    prompt.detail = ("The system prompt remote-control appends to every session it starts "
                     "(--append-system-prompt-file, %s). It is written for cloud "
                     "containers, not for a session on your own machine; cck cannot "
                     "remove it (see 'report to Claude Code')." % (
                         "{:,} bytes".format(sess["append_bytes"]) if isinstance(
                             sess.get("append_bytes"), int) else "size unknown"))
    if entry is None:
        srv.state = prompt.state = "measuring"
        srv.detail = ("Measuring: Claude Code's /context runs %d times with only this "
                      "session's MCP config, with and without its prompt." % (2 * remote.RUNS))
        prompt.detail = srv.detail + " " + prompt.detail
    elif "why" in entry:
        srv.state = prompt.state = "not measured"
        srv.detail = entry["why"][0].upper() + entry["why"][1:] + "."
        prompt.detail = srv.detail + " " + prompt.detail
    else:
        tools = entry.get("tools") or {}
        rules = entry.get("deny") or []
        est = bool(entry.get("estimated"))
        for t, n in tools.items():
            ok = t in allowed
            srv.children.append(TokenRow(
                key="MCP tool:mcp__%s__%s" % (remote.REMOTE_SERVER, t), item=t,
                kind="MCP tool", at_start=n, estimate=est,
                state="pre-approved" if ok else "not pre-approved",
                detail=("remote-control pre-approves it (--allowedTools); it loads at the "
                        "start like every tool of this server." if ok else
                        "remote-control does not pre-approve it, but it still loads at the "
                        "start (alwaysLoad). A deny rule removes it: p makes a profile.")))
        old = (prev or {}).get("tools") or {}
        for t in sorted(set(old) - set(tools)):
            if remote.denied(t, rules):
                srv.children.append(TokenRow(
                    key="MCP tool:mcp__%s__%s" % (remote.REMOTE_SERVER, t), item=t,
                    kind="MCP tool", state="denied",
                    detail="Denied in this folder's settings: gone from the session. It "
                           "took %s tokens at the start before the deny." % fmt_k(old[t])))
        srv.at_start = sum(tools.values()) if tools else None
        srv.estimate = est
        un = remote.unapproved(entry, allowed)
        missing = sorted(allowed - set(tools) - set(old))
        if not tools and entry.get("status") == "left out":
            srv.state = "not measured"
            srv.detail = ("Not measured: %s, and this session's transcript has no record of "
                          "its tools to estimate from." % remote.LEFT_OUT)
        elif not tools:
            srv.state = "not measured"
            srv.detail = ("Not measured: /context listed no tools of it (%s)." % (
                entry.get("status") or "no tools"))
        else:
            srv.state = "at start"
            srv.detail = ("remote-control loads all %d tools at the start (alwaysLoad, "
                          "with no option to turn that off). " % len(tools))
            srv.detail += ("%d are not pre-approved: denying them would save %s tokens "
                           "(p makes a profile)." % (len(un), fmt_k(sum(un.values())))
                           if un else "All of them are pre-approved.")
            if missing:
                srv.detail += (" Pre-approved but not offered by the server: %s."
                               % ", ".join(missing))
            if est:
                srv.detail += (" ~: estimated from the length of each tool's definition in "
                               "this session's transcript (%s, so /context cannot list "
                               "them)." % remote.LEFT_OUT)
        if isinstance(entry.get("append_tokens"), int) and entry["append_tokens"] <= 0:
            prompt.at_start = 0
            prompt.state = "at start"
            prompt.detail = ("Too small to measure: the totals with it were not larger than "
                             "without it (median of %d runs each; the totals vary a little "
                             "from run to run). " % remote.RUNS) + prompt.detail
        elif isinstance(entry.get("append_tokens"), int):
            prompt.at_start = entry["append_tokens"]
            prompt.state = "at start"
            prompt.detail = ("%s tokens: the difference of the totals with and without "
                             "it (median of %d runs each). " % (
                                 "{:,}".format(prompt.at_start), remote.RUNS)) + prompt.detail
        else:
            prompt.state = "not measured"
            prompt.detail = ("Not measured: some /context runs failed. " + prompt.detail)
    art = TokenRow(key="MCP:" + remote.ARTIFACTS_SERVER, item=remote.ARTIFACTS_SERVER,
                   kind="MCP", state="not measurable", detail=remote.ARTIFACTS_WHY)
    rows = [r for r in rows if r.item != remote.ARTIFACTS_SERVER]
    u.rows = sort_token_rows(rows + [srv, prompt, art])
    u.notes = _remote_notes(u, sess, entry, prev) + u.notes
    return u


def _remote_notes(u, sess, entry, prev):
    notes = ["Remote-control session in %s: the folder's numbers (a new session there) "
             "plus what remote-control adds: its own MCP server claude-code-remote, its "
             "appended prompt, and claude-artifacts." % u.dir]
    if isinstance(entry, dict) and "why" not in entry:
        notes.append("Measured %s: /context with only this session's --mcp-config (hooks "
                     "off), %d runs with its prompt and %d without; the prompt is the "
                     "difference of the totals.%s" % (
                         entry.get("measured_at", "?"), remote.RUNS, remote.RUNS,
                         " Totals varied between runs by up to %s tokens." % fmt_k(max(
                             v for v in entry["spread"].values() if isinstance(v, int)))
                         if any(isinstance(v, int) and v for v in
                                (entry.get("spread") or {}).values()) else
                         " The runs agreed."))
        if entry.get("failed_runs"):
            notes.append("%d of %d runs failed; the others were used." % (
                entry["failed_runs"], 2 * remote.RUNS))
        before, now = remote.remote_total(prev), remote.remote_total(entry)
        if before is not None and now is not None:
            notes.append("Before / after: claude-code-remote and its prompt took %s tokens "
                         "(%s), now %s." % (fmt_k(before), prev.get("measured_at", "?"),
                                            fmt_k(now)))
    names = [s["name"] for s in (sess.get("mcp") or {}).get("servers") or []]
    heads = sorted({h for s in (sess.get("mcp") or {}).get("servers") or []
                    for h in s.get("headers") or []})
    if names:
        notes.append("Its mcp.json (read only; never changed by cck) names %s; headers %s "
                     "(values not shown)." % (", ".join(names), ", ".join(heads) or "none"))
    notes.append("Pre-approved by remote-control (--allowedTools): %s." % (
        ", ".join(sess.get("allowed") or []) or "none"))
    return notes


def token_usage_json(u):
    """A TokenUsage as the JSON object of cck tokens --json."""
    def row(r):
        return {"item": r.item, "kind": r.kind, "at_start": r.at_start,
                "when_used": r.when_used, "estimate": r.estimate, "state": r.state,
                "loaded": r.loaded, "detail": r.detail,
                "children": [row(k) for k in r.children]}
    ctx = u.context
    return to_jsonable({
        "mode": u.mode, "dir": u.dir, "session": u.session_id, "transcript": u.transcript,
        "measured": "yes" if isinstance(ctx, ContextStart) else (
            NOT_TRUSTED.json if ctx is NOT_TRUSTED else UNKNOWN.json),
        "total": ctx.total if isinstance(ctx, ContextStart) else None,
        "max": ctx.max if isinstance(ctx, ContextStart) else None,
        "rows": [row(r) for r in u.rows], "notes": u.notes,
        **({"remote": u.remote} if u.remote is not None else {})})


def find_transcript(session_id):
    """The transcript <id>.jsonl of a session id (or a prefix of exactly
    one id) in any ~/.claude/projects directory; None if none or several."""
    if not session_id or "/" in session_id or session_id.startswith("."):
        return None
    base = os.path.join(sources.claude_dir(), "projects")
    found = []
    try:
        dirs = sorted(os.listdir(base))
    except OSError:
        return None
    for name in dirs:
        for t in sources.dir_transcripts(os.path.join(base, name)):
            stem = os.path.basename(t)[:-len(".jsonl")]
            if stem == session_id:
                return t
            if stem.startswith(session_id):
                found.append(t)
    return found[0] if len(found) == 1 else None


def prefetch_tokens(states):
    """Run "plugin details" for every installed plugin of states (the tok
    column), concurrently; results land in the sources memo."""
    sources.prefetch_plugin_details([_details_args(st.plugin) for st in states
                                     if st.plugin.installed is True])


def cached_tokens(st):
    """(known, tokens) of a PluginState from the plugin details already
    fetched or cached on disk; never runs claude. known is False while
    "plugin details" has not run for an installed plugin."""
    if st.plugin.installed is not True:
        return True, UNKNOWN
    found, det = sources._details_cached(*_details_args(st.plugin))
    if not found:
        return False, UNKNOWN
    return True, UNKNOWN if det is UNKNOWN else det.always_on_tokens


# ---------------------------------------------------------------- skill overrides

# Override kinds: how skillOverrides applies to a skill (see module docstring).
KIND_PLUGIN = "plugin"     # ignored
KIND_PLAIN = "plain"       # merged settings, exact name, local > project > user


def _override_kind(skill):
    """Return (kind, untested_text or None) for a Skill."""
    pid = skill.plugin_id or ""
    if pid.endswith(BUILTIN_SUFFIX):
        return KIND_PLAIN, "built-in plugin skills"
    if pid:
        if pid.endswith("@" + SYNCED_SCOPE):
            return KIND_PLUGIN, "skills of account-synced plugins"
        return KIND_PLUGIN, None
    if skill.source == LAYER_ACCOUNT:
        return KIND_PLAIN, "account-synced skills"
    if skill.source == LAYER_PROJECT_SKILLS:
        return KIND_PLAIN, "project skills"
    if skill.source in (LAYER_USER_COMMANDS, LAYER_PROJECT_COMMANDS):
        return KIND_PLAIN, "commands"
    return KIND_PLAIN, None


def _skill_override(name, layers, home):
    """Plain rule: (value, layer) for an exact skill name, local > project >
    user. value None if unset; UNKNOWN if an unreadable layer comes first."""
    chain = [(LAYER_LOCAL, _layer_value(layers.get(LAYER_LOCAL), name, "skill_overrides"))]
    if not home:
        chain.append((LAYER_PROJECT, _layer_value(layers.get(LAYER_PROJECT), name,
                                                  "skill_overrides")))
    chain.append((LAYER_USER, _layer_value(layers.get(LAYER_USER), name,
                                           "skill_overrides")))
    return _first_set(chain)


def _override_keys(skill):
    """skillOverrides keys looked up for a Skill, in order. Non-plugin skills
    (user, bundled, account-synced, built-in plugin) use the name without its
    "prefix:" part; plugin skills are checked under the full name, then the
    bare one (both are ignored, but a value set either way is reported)."""
    kind, _ = _override_kind(skill)
    if kind == KIND_PLUGIN:
        return [k for k in dict.fromkeys((skill.name, skill.short)) if k]
    return [skill.short or skill.name]


def _layer_override(layer, keys):
    """Value of the first of keys set in one layer (None / UNKNOWN as in
    _layer_value)."""
    for key in keys:
        value = _layer_value(layer, key, "skill_overrides")
        if value is not None:
            return value
    return None


def _override_chain(skill, layers, home):
    """[(layer name, value)] highest priority first, with the same key rule
    for the decision and the explanation rows."""
    keys = _override_keys(skill)
    names = [LAYER_LOCAL] + ([] if home else [LAYER_PROJECT]) + [LAYER_USER]
    return [(n, _layer_override(layers.get(n), keys)) for n in names]


def _effective_override(skill, layers, home):
    """Return (value, layer, ignored) for a Skill: value/layer as in
    _skill_override; ignored is a value set but without effect (plugin skills)."""
    kind, _ = _override_kind(skill)
    chain = _override_chain(skill, layers, home)
    if kind == KIND_PLUGIN:
        raw = next((v for _, v in chain if isinstance(v, str)), None)
        return None, None, raw
    value, layer = _first_set(chain)
    return value, layer, None


def _override_note(skill, layer, plugin_off=False):
    """Caveat for an override decision, or "". plugin_off: the owning plugin
    is already off, so the note does not suggest turning it off."""
    kind, untested = _override_kind(skill)
    if kind == KIND_PLUGIN:
        return (PLUGIN_OVERRIDE_NOTE + ("" if plugin_off else TURN_OFF_HINT)
                + (" " + UNTESTED_NOTE % untested if untested else ""))
    if untested:
        return UNTESTED_NOTE % untested
    if layer == LAYER_USER:
        return USER_LAYER_NOTE
    return ""


def _override_reasons(skill, layers, home):
    kind, _ = _override_kind(skill)
    keys = _override_keys(skill)
    _, decider, _ = _effective_override(skill, layers, home)
    key = "skillOverrides[%s]" % " or ".join(keys)
    out = []
    for lname in (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL):
        layer = layers.get(lname)
        value = _layer_override(layer, keys)
        path = layer.path if layer else None
        if lname == LAYER_PROJECT and home:
            note = "same file as user settings (home directory)"
        elif value is UNKNOWN:
            note = "file could not be read"
        elif value is None:
            note = "skillOverrides not set"
        elif kind == KIND_PLUGIN:
            note = "set to %r but ignored: skillOverrides has no effect on plugin skills" % value
        else:
            note = "skillOverrides sets %r" % value
        out.append(LayerReason(lname, path, value, note, key=key,
                               decides=kind != KIND_PLUGIN and lname == decider))
    return out


# ---------------------------------------------------------------- expected skills

# Markers in ExpectedSkills.unknown_plugins for sources that are not plugins.
PLUGIN_LIST_UNKNOWN = "(claude plugin list failed)"
USER_SKILLS_UNKNOWN = "(user skills directory unreadable)"
PROJECT_SKILLS_UNKNOWN = "(project skills directory unreadable)"
USER_COMMANDS_UNKNOWN = "(user commands directory unreadable)"
PROJECT_COMMANDS_UNKNOWN = "(project commands directory unreadable)"
# Sources of bare (unprefixed) names: if one cannot be read, a loaded bare
# name may come from it.
BARE_UNKNOWN = (USER_SKILLS_UNKNOWN, PROJECT_SKILLS_UNKNOWN, USER_COMMANDS_UNKNOWN,
                PROJECT_COMMANDS_UNKNOWN)


def _with_usage(skills, table):
    if skills is not UNKNOWN:
        for s in skills:
            s.usage = _skill_usage(table, s.name)
    return skills


def _user_skills():
    return _with_usage(sources.user_skills(), sources.usage().get("skills", UNKNOWN))


def _synced_skills():
    return _with_usage(sources.synced_skills(), sources.usage().get("skills", UNKNOWN))


def _dir_groups(d):
    """[(marker, project skills), (marker, user commands), (marker, project
    commands)] for directory d (None: no project groups); each list may be
    UNKNOWN."""
    table = sources.usage().get("skills", UNKNOWN)
    return [
        (PROJECT_SKILLS_UNKNOWN, _with_usage(sources.project_skills(d), table)
         if d is not None else []),
        (USER_COMMANDS_UNKNOWN, _with_usage(sources.user_commands(), table)),
        (PROJECT_COMMANDS_UNKNOWN, _with_usage(sources.project_commands(d), table)
         if d is not None else []),
    ]


def _bundled_off_value(layer):
    """disableBundledSkills in one settings layer: True / False, None if not
    set (or no layer), UNKNOWN if the file cannot be read or the value is
    not a boolean."""
    if layer is None:
        return None
    data = getattr(layer, "data", None)
    if data is UNKNOWN:
        return UNKNOWN
    if not isinstance(data, dict) or "disableBundledSkills" not in data:
        return None
    v = data["disableBundledSkills"]
    return v if isinstance(v, bool) else UNKNOWN


BUNDLED_OFF_UNKNOWN = ("disableBundledSkills is unknown (a settings file could not be "
                       "read or its value is not true or false)")


def _bundled_off(layers, home):
    """(True | False | None | UNKNOWN, layer) for disableBundledSkills,
    local > project > user (the later layer wins), as for skillOverrides.
    UNKNOWN: callers must treat bundled skills as unknown, not as on."""
    chain = [(LAYER_LOCAL, _bundled_off_value(layers.get(LAYER_LOCAL)))]
    if not home:
        chain.append((LAYER_PROJECT, _bundled_off_value(layers.get(LAYER_PROJECT))))
    chain.append((LAYER_USER, _bundled_off_value(layers.get(LAYER_USER))))
    return _first_set(chain)


def _bundled_off_reasons(layers, home):
    """LayerReason rows for disableBundledSkills."""
    value, decider = _bundled_off(layers, home)
    out = []
    for lname in (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL):
        layer = layers.get(lname)
        v = _bundled_off_value(layer)
        if lname == LAYER_PROJECT and home:
            note = "same file as user settings (home directory)"
        elif v is UNKNOWN:
            note = "file could not be read or value malformed"
        elif v is None:
            note = "disableBundledSkills not set"
        else:
            note = "disableBundledSkills is %s" % ("true" if v else "false")
        out.append(LayerReason(lname, layer.path if layer else None, v, note,
                               key="disableBundledSkills",
                               decides=value is True and lname == decider))
    return out


def _expected(cwd):
    states, layers, home, list_ok = _states(cwd, with_tokens=False)
    exp = ExpectedSkills(cwd=_norm(cwd))
    if not list_ok:
        exp.unknown_plugins.append(PLUGIN_LIST_UNKNOWN)
    candidates = []
    for st in states:
        if st.effective is not True:
            if st.effective is UNKNOWN and st.plugin.installed is not False:
                exp.unknown_plugins.append(st.plugin.id)
            continue
        if st.skills is UNKNOWN:
            exp.unknown_plugins.append(st.plugin.id)
            continue
        for s in st.skills:
            s.source = st.src   # the layer that turned the plugin on
        candidates.extend(st.skills)
    user = _user_skills()
    if user is UNKNOWN:
        exp.unknown_plugins.append(USER_SKILLS_UNKNOWN)
    else:
        candidates.extend(user)
    for marker, group in _dir_groups(exp.cwd):
        if group is UNKNOWN:
            exp.unknown_plugins.append(marker)
        else:
            candidates.extend(group)
    synced = _synced_skills()
    if synced is UNKNOWN:
        exp.unknown_plugins.append(SYNCED_SKILL_PREFIX)
    else:
        candidates.extend(synced)
    seen = set()
    for s in candidates:
        if s.name in seen:
            # The same bare name from two sources: the first one wins
            # (personal over project, skill over command; see _shadow).
            continue
        seen.add(s.name)
        s.override, _, s.override_ignored = _effective_override(s, layers, home)
        (exp.excluded if s.override in SKILL_OVERRIDE_HIDDEN else exp.skills).append(s)
    return exp, states, layers, home


def expected_skills(cwd):
    return _expected(cwd)[0]


def _diffs(loaded, exp, states, layers, home, bundled=None, skipped=None, deferred=None):
    """Diffs between loaded and expected names. Names that cannot be judged
    are appended to skipped (list of NotCompared) with the reason: loaded
    names from an unknown source, and expected skills of the plugins in
    deferred ({plugin id: reason}), which this session may never load."""
    bundled = bundled or {}
    deferred = deferred or {}
    skipped = skipped if skipped is not None else []

    def skip(name, why, status):
        skipped.append(NotCompared(name, "loaded; %s, so it is not compared." % why, status))

    def unknown_text():
        return ", ".join(exp.unknown_plugins) or "none"

    expected = {s.name: s for s in exp.skills}
    excluded = {s.name: s for s in exp.excluded}
    by_name = {st.plugin.name: st for st in states}
    unknown_names = {_split_id(pid)[0] for pid in exp.unknown_plugins}
    list_unknown = PLUGIN_LIST_UNKNOWN in exp.unknown_plugins
    # A bare loaded name may come from a source we could not read.
    bare_unknown = list_unknown or any(m in exp.unknown_plugins for m in BARE_UNKNOWN) or any(
        _is_builtin(st.plugin) and st.plugin.id in exp.unknown_plugins for st in states)
    builtin_off = {s.name: st for st in states
                   if _is_builtin(st.plugin) and st.effective is False
                   and st.skills is not UNKNOWN for s in st.skills}
    plugin_src = {st.plugin.id: st.src for st in states}
    loaded_set = set(loaded)
    out = []
    for name, s in expected.items():
        if name in loaded_set:
            continue
        if s.plugin_id in deferred:
            skipped.append(NotCompared(name, deferred[s.plugin_id], ST_DEFERRED))
            continue
        if s.plugin_id:
            src = plugin_src.get(s.plugin_id, UNKNOWN)
            why = "plugin %s is on (%s) but this skill is not loaded yet." % (
                s.plugin_id, LAYER_TEXT.get(src, "unknown layer"))
        else:
            src = s.source
            why = "available from %s but not loaded yet." % LAYER_TEXT.get(src, src)
        out.append(SkillDiff(name, DIFF_ADD, src, VERDICT_ADD + why, ST_NOT_YET))
    for name in loaded:
        if name in expected:
            continue
        if name in excluded:
            s = excluded[name]
            _, layer, _ = _effective_override(s, layers, home)
            out.append(SkillDiff(name, DIFF_REMOVE, layer, _hidden_reason(
                s.override, layer, None, _override_note(s, layer)), ST_OVERRIDE))
            continue
        prefix = name.split(":", 1)[0] if ":" in name else None
        if prefix is None:
            if name in builtin_off:
                st = builtin_off[name]
                out.append(SkillDiff(name, DIFF_REMOVE, LAYER_BUILTIN,
                                     VERDICT_REMOVE + "built-in plugin %s is off."
                                     % st.plugin.id, ST_PLUGIN_OFF))
                continue
            if name in bundled:
                value, layer = _skill_override(name, layers, home)
                if value is UNKNOWN:
                    skip(name, "skillOverrides could not be read", ST_OVERRIDE_UNK)
                    continue
                if value in SKILL_OVERRIDE_HIDDEN:
                    out.append(SkillDiff(name, DIFF_REMOVE, layer, _hidden_reason(
                        value, layer, bundled_text(bundled[name]),
                        "" if layer != LAYER_USER else USER_LAYER_NOTE), ST_OVERRIDE))
                    continue
                off, olayer = _bundled_off(layers, home)
                if off is True:
                    out.append(SkillDiff(name, DIFF_REMOVE, olayer, (
                        "%sdisableBundledSkills is true in %s (%s). %s" % (
                            VERDICT_REMOVE, LAYER_TEXT.get(olayer, "unknown layer"),
                            bundled_text(bundled[name]), BUNDLED_OFF_NOTE)), ST_BUNDLED_OFF))
                elif off is UNKNOWN:
                    # Not counted as matching: it may be off (model.py: an
                    # unknown is never replaced by a value).
                    skip(name, BUNDLED_OFF_UNKNOWN, ST_BUNDLED_UNK)
                continue
            if bare_unknown or name in unknown_names:
                # May come from a source whose skills are unknown.
                skip(name, "it may come from a source whose skill list is unknown (%s)"
                     % unknown_text(), ST_SOURCE_UNK)
                continue
            out.append(SkillDiff(name, DIFF_UNEXPLAINED, UNKNOWN,
                                 VERDICT_UNEXPLAINED + "loaded, but no installed plugin or "
                                 "skill folder provides it, and the program file of no "
                                 "Claude Code version cck has examined contains it (a "
                                 "restart does not change that).",
                                 ST_NO_SOURCE))
            continue
        st = by_name.get(prefix)
        if prefix in unknown_names:
            pid = st.plugin.id if st is not None else prefix
            skip(name, "the skill list or state of plugin %s is unknown" % pid, ST_PLUGIN_UNK)
            continue
        if st is not None:
            if st.effective is False:
                why = "plugin %s is off here (%s)." % (
                    st.plugin.id, "not installed" if st.plugin.installed is False
                    else LAYER_TEXT.get(st.src, "unknown layer"))
                out.append(SkillDiff(name, DIFF_REMOVE, st.src, VERDICT_REMOVE + why,
                                     ST_UNINSTALLED if st.plugin.installed is False
                                     else ST_PLUGIN_OFF))
            elif st.effective is UNKNOWN:
                skip(name, "the state of plugin %s is unknown" % st.plugin.id, ST_PLUGIN_UNK)
            else:
                # Plugin on, but neither skills/ nor commands/*.md lists the
                # name (plugin_skills reads both): it may be an agent or a
                # nested command, or the plugin changed since the session
                # started. Not a certain diff.
                skip(name, "plugin %s lists no skill or command with this name (it may "
                     "be an agent or a nested command, or the plugin changed since the "
                     "session started)" % st.plugin.id, ST_UNLISTED)
            continue
        if prefix == SYNCED_SKILL_PREFIX:
            out.append(SkillDiff(name, DIFF_REMOVE, LAYER_ACCOUNT,
                                 VERDICT_REMOVE + "no longer in synced skills.", ST_UNSYNCED))
            continue
        if list_unknown:
            skip(name, "claude plugin list failed, so plugin %r cannot be checked" % prefix,
                 ST_LIST_UNK)
            continue
        out.append(SkillDiff(name, DIFF_UNEXPLAINED, UNKNOWN,
                             VERDICT_UNEXPLAINED + "loaded, but no installed plugin %r "
                             "provides it (a restart does not change that)." % prefix,
                             ST_NO_SOURCE))
    return out


# Status column codes (at most 8 columns): the essence of a row's reason;
# the src column names the layer and "e" shows the whole sentence.
ST_NOT_YET = "not yet"        # + : on, but not loaded yet
ST_OVERRIDE = "override"      # skillOverrides hides it (off / user-invocable-only)
ST_PLUGIN_OFF = "plug off"    # - : its plugin is off here
ST_UNINSTALLED = "uninst"     # - : its plugin is not installed
ST_BUNDLED_OFF = "bndl off"   # - : disableBundledSkills is true
ST_UNSYNCED = "unsynced"      # - : no longer in synced skills
ST_NO_SOURCE = "no src"       # ? : source not found
ST_DEFERRED = "kind/ver"      # n/c: this session's kind or version may not load it
ST_OLD_CC = "old CC"          # n/c: the same, and the session runs an older Claude Code
ST_OVERRIDE_UNK = "ovr unk"   # n/c: skillOverrides could not be read
ST_BUNDLED_UNK = "bndl unk"   # n/c: disableBundledSkills unknown
ST_SOURCE_UNK = "src unk"     # n/c: may come from a source whose skills are unknown
ST_PLUGIN_UNK = "plug unk"    # n/c: its plugin's skills or state are unknown
ST_UNLISTED = "unlisted"      # n/c: its plugin lists no skill of that name
ST_LIST_UNK = "list unk"      # n/c: claude plugin list failed
STATUS_TEXT = (
    (ST_NOT_YET, "on, but not loaded yet (+)"),
    (ST_OVERRIDE, "hidden by skillOverrides in the src layer"),
    (ST_PLUGIN_OFF, "its plugin is off here (src decides)"),
    (ST_UNINSTALLED, "its plugin is not installed"),
    (ST_BUNDLED_OFF, "disableBundledSkills is true in the src layer"),
    (ST_UNSYNCED, "no longer in account-synced skills"),
    (ST_NO_SOURCE, "loaded, but its source was not found (?)"),
    (ST_OLD_CC, "not loaded: this session's older Claude Code may not load it"),
    (ST_DEFERRED, "not loaded: this session kind or version may not load it"),
    (ST_OVERRIDE_UNK, "skillOverrides could not be read"),
    (ST_BUNDLED_UNK, "disableBundledSkills is unknown"),
    (ST_SOURCE_UNK, "may come from a source whose skills are unknown"),
    (ST_PLUGIN_UNK, "its plugin's skills or state are unknown"),
    (ST_UNLISTED, "its plugin lists no skill of this name"),
    (ST_LIST_UNK, "claude plugin list failed"),
)

# Diff reasons start with the verdict so that a cut-off line still says it.
# A skill changes only when the session restarts: /reload-plugins does not
# add or remove skills in a running session (live test, 2.1.339). It does
# re-list agents, so their verdicts name it.
VERDICT_ADD = "added by a restart: "
VERDICT_REMOVE = "dropped by a restart: "
VERDICT_AGENT_ADD = "added by /reload-plugins or a restart: "
VERDICT_AGENT_REMOVE = "dropped by /reload-plugins or a restart: "
VERDICT_UNEXPLAINED = "source not found: "


def _hidden_reason(value, layer, origin, note):
    text = "%sskillOverrides is %r in %s%s." % (
        VERDICT_REMOVE, value, LAYER_TEXT.get(layer, "unknown layer"),
        " (%s)" % origin if origin else "")
    return text + (" " + note if note else "")


def bundled_text(b):
    """'bundled with Claude Code 2.1.337' (or 'probably ...') for a Bundled.
    When the session's own executable was not on disk and another one was
    searched, both versions are named."""
    ver = b.version if isinstance(b.version, str) else "(version unknown)"
    ran = getattr(b, "session_version", None)
    notes = []
    if isinstance(ran, str) and ran != b.version:
        text = "bundled with Claude Code"
        notes.append("checked against %s; session ran %s" % (
            ver if isinstance(b.version, str) else "the claude on PATH, version unknown",
            ran))
    else:
        text = "bundled with Claude Code %s" % ver
    if b.evidence != EVIDENCE_DESC:
        text = "probably " + text
        notes.append("only its name or a short description match was found")
    other = getattr(b, "found_in", None)
    if other is not None:
        return elsewhere_text(b)
    return text + (" (%s)" % "; ".join(notes) if notes else "")


def elsewhere_text(b):
    """Why a skill found only in another version's program file counts as
    built in (Bundled.found_in set)."""
    other = "Claude Code " + b.found_in if isinstance(b.found_in, str) else "cached"
    ver = b.version if isinstance(b.version, str) else "the version searched"
    text = ("built in (Claude Code): found in another version's program file (%s), "
            "not in the program text of %s" % (other, ver))
    if b.evidence != EVIDENCE_DESC:
        text += "; only its name or a short description match was found"
    return text


def _count(diffs):
    if diffs is UNKNOWN:
        return UNKNOWN
    c = {DIFF_ADD: 0, DIFF_REMOVE: 0, DIFF_UNEXPLAINED: 0}
    for d in diffs:
        c[d.kind] += 1
    return c


def _count_agents(diffs):
    """{"+": n, "-": n}: the agents among the restart diff of _count (so
    the words do not call them skills); None when diffs is UNKNOWN."""
    if diffs is UNKNOWN:
        return None
    c = {DIFF_ADD: 0, DIFF_REMOVE: 0}
    for d in diffs:
        if getattr(d, "item", "skill") == "agent" and d.kind in c:
            c[d.kind] += 1
    return c


# ---------------------------------------------------------------- sessions

def _prepare(session, cache=None):
    """SessionDetail with loaded skills, MCP and expected skills, plus the
    expected-skill context (or None)."""
    detail = SessionDetail(session=session)
    if not session.transcript:
        return detail, None
    detail.mcp = sources.mcp_status(session.transcript)
    detail.loaded = sources.loaded_skills(session.transcript)
    if not session.cwd:
        return detail, None
    key = _norm(session.cwd)
    if cache is not None and key in cache:
        ctx = cache[key]
    else:
        ctx = _expected(session.cwd)
        if cache is not None:
            cache[key] = ctx
    detail.expected = ctx[0]
    return detail, ctx


def _bundled_request(detail, ctx):
    """(exe, version, {bare name: description}) of loaded names that no
    known source explains, or None."""
    if ctx is None or detail.loaded is UNKNOWN:
        return None
    exp, states = ctx[0], ctx[1]
    known = {s.name for s in exp.skills} | {s.name for s in exp.excluded}
    known |= {s.name for st in states if st.skills is not UNKNOWN for s in st.skills}
    names = [n for n in detail.loaded if ":" not in n and n not in known]
    if not names:
        return None
    exe, ver, ran = _executable_for(detail.session.transcript)
    if not exe:
        return None
    descs = sources.listing_descriptions(detail.session.transcript)
    descs = descs if isinstance(descs, dict) else {}
    return exe, ver, {n: descs.get(n, "") for n in names}, ran


def _executable_for(transcript):
    """(exe, exe version, session version or None) for a transcript. The
    session version is returned only when it differs from the executable's,
    i.e. the session's own executable is not on disk."""
    want = sources.transcript_version(transcript) if transcript else None
    exe, ver = sources.claude_executable(want)
    ran = want if isinstance(want, str) and want != ver else None
    return exe, ver, ran


def _attribute(detail, req):
    if req is None:
        return
    exe, ver, entries, ran = req
    found = sources.bundled_evidence(exe, entries)
    if not isinstance(found, dict):
        return
    detail.bundled = {n: Bundled(name=n, evidence=ev, version=ver, exe=exe,
                                 session_version=ran)
                      for n, ev in found.items() if ev}
    detail.bundled.update(_bundled_elsewhere(
        [n for n in entries if not found.get(n)], exe, ver, ran))


def _bundled_elsewhere(names, exe, ver, ran):
    """{name: Bundled} for names the searched executable does not contain
    but the cached results of another Claude Code version do (a skill that
    version had built in: the session's listing has it, so it came with
    Claude Code even if this version's program text no longer shows it)."""
    out = {}
    for n, (other, ev) in sources.bundled_elsewhere(names, exe).items():
        out[n] = Bundled(name=n, evidence=ev, version=ver, exe=exe,
                         session_version=ran, found_in=other)
    return out


def _install_time(p):
    """Seconds since the epoch at which a built-in or synced plugin was on
    disk: the older of <install dir>.meta.json and <install dir>/skills
    mtimes, or None if neither can be read."""
    if not p.install_path:
        return None
    times = []
    for path in (p.install_path.rstrip(os.sep) + ".meta.json",
                 os.path.join(p.install_path, "skills")):
        try:
            times.append(os.stat(path).st_mtime)
        except (OSError, ValueError):
            pass
    return min(times) if times else None


def _deferred_plugins(detail, ctx):
    """{plugin id: reason} for account-synced and built-in plugins that are
    on and expected, but none of whose skills are in the session's last full
    skill_listing. Some session kinds and Claude Code versions do not load
    these plugins at all, so a missing skill is not a certain "+". A plugin
    installed after that listing keeps its "+" unless another plugin of the
    same kind, installed before it, also did not load."""
    if ctx is None or detail.loaded is UNKNOWN or not detail.session.transcript:
        return {}
    exp, states = ctx[0], ctx[1]
    loaded = set(detail.loaded)
    expected = {}
    for s in exp.skills:
        if s.plugin_id:
            expected.setdefault(s.plugin_id, []).append(s.name)
    when = sources.last_full_listing_time(detail.session.transcript)
    found = {}   # plugin id -> (kind, install time | None, before listing?)
    for st in states:
        p = st.plugin
        if not _is_readonly(p) or st.src not in (LAYER_ACCOUNT, LAYER_BUILTIN):
            continue   # a settings layer turned it on: it may be a recent change
        names = expected.get(p.id)
        if not names or any(n in loaded for n in names):
            continue
        t = _install_time(p)
        before = t is None or when is None or t <= when
        found[p.id] = ("built-in" if _is_builtin(p) else "account-synced", t, before)
    out = {}
    cur = sources.current_version()
    cur_text = " (%s)" % cur if isinstance(cur, str) else ""
    for pid, (kind, t, before) in found.items():
        sibling = any(k == kind and b and t2 is not None and when is not None
                      for other, (k, t2, b) in found.items() if other != pid)
        if not before and not sibling:
            continue
        if when is None:
            why = "the time of that listing is unknown"
        elif t is None:
            why = "the plugin's install time is unknown"
        elif before:
            why = "the plugin was installed before that listing"
        else:
            why = ("installed after that listing, but other %s plugins installed "
                   "before it did not load either" % kind)
        out[pid] = ("not loaded; %s plugin skills are not in this session's last full "
                    "skill listing (%s). This session's kind or version may not load "
                    "%s plugins; a restart on the current version%s may, so it is not "
                    "counted as pending." % (kind, why, kind, cur_text))
    return out


def _finish(detail, ctx):
    if ctx is not None and detail.loaded is not UNKNOWN:
        exp, states, layers, home = ctx
        detail.not_compared = []
        detail.diffs = _diffs(detail.loaded, exp, states, layers, home, detail.bundled,
                              detail.not_compared, _deferred_plugins(detail, ctx))
        if version_behind(detail.session.version):
            for x in detail.not_compared:
                if x.status == ST_DEFERRED:
                    x.status = ST_OLD_CC
    agents = _agent_rows(detail, ctx)
    if agents and detail.diffs is not UNKNOWN:
        for a in agents:
            if a["diff"] == DIFF_NOT_COMPARED:
                detail.not_compared.append(NotCompared(a["type"], a["reason"], a["status"],
                                                       item="agent"))
            elif a["diff"]:
                detail.diffs.append(SkillDiff(a["type"], a["diff"], a["src"], a["reason"],
                                              a["status"], item="agent"))
    detail.session.pending = _count(detail.diffs)
    detail.session.pending_agents = _count_agents(detail.diffs)
    exp = detail.expected
    if exp is not UNKNOWN and PLUGIN_LIST_UNKNOWN in exp.unknown_plugins:
        # Without the plugin list no plugin diff can be computed: the count
        # would read "none" although differences are unknown.
        detail.session.pending = UNKNOWN
        detail.session.pending_agents = None
    detail.reloaded_at = detail.session.reloaded_at = _reloaded_at(detail.session)
    t = detail.session.transcript
    inv = sources.invoked_skills(t) if t else UNKNOWN
    detail.invoked = sorted(inv) if inv is not UNKNOWN else UNKNOWN
    detail.tree = session_tree(detail, ctx, agents)
    return detail


# ---------------------------------------------------------------- agents

AGENT_BUILTIN_TEXT = "Built-in agent of Claude Code (listed by the session itself)."


def _agent_sources(cwd, states):
    """What the settings say about agents in cwd: {type: (src, origin,
    plugin id | None)} expected to be listed, {plugin name: PluginState},
    and whether the user / project agents directories could be read.
    Plugin agents are "<plugin>:<name>" (live test, 2.1.339); a project
    agent wins over a user agent of the same name."""
    expected = {}
    by_name = {st.plugin.name: st for st in states}
    for st in states:
        if st.effective is not True:
            continue
        names = sources.plugin_agents(st.plugin.install_path)
        for n in names if names is not UNKNOWN else []:
            expected["%s:%s" % (st.plugin.name, n)] = (
                st.src if st.src in SRC_ABBR else UNKNOWN,
                "plugin %s" % st.plugin.id, st.plugin.id)
    dirs_ok = True
    for layer, names in ((LAYER_USER_AGENTS, sources.user_agents()),
                         (LAYER_PROJECT_AGENTS, sources.project_agents(cwd))):
        if names is UNKNOWN:
            dirs_ok = False
            continue
        for n in names:
            expected[n] = (layer, LAYER_TEXT[layer], None)
    return expected, by_name, dirs_ok


def _agent_rows(detail, ctx):
    """One dict per agent type the session lists or the settings expect
    (type, diff, src, reason, status, act, exp, plugin, group), or [] when
    the session has no agent_listing_delta record. Built-in types are
    taken from the record itself and never differ."""
    t = detail.session.transcript
    types, builtin = sources.loaded_agents(t) if t else (UNKNOWN, set())
    detail.agents = sorted(types) if types is not UNKNOWN else UNKNOWN
    detail.builtin_agents = sorted(builtin)
    if types is UNKNOWN:
        return []
    states = ctx[1] if ctx else []
    expected, by_name, dirs_ok = _agent_sources(detail.session.cwd, states) \
        if ctx else ({}, {}, False)
    list_failed = ctx is None or (detail.expected is not UNKNOWN and
                                  PLUGIN_LIST_UNKNOWN in detail.expected.unknown_plugins)
    rows = []

    def row(name, diff, src, reason, status, act, exp, plugin=None, group="other"):
        rows.append({"type": name, "diff": diff, "src": src, "reason": reason,
                     "status": status, "act": act, "exp": exp, "plugin": plugin,
                     "group": group})

    for name in sorted(types | set(expected)):
        prefix = name.split(":", 1)[0] if ":" in name else None
        st = by_name.get(prefix) if prefix else None
        pid = st.plugin.id if st is not None else None
        if name in builtin:
            row(name, "", LAYER_BUNDLED, AGENT_BUILTIN_TEXT, "", "yes", "yes",
                group="builtin")
            continue
        if name in expected:
            src, origin, epid = expected[name]
            group = "plugin" if epid else src
            if name in types:
                row(name, "", src, "agent from %s, listed by this session" % origin, "",
                    "yes", "yes", epid, group)
            else:
                row(name, DIFF_ADD, src, "%sagent from %s, not in this session's agent "
                    "list yet." % (VERDICT_AGENT_ADD, origin), ST_NOT_YET, "no", "yes", epid,
                    group)
            continue
        if st is not None:
            if st.effective is False:
                row(name, DIFF_REMOVE, st.src if st.src in SRC_ABBR else UNKNOWN,
                    "%splugin %s is off here (%s); this session still lists its agent." % (
                        VERDICT_AGENT_REMOVE, pid, LAYER_TEXT.get(st.src, "unknown layer")),
                    ST_PLUGIN_OFF, "yes", "no", pid, "plugin")
            elif st.effective is True and sources.plugin_agents(
                    st.plugin.install_path) is not UNKNOWN:
                row(name, DIFF_NOT_COMPARED, UNKNOWN,
                    "listed; plugin %s has no agent of this name in agents/, so it is "
                    "not compared." % pid, ST_UNLISTED, "yes", "unk", pid, "plugin")
            else:
                row(name, DIFF_NOT_COMPARED, UNKNOWN,
                    "listed; the state or agents of plugin %s are unknown, so it is not "
                    "compared." % pid, ST_PLUGIN_UNK, "yes", "unk", pid, "plugin")
        elif (prefix and list_failed) or (not prefix and not dirs_ok):
            row(name, DIFF_NOT_COMPARED, UNKNOWN,
                "listed; it may come from a source cck could not read, so it is not "
                "compared.", ST_LIST_UNK if prefix else ST_SOURCE_UNK, "yes", "unk")
        else:
            row(name, DIFF_UNEXPLAINED, UNKNOWN,
                "%slisted by this session, but no installed plugin or agents directory "
                "provides it." % VERDICT_UNEXPLAINED, ST_NO_SOURCE, "yes", "unk")
    return rows


def _reloaded_at(session):
    """ISO time of the session's last /reload-plugins, when it came after
    the last full skill_listing (a later full listing means a restart or a
    resume, which the reload no longer describes); else None. The diff
    stays: /reload-plugins does not re-list skills (live test, 2.1.339)."""
    t = session.transcript
    if not t:
        return None
    when = sources.last_plugin_reload(t)
    if when is None:
        return None
    listed = sources.last_full_listing_time(t)
    at = _iso_time(when)
    at = at.timestamp() if at is not None else None
    if listed is not None and at is not None and at < listed:
        return None
    return when


def _session_diff(session, cache=None):
    detail, ctx = _prepare(session, cache)
    _attribute(detail, _bundled_request(detail, ctx))
    return _finish(detail, ctx)


def session_diff(session):
    return _session_diff(session)


# ---------------------------------------------------------------- session tree

NO_DESCRIPTION = "(no description)"
ATTENTION = "NEEDS ATTENTION"
DIFF_NOT_COMPARED = "n/c"
DIFF_ORDER = (DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED, DIFF_NOT_COMPARED)
# "Your skills & commands" directories, in precedence order (see _shadow).
DIR_LAYERS = (LAYER_SKILLS, LAYER_PROJECT_SKILLS, LAYER_USER_COMMANDS,
              LAYER_PROJECT_COMMANDS)
SYNCED_TEXT = "Account-synced skills (~/.claude/skills/synced); read-only in cck."


def skill_description(listed=None, frontmatter=None, plugin=None, bundled=None):
    """What a skill does, never its status: the first non-empty of the
    session's skill_listing description (loaded skills), the SKILL.md or
    command frontmatter, its plugin's description (plugin.json), the
    description a recent skill_listing gives a bundled skill; else
    NO_DESCRIPTION."""
    for text in (listed, frontmatter):
        if isinstance(text, str) and text.strip():
            return text.strip()
    desc = getattr(plugin, "description", "")
    if isinstance(desc, str) and desc.strip():
        return "plugin %s: %s" % (plugin.name, desc.strip())
    if isinstance(bundled, str) and bundled.strip():
        return bundled.strip()
    return NO_DESCRIPTION


def _dir_path(layer, cwd):
    base = sources.home() if layer in (LAYER_SKILLS, LAYER_USER_COMMANDS) else cwd
    sub = "skills" if layer in (LAYER_SKILLS, LAYER_PROJECT_SKILLS) else "commands"
    return os.path.join(base or "?", ".claude", sub)


def session_tree(detail, ctx=None, agents=None):
    """[TreeNode] for the session view, cck sessions and its JSON: every
    loaded, expected or hidden name once, under the group that controls it.
    ctx (from _expected) adds plugin marks, versions and override layers.
    agents (rows of _agent_rows) adds agent leaves: under their plugin, in
    "Built-in agents (Claude Code <ver>)" and in "Your agents"."""
    states = ctx[1] if ctx else []
    loaded, exp = detail.loaded, detail.expected
    loaded_set = set(loaded) if loaded is not UNKNOWN else set()
    listed = {}
    if detail.session.transcript and loaded is not UNKNOWN:
        listed = sources.listing_descriptions(detail.session.transcript)
        listed = listed if isinstance(listed, dict) else {}
    by_id = {st.plugin.id: st for st in states}
    by_name = {st.plugin.name: st for st in states}
    known = {}   # name -> Skill (frontmatter, plugin id, source)
    for st in states:
        for sk in ([] if st.skills is UNKNOWN else st.skills):
            known.setdefault(sk.name, sk)
    expected = {s.name: s for s in exp.skills} if exp is not UNKNOWN else {}
    hidden = {s.name: s for s in exp.excluded} if exp is not UNKNOWN else {}
    known.update(hidden)
    known.update(expected)
    diffs = {d.name: d for d in detail.diffs} if detail.diffs is not UNKNOWN else {}
    skipped = {x.name: x for x in detail.not_compared or []}
    bundled = detail.bundled or {}
    invoked = set(detail.invoked) if isinstance(detail.invoked, list) else set()

    names = list(loaded) if loaded is not UNKNOWN else []
    names += [n for n in list(expected) + list(hidden) if n not in loaded_set]
    leaves, seen = [], set()
    for n in names:
        if n in seen:
            continue
        seen.add(n)
        leaves.append(_leaf(n, detail, ctx, known.get(n), expected, hidden, diffs,
                            skipped, listed, by_id))
        leaves[-1].used = n in invoked

    plugins, dirs, bndl, other = {}, {}, [], []
    for leaf in leaves:
        n, sk = leaf.title, known.get(leaf.title)
        prefix = n.split(":", 1)[0] if ":" in n else None
        if n in bundled:
            bndl.append(leaf)
        elif sk is not None and sk.plugin_id:
            plugins.setdefault(sk.plugin_id, []).append(leaf)
        elif sk is not None and sk.source in DIR_LAYERS:
            dirs.setdefault(sk.source, []).append(leaf)
        elif (sk is not None and sk.source == LAYER_ACCOUNT) or prefix == SYNCED_SKILL_PREFIX:
            plugins.setdefault(SYNCED_SKILL_PREFIX, []).append(leaf)
        elif prefix in by_name:
            plugins.setdefault(by_name[prefix].plugin.id, []).append(leaf)
        else:
            other.append(leaf)
        if prefix:
            leaf.short = n.split(":", 1)[1]   # shown under its plugin

    agent_leaves, builtin_agents, your_agents = [], [], {}
    for a in agents or []:
        leaf = _agent_leaf(a, by_id)
        agent_leaves.append(leaf)
        if a["group"] == "builtin":
            builtin_agents.append(leaf)
        elif a["plugin"]:
            plugins.setdefault(a["plugin"], []).append(leaf)
            leaf.short = a["type"].split(":", 1)[1]
        elif a["group"] in (LAYER_USER_AGENTS, LAYER_PROJECT_AGENTS):
            your_agents.setdefault(a["group"], []).append(leaf)
        else:
            other.append(leaf)

    tree = []
    # A loaded name whose source is not found is nothing to act on: it
    # stays under "Source not found", not in Needs attention.
    attention = [x for x in leaves + agent_leaves
                 if x.diff and x.diff != DIFF_UNEXPLAINED]
    if attention:
        tree.append(_container("group:attention", "group", "%s (%d)" % (
            ATTENTION, len(attention)), attention,
            short="ATTENTION (%d)" % len(attention)))
    ver = detail.session.version   # the session's own, even if another exe was searched
    if not isinstance(ver, str):
        ver = next((b.version for b in bundled.values() if isinstance(b.version, str)), None)
    ver = ver if isinstance(ver, str) else "(version unknown)"
    tree.append(_container("group:bundled", "group", "Bundled with Claude Code " + ver,
                           bndl, short="Bundled (CC %s)" % ver, src=LAYER_BUNDLED))
    if builtin_agents:
        tree.append(_container("group:builtin-agents", "group",
                               "Built-in agents (Claude Code %s)" % ver, builtin_agents,
                               short="Built-in agents (CC %s)" % ver, src=LAYER_BUNDLED))
    if plugins:
        nodes = [_plugin_node(pid, kids, by_id.get(pid)) for pid, kids in plugins.items()]
        nodes.sort(key=lambda x: x.title.lower())
        tree.append(_container("group:plugins", "group", "Plugins", nodes))
    if dirs:
        nodes = [_container("dir:" + layer, "dir", _dir_path(layer, detail.session.cwd),
                            dirs[layer], src=layer) for layer in DIR_LAYERS if layer in dirs]
        tree.append(_container("group:yours", "group", "Your skills & commands", nodes,
                               short="Your skills & cmds"))
    if your_agents:
        cwd = detail.session.cwd or "?"
        where = {LAYER_USER_AGENTS: os.path.join(sources.home() or "?", ".claude", "agents"),
                 LAYER_PROJECT_AGENTS: os.path.join(cwd, ".claude", "agents")}
        nodes = [_container("dir:" + layer, "dir", where[layer], your_agents[layer],
                            src=layer)
                 for layer in (LAYER_USER_AGENTS, LAYER_PROJECT_AGENTS) if layer in your_agents]
        tree.append(_container("group:your-agents", "group", "Your agents", nodes))
    if other:
        tree.append(_container("group:other", "group", "Source not found", other))
    return tree


def _container(key, kind, title, children, short="", src=None, **kw):
    """A group, plugin or directory node; skills that need attention come
    first, in DIFF_ORDER, then the rest by name."""
    if children and children[0].kind in LEAF_KINDS:
        children = sorted(children, key=lambda x: (
            x.kind == "agent", DIFF_ORDER.index(x.diff) if x.diff else len(DIFF_ORDER),
            x.title))
    leaves = _leaves(children)
    skills = [x for x in leaves if x.kind == "skill"]
    agents = [x for x in leaves if x.kind == "agent"]
    if agents:
        kw.setdefault("agents_loaded", sum(x.act == "yes" for x in agents))
        kw.setdefault("agents_expected", sum(x.exp != "no" for x in agents))
    return TreeNode(key=key, kind=kind, title=title, short=short, src=src,
                    children=children, loaded=sum(x.act == "yes" for x in skills),
                    expected=sum(x.exp != "no" for x in skills), **kw)


LEAF_KINDS = ("skill", "agent")


def _leaves(nodes):
    """The skill and agent leaves below nodes."""
    out = []
    for x in nodes:
        out += [x] if x.kind in LEAF_KINDS else _leaves(x.children)
    return out


def count_text(node, short=False):
    """A node's loaded / expected count: "15/15" (skills only), "1/1" (a
    node with agents only), or "skills 15/15, agents 1/1"; short keeps
    only the skills count of a mixed node."""
    if node.agents_expected is None:
        return "%d/%d" % (node.loaded, node.expected)
    agents = "%d/%d" % (node.agents_loaded, node.agents_expected)
    if not any(x.kind == "skill" for x in _leaves(node.children)):
        return agents
    skills = "%d/%d" % (node.loaded, node.expected)
    return skills if short else "skills %s, agents %s" % (skills, agents)


def _agent_leaf(a, by_id):
    st = by_id.get(a["plugin"]) if a["plugin"] else None
    if a["group"] == "builtin":
        desc = AGENT_BUILTIN_TEXT
    elif st is not None:
        desc = "Agent (subagent type) of plugin %s." % st.plugin.id
    elif a["group"] in (LAYER_USER_AGENTS, LAYER_PROJECT_AGENTS):
        desc = "Agent (subagent type) from the %s." % LAYER_TEXT[a["group"]]
    else:
        desc = "Agent (subagent type) listed by this session; source unknown."
    return TreeNode(key="agent:" + a["type"], kind="agent", title=a["type"],
                    src=a["src"], diff=a["diff"], act=a["act"], exp=a["exp"],
                    status=a["status"], reason=a["reason"], description=desc)


def _plugin_node(pid, children, st):
    if pid == SYNCED_SKILL_PREFIX and st is None:
        return _container("plugin:" + pid, "plugin", pid, children, src=LAYER_ACCOUNT,
                          mark=MARK_READONLY, description=SYNCED_TEXT)
    if st is None:
        return _container("plugin:" + pid, "plugin", _split_id(pid)[0], children,
                          src=UNKNOWN, mark=UNKNOWN, version=UNKNOWN,
                          description=NO_DESCRIPTION)
    p = st.plugin
    return _container("plugin:" + pid, "plugin", p.name, children, src=st.src,
                      mark=st.mark, version=p.version,
                      description=skill_description(plugin=p).replace(
                          "plugin %s: " % p.name, "", 1))


def _leaf(n, detail, ctx, sk, expected, hidden, diffs, skipped, listed, by_id):
    """The skill node of name n: d / act / exp / src / status and reason
    (as the diff gave them), and what it does."""
    loaded = detail.loaded
    act = "yes" if loaded is not UNKNOWN and n in loaded else (
        "unk" if loaded is UNKNOWN else "no")
    st = by_id.get(sk.plugin_id) if sk is not None and sk.plugin_id else None
    desc = skill_description(listed.get(n) if act == "yes" else None,
                             getattr(sk, "description", None),
                             st.plugin if st is not None else None)
    node = TreeNode(key="skill:" + n, kind="skill", title=n, act=act, description=desc)
    origin = None
    if n in expected:
        s = expected[n]
        if s.plugin_id:
            node.src = s.source if s.source in SRC_ABBR else UNKNOWN
            origin = "from plugin %s" % s.plugin_id
        else:
            node.src = s.source
            origin = "from %s" % LAYER_TEXT.get(s.source, s.source)
    elif n in (detail.bundled or {}):
        node.src = LAYER_BUNDLED
        origin = bundled_text(detail.bundled[n])
    d, x = diffs.get(n), skipped.get(n)
    if d is not None:
        node.diff, node.src, node.reason, node.status = d.kind, d.src, d.reason, d.status
        node.exp = "yes" if d.kind == DIFF_ADD else "no"
    elif x is not None:
        node.diff, node.exp, node.reason, node.status = DIFF_NOT_COMPARED, "unk", \
            x.reason, x.status
        if origin is None:
            node.src = UNKNOWN
    elif n in hidden and act != "yes":
        s = hidden[n]
        layer = _effective_override(s, ctx[2], ctx[3])[1] if ctx else UNKNOWN
        node.exp, node.src, node.status = "no", layer, ST_OVERRIDE
        node.reason = "not loaded: skillOverrides is %r in %s." % (
            s.override, LAYER_TEXT.get(layer, "unknown layer"))
    elif origin is not None:
        node.exp = "yes"
        if n in expected:
            node.reason = ("expected (%s); loaded state unknown" % origin if act == "unk"
                           else "expected (%s) and loaded" % origin)
        else:
            node.reason = "loaded; %s" % origin
    else:
        node.exp, node.src = "unk", UNKNOWN
        node.reason = ("loaded; expected skills unknown" if detail.expected is UNKNOWN
                       else "loaded; not compared.")
    return node


def _get(d, key, default):
    v = d.get(key)
    return default if v is None else v


def _str(v):
    """v if it is a non-empty string, else "" (malformed input is ignored)."""
    return v if isinstance(v, str) else ""


VERSION_NOTE = ("bundled skills and account-synced plugin loading depend on the Claude "
                "Code version; a restart moves it to %s")


def version_behind(version):
    """The current Claude Code version (sources.current_version) when the
    session version is lower than it, else None."""
    cur = sources.current_version()
    if isinstance(cur, str) and sources.version_older(version, cur):
        return cur
    return None


def version_text(version):
    """'2.1.317 (current 2.1.339)' for a session behind the current version,
    else the version (or 'unknown')."""
    v = version if isinstance(version, str) else "unknown"
    cur = version_behind(version)
    return "%s (current %s)" % (v, cur) if cur else v


def pick_session_name(live, live_source, titles):
    """(name, source) shown for a session, or (None, None): untitled.

    A /rename title (custom-title) comes first; then the live name of
    sessions/<pid>.json (or claude agents) unless Claude Code derived it
    from the folder (nameSource "derived") and the transcript has a better
    one: the last agent-name, else the last ai-title record."""
    def ok(v):
        return isinstance(v, str) and bool(v.strip())
    titles = titles or {}
    if ok(titles.get("custom")):
        return titles["custom"], "custom-title"
    if ok(live) and live_source != "derived":
        return live, "live"
    for key, source in (("agent", "agent-name"), ("ai", "ai-title")):
        if ok(titles.get(key)):
            return titles[key], source
    if ok(live):
        return live, "live"
    return None, None


UNTITLED = "untitled"
NAME_SEP = " \u00b7 "


def _start_words(ms, now=None):
    """('started 10:32', '10:32') for a start today, ('started Dec 08 10:32',
    'Dec 08') before; None when the start is not known."""
    if not isinstance(ms, (int, float)) or isinstance(ms, bool) or ms <= 0:
        return None
    try:
        t = datetime.datetime.fromtimestamp(ms / 1000)
    except (OverflowError, OSError, ValueError):
        return None
    today = (now or datetime.datetime.now()).date()
    if t.date() == today:
        return "started " + t.strftime("%H:%M"), t.strftime("%H:%M")
    return "started " + t.strftime("%b %d %H:%M"), t.strftime("%b %d")


def _folder_word(cwd, home=None):
    """The last part of a session's folder ('~' for home), or ''."""
    if not isinstance(cwd, str) or not cwd:
        return ""
    h = home if home is not None else sources.home()
    if h and os.path.normpath(cwd) == os.path.normpath(h):
        return "~"
    return os.path.basename(os.path.normpath(cwd)) or cwd


def _start_ms(s):
    ms = getattr(s, "started_at_ms", None)
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
        return ms
    t = getattr(s, "transcript", None)
    return sources.transcript_started(t) if t else UNKNOWN


def _name_of(s):
    name = getattr(s, "name", None)
    return " ".join(name.split()) if isinstance(name, str) and name.strip() else None


def _label_forms(s, level, home=None, now=None):
    """(long, short) of a session at a level of detail: 0 its name; 1 plus
    its folder; 2 plus its start. Untitled sessions always get both, so
    that two of them can be told apart without the session id: long
    'untitled · cck · started 10:32', short '10:32 in cck'."""
    name = _name_of(s)
    folder = _folder_word(getattr(s, "cwd", None), home)
    when = _start_words(_start_ms(s), now) if name is None or level >= 2 else None
    if name is None:
        level = 2
    long, short = [name or UNTITLED], [name or UNTITLED]
    if level >= 1 and folder:
        long.append(folder)
        short.append(folder)
    if level >= 2 and when:
        long.append(when[0])
        short.append(when[1])
    if name is None and when and folder:
        # The left pane at 80 columns has about 13: "10:32 in cck".
        return NAME_SEP.join(long), "%s in %s" % (when[1], folder)
    return NAME_SEP.join(long), NAME_SEP.join(short)


def label_sessions(sessions, home=None, now=None):
    """Give every session of a list its label (Session.label, label_short):
    its name; a name used twice gets its folder, then its start; an
    untitled session is 'untitled · <folder> · started <when>'. Labels that
    are still the same get ' (2)', ' (3)' in start order. Returns the list.
    No session id is ever part of a label (the user cannot read them)."""
    if not isinstance(sessions, list):
        return sessions
    level = {id(s): 0 for s in sessions}
    for _ in range(3):
        forms = {id(s): _label_forms(s, level[id(s)], home, now) for s in sessions}
        groups = {}
        for s in sessions:
            groups.setdefault(forms[id(s)][0], []).append(s)
        clash = [g for g in groups.values() if len(g) > 1]
        if not clash or all(level[id(x)] >= 2 for g in clash for x in g):
            break
        for g in clash:
            for x in g:
                level[id(x)] = min(2, level[id(x)] + 1)
    forms = {id(s): _label_forms(s, level[id(s)], home, now) for s in sessions}
    groups = {}
    for s in sessions:
        groups.setdefault(forms[id(s)][0], []).append(s)
    for s in sessions:
        long, short = forms[id(s)]
        g = groups[long]
        if len(g) > 1:
            order = sorted(g, key=lambda x: (_start_ms(x) if isinstance(
                _start_ms(x), (int, float)) else 0))
            n = next(i for i, x in enumerate(order) if x is s) + 1
            if n > 1:
                long, short = "%s (%d)" % (long, n), "%s (%d)" % (short, n)
        s.label, s.label_short = long, short
    return sessions


def session_display(s, short=False):
    """What the screen calls a session: the label set by label_sessions,
    else its name, else 'untitled · <folder> · started <when>'. Never its id."""
    v = getattr(s, "label_short" if short else "label", None)
    if isinstance(v, str) and v:
        return v
    return _label_forms(s, 0)[1 if short else 0]


def transcript_session(t):
    """A Session for a transcript: the running session of the session list
    (claude agents) when it is one, else one made from the transcript: its
    id, folder ('' when unknown), name (the pid file's, else the transcript
    titles), start and label."""
    sid = os.path.basename(t)[:-len(".jsonl")]
    live = session_list()
    for x in live if isinstance(live, list) else []:
        if x.session_id == sid and x.transcript == t:
            return x   # named and labeled as in the session list
    d = sources.transcript_project_dir(t)
    s = Session(session_id=sid, short_id=sid[:8], cwd=d or "", transcript=t)
    f = sources.session_files().get(sid) or {}
    live = _str(f.get("name"))
    s.name, s.name_source = pick_session_name(live, f.get("nameSource"),
                                              sources.transcript_titles(t))
    s.started_at_ms = _get(f, "startedAt", UNKNOWN) if f else UNKNOWN
    label_sessions([s])
    return s


def _all_transcripts():
    base = os.path.join(sources.claude_dir(), "projects")
    try:
        dirs = sorted(os.listdir(base))
    except OSError:
        return []
    out = []
    for name in dirs:
        out += sources.dir_transcripts(os.path.join(base, name))
    return out


def find_session(text):
    """(transcript, None) of the session a CLI --session value names, or
    (None, why). Accepted, in order: a session id or a prefix of exactly one
    id; the exact name or label (as cck shows it) of a running session; the
    exact name of an ended session (its transcript titles). Several
    sessions with that name: why lists them by label (folder and start)."""
    if not isinstance(text, str) or not text.strip():
        return None, "no session given"
    text = text.strip()
    t = find_transcript(text)
    if t is not None:
        return t, None
    live = session_list()
    if isinstance(live, list):
        hits = [s for s in live if text in (s.label, s.label_short)] or \
            [s for s in live if _name_of(s) == " ".join(text.split())]
        hits = [s for s in hits if s.transcript]
        if len(hits) == 1:
            return hits[0].transcript, None
        if hits:
            return None, _ambiguous(text, hits)
    want = " ".join(text.split())
    found = []
    for path in _all_transcripts():
        titles = sources.transcript_titles(path)
        if want in [v for v in titles.values() if isinstance(v, str)]:
            found.append(transcript_session(path))
    if len(found) == 1:
        return found[0].transcript, None
    if found:
        label_sessions(found)
        return None, _ambiguous(text, found)
    return None, ("no session named or with id %r (names must match exactly; "
                  "cck sessions lists the running ones)" % text)


def _ambiguous(text, sessions):
    return ("%d sessions are named %r: %s. Give one of these labels instead, "
            "in quotes." % (len(sessions), text, "; ".join(
                session_display(s) for s in sessions)))


def session_list():
    """Session for every entry of claude agents --json, enriched by
    sessions/<pid>.json (about 0.05 s; no diff yet: pending is UNKNOWN).
    Returns UNKNOWN if the agents list cannot be read."""
    raw = sources.agents()
    if raw is UNKNOWN or not isinstance(raw, list):
        return UNKNOWN
    files = sources.session_files()
    out = []
    for a in raw:
        if not isinstance(a, dict):
            continue
        sid = _str(a.get("sessionId")) or _str(a.get("id"))
        f = files.get(sid, {}) if sid else {}
        kind = _get(a, "kind", _get(f, "kind", UNKNOWN))
        cwd = _str(a.get("cwd")) or _str(f.get("cwd"))
        s = Session(session_id=sid, short_id=sid[:8], cwd=cwd, kind=kind,
                    state=_get(a, "state", _get(a, "status", _get(f, "status", UNKNOWN))),
                    waiting_for=_get(a, "waitingFor", NA),
                    pid=_get(a, "pid", _get(f, "pid", NA)),
                    started_at_ms=_get(a, "startedAt", _get(f, "startedAt", UNKNOWN)))
        if f:
            s.version = _get(f, "version", UNKNOWN)
            s.tmux = _get(f, "tmux", NA)
            s.proc_start = _get(f, "procStart", UNKNOWN)
            s.updated_at_ms = _get(f, "updatedAt", UNKNOWN)
        elif kind == "interactive":
            s.tmux = s.proc_start = UNKNOWN
        s.transcript = sources.transcript_path(cwd, sid) if cwd and sid else None
        if s.version is UNKNOWN and s.transcript:
            s.version = sources.transcript_version(s.transcript)
        live = _str(f.get("name")) or _str(a.get("name"))
        titles = sources.transcript_titles(s.transcript) if s.transcript else {}
        s.name, s.name_source = pick_session_name(live, f.get("nameSource"), titles)
        out.append(s)
    return label_sessions(out)


def session_details(sessions=None):
    """SessionDetail for every session of session_list() (or the given
    list, whose pending counts are filled in). Returns UNKNOWN if the agents
    list cannot be read."""
    listing = prefetch_list()   # overlaps agents and the transcript reads below
    if sessions is None:
        sessions = session_list()
    if sessions is UNKNOWN:
        listing.join()   # leave nothing running behind the caller
        return UNKNOWN
    cache = {}
    out = [_prepare(s, cache) for s in sessions]
    # Search each executable once with every (name, description) pair of
    # all sessions: two sessions may give one name different descriptions.
    reqs = [_bundled_request(d, ctx) for d, ctx in out]
    union = {}
    for r in reqs:
        if r is not None:
            union.setdefault(r[0], set()).update(r[2].items())
    for exe, pairs in union.items():
        sources.bundled_evidence_pairs(exe, sorted(pairs))
    for (d, ctx), r in zip(out, reqs):
        _attribute(d, r)
        _finish(d, ctx)
    listing.join()
    return [d for d, _ in out]


def sessions():
    """Sessions with pending diff counts; UNKNOWN if agents cannot be read."""
    details = session_details()
    if details is UNKNOWN:
        return UNKNOWN
    return [d.session for d in details]


# ---------------------------------------------------------------- explain

def _uses(usage):
    """'used 3x', 'used unknown times' or, for a skill without a skillUsage
    entry, 'no use recorded in skillUsage'."""
    c = getattr(usage, "count", UNKNOWN)
    if c is NONE_RECORDED:
        return "no use recorded in skillUsage"
    return "used " + ("%dx" % c if isinstance(c, int) else "unknown times")


def _iso_time(iso):
    """Aware datetime of an ISO time (UTC when it has no zone), or None."""
    if not isinstance(iso, str):
        return None
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t


def _age_days(iso):
    """Whole days since an ISO time, or None."""
    t = _iso_time(iso)
    return None if t is None else max(0, (_now() - t).days)


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _index_text(p):
    when = p.index_updated
    if not isinstance(when, str):
        return "marketplace index updated unknown"
    days = _age_days(when)
    if days is None:
        return "marketplace index updated %s" % when[:10]
    return "marketplace index updated %s, %dd ago%s" % (
        when[:10], days, ", stale" if days > STALE_DAYS else "")


def stale_indexes(states):
    """[(marketplace, days)] of the marketplaces whose local index is older
    than STALE_DAYS, for the plugins in states (once each, by name)."""
    out = {}
    for st in states:
        p = st.plugin
        days = _age_days(p.index_updated)
        if days is not None and days > STALE_DAYS and p.marketplace:
            out[p.marketplace] = days
    return sorted(out.items())


def stale_text(stale):
    """'stale marketplace index: knowledge-work-plugins (44d)', or ""."""
    if not stale:
        return ""
    return "stale marketplace index: " + ", ".join("%s (%dd)" % x for x in stale)


def _latest_text(p):
    if p.index_updated is NA or p.latest_status is NA or p.installed is not True:
        return ""
    idx = _index_text(p)
    note = (p.latest_note + "; ") if p.latest_note else ""
    if p.latest_status == LATEST_CURRENT:
        return " Latest %s: up to date as of the local index (%s%s)." % (p.latest, note, idx)
    if p.latest_status == LATEST_OUTDATED:
        if p.latest is UNKNOWN:
            return " Update available, version unknown (%s%s)." % (note, idx)
        return " Update available: %s -> %s (%s%s)." % (p.version, p.latest, note, idx)
    if p.latest_status == LATEST_DIFFERENT:
        return (" Marketplace has %s, installed %s; cannot tell which is newer (%s%s)."
                % (p.latest, p.version, note, idx))
    return " Latest version unknown%s (%s)." % (
        (": " + p.latest_note) if p.latest_note else "", idx)


_HEX12 = re.compile(r"^[0-9a-f]{12}$")


def _vtuple(v):
    parts = v.split(".") if isinstance(v, str) else []
    if not parts or not all(x.isdigit() for x in parts):
        return None
    return tuple(int(x) for x in parts)


def compare_versions(installed, latest):
    """LATEST_* comparing two version strings; UNKNOWN if either is missing."""
    if not isinstance(installed, str) or not isinstance(latest, str):
        return UNKNOWN
    if installed == latest:
        return LATEST_CURRENT
    a, b = _vtuple(installed), _vtuple(latest)
    if a is not None and b is not None:
        if a == b:
            return LATEST_CURRENT
        return LATEST_OUTDATED if b > a else LATEST_DIFFERENT
    return LATEST_DIFFERENT


def _index_entry(index, name):
    """Marketplace entry for a plugin name, following "renames"; None if absent."""
    plugins = index.get("plugins") if isinstance(index, dict) else None
    if not isinstance(plugins, list):
        return None
    by_name = {e["name"]: e for e in plugins
               if isinstance(e, dict) and isinstance(e.get("name"), str)}
    if name in by_name:
        return by_name[name]
    renames = index.get("renames")
    if isinstance(renames, dict) and isinstance(renames.get(name), str):
        return by_name.get(renames[name])
    return None


def latest_version(p, mkts, recs):
    """Return (latest, status, note) for an installed marketplace plugin,
    using only the local marketplace copy (no network)."""
    if mkts is UNKNOWN:
        return UNKNOWN, UNKNOWN, "known_marketplaces.json could not be read"
    m = mkts.get(p.marketplace)
    if m is None or not m.present:
        return UNKNOWN, UNKNOWN, "marketplace not present"
    entry = _index_entry(m.index, p.name)
    if entry is None:
        why = ("marketplace index could not be read" if m.index is UNKNOWN
               else "not in marketplace index")
        return UNKNOWN, UNKNOWN, why
    rec = recs.get(p.id) if isinstance(recs, dict) else None
    rec_sha = rec.get("gitCommitSha") if isinstance(rec, dict) else None
    rec_sha = rec_sha if isinstance(rec_sha, str) else None
    installed = p.version if isinstance(p.version, str) else (
        rec.get("version") if isinstance(rec, dict) else None)
    ev = entry.get("version") if isinstance(entry.get("version"), str) else None
    src = entry.get("source")
    if isinstance(src, str):
        base = os.path.realpath(m.location)
        d = os.path.realpath(os.path.join(m.location, src))
        pj = sources.plugin_json_version(d) if d.startswith(base + os.sep) else None
        pj = pj if isinstance(pj, str) else None
        if pj and ev and pj != ev:
            return pj, compare_versions(installed, pj), (
                "plugin.json says %s, marketplace entry %s; medium confidence" % (pj, ev))
        if pj or ev:
            v = pj or ev
            basis = "plugin.json" if pj else "marketplace entry"
            return v, compare_versions(installed, v), basis
        # No version anywhere: the version is the marketplace commit.
        if m.commit is UNKNOWN:
            return UNKNOWN, UNKNOWN, "marketplace commit could not be read"
        if rec_sha == m.commit:
            return m.commit[:12], LATEST_CURRENT, "commit matches the marketplace copy"
        if rec_sha is None:
            return m.commit[:12], UNKNOWN, "install record could not be read"
        return m.commit[:12], LATEST_OUTDATED, (
            "commit-hash version; the marketplace moved, plugin files may be unchanged; "
            "medium confidence")
    if isinstance(src, dict):
        sha = src.get("sha") if isinstance(src.get("sha"), str) else None
        if sha:
            if rec_sha == sha:
                return installed or UNKNOWN, LATEST_CURRENT, "source commit matches"
            if ev:
                return ev, compare_versions(installed, ev), "marketplace entry"
            if rec_sha is None:
                return UNKNOWN, UNKNOWN, "install record could not be read"
            if isinstance(installed, str) and _HEX12.match(installed):
                return sha[:12], LATEST_OUTDATED, "pinned source commit; medium confidence"
            return UNKNOWN, LATEST_OUTDATED, "source pinned to newer commit %s" % sha[:7]
        if ev:
            return ev, compare_versions(installed, ev), (
                "marketplace entry; source not pinned; medium confidence")
        return UNKNOWN, UNKNOWN, "source is not pinned to a commit"
    return UNKNOWN, UNKNOWN, "marketplace entry has no usable source"


def _fill_latest(p, mkts, recs):
    if _is_builtin(p) or _is_synced(p):
        p.index_updated = p.latest = p.latest_status = NA
        return
    m = mkts.get(p.marketplace) if isinstance(mkts, dict) else None
    if m is not None:
        p.index_updated = m.fresh
    if p.installed is not True:
        return
    p.latest, p.latest_status, p.latest_note = latest_version(p, mkts, recs)


def _fill_description(p, mkts):
    """A plugin with no description from plugin list or its plugin.json gets
    the description of its entry in the local marketplace copy."""
    if p.description or _is_readonly(p) or not isinstance(mkts, dict):
        return
    m = mkts.get(p.marketplace)
    entry = _index_entry(m.index, p.name) if m is not None else None
    desc = entry.get("description") if isinstance(entry, dict) else None
    if isinstance(desc, str) and desc.strip():
        p.description = desc.strip()


def _readonly_summary(st, home):
    p = st.plugin
    kind = "built-in plugin" if _is_builtin(p) else "synced from your account"
    if st.src in (LAYER_BUILTIN, LAYER_ACCOUNT):
        # No settings layer names it, so plugin list's own enabled flag
        # decides; enabledPlugins in any layer would still override it.
        eff = st.effective
        layers = "user or local settings" if home else "user, project or local settings"
        if isinstance(eff, bool):
            reported = "enabled" if eff else "disabled"
            change = ('; enabledPlugins["%s"]: %s in %s would turn it %s'
                      % (p.id, "false" if eff else "true", layers, "off" if eff else "on"))
        else:
            reported = "in an unknown state"
            change = '; enabledPlugins["%s"] in %s would decide it' % (p.id, layers)
        return ("%s: %s, %s (claude plugin list reports it %s; no settings layer "
                "names it); read-only in cck%s." % (p.name, kind, _onoff(eff), reported, change))
    elif st.src is UNKNOWN:
        text = ("%s: %s, %s according to plugin list; which settings layer decides is "
                "unknown (a settings file could not be read); read-only in cck."
                % (p.name, kind, _onoff(st.effective)))
    else:
        text = ("%s: %s, %s here, decided by enabledPlugins in %s; read-only in cck "
                "(cck does not toggle it)." % (p.name, kind, _onoff(st.effective),
                                               LAYER_TEXT[st.src]))
    if home and st.src in SETTINGS_LAYERS:
        text += " " + HOME_NOTE
    return text


def _plugin_summary(st, home):
    text = _plugin_summary_base(st, home)
    servers = st.plugin.mcp_servers
    if servers:
        text += " MCP servers it brings: %s." % ", ".join(servers)
    return text


def _plugin_summary_base(st, home):
    p = st.plugin
    if p.installed is False:
        if st.configured is UNKNOWN or st.src is UNKNOWN:
            text = ("%s: named in enabledPlugins but not installed; its setting is unknown "
                    "(a settings file could not be read)." % p.name)
        else:
            text = "%s: %s by %s, but not installed." % (
                p.name, _onoff(st.configured), LAYER_TEXT.get(st.src, st.src))
        return text + (" " + HOME_NOTE if home else "")
    if _is_readonly(p):
        return _readonly_summary(st, home)
    if st.mark is UNKNOWN or st.src is UNKNOWN:
        return "%s: state unknown (a settings file could not be read)." % p.name
    user = st.layers[0].value
    src_text = LAYER_TEXT[st.src]
    if st.mark == MARK_GLOBAL and st.src == LAYER_USER:
        text = "%s: on in user settings, on here." % p.name
    elif st.mark == MARK_OFF and st.src == LAYER_USER:
        text = "%s: off in user settings." % p.name
    elif st.mark == MARK_OFF_HERE:
        text = "%s: on in user settings, turned off here by %s." % (p.name, src_text)
    elif st.mark == MARK_PROJECT:
        text = "%s: off in user settings, turned on here by %s." % (p.name, src_text)
    else:
        text = "%s: %s here, decided by %s (user settings: %s)." % (
            p.name, _onoff(st.effective), src_text,
            "not set" if user is None else _onoff(user))
    if user is None and st.src == LAYER_USER:
        text += " Not set in any settings file; using plugin list's enabled flag."
    if home:
        text += " " + HOME_NOTE
    return text + _latest_text(p)


def _skill_pool(states, d=None):
    """[(skill, state or None)] in precedence order: plugin skills, user
    skills, project skills, user commands, project commands, synced skills.
    For one bare name the first entry wins (personal over project, skill
    over command), as in _expected."""
    pools = [(s, st) for st in states if st.skills is not UNKNOWN for s in st.skills]
    groups = [_user_skills()] + [g for _, g in _dir_groups(d)] + [_synced_skills()]
    for group in groups:
        if group is not UNKNOWN:
            pools += [(s, None) for s in group]
    return pools


def _find_skill(name, states, d=None, pools=None):
    """Return (skill, state or None) matching full or bare name."""
    pools = _skill_pool(states, d) if pools is None else pools
    for s, st in pools:
        if s.name == name:
            return s, st
    for s, st in pools:
        if s.short == name:
            return s, st
    return None, None


def explain(name, dir):
    """Explanation for a plugin or skill. A name typed as a slash command
    ("/ship") is looked up without its one leading "/"; the output keeps the
    typed form."""
    if isinstance(name, str) and name.startswith("/") and len(name) > 1:
        bare = name[1:]
        ex = _explain(bare, dir, follow_alias=True, shown=name)
        if ex.kind != "unknown" and not ex.summary.startswith(name + ":"):
            ex.summary = "%s: looked up as %s. %s" % (name, bare, ex.summary)
        return ex
    return _explain(name, dir, follow_alias=True)


def _alias_target(name, d):
    """The skill name that a session's skill_listing gives name as an alias
    of ("- ship-local (ship): ..."), or None. Checks d's own transcripts
    first, then the newest transcript of every directory."""
    t = sources.latest_transcript(d)
    own = sources.dir_transcripts(os.path.dirname(t))[:MAX_LISTINGS] if t else []
    seen = set()
    for c in own + sources.newest_transcripts():
        if c in seen:
            continue
        seen.add(c)
        aliases = sources.listing_aliases(c)
        if isinstance(aliases, dict) and isinstance(aliases.get(name), str):
            return aliases[name]
    return None


def _explain(name, dir, follow_alias, shown=None):
    shown = shown or name
    d = _norm(dir)
    states, layers, home, list_ok = _states(d, with_tokens=False)
    for st in states:
        if name == st.plugin.id or name == st.plugin.name:
            ex = Explanation(name=st.plugin.id, dir=d, kind="plugin",
                             effective=st.effective, decided_by=st.src,
                             layers=st.layers, summary=_plugin_summary(st, home))
            if name == st.plugin.name:
                _also_bundled(ex, name, d)
            return ex
    pools = _skill_pool(states, d)
    skill, st = _find_skill(name, states, d, pools)
    if skill is None and ":" not in name:
        hit = _bundled_hit(name, d)
        if hit is not None:
            b, t = hit
            skill = Skill(name=name, short=name, source=LAYER_BUNDLED)
            skill.usage = _skill_usage(sources.usage().get("skills", UNKNOWN), name)
            ex = _explain_skill(skill, None, layers, home, d, bundled_text(b))
            seen = _seen_elsewhere(name, d, t)
            if seen is not None:
                ex.summary += " " + seen_sentence(seen)
            return ex
    if skill is None and follow_alias:
        canon = _alias_target(name, d)
        if canon and canon != name:
            ex = _explain(canon, d, follow_alias=False)
            ex.summary = "%s: alias of %s. %s" % (shown, canon, ex.summary)
            return ex
    if skill is None and name == SYNCED_SKILL_PREFIX:
        # cck shows the account-synced skills as one plugin-level node.
        return _explain_synced(shown, d, layers, home)
    if skill is None:
        if not list_ok:
            text = ("%s: unknown (claude plugin list failed, so installed plugins "
                    "and their skills cannot be checked)." % shown)
        elif _user_skills() is UNKNOWN or _synced_skills() is UNKNOWN:
            text = ("%s: unknown (the skills directory could not be read)." % shown)
        elif any(g is UNKNOWN for _, g in _dir_groups(d)):
            text = ("%s: unknown (a project skills or commands directory could not be "
                    "read)." % shown)
        else:
            text = ("No installed plugin, skill file, command file or bundled skill "
                    "named %r was found; its source is unknown." % shown)
        return Explanation(name=shown, dir=d, kind="unknown", summary=text)
    ex = _explain_skill(skill, st, layers, home, d)
    if ":" not in name and st is not None and not _is_builtin(st.plugin):
        _also_bundled(ex, name, d)   # a bare name shared by a plugin skill
    _also_shadowed(ex, skill, st, pools)
    return ex


def _explain_synced(shown, d, layers, home):
    """Explanation of the account-synced skills as a group (the
    anthropic-skills node of the session tree): where they come from, how
    many, and each one's skillOverrides value here."""
    skills = _synced_skills()
    where = os.path.join(sources.claude_dir(), "skills", "synced")
    if skills is UNKNOWN:
        return Explanation(name=shown, dir=d, kind="group", effective=UNKNOWN,
                           decided_by=LAYER_ACCOUNT, summary=(
                               "%s: account-synced skills from claude.ai; unknown (%s "
                               "could not be read)." % (shown, _short_home(where))))
    ids = sorted({os.path.relpath(s.path, where).split(os.sep)[0]
                  for s in skills if isinstance(s.path, str)})
    names = []
    for s in skills:
        value, olayer, _ = _effective_override(s, layers, home)
        if value is UNKNOWN:
            names.append("%s (skillOverrides unknown)" % s.short)
        elif value:
            names.append("%s (%s in %s)" % (s.short, value, LAYER_TEXT[olayer]))
        else:
            names.append(s.short)
    src = _short_home(os.path.join(where, ids[0] if len(ids) == 1 else "<id>"))
    summary = ("%s: account-synced skills from claude.ai (%s), %d skill%s, read-only "
               "in cck." % (shown, src, len(skills), "" if len(skills) == 1 else "s"))
    if names:
        summary += " Skills (with any skillOverrides value in effect here): %s." % (
            ", ".join(names))
    summary += " " + UNTESTED_NOTE % "account-synced skills"
    return Explanation(name=shown, dir=d, kind="group", effective=NA,
                       decided_by=LAYER_ACCOUNT, summary=summary)


# How a skill or command source is named when one shadows another.
SHADOW_TEXT = {LAYER_SKILLS: "user skill", LAYER_PROJECT_SKILLS: "project skill",
               LAYER_USER_COMMANDS: "user command",
               LAYER_PROJECT_COMMANDS: "project command",
               LAYER_BUILTIN: "built-in plugin skill", LAYER_ACCOUNT: "account skill"}


def shadow_text(src):
    return SHADOW_TEXT.get(src, LAYER_TEXT.get(src, str(src)))


def _also_shadowed(ex, skill, st, pools):
    """Name the other skills or commands with the same name, which the one
    explained takes precedence over."""
    if ":" in skill.name:
        return   # prefixed names (plugin and synced skills) cannot clash
    others = [s for s, _ in pools if s is not skill and s.name == skill.name]
    if not others:
        return
    win = shadow_text(LAYER_BUILTIN if st is not None and _is_builtin(st.plugin)
                      else skill.source)
    for s in others:
        if st is None or st.effective is True:
            ex.summary += (" Also: %s of the same name, not loaded because the %s takes "
                           "precedence." % (shadow_text(s.source), win))
        else:
            ex.summary += " Also: %s of the same name." % shadow_text(s.source)


def _shadow(groups, states=None):
    """Mark skills of the user skill, project skill, user command and project
    command groups (in that order, GROUP_SOURCES) that share a bare name with
    an earlier one: shadowed_by is the winner's source. A built-in plugin
    skill that is on comes first (_expected's order)."""
    winner = {}
    for st in states or []:
        if st.effective is True and _is_builtin(st.plugin) and st.skills is not UNKNOWN:
            for s in st.skills:
                winner.setdefault(s.name, LAYER_BUILTIN)
    for group in groups[:4]:
        for s in ([] if group is UNKNOWN else group):
            s.shadowed_by = winner.get(s.name)
            winner.setdefault(s.name, s.source)


def _also_bundled(ex, name, d):
    b = _bundled_for_explain(name, d)
    if b is not None:
        ex.summary += " Also: bundled skill %s (%s)." % (name, bundled_text(b))


_BARE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MAX_LISTINGS = 30   # transcripts checked for a name before giving up


def _bare(n):
    return isinstance(n, str) and bool(_BARE.match(n))


def _bundled_input(t, names):
    """(exe, exe version, session version, {name: description}) for the
    bare names among names that transcript t's skill_listing loaded, or
    None if there are none or no executable."""
    loaded = sources.loaded_skills(t)
    if loaded is UNKNOWN:
        return None
    want = [n for n in names if _bare(n) and n in loaded]
    if not want:
        return None
    exe, ver, ran = _executable_for(t)
    if not exe:
        return None
    descs = sources.listing_descriptions(t)
    descs = descs if isinstance(descs, dict) else {}
    return exe, ver, ran, {n: descs.get(n, "") for n in want}


def _prescan(inputs):
    """Scan each executable once for every (name, description) pair of the
    given _bundled_input results, so the later per-transcript lookups only
    read the cache."""
    union = {}
    for i in inputs:
        if i is not None:
            union.setdefault(i[0], set()).update(i[3].items())
    for exe, pairs in union.items():
        sources.bundled_evidence_pairs(exe, sorted(pairs))


def _bundled_from(t, names, inp=False):
    """{name: (Bundled, description)} for the bare names among names that
    transcript t's skill_listing loaded and that the Claude Code executable
    of t's own version contains. {} if none or if nothing can be checked.
    The one test of "bundled" shared by overview, search and explain: a
    name must be in a listing, because common words are quoted strings in
    the bundle and a hit for a name that was never loaded proves nothing.
    inp: a _bundled_input result already computed for (t, names)."""
    i = _bundled_input(t, names) if inp is False else inp
    if i is None:
        return {}
    exe, ver, ran, entries = i
    want, descs = list(entries), entries
    found = sources.bundled_evidence(exe, entries)
    if not isinstance(found, dict):
        return {}
    out = {n: (Bundled(name=n, evidence=found[n], version=ver, exe=exe,
                       session_version=ran), descs.get(n, ""))
           for n in want if found.get(n)}
    for n, b in _bundled_elsewhere([n for n in want if not found.get(n)],
                                   exe, ver, ran).items():
        out[n] = (b, descs.get(n, ""))
    return out


def _bundled_for_explain(name, d):
    """Bundled for a bare name that a session actually loaded, or None.

    Checks d's own transcripts first (newest first, at most MAX_LISTINGS),
    then the newest transcript of every directory, the same transcripts
    overview and search read (_bundled_skills), so all three agree. Each
    transcript is checked against the executable of its own version."""
    hit = _bundled_hit(name, d)
    return hit[0] if hit is not None else None


def _bundled_hit(name, d):
    """(Bundled, transcript that loaded it) for _bundled_for_explain, or None."""
    if not _bare(name):
        return None
    t = sources.latest_transcript(d)
    own = sources.dir_transcripts(os.path.dirname(t))[:MAX_LISTINGS] if t else []
    cands = list(dict.fromkeys(own + sources.newest_transcripts()))
    inputs = [_bundled_input(c, [name]) for c in cands]
    _prescan(inputs)   # one scan per executable, not one per description
    for c, i in zip(cands, inputs):
        hit = _bundled_from(c, [name], i).get(name)
        if hit is not None:
            return hit[0], c
    return None


def _seen_in(t):
    """{"version", "dir"} of a transcript: the Claude Code version it ran and
    the directory it belongs to (UNKNOWN when they cannot be read)."""
    return {"version": sources.transcript_version(t),
            "dir": sources.transcript_project_dir(t) or UNKNOWN}


# Why a bundled skill is marked seen in another directory (seen_in["why"]).
SEEN_NO_SESSION = "no session"     # d has no transcript
SEEN_UNREADABLE = "unreadable"     # d's newest transcript could not be read
SEEN_NOT_LOADED = "not loaded"     # d's newest transcript did not load it
_SEEN_LEAD = {
    SEEN_NO_SESSION: "No session has run in this directory yet",
    SEEN_UNREADABLE: "Whether the newest session here loaded it is unknown",
    SEEN_NOT_LOADED: "The newest session in this directory did not load it",
}


def _own_loaded(d):
    """Names loaded by directory d's newest transcript; None when d has no
    transcript, UNKNOWN when it cannot be read."""
    own = sources.latest_transcript(d)
    return sources.loaded_skills(own) if own else None


def _seen_elsewhere(name, d, t, own=False):
    """_seen_in(t) plus "why" when directory d's newest transcript did not
    load name or cannot tell (so a bundled skill found in another session is
    not shown as loaded here); None when it did. own: _own_loaded(d), if
    already known."""
    own = _own_loaded(d) if own is False else own
    if own is None:
        why = SEEN_NO_SESSION
    elif own is UNKNOWN:
        why = SEEN_UNREADABLE
    elif name in own:
        return None
    else:
        why = SEEN_NOT_LOADED
    return dict(_seen_in(t), why=why)


def seen_sentence(seen):
    """The sentence explain and the overview's e add for a Skill.seen_in
    value: 'No session has run in this directory yet; it was seen in X.'"""
    why = seen.get("why") if isinstance(seen, dict) else None
    return "%s; it was seen in %s." % (_SEEN_LEAD.get(why, _SEEN_LEAD[SEEN_NOT_LOADED]),
                                       seen_text(seen))


# Kinds of skill_label_parts() entries.
LABEL_BUNDLED_UNKNOWN = "bundled unknown"   # disableBundledSkills cannot be told
LABEL_BUNDLED_OFF = "bundled off"           # value: the deciding layer
LABEL_OVERRIDE = "override"                 # value: the skillOverrides value
LABEL_IGNORED = "ignored"                   # value: an ignored skillOverrides value
LABEL_SHADOWED = "shadowed"                 # value: LAYER_* that takes precedence
LABEL_SEEN = "seen"                         # value: Skill.seen_in


def skill_label_parts(s):
    """[(kind, value)] of the status marks of a skill row, in order: the
    override, or what replaces it (disableBundledSkills unless a hiding
    override applies; an ignored value for plugin skills), then shadowed,
    then seen in. The CLI writes them all; the TUI picks one."""
    parts = []
    hidden = s.override in SKILL_OVERRIDE_HIDDEN
    if s.off_by is UNKNOWN and not hidden:
        parts.append((LABEL_BUNDLED_UNKNOWN, None))
    elif s.off_by and not hidden:
        parts.append((LABEL_BUNDLED_OFF, s.off_by))
    elif isinstance(s.override, str):
        parts.append((LABEL_OVERRIDE, s.override))
    elif isinstance(s.override_ignored, str):
        parts.append((LABEL_IGNORED, s.override_ignored))
    if s.shadowed_by:
        parts.append((LABEL_SHADOWED, s.shadowed_by))
    if s.seen_in:
        parts.append((LABEL_SEEN, s.seen_in))
    return parts


def seen_text(seen):
    """'2.1.317, ~/service/hpc-arena-server' for a Skill.seen_in value."""
    ver = seen.get("version") if isinstance(seen, dict) else None
    where = seen.get("dir") if isinstance(seen, dict) else None
    ver = ver if isinstance(ver, str) else "unknown version"
    where = _short_home(where) if isinstance(where, str) else "unknown directory"
    return "%s, %s" % (ver, where)


def _short_home(path):
    h = sources.home().rstrip("/")
    if path == h or path.startswith(h + "/"):
        return "~" + path[len(h):]
    return path


def _explain_skill(skill, st, layers, home, d, origin=None):
    value, olayer, ignored = _effective_override(skill, layers, home)
    reasons = []
    if st is not None:
        reasons += st.layers
        base_on, base_src = st.effective, st.src
        origin = "from plugin %s (%s, decided by %s)" % (
            st.plugin.id, _onoff(st.effective), LAYER_TEXT.get(st.src, "unknown layer"))
    else:
        base_on, base_src = True, skill.source
        origin = origin or "from " + LAYER_TEXT.get(skill.source, skill.source)
    reasons += _override_reasons(skill, layers, home)
    off, off_layer = (None, None)
    if skill.source == LAYER_BUNDLED:
        off, off_layer = _bundled_off(layers, home)
        reasons += _bundled_off_reasons(layers, home)
    if value is UNKNOWN:
        eff, by = UNKNOWN, UNKNOWN
        ov_text = "skillOverrides could not be read"
    elif off is UNKNOWN and value not in SKILL_OVERRIDE_HIDDEN:
        eff, by = UNKNOWN, UNKNOWN
        ov_text = BUNDLED_OFF_UNKNOWN + ", so whether it loads here is unknown"
        if value:
            ov_text += " (skillOverrides %r in %s)" % (value, LAYER_TEXT[olayer])
    elif off is True and value not in SKILL_OVERRIDE_HIDDEN:
        eff, by = False, off_layer
        ov_text = "turned off by disableBundledSkills: true in %s" % LAYER_TEXT[off_layer]
        if value:
            ov_text += " (skillOverrides %r in %s)" % (value, LAYER_TEXT[olayer])
    elif value in SKILL_OVERRIDE_HIDDEN:
        eff, by = (False if base_on is not UNKNOWN else UNKNOWN), olayer
        ov_text = "hidden by skillOverrides %r in %s" % (value, LAYER_TEXT[olayer])
    else:
        eff, by = base_on, base_src
        if value == "name-only":
            ov_text = ("skillOverrides 'name-only' in %s (listed without its description)"
                       % LAYER_TEXT[olayer])
        elif value:
            ov_text = "skillOverrides %r in %s" % (value, LAYER_TEXT[olayer])
        elif ignored:
            ov_text = "skillOverrides %r is set but ignored" % ignored
        else:
            ov_text = "no skillOverrides entry"
    summary = "%s: %s; %s; %s." % (skill.name, origin, ov_text, _uses(skill.usage))
    kind, untested = _override_kind(skill)
    note = _override_note(skill, olayer, st is not None and st.effective is False)
    # A plugin skill gets the caveat only when a skillOverrides entry is set
    # (and ignored); other untested kinds get it even without an entry.
    if note and (value or ignored or (untested and kind != KIND_PLUGIN)):
        summary += " " + note
    if skill.source == LAYER_BUNDLED:
        if off is True or off is UNKNOWN:
            summary += " " + BUNDLED_OFF_NOTE
        summary += " " + BUNDLED_ENV_NOTE
    if home:
        summary += " " + HOME_NOTE
    return Explanation(name=skill.name, dir=d, kind="skill", effective=eff,
                       decided_by=by, layers=reasons, summary=summary)


# ---------------------------------------------------------------- search

_SEP = re.compile(r"[-_:]+")


def _norm_text(t):
    """Lower case, with '-', '_' and ':' as spaces ('code-review' -> 'code review')."""
    return " ".join(_SEP.sub(" ", t.lower()).split())


def _terms(query):
    """Whitespace-separated query terms, normalised like the text they are
    matched against; a term such as 'code-review' stays one phrase."""
    return [t for t in (_norm_text(w) for w in (query or "").split()) if t]


def _hits(terms, *texts):
    """The terms found in any of texts."""
    blob = " | ".join(_norm_text(t) for t in texts if isinstance(t, str))
    return {t for t in terms if t in blob}


def _match(terms, *texts):
    """True when every term appears in one of texts (AND across terms)."""
    return len(_hits(terms, *texts)) == len(set(terms))


# Public names for the TUI's session-pane filter (same matching as search).
query_terms = _terms
matches = _match


def filter_hits(query, states, groups):
    """Pure search over already-resolved data. groups: extra skill lists
    (user skills, synced skills, bundled skills) shown without an owning
    plugin. The query is split on whitespace; an item matches when every
    term is in its name, id or description. A plugin also matches when its
    own fields and its skills' fields together hold every term; then the
    skills holding any term are shown."""
    terms = _terms(query)
    hits = []
    for st in states:
        p = st.plugin
        own = (p.id, p.name, p.description)
        pm = _match(terms, *own)
        sk = [] if st.skills is UNKNOWN else st.skills
        skills = [s for s in sk if _match(terms, s.name, s.description)]
        if not pm and not skills and terms:
            got = _hits(terms, *own)
            part = [s for s in sk if _hits(terms, s.name, s.description)]
            for s in part:
                got |= _hits(terms, s.name, s.description)
            if len(got) == len(set(terms)):
                pm, skills = bool(_hits(terms, *own)), part
        if pm or skills:
            hits.append(SearchHit(state=st, plugin_matched=pm, skills=skills))
    for group in groups:
        if group is UNKNOWN:
            continue
        skills = [s for s in group if _match(terms, s.name, s.description)]
        if skills:
            hits.append(SearchHit(state=None, plugin_matched=False, skills=skills))
    return hits


def extra_skill_groups(states=None, project_dir=None):
    """[user skills, project skills, user commands, project commands, synced
    skills, bundled skills] (GROUP_SOURCES order; any but bundled may be
    UNKNOWN) for search and display. states (optional) lets bundled skills
    skip names that a plugin (e.g. a built-in one) provides. With
    project_dir, the project groups are read from it and each skill gets
    the skillOverrides value in effect there; bundled skills turned off by
    disableBundledSkills get off_by (the deciding layer, or UNKNOWN when
    that setting cannot be told), and bundled skills that the directory's
    newest transcript did not load get seen_in. Without it the project
    groups are empty. Skills shadowed by an earlier one of the same name
    get shadowed_by (_shadow)."""
    d = _norm(project_dir) if project_dir is not None else None
    user, synced = _user_skills(), _synced_skills()
    local = [g for _, g in _dir_groups(d)]
    known = set()
    for group in [user, synced] + local:
        if group is not UNKNOWN:
            known |= {s.name for s in group} | {s.short for s in group}
    for st in states or []:
        if st.skills is not UNKNOWN:
            known |= {s.name for s in st.skills}
    origins = {}
    bundled = _bundled_skills(known, origins)
    groups = [user] + local + [synced, bundled]
    _shadow(groups, states)
    if d is not None:
        layers, home = sources.read_settings_layers(d), _is_home(d)
        for group in groups:
            for s in ([] if group is UNKNOWN else group):
                s.override, _, s.override_ignored = _effective_override(s, layers, home)
        off, layer = _bundled_off(layers, home)
        if off is True or off is UNKNOWN:
            for s in bundled:
                s.off_by = layer if off is True else UNKNOWN
        # The bundled group is a union over every directory's newest
        # transcript: a name this directory's newest one did not load is
        # marked with where it was seen, so it is not shown as loaded here.
        own = _own_loaded(d)
        for s in bundled:
            t = origins.get(s.name)
            if t is not None:
                s.seen_in = _seen_elsewhere(s.name, d, t, own)
    return groups


def _bundled_skills(known, origins=None):
    """Bundled skills that recent sessions loaded: bare names from the
    skill_listing of the newest transcript of each directory, kept only when
    found in the Claude Code executable of that transcript's version (see
    _bundled_from; explain uses the same test). [] if none can be checked.
    origins (a dict), when given, gets name -> the transcript it came from."""
    out, seen = [], set(known)
    table = sources.usage().get("skills", UNKNOWN)
    ts = [t for t in sources.newest_transcripts()
          if sources.loaded_skills(t) is not UNKNOWN]
    # Every candidate pair first, so each executable is scanned once.
    _prescan([_bundled_input(t, [n for n in sources.loaded_skills(t) if n not in seen])
              for t in ts])
    for t in ts:
        names = sources.loaded_skills(t)
        found = _bundled_from(t, [n for n in names if n not in seen])
        for n in sorted(found):
            seen.add(n)
            s = Skill(name=n, short=n, description=found[n][1], source=LAYER_BUNDLED)
            s.usage = _skill_usage(table, n)
            if origins is not None:
                origins[n] = t
            out.append(s)
    return sorted(out, key=lambda s: s.name)


def prefetch_bundled():
    """Start the bundled-skill check (_bundled_skills) in a daemon thread and
    return the thread. Searching a Claude Code executable takes a second or
    more per version when nothing is cached, so overview, search and the TUI
    run it while "claude plugin list" runs; the later _bundled_skills call
    then reads the cache (sources.bundled_evidence waits for a scan that is
    still running). Callers join the thread before they need the result."""
    def warm():
        try:
            _bundled_skills(set())
        except Exception:   # a prefetch must never break the real call
            pass
    th = threading.Thread(target=warm, name="cck-bundled", daemon=True)
    th.start()
    return th


def search(query, dir):
    warm = prefetch_bundled()
    states = plugin_states(dir, with_tokens=False)
    warm.join()
    return filter_hits(query, states, extra_skill_groups(states, dir))


# ---------------------------------------------------------------- overview

def _summary(states, home, list_ok=True):
    """One line of counts. The counts that ask for action (updates, plugins
    named in enabledPlugins but not installed, unknown states) come first, so
    a narrow pane that cuts the line still shows them. Plugins that are on
    are counted by the layer that turned them on, built-in and synced ones
    included when a settings layer decides them; the rest of those are
    "read-only"."""
    def n(pred):
        return sum(1 for st in states if pred(st))

    def ghost(s):
        return s.mark == MARK_MISSING

    def ro(s):
        return s.mark in (MARK_READONLY, MARK_READONLY_OFF)

    def on_by(layer):
        return lambda s: (s.mark in (MARK_GLOBAL, MARK_PROJECT, MARK_READONLY)
                          and s.src == layer)

    parts = []
    up = n(lambda s: s.plugin.latest_status == LATEST_OUTDATED)
    if up:
        parts.append("%d update%s available" % (up, "" if up == 1 else "s"))
    g = n(ghost)
    if g:
        parts.append("%d not installed" % g)
    u = n(lambda s: s.mark is UNKNOWN)
    if u:
        parts.append("%d unknown" % u)
    on = ["%d user" % n(on_by(LAYER_USER))]
    for layer in (LAYER_PROJECT, LAYER_LOCAL):
        k = n(on_by(layer))
        if k:
            on.append("%d %s" % (k, layer))
    parts.append(" + ".join(on) + " on")
    x = n(lambda s: s.mark == MARK_OFF_HERE or (
        s.mark == MARK_READONLY_OFF and s.src in (LAYER_PROJECT, LAYER_LOCAL)))
    if x:
        parts.append("%d off here" % x)
    parts.append("%d off" % n(lambda s: s.mark == MARK_OFF or (
        s.mark == MARK_READONLY_OFF and s.src == LAYER_USER)))
    if list_ok:
        rest = [s for s in states if ro(s) and s.src not in SETTINGS_LAYERS]
        off = sum(1 for s in rest if s.mark == MARK_READONLY_OFF)
        parts.append("%d read-only%s" % (len(rest), " (%d off)" % off if off else ""))
    else:
        parts.append("read-only unknown (plugin list unavailable)")
    text = ", ".join(parts)
    if home:
        text += " (home: project settings = user settings)"
    return text


def project_badge(project_dir):
    """Compact "+1P -1x" (CLI codes) of project_badge_plugins."""
    b = project_badge_plugins(project_dir)
    if not isinstance(b, tuple):
        return b
    on, off = b
    return " ".join((["+%dP" % len(on)] if on else []) + (["-%dx" % len(off)] if off else []))


def project_badge_plugins(project_dir):
    """(names turned on here, names turned off here), sorted: plugins that
    project or local settings turn on ([P]) or off ([x]) in a directory;
    ([], []) when it matches user settings; "settings unk" if a settings file cannot be read. Uses only the settings
    files and installed_plugins.json (no claude calls), with the same rule
    as the overview marks and summary. Built-in and synced plugins count
    when project or local settings decide them: off as -x, on as +P when
    user settings turn them off. Marketplace ids that are not installed are
    skipped, as in the summary's on / off-here counts.

    In ~ the project settings file is the user settings file, so only local
    settings (~/.claude/settings.local.json) can differ from user settings:
    the badge compares the local layer with the user layer, counted the same
    way (the rows there still show only [G] / [ ])."""
    d = _norm(project_dir)
    home = _is_home(d)
    layers = sources.read_settings_layers(d)
    pids = []
    for name in ((LAYER_LOCAL,) if home else (LAYER_PROJECT, LAYER_LOCAL)):
        m = getattr(layers.get(name), "enabled_plugins", None)
        if m is UNKNOWN:
            return "settings unk"
        if isinstance(m, dict):
            pids += [p for p in m if p not in pids]
    recs = sources.installed_records() if pids else None
    on, off = [], []
    for pid in pids:
        pname, mkt = _split_id(pid)
        plugin = Plugin(id=pid, name=pname, marketplace=mkt)
        if pid.endswith(BUILTIN_SUFFIX) or mkt == SYNCED_SCOPE:
            plugin.enabled = True   # not used: a project or local value is set
            _, src, eff = _decide_readonly(plugin, layers, home)
            if src is UNKNOWN:
                return "settings unk"
            if src in ((LAYER_LOCAL,) if home else (LAYER_PROJECT, LAYER_LOCAL)):
                user = _layer_value(layers.get(LAYER_USER), pid)
                if eff is False:
                    off.append(pname)
                elif eff is True and user is False:
                    on.append(pname)
            continue
        if isinstance(recs, dict) and pid not in recs:
            continue   # not installed: counted apart ("not installed") in the summary
        # In ~ the project layer is the user file, so deciding as for any
        # other directory compares local with user ([P] / [x] here).
        mark, _, _ = _decide_mark(pid, layers, False, plugin)
        if mark is UNKNOWN:
            return "settings unk"
        if mark == MARK_PROJECT:
            on.append(pname)
        elif mark == MARK_OFF_HERE:
            off.append(pname)
    return sorted(on), sorted(off)


def overview(dir, with_tokens=True):
    """Overview of a directory. Without tokens, no "plugin details" call
    runs except for built-in plugins (their skill lists); the TUI fills the
    tok column later from cached_tokens."""
    d = _norm(dir)
    states, _, home, list_ok = _states(d, with_tokens=with_tokens)
    # One order everywhere (TUI sections, session view, CLI): by name.
    states.sort(key=lambda st: (st.plugin.name.lower(), st.plugin.id))
    return Overview(dir=d, is_home=home, states=states,
                    summary=_summary(states, home, list_ok), plugin_list_ok=list_ok)


# ---------------------------------------------------------------- inventory

def inventory(dir, ctx, session=None, **known):
    """The right pane's drill-down tree of a folder (project mode) or a
    session in it: an Inventory (model.py) of Nodes, kind -> owner -> item.
    See cck/inventory.py (build) for the arguments."""
    from . import inventory as _inventory
    return _inventory.build(dir, ctx, session, **known)
