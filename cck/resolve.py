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
import threading

from . import sources
from .model import (
    BUILTIN_SUFFIX, DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED, EVIDENCE_DESC,
    LATEST_CURRENT, LATEST_DIFFERENT, LATEST_OUTDATED, LAYER_ACCOUNT,
    LAYER_BUILTIN, LAYER_BUNDLED, LAYER_LOCAL, LAYER_PROJECT,
    LAYER_PROJECT_COMMANDS, LAYER_PROJECT_SKILLS, LAYER_SKILLS, LAYER_USER,
    LAYER_USER_COMMANDS, MARK_GLOBAL, MARK_MISSING, MARK_OFF, MARK_OFF_HERE,
    MARK_PROJECT, MARK_READONLY, MARK_READONLY_OFF, NA, NONE_RECORDED, SETTINGS_LAYERS,
    SKILL_OVERRIDE_HIDDEN, SRC_ABBR, SYNCED_SCOPE, SYNCED_SKILL_PREFIX, UNKNOWN, Bundled,
    ExpectedSkills, Explanation, LayerReason, NotCompared, Overview, Plugin,
    PluginState, SearchHit, Session, SessionDetail, Skill, SkillDiff, TreeNode,
    Usage, to_jsonable,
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
              LAYER_PROJECT_COMMANDS: "project commands directory (.claude/commands)"}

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
                                 VERDICT_UNEXPLAINED + "loaded, but no known source "
                                 "provides it (possibly a skill bundled with Claude Code).",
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
                             VERDICT_UNEXPLAINED + "loaded, but no known plugin %r "
                             "provides it." % prefix, ST_NO_SOURCE))
    return out


# Status column codes (at most 8 columns): the essence of a row's reason;
# the src column names the layer and "e" shows the whole sentence.
ST_NOT_YET = "not yet"        # + : on, but not loaded yet
ST_OVERRIDE = "override"      # skillOverrides hides it (off / user-invocable-only)
ST_PLUGIN_OFF = "plug off"    # - : its plugin is off here
ST_UNINSTALLED = "uninst"     # - : its plugin is not installed
ST_BUNDLED_OFF = "bndl off"   # - : disableBundledSkills is true
ST_UNSYNCED = "unsynced"      # - : no longer in synced skills
ST_NO_SOURCE = "no src"       # ? : no known source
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
    (ST_NO_SOURCE, "loaded, but no known source (?)"),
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
VERDICT_ADD = "appears after reload: "
VERDICT_REMOVE = "disappears after reload: "
VERDICT_UNEXPLAINED = "no known source: "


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
    return text + (" (%s)" % "; ".join(notes) if notes else "")


def _count(diffs):
    if diffs is UNKNOWN:
        return UNKNOWN
    c = {DIFF_ADD: 0, DIFF_REMOVE: 0, DIFF_UNEXPLAINED: 0}
    for d in diffs:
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
    detail.session.pending = _count(detail.diffs)
    exp = detail.expected
    if exp is not UNKNOWN and PLUGIN_LIST_UNKNOWN in exp.unknown_plugins:
        # Without the plugin list no plugin diff can be computed: the count
        # would read "none" although differences are unknown.
        detail.session.pending = UNKNOWN
    detail.tree = session_tree(detail, ctx)
    return detail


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


def session_tree(detail, ctx=None):
    """[TreeNode] for the session view, cck sessions and its JSON: every
    loaded, expected or hidden name once, under the group that controls it.
    ctx (from _expected) adds plugin marks, versions and override layers."""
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

    names = list(loaded) if loaded is not UNKNOWN else []
    names += [n for n in list(expected) + list(hidden) if n not in loaded_set]
    leaves, seen = [], set()
    for n in names:
        if n in seen:
            continue
        seen.add(n)
        leaves.append(_leaf(n, detail, ctx, known.get(n), expected, hidden, diffs,
                            skipped, listed, by_id))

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

    tree = []
    attention = [x for x in leaves if x.diff]
    if attention:
        tree.append(_container("group:attention", "group", "%s (%d)" % (
            ATTENTION, len(attention)), attention))
    ver = detail.session.version   # the session's own, even if another exe was searched
    if not isinstance(ver, str):
        ver = next((b.version for b in bundled.values() if isinstance(b.version, str)), None)
    ver = ver if isinstance(ver, str) else "(version unknown)"
    tree.append(_container("group:bundled", "group", "Bundled with Claude Code " + ver,
                           bndl, short="Bundled (CC %s)" % ver, src=LAYER_BUNDLED))
    if plugins:
        nodes = [_plugin_node(pid, kids, by_id.get(pid)) for pid, kids in plugins.items()]
        nodes.sort(key=lambda x: x.title.lower())
        tree.append(_container("group:plugins", "group", "Plugins", nodes))
    if dirs:
        nodes = [_container("dir:" + layer, "dir", _dir_path(layer, detail.session.cwd),
                            dirs[layer], src=layer) for layer in DIR_LAYERS if layer in dirs]
        tree.append(_container("group:yours", "group", "Your skills & commands", nodes,
                               short="Your skills & cmds"))
    if other:
        tree.append(_container("group:other", "group", "Other (no known home)", other))
    return tree


def _container(key, kind, title, children, short="", src=None, **kw):
    """A group, plugin or directory node; skills that need attention come
    first, in DIFF_ORDER, then the rest by name."""
    if children and children[0].kind == "skill":
        children = sorted(children, key=lambda x: (
            DIFF_ORDER.index(x.diff) if x.diff else len(DIFF_ORDER), x.title))
    leaves = _leaves(children)
    return TreeNode(key=key, kind=kind, title=title, short=short, src=src,
                    children=children, loaded=sum(x.act == "yes" for x in leaves),
                    expected=sum(x.exp != "no" for x in leaves), **kw)


def _leaves(nodes):
    out = []
    for x in nodes:
        out += [x] if x.kind == "skill" else _leaves(x.children)
    return out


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
        s = Session(session_id=sid, short_id=sid[:8], cwd=cwd,
                    name=_get(a, "name", _get(f, "name", UNKNOWN)), kind=kind,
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
        out.append(s)
    return out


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


def _age_days(iso):
    """Whole days since an ISO time, or None."""
    if not isinstance(iso, str):
        return None
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return max(0, (_now() - t).days)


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
    return {n: (Bundled(name=n, evidence=found[n], version=ver, exe=exe,
                        session_version=ran), descs.get(n, ""))
            for n in want if found.get(n)}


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
    """Compact "+1P -1x" for plugins that project or local settings turn on
    ([P]) or off ([x]) in a directory; "" when it matches user settings;
    "settings unk" if a settings file cannot be read. Uses only the settings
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
    p_count = x_count = 0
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
                x_count += eff is False
                p_count += eff is True and user is False
            continue
        if isinstance(recs, dict) and pid not in recs:
            continue   # not installed: counted apart ("not installed") in the summary
        # In ~ the project layer is the user file, so deciding as for any
        # other directory compares local with user ([P] / [x] here).
        mark, _, _ = _decide_mark(pid, layers, False, plugin)
        if mark is UNKNOWN:
            return "settings unk"
        p_count += mark == MARK_PROJECT
        x_count += mark == MARK_OFF_HERE
    parts = (["+%dP" % p_count] if p_count else []) + (["-%dx" % x_count] if x_count else [])
    return " ".join(parts)


def overview(dir, with_tokens=True):
    """Overview of a directory. Without tokens, no "plugin details" call
    runs except for built-in plugins (their skill lists); the TUI fills the
    tok column later from cached_tokens."""
    d = _norm(dir)
    states, _, home, list_ok = _states(d, with_tokens=with_tokens)
    return Overview(dir=d, is_home=home, states=states,
                    summary=_summary(states, home, list_ok), plugin_list_ok=list_ok)
