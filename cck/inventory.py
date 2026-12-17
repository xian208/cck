"""The right pane's drill-down tree (kind -> owner -> item) of a project or a
session (resolve.inventory), built only from what resolve and the size-only
transcript readers computed. Read-only.

State words join the setting and, in a session, what it has: "on, loaded",
"off here, still loaded: restart"; never a bare "unk".
"""

import datetime
import os
import re

from . import model, remote, resolve, sources
from .model import SKILL_OVERRIDE_HIDDEN, UNKNOWN, ContextStart, Inventory, Node
from .sources import _plural

ATTENTION = "Needs attention"
GROUPS = (  # id, name; Conversation is in session mode only
    ("attention", ATTENTION), ("mcp", "MCP servers"), ("skills", "Skills"),
    ("agents", "Agents"), ("claude-md", "CLAUDE.md"), ("system", "System"),
    ("hooks", "Hooks"), ("conversation", "Conversation"))
GROUP_NAME = dict(GROUPS)
COUNTED = ("mcp", "skills", "agents", "claude-md", "system")   # groups with a total
BUFFER = "Autocompact buffer"
INJECTIONS = "Hook injections"

# An MCP server of a session that restarted after its record (Session.relisting).
RELISTING_STATE = "restarted: checked after its next message"
# The session tree's not-compared status codes in words.
NC_WHY = {
    resolve.ST_DEFERRED: "session kind or version",
    resolve.ST_OLD_CC: "old Claude Code",
    resolve.ST_OVERRIDE_UNK: "skillOverrides unreadable",
    resolve.ST_BUNDLED_UNK: "bundled setting unreadable",
    resolve.ST_SOURCE_UNK: "source unreadable",
    resolve.ST_PLUGIN_UNK: "plugin state not known",
    resolve.ST_UNLISTED: "plugin lists no such name",
    resolve.ST_LIST_UNK: "plugin list failed",
    resolve.ST_OVERRIDE_IGNORED: "skillOverrides not applied",
}
# Why a restart drops a skill.
DROP_WHY = {
    resolve.ST_PLUGIN_OFF: "off here", resolve.ST_UNINSTALLED: "not installed",
    resolve.ST_BUNDLED_OFF: "turned off", resolve.ST_UNSYNCED: "no longer synced",
}
UNREADABLE = ("on/off not known: settings unreadable", "?")
MARK_STATE = {   # (words, narrow words)
    model.MARK_GLOBAL: ("on", "on"), model.MARK_PROJECT: ("on here", "on here"),
    model.MARK_OFF_HERE: ("off here", "off here"), model.MARK_OFF: ("off", "off"),
    model.MARK_READONLY: ("on, read-only", "on"),
    model.MARK_READONLY_OFF: ("off, read-only", "off"),
    model.MARK_MISSING: ("not installed", "missing"),
}
LAYER_WORD = {model.LAYER_USER: "user settings", model.LAYER_PROJECT: "project settings",
              model.LAYER_LOCAL: "local settings", model.LAYER_ACCOUNT: "account sync"}
# Skill sources /context names (real 2.1.34x and the 2.1.339 test shapes).
CTX_SOURCE = {"built-in": "bundled", "bundled": "bundled", "user": model.LAYER_SKILLS,
              "userSettings": model.LAYER_SKILLS, "project": model.LAYER_PROJECT_SKILLS,
              "projectSettings": model.LAYER_PROJECT_SKILLS, "synced": "synced",
              "syncedSkills": "synced", "plugin": "plugin"}
DIR_NAMES = {model.LAYER_SKILLS: "~/.claude/skills",
             model.LAYER_PROJECT_SKILLS: ".claude/skills",
             model.LAYER_USER_COMMANDS: "~/.claude/commands",
             model.LAYER_PROJECT_COMMANDS: ".claude/commands",
             model.LAYER_USER_AGENTS: "~/.claude/agents",
             model.LAYER_PROJECT_AGENTS: ".claude/agents"}
TOKEN_STATE = {"loaded": "loaded", "not loaded": "not in this session",
               "not recorded": "not compared: no record",
               "split unknown": "not split: totals only",
               "inferred at start": "at start (inferred)", "no tools": "no tools listed",
               "partly at start": "partly at start"}
ROW_STATE = {"loaded": "loaded", "not loaded": "on, not in this session"}
OVERRIDE_STATE = {"off": ("off: skillOverrides", "off"),
                  "user-invocable-only": ("only by /name: skillOverrides", "/name only"),
                  "name-only": ("on, name only: skillOverrides", "name only")}
INJECT_EVENTS = ("SessionStart", "UserPromptSubmit")   # their hook output is in context
CONV_TOP = 20           # rows of Largest tool results
CONV_SHARE_TODO = "{share}"   # replaced by _add_up
CONV_DID = 16           # characters of what a turn did, in its name (then "2 more")
SIDECHAIN_TEXT = ("Subagents (the Agent tool) run in their own context: their records are "
                  "not counted here.")


# ---------------------------------------------------------------- helpers

def _k(n):
    return resolve.fmt_k(n) if sources._int(n) is not None else "?"


def _fmt(n):
    return "{:,}".format(n) if sources._int(n) is not None else "not recorded"


def _token_state(state):
    return TOKEN_STATE.get(state, state or "")


def label(n):
    """The name column: a group gets its count ("MCP servers (8)")."""
    if n.label:
        return n.label
    if n.kind == "group" and n.children:
        return "%s (%d)" % (n.name, len(n.children))
    return n.name


def sort_nodes(nodes, top=False):
    """Needs attention first, then most tokens, then name (synced skills: by source,
    then name)."""
    seen = set()   # the attention group shares its children with the others

    def walk(ns, pin):
        if not pin and ns and ns[0].group == "conversation":
            return
        ns.sort(key=lambda n: (not (pin and n.group == "attention" and n.kind == "group"),
                               n.tokens is None, -(n.tokens or 0), -(n.when_used or 0),
                               n.name.lower(), n.key))
        if any(n.source for n in ns):   # synced skills: uploaded by you first
            ns.sort(key=lambda n: (source_rank(n), n.name.lower(), n.key))
        for n in ns:
            if id(n) not in seen:
                seen.add(id(n))
                walk(n.children, False)
    walk(nodes, top)
    return nodes


def _from_row(r, key, kind, group, name=None, actions=("e",)):
    """A Node with a TokenRow's numbers (when_used stays out of totals)."""
    if r is None:
        return Node(key=key, name=name or key, kind=kind, group=group, actions=actions)
    at = sources._int(r.at_start)
    return Node(key=key, name=name or r.item, kind=kind, group=group, tokens=at,
                estimate=bool(r.estimate), at_start=at, when_used=sources._int(r.when_used), ref=r,
                detail=r.detail or "", actions=actions)


def _sum_node(key, name, kind, group, children, **kw):
    """A Node summing its children's numbers (reserved ones left out)."""
    kids = [c for c in children if not c.reserved]
    tok, at, used = ([getattr(c, a) for c in kids if getattr(c, a) is not None]
                     for a in ("tokens", "at_start", "when_used"))
    return Node(key=key, name=name, kind=kind, group=group, children=children,
                tokens=sum(tok) if tok else None,
                estimate=any(c.estimate for c in kids if c.tokens is not None),
                at_start=sum(at) if at else None, when_used=sum(used) if used else None, **kw)


def _group(gid, children, **kw):
    return _sum_node(gid, GROUP_NAME[gid], "group", gid, children, **kw)


def _take(r, used):
    """r, marked as used (by id) when not None."""
    if r is not None:
        used.add(id(r))
    return r


# ---------------------------------------------------------------- inputs

def session_from_id(session_id):
    """(Session, folder) of a session id, id prefix or name, or (None, why)."""
    t, why = resolve.find_session(session_id)
    if t is None:
        return None, why
    s = resolve.transcript_session(t)
    if not s.cwd or not os.path.isdir(s.cwd):
        return None, "the folder of session %s is gone" % resolve.session_display(s)
    if not isinstance(s.version, str):
        s.version = sources.transcript_version(t)
    return s, s.cwd


def build(dir, ctx, session=None, *, states=None, expected=None, detail=None,
          usage=None, parts=None, mcp=None, hooks=None, now=None, conv=None, remote=None):
    """Inventory of folder dir or of session in it; None arguments are computed.
    remote: (session, entry, previous) of a running remote-control session in dir."""
    d = resolve._norm(dir)
    if isinstance(session, model.SessionDetail):
        detail, session = session, session.session
    smode = session is not None
    transcript = session.transcript if smode else None
    sid = session.session_id if smode else None
    c = ctx if isinstance(ctx, ContextStart) else None
    if states is None:
        states = resolve.overview(d, with_tokens=False).states
    if smode and detail is None:
        detail = resolve.session_diff(session)
    if usage is None:
        if smode or remote is None:
            if smode and parts is None:
                parts = resolve.session_token_parts(transcript)
            usage = resolve.token_usage(d, ctx, sid, parts if smode else None)
            usage.transcript = transcript
        if remote is not None:
            usage = resolve.remote_token_usage(d, ctx, *remote, base=usage)
    if mcp is None:
        mcp = resolve.mcp_table(d, transcript=transcript or None, states=states)
    mcp = resolve.mcp_with_context(mcp, c) if c is not None else mcp
    if hooks is None:
        hooks = resolve.hook_table(d, transcript=transcript or "" if smode else None,
                                   states=states)
    injections = hook_runs = None
    if smode:
        injections, hook_runs = sources.hook_scan(transcript) if transcript else (
            UNKNOWN, UNKNOWN)
        if conv is None:
            conv = sources.conversation(transcript) if transcript else UNKNOWN
        if now is None and transcript:
            now = sources.context_now(transcript)
    elif expected is None:
        expected = resolve.expected_skills(d)

    mode = "remote" if isinstance(usage, model.TokenUsage) and usage.mode == "remote" else (
        "session" if smode else "project")
    live = mode == "session"
    inv = Inventory(mode=mode, dir=d, name=resolve.session_display(session) if smode else d,
                    session_id=sid, transcript=transcript, usage=usage,
                    notes=list(getattr(usage, "notes", []) or []))
    _measure(inv, c, ctx, smode, now)
    if live:
        _session_limit(inv, c, conv)
    rows = list(getattr(usage, "rows", []) or [])
    system = _system(c, rows, smode, injections, hooks)
    groups = [g for g in (
        _mcp(rows, mcp, d, smode, mode, c, bool(smode and getattr(session, "relisting",
                                                                    False))),
        _skills(rows, d, smode, detail, expected, states, c),
        _agents(rows, d, smode, detail, states),
        _claude_md(rows),
        system,
        _hooks(hooks, smode, system, hook_runs),
        _conversation(conv, inv) if live else None) if g is not None]
    # Plugins span Skills, Agents and MCP servers: no group of their own
    # (TOOLS -> Switches lists them).
    inv.plugins = _plugins(states, c, smode, _session_plugins(detail) if smode else {},
                           detail.plugin_loads if smode else {})
    _add_up(inv, groups, live)
    _when_used_notes(groups)
    extra = [_version_node(session)] if live else []
    attention = _attention(groups, [x for x in extra if x is not None] +
                           [n for n in inv.plugins if n.attention])
    if attention is not None:
        groups.insert(0, attention)
    inv.nodes = sort_nodes(groups, top=True)
    inv.relisting = bool(smode and getattr(session, "relisting", False))
    inv.headline, inv.warn = _headline(inv, attention, smode)
    inv.headline_forms = [attention_text(attention.children, short=k) for k in (1, 2)] \
        if attention is not None else []
    if getattr(usage, "remote", None) is not None:
        # What p could save; a session's own attention (a restart) stays its point.
        head = _remote_headline(inv)
        if head is not None and (attention is None or (head[1] and mode == "remote")):
            inv.headline, inv.warn, inv.headline_forms = head
    return inv


def _measure(inv, c, ctx, smode, now):
    if c is not None:
        inv.max = c.max
    if not smode:
        inv.used_when = "at start"
        if c is not None:
            inv.used = c.total
        elif ctx is model.NOT_TRUSTED:
            inv.used_why = model.NOT_TRUSTED.text
        else:
            inv.used_why = "not measured: /context failed, timed out or is still running"
        return
    inv.used_when = "now"
    if isinstance(now, dict) and sources._int(now.get("tokens")) is not None:
        inv.used = now["tokens"]
        if now.get("compacted"):
            inv.notes.append("Context now: right after a compaction (its recorded size); "
                             "no reply since.")
    elif now is UNKNOWN:
        inv.used_why = "not read: the transcript cannot be read"
    elif isinstance(now, dict):
        inv.used_why = "not recorded: the last compaction has no size"
    else:
        inv.used_why = "not recorded: no reply in this session yet"
    if c is None:
        why = model.NOT_TRUSTED.text if ctx is model.NOT_TRUSTED else "not measured"
        inv.notes.append("Context limit: %s (it comes from /context in the folder)." % why)


def _model_base(model):
    return model.split("[", 1)[0] if isinstance(model, str) else None


def _session_limit(inv, c, conv):
    """The session's window: the folder's if it used that model and stayed within it."""
    if c is None or not isinstance(conv, dict) or not conv.get("turns"):
        return
    turns = conv["turns"]
    last = turns[-1].get("model")
    if last and c.model and _model_base(last) != _model_base(c.model):
        inv.max = None
        inv.max_why = "the session uses another model"
        inv.notes.append("Context limit: not known. The session's last reply used %s; "
                         "/context in this folder measured %s (%s), so its window does not "
                         "tell this session's." % (last, c.model, _k(c.max)))
        return
    peak = max([t["tokens"] for t in turns if isinstance(t.get("tokens"), int)] +
               [x["pre"] for x in conv.get("compacts") or [] if isinstance(x.get("pre"), int)],
               default=0)
    if c.max and peak > c.max:
        inv.max = None
        inv.max_why = "the session went past %s" % _k(c.max)
        inv.notes.append("Context limit: not known. The session reached %s tokens, more than "
                         "the %s window /context measured in this folder, so it ran with a "
                         "larger window (e.g. 1M); transcripts do not record which." % (
                             _fmt(peak), _k(c.max)))
        return
    # Claude Code compacts on its own about one buffer short of the window: much
    # earlier means the session runs with a smaller window than /context says now.
    autos = [x["pre"] for x in conv.get("compacts") or []
             if x.get("trigger") == "auto" and isinstance(x.get("pre"), int)]
    buf = resolve.context_category(c, BUFFER)
    buf = buf[0] if buf is not None and sources._int(buf[0]) is not None else 0
    if c.max and autos and max(autos) + buf < 0.9 * c.max:
        inv.max = None
        inv.max_why = "it compacted at %s, early for %s" % (_k(max(autos)), _k(c.max))
        inv.notes.append(
            "Context limit: not known. /context in this folder now gives %s, but the session "
            "compacted on its own at %s tokens, which Claude Code does about %s before the "
            "end of the window: it started with a smaller window (about %s). Claude Code "
            "picks the window when a session starts, and the folder's settings can change "
            "it (2.1.339 gave 1M with no MCP servers on, 400K with some)." % (
                _k(c.max), _k(max(autos)), _k(buf), _k(max(autos) + buf)))
        return
    inv.notes.append("Context limit: /context in this folder now, with the model of the "
                     "session's last reply (%s). Claude Code picks the window when a session "
                     "starts and the folder's settings can change it, so a session started "
                     "before a settings change may have another." % (last or c.model))


def _when_used_notes(nodes, seen=None):
    """Put what loads only when used in the note ("1.2k when used")."""
    seen = set() if seen is None else seen
    for n in nodes:
        if id(n) in seen:
            continue
        seen.add(id(n))
        if sources._int(n.when_used) and "when used" not in n.note and "when used" not in n.state:
            words = "%s%s when used" % (_k(n.when_used), " more" if n.tokens is not None else "")
            n.note = words + ("; " + n.note if n.note else "")
        _when_used_notes(n.children, seen)


def _add_up(inv, groups, session):
    """Make the top-level totals add up to line 2."""
    counted = [g for g in groups if g.group in COUNTED and g.tokens is not None]
    rest = sum(g.tokens for g in counted)
    conv = next((g for g in groups if g.group == "conversation"), None)
    if session and conv is not None and conv.kind == "group" and conv.children:
        if isinstance(inv.used, int) and counted:
            conv.tokens = max(0, inv.used - rest)
            conv.estimate = any(g.estimate for g in counted)
            conv.note = "the rest: %s minus %s in the other groups" % (_k(inv.used),
                                                                      _k(rest))
            share = ("Tokens: the rest of the context now (%s) after the other groups (%s), "
                     "so the groups add up to the total on line 2. It is not measured on "
                     "its own: the other groups are a new session's numbers, so what this "
                     "session added since its start (tools it looked up, a remote-control's "
                     "own prompt) is counted here, and Claude Code's /context in the "
                     "session shows a smaller Messages." % (_fmt(inv.used), _fmt(rest)))
        else:
            conv.tokens = None
            conv.note = "start size not measured"
            share = ("Tokens: not known (the other groups were not measured, so the "
                     "conversation's share of the context now cannot be told).")
        conv.detail = conv.detail.replace(CONV_SHARE_TODO, share)
        return
    if not isinstance(inv.used, int) or not counted or rest == inv.used:
        return
    if rest < inv.used:
        inv.notes.append("The groups add up to %s of the %s tokens on line 2; the other "
                         "%s are in no group (for example /context's own message)." % (
                             _fmt(rest), _fmt(inv.used), _fmt(inv.used - rest)))
    else:
        inv.notes.append("The groups add up to %s, more than the %s tokens on line 2: "
                         "some numbers are estimated from characters." % (
                             _fmt(rest), _fmt(inv.used)))


# ---------------------------------------------------------------- System

def _system(c, rows, smode, injections, hooks):
    kids = []
    for r in rows:
        if r.kind != "system":
            continue
        n = _from_row(r, "system/" + r.item, "system", "system", actions=())
        if r.item == "System tools" and n.when_used is not None:
            n.state, n.state_short = "at start, rest when used", "partly"
            n.note = "%s more when used" % _k(n.when_used)
        elif r.state in ("at start", "loaded"):
            n.state = "in context" if smode else "at start"
        else:
            n.state = r.state or "at start"
        kids.append(n)
    buf = resolve.context_category(c, BUFFER) if c is not None else None
    if buf is not None:
        kids.append(Node(
            key="system/" + BUFFER, name=BUFFER, kind="buffer", group="system",
            tokens=sources._int(buf[0]), at_start=sources._int(buf[0]), reserved=True,
            state="reserved", note="kept free for compaction",
            detail="Claude Code keeps this much of the context window free so it can "
                   "compact the conversation before the window is full. It holds no "
                   "content, but it is not usable either (from /context).",
            ref={"category": BUFFER, "tokens": buf[0]}))
    kids += _injection_nodes(smode, injections, hooks)
    if not kids:
        return None
    return _group("system", kids, state="always in context" if smode else "at start",
                  state_short="always" if smode else "",
                  note="plus %s reserved" % _k(buf[0]) if buf is not None else "",
                  detail="Claude Code's own prompt and tools, the instructions MCP "
                         "servers send, the space kept free for compaction and what "
                         "hooks add. The reserved space is not in the total.")


def _owner_name(item, hooks, by_command=False):
    """Who sent a hook injection: the matching hook's origin, else its plugin."""
    cmd = item.get("command")
    for h, *_ in hooks if isinstance(hooks, list) else []:
        if cmd and h.command == cmd and h.event == item.get("event"):
            return h.origin
    owner = item.get("owner")
    if by_command or not isinstance(owner, str):
        return None
    name, _, mkt = owner.partition("@")
    return "account plugin" if mkt == "claude_ai" or name.startswith("plugin_") else name


def _injection_nodes(smode, injections, hooks):
    base = dict(key="system/" + INJECTIONS, name=INJECTIONS, kind="injection",
                group="system")
    if not smode:
        return [Node(
            state="not measured: hooks off", state_short="hooks off",
            note="/context runs with hooks off",
            detail="cck runs /context with hooks turned off, so what hooks add to a new "
                   "session is not in these numbers. Select a session to see what its "
                   "hooks added (from its transcript).", **base)]
    if not isinstance(injections, dict):
        return [Node(state="not read: transcript unreadable", state_short="not read",
                     detail="The session's transcript cannot be read, so what its hooks "
                            "added is not known.", **base)]
    last = injections.get("compacts", 0)
    items = injections.get("items") or []
    # A plugin's hook is recorded with its command once and as "command hook
    # 3" another time: name every record of its hookKinds id the same.
    by_id = {}
    for it in items:
        name = _owner_name(it, hooks, by_command=True)
        if name and it.get("owner"):
            by_id.setdefault(it["owner"], name)
    agg = {}
    for it in items:
        owner = by_id.get(it.get("owner")) or _owner_name(it, hooks)
        a = agg.setdefault((it.get("event") or "hook", owner), {
            "now": 0, "all": 0, "runs": 0, "runs_now": 0, "commands": set()})
        a["all"] += it["chars"]
        a["runs"] += 1
        if it.get("command"):
            a["commands"].add(it["command"])
        if it.get("segment") == last:
            a["now"] += it["chars"]
            a["runs_now"] += 1
    out = []
    for (event, owner), a in agg.items():
        est = resolve.estimate_tokens(a["now"]) if a["now"] else None
        start = event == "SessionStart"
        of = " of %s" % owner if owner else ""
        n = Node(key="system/hook:%s:%s" % (event, owner or ""),
                 name="%s hook%s" % (event, " (%s)" % owner if owner else ""),
                 kind="injection", group="system", tokens=est, estimate=est is not None,
                 at_start=est if start else None, when_used=None if start else est,
                 ref={"event": event, "owner": owner, "chars_now": a["now"],
                      "chars_all": a["all"], "runs": a["runs"],
                      "commands": sorted(a["commands"])})
        if a["now"]:
            n.state = "in context"
            n.note = "added %s" % _plural(a["runs_now"], "time")
            n.detail = ("What %s hooks%s added to this session's context, %s characters "
                        "since the last compaction (%s; tokens estimated at about %.0f "
                        "characters each). The text itself is not shown." % (
                            event, of, "{:,}".format(a["now"]),
                            _plural(a["runs_now"], "time"), resolve.CHARS_PER_TOKEN))
        else:
            n.state, n.state_short = "compacted away", "compacted"
            n.note = "added %s before a compaction" % _plural(a["runs"], "time")
            n.detail = ("%s hooks%s added %s characters before the last compaction; "
                        "the compaction summary replaced it." % (
                            event, of, "{:,}".format(a["all"])))
        if not owner:
            n.detail += " The transcript does not say which hook sent it."
        out.append(n)
    return out


# ---------------------------------------------------------------- MCP

def _origin_text(origin):
    if not isinstance(origin, str):
        return "settings file unreadable"
    return origin.replace("approval unk", "approval not readable")


def _mcp(rows, mcp, d, smode, mode, c=None, relisting=False):
    servers = [r for r in rows if r.kind == "MCP"]
    by_pre = {}
    for r in servers:
        by_pre.setdefault(sources.mcp_tool_prefix(r.item), r)
    off = sources.disabled_mcp_servers(d)
    kids, used = [], set()
    for row in mcp if isinstance(mcp, list) else []:
        name, switch = row[0], resolve.mcp_switch_name(row)
        pre = resolve.mcp_row_prefix(row)
        tok = by_pre.get(pre) if pre else None
        if tok is None and isinstance(name, str):
            tok = next((r for r in servers if r.item in (name, switch)), None)
        _take(tok, used)
        shown = name if isinstance(name, str) else "unreadable entry (%s)" % _origin_text(
            row[1])
        n = _from_row(tok, "mcp/" + shown, "server", "mcp", name=shown,
                      actions=("o", "O", "e") if switch is not None else ("e",))
        n.target = row
        is_off = None if switch is None else (UNKNOWN if off is UNKNOWN else switch in off)
        _mcp_state(n, row, tok, is_off, smode, mode, relisting)
        n.switch_on = (not is_off) if isinstance(is_off, bool) else None
        n.children = _tools(tok, n.key)
        kids.append(n)
    for tok in servers:
        if id(tok) in used:
            continue
        name, plugin = _server_name(tok.item)
        n = _from_row(tok, "mcp/" + tok.item, "server", "mcp", name=name)
        _mcp_state(n, None, tok, None, smode, mode, relisting)
        if plugin and "plugin" not in n.note:
            n.note = "plugin %s%s" % (plugin, "; " + n.note if n.note else "")
        n.children = _tools(tok, n.key)
        kids.append(n)
    if not kids:
        return None
    on = sum(1 for k in kids if k.state.startswith("on"))
    offn = sum(1 for k in kids if k.state.startswith("off here"))
    parts = (["%d on" % on] if on else []) + (["%d off here" % offn] if offn else [])
    if smode:
        loaded = sum(1 for k in kids if _has(k))
        parts = ["%d loaded" % loaded] + parts[1:] if loaded else parts
    g = _group("mcp", kids, state=", ".join(parts) or _plural(len(kids), "server"),
               detail="MCP servers for this folder and their tools. Tokens: the tools in "
                      "the context from the start; deferred tools (only their names until "
                      "Claude looks them up) are shown as \"when used\" and not added.")
    cat = resolve.context_category(c, "MCP tools") if c is not None else None
    if g.tokens is None and cat is not None and sources._int(cat[0]) is not None:
        # /context did not split them by server: the group has the total.
        g.tokens = g.at_start = cat[0]
        g.note = "at start, not split by server"
    return g


def _server_name(item):
    """(name, plugin or None) of a tool prefix: "plugin_design_asana" -> ("asana", "design")."""
    if not isinstance(item, str):
        return "?", None
    if item.startswith("plugin_") and item.count("_") >= 2:
        plugin, server = item[len("plugin_"):].rsplit("_", 1)
        return server, plugin
    if item.startswith("claude_ai_"):
        return "claude.ai " + item[len("claude_ai_"):].replace("_", " "), None
    return item, None


def _tools(tok, key):
    out = []
    for t in tok.children if tok is not None else []:
        n = _from_row(t, "%s/%s" % (key, t.item), "tool", "mcp")
        n.state = _token_state(t.state)
        out.append(n)
    return out


MCP_LAST_TEXT = {
    "loaded": "loaded in its newest session here",
    "pending": "pending in its newest session here (connecting or waiting for a login)",
}


def _mcp_state(n, row, tok, is_off, smode, mode, relisting=False):
    """relisting: the session restarted after its record (see Session.relisting),
    so what it has is not known yet."""
    actual, origin = (row[3], row[1]) if row is not None else (None, None)
    notes = [_origin_text(origin)] if isinstance(origin, str) else []
    warns = []
    if row is not None and isinstance(row[2], str) and row[2].startswith("needs auth"):
        notes.append("needs sign-in")
        warns.append("needs a login (%s)" % row[2][len("needs auth ("):-1])
    if row is not None and row[0] is UNKNOWN:
        warns.append("%s could not be read" % _origin_text(origin))
    if actual == "failed" and not smode:
        warns.append("failed to connect last session")
    if isinstance(origin, str) and origin.endswith("not approved"):
        warns.append("not approved: Claude Code asks before using it")
    n.warn = "; ".join(warns)
    if row is not None and not smode and actual != "failed":
        n.facts.append(MCP_LAST_TEXT.get(actual, "not recorded in its newest session here"))
    setting = "off here" if is_off is True else (
        "on/off not readable" if is_off is UNKNOWN else "on")
    if isinstance(origin, str) and origin.endswith("not approved"):
        setting = "not approved"
    loaded = (tok is not None and tok.loaded is True) or actual == "loaded"
    gone = tok is not None and tok.loaded is False and actual != "loaded"
    if tok is not None and row is None and (mode == "remote" or tok.by_remote):
        # what remote-control adds (also in a session it started): its own state
        n.state = _token_state(tok.state)
    elif not smode:
        n.state = setting
        if tok is not None and tok.state in ("pending", "failed", "no tools"):
            notes.append("no tools listed by /context (%s)" % tok.state)
        elif tok is None and setting == "on":
            notes.append("not in /context")
    elif relisting:
        n.state, n.state_short = setting + ", " + RELISTING_STATE, setting + ", ?"
    elif actual == "failed":
        n.state, n.state_short = setting + ", failed to start", "failed"
        if setting == "on":
            n.attention = "it failed to start in this session"
    elif actual == "pending":
        n.state, n.state_short = setting + ", still connecting", "pending"
    elif loaded and setting == "off here":
        n.state, n.state_short = "off here, still loaded: restart", "restart"
        n.attention = "turned off here, but this session still has it (a restart drops it)"
    elif loaded:
        n.state, n.state_short = setting + ", loaded", setting
    elif gone and setting == "on":
        n.state, n.state_short = "on, not loaded: restart", "restart"
        n.attention = "on here, but this session does not have it (a restart adds it)"
    elif gone:
        n.state = setting + ", not loaded"
    else:
        n.state, n.state_short = setting + ", not compared: no record", setting + ", ?"
    n.note = "; ".join(notes)


# ---------------------------------------------------------------- skills

# A loaded skill found only in another Claude Code version's program file.
BUILT_IN_ELSEWHERE = ("built in (Claude Code), loaded", "built in")
ELSEWHERE_NOTE = "found in another version's program file"
# A loaded skill cck cannot place: said plainly, not a call to action.
NOT_FOUND = resolve.NOT_FOUND_TITLE
NOT_FOUND_STATE = ("loaded, source not found", "not found")
NOT_FOUND_KEYS = ("source not found: no plugin, skill folder or Claude Code version cck "
                  "examined has it; a restart does not change that",
                  "source not found: no plugin, skill folder or Claude Code version has it",
                  "source not found: a restart does not change it", "source not found")
NOT_FOUND_DETAIL = ("This session has it, but cck found no source for it: no installed "
                    "plugin or skill folder provides it, and the program file of no "
                    "Claude Code version cck has examined contains it. A restart does "
                    "not change that, so there is nothing to do about it.")
BUNDLED = "Bundled with Claude Code"
SYNCED = ("plugin:" + model.SYNCED_SKILL_PREFIX, model.SYNCED_SKILL_PREFIX)   # owner key, name


def _match_row(name, rows):
    return next((r for r in rows if r.item == name or resolve._same_skill(r.item, name)),
                None)


def _owner_of_ctx(r, c, by_name):
    """(owner key, name, PluginState | None) of a /context skill row."""
    info = next((s for s in (c.skills if c else []) if s["name"] == r.item), {})
    src = CTX_SOURCE.get(info.get("source"))
    plugin = info.get("plugin")
    if not plugin and ":" in r.item and src in ("plugin", "synced"):
        plugin = r.item.split(":", 1)[0]
    if plugin and plugin in by_name:
        st = by_name[plugin]
        return "plugin:" + st.plugin.id, st.plugin.name, st
    if src == "synced":
        return SYNCED + (None,)
    if src == "bundled":
        return "bundled", BUNDLED, None
    if src in DIR_NAMES:
        return "dir:" + src, DIR_NAMES[src], None
    if plugin:
        return "plugin:" + plugin, plugin, None
    return "other", NOT_FOUND, None


def _skill_state(leaf, agent=False):
    """(state, short, attention) of a session tree leaf."""
    redo = "reload" if agent else "restart"
    by = "/reload-plugins or a restart" if agent else "a restart"
    act = {"yes": "loaded", "no": "not loaded"}.get(leaf.act, "not recorded")
    if leaf.diff == model.DIFF_ADD:
        return ("on, not loaded: %s" % redo, redo,
                "on here, but this session does not have it (%s adds it)" % by)
    if leaf.diff == model.DIFF_REMOVE:
        why = DROP_WHY.get(leaf.status, "off")
        return ("%s, still loaded: %s" % (why, redo), redo,
                "%s, but this session still has it (%s drops it)" % (why, by))
    if leaf.diff == model.DIFF_UNEXPLAINED:
        # A restart does not change it: not in Needs attention.
        return NOT_FOUND_STATE + ("",)
    if leaf.diff == resolve.DIFF_NOT_COMPARED:
        return ("%s, not compared: %s" % (act, NC_WHY.get(leaf.status, "source not known")),
                act if leaf.act != "unk" else "?", "")
    if leaf.status == resolve.ST_OVERRIDE:
        return "off: skillOverrides", "off", ""
    if leaf.act == "unk":
        return "on, not compared: no %s listing" % ("agent" if agent else "skill"), "?", ""
    return ("on, %s" % act if leaf.exp == "yes" else act), act, ""


SKILL_LABEL_TEXT = {   # label: (needs doing, its text from the value)
    resolve.LABEL_IGNORED: (True, lambda v: (
        "ignored: skillOverrides %r has no effect on plugin skills" % v)),
    resolve.LABEL_BUNDLED_UNKNOWN: (True, lambda v: (
        "load state unknown: disableBundledSkills is unreadable")),
    resolve.LABEL_BUNDLED_OFF: (False, lambda v: (
        "off: disableBundledSkills is true in %s" % resolve.LAYER_TEXT.get(v, v))),
    resolve.LABEL_OVERRIDE: (False, lambda v: "skillOverrides: %s" % v),
    resolve.LABEL_SHADOWED: (True, lambda v: (
        "not loaded: a %s of the same name takes precedence" % resolve.shadow_text(v))),
    resolve.LABEL_SEEN: (False, lambda v: "seen in %s" % resolve.seen_text(v)),
}


def _skill_facts(n, s, st):
    """The panel facts of a skill of a project: how often it was used, its labels and,
    without a description of its own, the plugin's."""
    n.facts.append(resolve._uses(s.usage))
    for label, v in resolve.skill_label_parts(s):
        warn, text = SKILL_LABEL_TEXT.get(label, SKILL_LABEL_TEXT[resolve.LABEL_SEEN])
        if warn and not n.warn:
            n.warn = text(v)
        elif label != resolve.LABEL_OVERRIDE:   # the state says it
            n.facts.append(text(v))
    if not n.note:
        n.facts.append(resolve.skill_description(
            bundled=s.description) if s.source == model.LAYER_BUNDLED else
            resolve.skill_description(frontmatter=s.description,
                                      plugin=st.plugin if st is not None else None))


VERDICTS = (resolve.VERDICT_AGENT_ADD, resolve.VERDICT_AGENT_REMOVE, resolve.VERDICT_ADD,
            resolve.VERDICT_REMOVE, resolve.VERDICT_UNEXPLAINED)


def _leaf_facts(n, leaf):
    """The panel facts of a skill or agent of a session: why it differs, used."""
    reason = leaf.reason or ""
    reason = next((reason[len(v):] for v in VERDICTS if reason.startswith(v)), reason)
    if reason.strip() and leaf.diff:
        n.facts.append(reason.strip())
    if leaf.used:
        n.facts.append("used in this session")


def _session_plugins(detail):
    """{plugin id: (any of its leaves loaded, any expected)} of a session."""
    out = {}
    for x in detail.leaves:
        if x.plugin:
            loaded, expected = out.get(x.plugin, (False, False))
            out[x.plugin] = (loaded or x.act == "yes", expected or x.exp != "no")
    return out


def _session_skill_leaves(detail):
    """[(owner key, owner name, plugin id | None, leaf)] of a session's skills."""
    return [(x.owner, sources.tilde(x.owner_title) if x.owner.startswith("dir:")
             else x.owner_title, x.plugin or None, x)
            for x in detail.leaves if x.kind == "skill"]


def _have(owners):
    return {n.key for _, _, items in owners.values() for n in items}


def _off_plugin_skills(by_id, add, owners):
    """Project mode: the skills of installed plugins that are off here."""
    have = _have(owners)
    for pid, st in sorted(by_id.items()):
        if st.effective is not False or not isinstance(st.skills, list) \
                or st.plugin.installed is False:
            continue
        words = MARK_STATE.get(st.mark, ("off", "off"))[0]
        okey = "plugin:" + pid
        for sk in st.skills:
            key = "skills/%s/%s" % (okey, sk.name)
            if key in have:
                continue
            have.add(key)
            n = Node(key=key, name=sk.short if ":" in sk.name else sk.name, kind="skill",
                     group="skills", state="off: plugin %s" % words, state_short="off",
                     ref=sk, note=sk.description or "", actions=("e",),
                     detail="Its plugin %s is %s, so Claude Code does not load this "
                            "skill here." % (st.plugin.name, words))
            _skill_facts(n, sk, st)
            add(okey, st.plugin.name, st, n)


def _extra_skills(srows, d, by_id, used, add, owners):
    """Project mode: the bundled and the shadowed skills or commands."""
    try:
        groups = resolve.extra_skill_groups(list(by_id.values()), d)
    except (OSError, ValueError):
        return
    have = _have(owners)
    for s in (s for g in groups if g is not UNKNOWN for s in g):
        bundled = s.source == model.LAYER_BUNDLED
        if not bundled and not s.shadowed_by:
            continue    # in the expected skills already
        if s.source == model.LAYER_ACCOUNT:
            okey, oname = SYNCED
        elif bundled:
            okey, oname = "bundled", BUNDLED
        else:
            okey, oname = "dir:" + s.source, DIR_NAMES.get(s.source, s.source)
        key = "skills/%s/%s" % (okey, s.name)
        if key in have:
            continue
        have.add(key)
        r = None if s.shadowed_by else _take(_match_row(s.name, srows), used)
        n = _from_row(r, key, "skill", "skills", name=s.short if ":" in s.name else s.name)
        if s.shadowed_by:
            n.state, n.state_short = "not loaded: shadowed", "shadowed"
        elif s.override in OVERRIDE_STATE:
            n.state, n.state_short = OVERRIDE_STATE[s.override]
        elif s.off_by is None:
            n.state, n.state_short = "on", "on"
        elif s.off_by is UNKNOWN:
            n.state, n.state_short = \
                "load state unknown: disableBundledSkills unreadable", "unknown"
        else:
            n.state, n.state_short = "off: disableBundledSkills", "off"
        n.ref, n.note = s, s.description or ""
        _skill_facts(n, s, None)
        _skill_switch(n, s)
        add(okey, oname, None, n)


def _skill_switch(n, s):
    """Make n switchable by o when skillOverrides can turn s off or on."""
    if resolve.skill_switch_blocker(s) is None:
        n.actions, n.target = ("o", "O", "e"), s
        n.switch_on = s.override not in SKILL_OVERRIDE_HIDDEN


def _skills(rows, d, smode, detail, expected, states, c):
    by_id = {st.plugin.id: st for st in states}
    srows = [r for r in rows if r.kind == "skill"]
    owners = {}   # key -> [name, PluginState | None, [Node]]
    used = set()
    first = {}    # id(row) -> the owner name that has its tokens

    def add(okey, oname, st, n, r=None):
        # A row matched by two names of one skill ("anthropic-skills:x" and
        # "x:x") counts under the first only.
        if r is not None and id(r) in first:
            n.tokens = n.at_start = n.when_used = None
            n.note = "counted under %s" % first[id(r)]
        elif r is not None:
            first[id(r)] = oname
        owners.setdefault(okey, [oname, st, []])[2].append(n)

    if smode and detail is not None:
        # A leaf is switchable through the Skill it stands for here (bundled
        # ones are not: how an override acts on them in a session is untested).
        exp = detail.expected
        known = {} if exp is UNKNOWN or exp is None else {
            s.name: s for s in exp.skills + exp.excluded}
        for okey, oname, pid, leaf in _session_skill_leaves(detail):
            r = _take(_match_row(leaf.title, srows), used)
            n = _from_row(r, "skills/%s/%s" % (okey, leaf.title), "skill", "skills",
                          name=leaf.short or leaf.title)
            n.state, n.state_short, n.attention = _skill_state(leaf)
            n.ref = leaf
            n.detail = leaf.reason or (r.detail if r is not None else "")
            _leaf_facts(n, leaf)
            n.note = leaf.description if leaf.description != resolve.NO_DESCRIPTION else ""
            b = detail.bundled.get(leaf.title)
            if okey == "bundled" and b is not None and b.found_in is not None \
                    and not leaf.diff:
                n.state, n.state_short = BUILT_IN_ELSEWHERE
                n.detail = "Loaded; %s." % resolve.elsewhere_text(b)
                n.note = ELSEWHERE_NOTE + ("; " + n.note if n.note else "")
                n.facts.insert(0, resolve.elsewhere_text(b).split(": ", 1)[-1])
            elif leaf.diff == model.DIFF_UNEXPLAINED:
                n.detail = NOT_FOUND_DETAIL
            if okey != "bundled":
                _skill_switch(n, known.get(leaf.title))
            add(okey, oname, by_id.get(pid) if pid else None, n, r)
    elif expected is not None and expected is not UNKNOWN:
        for s, on in [(s, True) for s in expected.skills] + \
                [(s, False) for s in expected.excluded]:
            r = _take(_match_row(s.name, srows), used)
            st = None
            if s.plugin_id:
                st = by_id.get(s.plugin_id)
                okey = "plugin:" + s.plugin_id
                oname = st.plugin.name if st else s.plugin_id.split("@", 1)[0]
            elif s.source in DIR_NAMES:
                okey, oname = "dir:" + s.source, DIR_NAMES[s.source]
            elif s.source == model.LAYER_ACCOUNT:
                okey, oname = SYNCED
            else:
                okey, oname = "other", NOT_FOUND
            n = _from_row(r, "skills/%s/%s" % (okey, s.name), "skill", "skills",
                          name=s.short if ":" in s.name else s.name)
            n.state, n.state_short = OVERRIDE_STATE.get(s.override, ("on", "on")) if on \
                else ("off: skillOverrides", "off")
            n.ref, n.note = s, s.description or ""
            if s.override_ignored is not None:
                n.note = "skillOverrides %s ignored (plugin skill)%s" % (
                    s.override_ignored, "; " + n.note if n.note else "")
            _skill_facts(n, s, st)
            _skill_switch(n, s)
            if r is None and on:
                n.detail = "Expected to load here; /context does not list it, so its " \
                           "size is not measured."
            add(okey, oname, st, n, r)
        _extra_skills(srows, d, by_id, used, add, owners)
        _off_plugin_skills(by_id, add, owners)
    by_name = {st.plugin.name: st for st in states}
    for r in srows:
        if id(r) in used:
            continue
        okey, oname, st = _owner_of_ctx(r, c, by_name)
        same = next((x for _, _, items in owners.values() for x in items
                     if x.key == "skills/%s/%s" % (okey, r.item)), None)
        if same is not None:   # listed as off here, yet /context measured it
            same.tokens = same.at_start = sources._int(r.at_start)
            same.estimate = bool(r.estimate)
            same.detail += (" /context still listed it when it measured this folder "
                            "(before the setting changed?).")
            continue
        n = _from_row(r, "skills/%s/%s" % (okey, r.item), "skill", "skills",
                      name=r.item.split(":", 1)[1] if ":" in r.item and okey.startswith(
                          "plugin:") else r.item)
        n.state = ROW_STATE.get(r.state, _token_state(r.state)) if smode else "on"
        add(okey, oname, st, n)
    if not owners:
        return None
    if SYNCED[0] in owners:
        _synced_sources(owners[SYNCED[0]][2], d)
    kids = [_sum_node("skills/" + okey, oname,
                      "plugin" if okey.startswith("plugin:") else "source", "skills", items,
                      target=st, ref=st, actions=("o", "O", "e") if _togglable(st) else ("e",),
                      state=_owner_state(items, smode, st))
            for okey, (oname, st, items) in owners.items()]
    leaves = [n for o in kids for n in o.children]
    g = _group("skills", kids, state="%s, %s" % (
        _count_state(leaves, smode), _plural(len(kids), "source")),
        detail="Skills by where they come from (a plugin or a skill folder). Tokens: "
               "their name and description, listed from the start (the full text "
               "loads when a skill runs and is not measured).")
    g.label = "%s (%d)" % (g.name, len(leaves))
    return g


# Who made an account-synced skill: (words, narrow words, what e says), in row order.
SOURCE_WORDS = (("uploaded by you", "you", "uploaded by you to claude.ai, synced to this "
                 "machine"),
                ("Anthropic", "Anthropic", "made by Anthropic, synced to this machine "
                 "from claude.ai"),
                ("Anthropic example", "example", "an Anthropic example skill, synced to "
                 "this machine from claude.ai"))
SOURCE_KIND = {"anthropic": 1, "anthropic-example": 2}
UPDATE_HOW = ("To update it, upload the skill again on claude.ai; Claude Code syncs the "
              "new version to this machine.")


def source_rank(n):
    """Where a synced skill's row goes: uploaded by you, Anthropic, example, others."""
    return next((i for i, w in enumerate(SOURCE_WORDS) if w[0] == n.source),
                len(SOURCE_WORDS))


def origin_text(n):
    """What e says of a synced skill: 'uploaded by you to claude.ai, synced to this
    machine; updated 2026-11-23'; '' for other rows."""
    if not n.source:
        return ""
    words = next((w[2] for w in SOURCE_WORDS if w[0] == n.source),
                 "%s (as the claude.ai manifest names its source), synced to this "
                 "machine" % n.source)
    return words + ("; updated %s" % n.updated if n.updated else "")


def _source_words(rec):
    if rec["own"]:
        return SOURCE_WORDS[0][:2]
    k = SOURCE_KIND.get(rec["source"])
    return SOURCE_WORDS[k][:2] if k else (rec["source"], rec["source"])


def _older_than(rec, near):
    """'older than <checkout> (N commits since)' of a skill uploaded by you whose
    repository, checked out here, has commits after its update; '' if not."""
    if not rec["own"] or not rec["updated"]:
        return ""
    found = sources.repo_checkout(rec["description"], near)
    if found is None:
        text = sources._read_text(rec["path"]) or ""
        found = sources.repo_checkout(text, near, only=os.path.basename(
            os.path.dirname(rec["path"])))
    n = sources.commits_since(found[1], rec["updated"]) if found else UNKNOWN
    if not sources._is_int(n) or n <= 0:
        return ""
    return "older than %s (%s since)" % (sources.tilde(found[1]), _plural(n, "commit"))


def warn_forms(text):
    """A row's warn note, longest first: 'older than ~/code/x (3 commits since)',
    'older than ~/code/x', 'older: 3 commits since', 'older'."""
    m = re.match(r"^older than (.+) \((.+)\)$", text or "")
    if not m:
        return [text] if text else []
    return [text, "older than " + m.group(1), "older: " + m.group(2), "older"]


def _synced_sources(items, near):
    """The source, updated and older-than note of the account-synced skill rows."""
    info = sources.synced_manifest()
    for n in items if isinstance(info, dict) else ():
        rec = info.get(n.name)
        if rec is None:
            continue
        n.source, n.source_short = _source_words(rec)
        t = sources.iso_time(rec["updated"])
        n.updated = t.astimezone().strftime("%Y-%m-%d") if t is not None else ""
        n.facts.insert(0, origin_text(n))
        try:
            n.note_warn = _older_than(rec, near)
        except (OSError, ValueError):
            n.note_warn = ""
        if n.note_warn and not n.warn:
            n.warn = "%s: upload it again on claude.ai" % n.note_warn


def _togglable(st):
    return st is not None and st.mark not in (model.MARK_READONLY, model.MARK_READONLY_OFF) \
        and st.mark is not UNKNOWN


def _owner_state(items, smode, st):
    if smode:
        return _count_state(items, smode)
    setting = "" if st is None else UNREADABLE[0] if st.mark is UNKNOWN else \
        MARK_STATE.get(st.mark, ("", ""))[0]
    on = sum(1 for n in items if n.state == "on")
    base = "%d on" % on if on != len(items) else _plural(len(items), "skill")
    return "%s, %s" % (setting, base) if setting else base


def _has(n):
    """Does the session have it (loaded, still loaded...)?"""
    return "loaded" in n.state and "not loaded" not in n.state


def _count_state(items, smode):
    if not smode:
        on = sum(1 for n in items if n.state.startswith("on"))
        return "%d on" % on + (", %d off" % (len(items) - on) if len(items) - on else "")
    loaded = sum(1 for n in items if _has(n))
    redo = sum(1 for n in items if n.attention and ("restart" in n.state or
                                                    "reload" in n.state))
    if not loaded and items and all(n.state.startswith("on, not compared: no ")
                                    for n in items):
        return "not compared yet"   # a restarted session before its next message
    return "%d loaded" % loaded + (", %d need restart" % redo if redo else "")


# ---------------------------------------------------------------- agents

def _agents(rows, d, smode, detail, states):
    arows = [r for r in rows if r.kind == "agent"]
    kids, used, seen = [], set(), set()
    if smode and detail is not None:
        for leaf in detail.leaves:
            if leaf.kind != "agent" or leaf.key in seen:
                continue
            seen.add(leaf.key)
            r = _take(next((x for x in arows if x.item == leaf.title), None), used)
            n = _from_row(r, "agents/" + leaf.title, "agent", "agents", name=leaf.title)
            n.state, n.state_short, n.attention = _skill_state(leaf, agent=True)
            if leaf.src == model.LAYER_BUNDLED:
                n.state, n.state_short = "built in, loaded", "built in"
                n.note = "listed with the system tools"
            n.ref, n.detail = leaf, leaf.reason
            _leaf_facts(n, leaf)
            kids.append(n)
    elif not smode:
        expected, _, _ = resolve._agent_sources(d, states)
        for name, (layer, _, plugin) in expected.items():
            r = _take(next((x for x in arows if x.item == name), None), used)
            n = _from_row(r, "agents/" + name, "agent", "agents", name=name)
            n.state, n.ref = "on", r
            n.note = resolve.LAYER_TEXT.get(layer, "") if plugin is None \
                else "plugin " + plugin.split("@")[0]
            kids.append(n)
    for r in arows:
        if id(r) not in used:
            n = _from_row(r, "agents/" + r.item, "agent", "agents")
            n.state = ROW_STATE.get(r.state, _token_state(r.state)) if smode else "on"
            kids.append(n)
    if not kids:
        return None
    return _group("agents", kids, state=_count_state(kids, smode) if smode else
                  "%d on" % len(kids),
                  detail="Agents (subagent types): their descriptions are listed from the "
                         "start; each runs in its own context.")


# ---------------------------------------------------------------- CLAUDE.md

CHANGED_STATE = ("changed since the session started", "changed")
CHANGED_DETAIL = ("The file changed since the session started (often the session's own "
                  "auto-memory writes). The session still has the version from its "
                  "start; a new session reads the new text. Nothing to do about it.")
# Line 2 of its bottom panel, longest first (no "!": nothing to act on).
CHANGED_KEYS = ("changed since the session started: the session still has the version "
                "from its start; a new session reads the new text",
                "the session still has the version from its start; a new session reads "
                "the new text",
                "the session has its start version; a new session reads the new text",
                "changed: a new session reads the new text", "changed")
FILE_STATE = {"changed": CHANGED_STATE, "file gone": ("read at start, file gone now", "gone"),
              "not loaded": ("not read by this session", "not read"),
              "not recorded": ("not compared: no record", "?")}


def _claude_md(rows):
    kids = []
    for r in rows:
        if r.kind != "CLAUDE.md":
            continue
        n = _from_row(r, "claude-md/" + r.item, "file", "claude-md", name=sources.tilde(r.item))
        # A change is often the session's own auto-memory: nothing to act on.
        n.state, n.state_short = FILE_STATE.get(r.state, ("read at start", ""))
        if r.state == "changed":
            n.detail = CHANGED_DETAIL
        kids.append(n)
    if not kids:
        return None
    changed = sum(1 for k in kids if k.state == CHANGED_STATE[0])
    return _group("claude-md", kids, state="%d changed" % changed if changed
                  else _plural(len(kids), "file"),
                  detail="CLAUDE.md and other memory files read at the start.")


# ---------------------------------------------------------------- hooks

def _hooks(rows, smode, system, hook_runs=None):
    if not isinstance(rows, list) or not rows:
        return None
    inj = {}
    for n in (system.children if system is not None else []):
        if n.kind == "injection" and isinstance(n.ref, dict):
            inj[(n.ref["event"], n.ref.get("owner"))] = n
            for cmd in n.ref.get("commands") or []:
                inj[(n.ref["event"], "cmd", cmd)] = n
    counts = hook_runs if isinstance(hook_runs, dict) else {}
    fires = counts.get("events") or {}
    kids, runs = [], 0
    for i, row in enumerate(rows):
        h, fired, avg, _ = row
        if h.event is UNKNOWN:
            kids.append(Node(key="hooks/%d" % i, name="hooks in %s" % h.origin, kind="hook",
                             group="hooks", state="not read: file unreadable",
                             state_short="not read", ref=row, actions=("e",),
                             warn="the file could not be read: its hooks are unknown",
                             detail="The hooks of %s cannot be read." % (h.path or h.origin)))
            continue
        cmd = resolve.command_text(h)
        match = "" if h.matcher in ("*", "", UNKNOWN) else " " + resolve.matcher_text(h)
        n = Node(key="hooks/%d" % i, name="%s%s (%s)" % (h.event, match, h.origin),
                 kind="hook", group="hooks", ref=row, actions=("e",), state="on",
                 note="runs %s" % cmd if isinstance(cmd, str) and cmd else "command not known")
        if isinstance(fired, int):
            runs += fired
            if smode:
                n.state = "on, ran %s" % _plural(fired, "time")
            else:
                n.note += "; ran %s in the newest session" % _plural(fired, "time")
            if isinstance(avg, int):
                n.note += ", %d ms on average" % avg
        elif not smode:
            n.facts.append("runs unknown (recorded only when it prints)")
        elif fired is model.NA:
            n.state = "on, counted above"
        elif fires.get(h.event) and h.matcher in ("*", "") and \
                (counts.get("exact") or {}).get(h.event):
            # Every hook of an event without a matcher runs each time it fires.
            n.state = "on, ran %s" % _plural(fires[h.event], "time")
            n.note += "; counted from Claude Code's %s records" % h.event
        elif fires.get(h.event):
            n.state, n.state_short = "on, runs not counted per hook", "on"
            n.note += "; Claude Code recorded %s hook runs without naming the hook" % h.event
        else:
            n.state, n.state_short = "on, no output recorded", "on, quiet"
        if h.cond:
            n.facts.append("only if %s" % h.cond)
        link = inj.get((h.event, "cmd", h.command)) or inj.get((h.event, h.origin))
        if link is not None and h.event in INJECT_EVENTS:
            n.link = link.key
            link.link = link.link or n.key
            n.note += "; adds to the context (see System)"
        kids.append(n)
    if smode:
        total = max(counts.get("runs") if isinstance(counts.get("runs"), int) else runs, runs)
        state = "%s recorded" % _plural(total, "run") if total else "no runs recorded"
        short = _plural(total, "run") if total else "no runs"
    else:
        state = short = "%d on" % len(kids)
    return _group("hooks", kids, state=state, state_short=short,
                  detail="Hooks in effect here. What they add to the context is under "
                         "System (session view). Runs: Claude Code writes a record for "
                         "every Stop (with how many hooks ran) and, for other events, "
                         "only when a hook printed something; its records no longer name "
                         "the hook, so runs are counted per hook only where the event "
                         "tells them apart.")


# ---------------------------------------------------------------- plugins

def _plugins(states, c, smode, plugin_nodes, loads=None):
    """One Node per plugin: its setting and what it loads at the start; in a session,
    the version it runs (loads: resolve.plugin_loads)."""
    kids = []
    for st in states:
        p = st.plugin
        words, short = MARK_STATE.get(st.mark, UNREADABLE)
        if p.shadowed_by:
            words, short = "not loaded: shadowed", "shadowed"
        n = Node(key="plugins/" + p.id, name=p.name, kind="plugin", group="plugins",
                 target=st, ref=st, state=words, state_short=short,
                 actions=("o", "O", "e") if _togglable(st) else ("e",))
        layer = LAYER_WORD.get(st.src) if isinstance(st.src, str) else None
        ver = p.version if isinstance(p.version, str) and p.version != "unknown" else None
        if p.latest_status == model.LATEST_OUTDATED and isinstance(p.latest, str):
            n.facts.append("%s in %s (u: how to update)" % (p.latest, p.latest_note) if p.synced
                           else "%s available (update with /plugin)" % p.latest)
        if p.shadowed_by:
            n.facts.append("%s is loaded instead" % p.shadowed_by)
        count = getattr(st.usage, "count", None)
        used = ("never used" if count == 0 else "used %s" % _plural(count, "time")) \
            if sources._int(count) is not None else ""
        load = (loads or {}).get(p.id)
        if load is not None:
            ver = resolve.loaded_version_text(load)
        n.note = ", ".join(x for x in ("set in " + layer if layer else "",
                                       "version " + ver if ver else "", used) if x)
        if st.mark == model.MARK_MISSING:
            n.attention = "named in settings but not installed"
        if p.latest_status == model.LATEST_DIFFERENT and isinstance(p.latest, str):
            n.facts.append("marketplace has %s" % p.latest)
        if p.mcp_servers:
            n.facts.append("MCP: " + ", ".join(p.mcp_servers))
        if p.description:
            n.facts.append(p.description)
        share = resolve.context_plugin(c, p.name) if c is not None and not p.shadowed_by else None
        if share is not None and sources._int(share["start"]) is not None:
            n.tokens = n.at_start = share["start"]
            if share["mcp_all"] and share["mcp_start"] is not UNKNOWN \
                    and share["mcp_all"] > share["mcp_start"]:
                n.when_used = share["mcp_all"] - share["mcp_start"]
        elif share is not None:
            n.tokens = n.at_start = share["skills"] + share["agents"]
            if share["mcp_all"]:
                n.note += ("; " if n.note else "") + "MCP tools %s, at start or when used: " \
                    "not known" % _k(share["mcp_all"])
        elif sources._int(st.tokens) is not None:
            n.tokens = n.at_start = st.tokens
        loaded, expected = plugin_nodes.get(p.id, (False, False))
        if not smode:
            pass
        elif st.effective is True and loaded:
            n.state = "%s, loaded" % words
        elif st.effective is True and expected:
            n.state, n.state_short = "%s, not loaded: restart" % words, "restart"
        elif st.effective is False and loaded:
            n.state, n.state_short = "%s, still loaded: restart" % words, "restart"
        if smode and load is not None and load["stale"]:
            n.state, n.state_short = "%s, old copy: restart" % words, "restart"
            n.attention = "runs %s: a restart loads the installed copy" % \
                resolve.plugin_update_text(p.name, load)
        kids.append(n)
    return sort_nodes(kids)


# ---------------------------------------------------------------- attention

def _attention(groups, extra=()):
    """The Needs attention group (only what the user can act on), or None."""
    found, seen = list(extra), {id(n) for n in extra}

    def walk(ns):
        for n in ns:
            if n.attention and id(n) not in seen:
                seen.add(id(n))
                found.append(n)
            walk(n.children)
    walk(groups)
    if not found:
        return None
    restart = any(("restart" in n.state or "reload" in n.state) for n in found)
    return Node(key="attention", name=ATTENTION, kind="group", group="attention",
                state="restart needed" if restart else "check", children=found,
                detail="Things to act on: a restart would add or drop items (the settings "
                       "changed since the session started), the session runs an older "
                       "Claude Code, an MCP server failed, or a plugin named in settings "
                       "is not installed. The same items are in their own groups.")


def _version_node(session):
    """A Needs attention item for a session on an older Claude Code, or None."""
    ver = session.version
    cur = resolve.version_behind(ver)
    if not cur:
        return None
    return Node(key="attention/version", name="Claude Code %s → %s" % (ver, cur), kind="version",
                group="attention", state="older version: restart", state_short="restart",
                attention="this session runs Claude Code %s; %s is already downloaded "
                          "(a restart switches to it)" % (ver, cur),
                detail="The session runs Claude Code %s. %s." % (ver, resolve.VERSION_NOTE % cur),
                actions=("e",))


def _headline(inv, attention, smode):
    if attention is not None:
        return attention_text(attention.children), True
    if smode and inv.relisting:
        return resolve.RELISTING_LONG[0].upper() + resolve.RELISTING_LONG[1:] + ".", False
    if smode:
        return "Matches its settings: nothing needs attention.", False
    if inv.used is None:
        return "Settings only; numbers %s." % inv.used_why, False
    return "Settings only: select a session to compare with what it loaded.", False


def _remote_headline(inv):
    """Line 3 of a remote-control session: what denying its tools would save."""
    rem = getattr(inv.usage, "remote", None) or {}
    entry = rem.get("entry")
    if not isinstance(entry, dict) or "why" in entry or not entry.get("tools"):
        return None
    allowed = (rem.get("session") or {}).get("allowed")
    forms = remote_forms(entry, allowed)
    return forms[0], bool(remote.deniable(entry, allowed)), forms[1:]


def remote_forms(entry, allowed):
    """What remote-control costs and what p saves of it, longest form first."""
    total = _k(remote.remote_total(entry))
    deny = remote.deniable(entry, allowed)
    if deny:
        forms = resolve.deny_forms(deny)
        return ["%s from remote-control; %s" % (total, forms[0])] + forms[1:]
    why = "nothing to deny" if remote.kept(entry, allowed) else "every tool is pre-approved"
    return ["%s tokens from remote-control; %s" % (total, why),
            "%s from remote-control" % total]


HEAD_KIND = {"skill": ("skill", "skills"), "agent": ("agent", "agents"),
             "server": ("MCP server", "MCP servers"), "plugin": ("plugin", "plugins"),
             "hook": ("hook", "hooks")}


def _why_word(n):
    """(needs a restart, what happened, the same in fewer words)."""
    st = n.state
    if n.kind == "version":
        return True, "old", "old"
    if "not loaded: restart" in st or "not loaded: reload" in st:
        return True, "not loaded", "adds"
    if "still loaded" in st:
        return True, "turned off but still loaded", "drops"
    if "old copy" in st:
        return True, "on an old copy", "updates"
    if "failed" in st:
        return False, "failed to start", ""
    if "not installed" in st:
        return False, "not installed", ""
    return ("restart" in st or "reload" in st), "to check", "to check"


def attention_text(items, short=0):
    """Line 3 for the Needs attention items; short 1 and 2 are shorter forms."""
    groups = {}
    for n in items:
        groups.setdefault(_why_word(n) + (n.kind,), []).append(n)
    redo, check, nchk = [], [], 0
    rank = {"old": 0, "adds": 1, "drops": 2, "updates": 3}
    for (restart, why, verb, kind), ns in sorted(
            groups.items(), key=lambda kv: (rank.get(kv[0][2], 3), kv[0][3])):
        one, many = HEAD_KIND.get(kind, ("item", "items"))
        noun = _plural(len(ns), one, many)
        if kind == "version":
            new = ns[0].name.partition(" → ")[2]
            what = ("Claude → " + new if new else "old version") if short == 2 else \
                ns[0].name if new else "old " + ns[0].name
        elif short and restart and verb != "to check":
            same = next((i for i, x in enumerate(redo) if x.startswith(verb + " ")), None)
            if same is not None:     # "drops 29 skills, 1 agent"
                redo[same] += ", " + noun
                continue
            what = "%s %s" % (verb, noun)
        else:
            what = "%s %s" % (noun, why)
        if restart:
            redo.append(what)
        else:
            check.append(what)
            nchk += len(ns)
    parts = []
    if redo:
        parts.append(("restart: " if short == 2 else "restart needed: ") + ", ".join(redo))
    if check and short == 2 and redo:
        parts.append("%d to check" % nchk)
    elif check:
        parts.append("check: " + ", ".join(check))
    return "; ".join(parts)


# ---------------------------------------------------------------- conversation

def _local(iso, day=False):
    """An ISO time in local time: "14:03" ("Dec 09 14:03" with day), or "?"."""
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except (AttributeError, ValueError):
        return "?"
    return t.strftime("%b %d %H:%M" if day else "%H:%M")


def _change(tokens, before):
    """(state, narrow state) of a turn's growth over before."""
    if before is None:
        return "first", "first"
    d = tokens - before

    def narrow(sign, n):
        # 6 columns at most: "-134.5k" becomes "-135k".
        text = sign + _k(n)
        if len(text) > 6 and 1000 <= n < 999950:
            text = "%s%dk" % (sign, int(n / 1000.0 + 0.5))
        return text
    if d > 0:
        return "up %s" % _k(d), narrow("+", d)
    if d < 0:
        return "down %s" % _k(-d), narrow("-", -d)
    return "same", "same"


def did_text(turn, limit=CONV_DID):
    """What a turn did: "user message, Read, Bash, 2 more"."""
    words = list(turn.get("asked") or [])
    if "command" in words and "user message" in words:
        words.remove("user message")    # a slash command is written as both
    for t in turn.get("tools") or []:
        w = "%s (%s)" % (t["tool"], t["server"]) if t.get("server") else t["tool"]
        if w not in words:
            words.append(w)
    if not words:
        return "reply only"
    out = words[0]
    for i, w in enumerate(words[1:], 1):
        more = len(words) - i
        if len(out) + 2 + len(w) > limit and more > 1:
            return "%s, %d more" % (out, more)
        out += ", " + w      # the last one is named, not "1 more"
    return out


def _calls_note(turn):
    """A turn's tool calls with a target ("Read app.py"), repeats counted."""
    out = [_call_text(t) for t in turn.get("tools") or [] if t.get("target")]
    counted = list(dict.fromkeys(out))
    return ", ".join(c if out.count(c) == 1 else "%s %d times" % (c, out.count(c))
                     for c in counted)


def _call_text(t):
    """A tool call as shown: "Read app.py", "notion-fetch (Notion)"."""
    text = "%s %s" % (t["tool"], t["target"]) if t.get("target") else t["tool"]
    return "%s (%s)" % (text, t["server"]) if t.get("server") else text


def conversation_rows(conv):
    """The Context over time rows (turns and compactions), oldest first."""
    rows, before, after = [], None, False
    compacts = list(conv.get("compacts") or [])
    turns = conv.get("turns") or []
    for i in range(len(turns) + 1):
        while compacts and compacts[0]["after_turn"] <= i:
            cp = compacts.pop(0)
            post = cp["post"] if isinstance(cp["post"], int) else None
            rows.append({"kind": "compact", "n": None, "at": cp["at"], "tokens": cp["post"],
                         "change": post - before if post is not None and before is not None
                         else None,
                         "before": before if before is not None else cp["pre"],
                         "after_compact": False, "did": "compacted", "compact": cp})
            before, after = post, True
        if i == len(turns):
            break
        t = turns[i]
        rows.append({"kind": "turn", "n": t["n"], "at": t["at"], "tokens": t["tokens"],
                     "change": t["tokens"] - before if before is not None else None,
                     "before": before, "after_compact": after, "did": did_text(t),
                     "turn": t})
        before, after = t["tokens"], False
    return rows


def in_context(r, conv):
    """Is a tool result still in the context?"""
    compacts = conv.get("compacts") or []
    if r["segment"] >= len(compacts):
        return True
    return r.get("uuid") is not None and r["uuid"] in (compacts[-1].get("kept") or [])


def largest_results(conv, top=CONV_TOP):
    """[(result, tokens, still in context)] of the biggest results."""
    rs = [(r, in_context(r, conv)) for r in conv.get("results") or [] if r["chars"]]
    rs.sort(key=lambda x: (not x[1], -x[0]["chars"], x[0].get("turn") or 0))
    return [(r, resolve.estimate_tokens(r["chars"]), live) for r, live in rs[:top]]


TRIGGER = {"auto": ("(auto)", " (automatic, the context was nearly full)"),
           "manual": ("(/compact)", " (asked for with /compact)")}


def _compact_node(r, i, w):
    cp = r["compact"]
    how, why = TRIGGER.get(cp["trigger"], ("", ""))
    n = Node(key="conversation/turns/compact%d" % i, kind="compact", group="conversation",
             tokens=sources._int(cp["post"]), ref=r,
             name="%s %s compacted%s" % (" " * w, _local(r["at"]), " " + how if how else ""))
    if isinstance(cp["pre"], int) and isinstance(cp["post"], int):
        n.state, n.state_short = _change(cp["post"], cp["pre"])
    else:
        n.state = n.state_short = "size not recorded"
    n.note = "from %s to %s" % (_k(cp["pre"]), _k(cp["post"]))
    n.detail = ("Compaction at %s%s: Claude Code replaced the conversation so far with a "
                "summary; the context went from %s to %s tokens. Tool results before it "
                "are gone from the context (marked compacted away under Largest tool "
                "results)." % (_local(r["at"], True), why, _fmt(cp["pre"]),
                               _fmt(cp["post"])))
    return n


def _turn_node(r, w, nturns, res):
    t = r["turn"]
    state, short = _change(r["tokens"], r["before"])
    if r["after_compact"] and r["before"] is None:
        state, short = "after compaction", "after"
    calls = [_call_text(x) for x in t["tools"]]
    sent = " and ".join(a + "s" if t["asked"].count(a) > 1 else a for a in t["asked"])
    return Node(
        key="conversation/turns/%d" % t["n"], kind="turn", group="conversation",
        name="%*d %s %s" % (w, t["n"], _local(r["at"]), r["did"]), tokens=t["tokens"],
        state=state, state_short=short, ref=r, note=_calls_note(t),
        detail="Reply %d of %d at %s: the context was %s tokens%s (%s). %s%s%s" % (
            t["n"], nturns, _local(t["at"], True), _fmt(t["tokens"]),
            "" if r["change"] is None else ", %s %s from the %s before" % (
                "up" if r["change"] >= 0 else "down", _fmt(abs(r["change"])),
                "compaction" if r["after_compact"] else "reply"),
            "input %s, read from cache %s, written to cache %s" % (
                _fmt(t["input"]), _fmt(t["cache_read"]), _fmt(t["cache_made"])),
            "Before it: %s. " % sent if sent else "",
            "It called: %s. " % ", ".join(calls) if calls else "It called no tool. ",
            "Its tool results: %d, about %s tokens." % (
                res[0], _fmt(resolve.estimate_tokens(res[1]))) if res else ""))


def _result_node(i, r, tok, live):
    where = "turn %d" % r["turn"] if r.get("turn") else "turn not known"
    return Node(
        key="conversation/results/%d" % i, kind="result", group="conversation",
        name=_call_text(r), tokens=tok, estimate=True, ref=r,
        state=where if live else where + ", compacted away",
        state_short="" if live else "compacted",
        note="%s characters" % "{:,}".format(r["chars"]),
        detail="What %s returned%s: %s characters, about %s tokens (about %.0f "
               "characters a token), at %s. %s The text itself is not shown." % (
                   r["tool"], " for " + r["target"] if r["target"] else "",
                   "{:,}".format(r["chars"]), _fmt(tok), resolve.CHARS_PER_TOKEN, where,
                   "It is still in the context." if live else
                   "A compaction after it replaced it with a summary, so it is no "
                   "longer in the context."))


def _conversation(conv, inv):
    base = dict(key="conversation", name=GROUP_NAME["conversation"], kind="group",
                group="conversation")
    if not isinstance(conv, dict):
        return Node(state="not read: transcript unreadable", state_short="not read",
                    detail="The session's transcript cannot be read, so its conversation "
                           "is not shown.", **base)
    rows = conversation_rows(conv)
    turns = conv.get("turns") or []
    if not rows:
        return Node(state="no reply yet", label="%s (0 turns)" % base["name"],
                    detail="Claude has not replied in this session yet.", **base)
    cmax = inv.max if isinstance(inv.max, int) and inv.max else None
    now = rows[-1]["tokens"]
    peak = max((r["tokens"] for r in rows if isinstance(r["tokens"], int)), default=None)
    ncomp = len(conv.get("compacts") or [])
    pct = round(100.0 * now / cmax) if cmax and isinstance(now, int) else None
    allr = conv.get("results") or []

    w = len(str(len(turns)))
    results_of = {}
    for r in allr:
        if r.get("turn") is not None:
            x = results_of.setdefault(r["turn"], [0, 0])
            x[0] += 1
            x[1] += r["chars"]
    kids = [_compact_node(r, i, w) if r["kind"] == "compact" else
            _turn_node(r, w, len(turns), results_of.get(r["turn"]["n"]))
            for i, r in enumerate(rows)]
    # No total of its own: each reply's row has the whole context then.
    over = Node(key="conversation/turns", name="Context over time", kind="part",
                group="conversation", tokens=None, children=kids,
                state="now %s, peak %s" % (_k(now), _k(peak)),
                note=_plural(ncomp, "compaction") if ncomp else "no compaction",
                detail="The context size at each reply of this session (input plus "
                       "cache read plus cache written, as Claude Code recorded it), "
                       "oldest first, with the compactions where it shrank. Now %s "
                       "tokens%s, the most %s. %s" % (
                           _fmt(now), " (%d%% of %s)" % (pct, _k(cmax)) if pct is not None
                           else "", _fmt(peak), SIDECHAIN_TEXT))

    rk = [_result_node(i, r, tok, live) for i, (r, tok, live) in
          enumerate(largest_results(conv))]
    live_chars = sum(r["chars"] for r in allr if r["chars"] and in_context(r, conv))
    images = sum(r["images"] for r in allr)
    live_tok = resolve.estimate_tokens(live_chars) if live_chars else None
    largest = Node(
        key="conversation/results", name="Largest tool results", kind="part",
        group="conversation", tokens=live_tok, estimate=live_tok is not None, children=rk,
        state="top %d of %s" % (len(rk), "{:,}".format(len(allr))) if allr else "none",
        state_short="top %d" % len(rk) if allr else "none",
        note="~%s still in context" % _k(live_tok) if live_tok else "",
        detail="The biggest tool results of this session (Read, Bash, MCP tools...), by "
               "length, with the turn that asked for them. Tokens are estimated from "
               "characters (about %.0f a token); the total is what is still in the "
               "context (after the last compaction).%s %s" % (
                   resolve.CHARS_PER_TOKEN, " %s not measured." % _plural(
                       images, "image") if images else "", SIDECHAIN_TEXT))

    # The group's tokens: the rest of the context now (_add_up).
    state = "now %s%s, peak %s" % (_k(now), ", %d%% of limit" % pct if pct is not None
                                   else "", _k(peak))
    if ncomp:
        state += ", " + _plural(ncomp, "compaction")
    g = Node(state=state, state_short="now %s" % _k(now), children=[over, largest],
             label="%s (%s turn%s)" % (base["name"], "{:,}".format(len(turns)),
                                       "" if len(turns) == 1 else "s"),
             detail="This session's messages, tool calls and tool results, and the "
                    "tools and skills it loaded on the way. %s A turn is one reply of "
                    "Claude. %s" % (CONV_SHARE_TODO, SIDECHAIN_TEXT), **base)
    if conv.get("sidechain"):
        g.detail += " (%s skipped.)" % _plural(conv["sidechain"], "subagent record")
    return g


# ---------------------------------------------------------------- JSON / text

def percent(tokens, window):
    """tokens as a percentage of the context window (one decimal), or None."""
    if sources._int(tokens) is None or sources._int(window) is None or window <= 0:
        return None
    return round(100.0 * tokens / window, 1)


def percent_text(tokens, window):
    """'5.2%', '<0.1%' for a few tokens, '' without a number or window."""
    p = percent(tokens, window)
    if p is None:
        return ""
    return "<0.1%" if p < 0.1 and tokens > 0 else "%.1f%%" % p


def node_json(n, deep=True, window=None):
    """A Node as JSON; the attention group's items without their children.
    percent: its tokens as a share of window (the context window), or None."""
    pin = n.group == "attention" and n.kind == "group"
    return model.to_jsonable({
        "key": n.key, "name": n.name, "kind": n.kind, "group": n.group,
        "state": n.state, "tokens": n.tokens, "percent": percent(n.tokens, window),
        "estimate": n.estimate,
        "at_start": n.at_start, "when_used": n.when_used, "reserved": n.reserved,
        "note": n.note, "attention": n.attention, "actions": list(n.actions),
        "source": n.source or None, "updated": n.updated or None,
        "older": n.note_warn or None,
        "link": n.link, "label": label(n),
        "children": [node_json(k, not pin, window) for k in n.children] if deep else []})


def inventory_json(inv):
    return model.to_jsonable({
        "mode": inv.mode, "dir": inv.dir, "name": inv.name, "session": inv.session_id,
        "transcript": inv.transcript, "used": inv.used, "max": inv.max,
        "percent": percent(inv.used, inv.max), "max_why": inv.max_why,
        "used_when": inv.used_when, "used_why": inv.used_why, "headline": inv.headline,
        "warn": inv.warn, "nodes": [node_json(n, window=inv.max) for n in inv.nodes],
        "plugins": [node_json(n, window=inv.max) for n in inv.plugins], "notes": inv.notes})


def walk(nodes, depth=0):
    """(depth, node) of every node, depth first (attention items listed twice)."""
    for n in nodes:
        yield depth, n
        if n.group == "attention" and n.kind == "group":
            for k in n.children:
                yield depth + 1, k
            continue
        yield from walk(n.children, depth + 1)
