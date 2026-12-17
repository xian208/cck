"""Combine raw sources into answers: plugin marks, expected skills, session
diffs, explanations, search and the overview. Read-only.

Settings layers apply local > project > user. skillOverrides (observed on
Claude Code 2.1.337) is ignored for plugin skills; others use their plain
name. Untested cases follow the plain rule and explanations say so."""

import dataclasses
import datetime
import os
import re
import shlex
import threading

from . import remote, sources
from .model import (
    ACCOUNT_MARKETPLACE,
    ACCOUNT_UPLOADS,
    BUILTIN_SUFFIX,
    DIFF_ADD,
    DIFF_REMOVE,
    DIFF_UNEXPLAINED,
    EVIDENCE_DESC,
    LATEST_CURRENT,
    LATEST_DIFFERENT,
    LATEST_OUTDATED,
    LAYER_ACCOUNT,
    LAYER_BUILTIN,
    LAYER_BUNDLED,
    LAYER_LOCAL,
    LAYER_PROJECT,
    LAYER_PROJECT_AGENTS,
    LAYER_PROJECT_COMMANDS,
    LAYER_PROJECT_SKILLS,
    LAYER_SKILLS,
    LAYER_USER,
    LAYER_USER_AGENTS,
    LAYER_USER_COMMANDS,
    MARK_GLOBAL,
    MARK_MISSING,
    MARK_OFF,
    MARK_OFF_HERE,
    MARK_PROJECT,
    MARK_READONLY,
    MARK_READONLY_OFF,
    NA,
    NONE_RECORDED,
    NOT_TRUSTED,
    SETTINGS_LAYERS,
    SKILL_OVERRIDE_HIDDEN,
    SRC_ABBR,
    SYNCED_SCOPE,
    SYNCED_SKILL_PREFIX,
    UNKNOWN,
    UNKNOWN_SHORT,
    Bundled,
    ContextStart,
    ExpectedSkills,
    Explanation,
    Hook,
    LayerReason,
    McpTokens,
    NotCompared,
    Overview,
    Plugin,
    PluginState,
    SearchHit,
    Session,
    SessionDetail,
    Skill,
    SkillDiff,
    Switch,
    SwitchList,
    TokenRow,
    TokenUsage,
    TreeNode,
    Usage,
    to_jsonable,
)
from .sources import _plural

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


def _norm(path):
    return os.path.abspath(os.path.expanduser(path))


def _is_home(path):
    try:
        return os.path.realpath(path) == os.path.realpath(sources.home())
    except OSError:
        return False


def _onoff(value):
    return "unknown" if value is UNKNOWN else "on" if value else "off"


def _layer_text(layer):
    return LAYER_TEXT.get(layer, "unknown layer")


def _is_builtin(p):
    return p.builtin or p.id.endswith(BUILTIN_SUFFIX)


def _is_synced(p):
    return p.synced or p.scope == SYNCED_SCOPE


def _is_readonly(p):
    return _is_builtin(p) or _is_synced(p)


def _layer_value(layer, key, attr="enabled_plugins"):
    """Value of key in one layer: the value, None if not set, UNKNOWN."""
    if layer is None:
        return None
    m = getattr(layer, attr)
    if m is UNKNOWN or getattr(layer, "data", None) is UNKNOWN:
        return UNKNOWN
    if not isinstance(m, dict) or key not in m:
        return None
    # A value of the wrong type (null, "false", a list) is malformed: unknown.
    want = bool if attr == "enabled_plugins" else str
    return m[key] if isinstance(m[key], want) else UNKNOWN


def _first_set(chain):
    """(value, layer) of the first set value of [(layer, value)]; (None, None)
    if none is set; UNKNOWN if an unreadable layer comes first."""
    for name, value in chain:
        if value is UNKNOWN:
            return UNKNOWN, UNKNOWN
        if value is not None:
            return value, name
    return None, None


def _chain(layers, home, get):
    """[(layer, get(layer))], local > project > user (in ~ project is the user file)."""
    names = [LAYER_LOCAL] + ([] if home else [LAYER_PROJECT]) + [LAYER_USER]
    return [(n, get(layers.get(n))) for n in names]


def _reasons(layers, home, key, get, setting, said, decider=None,
             bad="file could not be read"):
    """LayerReason rows (user, project, local) for one setting."""
    out = []
    for name in (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL):
        layer = layers.get(name)
        value = get(layer)
        if name == LAYER_PROJECT and home:
            note = "same file as user settings (home directory)"
        elif value is UNKNOWN:
            note = bad
        elif value is None:
            note = setting + " not set"
        else:
            note = said(value)
        out.append(LayerReason(name, layer.path if layer else None, value, note, key=key,
                               decides=name == decider))
    return out


def _decide_mark(pid, layers, home, plugin):
    """Return (mark, src, effective) for a toggleable plugin."""
    user = _layer_value(layers.get(LAYER_USER), pid)
    value, src = _first_set(_chain(layers, home, lambda layer: _layer_value(layer, pid)))
    if value is None:
        # Not set in any layer: fall back to what plugin list reports.
        value = plugin.enabled if isinstance(plugin.enabled, bool) else UNKNOWN
        src, user = LAYER_USER, value
    if value is UNKNOWN:
        return UNKNOWN, UNKNOWN, UNKNOWN
    if user is UNKNOWN:
        return UNKNOWN, src, value
    if home:
        return (MARK_GLOBAL if value else MARK_OFF), src, value
    glob = user is True   # not set in user settings counts as off there
    marks = {(True, True): MARK_GLOBAL, (False, True): MARK_PROJECT,
             (True, False): MARK_OFF_HERE, (False, False): MARK_OFF}
    return marks[glob, bool(value)], src, value


def _decide_readonly(p, layers, home):
    """(mark, src, effective) of a built-in or synced plugin; with no layer
    naming it, plugin list's enabled flag decides. One that a same-named local
    plugin replaces is not loaded, whatever that flag says."""
    if p.shadowed_by:
        return MARK_READONLY_OFF, LAYER_ACCOUNT, False
    value, src = _first_set(_chain(layers, home, lambda layer: _layer_value(layer, p.id)))
    listed = p.enabled if isinstance(p.enabled, bool) else UNKNOWN
    if value is UNKNOWN:
        value = listed
    elif value is None:
        value, src = listed, LAYER_BUILTIN if _is_builtin(p) else LAYER_ACCOUNT
    if value is UNKNOWN:
        return UNKNOWN, src, UNKNOWN
    return (MARK_READONLY if value else MARK_READONLY_OFF), src, value


def _split_id(pid):
    name, _, mkt = pid.partition("@")
    return name, mkt


def _usage_of(table, key):
    return table[key] if isinstance(table, dict) and key in table else Usage()


def _skill_usage(table, key):
    """skillUsage lists only invoked skills: a missing key is NONE_RECORDED.
    (pluginUsage lists unused plugins with 0, so there it stays unknown.)"""
    if isinstance(table, dict) and key not in table:
        return Usage(count=NONE_RECORDED)
    return _usage_of(table, key)


def _fill_descriptions(skills):
    """Give skills without a description (built-in plugin skills) the text of
    the newest skill_listing that has it."""
    want = {s.name for s in skills if not s.description}
    found = {}
    for t in sources.newest_transcripts() if want else ():
        descs = sources.listing_descriptions(t)
        if isinstance(descs, dict):
            found.update((n, descs[n]) for n in want - set(found) if descs.get(n))
        if len(found) == len(want):
            break
    for s in skills:
        if not s.description and s.name in found:
            s.description = found[s.name]


# Where "claude plugin list" runs when d does not matter (_list_cwd).
LIST_CWD = os.sep


def _list_cwd(d, layers):
    """Where to run "claude plugin list" for d: LIST_CWD serves every folder
    unless d's own settings are unreadable or malformed or an install is scoped."""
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
    """Start "claude plugin list" (and with details every "plugin details")
    in a daemon thread; returns the thread."""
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
    skill_use = all_use.get("skills", UNKNOWN)
    mkts = sources.marketplaces()
    recs = sources.installed_records()

    plugins = list(plist) if plist is not UNKNOWN else []
    known = {p.id for p in plugins}
    for name in (LAYER_USER, LAYER_PROJECT, LAYER_LOCAL):
        m = getattr(layers.get(name), "enabled_plugins", None)
        for pid in m if isinstance(m, dict) else ():
            if pid not in known:
                known.add(pid)
                pname, mkt = _split_id(pid)
                plugins.append(Plugin(id=pid, name=pname, marketplace=mkt, installed=(
                    False if plist is not UNKNOWN else UNKNOWN)))

    def details(p):
        return p.installed is True and (with_tokens or _is_builtin(p))

    sources.prefetch_plugin_details([_details_args(p) for p in plugins if details(p)])
    states, builtin_skills = [], []
    for p in plugins:
        mark, src, eff = (_decide_readonly(p, layers, home) if _is_readonly(p)
                          else _decide_mark(p.id, layers, home, p))
        configured = eff
        if p.installed is False:
            # Its own mark, so the summary's "N not installed" can be found.
            mark, eff = MARK_MISSING, False
        elif p.installed is UNKNOWN and eff is True:
            eff = UNKNOWN
        _fill_latest(p, mkts, recs)
        _fill_description(p, mkts)
        det = sources.plugin_details(*_details_args(p)) if details(p) else UNKNOWN
        skills = UNKNOWN
        if p.installed is True and _is_builtin(p):
            if det is not UNKNOWN and isinstance(det.skills, list):
                skills = [Skill(name=n, short=n, source=LAYER_BUILTIN) for n in det.skills]
                builtin_skills.extend(skills)
        elif p.installed is True and p.install_path:
            skills = sources.plugin_skills(p.install_path, p.name)
        for s in skills if skills is not UNKNOWN else ():
            s.plugin_id = p.id
            s.override, _, s.override_ignored = _effective_override(s, layers, home)
            s.usage = _skill_usage(skill_use, s.name)
        states.append(PluginState(
            plugin=p, mark=mark, src=src, layers=_plugin_reasons(p.id, layers, home, src),
            usage=_usage_of(all_use.get("plugins", UNKNOWN), p.id), skills=skills,
            tokens=det.always_on_tokens if with_tokens and det is not UNKNOWN else UNKNOWN,
            effective=eff, configured=configured))
    _fill_descriptions(builtin_skills)
    return states, layers, home, plist is not UNKNOWN


def _plugin_reasons(pid, layers, home, decider):
    return _reasons(layers, home, "enabledPlugins[%s]" % pid,
                    lambda layer: _layer_value(layer, pid), "enabledPlugins",
                    lambda v: "enabledPlugins sets it %s" % _onoff(v), decider)


def _plain_override(name, layers, home):
    """(value, layer) of skillOverrides[name], local > project > user."""
    return _first_set(_chain(
        layers, home, lambda layer: _layer_value(layer, name, "skill_overrides")))


def plugin_states(project_dir, with_tokens=True):
    return _states(project_dir, with_tokens)[0]


def _details_args(p):
    return p.name, p.version if isinstance(p.version, str) else None, _is_builtin(p)


def unused_from_states(states):
    """Plugins on here, unused (pluginUsage 0) with a skill or tokens; not
    built-in or synced. Most tokens first. Candidates only."""
    def key(st):
        t = st.tokens
        return (0, -t) if sources._is_int(t) else (1, 0), st.plugin.name.lower(), st.plugin.id

    def unused(st):
        c = getattr(st.usage, "count", UNKNOWN)
        skills = st.skills if isinstance(st.skills, list) else []
        return c == 0 and c is not False and (
            bool(skills) or (sources._is_int(st.tokens) and st.tokens > 0))

    return sorted((st for st in states if st.effective is True
                   and not _is_readonly(st.plugin) and unused(st)), key=key)


def unused_candidates(dir):
    """unused_from_states of the overview of dir (with tokens)."""
    return unused_from_states(overview(dir).states)


def unused_total(cands):
    """(sum of the known tokens, number of candidates with unknown tokens)."""
    known = [st.tokens for st in cands if sources._is_int(st.tokens)]
    return sum(known), len(cands) - len(known)


def _hook_rows(found, src, origin, path):
    if found is UNKNOWN:
        return [Hook(event=UNKNOWN, matcher=UNKNOWN, command=UNKNOWN, src=src,
                      origin=origin, path=path)]
    return [Hook(event=h["event"], matcher=h["matcher"], command=h["command"], src=src,
                 origin=origin, type=h["type"], cond=h["if"], path=path) for h in found]


def _by_name(states):
    return sorted(states, key=lambda x: (x.plugin.name.lower(), x.plugin.id))


def _all_hooks(layers, states):
    """Hooks of the settings files, then of the plugins on here, by name."""
    out = []
    for name in SETTINGS_LAYERS:
        layer = layers.get(name)
        if layer is None or layer.same_as_user or not layer.exists:
            continue
        data = layer.data
        found = sources.parse_hooks(data.get("hooks")) if isinstance(data, dict) else UNKNOWN
        out += _hook_rows(found, name, os.path.basename(layer.path), layer.path)
    for st in _by_name(states):
        p = st.plugin
        if st.effective is True and p.install_path:
            out += _hook_rows(sources.plugin_hooks(p.install_path), st.src, p.name,
                              os.path.join(p.install_path, "hooks", "hooks.json"))
    return out


def _hook_runs(hooks, events):
    """[(hook, fired, avg_ms, failed)]: events matched by (event, command)."""
    runs = {}
    for e in events if events is not UNKNOWN else ():
        runs.setdefault((e.get("hookEvent"), e.get("command")), []).append(e.get("durationMs"))
    rows, taken = [], set()
    for h in hooks:
        key = (h.event, h.command)
        if events is UNKNOWN or h.event is UNKNOWN or not runs.get(key):
            fired = avg = UNKNOWN
        elif key in taken:
            fired = avg = NA   # same event and command as a row above: counted there
        else:
            taken.add(key)
            ms = [x for x in runs[key] if sources._is_int(x)]
            fired = len(runs[key])
            avg = round(sum(ms) / len(ms)) if ms else UNKNOWN
        rows.append((h, fired, avg, UNKNOWN))
    return rows


def _defaults(dir, transcript, states):
    """(dir, transcript, states), defaulting to the newest transcript and states."""
    d = _norm(dir)
    if states is None:
        states = plugin_states(d, with_tokens=False)
    return d, sources.latest_transcript(d) if transcript is None else transcript, states


def hook_table(dir, transcript=None, states=None):
    """Hooks in effect in dir with their runs in transcript; see model.py."""
    d, transcript, states = _defaults(dir, transcript, states)
    events = sources.hook_events(transcript) if transcript else UNKNOWN
    return _hook_runs(_all_hooks(sources.read_settings_layers(d), states), events)


_PLACEHOLDER_COMMAND = re.compile(r"^command hook \d+$")


def unmatched_hook_runs(rows, events):
    """(no_command, unmatched): event records that match no row. no_command
    counts Claude Code's placeholder "command hook N", which no row can match."""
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
    out: arguments may hold paths or secrets."""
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
    """A hook_table row as JSON (cck hooks --json), short command only."""
    h, fired, avg, failed = row
    return to_jsonable({"event": h.event, "matcher": h.matcher, "if": h.cond,
                        "type": h.type, "short": command_text(h),
                        "src": h.src, "from": h.origin, "file": h.path,
                        "fired": fired, "avg_ms": avg, "failed": failed})


MCP_CONNECTOR = "claude.ai connector"
MCP_SESSION_ONLY = "seen in session"
MCP_OFF_ONLY = "turned off here"
MCP_CONTEXT_ONLY = "seen by /context"
MCP_SCOPE_TEXT = {"local": "local (~/.claude.json)", "project": "project (.mcp.json)",
                  "user": "user (~/.claude.json)"}
MCP_UNREADABLE = {"local": "~/.claude.json", "project": ".mcp.json"}
MCP_NO_AUTH = "·"


def _mcp_auth_text(cache, key):
    if cache is UNKNOWN:
        return UNKNOWN_SHORT
    if key not in cache:
        return MCP_NO_AUTH
    when = cache[key]
    return "needs auth (flagged %s)" % (when[:10] if isinstance(when, str) else UNKNOWN_SHORT)


def _extra_row(cache, name, other):
    origin = MCP_CONNECTOR if name.startswith("claude.ai ") else other
    return name, origin, _mcp_auth_text(cache, name), UNKNOWN_SHORT


def _mcp_servers(dir, states):
    """[(name, origin, auth key, session names, tool prefixes)] of dir's
    servers: plugins on here, then local, project and user ones."""
    out = []
    for st in _by_name(states):
        p = st.plugin
        for s in p.mcp_servers or [] if st.effective is True else ():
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
        a = e["approved"]
        origin = MCP_SCOPE_TEXT.get(scope, scope) + (
            ", not approved" if a is None else ", approval unk" if a is UNKNOWN else "")
        out.append((name, origin, name, {name}, {sources.mcp_tool_prefix(name)}))
    return out


def mcp_table(dir, transcript=None, states=None):
    """MCP servers for dir: [(name, origin, auth, last_session)]; see model.py."""
    d, transcript, states = _defaults(dir, transcript, states)
    cache = sources.mcp_auth_cache()
    status = names = tools = UNKNOWN
    if transcript:
        status = sources.mcp_status(transcript)
        names = sources.mcp_instruction_names(transcript)
        tools = sources.mcp_tool_servers(transcript)
    pending, failed = (set(v) if isinstance(v, list) else set()
                       for v in (getattr(status, "pending", None), getattr(status, "failed", None)))
    names = names if isinstance(names, set) else set()
    tools = tools if isinstance(tools, set) else set()

    def state(cands, prefixes):
        if cands & failed:
            return "failed"
        if cands & pending:
            return "pending"
        return "loaded" if cands & names or prefixes & tools else UNKNOWN_SHORT

    rows, known = [], set()
    for name, origin, key, cands, prefixes in _mcp_servers(d, states):
        known |= cands
        auth = UNKNOWN_SHORT if key is None else _mcp_auth_text(cache, key)
        rows.append((name, origin, auth, state(cands, prefixes)))
    # Known only from the session: connectors, built-in or unmatched servers.
    extra = sorted((names | pending | failed) - known,
                   key=lambda n: (not n.startswith("claude.ai "), n.lower()))
    for name in extra:
        known.add(name)
        rows.append(_extra_row(cache, name, MCP_SESSION_ONLY)[:3]
                    + (state({name}, {sources.mcp_tool_prefix(name)}),))
    # Turned off here but listed nowhere above: kept so they can be turned back on.
    off = sources.disabled_mcp_servers(d)
    for name in sorted(off - known if isinstance(off, set) else (), key=str.lower):
        m = re.match(r"^plugin:([^:]+):(.+)$", name)
        rows.append((name, "plugin " + m.group(1), _mcp_auth_text(cache, name), UNKNOWN_SHORT)
                    if m else _extra_row(cache, name, MCP_OFF_ONLY))
    return rows


def _plugin_server(row):
    """(plugin, server) of a mcp_table row of a plugin's server, else None."""
    name, origin = row[0], row[1]
    if not (isinstance(origin, str) and origin.startswith("plugin ")):
        return None
    plugin = origin[len("plugin "):]
    return plugin, name.split(":", 1)[1] if ":" in name else name


def mcp_switch_name(row):
    """The disabledMcpServers name of a mcp_table row (2.1.340):
    "plugin:<plugin>:<server>" for a plugin's server, else its name."""
    name = row[0]
    if not isinstance(name, str):
        return None
    ps = _plugin_server(row)
    if ps is None or name.startswith("plugin:"):
        return name
    plugin = ps[0]
    server = name[len(plugin) + 1:] if name.startswith(plugin + ":") else name
    return "plugin:%s:%s" % (plugin, server)


def mcp_json(row):
    """A mcp_table row as JSON (cck mcp --json); auth_flagged: the flagged
    date, null when not flagged, "unknown" when the cache is unreadable."""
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
    """[(kind, source, chars, CLAUDE.md length now | None)] of a session's
    context, largest first; UNKNOWN if unreadable, [] without a transcript."""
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
    """True when a CLAUDE.md row's file length differs now (both known)."""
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


CTX_LOADED = "MCP tools"              # /context category of the MCP tools loaded at start
CTX_DEFERRED = "MCP tools (deferred)"  # ... and of those loaded when used
SPLIT_LIMIT = 4000000                 # tools x target tokens the split search may take


def fmt_k(n):
    """'812', '7.6k', '400k', '1.2M'; 'unk' for anything but a count."""
    if not sources._is_int(n):
        return UNKNOWN_SHORT
    if n < 1000:
        return str(n)
    big = n >= 999950
    v = "%.1f" % (n / (1000000.0 if big else 1000.0))
    return v.removesuffix(".0") + ("M" if big else "k")


def loaded_tools(data):
    """{MCP tool: loaded at start} of a parsed /context: the one subset of
    tools adding up to the loaded total, else UNKNOWN."""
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


def context_start(dir, refresh=False, allow_untrusted=False, model=None):
    """ContextStart of a new session in dir (with model: claude --model), or UNKNOWN,
    or NOT_TRUSTED. Servers are named as the init record names them, most tokens first."""
    d = _norm(dir)
    data = sources.context_start(d, refresh, allow_untrusted, model)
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
            parts = name.split(":")
            m = servers[pre] = McpTokens(
                name=name, prefix=pre,
                plugin=parts[1] if len(parts) == 3 and parts[0] == "plugin" else None,
                status=info["status"] if info and info["status"] != UNKNOWN.json else UNKNOWN)
        short = t["name"].removeprefix("mcp__%s__" % pre)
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
    """A plugin's share of the context at start ({"skills", "agents",
    "mcp_start", "mcp_all", "start"}), or None."""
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
    """Tokens /context gives a skill's listing entry, or None. Account-synced
    skills are matched by their bare name too."""
    index = {s["name"]: s["tokens"] for s in c.skills}
    return next((index[n] for n in skill_names(skill) if n in index), None)


def skill_names(skill):
    """The names a skill goes by in /context and transcripts: its name, and
    for an account-synced skill also its bare name and "short:short"."""
    names = [skill.name]
    if skill.source == LAYER_ACCOUNT and skill.short:
        names += [skill.short, "%s:%s" % (skill.short, skill.short)]
    return list(dict.fromkeys(names))


def mcp_row_prefix(row):
    """The tool-name prefix of a mcp_table row (a plugin's server:
    plugin_<plugin>_<server>), or None."""
    if not isinstance(row[0], str):
        return None
    ps = _plugin_server(row)
    return sources.mcp_tool_prefix("plugin_%s_%s" % ps if ps else row[0])


def context_server(c, row):
    """The McpTokens of a mcp_table row, or None."""
    pre = mcp_row_prefix(row)
    return next((m for m in c.servers if m.prefix == pre), None) if pre else None


def mcp_with_context(rows, c):
    """mcp_table rows plus the servers /context names that no row is:
    (name, origin, auth, "unk")."""
    if not isinstance(c, ContextStart) or not isinstance(rows, list):
        return rows
    have = {id(m) for m in (context_server(c, r) for r in rows) if m is not None}
    names = {r[0] for r in rows} | {mcp_switch_name(r) for r in rows}
    cache = sources.mcp_auth_cache()
    out = list(rows)
    for name in [m.name for m in c.servers if id(m) not in have] + [n for n, _ in c.not_listed]:
        if name not in names:
            names.add(name)
            out.append(_extra_row(cache, name, MCP_CONTEXT_ONLY))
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


TOKEN_KINDS = ("system", "CLAUDE.md", "MCP", "skill", "agent", "MCP tool")
# Characters per token, measured 2026-12-09 against /context's own counts.
CHARS_PER_TOKEN = 3.0
SYSTEM_ROWS = (("System prompt", None), ("System tools", "System tools (deferred)"),
               ("MCP server instructions", None))
NOT_LISTED = "Listed in this session; this folder's /context does not list it now, so "


def estimate_tokens(chars):
    """Tokens of chars characters (CHARS_PER_TOKEN), or None."""
    if not sources._is_int(chars):
        return None
    return max(1, round(chars / CHARS_PER_TOKEN)) if chars else 0


def token_total(row):
    """at start + when used of a TokenRow, or None when it has neither."""
    vals = [v for v in (row.at_start, row.when_used) if isinstance(v, int)]
    return sum(vals) if vals else None


def sort_token_rows(rows):
    """Most tokens first, rows without a number last; children the same way."""
    rows.sort(key=lambda r: (token_total(r) is None, -(token_total(r) or 0),
                             TOKEN_KINDS.index(r.kind) if r.kind in TOKEN_KINDS else 99,
                             r.item.lower()))
    for r in rows:
        if r.children:
            sort_token_rows(r.children)
    return rows


def session_token_parts(transcript):
    """What a transcript recorded about its context (names and lengths
    only), for token_usage."""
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
    """Is /context's skill name the listing's? /context names a synced skill
    "docs" or "x:x" where the listing has "anthropic-skills:docs"."""
    if ctx_name == listed:
        return True
    parts = ctx_name.split(":")
    bare = parts[0] if len(parts) == 1 else parts[1] if len(parts) == 2 \
        and parts[0] == parts[1] else None
    return bare is not None and listed == "%s:%s" % (SYNCED_SKILL_PREFIX, bare)


def _mark(row, loaded, recorded=True):
    """Session mode: set loaded and the state words of a row."""
    if not recorded:
        row.state = "not recorded"
        row.detail += (" The transcript has no record of this kind of item, so whether "
                       "the session loaded it is not known.")
        return
    row.loaded = loaded
    row.state = "loaded" if loaded else "not loaded"
    if not loaded:
        row.detail += (" This session did not load it (its numbers are what a new session "
                       "in this folder would get).")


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


def _tool_state(t, tok, on, recorded, mcp, always, split_why):
    """Set the numbers and state of an MCP tool row that /context lists."""
    full = t.key[len("MCP tool:"):]
    if recorded and full in mcp["start"]:
        t.at_start, t.state, t.loaded = tok, "loaded", True
        t.detail = "This session had its full definition from the start."
    elif recorded and full in mcp["deferred"]:
        t.when_used, t.state, t.loaded = tok, "when used", True
        t.detail = "Deferred in this session: only its name was in context until it was used."
    elif recorded:
        t.loaded, t.state = False, "not loaded"
        t.at_start, t.when_used = (tok, None) if on is True else (None, tok)
        t.detail = "This session did not have it (a new session in this folder would)."
    elif on is True:
        t.at_start, t.state = tok, "at start"
        t.detail = "Its definition is in context from the start."
    elif on is False:
        t.when_used, t.state = tok, "when used"
        t.detail = "Deferred: only its name is in context until it is used."
    elif always:
        t.at_start, t.state = tok, "inferred at start"
        t.detail = ("Its server is set to alwaysLoad, so its tools are inferred to "
                    "load at the start (/context does not say per tool).")
    else:
        t.when_used, t.state, t.detail = tok, "split unknown", split_why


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
    sent = instructions if isinstance(instructions, set) else set()
    servers = {}    # prefix -> TokenRow
    names = {m.prefix: m.name for m in c.servers} if c else {}
    for pre, name in mcp["servers"].items() if recorded else ():
        names.setdefault(pre, name)
    for name in sent:
        names.setdefault(sources.mcp_tool_prefix(name), name)

    def server(pre):
        if pre not in servers:
            name = names.get(pre, pre)
            servers[pre] = TokenRow(key="MCP:" + name, item=name, kind="MCP")
        return servers[pre]

    def tool(full, short):
        return TokenRow(key="MCP tool:" + full, item=short, kind="MCP tool")

    seen = set()
    for m in c.servers if c else []:
        srv = server(m.prefix)
        for short, tok, on in m.tools:
            t = tool("mcp__%s__%s" % (m.prefix, short), short)
            seen.add(t.key[len("MCP tool:"):])
            _tool_state(t, tok, on, recorded, mcp, m.name in always, split_why)
            if session and not recorded:
                t.state = "not recorded"
                t.detail = ("The transcript has no tool records, so whether the session "
                            "loaded it is not known. " + t.detail)
            srv.children.append(t)
    if recorded:
        extra = [(f, True) for f in mcp["start"] if f not in seen]
        extra += [(f, False) for f in sorted(mcp["deferred"] - seen - set(mcp["start"]))]
        for full, start in extra:
            parts = full.split("__")
            if len(parts) < 3:
                continue
            t = tool(full, "__".join(parts[2:]))
            t.loaded = True
            if start:
                chars = mcp["start"][full]
                t.at_start, t.estimate = estimate_tokens(chars), chars is not None
                t.state = "loaded"
                t.detail = ("This session had its full definition from the start; this "
                            "folder's /context does not list it, so its tokens are estimated "
                            "from the length of its definition." if chars is not None else
                            "This session had it from the start; its size was not recorded.")
            else:
                t.state = "when used"
                t.detail = ("Deferred in this session: only its name was in context until "
                            "used. This folder's /context does not list it: size not measured.")
            server(parts[1]).children.append(t)
    for name, status in c.not_listed if c else []:
        names.setdefault(sources.mcp_tool_prefix(name), name)
        srv = server(sources.mcp_tool_prefix(name))
        if not srv.children:
            srv.state = status if status in ("pending", "failed") else "no tools"
            srv.detail = ("Claude Code listed it with no tools in /context (%s): it was "
                          "still connecting or failed, so its size is not measured." % status)
    for name in sent:
        server(sources.mcp_tool_prefix(name))

    for srv in servers.values():
        kids = srv.children
        for attr in ("at_start", "when_used"):
            vals = [getattr(k, attr) for k in kids if isinstance(getattr(k, attr), int)]
            setattr(srv, attr, sum(vals) if vals else None)
        srv.estimate = any(k.estimate for k in kids)
        tools = _plural(len(kids), "tool")
        if session:
            said = srv.item in sent
            if any(k.state == "loaded" for k in kids) or said:
                srv.loaded, srv.state = True, "loaded"
            elif any(k.loaded for k in kids):
                srv.loaded, srv.state = True, "when used"
            elif not recorded and not srv.state:
                srv.state = "not recorded"
            elif kids:
                srv.loaded, srv.state = False, "not loaded"
            srv.detail = srv.detail or "%s%s" % (tools, (
                "; it sent instructions in this session." if said else "."))
        elif kids:
            states = {k.state for k in kids}
            if len(states) == 1:
                srv.state = states.pop()
            else:
                srv.state = ("partly at start" if states <= {"at start", "when used"}
                             else "split unknown")
            if srv.state == "split unknown":
                srv.detail = "%s. %s" % (tools, split_why)
            elif srv.state == "inferred at start":
                srv.detail = ("%s; alwaysLoad is set, so all are inferred to load at the "
                              "start." % tools)
            else:
                srv.detail = "%s, %d at the start." % (
                    tools, sum(1 for k in kids if isinstance(k.at_start, int)))
    return list(servers.values())


def _context_rows(items, kind, detail, smode, have, match=None):
    """At-start rows of /context items (skills, agents), marked in session
    mode against have (None: not recorded)."""
    rows = []
    for x in items:
        r = TokenRow(key="%s:%s" % (kind, x["name"]), item=x["name"], kind=kind,
                     at_start=x["tokens"], state="at start", detail=detail)
        if smode:
            _mark(r, have is not None and (match or (lambda n, h: n in h))(x["name"], have),
                  have is not None)
        rows.append(r)
    return rows


def _skill_loaded(name, loaded):
    return name in loaded or any(_same_skill(name, n) for n in loaded)


def token_usage(dir, ctx, session=None, parts=None):
    """TokenUsage of dir, or of session (with its session_token_parts) in it;
    ctx: the folder's context_start. Rows say why a number is missing."""
    d = _norm(dir)
    c = ctx if isinstance(ctx, ContextStart) else None
    smode = session is not None
    p = parts if isinstance(parts, dict) else None
    out = TokenUsage(mode="session" if smode else "project", dir=d,
                     context=ctx if c or ctx is NOT_TRUSTED else UNKNOWN,
                     session_id=session, recorded=p is not None)
    rows = _system_rows(c, smode) if c else []
    cskills, cagents = (c.skills, c.agents) if c else ([], [])

    loaded = p["skills"] if p else UNKNOWN
    have = set(loaded) if isinstance(loaded, list) else None
    rows += _context_rows(cskills, "skill", "Its name and description are listed from the "
                          "start; its full text loads when it runs (not measured).",
                          smode, have, _skill_loaded)
    matched = {n for s in cskills for n in have or () if smode and _same_skill(s["name"], n)}
    chars = p.get("skill_chars") or {} if p else {}
    for n in sorted((have or set()) - matched):
        est = estimate_tokens(chars.get(n))
        rows.append(TokenRow(key="skill:" + n, item=n, kind="skill", state="loaded",
                             at_start=est, estimate=est is not None, loaded=True,
                             detail=NOT_LISTED + (
                                 "its tokens are estimated from its listing line (%d "
                                 "characters)." % chars[n] if est is not None
                                 else "its size is not measured.")))

    ag = p["agents"] if p else UNKNOWN
    types, builtin = ag if ag is not UNKNOWN else (None, set())
    rows += _context_rows(cagents, "agent", "Its description is listed from the start; it "
                          "runs in a subagent's own context.", smode, types)
    for n in sorted((types or set()) - builtin - {a["name"] for a in cagents}):
        rows.append(TokenRow(key="agent:" + n, item=n, kind="agent", state="loaded",
                             loaded=True, detail=NOT_LISTED + "its size is not measured."))

    md = p["claude_md"] if p else UNKNOWN
    srows = md if isinstance(md, list) else []
    files = c.memory_files if c else []
    for f in files:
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
        if any(_same_path(path, f["name"]) for f in files):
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
        notes.append("Claude Code's /context inside the running session differs: it counts "
                     "the tools looked up since the start as loaded (System tools, MCP "
                     "tools), lists skills by the settings now (skillOverrides apply at "
                     "once; plugins and MCP servers change only after a restart), and in a "
                     "remote-control session adds its server, prompt and claude-artifacts. "
                     "cck shows a new session's numbers here, marked from the transcript.")
    if any(r.estimate or any(k.estimate for k in r.children) for r in u.rows):
        notes.append("~: estimated from characters (about %.1f per token), for items the "
                     "session had that /context does not list." % CHARS_PER_TOKEN)
    notes.append("when used: deferred tools (only their names at the start). A skill's "
                 "full text when it runs is not measured.")
    return notes


REMOTE_PROMPT = "Remote-control prompt"


def _remote_tool(t, **kw):
    return TokenRow(key="MCP tool:mcp__%s__%s" % (remote.REMOTE_SERVER, t), item=t,
                    kind="MCP tool", **kw)


def _without(t):
    """" Without it, a session ..." of a claude-code-remote tool, or ""."""
    return " Without it, a session %s." % remote.LOSES[t][1] if t in remote.LOSES else ""


def deny_forms(deny):
    """What p saves by denying these tools ({tool: tokens}), longest form first."""
    n, save = len(deny), fmt_k(sum(deny.values()))
    tools = "tool" if n == 1 else "tools"
    return ["denying %d %s not pre-approved could save %s (p)" % (n, tools, save),
            "p denies %d %s: saves %s" % (n, tools, save), "p saves %s" % save]


def kept_text(entry, allowed=None):
    """The tools not pre-approved that cck does not suggest to deny, why, and their
    tokens; "" when there are none."""
    kept = remote.kept(entry, allowed)
    if not kept:
        return ""
    first = next(t for t in remote.LOSES if t in kept)
    return "Better kept, so not denied: %s (%s tokens). Without %s, a session %s." % (
        ", ".join(sorted(kept)), fmt_k(sum(kept.values())), first, remote.LOSES[first][1])


def nothing_to_deny_text(entry, allowed=None):
    """Why p has nothing to deny."""
    return "Nothing to deny. " + (kept_text(entry, allowed) or
                                  "Every claude-code-remote tool is pre-approved.")


def _and(names):
    """"a, b and c"."""
    return " and ".join(x for x in (", ".join(names[:-1]), names[-1]) if x)


def remote_off_lines(pid, cwd):
    """[(text, command to undo it | None)]: the settings that take claude-code-remote or
    one of remote.KEEP from remote-control session pid in cwd, one for each file; [] for
    another session, and nothing of a file that cannot be read. Managed settings and a
    file given with remote-control --settings are not looked at (remote.denying). For its
    e page and cck sessions."""
    if not cwd or not remote.is_remote(pid):
        return []
    out = []
    denies = remote.denying([t for t in remote.LOSES if t in remote.KEEP], cwd)
    off = sources.disabled_mcp_servers(cwd)
    if off is not UNKNOWN and remote.REMOTE_SERVER in off:
        d = sources.project_key(cwd)   # the folder ~/.claude.json has it under
        out.append(("%s is turned off in %s (disabledMcpServers in ~/.claude.json): a "
                    "remote-control session started like this %s. %sTo turn it on, run this, "
                    "then restart the session:" % (
                        remote.REMOTE_SERVER, sources.tilde(d),
                        remote.loss_forms(remote.LOSES)[0],
                        "Turning it on is not enough: remove the deny rules named below "
                        "too. " if denies else ""),
                    "cck mcp on %s --dir %s" % (remote.REMOTE_SERVER, shlex.quote(d))))
    for path, rules, tools in denies:
        out.append(("%s denied by %s in permissions.deny of %s: a remote-control session "
                    "started like this %s. Remove %s from the file by hand, then restart the "
                    "session." % (
                        _and(tools) + (" is" if len(tools) == 1 else " are"), _and(rules),
                        sources.tilde(path), "; it ".join(remote.LOSES[t][1] for t in tools),
                        "that rule" if len(rules) == 1 else "those rules"), None))
    return out


def remote_token_usage(dir, ctx, sess, entry, prev=None, base=None):
    """TokenUsage of a running remote-control session: the folder's rows
    (or a copy of base, the session's own) plus what remote-control adds."""
    if base is not None:
        u = dataclasses.replace(base)
    else:
        u = token_usage(dir, ctx)
        u.mode = "remote"
    u.remote = {"session": sess, "entry": entry, "previous": prev}
    ours = (remote.REMOTE_SERVER, REMOTE_PROMPT, remote.ARTIFACTS_SERVER)
    rows = [r for r in u.rows if r.item not in ours]
    allowed = set(sess.get("allowed") or [])
    srv = TokenRow(key="MCP:" + remote.REMOTE_SERVER, item=remote.REMOTE_SERVER, kind="MCP")
    prompt = TokenRow(key="system:" + REMOTE_PROMPT, item=REMOTE_PROMPT, kind="system")
    about = ("The system prompt remote-control appends to every session it starts "
             "(--append-system-prompt-file, %s). It is written for cloud containers, not "
             "for a session on your own machine; cck cannot remove it (see 'report to "
             "Claude Code')." % ("{:,} bytes".format(sess["append_bytes"]) if isinstance(
                 sess.get("append_bytes"), int) else "size unknown"))
    if entry is None or "why" in entry:
        srv.state = prompt.state = "measuring" if entry is None else "not measured"
        srv.detail = ("Measuring: Claude Code's /context runs %d times with only this "
                      "session's MCP config, with and without its prompt." % (2 * remote.RUNS)
                      if entry is None else entry["why"][0].upper() + entry["why"][1:] + ".")
        prompt.detail = srv.detail + " " + about
    else:
        tools = entry.get("tools") or {}
        est = bool(entry.get("estimated"))
        for t, n in tools.items():
            ok = t in allowed
            srv.children.append(_remote_tool(
                t, at_start=n, estimate=est, state="pre-approved" if ok else "not pre-approved",
                detail=("remote-control pre-approves it (--allowedTools); it loads at the "
                        "start like every tool of this server." if ok else
                        "remote-control does not pre-approve it, but it still loads at the "
                        "start (alwaysLoad). " + (
                            "Better kept: p does not deny it." if t in remote.KEEP else
                            "A deny rule removes it: p makes a profile.") + _without(t))))
        old = (prev or {}).get("tools") or {}
        for t in sorted(set(old) - set(tools)):
            if remote.denied(t, entry.get("deny") or []):
                srv.children.append(_remote_tool(
                    t, state="denied", detail="Denied in this folder's settings: gone from "
                    "the session. It took %s tokens at the start before the deny." % fmt_k(old[t])
                    + _without(t)))
        srv.at_start = sum(tools.values()) if tools else None
        srv.estimate = est
        un = remote.unapproved(entry, allowed)
        missing = sorted(allowed - set(tools) - set(old))
        if not tools:
            srv.state = "not measured"
            srv.detail = ("Not measured: %s, and this session's transcript has no record of "
                          "its tools to estimate from." % remote.LEFT_OUT
                          if entry.get("status") == "left out" else
                          "Not measured: /context listed no tools of it (%s)." % (
                              entry.get("status") or "no tools"))
        else:
            srv.state = "at start"
            srv.detail = ("remote-control loads all %d tools at the start (alwaysLoad, "
                          "with no option to turn that off). " % len(tools))
            deny = remote.deniable(entry, allowed)
            srv.detail += ("%d %s not pre-approved. " % (len(un), "is" if len(un) == 1
                                                         else "are")
                           if un else "All of them are pre-approved.")
            srv.detail += " ".join(x for x in (
                "Denying %s would save %s tokens (p makes a profile)." % (
                    "them" if len(deny) == len(un) else "%d of them" % len(deny),
                    fmt_k(sum(deny.values()))) if deny else "",
                kept_text(entry, allowed)) if x)
            if missing:
                srv.detail += (" Pre-approved but not offered by the server: %s."
                               % ", ".join(missing))
            if est:
                srv.detail += (" ~: estimated from the length of each tool's definition in "
                               "this session's transcript (%s, so /context cannot list "
                               "them)." % remote.LEFT_OUT)
        n = entry.get("append_tokens")
        prompt.state = "at start" if isinstance(n, int) else "not measured"
        if not isinstance(n, int):
            prompt.detail = "Not measured: some /context runs failed. " + about
        elif n <= 0:
            prompt.at_start = 0
            prompt.detail = ("Too small to measure: the totals with it were not larger than "
                             "without it (median of %d runs each; the totals vary a little "
                             "from run to run). " % remote.RUNS) + about
        else:
            prompt.at_start = n
            prompt.detail = ("%s tokens: the difference of the totals with and without "
                             "it (median of %d runs each). " % (
                                 "{:,}".format(n), remote.RUNS)) + about
    art = TokenRow(key="MCP:" + remote.ARTIFACTS_SERVER, item=remote.ARTIFACTS_SERVER,
                   kind="MCP", state="not measurable", detail=remote.ARTIFACTS_WHY)
    # A session's own rows (from its transcript) stand in for what /context did not measure.
    own = {r.item: r for r in u.rows if r.item in ours and r.kind == "MCP"} \
        if u.mode == "session" else {}
    if srv.at_start is None and _has_tokens(own.get(remote.REMOTE_SERVER)):
        srv = _session_copy(own[remote.REMOTE_SERVER], srv.detail)
    if _has_tokens(own.get(remote.ARTIFACTS_SERVER)):
        art = _session_copy(own[remote.ARTIFACTS_SERVER], remote.ARTIFACTS_WHY.replace(
            "so its size cannot be measured", "so cck cannot measure it for a new session"))
    for r in [srv, prompt, art] + srv.children + art.children:
        r.by_remote = True
    u.rows = sort_token_rows(rows + [srv, prompt, art])
    u.notes = _remote_notes(u, sess, entry, prev) + u.notes
    return u


def _has_tokens(r):
    return r is not None and (isinstance(r.at_start, int) or any(
        isinstance(k.at_start, int) for k in r.children))


def _session_copy(r, why):
    """A copy of a session's own MCP row (numbers from its transcript), why added."""
    return dataclasses.replace(
        r, children=[dataclasses.replace(k) for k in r.children],
        detail=(r.detail + " " if r.detail else "") + "Tokens: what this session's transcript "
        "recorded of its tools. " + why)


def _remote_notes(u, sess, entry, prev):
    notes = ["Remote-control session in %s: %s plus what remote-control adds: its own "
             "MCP server claude-code-remote, its appended prompt, and claude-artifacts."
             % (u.dir, "the session's own numbers" if u.mode == "session"
                else "the folder's numbers (a new session there)")]
    if isinstance(entry, dict) and "why" not in entry:
        spread = [v for v in (entry.get("spread") or {}).values() if isinstance(v, int)]
        notes.append("Measured %s: /context with only this session's --mcp-config (hooks "
                     "off), %d runs with its prompt and %d without; the prompt is the "
                     "difference of the totals.%s" % (
                         entry.get("measured_at", "?"), remote.RUNS, remote.RUNS,
                         " Totals varied between runs by up to %s tokens." % fmt_k(max(spread))
                         if any(spread) else " The runs agreed."))
        if entry.get("failed_runs"):
            notes.append("%d of %d runs failed; the others were used." % (
                entry["failed_runs"], 2 * remote.RUNS))
        before, now = remote.remote_total(prev), remote.remote_total(entry)
        if before is not None and now is not None:
            notes.append("Before / after: claude-code-remote and its prompt took %s tokens "
                         "(%s), now %s." % (fmt_k(before), prev.get("measured_at", "?"),
                                            fmt_k(now)))
    by = remote.bridge_words(sess)
    if by:
        notes.append("It was %s (claude remote-control starts one session for each "
                     "conversation opened from claude.ai)." % by)
    servers = (sess.get("mcp") or {}).get("servers") or []
    heads = sorted({h for s in servers for h in s.get("headers") or []})
    if servers:
        notes.append("Its mcp.json (read only; never changed by cck) names %s; headers %s "
                     "(values not shown)." % (", ".join(s["name"] for s in servers),
                                              ", ".join(heads) or "none"))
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
    c = ctx if isinstance(ctx, ContextStart) else None
    return to_jsonable({
        "mode": u.mode, "dir": u.dir, "session": u.session_id, "transcript": u.transcript,
        "measured": "yes" if c else (NOT_TRUSTED.json if ctx is NOT_TRUSTED else UNKNOWN.json),
        "total": c.total if c else None, "max": c.max if c else None,
        "rows": [row(r) for r in u.rows], "notes": u.notes,
        **({"remote": u.remote} if u.remote is not None else {})})


def prefetch_tokens(states):
    """Run "plugin details" for every installed plugin of states concurrently."""
    sources.prefetch_plugin_details([_details_args(st.plugin) for st in states
                                     if st.plugin.installed is True])


def cached_tokens(st):
    """(known, tokens) of a PluginState from plugin details already fetched
    or cached; never runs claude. known is False while not yet fetched."""
    if st.plugin.installed is not True:
        return True, UNKNOWN
    found, det = sources._details_cached(*_details_args(st.plugin))
    if not found:
        return False, UNKNOWN
    return True, UNKNOWN if det is UNKNOWN else det.always_on_tokens


KIND_PLUGIN = "plugin"     # skillOverrides ignored
KIND_PLAIN = "plain"       # merged settings, exact name, local > project > user


def _override_kind(skill):
    """Return (kind, untested_text or None) for a Skill."""
    pid = skill.plugin_id or ""
    if pid.endswith(BUILTIN_SUFFIX):
        return KIND_PLAIN, "built-in plugin skills"
    if pid:
        return KIND_PLUGIN, ("skills of account-synced plugins"
                             if pid.endswith("@" + SYNCED_SCOPE) else None)
    return KIND_PLAIN, {LAYER_ACCOUNT: "account-synced skills",
                        LAYER_PROJECT_SKILLS: "project skills", LAYER_USER_COMMANDS: "commands",
                        LAYER_PROJECT_COMMANDS: "commands"}.get(skill.source)


def _layer_override(layer, keys):
    """Value of the first of keys set in one layer (as _layer_value)."""
    for key in keys:
        value = _layer_value(layer, key, "skill_overrides")
        if value is not None:
            return value
    return None


def _override_keys(skill):
    """skillOverrides keys of a Skill: the bare name, or for plugin skills
    (ignored, but reported) the full name, then the bare one."""
    if _override_kind(skill)[0] == KIND_PLUGIN:
        return [k for k in dict.fromkeys((skill.name, skill.short)) if k]
    return [skill.short or skill.name]


def _override_chain(skill, layers, home):
    keys = _override_keys(skill)
    return _chain(layers, home, lambda layer: _layer_override(layer, keys))


def skill_switch_key(skill):
    """The skillOverrides key o writes for a Skill, or None when o cannot
    switch it (plugin and built-in plugin skills)."""
    if _override_kind(skill)[0] != KIND_PLAIN or skill.plugin_id is not None:
        return None
    return _override_keys(skill)[0]


def skill_switch_blocker(skill):
    """Why o cannot switch skill with skillOverrides in settings.local.json,
    as words that follow the skill's name, or None when it can."""
    if not isinstance(skill, Skill):
        return "is not a skill cck can identify here, so o does not switch it"
    if skill.plugin_id:
        return ("comes from a plugin, and Claude Code ignores skillOverrides for plugin "
                "skills: turn off its plugin instead")
    if skill_switch_key(skill) is None:
        return "cannot be switched with skillOverrides"
    if skill.shadowed_by is not None:
        return "is not loaded: another skill of the same name takes precedence"
    if skill.off_by is not None:
        return ("is off by disableBundledSkills (or that setting cannot be read); "
                "skillOverrides cannot turn it on")
    if skill.override is UNKNOWN:
        return ("has a skillOverrides value that could not be read here, so cck does not "
                "change it")
    return None


def skill_switch_plan(skill, d, on, layers=None):
    """What turning skill on or off in folder d writes to its
    settings.local.json ({"key", "value", "how", "layer"}), or None."""
    key = skill_switch_key(skill)
    if key is None:
        return None
    if not on:
        return {"key": key, "value": "off", "how": "set", "layer": None}
    d = _norm(d)
    if layers is None:
        layers = sources.read_settings_layers(d)
    chain = _override_chain(skill, layers, _is_home(d))
    if chain[0][1] is UNKNOWN:
        return None
    layer, value = next(((n, v) for n, v in chain[1:] if v is not None), (None, None))
    if value is UNKNOWN or value in SKILL_OVERRIDE_HIDDEN:
        return {"key": key, "value": "on", "how": "override", "layer": layer}
    return {"key": key, "value": None, "how": "delete", "layer": None}


def _effective_override(skill, layers, home):
    """(value, layer, ignored): ignored is a value set without effect (plugin skills)."""
    chain = _override_chain(skill, layers, home)
    if _override_kind(skill)[0] == KIND_PLUGIN:
        return None, None, next((v for _, v in chain if isinstance(v, str)), None)
    return _first_set(chain) + (None,)


def _override_note(skill, layer, plugin_off=False):
    """Caveat for an override decision, or "". plugin_off: the owning plugin
    is already off, so the note does not suggest turning it off."""
    kind, untested = _override_kind(skill)
    if kind == KIND_PLUGIN:
        return (PLUGIN_OVERRIDE_NOTE + ("" if plugin_off else TURN_OFF_HINT)
                + (" " + UNTESTED_NOTE % untested if untested else ""))
    if untested:
        return UNTESTED_NOTE % untested
    return USER_LAYER_NOTE if layer == LAYER_USER else ""


def _override_reasons(skill, layers, home):
    keys = _override_keys(skill)
    plugin = _override_kind(skill)[0] == KIND_PLUGIN
    return _reasons(
        layers, home, "skillOverrides[%s]" % " or ".join(keys),
        lambda layer: _layer_override(layer, keys), "skillOverrides",
        lambda v: ("set to %r but ignored: skillOverrides has no effect on plugin skills" % v
                   if plugin else "skillOverrides sets %r" % v),
        _effective_override(skill, layers, home)[1])


# Markers in ExpectedSkills.unknown_plugins for sources that are not plugins.
PLUGIN_LIST_UNKNOWN = "(claude plugin list failed)"
USER_SKILLS_UNKNOWN = "(user skills directory unreadable)"
PROJECT_SKILLS_UNKNOWN = "(project skills directory unreadable)"
USER_COMMANDS_UNKNOWN = "(user commands directory unreadable)"
PROJECT_COMMANDS_UNKNOWN = "(project commands directory unreadable)"
BARE_UNKNOWN = (USER_SKILLS_UNKNOWN, PROJECT_SKILLS_UNKNOWN, USER_COMMANDS_UNKNOWN,
                PROJECT_COMMANDS_UNKNOWN)


def _with_usage(skills):
    if skills is not UNKNOWN:
        table = sources.usage().get("skills", UNKNOWN)
        for s in skills:
            s.usage = _skill_usage(table, s.name)
    return skills


def _user_skills():
    return _with_usage(sources.user_skills())


def _synced_skills():
    return _with_usage(sources.synced_skills())


def _dir_groups(d):
    """[(marker, skills)] of project skills, user commands and project
    commands for d (None: no project groups); a list may be UNKNOWN."""
    return [
        (PROJECT_SKILLS_UNKNOWN, _with_usage(sources.project_skills(d)) if d is not None else []),
        (USER_COMMANDS_UNKNOWN, _with_usage(sources.user_commands())),
        (PROJECT_COMMANDS_UNKNOWN,
         _with_usage(sources.project_commands(d)) if d is not None else []),
    ]


def _bundled_off_value(layer):
    """disableBundledSkills in one layer: True / False, None if not set,
    UNKNOWN if the file is unreadable or the value not a boolean."""
    data = getattr(layer, "data", None)
    if data is UNKNOWN:
        return UNKNOWN
    if layer is None or not isinstance(data, dict) or "disableBundledSkills" not in data:
        return None
    v = data["disableBundledSkills"]
    return v if isinstance(v, bool) else UNKNOWN


BUNDLED_OFF_UNKNOWN = ("disableBundledSkills is unknown (a settings file could not be "
                       "read or its value is not true or false)")


def _bundled_off(layers, home):
    """(True | False | None | UNKNOWN, layer) for disableBundledSkills.
    UNKNOWN: callers must treat bundled skills as unknown, not as on."""
    return _first_set(_chain(layers, home, _bundled_off_value))


def _bundled_off_reasons(layers, home):
    value, decider = _bundled_off(layers, home)
    return _reasons(layers, home, "disableBundledSkills", _bundled_off_value,
                    "disableBundledSkills",
                    lambda v: "disableBundledSkills is %s" % ("true" if v else "false"),
                    decider if value is True else None,
                    "file could not be read or value malformed")


def _expected(cwd):
    states, layers, home, list_ok = _states(cwd, with_tokens=False)
    exp = ExpectedSkills(cwd=_norm(cwd))
    unknown = exp.unknown_plugins
    if not list_ok:
        unknown.append(PLUGIN_LIST_UNKNOWN)
    candidates = []
    for st in states:
        if st.effective is True and st.skills is not UNKNOWN:
            for s in st.skills:
                s.source = st.src   # the layer that turned the plugin on
            candidates.extend(st.skills)
        elif st.effective is True or (st.effective is UNKNOWN
                                      and st.plugin.installed is not False):
            unknown.append(st.plugin.id)
    groups = [(USER_SKILLS_UNKNOWN, _user_skills())] + _dir_groups(exp.cwd) + [
        (SYNCED_SKILL_PREFIX, _synced_skills())]
    for marker, group in groups:
        if group is UNKNOWN:
            unknown.append(marker)
        else:
            candidates.extend(group)
    seen = set()
    for s in candidates:
        if s.name in seen:
            continue   # one bare name from two sources: the first wins
        seen.add(s.name)
        s.override, _, s.override_ignored = _effective_override(s, layers, home)
        (exp.excluded if s.override in SKILL_OVERRIDE_HIDDEN else exp.skills).append(s)
    return exp, states, layers, home


def expected_skills(cwd):
    return _expected(cwd)[0]


def synced_alias(s, loaded, expected):
    """The old "anthropic-skills:" name a session loaded synced skill s
    under when both copies hold the same files, else None."""
    if not s.plugin_id or _split_id(s.plugin_id)[1] != SYNCED_SCOPE or not s.path:
        return None
    old = "%s:%s" % (SYNCED_SKILL_PREFIX, s.short)
    o = expected.get(old)
    if old not in loaded or o is None or not o.path:
        return None
    same = sources.same_files(os.path.dirname(s.path), os.path.dirname(o.path))
    return old if same is True else None


def _diffs(loaded, exp, states, layers, home, bundled=None, skipped=None, deferred=None,
           listed_at=None):
    """Diffs between loaded and expected names; names that cannot be judged
    go to skipped (NotCompared) with the reason. listed_at: epoch seconds of
    the full skill_listing loaded comes from."""
    bundled = bundled or {}
    deferred = deferred or {}
    skipped = skipped if skipped is not None else []
    out = []

    def skip(name, why, status):
        skipped.append(NotCompared(name, "loaded; %s, so it is not compared." % why, status))

    def remove(name, src, why, status):
        out.append(SkillDiff(name, DIFF_REMOVE, src, VERDICT_REMOVE + why, status))

    def ignored(name, value, layer):
        """True (and skipped) when a listing made after layer's file last changed
        still loaded name: Claude Code did not apply value there, so a restart
        would not either."""
        if not _listed_after(layers.get(layer), listed_at):
            return False
        skipped.append(NotCompared(name, "loaded although skillOverrides is %r in %s: this "
                                   "session's skills were listed after that file last "
                                   "changed, so Claude Code does not apply it to this skill "
                                   "and a restart would not drop it." % (value, _layer_text(
                                       layer)), ST_OVERRIDE_IGNORED))
        return True

    def unexplained(name, why):
        out.append(SkillDiff(name, DIFF_UNEXPLAINED, UNKNOWN, VERDICT_UNEXPLAINED + "loaded, "
                             "but no installed plugin %s (a restart does not change that)."
                             % why, ST_NO_SOURCE))

    expected = {s.name: s for s in exp.skills}
    excluded = {s.name: s for s in exp.excluded}
    by_name = {st.plugin.name: st for st in states}
    unknown_names = {_split_id(pid)[0] for pid in exp.unknown_plugins}
    list_unknown = PLUGIN_LIST_UNKNOWN in exp.unknown_plugins
    bare_unknown = list_unknown or any(m in exp.unknown_plugins for m in BARE_UNKNOWN) or any(
        _is_builtin(st.plugin) and st.plugin.id in exp.unknown_plugins for st in states)
    builtin_off = {s.name: st for st in states
                   if _is_builtin(st.plugin) and st.effective is False
                   and st.skills is not UNKNOWN for s in st.skills}
    plugin_src = {st.plugin.id: st.src for st in states}
    for name, s in expected.items():
        if name in loaded or synced_alias(s, loaded, expected):
            continue
        if s.plugin_id in deferred:
            skipped.append(NotCompared(name, deferred[s.plugin_id], ST_DEFERRED))
            continue
        if s.plugin_id:
            src = plugin_src.get(s.plugin_id, UNKNOWN)
            why = "plugin %s is on (%s) but this skill is not loaded yet." % (
                s.plugin_id, _layer_text(src))
        else:
            src = s.source
            why = "available from %s but not loaded yet." % LAYER_TEXT.get(src, src)
        out.append(SkillDiff(name, DIFF_ADD, src, VERDICT_ADD + why, ST_NOT_YET))
    for name in loaded:
        if name in expected:
            continue
        if name in excluded:
            s = excluded[name]
            layer = _effective_override(s, layers, home)[1]
            if ignored(name, s.override, layer):
                continue
            out.append(SkillDiff(name, DIFF_REMOVE, layer, _hidden_reason(
                s.override, layer, None, _override_note(s, layer)), ST_OVERRIDE))
            continue
        prefix = name.split(":", 1)[0] if ":" in name else None
        st = by_name.get(prefix)
        if prefix is None and name in builtin_off:
            remove(name, LAYER_BUILTIN, "built-in plugin %s is off."
                   % builtin_off[name].plugin.id, ST_PLUGIN_OFF)
        elif prefix is None and name in bundled:
            value, layer = _plain_override(name, layers, home)
            off, olayer = _bundled_off(layers, home)
            if value is UNKNOWN:
                skip(name, "skillOverrides could not be read", ST_OVERRIDE_UNK)
            elif value in SKILL_OVERRIDE_HIDDEN and ignored(name, value, layer):
                pass
            elif value in SKILL_OVERRIDE_HIDDEN:
                out.append(SkillDiff(name, DIFF_REMOVE, layer, _hidden_reason(
                    value, layer, bundled_text(bundled[name]),
                    USER_LAYER_NOTE if layer == LAYER_USER else ""), ST_OVERRIDE))
            elif off is True:
                remove(name, olayer, "disableBundledSkills is true in %s (%s). %s" % (
                    _layer_text(olayer), bundled_text(bundled[name]), BUNDLED_OFF_NOTE),
                    ST_BUNDLED_OFF)
            elif off is UNKNOWN:
                # Not counted as matching: it may be off.
                skip(name, BUNDLED_OFF_UNKNOWN, ST_BUNDLED_UNK)
        elif prefix is None and (bare_unknown or name in unknown_names):
            skip(name, "it may come from a source whose skill list is unknown (%s)"
                 % (", ".join(exp.unknown_plugins) or "none"), ST_SOURCE_UNK)
        elif prefix is None:
            unexplained(name, "or skill folder provides it, and the program file of no "
                        "Claude Code version cck has examined contains it")
        elif prefix in unknown_names:
            skip(name, "the skill list or state of plugin %s is unknown"
                 % (st.plugin.id if st is not None else prefix), ST_PLUGIN_UNK)
        elif st is not None and st.effective is False:
            gone = st.plugin.installed is False
            remove(name, st.src, "plugin %s is off here (%s)." % (
                st.plugin.id, "not installed" if gone else _layer_text(st.src)),
                ST_UNINSTALLED if gone else ST_PLUGIN_OFF)
        elif st is not None and st.effective is UNKNOWN:
            skip(name, "the state of plugin %s is unknown" % st.plugin.id, ST_PLUGIN_UNK)
        elif st is not None:
            # On, but neither skills/ nor commands/*.md lists the name.
            skip(name, "plugin %s lists no skill or command with this name (it may "
                 "be an agent or a nested command, or the plugin changed since the "
                 "session started)" % st.plugin.id, ST_UNLISTED)
        elif prefix == SYNCED_SKILL_PREFIX:
            remove(name, LAYER_ACCOUNT, "no longer in synced skills.", ST_UNSYNCED)
        elif list_unknown:
            skip(name, "claude plugin list failed, so plugin %r cannot be checked" % prefix,
                 ST_LIST_UNK)
        else:
            unexplained(name, "%r provides it" % prefix)
    return out


# Status column codes (at most 8 columns): the essence of a row's reason.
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
ST_OVERRIDE_IGNORED = "ovr noop"    # n/c: skillOverrides hides it, but a later listing has it


def _listed_after(layer, listed_at):
    """True when the listing at listed_at (epoch s) is newer than every file of
    settings layer (so it was made with that layer as it is now)."""
    if layer is None or not isinstance(listed_at, (int, float)):
        return False
    paths = [p for p in (layer.path, getattr(layer, "root_path", None)) if p]
    try:
        return bool(paths) and all(os.stat(p).st_mtime < listed_at for p in paths
                                   if os.path.exists(p))
    except OSError:
        return False

# Diff reasons start with the verdict so that a cut-off line still says it.
# Skills change only on a restart; /reload-plugins re-lists agents (2.1.339).
VERDICT_ADD = "added by a restart: "
VERDICT_REMOVE = "dropped by a restart: "
VERDICT_AGENT_ADD = "added by /reload-plugins or a restart: "
VERDICT_AGENT_REMOVE = "dropped by /reload-plugins or a restart: "
VERDICT_UNEXPLAINED = "source not found: "


def _hidden_reason(value, layer, origin, note):
    text = "%sskillOverrides is %r in %s%s." % (
        VERDICT_REMOVE, value, _layer_text(layer), " (%s)" % origin if origin else "")
    return text + (" " + note if note else "")


def bundled_text(b):
    """'bundled with Claude Code 2.1.337' (or 'probably ...') for a Bundled;
    both versions when another executable than the session's was searched."""
    if getattr(b, "found_in", None) is not None:
        return elsewhere_text(b)
    ver = b.version if isinstance(b.version, str) else "(version unknown)"
    ran = getattr(b, "session_version", None)
    notes = []
    if isinstance(ran, str) and ran != b.version:
        text = "bundled with Claude Code"
        notes.append("checked against %s; session ran %s" % (
            ver if isinstance(b.version, str) else "the claude on PATH, version unknown", ran))
    else:
        text = "bundled with Claude Code %s" % ver
    if b.evidence != EVIDENCE_DESC:
        text = "probably " + text
        notes.append("only its name or a short description match was found")
    return text + (" (%s)" % "; ".join(notes) if notes else "")


def elsewhere_text(b):
    """Why a skill found only in another version's program file counts as built in."""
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
    """{"+": n, "-": n} of the agents among diffs; None when UNKNOWN."""
    if diffs is UNKNOWN:
        return None
    c = {DIFF_ADD: 0, DIFF_REMOVE: 0}
    for d in diffs:
        if getattr(d, "item", "skill") == "agent" and d.kind in c:
            c[d.kind] += 1
    return c


RELISTING_LONG = "restarted: what it loaded is compared after its next message"
RELISTING_SHORT = "restarted: compared after next message"


def _listed_before_start(session):
    """True when the running process started after the session's last full
    skill_listing and has written nothing since: a restart or resume records
    what it loaded (a new listing, or only what changed: 2.1.339) with its
    first message, so until then the transcript has the old process's."""
    ms = getattr(session, "started_at_ms", None)
    t = session.transcript
    if not sources._is_int(ms) or not t:
        return False
    listed = sources.last_full_listing_time(t)
    if not isinstance(listed, (int, float)) or ms / 1000.0 <= listed:
        return False
    last = sources.last_record_time(t)
    return not (isinstance(last, (int, float)) and last > ms / 1000.0)


def _prepare(session, cache=None):
    """SessionDetail with loaded skills, MCP and expected skills, plus the
    _expected context (or None)."""
    detail = SessionDetail(session=session)
    if not session.transcript:
        return detail, None
    detail.mcp = sources.mcp_status(session.transcript)
    detail.loaded = sources.loaded_skills(session.transcript)
    session.relisting = _listed_before_start(session)
    if session.relisting:   # that list is the old process's, not this one's
        detail.loaded = UNKNOWN
    if not session.cwd:
        return detail, None
    cache = {} if cache is None else cache
    key = _norm(session.cwd)
    if key not in cache:
        cache[key] = _expected(session.cwd)
    detail.expected = cache[key][0]
    return detail, cache[key]


def _exe_input(t, names):
    """(exe, version, session version if its exe is gone, {name:
    description}) to search for names, or None."""
    if not names:
        return None
    want = sources.transcript_version(t) if t else None
    exe, ver = sources.claude_executable(want)
    if not exe:
        return None
    descs = sources.listing_descriptions(t)
    descs = descs if isinstance(descs, dict) else {}
    return (exe, ver, want if isinstance(want, str) and want != ver else None,
            {n: descs.get(n, "") for n in names})


def _bundled_request(detail, ctx):
    """_exe_input of the bare loaded names that no known source explains."""
    if ctx is None or detail.loaded is UNKNOWN:
        return None
    exp, states = ctx[0], ctx[1]
    known = {s.name for s in exp.skills} | {s.name for s in exp.excluded}
    known |= {s.name for st in states if st.skills is not UNKNOWN for s in st.skills}
    return _exe_input(detail.session.transcript,
                      [n for n in detail.loaded if ":" not in n and n not in known])


def _search_bundled(inp):
    """{name: Bundled} of _exe_input's names found in its executable or
    another version's cached results; None if unsearchable."""
    if inp is None:
        return None
    exe, ver, ran, entries = inp
    found = sources.bundled_evidence(exe, entries)
    if not isinstance(found, dict):
        return None
    out = {n: Bundled(name=n, evidence=found[n], version=ver, exe=exe, session_version=ran)
           for n in entries if found.get(n)}
    rest = [n for n in entries if not found.get(n)]
    for n, (other, ev) in sources.bundled_elsewhere(rest, exe).items():
        out[n] = Bundled(name=n, evidence=ev, version=ver, exe=exe, session_version=ran,
                         found_in=other)
    return out


def _prescan(inputs):
    """Scan each executable once for every (name, description) pair of
    _exe_input results, so later lookups only read the cache."""
    union = {}
    for i in inputs:
        if i is not None:
            union.setdefault(i[0], set()).update(i[3].items())
    for exe, pairs in union.items():
        sources.bundled_evidence_pairs(exe, sorted(pairs))


def _install_time(p):
    """When a built-in or synced plugin was put on disk: the older mtime of
    <install dir>.meta.json and <install dir>/skills, or None."""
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


def _copy_time(p):
    """When plugin p's installed copy was written (_install_time, else the mtime of its
    .claude-plugin/plugin.json), or None."""
    t = _install_time(p)
    if t is None and p.install_path:
        try:
            t = os.stat(os.path.join(p.install_path, ".claude-plugin", "plugin.json")).st_mtime
        except (OSError, ValueError):
            pass
    return t


def _copy_version(path, synced):
    """The version of plugin copy path: a marketplace copy's folder is named by it (as
    installed_plugins.json has it), a synced copy's plugin.json says it."""
    if not synced:
        return os.path.basename(path)
    v = sources.plugin_json_version(path)
    return v if isinstance(v, str) else UNKNOWN


def _same_plugin(copy, inst, synced):
    """Is folder copy another copy of the plugin installed in folder inst: a version
    folder next to it, or for a synced plugin NAME, NAME~g2, ... next to it."""
    if os.path.dirname(copy) != os.path.dirname(inst):
        return False
    gen = re.compile(r"~g\d+$")
    return not synced or gen.sub("", os.path.basename(copy)) == \
        gen.sub("", os.path.basename(inst))


def _proc_start(session):
    """The session process's start as its plugin marks have it (its session file
    says it as they do; else /proc), or None."""
    ps = session.proc_start
    if isinstance(ps, str) and ps.isdigit():
        return ps
    live = remote._stat_field(session.pid, 22) if sources._is_int(session.pid) else None
    return str(live) if live is not None else None


def plugin_loads(session, states):
    """{plugin id: {"loaded": version or UNKNOWN, "installed": version, "stale": a
    restart loads another copy}} of the plugins on here. The loaded copy is the one
    with the process's newest mark (sources.plugin_marks); a /reload-plugins after
    that mark loaded the copy installed then (the installed one when it was already
    on disk, else an older one of unknown version). No mark: UNKNOWN, not stale."""
    marks = {os.path.realpath(k): t for k, t in
             sources.plugin_marks(session.pid, _proc_start(session)).items()}
    at = sources.iso_time(session.reloaded_at) if session.reloaded_at else None
    reload = at.timestamp() if at is not None else None
    out = {}
    for st in states:
        p = st.plugin
        if st.effective is not True or not p.install_path or p.shadowed_by:
            continue
        inst = os.path.realpath(p.install_path.rstrip(os.sep))
        installed = p.version if isinstance(p.version, str) else \
            _copy_version(inst, p.synced)
        mine = [(t, c) for c, t in marks.items() if _same_plugin(c, inst, p.synced)]
        if not mine:
            out[p.id] = {"loaded": UNKNOWN, "installed": installed, "stale": False}
            continue
        t, copy = max(mine)
        if copy == inst:
            loaded, stale = installed, False
        elif reload is not None and reload > t:
            born = _copy_time(p)
            stale = born is None or born > reload
            loaded = UNKNOWN if stale else installed
        else:
            loaded, stale = _copy_version(copy, p.synced), True
        out[p.id] = {"loaded": loaded, "installed": installed, "stale": stale}
    return out


def short_version(v):
    """A commit-hash version cut to 7 characters, 'unknown' for UNKNOWN."""
    if not isinstance(v, str):
        return "unknown"
    return v[:7] if re.fullmatch(r"[0-9a-f]{12,40}", v) else v


def loaded_version_text(load):
    """'1.23.0', '1.20.1 (1.23.0 installed)' or 'unknown (1.23.0 installed)' of a
    plugin_loads entry: the version the session runs, never the installed one in its
    place."""
    a, b = short_version(load["loaded"]), short_version(load["installed"])
    return a if a == b and not load["stale"] else "%s (%s installed)" % (a, b)


def plugin_update_text(name, load):
    """'lean-dev-flow 1.20.1 → 1.23.0' for a stale plugin_loads entry."""
    a, b = short_version(load["loaded"]), short_version(load["installed"])
    return "%s %s → %s%s" % (name, a, b, " (new copy)" if a == b else "")


PLUGIN_OLD_TEXT = ("Plugins: it runs an older copy than is installed (%s); a restart "
                   "loads the installed one.")
PLUGIN_UNKNOWN_TEXT = ("Plugin versions it loaded: unknown for %s (no mark of this process "
                       "in their plugin cache folders), so they are not counted for a "
                       "restart.")


def plugin_loads_lines(detail, unknown=True):
    """What the e page (and, without the unknown line, cck sessions) says of the plugin
    copies a session runs."""
    names = {pid: _split_id(pid)[0] for pid in detail.plugin_loads}
    out = []
    old = detail.session.plugin_restart
    if old:
        out.append(PLUGIN_OLD_TEXT % ", ".join(old))
    unk = sorted(names[pid] for pid, x in detail.plugin_loads.items()
                 if x["loaded"] is UNKNOWN and not x["stale"])
    if unk and unknown:
        out.append(PLUGIN_UNKNOWN_TEXT % ", ".join(unk))
    return out


def _plugin_restart(detail, states):
    """(["name 1.2 → 1.3"], [its plugin id]) of the plugins on an old copy."""
    names = {st.plugin.id: st.plugin.name for st in states}
    old = sorted((names[pid], pid, x) for pid, x in detail.plugin_loads.items() if x["stale"])
    return [plugin_update_text(n, x) for n, _, x in old], [pid for _, pid, _ in old]


def _deferred_plugins(detail, ctx):
    """{plugin id: reason} for built-in and synced plugins none of whose
    skills the session listed: its kind or version may not load them."""
    if ctx is None or detail.loaded is UNKNOWN or not detail.session.transcript:
        return {}
    exp, states = ctx[0], ctx[1]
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
        if not names or any(n in detail.loaded for n in names):
            continue
        t = _install_time(p)
        found[p.id] = ("built-in" if _is_builtin(p) else "account-synced", t,
                       t is None or when is None or t <= when)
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
        t = detail.session.transcript
        detail.diffs = _diffs(detail.loaded, exp, states, layers, home, detail.bundled,
                              detail.not_compared, _deferred_plugins(detail, ctx),
                              sources.last_full_listing_time(t) if t else None)
        if version_behind(detail.session.version):
            for x in detail.not_compared:
                if x.status == ST_DEFERRED:
                    x.status = ST_OLD_CC
    agents = _agent_rows(detail, ctx)
    for a in agents if detail.diffs is not UNKNOWN else ():
        if a["diff"] == DIFF_NOT_COMPARED:
            detail.not_compared.append(NotCompared(a["type"], a["reason"], a["status"],
                                                   item="agent"))
        elif a["diff"]:
            detail.diffs.append(SkillDiff(a["type"], a["diff"], a["src"], a["reason"],
                                          a["status"], item="agent"))
    s = detail.session
    s.pending, s.pending_agents = _count(detail.diffs), _count_agents(detail.diffs)
    exp = detail.expected
    if exp is not UNKNOWN and PLUGIN_LIST_UNKNOWN in exp.unknown_plugins:
        # Without the plugin list "none" would hide unknown differences.
        s.pending, s.pending_agents = UNKNOWN, None
    detail.reloaded_at = s.reloaded_at = _reloaded_at(s)
    s.mcp_restart = _mcp_restart(s)
    states = ctx[1] if ctx else []
    detail.plugin_loads = plugin_loads(s, states)
    s.plugin_restart, s.plugin_restart_ids = _plugin_restart(detail, states)
    inv = sources.invoked_skills(s.transcript) if s.transcript else UNKNOWN
    detail.invoked = sorted(inv) if inv is not UNKNOWN else UNKNOWN
    detail.leaves = session_tree(detail, ctx, agents)
    detail.plugins = session_plugins(detail.leaves, ctx[1] if ctx else [])
    return detail


AGENT_BUILTIN_TEXT = "Built-in agent of Claude Code (listed by the session itself)."


def _agent_sources(cwd, states):
    """(expected {type: (src, origin, plugin id)}, {plugin name: state},
    agents directories readable)."""
    expected = {}
    for st in states:
        names = sources.plugin_agents(st.plugin.install_path) if st.effective is True else ()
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
    return expected, {st.plugin.name: st for st in states}, dirs_ok


def _agent_rows(detail, ctx):
    """One dict per agent type the session lists or settings expect; [] when
    the session has no agent listing record."""
    t = detail.session.transcript
    types, builtin = sources.loaded_agents(t) if t else (UNKNOWN, set())
    detail.agents = sorted(types) if types is not UNKNOWN else UNKNOWN
    detail.builtin_agents = sorted(builtin)
    if types is UNKNOWN:
        return []
    expected, by_name, dirs_ok = _agent_sources(detail.session.cwd, ctx[1]) \
        if ctx else ({}, {}, False)
    list_failed = ctx is None or (detail.expected is not UNKNOWN and
                                  PLUGIN_LIST_UNKNOWN in detail.expected.unknown_plugins)
    rows = []

    def row(name, diff, src, reason, status, act, exp, plugin=None, group="other"):
        rows.append({"type": name, "diff": diff, "src": src, "reason": reason,
                     "status": status, "act": act, "exp": exp, "plugin": plugin,
                     "group": group})

    if detail.session.relisting:
        # That list is the old process's (see _listed_before_start): what this one
        # loaded is not known until its next message, as for skills.
        for name in sorted(expected):
            src, origin, epid = expected[name]
            row(name, "", src, "agent from %s; %s." % (origin, RELISTING_LONG), "",
                "unk", "yes", epid, "plugin" if epid else src)
        return rows
    for name in sorted(types | set(expected)):
        prefix = name.split(":", 1)[0] if ":" in name else None
        st = by_name.get(prefix) if prefix else None
        pid = st.plugin.id if st is not None else None
        if name in builtin:
            row(name, "", LAYER_BUNDLED, AGENT_BUILTIN_TEXT, "", "yes", "yes", group="builtin")
        elif name in expected:
            src, origin, epid = expected[name]
            group = "plugin" if epid else src
            if name in types:
                row(name, "", src, "agent from %s, listed by this session" % origin, "",
                    "yes", "yes", epid, group)
            else:
                row(name, DIFF_ADD, src, "%sagent from %s, not in this session's agent "
                    "list yet." % (VERDICT_AGENT_ADD, origin), ST_NOT_YET, "no", "yes", epid,
                    group)
        elif st is not None and st.effective is False:
            row(name, DIFF_REMOVE, st.src if st.src in SRC_ABBR else UNKNOWN,
                "%splugin %s is off here (%s); this session still lists its agent." % (
                    VERDICT_AGENT_REMOVE, pid, _layer_text(st.src)),
                ST_PLUGIN_OFF, "yes", "no", pid, "plugin")
        elif st is not None:
            if st.effective is True and sources.plugin_agents(
                    st.plugin.install_path) is not UNKNOWN:
                why, status = "plugin %s has no agent of this name in agents/" % pid, ST_UNLISTED
            else:
                why = "the state or agents of plugin %s are unknown" % pid
                status = ST_PLUGIN_UNK
            row(name, DIFF_NOT_COMPARED, UNKNOWN, "listed; %s, so it is not compared." % why,
                status, "yes", "unk", pid, "plugin")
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
    """ISO time of the session's last /reload-plugins when it came after the
    last full skill_listing (a later one means a restart or resume), else None."""
    t = session.transcript
    when = sources.last_plugin_reload(t) if t else None
    if when is None:
        return None
    listed = sources.last_full_listing_time(t)
    at = sources.iso_time(when)
    if listed is not None and at is not None and at.timestamp() < listed:
        return None
    return when


def _mcp_restart(session):
    """MCP servers turned off for the session's folder that it still has loaded
    (a restart drops them), by disabledMcpServers name."""
    t = session.transcript
    if not t or not session.cwd or session.relisting:
        return []
    off = sources.disabled_mcp_servers(session.cwd)
    if not isinstance(off, set) or not off:
        return []
    have = set()
    tools = sources.session_mcp_tools(t)
    if isinstance(tools, dict):
        have |= {n.split("__")[1] for n in tools.get("start") or {}
                 if len(n.split("__")) >= 3}
    for got in (sources.mcp_tool_servers(t), sources.mcp_instruction_names(t)):
        if isinstance(got, set):
            have |= {sources.mcp_tool_prefix(n) for n in got}
    return sorted(n for n in off if sources.mcp_tool_prefix(n) in have)


def session_diff(session):
    detail, ctx = _prepare(session)
    detail.bundled = _search_bundled(_bundled_request(detail, ctx)) or {}
    return _finish(detail, ctx)


NO_DESCRIPTION = "(no description)"
ATTENTION = "NEEDS ATTENTION"
DIFF_NOT_COMPARED = "n/c"
DIFF_ORDER = (DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED, DIFF_NOT_COMPARED)
# "Your skills & commands" directories, in precedence order (see _shadow).
DIR_LAYERS = (LAYER_SKILLS, LAYER_PROJECT_SKILLS, LAYER_USER_COMMANDS,
              LAYER_PROJECT_COMMANDS)
AGENT_LAYERS = (LAYER_USER_AGENTS, LAYER_PROJECT_AGENTS)
SYNCED_TEXT = "Account-synced skills (~/.claude/skills/synced); read-only in cck."
LEAF_KINDS = ("skill", "agent")


def skill_description(listed=None, frontmatter=None, plugin=None, bundled=None):
    """What a skill does: the first non-empty of its listing, frontmatter,
    plugin description and bundled listing; else NO_DESCRIPTION."""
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
    """~/.claude/<sub> or <cwd>/.claude/<sub> of a skills, commands or agents layer."""
    user = layer in (LAYER_SKILLS, LAYER_USER_COMMANDS, LAYER_USER_AGENTS)
    sub = ("skills" if layer in (LAYER_SKILLS, LAYER_PROJECT_SKILLS) else
           "agents" if layer in AGENT_LAYERS else "commands")
    return os.path.join((sources.home() if user else cwd) or "?", ".claude", sub)


def _after(name):
    """The part of name after its "prefix:", or None."""
    return name.split(":", 1)[1] if ":" in name else None


def session_tree(detail, ctx=None, agents=None):
    """[TreeNode] of the session view, flat: every loaded, expected or hidden skill
    name and every agent once, each with its owner (key, title, plugin id); by
    group (LEAF_GROUPS), owner, then those that need attention first."""
    states = ctx[1] if ctx else []
    loaded, exp = detail.loaded, detail.expected
    listed = {}
    if detail.session.transcript and loaded is not UNKNOWN:
        listed = sources.listing_descriptions(detail.session.transcript)
        listed = listed if isinstance(listed, dict) else {}
    by_id = {st.plugin.id: st for st in states}
    by_name = {st.plugin.name: st for st in states}
    known = {}   # name -> Skill (frontmatter, plugin id, source)
    for st in states:
        for sk in [] if st.skills is UNKNOWN else st.skills:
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
    leaves = []
    for n in dict.fromkeys(names + list(expected) + list(hidden)):
        leaf = _leaf(n, detail, ctx, known.get(n), expected, hidden, diffs, skipped, listed,
                     by_id)
        leaf.used = n in invoked
        leaves.append(leaf)

    cwd = detail.session.cwd
    ver = _bundled_version(detail)

    def own(leaf, key, title, pid=""):
        leaf.owner, leaf.owner_title, leaf.plugin = key, title, pid

    for leaf in leaves:
        n, sk = leaf.title, known.get(leaf.title)
        prefix = n.split(":", 1)[0] if ":" in n else None
        pid = None
        if n in bundled:
            own(leaf, "bundled", bundled_title(detail))
        elif sk is not None and sk.plugin_id:
            pid = sk.plugin_id
        elif sk is not None and sk.source in DIR_LAYERS:
            own(leaf, "dir:" + sk.source, _dir_path(sk.source, cwd))
        elif (sk is not None and sk.source == LAYER_ACCOUNT) or prefix == SYNCED_SKILL_PREFIX:
            pid = SYNCED_SKILL_PREFIX
        elif prefix in by_name:
            pid = by_name[prefix].plugin.id
        else:
            own(leaf, "other", NOT_FOUND_TITLE)
        if pid:
            own(leaf, "plugin:" + pid, _plugin_title(pid, by_id.get(pid)), pid)
        if prefix:
            leaf.short = _after(n)   # shown under its plugin

    for a in agents or []:
        leaf = _agent_leaf(a, by_id)
        leaves.append(leaf)
        if a["group"] == "builtin":
            own(leaf, "builtin-agents", "Built-in agents (Claude Code %s)" % ver)
        elif a["plugin"]:
            own(leaf, "plugin:" + a["plugin"], _plugin_title(a["plugin"], by_id.get(
                a["plugin"])), a["plugin"])
            leaf.short = _after(a["type"])
        elif a["group"] in AGENT_LAYERS:
            own(leaf, "dir:" + a["group"], _dir_path(a["group"], cwd))
        else:
            own(leaf, "other", NOT_FOUND_TITLE)

    def order(x):
        group = leaf_group(x)
        layer = x.owner[len("dir:"):]
        sub = (DIR_LAYERS + AGENT_LAYERS).index(layer) if group in ("yours", "your-agents") \
            else x.owner_title.lower()
        return (LEAF_GROUPS.index(group), sub, x.owner, x.kind == "agent",
                DIFF_ORDER.index(x.diff) if x.diff else len(DIFF_ORDER), x.title)
    return sorted(leaves, key=order)


LEAF_GROUPS = ("bundled", "builtin-agents", "plugins", "yours", "your-agents", "other")
NOT_FOUND_TITLE = "Source not found"


def leaf_group(leaf):
    """The group of a session tree leaf's owner, one of LEAF_GROUPS."""
    if leaf.owner.startswith("plugin:"):
        return "plugins"
    if leaf.owner.startswith("dir:"):
        return "yours" if leaf.owner[len("dir:"):] in DIR_LAYERS else "your-agents"
    return leaf.owner


def _bundled_version(detail):
    """The session's own Claude Code version (even if another exe was searched)."""
    ver = detail.session.version
    if not isinstance(ver, str):
        ver = next((b.version for b in (detail.bundled or {}).values()
                    if isinstance(b.version, str)), None)
    return ver if isinstance(ver, str) else "(version unknown)"


def bundled_title(detail):
    """"Bundled with Claude Code <the session's version>"."""
    return "Bundled with Claude Code " + _bundled_version(detail)


def count_text(leaves):
    """The loaded / expected count of leaves: "15/15" (skills only), "1/1" (agents
    only) or "skills 15/15, agents 1/1"."""
    parts = []
    for kind in LEAF_KINDS:
        xs = [x for x in leaves if x.kind == kind]
        if xs:
            parts.append((kind, "%d/%d" % (sum(x.act == "yes" for x in xs),
                                           sum(x.exp != "no" for x in xs))))
    if len(parts) == 1:
        return parts[0][1]
    return ", ".join("%ss %s" % p for p in parts) or "0/0"


def session_plugins(leaves, states):
    """{plugin id: {name, mark, version, src, description}} of the plugins that own
    leaves."""
    by_id = {st.plugin.id: st for st in states}
    out = {}
    for pid in dict.fromkeys(x.plugin for x in leaves if x.plugin):
        st = by_id.get(pid)
        if pid == SYNCED_SKILL_PREFIX and st is None:
            out[pid] = {"name": pid, "mark": MARK_READONLY, "version": None,
                        "src": LAYER_ACCOUNT, "description": SYNCED_TEXT}
        elif st is None:
            out[pid] = {"name": _split_id(pid)[0], "mark": UNKNOWN, "version": UNKNOWN,
                        "src": UNKNOWN, "description": NO_DESCRIPTION}
        else:
            p = st.plugin
            out[pid] = {"name": p.name, "mark": st.mark, "version": p.version, "src": st.src,
                        "description": skill_description(plugin=p).replace(
                            "plugin %s: " % p.name, "", 1)}
    return out


def _plugin_title(pid, st):
    if st is not None:
        return st.plugin.name
    return pid if pid == SYNCED_SKILL_PREFIX else _split_id(pid)[0]


def _agent_leaf(a, by_id):
    st = by_id.get(a["plugin"]) if a["plugin"] else None
    if a["group"] == "builtin":
        desc = AGENT_BUILTIN_TEXT
    elif st is not None:
        desc = "Agent (subagent type) of plugin %s." % st.plugin.id
    elif a["group"] in AGENT_LAYERS:
        desc = "Agent (subagent type) from the %s." % LAYER_TEXT[a["group"]]
    else:
        desc = "Agent (subagent type) listed by this session; source unknown."
    return TreeNode(key="agent:" + a["type"], kind="agent", title=a["type"],
                    src=a["src"], diff=a["diff"], act=a["act"], exp=a["exp"],
                    status=a["status"], reason=a["reason"], description=desc)


def _leaf(n, detail, ctx, sk, expected, hidden, diffs, skipped, listed, by_id):
    """The skill node of name n: act / exp / src / status and reason (as the
    diff gave them), and what it does."""
    loaded = detail.loaded
    act = "unk" if loaded is UNKNOWN else "yes" if n in loaded else "no"
    alias = synced_alias(expected[n], loaded, expected) \
        if act == "no" and n in expected else None
    if alias:
        act = "yes"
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
        node.diff, node.exp, node.reason, node.status = (
            DIFF_NOT_COMPARED, "unk", x.reason, x.status)
        if origin is None:
            node.src = UNKNOWN
    elif n in hidden and act != "yes":
        s = hidden[n]
        layer = _effective_override(s, ctx[2], ctx[3])[1] if ctx else UNKNOWN
        node.exp, node.src, node.status = "no", layer, ST_OVERRIDE
        node.reason = "not loaded: skillOverrides is %r in %s." % (
            s.override, _layer_text(layer))
    elif origin is not None:
        node.exp = "yes"
        if alias:
            node.reason = ("expected (%s); loaded as %s (same files), so a restart "
                           "would only list it under this name too" % (origin, alias))
        elif n not in expected:
            node.reason = "loaded; %s" % origin
        elif act == "unk":
            node.reason = "expected (%s); loaded state unknown" % origin
        else:
            node.reason = "expected (%s) and loaded" % origin
    else:
        node.exp, node.src = "unk", UNKNOWN
        node.reason = ("loaded; expected skills unknown" if detail.expected is UNKNOWN
                       else "loaded; not compared.")
    return node


def _get(d, key, default):
    v = d.get(key)
    return default if v is None else v


def _str(v):
    """v if it is a string, else "" (malformed input is ignored)."""
    return v if isinstance(v, str) else ""


VERSION_NOTE = ("%s is already downloaded (auto-update): a restart switches to it, no "
                "claude update needed; bundled skills and account-synced plugin loading "
                "depend on the version")


def version_behind(version):
    """The current Claude Code version when the session's is lower, else None."""
    cur = sources.current_version()
    if isinstance(cur, str) and sources.version_older(version, cur):
        return cur
    return None


def version_text(version):
    """'2.1.317 (current 2.1.339)' for a session behind, else the version or 'unknown'."""
    v = version if isinstance(version, str) else "unknown"
    cur = version_behind(version)
    return "%s (current %s)" % (v, cur) if cur else v


def version_update(version):
    """'2.1.317 → 2.1.339' (what a restart does) for a session behind, else None."""
    cur = version_behind(version)
    return "%s → %s" % (version, cur) if cur else None


def pick_session_name(live, live_source, titles):
    """(name, source) of a session or (None, None): a /rename title, the
    live name unless derived, the agent-name or ai-title."""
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
    return (live, "live") if ok(live) else (None, None)


UNTITLED = "untitled"
NAME_SEP = " · "


def _start_words(ms, now=None):
    """('started 10:32', '10:32') for a start today, ('started Dec 08 10:32',
    'Dec 08') before; None when the start is not known."""
    if not isinstance(ms, (int, float)) or isinstance(ms, bool) or ms <= 0:
        return None
    try:
        t = datetime.datetime.fromtimestamp(ms / 1000)
    except (OverflowError, OSError, ValueError):
        return None
    if t.date() == (now or datetime.datetime.now()).date():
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
    """(long, short) of a session at detail level 0 (name), 1 (+ folder) or
    2 (+ start); untitled ones always get both."""
    name = _name_of(s)
    folder = _folder_word(getattr(s, "cwd", None), home)
    when = _start_words(_start_ms(s), now) if name is None or level >= 2 else None
    if name is None:
        if when and folder:
            # The left pane at 80 columns has about 13 columns.
            return NAME_SEP.join([UNTITLED, folder, when[0]]), "%s in %s" % (when[1], folder)
        level = 2
    long, short = [name or UNTITLED], [name or UNTITLED]
    if level >= 1 and folder:
        long.append(folder)
        short.append(folder)
    if level >= 2 and when:
        long.append(when[0])
        short.append(when[1])
    return NAME_SEP.join(long), NAME_SEP.join(short)


def label_sessions(sessions, home=None, now=None):
    """Set label and label_short of each session: name, then folder, then
    start, then ' (2)'; never an id. Returns the list."""
    if not isinstance(sessions, list):
        return sessions
    level = {id(s): 0 for s in sessions}

    def group():
        forms = {id(s): _label_forms(s, level[id(s)], home, now) for s in sessions}
        groups = {}
        for s in sessions:
            groups.setdefault(forms[id(s)][0], []).append(s)
        return forms, groups

    for _ in range(3):
        forms, groups = group()
        clash = [g for g in groups.values() if len(g) > 1]
        if not clash or all(level[id(x)] >= 2 for g in clash for x in g):
            break
        for x in (x for g in clash for x in g):
            level[id(x)] = min(2, level[id(x)] + 1)
    forms, groups = group()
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
    """What the screen calls a session: its label, else its name, else the
    untitled form. Never its id."""
    v = getattr(s, "label_short" if short else "label", None)
    if isinstance(v, str) and v:
        return v
    return _label_forms(s, 0)[1 if short else 0]


def transcript_session(t):
    """A Session for a transcript: the running one of session_list when it
    is one, else one made from the transcript (folder '' when unknown)."""
    sid = os.path.basename(t)[:-len(".jsonl")]
    live = session_list()
    for x in live if isinstance(live, list) else []:
        if x.session_id == sid and x.transcript == t:
            return x
    s = Session(session_id=sid, short_id=sid[:8], cwd=sources.transcript_project_dir(t) or "",
                transcript=t)
    f = sources.session_files().get(sid) or {}
    s.name, s.name_source = pick_session_name(_str(f.get("name")), f.get("nameSource"),
                                              sources.transcript_titles(t))
    s.started_at_ms = _get(f, "startedAt", UNKNOWN) if f else UNKNOWN
    label_sessions([s])
    return s


def _all_transcripts():
    return [k[0] for k in _all_transcript_stats()[0]]


def _all_transcript_stats():
    """([(path, size, mtime_ns)] of every transcript, readable): readable is
    False when ~/.claude/projects exists but cannot be listed."""
    base = os.path.join(sources.claude_dir(), "projects")
    try:
        dirs = sorted(os.listdir(base))
    except FileNotFoundError:
        return [], True
    except OSError:
        return [], False
    return [k for name in dirs
            for k in sources.dir_transcript_stats(os.path.join(base, name))], True


def _find_transcript(session_id):
    """The transcript of a session id (or a prefix of exactly one id); None
    if none or several."""
    if not session_id or "/" in session_id or session_id.startswith("."):
        return None
    found = []
    for t in _all_transcripts():
        stem = os.path.basename(t)[:-len(".jsonl")]
        if stem == session_id:
            return t
        if stem.startswith(session_id):
            found.append(t)
    return found[0] if len(found) == 1 else None


def find_session(text):
    """(transcript, None) of the session a --session value names (id or id
    prefix, then name or label), or (None, why)."""
    if not isinstance(text, str) or not text.strip():
        return None, "no session given"
    text = text.strip()
    t = _find_transcript(text)
    if t is not None:
        return t, None
    want = " ".join(text.split())
    live = session_list()
    found = []
    if isinstance(live, list):
        found = [s for s in live if text in (s.label, s.label_short)] or \
            [s for s in live if _name_of(s) == want]
        found = [s for s in found if s.transcript]
    if not found:
        found = [transcript_session(path) for path in _all_transcripts()
                 if want in [v for v in sources.transcript_titles(path).values()
                             if isinstance(v, str)]]
        if len(found) > 1:
            label_sessions(found)
    if len(found) == 1:
        return found[0].transcript, None
    if found:
        return None, ("%d sessions are named %r: %s. Give one of these labels instead, "
                      "in quotes." % (len(found), text, "; ".join(
                          session_display(s) for s in found)))
    return None, ("no session named or with id %r (names must match exactly; "
                  "cck sessions lists the running ones)" % text)


def session_list():
    """Sessions of claude agents --json (not cck's own runs) with their
    pid files; UNKNOWN if the list cannot be read."""
    raw = sources.agents()
    if not isinstance(raw, list):
        return UNKNOWN
    files = sources.session_files()
    own = sources.own_pids()
    out = []
    for a in raw:
        if not isinstance(a, dict) or a.get("pid") in own:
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
            s.state_since_ms = _get(f, "statusUpdatedAt", UNKNOWN)
        elif kind == "interactive":
            s.tmux = s.proc_start = UNKNOWN
        s.transcript = sources.transcript_path(cwd, sid) if cwd and sid else None
        if s.version is UNKNOWN and s.transcript:
            s.version = sources.transcript_version(s.transcript)
        titles = sources.transcript_titles(s.transcript) if s.transcript else {}
        s.name, s.name_source = pick_session_name(
            _str(f.get("name")) or _str(a.get("name")), f.get("nameSource"), titles)
        out.append(s)
    return label_sessions(out)


def session_details(sessions=None):
    """SessionDetail of every session of session_list() or of sessions;
    UNKNOWN if the agents list cannot be read."""
    listing = prefetch_list()   # overlaps agents and the transcript reads below
    if sessions is None:
        sessions = session_list()
    if sessions is UNKNOWN:
        listing.join()   # leave nothing running behind the caller
        return UNKNOWN
    cache = {}
    out = [_prepare(s, cache) for s in sessions]
    # One scan per executable for every session's (name, description) pairs.
    reqs = [_bundled_request(d, ctx) for d, ctx in out]
    _prescan(reqs)
    for (d, ctx), r in zip(out, reqs):
        d.bundled = _search_bundled(r) or {}
        _finish(d, ctx)
    listing.join()
    return [d for d, _ in out]


def sessions():
    """Sessions with pending diff counts; UNKNOWN if agents cannot be read."""
    details = session_details()
    return UNKNOWN if details is UNKNOWN else [d.session for d in details]


def _uses(usage):
    """'used 3x', 'used unknown times' or 'no use recorded in skillUsage'."""
    c = getattr(usage, "count", UNKNOWN)
    if c is NONE_RECORDED:
        return "no use recorded in skillUsage"
    return "used " + ("%dx" % c if isinstance(c, int) else "unknown times")


def _age_days(iso):
    """Whole days since an ISO time, or None."""
    t = sources.iso_time(iso)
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
    than STALE_DAYS, for the plugins in states."""
    out = {}
    for st in states:
        days = _age_days(st.plugin.index_updated)
        if days is not None and days > STALE_DAYS and st.plugin.marketplace:
            out[st.plugin.marketplace] = days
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
    parts = v.split(".")
    return tuple(int(x) for x in parts) if all(x.isdigit() for x in parts) else None


def compare_versions(installed, latest):
    """LATEST_* comparing two version strings; UNKNOWN if either is missing."""
    if not isinstance(installed, str) or not isinstance(latest, str):
        return UNKNOWN
    a, b = _vtuple(installed), _vtuple(latest)
    if installed == latest or (a is not None and a == b):
        return LATEST_CURRENT
    return LATEST_OUTDATED if a is not None and b is not None and b > a else LATEST_DIFFERENT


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
        return UNKNOWN, UNKNOWN, ("marketplace index could not be read" if m.index is UNKNOWN
                                  else "not in marketplace index")
    rec = recs.get(p.id) if isinstance(recs, dict) else None
    rec = rec if isinstance(rec, dict) else {}
    rec_sha = rec.get("gitCommitSha") if isinstance(rec.get("gitCommitSha"), str) else None
    installed = p.version if isinstance(p.version, str) else rec.get("version")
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
            return pj or ev, compare_versions(installed, pj or ev), (
                "plugin.json" if pj else "marketplace entry")
        # No version anywhere: the version is the marketplace commit.
        if m.commit is UNKNOWN:
            return UNKNOWN, UNKNOWN, "marketplace commit could not be read"
        if rec_sha == m.commit:
            return m.commit[:12], LATEST_CURRENT, "commit matches the marketplace copy"
        if rec_sha is None:
            return m.commit[:12], UNKNOWN, "install record could not be read"
        if isinstance(installed, str) and p.install_path and d.startswith(base + os.sep) \
                and sources.same_files(p.install_path, d, hidden=True) is True:
            return installed, LATEST_CURRENT, (
                "the marketplace moved, but this plugin's files are the same")
        return m.commit[:12], LATEST_OUTDATED, (
            "commit-hash version; the marketplace moved; medium confidence")
    if not isinstance(src, dict):
        return UNKNOWN, UNKNOWN, "marketplace entry has no usable source"
    sha = src.get("sha") if isinstance(src.get("sha"), str) else None
    if sha and rec_sha == sha:
        return installed or UNKNOWN, LATEST_CURRENT, "source commit matches"
    if ev:
        return ev, compare_versions(installed, ev), (
            "marketplace entry" if sha else
            "marketplace entry; source not pinned; medium confidence")
    if not sha:
        return UNKNOWN, UNKNOWN, "source is not pinned to a commit"
    if rec_sha is None:
        return UNKNOWN, UNKNOWN, "install record could not be read"
    if isinstance(installed, str) and _HEX12.match(installed):
        return sha[:12], LATEST_OUTDATED, "pinned source commit; medium confidence"
    return UNKNOWN, LATEST_OUTDATED, "source pinned to newer commit %s" % sha[:7]


def _fill_latest(p, mkts, recs):
    if _is_readonly(p):
        p.index_updated = p.latest = p.latest_status = NA
        if p.account_source and not p.shadowed_by:
            found = sources.plugin_source_version(p.account_source[0], p.name)
            status = compare_versions(p.version, found[0]) if found else UNKNOWN
            if status in (LATEST_CURRENT, LATEST_OUTDATED):   # an older checkout says nothing
                p.latest, p.latest_status = found[0], status
                p.latest_note = sources.tilde(found[1])
        return
    m = mkts.get(p.marketplace) if isinstance(mkts, dict) else None
    if m is not None:
        p.index_updated = m.fresh
    if p.installed is True:
        p.latest, p.latest_status, p.latest_note = latest_version(p, mkts, recs)


def _fill_description(p, mkts):
    """Without a description from plugin list or plugin.json, a plugin gets
    that of its local marketplace entry."""
    if p.description or _is_readonly(p) or not isinstance(mkts, dict):
        return
    m = mkts.get(p.marketplace)
    entry = _index_entry(m.index, p.name) if m is not None else None
    desc = entry.get("description") if isinstance(entry, dict) else None
    if isinstance(desc, str) and desc.strip():
        p.description = desc.strip()


ACCOUNT_PLUGINS_URL = "claude.ai/customize/plugins"
ACCOUNT_THEN = ("Then start a new Claude Code session; if it says \"Plugins changed\", run "
                "/reload-plugins there.")


def account_update_steps(p):
    """How to update a synced plugin, as a list of sentences; [] for other plugins and
    for a synced copy that is not loaded. cck never changes the claude.ai account."""
    if not _is_synced(p) or p.shadowed_by:
        return []
    name, kind = p.account_source or (None, None)
    if kind == ACCOUNT_MARKETPLACE:
        how = ("On %s, find the marketplace \"%s\" and choose \"Check for updates\"."
               % (ACCOUNT_PLUGINS_URL, name))
    elif kind == ACCOUNT_UPLOADS:
        how = "Upload the new version on %s." % ACCOUNT_PLUGINS_URL
    else:
        how = "Look for a newer version on %s." % ACCOUNT_PLUGINS_URL
    return [how, ACCOUNT_THEN]


def account_update_text(p):
    """What is known of a newer version of a synced plugin, and how to get it."""
    steps = account_update_steps(p)
    if not steps:
        return ""
    if p.latest_status == LATEST_CURRENT:
        return "Version %s, the same as in %s." % (p.version, p.latest_note)
    known = ("Update available: %s -> %s (in %s)." % (p.version, p.latest, p.latest_note)
             if p.latest_status == LATEST_OUTDATED else
             "cck cannot tell whether claude.ai has a newer version.")
    return " ".join([known, "To update:"] + steps)


def _readonly_summary(st, home):
    p = st.plugin
    if p.shadowed_by:
        return ("%s: synced from your account, not loaded: %s on this machine has the same "
                "name and is loaded instead; read-only in cck." % (p.name, p.shadowed_by))
    how = account_update_text(p)
    return _readonly_state(st, home) + (" " + how if how else "")


def _readonly_state(st, home):
    p = st.plugin
    kind = "built-in plugin" if _is_builtin(p) else "synced from your account"
    eff = st.effective
    if st.src in (LAYER_BUILTIN, LAYER_ACCOUNT):
        # No settings layer names it: plugin list's enabled flag decides.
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
    if st.src is UNKNOWN:
        text = ("%s: %s, %s according to plugin list; which settings layer decides is "
                "unknown (a settings file could not be read); read-only in cck."
                % (p.name, kind, _onoff(eff)))
    else:
        text = ("%s: %s, %s here, decided by enabledPlugins in %s; read-only in cck "
                "(cck does not toggle it)." % (p.name, kind, _onoff(eff), LAYER_TEXT[st.src]))
    return text + (" " + HOME_NOTE if home and st.src in SETTINGS_LAYERS else "")


def _plugin_summary(st, home):
    servers = st.plugin.mcp_servers
    return _plugin_summary_base(st, home) + (
        " MCP servers it brings: %s." % ", ".join(servers) if servers else "")


def _plugin_summary_base(st, home):
    p = st.plugin
    home_note = " " + HOME_NOTE if home else ""
    if p.installed is False:
        if st.configured is UNKNOWN or st.src is UNKNOWN:
            return ("%s: named in enabledPlugins but not installed; its setting is unknown "
                    "(a settings file could not be read).%s" % (p.name, home_note))
        return "%s: %s by %s, but not installed.%s" % (
            p.name, _onoff(st.configured), LAYER_TEXT.get(st.src, st.src), home_note)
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
    return text + home_note + _latest_text(p)


def _skill_pool(states, d=None):
    """[(skill, state | None)] in precedence order: plugin, user, project,
    command and synced skills."""
    pools = [(s, st) for st in states if st.skills is not UNKNOWN for s in st.skills]
    for group in [_user_skills()] + [g for _, g in _dir_groups(d)] + [_synced_skills()]:
        if group is not UNKNOWN:
            pools += [(s, None) for s in group]
    return pools


def explain(name, dir):
    """Explanation for a plugin or skill. "/ship" is looked up as "ship";
    the output keeps the typed form."""
    if isinstance(name, str) and name.startswith("/") and len(name) > 1:
        bare = name[1:]
        ex = _explain(bare, dir, follow_alias=True, shown=name)
        if ex.kind != "unknown" and not ex.summary.startswith(name + ":"):
            ex.summary = "%s: looked up as %s. %s" % (name, bare, ex.summary)
        return ex
    return _explain(name, dir, follow_alias=True)


MAX_LISTINGS = 30   # transcripts checked for a name before giving up


def _listing_transcripts(d):
    """d's own transcripts (newest first, at most MAX_LISTINGS), then the
    newest transcript of every directory, once each."""
    t = sources.latest_transcript(d)
    own = sources.dir_transcripts(os.path.dirname(t))[:MAX_LISTINGS] if t else []
    return list(dict.fromkeys(own + sources.newest_transcripts()))


def _alias_target(name, d):
    """The skill a session's skill_listing gives name as an alias of
    ("- ship-local (ship): ..."), or None."""
    for c in _listing_transcripts(d):
        aliases = sources.listing_aliases(c)
        if isinstance(aliases, dict) and isinstance(aliases.get(name), str):
            return aliases[name]
    return None


def _explain(name, dir, follow_alias, shown=None):
    shown = shown or name
    d = _norm(dir)
    states, layers, home, list_ok = _states(d, with_tokens=False)
    for st in states:
        if name in (st.plugin.id, st.plugin.name):
            ex = Explanation(name=st.plugin.id, dir=d, kind="plugin",
                             effective=st.effective, decided_by=st.src,
                             layers=st.layers, summary=_plugin_summary(st, home))
            if name == st.plugin.name:
                _also_bundled(ex, name, d)
            return ex
    pools = _skill_pool(states, d)
    skill, st = next(((s, x) for key in ("name", "short") for s, x in pools
                      if getattr(s, key) == name), (None, None))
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
        return _explain_synced(shown, d, layers, home)   # the session tree's group node
    if skill is None:
        if not list_ok:
            text = ("%s: unknown (claude plugin list failed, so installed plugins "
                    "and their skills cannot be checked)." % shown)
        elif _user_skills() is UNKNOWN or _synced_skills() is UNKNOWN:
            text = "%s: unknown (the skills directory could not be read)." % shown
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
    """Explanation of the account-synced skills as a group: where they come
    from, how many, and each one's skillOverrides value here."""
    skills = _synced_skills()
    where = os.path.join(sources.claude_dir(), "skills", "synced")
    if skills is UNKNOWN:
        return Explanation(name=shown, dir=d, kind="group", effective=UNKNOWN,
                           decided_by=LAYER_ACCOUNT, summary=(
                               "%s: account-synced skills from claude.ai; unknown (%s "
                               "could not be read)." % (shown, sources.tilde(where))))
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
    src = sources.tilde(os.path.join(where, ids[0] if len(ids) == 1 else "<id>"))
    summary = ("%s: account-synced skills from claude.ai (%s), %s, read-only "
               "in cck." % (shown, src, _plural(len(skills), "skill")))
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
    """Name the other skills or commands of the same bare name, which the one
    explained takes precedence over."""
    if ":" in skill.name:
        return
    win = shadow_text(LAYER_BUILTIN if st is not None and _is_builtin(st.plugin)
                      else skill.source)
    for s, _ in pools:
        if s is skill or s.name != skill.name:
            continue
        if st is None or st.effective is True:
            ex.summary += (" Also: %s of the same name, not loaded because the %s takes "
                           "precedence." % (shadow_text(s.source), win))
        else:
            ex.summary += " Also: %s of the same name." % shadow_text(s.source)


def _shadow(groups, states=None):
    """Set shadowed_by on dir-group skills whose bare name an earlier one (or
    a built-in plugin skill that is on) has."""
    winner = {}
    for st in states or []:
        if st.effective is True and _is_builtin(st.plugin) and st.skills is not UNKNOWN:
            for s in st.skills:
                winner.setdefault(s.name, LAYER_BUILTIN)
    for group in groups[:4]:
        for s in [] if group is UNKNOWN else group:
            s.shadowed_by = winner.get(s.name)
            winner.setdefault(s.name, s.source)


def _also_bundled(ex, name, d):
    b = _bundled_for_explain(name, d)
    if b is not None:
        ex.summary += " Also: bundled skill %s (%s)." % (name, bundled_text(b))


_BARE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _bundled_input(t, names):
    """_exe_input of the bare names among names that t's skill_listing loaded."""
    loaded = sources.loaded_skills(t)
    if loaded is UNKNOWN:
        return None
    return _exe_input(t, [n for n in names
                          if isinstance(n, str) and _BARE.match(n) and n in loaded])


def _bundled_from(t, names, inp=False):
    """{name: (Bundled, description)} of the names t's listing loaded and
    its version's executable contains (inp: a precomputed _bundled_input)."""
    i = _bundled_input(t, names) if inp is False else inp
    found = _search_bundled(i)
    return {n: (b, i[3].get(n, "")) for n, b in found.items()} if found else {}


def _bundled_for_explain(name, d):
    """Bundled for a bare name that a session loaded (_bundled_hit), or None."""
    hit = _bundled_hit(name, d)
    return hit[0] if hit is not None else None


def _bundled_hit(name, d):
    """(Bundled, transcript that loaded it) or None, checking the
    _listing_transcripts of d, each against its own version's executable."""
    if not (isinstance(name, str) and _BARE.match(name)):
        return None
    cands = _listing_transcripts(d)
    inputs = [_bundled_input(c, [name]) for c in cands]
    _prescan(inputs)
    for c, i in zip(cands, inputs):
        hit = _bundled_from(c, [name], i).get(name)
        if hit is not None:
            return hit[0], c
    return None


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
    """Names loaded by d's newest transcript; None without one, UNKNOWN if unreadable."""
    own = sources.latest_transcript(d)
    return sources.loaded_skills(own) if own else None


def _seen_elsewhere(name, d, t, own=False):
    """{"version", "dir", "why"} of transcript t when d's newest transcript
    did not load name or cannot tell; None when it did. own: _own_loaded(d)."""
    own = _own_loaded(d) if own is False else own
    if own is None:
        why = SEEN_NO_SESSION
    elif own is UNKNOWN:
        why = SEEN_UNREADABLE
    elif name in own:
        return None
    else:
        why = SEEN_NOT_LOADED
    return {"version": sources.transcript_version(t),
            "dir": sources.transcript_project_dir(t) or UNKNOWN, "why": why}


def seen_sentence(seen):
    """'No session has run in this directory yet; it was seen in X.'"""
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
    """[(kind, value)] of the status marks of a skill row: the override or
    what replaces it, then shadowed, then seen in."""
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
    """'2.1.317, ~/service/hub-store-server' for a Skill.seen_in value."""
    ver = seen.get("version") if isinstance(seen, dict) else None
    where = seen.get("dir") if isinstance(seen, dict) else None
    return "%s, %s" % (ver if isinstance(ver, str) else "unknown version",
                       sources.tilde(where) if isinstance(where, str) else "unknown directory")


def _explain_skill(skill, st, layers, home, d, origin=None):
    value, olayer, ignored = _effective_override(skill, layers, home)
    reasons = []
    if st is not None:
        reasons += st.layers
        base_on, base_src = st.effective, st.src
        origin = "from plugin %s (%s, decided by %s)" % (
            st.plugin.id, _onoff(st.effective), _layer_text(st.src))
    else:
        base_on, base_src = True, skill.source
        origin = origin or "from " + LAYER_TEXT.get(skill.source, skill.source)
    reasons += _override_reasons(skill, layers, home)
    off = off_layer = None
    if skill.source == LAYER_BUNDLED:
        off, off_layer = _bundled_off(layers, home)
        reasons += _bundled_off_reasons(layers, home)
    hidden = value in SKILL_OVERRIDE_HIDDEN
    also = ""
    if isinstance(value, str) and value:
        also = " (skillOverrides %r in %s)" % (value, LAYER_TEXT[olayer])
    if value is UNKNOWN:
        eff, by = UNKNOWN, UNKNOWN
        ov_text = "skillOverrides could not be read"
    elif off is UNKNOWN and not hidden:
        eff, by = UNKNOWN, UNKNOWN
        ov_text = BUNDLED_OFF_UNKNOWN + ", so whether it loads here is unknown" + also
    elif off is True and not hidden:
        eff, by = False, off_layer
        ov_text = ("turned off by disableBundledSkills: true in %s" % LAYER_TEXT[off_layer]
                   + also)
    elif hidden:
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
    # Plugin skills get the caveat only when an (ignored) entry is set.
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
    """Search over resolved data: an item matches when every term is in its
    fields; a plugin also when it and its skills together hold them all."""
    terms = _terms(query)
    hits = []
    for st in states:
        p = st.plugin
        own = (p.id, p.name, p.description)
        pm = _match(terms, *own)
        sk = [] if st.skills is UNKNOWN else st.skills
        skills = [s for s in sk if _match(terms, s.name, s.description)]
        if not pm and not skills and terms:
            part = [s for s in sk if _hits(terms, s.name, s.description)]
            got = _hits(terms, *own).union(*(_hits(terms, s.name, s.description)
                                             for s in part))
            if len(got) == len(set(terms)):
                pm, skills = bool(_hits(terms, *own)), part
        if pm or skills:
            hits.append(SearchHit(state=st, plugin_matched=pm, skills=skills))
    for group in groups:
        skills = [] if group is UNKNOWN else [
            s for s in group if _match(terms, s.name, s.description)]
        if skills:
            hits.append(SearchHit(state=None, plugin_matched=False, skills=skills))
    return hits


def extra_skill_groups(states=None, project_dir=None):
    """[user, project skills, user, project commands, synced, bundled]
    (GROUP_SOURCES order), marked for project_dir when given."""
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
            for s in [] if group is UNKNOWN else group:
                s.override, _, s.override_ignored = _effective_override(s, layers, home)
        off, layer = _bundled_off(layers, home)
        own = _own_loaded(d)
        for s in bundled:
            if off is True or off is UNKNOWN:
                s.off_by = layer if off is True else UNKNOWN
            # A union over every folder: mark names this one did not load.
            if origins.get(s.name) is not None:
                s.seen_in = _seen_elsewhere(s.name, d, origins[s.name], own)
    return groups


def _bundled_skills(known, origins=None):
    """Bundled skills recent sessions loaded (_bundled_from); origins gets
    name -> its transcript."""
    out, seen = [], set(known)
    table = sources.usage().get("skills", UNKNOWN)
    ts = [t for t in sources.newest_transcripts() if sources.loaded_skills(t) is not UNKNOWN]
    # Every candidate pair first, so each executable is scanned once.
    _prescan([_bundled_input(t, [n for n in sources.loaded_skills(t) if n not in seen])
              for t in ts])
    for t in ts:
        found = _bundled_from(t, [n for n in sources.loaded_skills(t) if n not in seen])
        for n in sorted(found):
            seen.add(n)
            s = Skill(name=n, short=n, description=found[n][1], source=LAYER_BUNDLED)
            s.usage = _skill_usage(table, n)
            if origins is not None:
                origins[n] = t
            out.append(s)
    return sorted(out, key=lambda s: s.name)


def prefetch_bundled():
    """Start _bundled_skills in a daemon thread so the later call reads the
    cache; returns the thread."""
    def warm():
        try:
            _bundled_skills(set())
        except Exception:  # noqa: S110 - a prefetch must never break the real call
            pass
    th = threading.Thread(target=warm, name="cck-bundled", daemon=True)
    th.start()
    return th


def search(query, dir):
    warm = prefetch_bundled()
    states = plugin_states(dir, with_tokens=False)
    warm.join()
    return filter_hits(query, states, extra_skill_groups(states, dir))


def _summary(states, home, list_ok=True):
    """One line of counts, those that ask for action first (a narrow pane
    still shows them)."""
    def n(pred):
        return sum(1 for st in states if pred(st))

    def on_by(layer):
        return n(lambda s: s.mark in (MARK_GLOBAL, MARK_PROJECT, MARK_READONLY)
                 and s.src == layer)

    parts = []
    up = n(lambda s: s.plugin.latest_status == LATEST_OUTDATED)
    if up:
        parts.append("%s available" % _plural(up, "update"))
    for count, words in ((n(lambda s: s.mark == MARK_MISSING), "not installed"),
                         (n(lambda s: s.mark is UNKNOWN), "unknown")):
        if count:
            parts.append("%d %s" % (count, words))
    on = ["%d user" % on_by(LAYER_USER)] + [
        "%d %s" % (on_by(layer), layer) for layer in (LAYER_PROJECT, LAYER_LOCAL)
        if on_by(layer)]
    parts.append(" + ".join(on) + " on")
    x = n(lambda s: s.mark == MARK_OFF_HERE or (
        s.mark == MARK_READONLY_OFF and s.src in (LAYER_PROJECT, LAYER_LOCAL)))
    if x:
        parts.append("%d off here" % x)
    parts.append("%d off" % n(lambda s: s.mark == MARK_OFF or (
        s.mark == MARK_READONLY_OFF and s.src == LAYER_USER)))
    if list_ok:
        rest = [s for s in states if s.mark in (MARK_READONLY, MARK_READONLY_OFF)
                and s.src not in SETTINGS_LAYERS]
        off = sum(1 for s in rest if s.mark == MARK_READONLY_OFF)
        parts.append("%d read-only%s" % (len(rest), " (%d off)" % off if off else ""))
    else:
        parts.append("read-only unknown (plugin list unavailable)")
    return ", ".join(parts) + (" (home: project settings = user settings)" if home else "")


def project_badge_plugins(project_dir):
    """(sorted names turned on, off) by d's project or local settings
    (in ~ local only), or "settings unk"."""
    d = _norm(project_dir)
    home = _is_home(d)
    layers = sources.read_settings_layers(d)
    here = (LAYER_LOCAL,) if home else (LAYER_PROJECT, LAYER_LOCAL)
    pids = []
    for name in here:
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
            if src in here and eff is False:
                off.append(pname)
            elif src in here and eff is True \
                    and _layer_value(layers.get(LAYER_USER), pid) is False:
                on.append(pname)
            continue
        if isinstance(recs, dict) and pid not in recs:
            continue   # not installed: counted apart in the summary
        # home=False: in ~ this compares local with user.
        mark = _decide_mark(pid, layers, False, plugin)[0]
        if mark is UNKNOWN:
            return "settings unk"
        if mark == MARK_PROJECT:
            on.append(pname)
        elif mark == MARK_OFF_HERE:
            off.append(pname)
    return sorted(on), sorted(off)


def overview(dir, with_tokens=True):
    """Overview of a directory. Without tokens, "plugin details" runs only
    for built-in plugins (their skill lists)."""
    d = _norm(dir)
    states, _, home, list_ok = _states(d, with_tokens=with_tokens)
    states = _by_name(states)   # one order everywhere: by name
    return Overview(dir=d, is_home=home, states=states,
                    summary=_summary(states, home, list_ok), plugin_list_ok=list_ok)


def inventory(dir, ctx, session=None, **known):
    """The right pane's drill-down tree of a folder or a session in it (see
    cck/inventory.py build)."""
    from . import inventory as _inventory
    return _inventory.build(dir, ctx, session, **known)


# Sessions needed (here, or in all projects) before a suggestion is made.
SWITCH_MIN_SESSIONS = 5


def _blank_uses():
    return {"sessions": 0, "skills": {}, "mcp": {}, "agents": {}}


# {"last": ((claude_dir, stat keys), _transcript_uses result)}.
_usage_memo = {}


def _transcript_uses():
    """([(cwd realpath, folder, started ms, uses)], skipped, readable) of
    every transcript, memoized."""
    stats, readable = _all_transcript_stats()
    key = (sources.claude_dir(), tuple(stats))
    hit = _usage_memo.get("last")
    if hit is not None and hit[0] == key:
        return hit[1] + (readable,)
    recs, skipped = [], 0
    for k in stats:
        u = sources.tool_uses(k[0], k)
        if u is UNKNOWN:
            skipped += 1
            continue
        cwd, started = sources.transcript_origin(k[0], k)
        recs.append((os.path.realpath(cwd) if cwd else None,
                     os.path.basename(os.path.dirname(k[0])),
                     started if isinstance(started, int) else k[2] // 1000000, u))
    _usage_memo["last"] = (key, (recs, skipped))
    return recs, skipped, readable


def tool_usage(dir):
    """{"here", "all", "since", "skipped", "readable"}: tool uses of the
    sessions in dir (or below it) and of all projects."""
    d = _norm(dir)
    recs, skipped, readable = _transcript_uses()
    out = {"here": _blank_uses(), "all": _blank_uses(), "since": None,
           "skipped": skipped, "readable": readable}
    d_real, d_enc, home = os.path.realpath(d), sources.encode_path(d), _is_home(d)
    for cwd, folder, started, u in recs:
        here = folder == d_enc if cwd is None else cwd == d_real or (
            not home and cwd.startswith(d_real.rstrip("/") + "/"))
        for scope in ("all", "here") if here else ("all",):
            out[scope]["sessions"] += 1
            sources.sum_uses(out[scope], u)
        if out["since"] is None or started < out["since"]:
            out["since"] = started
    return out


def plugin_switch(st):
    """What o does to a plugin: True turns it off, False on, None does not
    switch it."""
    if st is None or st.mark in (MARK_READONLY, MARK_READONLY_OFF) or st.mark is UNKNOWN:
        return None
    current = st.configured if st.plugin.installed is False else st.effective
    if current is UNKNOWN or (not current and st.plugin.installed is False):
        return None
    return bool(current)


def node_switch(n):
    """What o does to an inventory node (as plugin_switch), or None."""
    if n is None or "o" not in n.actions:
        return None
    if isinstance(n.target, PluginState):
        return plugin_switch(n.target)
    if (n.kind == "server" and n.target is not None
            and mcp_switch_name(n.target) is not None) \
            or (n.kind == "skill" and isinstance(n.target, Skill)):
        return n.switch_on if isinstance(n.switch_on, bool) else None
    return None


def switch_id(n):
    """What o on node n switches: ("plugin" | "mcp" | "skill", key), or None."""
    if node_switch(n) is None:
        return None
    if isinstance(n.target, PluginState):
        return ("plugin", n.target.plugin.id)
    if n.kind == "server":
        return ("mcp", mcp_switch_name(n.target))
    return ("skill", skill_switch_key(n.target))


def switch_now(sid, d, scope=None):
    """What a switch_id is set to in d's files now (True = on), or None."""
    if not sid:
        return None
    kind, key = sid
    d = _norm(d)
    if kind == "mcp":
        off = sources.disabled_mcp_servers(d)
        return None if off is UNKNOWN or key is None else key not in off
    layers = sources.read_settings_layers(d)
    if kind == "skill":
        value, _ = _plain_override(key, layers, _is_home(d))
        return None if value is UNKNOWN else value not in SKILL_OVERRIDE_HIDDEN
    value = _layer_value(layers.get(scope), key) if scope else None
    return value if isinstance(value, bool) else None


def switchable_nodes(inv):
    """Every node of inv o can switch: the tree, then Inventory.plugins."""
    for n in _switch_nodes(getattr(inv, "nodes", None) or []):
        if node_switch(n) is not None:
            yield n
    for n in getattr(inv, "plugins", None) or []:
        if node_switch(n) is not None:
            yield n


def _switch_nodes(nodes):
    """Every node of the tree below nodes but the Needs attention group
    (its items are in their own groups)."""
    for n in nodes:
        if n.group == "attention" and n.kind == "group":
            continue
        yield n
        yield from _switch_nodes(n.children)


def _times(match, u):
    """Times a unit was used in uses u; match: ("skill", names) | ("mcp",
    tool-name prefix) | ("plugin", plugin name)."""
    kind, data = match
    if kind == "skill":
        return sum(u["skills"].get(n, 0) for n in data)
    if kind == "mcp":
        return u["mcp"].get(data, 0) if data else 0
    pre = sources.mcp_tool_prefix("plugin_%s_" % data)
    return (sum(n for k, n in u["skills"].items() if k.startswith(data + ":"))
            + sum(n for k, n in u["agents"].items() if k.startswith(data + ":"))
            + sum(n for k, n in u["mcp"].items() if k.startswith(pre)))


def _free_why(sw, measured):
    """Why a unit costs nothing at the start, in a few words."""
    if sw.on is False:
        st = sw.node.target if sw.kind == "plugin" else None
        return "off" if st is not None and st.mark == MARK_OFF else "off here"
    if not measured:
        return "not measured"
    if sw.kind == "mcp":
        if sw.at_start == 0 or sw.when_used == 0:
            return "no tools listed"
        return "its MCP server is not in /context here"
    if sw.kind == "skill":
        return "not in /context here"
    if sw.at_start == 0:
        return "nothing at start"
    st = sw.node.target
    p = st.plugin
    if p.installed is False:
        return "not installed"
    det = None
    if p.installed is True:
        found, det = sources._details_cached(*_details_args(p))
        det = det if found and det is not UNKNOWN else None
    if p.mcp_servers or (det is not None and sources._int(det.mcp_servers)):
        return "its MCP server is not in /context here"
    if isinstance(st.skills, list) and st.skills:
        return "not in /context here"
    if det is not None and sources._int(det.lsp_servers):
        return "LSP only"
    hooks = sources.plugin_hooks(p.install_path) if det is None and p.install_path else []
    if det is not None and sources._int(det.hooks) or isinstance(hooks, list) and hooks:
        return "hooks only"
    return "not in /context here"


def _suggest(sw, here, everywhere):
    """switches' suggestion for one unit (see model.Switch)."""
    if sw.on is not True or not isinstance(sw.used_all, int) \
            or not isinstance(sw.used_here, int):
        return ""
    if sw.used_all == 0 and everywhere:
        # Only plugins can be turned off for every folder (user scope).
        return "everywhere" if sw.kind == "plugin" else "here"
    if sw.used_here == 0 and sw.used_all > 0 and here:
        return "here"
    return ""


def switches(dir, inventory):
    """TOOLS -> Switches of dir: one Switch per unit o switches, each token
    counted once; rows with no tokens are in .free."""
    d = _norm(dir)
    c = getattr(getattr(inventory, "usage", None), "context", None)
    uses = tool_usage(d)
    units, match, plugins = {}, {}, set()

    def unit(key, kind, name, n, how):
        units[key] = Switch(key=key, kind=kind, name=name, at_start=sources._int(n.at_start),
                            when_used=sources._int(n.when_used), on=node_switch(n), node=n)
        match[key] = how

    for n in getattr(inventory, "plugins", None) or []:
        st = n.target
        if isinstance(st, PluginState) and "o" in n.actions \
                and "plugin:" + st.plugin.id not in units:
            unit("plugin:" + st.plugin.id, "plugin", st.plugin.name, n,
                 ("plugin", st.plugin.name))
            plugins.add(st.plugin.name)
    for n in _switch_nodes(getattr(inventory, "nodes", None) or []):
        if "o" not in n.actions:
            continue
        if n.kind == "server" and n.target is not None:
            name = mcp_switch_name(n.target)
            m = re.match(r"^plugin:([^:]+):", name or "")
            if name is None or (m and m.group(1) in plugins):
                continue    # a plugin's tokens and uses are its plugin's
            key, kind, how = "mcp:" + name, "mcp", ("mcp", mcp_row_prefix(n.target))
        elif n.kind == "skill" and isinstance(n.target, Skill):
            k = skill_switch_key(n.target)
            if k is None:
                continue
            key, kind, how = "skill:" + k, "skill", ("skill", skill_names(n.target))
        else:
            continue
        old = units.get(key)
        if old is None or (old.at_start is None and n.at_start is not None):
            unit(key, kind, n.name, n, how)   # the same switch twice: keep a number
    here_n, all_n = uses["here"]["sessions"], uses["all"]["sessions"]
    rows, free = [], []
    for sw in units.values():
        if uses["readable"]:
            sw.used_here = _times(match[sw.key], uses["here"])
            sw.used_all = _times(match[sw.key], uses["all"])
        else:
            sw.used_here = sw.used_all = UNKNOWN
        if not sw.at_start and not sw.when_used:
            sw.why_none = _free_why(sw, isinstance(c, ContextStart))
            free.append(sw)
        else:
            sw.suggestion = _suggest(sw, here_n >= SWITCH_MIN_SESSIONS,
                                     all_n >= SWITCH_MIN_SESSIONS)
            rows.append(sw)
    rows.sort(key=lambda s: (s.suggestion == "", s.at_start is None, -(s.at_start or 0),
                             -(s.when_used or 0), s.name.lower(), s.key))
    free.sort(key=lambda s: (s.name.lower(), s.key))
    return SwitchList(dir=d, project_name="~" if _is_home(d) else (
        os.path.basename(d.rstrip("/")) or d), sessions_here=here_n, sessions_all=all_n,
        since=uses["since"], rows=rows, free=free, skipped=uses["skipped"],
        readable=uses["readable"])
