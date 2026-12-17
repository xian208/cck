"""cck skill on|off and cck mcp on|off: the TUI's o on a skill or an MCP server row."""

import difflib
import json
import os
import shlex
import sys

from . import ask, mcpswitch, profiles, remote, resolve, sources
from .model import UNKNOWN, PluginState, Skill

BACKUP_LINE = "Backup first: ~/.cache/cck/backup/"


# The batch items of a skill and of an MCP server row: shared with the TUI's o
# (App._batch_item). Each fills it (a dict) and returns it, or returns
# (kind, name, why) when the row cannot be changed.

def server_item(it, n, on, off_now):
    """An MCP server row; off_now: sources.disabled_mcp_servers of the folder."""
    if off_now is UNKNOWN:
        return ("mcp", n.name, "~/.claude.json cannot be read here")
    switch, origin = resolve.mcp_switch_name(n.target), n.target[1]
    it.update(kind="mcp", switch=switch, connector=origin == resolve.MCP_CONNECTOR,
              where="~/.claude.json disabledMcpServers")
    if origin.startswith("plugin ") and not on:
        it["note"] = ("only %s, this server of the plugin %s; for the whole plugin "
                      "(its skills too) press o on the plugin row" % (
                          switch, origin[len("plugin "):]))
    return it


def skill_item(it, n, on, d, layers):
    """A skill row; layers: sources.read_settings_layers (None: read them when needed)."""
    plan = resolve.skill_switch_plan(n.target, d, on, layers)
    if plan is None:
        return ("skill", n.name, ".claude/settings.local.json here cannot be read")
    if not on:
        where = ".claude/settings.local.json skillOverrides"
    elif plan["how"] == "delete":
        where = 'settings.local.json: remove "off"'
    else:
        where = 'settings.local.json: set "on" (beats %s settings)' % plan["layer"]
        it["note"] = "the %s settings turn it off too, or cannot be read" % plan["layer"]
    it.update(kind="skill", plan=plan, where=where)
    return it


def loss_notice(items):
    """What a batch that turns claude-code-remote off takes away, as lines; else []."""
    off = any(it["kind"] == "mcp" and it["switch"] == remote.REMOTE_SERVER and not it["on"]
              for it in items)
    return remote.server_off_lines() if off else []


def skill_main(args, out):
    """cck skill on|off NAME... [--dir D] [--yes] [--dry-run] [--json]."""
    return _main("skill", args, out)


def mcp_main(args, out):
    """cck mcp on|off NAME... [--dir D] [--yes] [--dry-run] [--json]."""
    if not args.names:
        sys.stderr.write("cck: mcp %s needs the names of the servers (cck mcp lists them)\n"
                         % args.action)
        return 2
    return _main("mcp", args, out)


def _rows(inv, kind):
    """[(node, owner)] of every row of this kind ("skill" | "server") in the tree,
    once each; owner: the plugin row above it, or None."""
    out, seen = [], set()

    def walk(nodes, owner):
        for n in nodes:
            if n.group == "attention" and n.kind == "group":
                continue   # the same nodes are in their own groups
            if n.kind == kind and id(n) not in seen:
                seen.add(id(n))
                out.append((n, owner))
            walk(n.children, n if isinstance(n.target, PluginState) else owner)
    walk(inv.nodes, None)
    return out


def _names(n):
    """The names a row answers to."""
    names = {n.name}
    if isinstance(n.target, Skill):
        names.add(n.target.name)
    elif n.kind == "server" and n.target is not None:
        switch = resolve.mcp_switch_name(n.target)
        if switch:
            names.add(switch)
    return names


def _cannot_why(kind, n, owner, on):
    """Why o does not switch row n (it has no on/off cck can write)."""
    if kind == "skill" and owner is not None:
        p = owner.target.plugin
        return "belongs to the plugin %s; to turn the whole plugin %s: claude plugin %s %s" % (
            p.name, "on" if on else "off", "enable" if on else "disable", p.id)
    if kind == "skill":
        return resolve.skill_switch_blocker(n.target) or "cck cannot switch it here"
    if n.target is None or resolve.mcp_switch_name(n.target) is None:
        return "cck cannot switch this server (it has no name in ~/.claude.json)"
    return "its state here cannot be read, so cck does not switch it"


def find(kind, names, d, on, inv):
    """(items, already, cannot) for turning names on (on) or off in folder d:
    items as the TUI's batch builds them, already: names in that state now,
    cannot: [(name, why)]."""
    rows = _rows(inv, "skill" if kind == "skill" else "server")
    off_now = sources.disabled_mcp_servers(d) if kind == "mcp" else set()
    layers = sources.read_settings_layers(d) if kind == "skill" and on else None
    items, already, cannot, seen = [], [], [], set()
    for name in names:
        found = [(n, o) for n, o in rows if name in _names(n)]
        if not found:
            close = difflib.get_close_matches(name, sorted({x for n, _ in rows
                                                            for x in _names(n)}), 3)
            cannot.append((name, "no %s of that name here%s" % (
                "skill" if kind == "skill" else "MCP server",
                "; close: " + ", ".join(close) if close else "")))
            continue
        if len({n.key for n, _ in found}) > 1:
            cannot.append((name, "several match: %s; give the full name" % ", ".join(
                sorted({n.target.name if isinstance(n.target, Skill) else n.key
                        for n, _ in found}))))
            continue
        n, owner = found[0]
        now = resolve.node_switch(n)
        if now is None:
            cannot.append((name, _cannot_why(kind, n, owner, on)))
            continue
        sid = resolve.switch_id(n)
        if sid in seen:   # the same switch named twice
            continue
        seen.add(sid)
        if now is on:
            already.append(name)
            continue
        tokens = n.at_start if isinstance(n.at_start, int) else n.tokens
        it = {"name": name, "on": on, "tokens": tokens, "estimate": n.estimate,
              "note": "", "keys": [n.key]}
        it = server_item(it, n, on, off_now) if kind == "mcp" else \
            skill_item(it, n, on, d, layers)
        if isinstance(it, tuple):
            cannot.append((name, it[2]))
            continue
        items.append(it)
    return items, already, cannot


def _running(d):
    """The sessions running in exactly folder d, or UNKNOWN."""
    sessions = resolve.session_list()
    if not isinstance(sessions, list):
        return UNKNOWN
    real = os.path.realpath(d)
    return [s for s in sessions if s.cwd and os.path.realpath(s.cwd) == real]


def write(kind, d, items):
    """The one guarded write of the batch: the writer's result."""
    if kind == "skill":
        return profiles.set_skill_overrides(
            d, {it["plan"]["key"]: it["plan"]["value"] for it in items})
    return mcpswitch.set_disabled_many(d, {it["switch"]: not it["on"] for it in items})


def failure_text(res, home):
    """Why the write failed, with the backup when there is one."""
    from .tui import short_path
    backup = "; backup: %s" % short_path(res["backup"], home) if res.get("backup") else ""
    if res.get("changed"):
        return "%s (the file may have changed%s)" % (res["message"], backup)
    return "%s (nothing written%s)" % (res["message"], backup)


def _item_json(it):
    out = {k: it[k] for k in ("name", "kind", "on", "tokens", "estimate", "where", "note")}
    if it["kind"] == "mcp":
        out.update(switch=it["switch"], connector=it["connector"])
    else:
        out.update(key=it["plan"]["key"], value=it["plan"]["value"])
    return out


class _Null:
    def write(self, _text, *_values):
        pass


class _Clean:
    """A writer for text from settings files and plugin manifests (names, notes,
    messages). write(fmt, *values): each str value loses its control and bidi
    characters, newlines too, so one value cannot forge a line; fmt is cck's own.
    Every line of the result is cleaned again (fmt's newlines kept)."""

    def __init__(self, out, clean):
        self.out, self.clean = out, clean

    def write(self, text, *values):
        if values:
            text = text % tuple(self.clean(v) if isinstance(v, str) else v
                                for v in values)
        return self.out.write("\n".join(self.clean(x) for x in str(text).split("\n")))

    def flush(self):
        self.out.flush()


def _main(kind, args, out):
    from . import tui  # tui imports this module
    on = args.action == "on"
    word = "on" if on else "off"
    d = os.path.abspath(args.dir or ".")
    home = sources.home()
    here = tui.short_path(d, home)
    label = "skill" if kind == "skill" else "mcp"
    inv = resolve.inventory(d, resolve.context_start(d))
    items, already, cannot = find(kind, args.names, d, on, inv)
    doc = {"dir": d, "kind": kind, "action": word, "items": [_item_json(it) for it in items],
           "already": already, "cannot": [{"name": n, "why": w} for n, w in cannot]}

    def done(code, result=None):
        if args.json:
            if result is not None:
                doc["result"] = result
            out.write(json.dumps(doc, indent=2) + "\n")
        return code

    text = _Null() if args.json else _Clean(out, tui.clean)
    err = _Clean(sys.stderr, tui.clean)
    for name in already:
        text.write("%s is already %s in %s\n", name, word, here)
    for name, why in cannot:
        text.write("cannot: %s" + (" " if why.startswith("belongs") else ": ") + "%s\n",
                   name, why)
    if cannot:
        text.write("Nothing changed.\n")
        return done(1)
    if not items:
        return done(0)
    lost = loss_notice(items)
    if lost:
        doc["notice"] = "\n".join(lost)
    width = max(len(tui.clean(it["name"])) for it in items)
    text.write("Turn %s in %s:\n", word, here)
    for it in items:
        tok = "" if it["tokens"] is None else "%s tokens" % tui.token_num(
            it["tokens"], it["estimate"])
        line = "  %-6s %-*s  %s" % (label, width, tui.clean(it["name"]), "  ".join(
            tui.clean(x) for x in (tok, it["where"]) if x))
        text.write("%s\n", line.rstrip())
        if it["note"]:
            text.write("         (%s)\n", it["note"])
    for note in tui.shared_write_notes(d, {it["kind"] for it in items}, home):
        text.write("%s\n", note)
    running = _running(d)
    if not isinstance(running, list):   # UNKNOWN: claude agents failed
        running = []
        restart = ("Running sessions here (not known: claude agents failed) keep the old "
                   "setting until restarted")
    else:
        restart = "Running sessions here keep the old setting until restarted (%d running%s)" \
            % (len(running), ": cck restart" if running else "")
    if kind == "mcp" and running:
        restart += ("; until then one\nmight write the old setting back (not tested): run "
                    "cck restart after this")
    text.write(restart + ".\n")
    for it in items:
        if it["kind"] == "mcp" and it["connector"] and not on:
            text.write("\n".join(tui.mcp_account_steps(tui.clean(it["name"]))) + "\n")
    text.write(BACKUP_LINE + "\n")
    if lost:
        text.write("\n" + "\n".join(tui.set_apart(lost, 78)) + "\n\n")
    if args.dry_run:
        return done(0)
    what = "turn %s %s" % ("skills" if kind == "skill" else "MCP servers", word)
    if not ask.confirm("Apply?", args.yes, what, err=err):
        if not ask.is_terminal():
            return done(2)
        text.write("Nothing changed.\n")
        return done(1)
    res = write(kind, d, items)
    result = {k: res.get(k) for k in ("ok", "changed", "backup", "message")}
    listed = ", ".join(tui.clean(it["name"]) for it in items)
    if not res["ok"]:
        err.write("cck: could not turn %s %s: %s\n", word, listed, failure_text(res, home))
        return done(1, result)
    text.write("%s turned %s in %s only; cck %s %s %s undoes it\n", listed, word, here,
               label, "off" if on else "on",
               " ".join(shlex.quote(tui.clean(it["name"])) for it in items))
    return done(0, result)
