"""The right pane's drill-down tree (kind -> owner -> item) for a project or
a session: resolve.inventory. Read-only.

Built only from what resolve already computes (token_usage, the session
tree and diff, mcp_table + mcp_with_context, hook_table, overview states,
expected skills) plus size-only transcript readers (sources.hook_injections,
sources.context_now, sources.hook_run_counts, and sources.conversation for
a session's Conversation group). Nothing is measured
again here; callers that have those results pass them in.

State words join the setting and, in a session, what it actually has:
"on, loaded", "on, not loaded: restart", "off here, still loaded: restart",
"loaded, not compared: old Claude Code". Never a bare "unk".
"""

import datetime
import os

from . import remote, resolve, sources
from .model import (
    DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED, LATEST_OUTDATED, LAYER_ACCOUNT, LAYER_BUNDLED, LAYER_LOCAL,
    LAYER_PROJECT, LAYER_PROJECT_AGENTS, LAYER_PROJECT_COMMANDS, LAYER_PROJECT_SKILLS,
    LAYER_SKILLS, LAYER_USER, LAYER_USER_AGENTS, LAYER_USER_COMMANDS, MARK_GLOBAL,
    MARK_MISSING, MARK_OFF, MARK_OFF_HERE, MARK_PROJECT, MARK_READONLY, MARK_READONLY_OFF,
    NA, NOT_TRUSTED, SYNCED_SKILL_PREFIX, UNKNOWN, ContextStart, Inventory, Node, Session,
    SessionDetail, TokenUsage, to_jsonable,
)

ATTENTION = "Needs attention"
GROUPS = (  # id, name
    ("attention", ATTENTION), ("mcp", "MCP servers"), ("skills", "Skills"),
    ("agents", "Agents"), ("claude-md", "CLAUDE.md"), ("system", "System"),
    ("hooks", "Hooks"), ("plugins", "Plugins"),
    # A session's Conversation: context over time and the largest tool
    # results, from its transcript (session mode only).
    ("conversation", "Conversation"))
GROUP_NAME = dict(GROUPS)
BUFFER = "Autocompact buffer"
INJECTIONS = "Hook injections"

# The session tree's not-compared status codes (resolve.ST_*) in words.
NC_WHY = {
    resolve.ST_DEFERRED: "session kind or version",
    resolve.ST_OLD_CC: "old Claude Code",
    resolve.ST_OVERRIDE_UNK: "skillOverrides unreadable",
    resolve.ST_BUNDLED_UNK: "bundled setting unreadable",
    resolve.ST_SOURCE_UNK: "source unreadable",
    resolve.ST_PLUGIN_UNK: "plugin state not known",
    resolve.ST_UNLISTED: "plugin lists no such name",
    resolve.ST_LIST_UNK: "plugin list failed",
}
# Why a restart drops a skill (resolve.ST_* of a "-" diff).
DROP_WHY = {
    resolve.ST_PLUGIN_OFF: "off here", resolve.ST_UNINSTALLED: "not installed",
    resolve.ST_BUNDLED_OFF: "turned off", resolve.ST_UNSYNCED: "no longer synced",
}
# Plugin marks: (words, narrow words).
MARK_STATE = {
    MARK_GLOBAL: ("on", "on"), MARK_PROJECT: ("on here", "on here"),
    MARK_OFF_HERE: ("off here", "off here"), MARK_OFF: ("off", "off"),
    MARK_READONLY: ("on, read-only", "on"), MARK_READONLY_OFF: ("off, read-only", "off"),
    MARK_MISSING: ("not installed", "missing"),
}
LAYER_WORD = {LAYER_USER: "user settings", LAYER_PROJECT: "project settings",
              LAYER_LOCAL: "local settings", LAYER_ACCOUNT: "account sync"}
# Skill sources /context names (real 2.1.34x and the 2.1.339 test shapes).
CTX_SOURCE = {"built-in": "bundled", "bundled": "bundled", "user": LAYER_SKILLS,
              "userSettings": LAYER_SKILLS, "project": LAYER_PROJECT_SKILLS,
              "projectSettings": LAYER_PROJECT_SKILLS, "synced": "synced",
              "syncedSkills": "synced", "plugin": "plugin"}
DIR_NAMES = {LAYER_SKILLS: "~/.claude/skills", LAYER_PROJECT_SKILLS: ".claude/skills",
             LAYER_USER_COMMANDS: "~/.claude/commands",
             LAYER_PROJECT_COMMANDS: ".claude/commands",
             LAYER_USER_AGENTS: "~/.claude/agents", LAYER_PROJECT_AGENTS: ".claude/agents"}
# Events whose hook output Claude Code adds to the context.
INJECT_EVENTS = ("SessionStart", "UserPromptSubmit")
CONV_TOP = 20           # rows of Largest tool results
CONV_SHARE_TODO = "{share}"   # replaced by _add_up
CONV_DID = 16           # characters of what a turn did, in its name (then "2 more")
SIDECHAIN_TEXT = ("Subagents (the Agent tool) run in their own context: their records are "
                  "not counted here.")


# ---------------------------------------------------------------- helpers

def _num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _k(n):
    return resolve.fmt_k(n) if _num(n) is not None else "?"


def _total(children):
    """(sum of the children's tokens, estimate) of those with a number
    (reserved ones left out), or (None, False) when none has one."""
    vals = [c for c in children if c.tokens is not None and not c.reserved]
    if not vals:
        return None, False
    return sum(c.tokens for c in vals), any(c.estimate for c in vals)


def _sum_split(children):
    out = []
    for attr in ("at_start", "when_used"):
        vals = [getattr(c, attr) for c in children if getattr(c, attr) is not None
                and not c.reserved]
        out.append(sum(vals) if vals else None)
    return out


def label(n):
    """The name column of a node: its label, or a group with the count of
    its children ("MCP servers (8)")."""
    if n.label:
        return n.label
    if n.kind == "group" and n.children:
        return "%s (%d)" % (n.name, len(n.children))
    return n.name


def sort_nodes(nodes, top=False):
    """Most tokens first, nodes without a number last, then by name; at the
    top level a non-empty Needs attention group first. Recursive (the
    attention group's children are the same objects as elsewhere, so they
    are sorted once only). Inside the Conversation group the order is
    kept: its parts in a fixed order, the turns by time, the tool results
    by size."""
    seen = set()

    def walk(ns, pin):
        if not pin and ns and ns[0].group == "conversation":
            return
        ns.sort(key=lambda n: (not (pin and n.group == "attention" and n.kind == "group"),
                               n.tokens is None, -(n.tokens or 0), -(n.when_used or 0),
                               n.name.lower(), n.key))
        for n in ns:
            if id(n) not in seen:
                seen.add(id(n))
                walk(n.children, False)
    walk(nodes, top)
    return nodes


def _from_row(r, key, kind, group, name=None):
    """A Node with the numbers of a TokenRow. Its tokens are what is in the
    context (at the start): what loads only when used (deferred tools) is
    kept in when_used and never added to tokens or to a total."""
    t = _num(getattr(r, "at_start", None)) if r is not None else None
    return Node(key=key, name=name or (r.item if r is not None else key), kind=kind,
                group=group, tokens=t, estimate=bool(r is not None and r.estimate),
                at_start=_num(getattr(r, "at_start", None)),
                when_used=_num(getattr(r, "when_used", None)), ref=r,
                detail=getattr(r, "detail", "") or "")


def _group(gid, children, state="", note="", detail=""):
    tokens, est = _total(children)
    at, used = _sum_split(children)
    return Node(key=gid, name=GROUP_NAME[gid], kind="group", group=gid, state=state,
                tokens=tokens, estimate=est, at_start=at, when_used=used, note=note,
                detail=detail, children=children)


def _plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


# ---------------------------------------------------------------- inputs

def session_from_id(session_id):
    """(Session, folder) of a session id, unique id prefix or name
    (resolve.find_session), from the session list or its transcript, or
    (None, why)."""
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
          usage=None, parts=None, mcp=None, hooks=None, injections=None, now=None,
          conv=None, hook_runs=None):
    """Inventory of folder dir (project mode) or of session in it (session
    mode: a Session or SessionDetail). ctx: the folder's
    resolve.context_start (ContextStart, NOT_TRUSTED or UNKNOWN). Pass what
    is already computed so nothing runs twice: states (PluginState list of
    dir), expected (project: resolve.expected_skills), detail (session:
    SessionDetail with its tree), usage (resolve.token_usage, or
    resolve.remote_token_usage for a remote-control session), parts
    (resolve.session_token_parts), mcp (mcp_table rows, before or after
    mcp_with_context), hooks (hook_table rows), injections
    (sources.hook_injections), now (sources.context_now), conv
    (sources.conversation), hook_runs (sources.hook_run_counts)."""
    d = resolve._norm(dir)
    if isinstance(session, SessionDetail):
        detail, session = session, session.session
    smode = session is not None
    transcript = getattr(session, "transcript", None) if smode else None
    sid = getattr(session, "session_id", None) if smode else None
    c = ctx if isinstance(ctx, ContextStart) else None
    if states is None:
        states = resolve.overview(d, with_tokens=False).states
    if smode and detail is None:
        detail = resolve.session_diff(session)
    if usage is None:
        if smode and parts is None:
            parts = resolve.session_token_parts(transcript)
        usage = resolve.token_usage(d, ctx, sid, parts if smode else None)
        usage.transcript = transcript
    if mcp is None:
        mcp = resolve.mcp_table(d, transcript=transcript or None, states=states)
    mcp = resolve.mcp_with_context(mcp, c) if c is not None else mcp
    if hooks is None:
        hooks = resolve.hook_table(d, transcript=transcript or "" if smode else None,
                                   states=states)
    if smode and injections is None:
        injections = sources.hook_injections(transcript) if transcript else UNKNOWN
    if smode and now is None and transcript:
        now = sources.context_now(transcript)
    if smode and conv is None:
        conv = sources.conversation(transcript) if transcript else UNKNOWN
    if smode and hook_runs is None:
        hook_runs = sources.hook_run_counts(transcript) if transcript else UNKNOWN
    if not smode and expected is None:
        expected = resolve.expected_skills(d)

    mode = usage.mode if isinstance(usage, TokenUsage) and usage.mode == "remote" else (
        "session" if smode else "project")
    inv = Inventory(mode=mode, dir=d, name=_title(d, session), session_id=sid,
                    transcript=transcript, usage=usage,
                    notes=list(getattr(usage, "notes", []) or []))
    _measure(inv, c, ctx, smode, now)
    if smode and mode == "session":
        _session_limit(inv, c, conv)
    rows = list(getattr(usage, "rows", []) or [])
    by_id = {st.plugin.id: st for st in states}
    by_name = {st.plugin.name: st for st in states}
    plugin_nodes = _session_plugins(detail) if smode else {}

    system = _system(c, rows, smode, injections, hooks)
    groups = [
        _mcp(rows, mcp, d, smode, mode, c),
        _skills(rows, d, smode, detail, expected, by_id, by_name, c),
        _agents(rows, d, smode, detail, states),
        _claude_md(rows, smode),
        system,
        _hooks(hooks, smode, system, hook_runs),
        _plugins(states, c, smode, plugin_nodes),
    ]
    if smode and mode == "session":
        groups.append(_conversation(conv, inv, c, system))
    groups = [g for g in groups if g is not None]
    _add_up(inv, groups, smode and mode == "session")
    _when_used_notes(groups)
    extra = [_version_node(session)] if smode and mode == "session" else []
    attention = _attention(groups, [x for x in extra if x is not None])
    if attention is not None:
        groups.insert(0, attention)
    inv.nodes = sort_nodes(groups, top=True)
    inv.headline, inv.warn = _headline(inv, attention, smode)
    inv.headline_forms = [attention_text(attention.children, short=k) for k in (1, 2)] \
        if attention is not None else []
    if mode == "remote":
        # The point of a remote session's view: what p could save (before
        # the folder's own attention items, which stay pinned on top).
        head = _remote_headline(inv)
        if head is not None and (head[1] or attention is None):
            inv.headline, inv.warn, inv.headline_forms = head
    return inv


def _title(d, session):
    if session is None:
        return d
    return resolve.session_display(session)


def _measure(inv, c, ctx, smode, now):
    if c is not None:
        inv.max = c.max
    if not smode:
        inv.used_when = "at start"
        if c is not None:
            inv.used = c.total
        elif ctx is NOT_TRUSTED:
            inv.used_why = NOT_TRUSTED.text
        else:
            inv.used_why = "not measured: /context failed, timed out or is still running"
        return
    inv.used_when = "now"
    if isinstance(now, dict) and _num(now.get("tokens")) is not None:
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
        why = NOT_TRUSTED.text if ctx is NOT_TRUSTED else "not measured"
        inv.notes.append("Context limit: %s (it comes from /context in the folder)." % why)


def _model_base(model):
    """A model id without its window suffix ("claude-x[1m]" -> "claude-x")."""
    return model.split("[", 1)[0] if isinstance(model, str) else None


def _session_limit(inv, c, conv):
    """A session's context window is the folder's /context window only if
    the session used that model and never went past it: the transcript's
    model ids never say "[1m]", so a session that ran with a larger window
    (or another model) has a window cck does not know. Then max is None
    and max_why says why (no percentage is shown)."""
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


COUNTED = ("mcp", "skills", "agents", "claude-md", "system")   # groups with a total


def _when_used_notes(nodes, seen=None):
    """Say in the note what loads only when used (never in tokens): "1.2k
    when used"; a level whose rows all load only when used says it once,
    on its path row (the TUI's common state), so the rows do not."""
    seen = set() if seen is None else seen
    for n in nodes:
        if id(n) in seen:
            continue
        seen.add(id(n))
        if _num(n.when_used) and "when used" not in n.note and "when used" not in n.state:
            words = "%s when used" % _k(n.when_used)
            if n.tokens is not None:
                words = "%s more when used" % _k(n.when_used)
            n.note = words + ("; " + n.note if n.note else "")
        _when_used_notes(n.children, seen)


def _add_up(inv, groups, session):
    """Make the top-level totals add up to line 2. A session's Conversation
    is the rest of the context now (now minus the other groups); a
    project's groups add up to /context's total at the start, and what
    /context counts but no group shows is said in the notes."""
    counted = [g for g in groups if g.group in COUNTED and g.tokens is not None]
    rest = sum(g.tokens for g in counted)
    est = any(g.estimate for g in counted)
    conv = next((g for g in groups if g.group == "conversation"), None)
    if session and conv is not None and conv.kind == "group" and conv.children:
        if isinstance(inv.used, int) and counted:
            conv.tokens = max(0, inv.used - rest)
            conv.estimate = est
            conv.note = ""
            conv.detail = conv.detail.replace(CONV_SHARE_TODO, (
                "Tokens: the rest of the context now (%s) after the other groups (%s), "
                "so the groups add up to the total on line 2." % (
                    _fmt(inv.used), _fmt(rest))))
        else:
            conv.tokens = None
            conv.note = "start size not measured"
            conv.detail = conv.detail.replace(CONV_SHARE_TODO, (
                "Tokens: not known (the other groups were not measured, so the "
                "conversation's share of the context now cannot be told)."))
        return
    if isinstance(inv.used, int) and counted and rest != inv.used:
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
        n = _from_row(r, "system/" + r.item, "system", "system")
        if r.item == "System tools" and n.when_used is not None:
            n.state, n.state_short = "at start, rest when used", "partly"
            n.note = "%s more when used" % _k(n.when_used)
        elif r.state in ("at start", "loaded"):
            n.state = "at start" if not smode else "in context"
        elif r.state in ("measuring", "not measured"):
            n.state = r.state
        else:
            n.state = r.state or "at start"
        kids.append(n)
    buf = resolve.context_category(c, BUFFER) if c is not None else None
    if buf is not None:
        kids.append(Node(
            key="system/" + BUFFER, name=BUFFER, kind="buffer", group="system",
            tokens=_num(buf[0]), at_start=_num(buf[0]), reserved=True,
            state="reserved", note="kept free for compaction",
            detail="Claude Code keeps this much of the context window free so it can "
                   "compact the conversation before the window is full. It holds no "
                   "content, but it is not usable either (from /context).",
            ref={"category": BUFFER, "tokens": buf[0]}))
    kids += _injection_nodes(smode, injections, hooks)
    if not kids:
        return None
    state = "always in context" if smode else "at start"
    g = _group("system", kids, state=state,
                  note="plus %s reserved" % _k(buf[0]) if buf is not None else "",
                  detail="Claude Code's own prompt and tools, the instructions MCP "
                         "servers send, the space kept free for compaction and what "
                         "hooks add. The reserved space is not in the total.")
    g.state_short = "always" if smode else ""
    return g


def _owner_name(item, hooks, by_command=False):
    """Who sent a hook injection: the plugin or settings file of the
    configured hook with the same event and command, else the plugin of its
    hookKinds, else None."""
    cmd = item.get("command")
    for h, *_ in hooks if isinstance(hooks, list) else []:
        if cmd and h.command == cmd and h.event == item.get("event"):
            return h.origin
    if by_command:
        return None
    owner = item.get("owner")
    if isinstance(owner, str):
        name, _, mkt = owner.partition("@")
        if mkt == "claude_ai" or name.startswith("plugin_"):
            return "account plugin"
        return name
    return None


def _injection_nodes(smode, injections, hooks):
    if not smode:
        return [Node(
            key="system/" + INJECTIONS, name=INJECTIONS, kind="injection", group="system",
            state="not measured: hooks off", state_short="hooks off",
            note="/context runs with hooks off",
            detail="cck runs /context with hooks turned off, so what hooks add to a new "
                   "session is not in these numbers. Select a session to see what its "
                   "hooks added (from its transcript).")]
    if injections is UNKNOWN or not isinstance(injections, dict):
        return [Node(key="system/" + INJECTIONS, name=INJECTIONS, kind="injection",
                     group="system", state="not read: transcript unreadable",
                     state_short="not read",
                     detail="The session's transcript cannot be read, so what its hooks "
                            "added is not known.")]
    last = injections.get("compacts", 0)
    items = injections.get("items") or []
    # A plugin's hook is recorded with its command once and with Claude
    # Code's placeholder ("command hook 3") another time: name every record
    # of its hookKinds id after the one whose command matched.
    by_id = {}
    for it in items:
        name = _owner_name(it, hooks, by_command=True)
        if name and it.get("owner"):
            by_id.setdefault(it["owner"], name)
    agg = {}
    for it in items:
        owner = by_id.get(it.get("owner")) or _owner_name(it, hooks)
        event = it.get("event") or "hook"
        k = (event, owner)
        a = agg.setdefault(k, {"now": 0, "all": 0, "runs": 0, "runs_now": 0,
                               "commands": set()})
        a["all"] += it["chars"]
        a["runs"] += 1
        if it.get("command"):
            a["commands"].add(it["command"])
        if it.get("segment") == last:
            a["now"] += it["chars"]
            a["runs_now"] += 1
    out = []
    for (event, owner), a in agg.items():
        name = "%s hook%s" % (event, " (%s)" % owner if owner else "")
        est = resolve.estimate_tokens(a["now"]) if a["now"] else None
        n = Node(key="system/hook:%s:%s" % (event, owner or ""), name=name,
                 kind="injection", group="system", tokens=est, estimate=est is not None,
                 at_start=est if event == "SessionStart" else None,
                 when_used=est if event != "SessionStart" else None,
                 ref={"event": event, "owner": owner, "chars_now": a["now"],
                      "chars_all": a["all"], "runs": a["runs"],
                      "commands": sorted(a["commands"])})
        if a["now"]:
            n.state = "in context"
            n.note = "added %s" % _plural(a["runs_now"], "time")
            n.detail = ("What %s hooks%s added to this session's context, %s characters "
                        "since the last compaction (%s; tokens estimated at about %.0f "
                        "characters each). The text itself is not shown." % (
                            event, " of %s" % owner if owner else "",
                            "{:,}".format(a["now"]), _plural(a["runs_now"], "time"),
                            resolve.CHARS_PER_TOKEN))
        else:
            n.state, n.state_short = "compacted away", "compacted"
            n.note = "added %s before a compaction" % _plural(a["runs"], "time")
            n.detail = ("%s hooks%s added %s characters before the last compaction; "
                        "the compaction summary replaced it." % (
                            event, " of %s" % owner if owner else "",
                            "{:,}".format(a["all"])))
        if not owner:
            n.detail += " The transcript does not say which hook sent it."
        out.append(n)
    return out


# ---------------------------------------------------------------- MCP

def _mcp_pre(row):
    """The tool-name prefix of a mcp_table row (resolve.context_server)."""
    name, origin = row[0], row[1]
    if not isinstance(name, str):
        return None
    if isinstance(origin, str) and origin.startswith("plugin "):
        plugin = origin[len("plugin "):]
        server = name.split(":", 1)[1] if ":" in name else name
        return sources.mcp_tool_prefix("plugin_%s_%s" % (plugin, server))
    return sources.mcp_tool_prefix(name)


def _origin_text(origin):
    if not isinstance(origin, str):
        return "settings file unreadable"
    return origin.replace("approval unk", "approval not readable")


def _mcp(rows, mcp, d, smode, mode, c=None):
    servers = [r for r in rows if r.kind == "MCP"]
    by_pre = {}
    for r in servers:
        by_pre.setdefault(sources.mcp_tool_prefix(r.item), r)
    off = sources.disabled_mcp_servers(d)
    kids, used = [], set()
    for i, row in enumerate(mcp if isinstance(mcp, list) else []):
        name = row[0]
        pre = _mcp_pre(row)
        tok = by_pre.get(pre) if pre else None
        if tok is None and isinstance(name, str):
            tok = next((r for r in servers if r.item in (
                name, resolve.mcp_switch_name(row))), None)
        if tok is not None:
            used.add(id(tok))
        label = name if isinstance(name, str) else "unreadable entry (%s)" % _origin_text(
            row[1])
        n = _from_row(tok, "mcp/" + label, "server", "mcp", name=label)
        n.ref, n.target = tok, row
        switch = resolve.mcp_switch_name(row)
        is_off = None if switch is None else (UNKNOWN if off is UNKNOWN else switch in off)
        _mcp_state(n, row, tok, is_off, smode, mode)
        n.actions = ("o", "O", "e") if switch is not None else ("e",)
        n.switch_on = (not is_off) if isinstance(is_off, bool) else None
        n.children = _tools(tok, n.key)
        kids.append(n)
    for tok in servers:
        if id(tok) in used:
            continue
        name, plugin = _server_name(tok.item)
        n = _from_row(tok, "mcp/" + tok.item, "server", "mcp", name=name)
        _mcp_state(n, None, tok, None, smode, mode)
        if plugin and "plugin" not in n.note:
            n.note = "plugin %s%s" % (plugin, "; " + n.note if n.note else "")
        n.actions = ("e",)
        n.children = _tools(tok, n.key)
        kids.append(n)
    if not kids:
        return None
    on = sum(1 for k in kids if k.state.startswith("on"))
    offn = sum(1 for k in kids if k.state.startswith("off here"))
    parts = ["%d on" % on] if on else []
    if offn:
        parts.append("%d off here" % offn)
    if smode:
        loaded = sum(1 for k in kids if _has(k))
        parts = ["%d loaded" % loaded] + parts[1:] if loaded else parts
    g = _group("mcp", kids, state=", ".join(parts) or _plural(len(kids), "server"),
               detail="MCP servers for this folder and their tools. Tokens: the tools in "
                      "the context from the start; deferred tools (only their names until "
                      "Claude looks them up) are shown as \"when used\" and not added.")
    cat = resolve.context_category(c, "MCP tools") if c is not None else None
    if g.tokens is None and cat is not None and _num(cat[0]) is not None:
        # /context did not split them by server: the group has the total.
        g.tokens = g.at_start = cat[0]
        g.note = "at start, not split by server"
    return g


def _server_name(item):
    """(name as people know it, plugin or None) of a server known only by
    its tool prefix: "plugin_design_asana" -> ("asana", "design"),
    "claude_ai_Google_Drive" -> ("claude.ai Google Drive", None)."""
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
    for t in getattr(tok, "children", []) or []:
        n = _from_row(t, "%s/%s" % (key, t.item), "tool", "mcp")
        n.state = _token_state(t.state)
        n.actions = ("e",)
        out.append(n)
    return out


def _token_state(state):
    """A TokenRow state in inventory words."""
    return {"loaded": "loaded", "not loaded": "not in this session",
            "not recorded": "not compared: no record", "split unknown": "not split: totals only",
            "inferred at start": "at start (inferred)", "no tools": "no tools listed",
            "partly at start": "partly at start"}.get(state, state or "")


def _mcp_state(n, row, tok, is_off, smode, mode):
    actual = row[3] if row is not None else None
    origin = row[1] if row is not None else None
    notes = []
    if isinstance(origin, str):
        notes.append(_origin_text(origin))
    if row is not None and isinstance(row[2], str) and row[2].startswith("needs auth"):
        notes.append("needs sign-in")
    if mode == "remote" and tok is not None and row is None:
        n.state = _token_state(tok.state)
        n.note = "; ".join(notes)
        return
    if is_off is True:
        setting = "off here"
    elif is_off is UNKNOWN:
        setting = "on/off not readable"
    else:
        setting = "on"
    if row is not None and isinstance(origin, str) and origin.endswith("not approved"):
        setting = "not approved"
    if not smode:
        n.state = setting
        if tok is not None and tok.state in ("pending", "failed", "no tools"):
            n.note = "; ".join(notes + ["no tools listed by /context (%s)" % tok.state])
        elif tok is None and setting == "on":
            n.note = "; ".join(notes + ["not in /context"])
        else:
            n.note = "; ".join(notes)
        return
    loaded = (tok is not None and tok.loaded is True) or actual == "loaded"
    gone = tok is not None and tok.loaded is False and actual != "loaded"
    if actual == "failed":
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

def _skill_rows(rows):
    return [r for r in rows if r.kind == "skill"]


def _match_row(name, rows):
    for r in rows:
        if r.item == name or resolve._same_skill(r.item, name):
            return r
    return None


def _owner_of_ctx(r, c, by_name):
    """(owner key, name, PluginState | None) of a /context skill row."""
    info = next((s for s in (c.skills if c else []) if s["name"] == r.item), {})
    src = CTX_SOURCE.get(info.get("source"), None)
    plugin = info.get("plugin")
    if not plugin and ":" in r.item and src in ("plugin", "synced"):
        plugin = r.item.split(":", 1)[0]
    if plugin and plugin in by_name:
        st = by_name[plugin]
        return "plugin:" + st.plugin.id, st.plugin.name, st
    if src == "synced":
        return "plugin:" + SYNCED_SKILL_PREFIX, SYNCED_SKILL_PREFIX, None
    if src == "bundled":
        return "bundled", "Bundled with Claude Code", None
    if src in DIR_NAMES:
        return "dir:" + src, DIR_NAMES[src], None
    if plugin:
        return "plugin:" + plugin, plugin, None
    return "other", NOT_FOUND, None


# A loaded skill found only in another Claude Code version's program file
# (resolve.elsewhere_text): built in all the same.
BUILT_IN_ELSEWHERE = ("built in (Claude Code), loaded", "built in")
ELSEWHERE_NOTE = "found in another version's program file"
# A loaded skill cck cannot place: said plainly, not a call to action.
NOT_FOUND = "Source not found"
NOT_FOUND_STATE = ("loaded, source not found", "not found")
NOT_FOUND_KEYS = ("source not found: no plugin, skill folder or Claude Code version cck "
                  "examined has it; a restart does not change that",
                  "source not found: no plugin, skill folder or Claude Code version has it",
                  "source not found: a restart does not change it", "source not found")
NOT_FOUND_DETAIL = ("This session has it, but cck found no source for it: no installed "
                    "plugin or skill folder provides it, and the program file of no "
                    "Claude Code version cck has examined contains it. A restart does "
                    "not change that, so there is nothing to do about it.")


def _skill_state(leaf, agent=False):
    """(state, short, attention) of a session tree leaf."""
    redo = "restart" if not agent else "reload"
    act = {"yes": "loaded", "no": "not loaded"}.get(leaf.act, "not recorded")
    if leaf.diff == DIFF_ADD:
        return ("on, not loaded: %s" % redo, redo,
                "on here, but this session does not have it (%s adds it)" % (
                    "a restart" if not agent else "/reload-plugins or a restart"))
    if leaf.diff == DIFF_REMOVE:
        why = DROP_WHY.get(leaf.status, "off")
        return ("%s, still loaded: %s" % (why, redo), redo,
                "%s, but this session still has it (%s drops it)" % (
                    why, "a restart" if not agent else "/reload-plugins or a restart"))
    if leaf.diff == DIFF_UNEXPLAINED:
        # Nothing to do about it (a restart does not change it): not in
        # Needs attention; the reason is on the panel and the e page.
        return NOT_FOUND_STATE + ("",)
    if leaf.diff == resolve.DIFF_NOT_COMPARED:
        return ("%s, not compared: %s" % (act, NC_WHY.get(leaf.status, "source not known")),
                act if leaf.act != "unk" else "?", "")
    if leaf.status == resolve.ST_OVERRIDE:
        return "off: skillOverrides", "off", ""
    if leaf.act == "unk":
        return "on, not compared: no skill listing", "?", ""
    if leaf.exp == "yes":
        return ("on, %s" % act, act, "")
    return (act, act, "")


def _session_plugins(detail):
    """{plugin id: plugin TreeNode} of a session tree."""
    out = {}
    for g in getattr(detail, "tree", None) or []:
        if g.key == "group:plugins":
            for p in g.children:
                out[p.key[len("plugin:"):]] = p
    return out


def _session_skill_leaves(detail):
    """[(owner key, owner name, plugin id | None, leaf)] of the skill leaves
    of a session tree, by the group that controls them."""
    out = []
    ver = getattr(detail.session, "version", None)
    for g in detail.tree or []:
        if g.key == "group:attention":
            continue
        if g.key == "group:bundled":
            name = "Bundled with Claude Code" + (" %s" % ver if isinstance(ver, str) else "")
            out += [("bundled", name, None, x) for x in g.children if x.kind == "skill"]
        elif g.key == "group:plugins":
            for p in g.children:
                pid = p.key[len("plugin:"):]
                out += [(p.key, p.title, pid, x) for x in p.children if x.kind == "skill"]
        elif g.key == "group:yours":
            for dn in g.children:
                title = _short(dn.title) if dn.kind == "dir" else dn.title
                out += [(dn.key, title, None, x) for x in dn.children
                        if x.kind == "skill"]
        elif g.key == "group:other":
            out += [("other", NOT_FOUND, None, x) for x in g.children
                    if x.kind == "skill"]
    return out


def _override_state(s):
    """(state, short) of a skill whose skillOverrides value changes how it
    loads, or None: "off" and "user-invocable-only" leave it out of the
    listing Claude sees; "name-only" lists it without its description. (A
    value set on a plugin skill is ignored by Claude Code: said in the
    note.)"""
    ov = getattr(s, "override", None)
    if ov == "off":
        return "off: skillOverrides", "off"
    if ov == "user-invocable-only":
        return "only by /name: skillOverrides", "/name only"
    if ov == "name-only":
        return "on, name only: skillOverrides", "name only"
    return None


def _off_plugin_skills(by_id, add, owners):
    """Project mode: the skills of plugins that are off here (installed),
    under their plugin, off; Claude Code does not load them here."""
    have = {n.key for _, _, items in owners.values() for n in items}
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
            add(okey, st.plugin.name, st, n)


def _extra_skills(srows, d, by_id, used, add, owners):
    """Project mode: what resolve.extra_skill_groups adds to the expected
    skills: the skills bundled with Claude Code (on, off by
    disableBundledSkills, or unknown), under "Bundled with Claude Code",
    and skills or commands not loaded because one of the same name takes
    precedence (shadowed), under their folder."""
    try:
        groups = resolve.extra_skill_groups(list(by_id.values()), d)
    except (OSError, ValueError):
        return
    have = {n.key for _, _, items in owners.values() for n in items}
    for group in groups:
        if group is UNKNOWN:
            continue
        for s in group:
            bundled = s.source == LAYER_BUNDLED
            shadow = getattr(s, "shadowed_by", None)
            if not bundled and not shadow:
                continue    # in the expected skills already
            if s.source == LAYER_ACCOUNT:
                okey, oname = "plugin:" + SYNCED_SKILL_PREFIX, SYNCED_SKILL_PREFIX
            elif bundled:
                okey, oname = "bundled", "Bundled with Claude Code"
            else:
                okey, oname = "dir:" + s.source, DIR_NAMES.get(s.source, s.source)
            key = "skills/%s/%s" % (okey, s.name)
            if key in have:
                continue
            have.add(key)
            r = None if shadow else _match_row(s.name, srows)
            if r is not None:
                used.add(id(r))
            n = _from_row(r, key, "skill", "skills",
                          name=s.short if ":" in s.name else s.name)
            off = getattr(s, "off_by", None)
            ov = _override_state(s)
            if shadow:
                n.state, n.state_short = "not loaded: shadowed", "shadowed"
            elif ov is not None:
                n.state, n.state_short = ov
            elif off is None:
                n.state, n.state_short = "on", "on"
            elif off is UNKNOWN:
                n.state, n.state_short = \
                    "load state unknown: disableBundledSkills unreadable", "unknown"
            else:
                n.state, n.state_short = "off: disableBundledSkills", "off"
            n.ref = s
            n.note = s.description or ""
            n.actions = ("e",)
            add(okey, oname, None, n)


def _skills(rows, d, smode, detail, expected, by_id, by_name, c):
    srows = _skill_rows(rows)
    owners = {}   # key -> [name, PluginState | None, [Node]]
    used = set()

    def add(okey, oname, st, n):
        owners.setdefault(okey, [oname, st, []])[2].append(n)

    first = {}    # id(row) -> owner name that has its tokens

    def once(r, n, oname):
        """A /context row matched by two names of one skill (an account
        skill is listed as "anthropic-skills:x" and as its own plugin
        "x:x"): its tokens count under the first only."""
        if r is None:
            return
        if id(r) in first:
            n.tokens = n.at_start = n.when_used = None
            n.note = "counted under %s" % first[id(r)]
        else:
            first[id(r)] = oname

    if smode and detail is not None:
        for okey, oname, pid, leaf in _session_skill_leaves(detail):
            r = _match_row(leaf.title, srows)
            if r is not None:
                used.add(id(r))
            n = _from_row(r, "skills/%s/%s" % (okey, leaf.title), "skill", "skills",
                          name=leaf.short or leaf.title)
            n.state, n.state_short, n.attention = _skill_state(leaf)
            n.ref = leaf
            n.detail = leaf.reason or (r.detail if r is not None else "")
            n.note = leaf.description if leaf.description != resolve.NO_DESCRIPTION else ""
            b = (getattr(detail, "bundled", None) or {}).get(leaf.title)
            if okey == "bundled" and b is not None and b.found_in is not None \
                    and not leaf.diff:
                n.state, n.state_short = BUILT_IN_ELSEWHERE
                n.detail = "Loaded; %s." % resolve.elsewhere_text(b)
                n.note = ELSEWHERE_NOTE + ("; " + n.note if n.note else "")
            elif leaf.diff == DIFF_UNEXPLAINED:
                n.detail = NOT_FOUND_DETAIL
            n.actions = ("e",)
            once(r, n, oname)
            add(okey, oname, by_id.get(pid) if pid else None, n)
    elif expected is not None and expected is not UNKNOWN:
        for s, on in [(s, True) for s in expected.skills] + \
                [(s, False) for s in expected.excluded]:
            r = _match_row(s.name, srows)
            if r is not None:
                used.add(id(r))
            if s.plugin_id:
                st = by_id.get(s.plugin_id)
                okey, oname = "plugin:" + s.plugin_id, st.plugin.name if st else \
                    s.plugin_id.split("@", 1)[0]
            elif s.source in DIR_NAMES:
                st, okey, oname = None, "dir:" + s.source, DIR_NAMES[s.source]
            elif s.source == LAYER_ACCOUNT:
                st, okey, oname = None, "plugin:" + SYNCED_SKILL_PREFIX, SYNCED_SKILL_PREFIX
            else:
                st, okey, oname = None, "other", NOT_FOUND
            n = _from_row(r, "skills/%s/%s" % (okey, s.name), "skill", "skills",
                          name=s.short if ":" in s.name else s.name)
            n.state, n.state_short = ("on", "on") if on else ("off: skillOverrides", "off")
            if on and _override_state(s) is not None:
                n.state, n.state_short = _override_state(s)
            n.ref = s
            n.note = s.description or ""
            if getattr(s, "override_ignored", None) is not None:
                n.note = "skillOverrides %s ignored (plugin skill)%s" % (
                    s.override_ignored, "; " + n.note if n.note else "")
            n.actions = ("e",)
            if r is None and on:
                n.detail = "Expected to load here; /context does not list it, so its " \
                           "size is not measured."
            once(r, n, oname)
            add(okey, oname, st, n)
        _extra_skills(srows, d, by_id, used, add, owners)
        _off_plugin_skills(by_id, add, owners)
    for r in srows:
        if id(r) in used:
            continue
        okey, oname, st = _owner_of_ctx(r, c, by_name)
        same = next((x for _, _, items in owners.values() for x in items
                     if x.key == "skills/%s/%s" % (okey, r.item)), None)
        if same is not None:   # listed as off here, yet /context measured it
            same.tokens = same.at_start = _num(r.at_start)
            same.estimate = bool(r.estimate)
            same.detail += (" /context still listed it when it measured this folder "
                            "(before the setting changed?).")
            continue
        n = _from_row(r, "skills/%s/%s" % (okey, r.item), "skill", "skills",
                      name=r.item.split(":", 1)[1] if ":" in r.item and okey.startswith(
                          "plugin:") else r.item)
        if smode:
            n.state = {"loaded": "loaded", "not loaded": "on, not in this session"}.get(
                r.state, _token_state(r.state))
        else:
            n.state = "on"
        n.actions = ("e",)
        add(okey, oname, st, n)
    if not owners:
        return None
    kids = []
    for okey, (oname, st, items) in owners.items():
        o = _group_like("skills/" + okey, oname, "plugin" if okey.startswith("plugin:")
                        else "source", "skills", items)
        o.target, o.ref = st, st
        o.actions = ("o", "O", "e") if _togglable(st) else ("e",)
        o.state = _owner_state(items, smode, st)
        kids.append(o)
    leaves = [n for o in kids for n in o.children]
    g = _group("skills", kids, state="%s, %s" % (
        _count_state(leaves, smode), _plural(len(kids), "source")),
        detail="Skills by where they come from (a plugin or a skill folder). Tokens: "
               "their name and description, listed from the start (the full text "
               "loads when a skill runs and is not measured).")
    g.label = "%s (%d)" % (g.name, len(leaves))
    return g


def _group_like(key, name, kind, group, children):
    tokens, est = _total(children)
    at, used = _sum_split(children)
    return Node(key=key, name=name, kind=kind, group=group, tokens=tokens, estimate=est,
                at_start=at, when_used=used, children=children)


def _togglable(st):
    return st is not None and st.mark not in (MARK_READONLY, MARK_READONLY_OFF) \
        and st.mark is not UNKNOWN


def _plugin_setting(st):
    if st is None:
        return ""
    if st.mark is UNKNOWN:
        return "on/off not known: settings unreadable"
    words = MARK_STATE.get(st.mark, ("", ""))[0]
    return words


def _owner_state(items, smode, st):
    if not smode:
        setting = _plugin_setting(st)
        on = sum(1 for n in items if n.state == "on")
        base = "%d on" % on if on != len(items) else _plural(len(items), "skill")
        return "%s, %s" % (setting, base) if setting else base
    return _count_state(items, smode)


def _has(n):
    """Does the session have it (its state says loaded, still loaded...)?"""
    return "loaded" in n.state and "not loaded" not in n.state


def _count_state(items, smode):
    if not smode:
        on = sum(1 for n in items if n.state.startswith("on"))
        hidden = len(items) - on
        return "%d on" % on + (", %d off" % hidden if hidden else "")
    loaded = sum(1 for n in items if _has(n))
    redo = sum(1 for n in items if n.attention and ("restart" in n.state or
                                                    "reload" in n.state))
    parts = ["%d loaded" % loaded]
    if redo:
        parts.append("%d need restart" % redo)
    return ", ".join(parts)


# ---------------------------------------------------------------- agents

def _agents(rows, d, smode, detail, states):
    arows = [r for r in rows if r.kind == "agent"]
    kids, used = [], set()
    if smode and detail is not None:
        leaves = [x for x in resolve._leaves(detail.tree or []) if x.kind == "agent"]
        seen = set()
        for leaf in leaves:
            if leaf.key in seen:
                continue
            seen.add(leaf.key)
            r = next((x for x in arows if x.item == leaf.title), None)
            if r is not None:
                used.add(id(r))
            n = _from_row(r, "agents/" + leaf.title, "agent", "agents", name=leaf.title)
            n.state, n.state_short, n.attention = _skill_state(leaf, agent=True)
            if leaf.src == LAYER_BUNDLED:
                n.state, n.state_short = "built in, loaded", "built in"
                n.note = "listed with the system tools"
            n.ref, n.detail = leaf, leaf.reason
            n.actions = ("e",)
            kids.append(n)
    elif not smode:
        expected, _, _ = resolve._agent_sources(d, states)
        for name in expected:
            r = next((x for x in arows if x.item == name), None)
            if r is not None:
                used.add(id(r))
            n = _from_row(r, "agents/" + name, "agent", "agents", name=name)
            n.state, n.actions, n.ref = "on", ("e",), r
            n.note = resolve.LAYER_TEXT.get(expected[name][0], "") \
                if expected[name][2] is None else "plugin " + expected[name][2].split("@")[0]
            kids.append(n)
    for r in arows:
        if id(r) in used:
            continue
        n = _from_row(r, "agents/" + r.item, "agent", "agents")
        n.state = "on" if not smode else {"loaded": "loaded",
                                          "not loaded": "on, not in this session"}.get(
            r.state, _token_state(r.state))
        n.actions = ("e",)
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

def _claude_md(rows, smode):
    kids = []
    for r in rows:
        if r.kind != "CLAUDE.md":
            continue
        n = _from_row(r, "claude-md/" + r.item, "file", "claude-md")
        n.name = _short(r.item)
        n.ref, n.actions = r, ("e",)
        if r.state == "changed":
            # Often written by the session itself (auto-memory): nothing to
            # act on, so not in Needs attention and no "!".
            n.state, n.state_short = CHANGED_STATE
            n.detail = CHANGED_DETAIL
        elif r.state == "file gone":
            n.state, n.state_short = "read at start, file gone now", "gone"
        elif r.state == "not loaded":
            n.state, n.state_short = "not read by this session", "not read"
        elif r.state == "not recorded":
            n.state, n.state_short = "not compared: no record", "?"
        else:
            n.state = "read at start"
        kids.append(n)
    if not kids:
        return None
    changed = sum(1 for k in kids if k.state == CHANGED_STATE[0])
    return _group("claude-md", kids, state="%d changed" % changed if changed
                  else _plural(len(kids), "file"),
                  detail="CLAUDE.md and other memory files read at the start.")


def _short(path):
    if not isinstance(path, str):
        return str(path)
    h = sources.home()
    if h and (path == h or path.startswith(h.rstrip("/") + "/")):
        return "~" + path[len(h.rstrip("/")):]
    return path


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
            n = Node(key="hooks/%d" % i, name="hooks in %s" % h.origin, kind="hook",
                     group="hooks", state="not read: file unreadable",
                     state_short="not read", ref=row, actions=("e",),
                     detail="The hooks of %s cannot be read." % (h.path or h.origin))
            kids.append(n)
            continue
        cmd = resolve.command_text(h)
        match = "" if h.matcher in ("*", "", UNKNOWN) else " " + resolve.matcher_text(h)
        n = Node(key="hooks/%d" % i, name="%s%s (%s)" % (h.event, match, h.origin),
                 kind="hook", group="hooks", ref=row, actions=("e",))
        n.note = "runs %s" % cmd if isinstance(cmd, str) and cmd else "command not known"
        if isinstance(fired, int):
            runs += fired
            n.state = "on, ran %s" % _plural(fired, "time") if smode else "on"
            if not smode:
                n.note += "; ran %s in the newest session" % _plural(fired, "time")
            if isinstance(avg, int):
                n.note += ", %d ms on average" % avg
        elif fired is NA:
            n.state = "on, counted above" if smode else "on"
        elif smode and fires.get(h.event) and h.matcher in ("*", "") and \
                (counts.get("exact") or {}).get(h.event):
            # Every hook of an event without a matcher runs each time it fires.
            n.state = "on, ran %s" % _plural(fires[h.event], "time")
            n.note += "; counted from Claude Code's %s records" % h.event
        elif smode and fires.get(h.event):
            n.state, n.state_short = "on, runs not counted per hook", "on"
            n.note += "; Claude Code recorded %s hook runs without naming the hook" % h.event
        else:
            n.state = "on, no output recorded" if smode else "on"
            n.state_short = "on, quiet" if smode else ""
        link = inj.get((h.event, "cmd", h.command)) or inj.get((h.event, h.origin))
        if link is not None and h.event in INJECT_EVENTS:
            n.link = link.key
            link.link = link.link or n.key
            n.note += "; adds to the context (see System)"
        kids.append(n)
    if smode:
        total = counts.get("runs") if isinstance(counts.get("runs"), int) else runs
        total = max(total, runs)
        state = "%s recorded" % _plural(total, "run") if total else "no runs recorded"
        short = _plural(total, "run") if total else "no runs"
    else:
        state = short = "%d on" % len(kids)
    g = _group("hooks", kids, state=state,
                  detail="Hooks in effect here. What they add to the context is under "
                         "System (session view). Runs: Claude Code writes a record for "
                         "every Stop (with how many hooks ran) and, for other events, "
                         "only when a hook printed something; its records no longer name "
                         "the hook, so runs are counted per hook only where the event "
                         "tells them apart.")
    g.state_short = short
    return g


# ---------------------------------------------------------------- plugins

def _plugins(states, c, smode, plugin_nodes):
    kids = []
    for st in states:
        p = st.plugin
        n = Node(key="plugins/" + p.id, name=p.name, kind="plugin", group="plugins",
                 target=st, ref=st)
        n.actions = ("o", "O", "e") if _togglable(st) else ("e",)
        words, short = MARK_STATE.get(st.mark, ("on/off not known: settings unreadable",
                                                "?")) if st.mark is not UNKNOWN else (
            "on/off not known: settings unreadable", "?")
        n.state, n.state_short = words, short
        layer = LAYER_WORD.get(st.src) if isinstance(st.src, str) else None
        ver = p.version if isinstance(p.version, str) and p.version != "unknown" else None
        if ver and p.latest_status == LATEST_OUTDATED and isinstance(p.latest, str):
            ver += " (%s available: /plugin)" % p.latest
        count = getattr(st.usage, "count", None)
        used = ("never used" if count == 0 else "used %s" % _plural(count, "time")) \
            if _num(count) is not None else ""
        n.note = ", ".join(x for x in ("version " + ver if ver else "", used,
                                       "set in " + layer if layer else "") if x)
        if st.mark == MARK_MISSING:
            n.attention = "named in settings but not installed"
        share = resolve.context_plugin(c, p.name) if c is not None else None
        if share is not None and _num(share["start"]) is not None:
            n.tokens = n.at_start = share["start"]
            if share["mcp_all"] and share["mcp_start"] is not UNKNOWN \
                    and share["mcp_all"] > share["mcp_start"]:
                n.when_used = share["mcp_all"] - share["mcp_start"]
        elif share is not None:
            n.tokens = n.at_start = share["skills"] + share["agents"]
            if share["mcp_all"]:
                n.note += ("; " if n.note else "") + "MCP tools %s, at start or when used: " \
                    "not known" % _k(share["mcp_all"])
        elif _num(st.tokens) is not None:
            n.tokens = n.at_start = st.tokens
        if smode:
            node = plugin_nodes.get(p.id)
            on = st.effective is True
            loaded = node is not None and (node.loaded or node.agents_loaded)
            if on and loaded:
                n.state, n.state_short = "%s, loaded" % words, short
            elif on and node is not None and (node.expected or node.agents_expected):
                n.state, n.state_short = "%s, not loaded: restart" % words, "restart"
            elif st.effective is False and loaded:
                n.state, n.state_short = "%s, still loaded: restart" % words, "restart"
        kids.append(n)
    if not kids:
        return None
    on = sum(1 for k in kids if k.ref.effective is True)
    off = sum(1 for k in kids if k.ref.effective is False)
    words = ["%d on" % on, "%d off" % off]
    if len(kids) - on - off:
        words.append("%d not known" % (len(kids) - on - off))
    g = _group("plugins", kids, state=", ".join(words),
               detail="Installed plugins and their setting here. Their tokens are also "
                      "counted under Skills, Agents and MCP servers, so this group has "
                      "no total of its own.")
    g.tokens = g.at_start = g.when_used = None
    g.estimate = False
    g.note = "counted in other groups"
    return g


# ---------------------------------------------------------------- attention

def _attention(groups, extra=()):
    """The Needs attention group: only what the user can act on (a restart
    adds or drops skills, agents, MCP servers or plugins; an MCP server
    that failed; a plugin named in settings but not installed; an old
    Claude Code version, extra). A changed CLAUDE.md or memory file and a
    skill whose source is not found are not in it: nothing to do about
    them. None when empty."""
    found, seen = list(extra), set(id(n) for n in extra)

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
    g = Node(key="attention", name=ATTENTION, kind="group", group="attention",
             state="restart needed" if restart else "check", children=found,
             detail="Things to act on: a restart would add or drop items (the settings "
                    "changed since the session started), the session runs an older "
                    "Claude Code, an MCP server failed, or a plugin named in settings "
                    "is not installed. The same items are in their own groups.")
    return g


def _version_node(session):
    """A Needs attention item for a session on an older Claude Code than
    the newest installed, or None."""
    ver = getattr(session, "version", None)
    cur = resolve.version_behind(ver)
    if not cur:
        return None
    return Node(key="attention/version", name="Claude Code %s" % ver, kind="version",
                group="attention", state="older version: restart", state_short="restart",
                attention="this session runs Claude Code %s; %s is installed (a restart "
                          "moves it to %s)" % (ver, cur, cur),
                detail="The session runs Claude Code %s, older than the newest installed "
                       "(%s). %s." % (ver, cur, resolve.VERSION_NOTE % cur),
                actions=("e",))


def _headline(inv, attention, smode):
    if attention is not None:
        return attention_text(attention.children), True
    if smode:
        return "Matches its settings: nothing needs attention.", False
    if inv.used is None:
        return "Settings only; numbers %s." % inv.used_why, False
    return "Settings only: select a session to compare with what it loaded.", False


def _remote_headline(inv):
    """Line 3 of a running remote-control session: what denying the tools
    it did not pre-approve would save (p makes that profile), or None."""
    rem = getattr(inv.usage, "remote", None) or {}
    entry = rem.get("entry")
    if not isinstance(entry, dict) or "why" in entry or not entry.get("tools"):
        return None
    un = remote.unapproved(entry, (rem.get("session") or {}).get("allowed"))
    total = remote.remote_total(entry)
    if un:
        save = _k(sum(un.values()))
        return ("%s from remote-control; %d tools not pre-approved could save %s (p)" % (
            _k(total), len(un), save), True,
            ["%d not pre-approved: p saves %s" % (len(un), save), "p saves %s" % save])
    return ("%s tokens from remote-control; every tool is pre-approved" % _k(total), False,
            ["%s from remote-control" % _k(total)])


HEAD_KIND = {"skill": ("skill", "skills"), "agent": ("agent", "agents"),
             "server": ("MCP server", "MCP servers"), "plugin": ("plugin", "plugins"),
             "hook": ("hook", "hooks")}


def _why_word(n):
    """(needs a restart, what happened, in fewer words) of a Needs
    attention item, for the headline."""
    st = n.state
    if n.kind == "version":
        return True, "old", "old"
    if "not loaded: restart" in st or "not loaded: reload" in st:
        return True, "not loaded", "adds"
    if "still loaded" in st:
        return True, "turned off but still loaded", "drops"
    if "failed" in st:
        return False, "failed to start", ""
    if "not installed" in st:
        return False, "not installed", ""
    return ("restart" in st or "reload" in st), "to check", "to check"


def attention_text(items, short=0):
    """Line 3 for the Needs attention items: what they are, in words:
    "restart needed: old Claude Code 2.1.317, 2 skills not loaded; check:
    1 MCP server failed to start"; short 1: "restart needed: old Claude
    Code 2.1.317, adds 2 skills; check: 1 MCP server failed to start";
    short 2: "restart: old version, adds 2 skills; 1 to check"."""
    groups = {}
    for n in items:
        restart, why, verb = _why_word(n)
        groups.setdefault((restart, why, verb, n.kind), []).append(n)
    redo, check, nchk = [], [], 0
    rank = {"old": 0, "adds": 1, "drops": 2}
    for (restart, why, verb, kind), ns in sorted(
            groups.items(), key=lambda kv: (rank.get(kv[0][2], 3), kv[0][3])):
        one, many = HEAD_KIND.get(kind, ("item", "items"))
        noun = "%d %s" % (len(ns), one if len(ns) == 1 else many)
        if kind == "version":
            what = "old version" if short == 2 else "old " + ns[0].name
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
    """An ISO time in local time: "14:03" ("Dec 09 14:03" with day), or
    "?" when it cannot be read."""
    if not isinstance(iso, str):
        return "?"
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return "?"
    return t.strftime("%b %d %H:%M" if day else "%H:%M")


def _change(tokens, before):
    """(state, narrow state) of a turn's growth over before."""
    if before is None:
        return "first", "first"
    d = tokens - before

    def narrow(sign, n):
        # 6 columns at most: "-134.5k" becomes "-135k" (the state column is
        # narrow at 80 columns; the panel keeps the exact number)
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
    """What a turn did, in a few words: what the user sent before it and
    the tools it called ("user message, Read, Bash, 2 more")."""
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
    """The note of a turn: its tool calls that say more than the tool's
    name already in the row ("Read app.py", "Bash git status"); repeats
    counted ("Read app.py x2")."""
    out = []
    for t in turn.get("tools") or []:
        if t.get("target"):
            out.append(_call_text(t))
    counted = []
    for x in out:
        if x not in [c for c, _ in counted]:
            counted.append((x, out.count(x)))
    return ", ".join(c if k == 1 else "%s %d times" % (c, k) for c, k in counted)


def _call_text(t):
    """A tool call as shown: "Read app.py", "notion-fetch (Notion)"."""
    text = "%s %s" % (t["tool"], t["target"]) if t.get("target") else t["tool"]
    return "%s (%s)" % (text, t["server"]) if t.get("server") else text


def conversation_rows(conv):
    """The Context over time rows of sources.conversation(), oldest first:
    {"kind": "turn" | "compact", "n" (turn), "at", "tokens", "change"
    (tokens more than the row before, None for the first),
    "after_compact", "did", "turn" | "compact" (the source dict)}."""
    rows, before, compacts = [], None, list(conv.get("compacts") or [])
    after = False
    turns = conv.get("turns") or []
    for i in range(len(turns) + 1):
        while compacts and compacts[0]["after_turn"] <= i:
            cp = compacts.pop(0)
            rows.append({"kind": "compact", "n": None, "at": cp["at"], "tokens": cp["post"],
                         "change": cp["post"] - before if isinstance(cp["post"], int)
                         and before is not None else None,
                         "before": before if before is not None else cp["pre"],
                         "after_compact": False, "did": "compacted", "compact": cp})
            before = cp["post"] if isinstance(cp["post"], int) else None
            after = True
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
    """Is a tool result still in the context (not before the last
    compaction, or kept by it)?"""
    compacts = conv.get("compacts") or []
    if r["segment"] >= len(compacts):
        return True
    return r.get("uuid") is not None and r["uuid"] in (compacts[-1].get("kept") or [])


def largest_results(conv, top=CONV_TOP):
    """[(result dict, tokens, still in context)] of the top results by
    size (results with text only; images are not measured)."""
    rs = [(r, in_context(r, conv)) for r in conv.get("results") or [] if r["chars"]]
    # What is still in the context first (on a long session the biggest
    # ones were mostly compacted away), then the compacted ones.
    rs.sort(key=lambda x: (not x[1], -x[0]["chars"], x[0].get("turn") or 0))
    return [(r, resolve.estimate_tokens(r["chars"]), live) for r, live in rs[:top]]


def _conversation(conv, inv, c, system):
    base = dict(key="conversation", name=GROUP_NAME["conversation"], kind="group",
                group="conversation")
    if not isinstance(conv, dict):
        return Node(state="not read: transcript unreadable", state_short="not read",
                    detail="The session's transcript cannot be read, so its conversation "
                           "is not shown.", **base)
    rows = conversation_rows(conv)
    turns = conv.get("turns") or []
    compacts = conv.get("compacts") or []
    if not rows:
        return Node(state="no reply yet", label="%s (0 turns)" % base["name"],
                    detail="Claude has not replied in this session yet.", **base)
    cmax = inv.max if isinstance(inv.max, int) and inv.max else None
    now = rows[-1]["tokens"]
    peak = max((r["tokens"] for r in rows if isinstance(r["tokens"], int)), default=None)
    ncomp = len(compacts)

    # Context over time
    w = len(str(len(turns)))
    results_of = {}
    for r in conv.get("results") or []:
        if r.get("turn") is not None:
            x = results_of.setdefault(r["turn"], [0, 0])
            x[0] += 1
            x[1] += r["chars"]
    kids = []
    for r in rows:
        when = _local(r["at"])
        if r["kind"] == "compact":
            cp = r["compact"]
            how = {"auto": "(auto)", "manual": "(/compact)"}.get(cp["trigger"], "")
            n = Node(key="conversation/turns/compact%d" % len(kids), kind="compact",
                     group="conversation", tokens=_num(cp["post"]),
                     name="%s %s compacted%s" % (" " * w, when, " " + how if how else ""),
                     ref=r)
            if isinstance(cp["pre"], int) and isinstance(cp["post"], int):
                n.state, n.state_short = _change(cp["post"], cp["pre"])
            else:
                n.state = n.state_short = "size not recorded"
            n.note = "from %s to %s" % (_k(cp["pre"]), _k(cp["post"]))
            n.detail = ("Compaction at %s%s: Claude Code replaced the conversation so far "
                        "with a summary; the context went from %s to %s tokens. Tool "
                        "results before it are gone from the context (marked compacted "
                        "away under Largest tool results)." % (
                            _local(r["at"], True), {"auto": " (automatic, the context "
                                                    "was nearly full)", "manual":
                                                    " (asked for with /compact)"}.get(
                                cp["trigger"], ""),
                            _fmt(cp["pre"]), _fmt(cp["post"])))
            kids.append(n)
            continue
        t = r["turn"]
        state, short = _change(r["tokens"], r["before"])
        if r["after_compact"] and r["before"] is None:
            state, short = "after compaction", "after"
        n = Node(key="conversation/turns/%d" % t["n"], kind="turn", group="conversation",
                 name="%*d %s %s" % (w, t["n"], when, r["did"]), tokens=t["tokens"],
                 state=state, state_short=short, ref=r)
        calls = [_call_text(x) for x in t["tools"]]
        n.note = _calls_note(t)
        res = results_of.get(t["n"])
        sent = " and ".join(a + "s" if t["asked"].count(a) > 1 else a for a in t["asked"])
        n.detail = ("Reply %d of %d at %s: the context was %s tokens%s (%s). %s%s%s" % (
            t["n"], len(turns), _local(t["at"], True), _fmt(t["tokens"]),
            "" if r["change"] is None else ", %s %s from the %s before" % (
                "up" if r["change"] >= 0 else "down", _fmt(abs(r["change"])),
                "compaction" if r["after_compact"] else "reply"),
            "input %s, read from cache %s, written to cache %s" % (
                _fmt(t["input"]), _fmt(t["cache_read"]), _fmt(t["cache_made"])),
            "Before it: %s. " % sent if sent else "",
            "It called: %s. " % ", ".join(calls) if calls else "It called no tool. ",
            "Its tool results: %d, about %s tokens." % (
                res[0], _fmt(resolve.estimate_tokens(res[1]))) if res else ""))
        kids.append(n)
    pct = " (%d%% of %s)" % (int(round(100.0 * now / cmax)), _k(cmax)) \
        if cmax and isinstance(now, int) else ""
    # No total of its own: each reply's row has the whole context then.
    over = Node(key="conversation/turns", name="Context over time", kind="part",
                group="conversation", tokens=None, children=kids,
                state="now %s, peak %s" % (_k(now), _k(peak)),
                note=_plural(ncomp, "compaction") if ncomp else "no compaction",
                detail="The context size at each reply of this session (input plus "
                       "cache read plus cache written, as Claude Code recorded it), "
                       "oldest first, with the compactions where it shrank. Now %s "
                       "tokens%s, the most %s. %s" % (_fmt(now), pct, _fmt(peak),
                                                     SIDECHAIN_TEXT))

    # Largest tool results
    allr = conv.get("results") or []
    top = largest_results(conv)
    rk = []
    for i, (r, tok, live) in enumerate(top):
        where = "turn %d" % r["turn"] if r.get("turn") else "turn not known"
        n = Node(key="conversation/results/%d" % i, kind="result", group="conversation",
                 name=_call_text(r), tokens=tok, estimate=True, ref=r,
                 state=where if live else where + ", compacted away",
                 state_short="" if live else "compacted",
                 note="%s characters" % "{:,}".format(r["chars"]))
        n.detail = ("What %s returned%s: %s characters, about %s tokens (about %.0f "
                    "characters a token), at %s. %s The text itself is not shown." % (
                        r["tool"], " for " + r["target"] if r["target"] else "",
                        "{:,}".format(r["chars"]), _fmt(tok), resolve.CHARS_PER_TOKEN,
                        where, "It is still in the context." if live else
                        "A compaction after it replaced it with a summary, so it is no "
                        "longer in the context."))
        rk.append(n)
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
    state = "now %s%s, peak %s" % (_k(now), ", %d%% of limit" % int(round(
        100.0 * now / cmax)) if cmax and isinstance(now, int) else "", _k(peak))
    if ncomp:
        state += ", " + _plural(ncomp, "compaction")
    g = Node(state=state,
             state_short="now %s" % _k(now), children=[over, largest],
             label="%s (%s turn%s)" % (base["name"], "{:,}".format(len(turns)),
                                       "" if len(turns) == 1 else "s"),
             detail="This session's messages, tool calls and tool results, and the "
                    "tools and skills it loaded on the way. %s A turn is one reply of "
                    "Claude. %s" % (CONV_SHARE_TODO, SIDECHAIN_TEXT), **base)
    if conv.get("sidechain"):
        g.detail += " (%s skipped.)" % _plural(conv["sidechain"], "subagent record")
    return g


def _fmt(n):
    return "{:,}".format(n) if _num(n) is not None else "not recorded"


# ---------------------------------------------------------------- JSON / text

def node_json(n, deep=True):
    """A Node as JSON; the attention group's items without their children
    (they are listed in full in their own groups)."""
    pin = n.group == "attention" and n.kind == "group"
    return to_jsonable({
        "key": n.key, "name": n.name, "kind": n.kind, "group": n.group,
        "state": n.state, "tokens": n.tokens, "estimate": n.estimate,
        "at_start": n.at_start, "when_used": n.when_used, "reserved": n.reserved,
        "note": n.note, "attention": n.attention, "actions": list(n.actions),
        "link": n.link, "label": label(n),
        "children": [node_json(k, not pin) for k in n.children] if deep else []})


def inventory_json(inv):
    return to_jsonable({
        "mode": inv.mode, "dir": inv.dir, "name": inv.name, "session": inv.session_id,
        "transcript": inv.transcript, "used": inv.used, "max": inv.max,
        "max_why": inv.max_why,
        "used_when": inv.used_when, "used_why": inv.used_why, "headline": inv.headline,
        "warn": inv.warn, "nodes": [node_json(n) for n in inv.nodes], "notes": inv.notes})


def walk(nodes, depth=0):
    """(depth, node) of every node, depth first; the attention group's
    items once more right under it, without their children."""
    for n in nodes:
        yield depth, n
        if n.group == "attention" and n.kind == "group":
            for k in n.children:
                yield depth + 1, k
            continue
        yield from walk(n.children, depth + 1)
