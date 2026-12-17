"""Command line entry for cck (cck --help lists the subcommands)."""

import argparse
import dataclasses
import json
import os
import shlex
import shutil
import sys

from . import (
    __version__,
    disk,
    profiles,
    remote,
    resolve,
    restartcmd,
    restarts,
    sources,
    switchcmd,
    trigger,
    tui,
    wrap,
)
from .model import DIFF_UNEXPLAINED, LAYER_BUNDLED, NOT_TRUSTED, UNKNOWN, ContextStart
from .sources import _plural


def _print_json(obj, out):
    json.dump(resolve.to_json(obj), out, indent=2, ensure_ascii=False)
    out.write("\n")


def _width():
    return max(60, min(120, shutil.get_terminal_size((80, 24)).columns))


def _wrapped(text, indent="", width=None):
    return "\n".join(indent + x for x in tui.wrap(text, (width or _width()) - len(indent)))


def _note(out, *texts):
    """A blank line, then each text wrapped to the terminal."""
    out.write("\n%s\n" % "\n".join(_wrapped(t) for t in texts))


def _col(cells, i, head, cap=None):
    """The width of column i: its widest cell (after tui.clean), at most cap."""
    w = max([len(head)] + [tui.dwidth(tui.clean(c[i])) for c in cells])
    return min(cap, w) if cap else w


def _short(path, home, width=None):
    """tui.short_path without control characters."""
    return tui.clean(tui.short_path(path, home, width))


# JSON keys of extra_skill_groups(), in its order (resolve.GROUP_SOURCES).
GROUP_KEYS = ("user", "project", "user_commands", "project_commands", "account", "bundled")
_LABEL_FORMAT = {
    resolve.LABEL_BUNDLED_UNKNOWN: lambda v: "disableBundledSkills unknown",
    resolve.LABEL_BUNDLED_OFF: lambda v: "off: disableBundledSkills in %s" % v,
    resolve.LABEL_OVERRIDE: lambda v: v,
    resolve.LABEL_IGNORED: lambda v: "ignored %s" % v,
    resolve.LABEL_SHADOWED: lambda v: "shadowed by %s" % resolve.shadow_text(v),
    resolve.LABEL_SEEN: lambda v: "seen in %s" % resolve.seen_text(v),
}
SEARCH_LEGEND = ("skill: name (skillOverrides value) [uses: Nx = used N times, "
                 "none = no skillUsage entry, unk = unknown]")


def _skill_label(s):
    """'name' then each resolve.skill_label_parts in parentheses: 'name (off)'."""
    return s.name + "".join(" (%s)" % _LABEL_FORMAT[k](v)
                            for k, v in resolve.skill_label_parts(s))


def group_lines(groups, width):
    """Short lines for the skill groups that are not plugins."""
    lines = []
    for src, group in zip(resolve.GROUP_SOURCES, groups):
        title = tui._group_title(src)
        if group is resolve.UNKNOWN:
            lines.append("%s: unknown" % title)
        elif group:
            text = "%s (%d): %s" % (title, len(group), ", ".join(_skill_label(s) for s in group))
            lines += [x if i == 0 else "    " + x.lstrip()
                      for i, x in enumerate(tui.wrap(text, width))]
    return lines


def cmd_overview(args, out):
    warm = resolve.prefetch_bundled()
    ov = resolve.overview(args.dir)
    warm.join()
    groups = resolve.extra_skill_groups(ov.states, ov.dir)
    stale = resolve.stale_indexes(ov.states)
    if args.json:
        data = resolve.to_json(ov)
        data["skill_groups"] = {k: resolve.to_json(g) for k, g in zip(GROUP_KEYS, groups)}
        data["stale_indexes"] = [{"marketplace": m, "days": n} for m, n in stale]
        _print_json(data, out)
        return 0
    w = _width()
    out.write("%s\n%s\n" % (_short(ov.dir, sources.home()), ov.summary))
    if stale:
        out.write(resolve.stale_text(stale) + "\n")
    out.write(tui.plugin_header(w).rstrip() + "\n")
    for st in ov.states:
        out.write(tui.plugin_row_text(st, w).rstrip() + "\n")
    extra = group_lines(groups, w)
    if extra:
        out.write("\n" + "\n".join(extra) + "\n")
    out.write("\n%s\n%s\n" % (tui.LEGEND_HOME if ov.is_home else tui.LEGEND_PLUGINS,
                               tui.LEGEND_SRC))
    return 0


SESSION_HELP = ("its name as cck shows it, exact, in quotes; or its id or an id "
                "prefix")


def _find_session(value):
    """The transcript a --session value names, or None after saying why."""
    t, why = resolve.find_session(value)
    if t is None:
        sys.stderr.write("cck: %s\n" % tui.clean(why))
    return t


def _session_words(transcript):
    """The session of a transcript as the text output names it (never its id)."""
    return tui.clean(resolve.session_display(resolve.transcript_session(transcript)))


def cmd_sessions(args, out):
    details = resolve.session_details()
    query = " ".join(getattr(args, "query", None) or [])
    if query and details is not UNKNOWN:
        terms = resolve.query_terms(query)
        details = [d for d in details if resolve.matches(
            terms, resolve.session_display(d.session), d.session.session_id, d.session.cwd or "")]
    if args.json:
        _print_json({"sessions": details}, out)
        return 0
    if details is UNKNOWN:
        out.write("sessions: unknown (claude agents --json failed)\n")
        return 0
    home = sources.home()
    vers = [tui.unk(d.session.version) or resolve.version_text(d.session.version)
            for d in details]
    vw = max([8] + [len(v) for v in vers])
    names = [resolve.session_display(d.session) for d in details]
    nw = _col([(n,) for n in names], 0, "name", 44)
    # cwd varies in width, so it comes last; no id column (--json has it).
    row = "%s %-11s %-5s %-" + str(vw) + "s %-10s %-16s %s\n"
    out.write(row % (tui.fit("name", nw), "kind", "state", "version", "tmux",
                     "pending", "cwd"))
    behind = None
    for d, ver, name in zip(details, vers, names):
        s = d.session
        behind = behind or resolve.version_behind(s.version)
        out.write(row % (
            tui.fit(tui.clean(name), nw), tui.unk(s.kind) or s.kind,
            tui.fmt_state(s.state), ver,
            tui.unk(s.tmux) or str(s.tmux), tui.fmt_pending(s.pending),
            _short(s.cwd, home)))
        out.write("  %s\n" % tui.mcp_text(d))   # as in the TUI description bar
        note = tui.reload_note(s)
        if note:
            out.write("  %s\n" % (tui.RELOAD_NOTE_TEXT % note))
        for line in resolve.plugin_loads_lines(d, unknown=False):
            out.write("  %s\n" % line)
        for text, cmd in resolve.remote_off_lines(s.pid, s.cwd):
            out.write("  ! %s\n" % tui.clean(text) + ("    %s\n" % tui.clean(cmd)
                                                      if cmd else ""))
        if s.relisting:   # the tree would say "0/n loaded"
            out.write("  %s; Claude Code records it only then.\n" % tui.RELISTING_LONG)
            continue
        for line in tree_lines(d, home, _width()):
            out.write(line + "\n")
    if behind:
        out.write("\nOlder sessions: " + resolve.VERSION_NOTE % behind + ".\n")
    out.write("\n%s\n%s\n" % (tui.LEGEND_SESSION, tui.LEGEND_SRC))
    return 0


GROUP_TITLES = {"plugins": "Plugins", "yours": "Your skills & commands",
                "your-agents": "Your agents"}


def tree_lines(detail, home, width):
    """The session's skills and agents grouped by who controls them, with NEEDS
    ATTENTION by reason."""
    leaves = detail.leaves
    lines = []
    att = [x for x in leaves if x.diff and x.diff != DIFF_UNEXPLAINED]
    if att:
        lines.append("  %s (%d)" % (resolve.ATTENTION, len(att)))
        if detail.diffs is not UNKNOWN:
            lines += pending_lines([x for x in detail.diffs if x.kind != DIFF_UNEXPLAINED])
        lines += not_compared_lines(detail.not_compared)
    groups = {"bundled": []}   # always shown
    for x in leaves:
        groups.setdefault(resolve.leaf_group(x), []).append(x)
    for g in (g for g in resolve.LEAF_GROUPS if g in groups):
        xs = groups[g]
        if g not in GROUP_TITLES:   # bundled, built-in agents, source not found
            title = xs[0].owner_title if xs else resolve.bundled_title(detail)
            lines.append("  " + _count_line(title, xs, None if g == "other" else
                                            LAYER_BUNDLED))
            lines += ["    " + x for x in tui.wrap(", ".join(x.title for x in xs), width - 4)
                      if xs]
            if g == "other" and detail.diffs is not UNKNOWN:
                # why cck found no source (a restart does not change it)
                lines += pending_lines([x for x in detail.diffs
                                        if x.kind == DIFF_UNEXPLAINED])
            continue
        lines.append("  " + _count_line(GROUP_TITLES[g], xs))
        owners = {}
        for x in xs:
            owners.setdefault(x.owner, []).append(x)
        lines += ["    " + _owner_line(ys, detail, home) for ys in owners.values()]
    return lines


def _owner_line(leaves, detail, home):
    """A plugin or a directory of the session tree: its count, source and diffs."""
    x = leaves[0]
    if x.plugin:
        info = detail.plugins.get(x.plugin) or {}
        title = "%s %s" % (tui.fmt_mark(info["mark"]) if info.get("mark") is not None
                           else "", info.get("name", x.owner_title))
        load = detail.plugin_loads.get(x.plugin)
        if load is not None:
            title += " " + resolve.loaded_version_text(load)
        elif info.get("version") is not None:
            title += " " + tui.fmt_version(info["version"])
        return _count_line(title.strip(), leaves, info.get("src"))
    return _count_line(_short(x.owner_title, home), leaves, x.owner[len("dir:"):])


def _count_line(title, leaves, src=None):
    """"<title>  k/n loaded  [src]  +1 -2" of leaves."""
    text = "%s  %s loaded" % (title, resolve.count_text(leaves))
    if src is not None:
        text += "  [%s]" % tui.fmt_src(src)
    diffs = [x.diff for x in leaves if x.diff]
    agg = " ".join("%s%d" % (k, diffs.count(k)) for k in resolve.DIFF_ORDER if k in diffs)
    return text + ("  " + agg if agg else "")


def pending_lines(diffs):
    """Diffs grouped by kind, source and reason."""
    groups = {}
    for x in diffs:
        item = getattr(x, "item", "skill")
        groups.setdefault((x.kind, tui.fmt_src(x.src), x.reason, item), []).append(x.name)
    lines = []
    for (kind, src, reason, item), names in groups.items():
        what = names[0] if len(names) == 1 else "%d %ss: %s" % (
            len(names), item, ", ".join(names))
        if item == "agent" and len(names) == 1:
            what = "agent " + what
        lines += ["    %s %s  [%s]" % (kind, what, src), "        " + reason]
    return lines


def not_compared_lines(items):
    """Names the diff could not judge, grouped by reason."""
    groups = {}
    for x in items or []:
        groups.setdefault(x.reason, []).append(
            "agent " + x.name if getattr(x, "item", "skill") == "agent" else x.name)
    lines = []
    for reason, names in groups.items():
        lines += ["    not compared: %s" % ", ".join(names), "        " + reason]
    return lines


def cmd_explain(args, out):
    ex = resolve.explain(args.name, args.dir)
    if args.json:
        _print_json(ex, out)
    else:
        out.write(ex.summary + "\n")
        for line in tui.layer_lines(ex.layers, lambda p: p, inline=True):
            out.write("  " + line + "\n")
    return 1 if ex.kind == "unknown" else 0


def cmd_search(args, out):
    args.query = " ".join(args.query)   # unquoted words: one query, all must match
    hits = resolve.search(args.query, args.dir)
    if args.json:
        _print_json({"query": args.query, "dir": os.path.abspath(args.dir), "hits": hits},
                    out)
        return 0
    if not hits:
        out.write("no plugin or skill matches %r %s\n" % (args.query,
                                                         tui.BUNDLED_SEARCH_NOTE))
        return 0
    w = _width()
    for h in hits:
        if h.state is not None:
            p = h.state.plugin
            out.write("%s %s  src: %s\n" % (tui.fmt_mark(h.state.mark), p.id,
                                            tui.fmt_src(h.state.src)))
            if p.description:
                out.write("      %s\n" % tui.fit(p.description, w - 6).rstrip())
            if p.mcp_servers:
                out.write("      MCP servers: %s\n" % ", ".join(p.mcp_servers))
        else:
            src = h.skills[0].source if h.skills else ""
            out.write("    (%s)\n" % tui._group_title(src))
        for s in h.skills:
            head = "      %s [%s]: " % (_skill_label(s), tui.fmt_count(s.usage))
            # The rest of the line, but at least 30 columns of description.
            dw = max(30, w - tui.dwidth(tui.clean(head)))
            out.write(head + tui.fit(s.description, dw).rstrip() + "\n")
    home = resolve._is_home(resolve._norm(args.dir))
    out.write("\n%s\n%s\n%s\n" % (tui.LEGEND_HOME if home else tui.LEGEND_PLUGINS,
                                   tui.LEGEND_SRC, SEARCH_LEGEND))
    return 0


UNUSED_NOTE = ("Candidates only: on here, never used (pluginUsage 0), with skills or "
               "tokens. installed/last is lastUsedAt, which for a plugin never used is "
               "its install time. LSP-only, built-in and account plugins are not "
               "listed.")


def cmd_unused(args, out):
    cands = resolve.unused_candidates(args.dir)
    total, unknown = resolve.unused_total(cands)
    if args.json:
        _print_json({"dir": os.path.abspath(args.dir), "candidates": [{
            "id": st.plugin.id, "name": st.plugin.name, "tokens": st.tokens,
            "skills": len(st.skills) if isinstance(st.skills, list) else UNKNOWN,
            "installed_or_last": st.usage.last, "src": st.src} for st in cands],
            "total": {"tokens": total, "unknown": unknown}}, out)
        return 0
    out.write("%s\nnever used, on here (%d):\n" % (_short(
        os.path.abspath(args.dir), sources.home()), len(cands)))
    nw = _col([(st.plugin.name,) for st in cands], 0, "plugin")
    row = "  %s  %6s  %6s  %-14s  %s\n"
    out.write(row % (tui.fit("plugin", nw), "tokens", "skills", "installed/last", "src"))
    for st in cands:
        n = len(st.skills) if isinstance(st.skills, list) else tui.UNKNOWN_SHORT
        last = st.usage.last[:10] if isinstance(st.usage.last, str) else tui.UNKNOWN_SHORT
        out.write(row % (tui.fit(st.plugin.name, nw), tui.fmt_tokens(st.tokens), n,
                         last, tui.fmt_src(st.src)))
    out.write("total: ~%d tokens per session%s\n" % (
        total, " (+%d unknown)" % unknown if unknown else ""))
    _note(out, UNUSED_NOTE)
    return 0


HOOKS_NOTE = ("fired and avg ms come from the hook_success records of the transcript "
              "above; Claude Code records a run only when the hook prints something, "
              "so unk is not 0. Failures are not counted (unknown). Commands are cut "
              "to the program name; the interactive UI's e shows one in full, and "
              "hook output is never shown.")


def _cell(v):
    return tui.unk(v) or str(v)


def _table(out, head, cells, ws, tail="%s"):
    """head and cells as rows, the first len(ws) columns fitted to ws."""
    for c in [head] + cells:
        left = "  ".join(tui.fit(c[i], w) for i, w in enumerate(ws))
        out.write(("%s  %s" % (left, tail % tuple(c[len(ws):]))).rstrip() + "\n")


def cmd_hooks(args, out):
    home = sources.home()
    transcript = None
    if args.session is not None:
        transcript = _find_session(args.session)
        if transcript is None:
            return 1
        if not args.dir_given:
            args.dir = sources.transcript_project_dir(transcript) or args.dir
    d = os.path.abspath(args.dir)
    if transcript is None:
        transcript = sources.latest_transcript(d)
    rows = resolve.hook_table(d, transcript=transcript)
    if args.json:
        _print_json({"dir": d, "transcript": transcript, "name": _session_words(
            transcript) if transcript else None,
                     "hooks": [resolve.hook_json(r) for r in rows]}, out)
        return 0
    out.write("%s\nsession: %s\n" % (_short(d, home), _session_words(
        transcript) if transcript else "none (fired: unknown)"))
    cells = [(_cell(h.event), tui.fit(_cell(resolve.matcher_text(h)), 28).rstrip(),
              tui.fmt_src(h.src), h.origin, _cell(resolve.command_text(h)),
              _cell(f), _cell(a)) for h, f, a, _ in rows]
    head = ("event", "matcher", "src", "from", "command", "fired", "avg ms")
    _table(out, head, cells, [_col(cells, i, head[i]) for i in range(5)], "%5s  %6s")
    if not rows:
        out.write("(no hooks in effect here)\n")
    blank, other = resolve.unmatched_hook_runs(rows, sources.hook_events(transcript)) \
        if transcript else (0, 0)
    if blank:
        out.write(_wrapped(
            "%d recorded run%s no command ('command hook N'): Claude Code records some "
            "hooks this way, those of plugins that are on too, so %s no row above and "
            "a row showing unk may still have fired."
            % (blank, " has" if blank == 1 else "s have", "it matches" if blank == 1
               else "they match")) + "\n")
    if other:
        out.write(_wrapped("%d recorded run%s no hook above (a hook removed or a plugin "
                           "turned off since)." % (other, " matches" if other == 1
                                                   else "s match")) + "\n")
    _note(out, HOOKS_NOTE)
    return 0


CONTEXT_NOTE = ("Sizes are characters of text as the transcript records it, not an "
                "estimate of the model's input. CLAUDE.md: the files of the last "
                "instructions record (sent again after a compaction); file now: the "
                "file's length today, 'changed' when it differs (the session still "
                "has the version from its start; a new session reads the new text). "
                "The text itself is never shown.")


def _chars(v):
    return tui.unk(v) or "{:,}".format(v)


def cmd_context(args, out):
    transcript = _find_session(args.session)
    if transcript is None:
        return 1
    rows = resolve.context_table(transcript)
    if rows is UNKNOWN:
        sys.stderr.write("cck: cannot read the transcript of session %s\n"
                         % _session_words(transcript))
        return 1
    total, unknown = resolve.context_total(rows)
    if args.json:
        _print_json({"transcript": transcript, "name": _session_words(transcript),
                     "unit": "chars",
                     "parts": [resolve.context_json(r) for r in rows],
                     "total": total, "unknown": unknown}, out)
        return 0
    out.write("session: %s\n" % _session_words(transcript))
    home = sources.home()
    cells = [(k, _short(src, home, 60) if k == "CLAUDE.md" and isinstance(src, str)
              else tui.unk(src) or src, _chars(c),
              "" if now is None else "%s%s" % (_chars(now), " changed" if
                                               resolve.context_changed((k, src, c, now))
                                               else ""))
             for k, src, c, now in rows]
    cells.append(("total", "", _chars(total) + (" +%d unk" % unknown if unknown else ""), ""))
    head = ("kind", "source", "chars", "file now")
    cw = max(len(c[2]) for c in cells + [head])
    _table(out, head, [(c[0], tui.clean(c[1]), c[2].rjust(cw), c[3]) for c in cells],
           [_col(cells, 0, head[0]), _col(cells, 1, head[1], 60)], "%" + str(cw) + "s  %s")
    if not rows:
        out.write("(no context records in this transcript)\n")
    _note(out, CONTEXT_NOTE)
    return 0


MCP_NOTE = ("auth: Claude Code's own cache (~/.claude/mcp-needs-auth-cache.json) "
            "flagged the server as needing a login on that date; whether it still "
            "does is unknown. last session: the newest transcript here (loaded: it "
            "sent instructions or listed tools; unk: no record, not 'not loaded'). "
            "claude.ai connectors are known only from a transcript. cck never reads "
            ".credentials.json.")


def cmd_mcp(args, out):
    if args.action is not None:
        return switchcmd.mcp_main(args, out)
    d = os.path.abspath(args.dir)
    transcript = sources.latest_transcript(d)
    rows = resolve.mcp_table(d, transcript=transcript)
    if args.json:
        _print_json({"dir": d, "transcript": transcript,
                     "servers": [resolve.mcp_json(r) for r in rows]}, out)
        return 0
    out.write("%s\nlast session: %s\n" % (_short(d, sources.home()), _session_words(
        transcript) if transcript else "none (last session: unknown)"))
    head = ("server", "from", "auth", "last session")
    cells = [(_cell(n), o, a, s) for n, o, a, s in rows]
    _table(out, head, cells, [_col(cells, i, head[i], 40) for i in range(3)])
    if not rows:
        out.write("(no MCP server configured here)\n")
    _note(out, MCP_NOTE)
    return 0


CONTEXT_START_NOTE = (
    "From Claude Code's own /context, run in the directory as \"claude -p "
    "--no-session-persistence --settings '{\"disableAllHooks\": true}' /context\": no "
    "model call, no session saved, no hooks run (so the total leaves out what hooks "
    "would add, such as SessionStart output), and the empty memory/ dir it creates "
    "is removed again. "
    "Cached in ~/.cache/cck/context until a settings, .mcp.json, ~/.claude.json MCP, "
    "plugin install, skill or agent dir, CLAUDE.md or claude binary change; --refresh "
    "runs it again. Deferred tools are loaded when used: only their names are in "
    "context at the start. at start: the tokens of a server's tools loaded at the "
    "start; unk when /context's totals fit more than one set of tools.")
CONTEXT_KIND_TEXT = {"deferred": "loaded when used", "free": "free",
                     "buffer": "kept free for compaction"}


def untrusted_text(trust, home):
    """Why /context did not run in a folder (sources.context_trust)."""
    files = ", ".join(_short(f, home) for f in trust["settings"][:3])
    more = len(trust["settings"]) - 3
    return ("It has project settings (%s%s) and Claude Code has not trusted it or a "
            "folder above it. \"claude -p\" does not ask about trust, so MCP servers "
            "from these files could start (hooks stay off either way). Start claude in "
            "the folder once and accept the trust question, or run again with "
            "--allow-untrusted to measure anyway." % (
                files, " and %d more" % more if more > 0 else ""))


def cmd_context_start(args, out):
    home = sources.home()
    d = os.path.abspath(args.dir)
    trust = sources.context_trust(d)
    if args.allow_untrusted and not trust["auto"]:
        sys.stderr.write("warning: measuring in a folder Claude Code has not trusted; "
                         "its MCP servers may start (hooks stay off)\n")
    if args.model is not None and not sources.model_ok(args.model):
        sys.stderr.write("cck: not a model id: %s\n" % tui.clean(args.model))
        return 1
    c = resolve.context_start(d, refresh=args.refresh, allow_untrusted=args.allow_untrusted,
                              model=args.model)
    if c is NOT_TRUSTED and args.json:
        _print_json({"dir": d, "context": NOT_TRUSTED, "trusted_by": trust["trusted_by"],
                     "project_settings": trust["settings"]}, out)
    elif c is NOT_TRUSTED:
        out.write("%s: context at start %s\n%s\n" % (
            _short(d, home), NOT_TRUSTED.text, _wrapped(untrusted_text(trust, home))))
    elif c is UNKNOWN and args.json:
        _print_json({"dir": d, "context": UNKNOWN}, out)
    elif c is UNKNOWN:
        out.write("%s: context at start unknown (claude /context failed, timed out "
                  "or printed nothing cck can read)\n" % _short(d, home))
    if c is NOT_TRUSTED or c is UNKNOWN:
        return 1
    if args.json:
        _print_json(resolve.context_start_json(c), out)
        return 0
    k = resolve.fmt_k
    out.write("Context at start: %s / %s tokens (%d%%), %s\n" % (
        k(c.total), k(c.max), round(100.0 * c.total / c.max) if c.max else 0,
        _short(d, home)))
    out.write("%s; measured %s%s%s\n\n" % (
        c.model or "model unknown", tui.unk(c.measured_at, False) or c.measured_at,
        " (cached)" if c.cached else "",
        "" if c.exact else "; rounded numbers (markdown output)"))
    nw = max(len(n) for n, _, _ in c.categories)
    for name, tok, kind in c.categories:
        out.write(("  %s  %6s  %5.1f%%  %s" % (
            tui.fit(name, nw), k(tok), 100.0 * tok / c.max if c.max else 0.0,
            CONTEXT_KIND_TEXT.get(kind, ""))).rstrip() + "\n")
    if c.servers or c.not_listed:
        sw = _col([(m.name,) for m in c.servers], 0, "MCP server")
        out.write("\n  %s  %8s  %9s  tools\n" % (tui.fit("MCP server", sw), "at start",
                                                 "all tools"))
        for m in c.servers:
            out.write("  %s  %8s  %9s  %d\n" % (tui.fit(tui.clean(m.name), sw),
                                               k(m.at_start), k(m.all_tools), len(m.tools)))
        for name, status in c.not_listed:
            out.write("  %s  no tools in /context (%s)\n" % (
                tui.fit(tui.clean(name), sw), status))
    _note(out, CONTEXT_START_NOTE)
    return 0


def cmd_tokens(args, out):
    """cck tokens: TOOLS -> Token usage for a folder or one session."""
    if args.turns or args.results:
        return cmd_conversation(args, out)
    home = sources.home()
    sid = transcript = None
    if args.session:
        transcript = _find_session(args.session)
        if transcript is None:
            return 1
        sid = os.path.basename(transcript)[:-len(".jsonl")]
        d = sources.transcript_project_dir(transcript)
        if not d or not os.path.isdir(d):
            sys.stderr.write("cck: the folder of session %s is gone\n"
                             % _session_words(transcript))
            return 1
    else:
        d = os.path.abspath(args.dir)
    ctx = resolve.context_start(d, model=sources.session_model(transcript) if sid else None)
    u = resolve.token_usage(d, ctx, sid, resolve.session_token_parts(transcript)
                            if sid else None)
    u.transcript = transcript
    if args.json:
        data = resolve.token_usage_json(u)
        if transcript:
            data["name"] = _session_words(transcript)   # next to the session id
        _print_json(data, out)
        return 0
    where = ("session %s in %s" % (_session_words(transcript), _short(d, home)) if sid
             else _short(d, home))
    if isinstance(ctx, ContextStart):
        out.write("Token usage: %s; %s of %s tokens at the start\n\n" % (
            where, resolve.fmt_k(ctx.total), resolve.fmt_k(ctx.max)))
    else:
        out.write("Token usage: %s; numbers %s\n\n" % (
            where, NOT_TRUSTED.text if ctx is NOT_TRUSTED else "unknown"))
    cells = []
    for r in u.rows:
        cells += [r] + [dataclasses.replace(k, item="  " + k.item) for k in r.children]
    iw = _col([(tui.token_item_text(r, home),) for r in cells], 0, "item", 48)
    row = "%s  %-10s  %8s  %9s  %s"
    out.write(row % (tui.fit("item", iw), "kind", "at start", "when used", "state") + "\n")
    for r in cells:
        out.write((row % (
            tui.fit(tui.clean(tui.token_item_text(r, home, iw)), iw),
            tui.TOKEN_KIND_WORD.get(r.kind, r.kind), tui.token_num(r.at_start, r.estimate),
            tui.token_num(r.when_used, r.estimate), r.state)).rstrip() + "\n")
    if not u.rows:
        out.write("(nothing measured)\n")
    _note(out, *u.notes)
    return 0


def cmd_conversation(args, out):
    """cck tokens --session NAME --turns / --results."""
    from . import inventory
    if not args.session:
        sys.stderr.write("cck: --turns and --results need --session NAME\n")
        return 2
    t = _find_session(args.session)
    if t is None:
        return 1
    conv = sources.conversation(t)
    if conv is UNKNOWN:
        sys.stderr.write("cck: the transcript of session %s cannot be read\n"
                         % _session_words(t))
        return 1
    top = args.top if isinstance(args.top, int) and args.top > 0 else inventory.CONV_TOP
    rows = inventory.conversation_rows(conv)
    largest = inventory.largest_results(conv, top)
    if args.json:
        data = {"session": os.path.basename(t)[:-len(".jsonl")], "name": _session_words(t),
                "transcript": t, "turns": len(conv["turns"]),
                "compactions": len(conv["compacts"]),
                "subagent_records_skipped": conv["sidechain"],
                "chars_per_token": resolve.CHARS_PER_TOKEN}
        if args.turns:
            data["rows"] = []
            for r in rows:
                turn, cp = r.get("turn") or {}, r.get("compact") or {}
                data["rows"].append({
                    "kind": r["kind"], "turn": r["n"], "at": r["at"], "tokens": r["tokens"],
                    "change": r["change"], "after_compaction": r["after_compact"],
                    "user": list(turn.get("asked", [])),
                    "tools": [dict(x) for x in turn.get("tools", [])],
                    "input": turn.get("input"), "cache_read": turn.get("cache_read"),
                    "cache_written": turn.get("cache_made"), "before": cp.get("pre"),
                    "trigger": cp.get("trigger")})
        if args.results:
            data["results"] = [{"tool": r["tool"], "target": r["target"],
                                "server": r["server"], "chars": r["chars"],
                                "tokens_estimate": tok, "turn": r["turn"],
                                "compacted_away": not live} for r, tok, live in largest]
            data["results_total"] = len(conv["results"])
        _print_json(data, out)
        return 0
    out.write("Session %s: %d turns, %d compactions\n" % (
        _session_words(t), len(conv["turns"]), len(conv["compacts"])))
    if args.turns:
        out.write("\nContext over time (tokens at each reply)\n")
        w = max(4, len(str(len(conv["turns"]))))
        row = "%*s  %-12s  %9s  %9s  %s"
        out.write(row % (w, "turn", "time", "context", "change", "what it did") + "\n")
        for r in rows:
            ch = "" if r["change"] is None else ("+" if r["change"] >= 0 else "-") + \
                resolve.fmt_k(abs(r["change"]))
            tok = resolve.fmt_k(r["tokens"]) if isinstance(r["tokens"], int) else "?"
            if r["kind"] == "compact":
                pre = r["compact"]["pre"]
                did = "compacted (from %s)" % (resolve.fmt_k(pre) if isinstance(pre, int)
                                               else "size not recorded")
            else:
                did = tui.clean(", ".join(list(r["turn"]["asked"]) + [
                    inventory._call_text(x) for x in r["turn"]["tools"]]) or "reply only")
            n = "" if r["n"] is None else r["n"]
            out.write((row % (w, n, inventory._local(r["at"], True), tok, ch,
                              did)).rstrip() + "\n")
    if args.results:
        out.write("\nLargest tool results (~ = estimated from characters, %.0f a token)\n"
                  % resolve.CHARS_PER_TOKEN)
        nw = _col([(inventory._call_text(r),) for r, _, _ in largest], 0, "tool", 48)
        out.write("%s  %9s  %6s  %s\n" % (tui.fit("tool", nw), "tokens", "turn", "note"))
        for r, tok, live in largest:
            out.write(("%s  %9s  %6s  %s" % (
                tui.fit(tui.clean(inventory._call_text(r)), nw), "~" + resolve.fmt_k(tok),
                r["turn"] or "?", "" if live else "compacted away")).rstrip() + "\n")
        if not largest:
            out.write("(no tool results)\n")
    _note(out, inventory.SIDECHAIN_TEXT)
    return 0


def _inv_note(n):
    """The note of cck inventory: a synced skill's source and update first."""
    first = ", ".join(x for x in (n.source, "updated " + n.updated if n.updated else "")
                      if x)
    return "; ".join(x for x in (first, n.note_warn, n.note) if x)


def cmd_inventory(args, out):
    """cck inventory: the right pane's tree as an indented list."""
    from . import inventory
    home = sources.home()
    sess = None
    if args.session:
        sess, d = inventory.session_from_id(args.session)
        if sess is None:
            sys.stderr.write("cck: %s\n" % tui.clean(d))
            return 1
    else:
        d = os.path.abspath(args.dir)
    model = sources.session_model(sess.transcript) if sess is not None else None
    inv = resolve.inventory(d, resolve.context_start(d, model=model), sess)
    if args.json:
        _print_json(inventory.inventory_json(inv), out)
        return 0
    out.write(("Session %s in %s" % (tui.clean(inv.name), _short(d, home)) if sess
               else "Project %s" % _short(d, home)) + "\n")
    if inv.used is not None:
        out.write("%s%s tokens %s%s\n" % (resolve.fmt_k(inv.used), " of %s" % resolve.fmt_k(
            inv.max) if inv.max else "", inv.used_when,
            " (window size not known: %s)" % inv.max_why if inv.max_why else ""))
    else:
        out.write("tokens %s: %s\n" % (inv.used_when, inv.used_why))
    out.write(("! " if inv.warn else "") + inv.headline + "\n\n")
    rows = list(inventory.walk(inv.nodes))
    plugins = [(1, n) for n in inv.plugins]
    nw = min(56, max([4, len("Plugins")] + [
        tui.dwidth(tui.clean(inventory.label(n))) + 2 * dep for dep, n in rows + plugins]))
    lines = [("name", "state", "tokens", "%" if inv.max else "", "note")]
    if plugins:
        # Plugins are not a group of the tree (their tokens are under
        # Skills, Agents and MCP servers): listed after it, no total.
        on = sum(1 for _, n in plugins if n.target.effective is True)
        off = sum(1 for _, n in plugins if n.target.effective is False)
        rest = len(plugins) - on - off
        plugins.insert(0, ("Plugins", "%d on, %d off%s" % (
            on, off, ", %d not known" % rest if rest else ""), "", "",
            "counted in other groups"))
    for x in rows + plugins:
        lines.append(x if len(x) == 5 else (
            "  " * x[0] + tui.clean(inventory.label(x[1])), x[1].state,
            tui.token_num(x[1].tokens, x[1].estimate),
            inventory.percent_text(x[1].tokens, inv.max), _inv_note(x[1])))
    pw = 6 if inv.max else 0   # the share of the context window: "100.0%"
    for name, state, tok, pct, note in lines:
        out.write(("%s  %-34s  %8s%s  %s" % (
            tui.fit(name, nw), tui.clean(state), tok, " %*s" % (pw, pct) if pw else "",
            tui.clean(note))).rstrip() + "\n")
    _note(out, *inv.notes)
    return 0


def cmd_remote(args, out):
    """cck remote: running remote-control sessions and what they cost."""
    home = sources.home()
    found = remote.find_sessions()
    ended = remote.ended_count(found)
    results = []
    for sess in found:
        if args.measure:
            if args.allow_untrusted and sess["cwd"] and not sources.context_trust(
                    sess["cwd"])["auto"]:
                sys.stderr.write("warning: measuring in a folder Claude Code has not "
                                 "trusted (hooks stay off)\n")
            entry = remote.measure(sess, refresh=args.refresh,
                                   allow_untrusted=args.allow_untrusted)
        else:
            entry = remote.measure(sess, cache_only=True)
        prev = remote.previous(sess["cwd"], entry) if "why" not in entry else None
        u = resolve.remote_token_usage(sess["cwd"] or "/", UNKNOWN, remote.public(sess),
                                       entry, prev)
        results.append((sess, entry, u))
    if args.json:
        _print_json({"sessions": [dict(remote.public(s), measurement=e, rows=[
            j for r, j in zip(u.rows, resolve.token_usage_json(u)["rows"]) if r.by_remote])
            for s, e, u in results], "ended": ended,
            "report_to_claude_code": list(remote.REPORT_TO_CLAUDE_CODE)}, out)
        return 0
    w = _width()
    if not found:
        out.write("No remote-control session is running on this machine.\n")
    live = resolve.session_list() if results else []
    names = {x.session_id: tui.session_name(x) for x in live} if isinstance(live, list) else {}
    for sess, entry, u in results:
        out.write("%s in %s\n" % (tui.clean(remote.label(sess, names.get(sess.get(
            "session_id")))), _short(sess["cwd"] or "?", home)))
        for line in resolve._remote_notes(u, remote.public(sess), entry, u.remote["previous"]):
            out.write(_wrapped(line, "  ", w) + "\n")
        if "why" in entry:
            out.write("  %s\n" % entry["why"])
        out.write("\n  %s  %8s  %s\n" % (tui.fit("item", 32), "at start", "state"))
        for r in [r for r in u.rows if r.by_remote]:
            for depth, x in [(0, r)] + [(1, k) for k in r.children]:
                out.write(("  %s  %8s  %s" % (tui.fit("  " * depth + tui.clean(x.item), 32),
                                               tui.token_num(x.at_start, x.estimate),
                                               x.state)).rstrip() + "\n")
            if r.state == "not measured" and r.item == remote.REMOTE_SERVER:
                out.write(_wrapped(r.detail, "      ", w) + "\n")
        # what cck profile suggest reads: the folder's last measurement
        last = (remote.history(sess["cwd"]) or [entry])[-1] if "why" not in entry else {}
        deny = remote.deniable(last)
        if deny:
            # The folder comes from /proc: quoted for the shell, then
            # control characters removed for the terminal.
            out.write("\n" + tui.clean("  Suggestion: deny %d of the tools not pre-approved to "
                                "save %s tokens at the start: cck profile suggest --dir %s "
                                "--save %s" % (len(deny), resolve.fmt_k(sum(deny.values())),
                                               shlex.quote(sess["cwd"] or "."),
                                               profiles.SUGGESTED)) + "\n")
            _write_loss(out, remote.loss_lines(deny, remote.WITH_DENY), "  ")
        if remote.kept(last):
            out.write(_wrapped(resolve.kept_text(last) if deny else
                               resolve.nothing_to_deny_text(last), "  ", w) + "\n")
        out.write("\n")
    if ended:
        out.write("%s under ~/.claude/bridge-spawn: not "
                  "measured (their connection details work only while they run).\n"
                  % _plural(ended, "ended remote-control session"))
    out.write("\n" + _wrapped(remote.ARTIFACTS_WHY, "", w) + "\n")
    out.write("\nTo report to Claude Code (cck cannot fix these):\n")
    for x in remote.REPORT_TO_CLAUDE_CODE:
        out.write("\n".join(("  - " if i == 0 else "    ") + line
                            for i, line in enumerate(tui.wrap(x, w - 4))) + "\n")
    return 0


def _write_loss(out, lines, indent=""):
    """What a deny takes away (remote.loss_lines), set apart; nothing without lines."""
    if lines:
        out.write("\n".join(indent + x for x in tui.set_apart(
            lines, _width() - len(indent))) + "\n")


def cmd_profile(args, out):
    """cck profile: list, show, suggest (and save), apply after y, command."""
    try:
        return _profile(args, out)
    except profiles.ProfileError as e:
        sys.stderr.write("cck: %s\n" % e)
        return 1


def _profile(args, out):
    home = sources.home()
    if args.action == "list":
        names = profiles.list_profiles()
        out.write("\n".join(names) + "\n" if names else
                  "No profiles in %s\n" % _short(profiles.profiles_dir(), home))
        return 0
    if args.action in ("show", "command", "apply") and not args.name:
        sys.stderr.write("cck: profile %s needs a NAME\n" % args.action)
        return 2
    if args.action == "show":
        out.write(json.dumps(profiles.load(args.name), indent=2) + "\n")
        return 0
    if args.action == "command":
        profiles.load(args.name)
        out.write(profiles.command_line(args.name) + "\n\n" +
                  _wrapped(remote.SETTINGS_WARNING) + "\n")
        return 0
    d = os.path.abspath(args.dir)
    if args.action == "suggest":
        if args.artifacts:
            prof = profiles.suggest(None, artifacts=True, tools=False)
            out.write(_wrapped("Warning: with this deny, sessions can no longer publish "
                               "artifacts. " + remote.ARTIFACTS_WHY) + "\n\n")
        else:
            hist = remote.history(d)
            if not hist:
                sys.stderr.write("cck: no measurement of a remote-control session in %s "
                                 "(run cck remote --measure while one runs there)\n"
                                 % _short(d, home))
                return 1
            prof = profiles.suggest(hist[-1])
            if not prof:
                out.write(_wrapped(resolve.nothing_to_deny_text(hist[-1])) + "\n")
                return 0
            # stderr: without --save the JSON alone can go to a file
            err = CleanWriter(sys.stderr)
            _write_loss(err, remote.rule_loss_lines(prof["permissions"]["deny"]))
            if remote.kept(hist[-1]):
                err.write(_wrapped(resolve.kept_text(hist[-1])) + "\n")
        out.write(json.dumps(prof, indent=2) + "\n")
        if args.save:
            path, backup = profiles.save(args.save, prof)
            out.write("saved: %s\n" % path)
            if backup:
                out.write("replaced the old profile %s (backup: %s)\n" % (args.save, backup))
        return 0
    # apply
    prof = profiles.load(args.name)
    pl = profiles.plan(d, prof)
    if pl["error"]:
        sys.stderr.write("cck: %s\n" % pl["error"])
        return 1
    if not pl["lines"]:
        out.write("%s already has it; nothing to write.\n" % pl["path"])
        return 0
    out.write("Merge profile %s into %s:\n" % (args.name, pl["path"]))
    out.write("".join("  %s\n" % x for x in pl["lines"]))
    out.write("Other keys stay as they are; a backup goes to ~/.cache/cck/backup/.\n")
    _write_loss(out, remote.rule_loss_lines(pl["deny"]))
    out.write("Type y and enter to write it (anything else: cancel): ")
    out.flush()
    if sys.stdin.readline().strip() != "y":
        out.write("nothing changed\n")
        return 1
    res = profiles.apply(d, prof)
    out.write("%s%s\n" % (res["message"], " (backup: %s)" % res["backup"]
                           if res["backup"] else ""))
    return 0 if res["ok"] else 1


DISK_NOTE = ("Sizes are the bytes of the files (symlinks not followed); unk: a "
             "folder could not be read or took too long. A project is its transcripts "
             "plus the file history of its sessions. This only lists: nothing is deleted "
             "(x in the TUI deletes a row after a confirmation).")


def cmd_disk(args, out):
    items = disk.sort_items(disk.items(), by=args.sort)
    known, unknown = disk.total(items)
    if args.json:
        _print_json({"sort": args.sort, "items": [{
            "id": it.id, "kind": it.kind, "label": it.label, "path": it.path,
            "size": it.size, "deletable": it.deletable, "why_not": it.why_not,
            "note": it.note, "detail": it.detail} for it in items],
            "total": {"bytes": known, "unknown": unknown}}, out)
        return 0
    lw = _col([(it.label,) for it in items], 0, "item", 48)
    row = "%-8s  %-12s  %s  %s"
    out.write((row % ("size", "kind", tui.fit("item", lw), "note")).rstrip() + "\n")
    for it in items:
        out.write((row % (disk.fmt_size(it.size), it.kind.replace("-", " "),
                          tui.fit(tui.disk_label_text(it, lw), lw),
                          disk.note_text(it))).rstrip() + "\n")
    out.write("total: %s%s\n" % (disk.fmt_size(known), " (+%d unknown)" % unknown
                                  if unknown else ""))
    _note(out, DISK_NOTE)
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="cck", description=(
        "View Claude Code plugins, skills, MCP servers and sessions. With no "
        "subcommand, starts the interactive UI, which can also turn plugins, skills and "
        "MCP servers on or off (o), update a plugin (u), restart a session (R) or all that need it (A), "
        "delete old data (x) and save a settings profile (p); it asks before each "
        "change."))
    p.add_argument("--version", action="version", version="cck " + __version__)
    p.add_argument("--dir", default=None,
                   help="directory to inspect (default: the current directory); "
                        "may also be given after the subcommand")
    sub = p.add_subparsers(dest="cmd")
    # SUPPRESS: a --dir after the subcommand overrides one before it, and a
    # missing one does not reset the top-level value.
    dir_arg = (("--dir",), dict(default=argparse.SUPPRESS,
                                help="directory to inspect (default: the current directory)"))
    flag = dict(action="store_true")
    change = ((("--yes",), dict(flag, help="do it without asking (for scripts)")),
              (("--dry-run",), dict(flag, help="only list what would be done")))

    def cmd(name, help, *args, dirs=True, with_json=True, session=None):
        """A subcommand with --dir (and --session), args and --json."""
        s = sub.add_parser(name, help=help)
        group = s.add_mutually_exclusive_group() if session else s
        for flags, kw in ((dir_arg,) if dirs or session else ()) + \
                ((session,) if session else ()):
            group.add_argument(*flags, **kw)
        for flags, kw in args:
            s.add_argument(*flags, **kw)
        if with_json:
            s.add_argument("--json", **flag)
        return s
    cmd("overview", "plugin states for a directory")
    cmd("sessions", "sessions and their pending skill differences",
        (("query",), dict(nargs="*",
                          help="only sessions whose name, folder or id has all these words")),
        dirs=False)
    cmd("explain", "why a plugin or skill is on or off here", (("name",), {}))
    cmd("search", "search plugins and skills by name and description",
        (("query",), dict(nargs="+", help="words that must all match (quotes are not needed)")))
    cmd("unused", "plugins that are on but were never used")
    cmd("hooks", "hooks in effect in a directory and how often they ran",
        (("--session",), dict(default=None, metavar="NAME",
                              help="count runs in this session's transcript (" + SESSION_HELP +
                                   "; default: the newest session of the directory)")))
    cmd("mcp", "MCP servers for a directory: where from, auth, last session; "
               "mcp on|off NAME... turns them on or off there (after y)",
        (("action",), dict(nargs="?", choices=("on", "off"), default=None)),
        (("names",), dict(nargs="*", metavar="NAME")), *change)
    cmd("disk", "disk space used by Claude Code data (lists only)",
        (("--sort",), dict(choices=disk.SORTS, default="size",
                           help="size (largest first, the default) or name")), dirs=False)
    cmd("context", "what a session's context holds at the start, by size (chars)",
        (("session",), dict(metavar="SESSION", help="the session: " + SESSION_HELP)),
        dirs=False)
    cmd("context-start", "what a new session here holds at the start, in tokens (Claude "
                         "Code's /context)",
        (("--refresh",), dict(flag, help="run /context again instead of using the cached "
                                         "result")),
        (("--allow-untrusted",), dict(flag, help="run /context even in a folder with project "
                                                 "settings that Claude Code has not trusted "
                                                 "(its MCP servers may start)")),
        (("--model",), dict(default=None, metavar="ID", help="the model to measure with "
                                                            "(claude --model ID); the window "
                                                            "and some sizes depend on it")))
    cmd("tokens", "everything that takes context in a folder or a session, one row each, "
                  "in tokens",
        (("--turns",), dict(flag, help="with --session: the context size at each reply "
                                       "(turn), with the compactions")),
        (("--results",), dict(flag, help="with --session: the largest tool results (tokens "
                                         "estimated from characters)")),
        (("--top",), dict(type=int, default=None, metavar="N",
                          help="with --results: how many (default %d)" % 20)),
        session=(("--session",), dict(default=None, metavar="NAME", help=(
            "a session (" + SESSION_HELP + "): its folder's numbers, marked with what the "
            "session loaded"))))
    cmd("inventory", "the drill-down tree of a folder or a session: kind, owner, item, "
                     "with state and tokens",
        session=(("--session",), dict(default=None, metavar="NAME",
                                      help="a session (" + SESSION_HELP + ")")))
    cmd("remote", "running remote-control sessions: what their own MCP server and "
                  "appended prompt cost",
        (("--measure",), dict(flag, help=(
            "run /context %d times with and %d without the appended prompt, with only the "
            "session's MCP config (contacts its remote server)" % (remote.RUNS, remote.RUNS)))),
        (("--refresh",), dict(flag, help="with --measure: measure again even if cached")),
        (("--allow-untrusted",), dict(flag, help="with --measure: also in a folder Claude "
                                                 "Code has not trusted")), dirs=False)
    cmd("restart", "restart every idle session a restart would change (the ! ones), "
                   "after y",
        (("query",), dict(nargs="*",
                          help="only sessions whose name, folder or id has all these words")),
        (("--plugins-from",), dict(action="append", metavar="MARKETPLACE",
                                   help="count only plugins of this marketplace that a "
                                        "session runs an old copy of (repeatable)")),
        (("--unattended",), dict(action="store_true",
                                 help="for a timer or script: also skip sessions idle "
                                      "for less than --idle-minutes, with a /loop "
                                      "wakeup or session cron job to come, or whose "
                                      "input box cannot be read")),
        (("--idle-minutes",), dict(type=int, default=restarts.IDLE_MINUTES, metavar="N",
                                   help="with --unattended: idle at least N minutes "
                                        "(default %d)" % restarts.IDLE_MINUTES)),
        (("--wait",), dict(action="store_true",
                           help="with --yes: keep looking every %d s until every session "
                                "that needs a restart is restarted, also after a plugin "
                                "update that comes meanwhile; one run at a time"
                                % restartcmd.WAIT_EVERY)),
        (("--watch",), dict(default=None, metavar="FILE",
                            help="with --wait: the file whose change counts as a plugin "
                                 "update and starts the list over (default: Claude "
                                 "Code's installed_plugins.json)")),
        *change, dirs=False)
    tr = sub.add_parser("trigger", help=(
        "a systemd user unit that runs cck restart --unattended --wait --yes after each "
        "plugin update (Linux): install, remove, status"))
    tr.add_argument("action", choices=("install", "remove", "status"))
    tr.add_argument("query", nargs="*",
                    help="install: only sessions whose name, folder or id has all these "
                         "words (put -- before them)")
    tr.add_argument("--name", default=trigger.NAME,
                    help="unit name (default %s)" % trigger.NAME)
    tr.add_argument("--plugins-from", action="append", metavar="MARKETPLACE",
                    help="install: restart only for plugins of this marketplace "
                         "(repeatable)")
    tr.add_argument("--idle-minutes", type=int, default=restarts.IDLE_MINUTES, metavar="N",
                    help="install: restart sessions idle at least N minutes (default %d)"
                         % restarts.IDLE_MINUTES)
    tr.add_argument("--watch", default=None, metavar="FILE",
                    help="install: the file whose change starts it (default: Claude "
                         "Code's installed_plugins.json)")
    tr.add_argument("--no-linger", action="store_true",
                    help="install: do not turn on linger (then it runs only while you "
                         "are logged in)")
    tr.add_argument("--dry-run", action="store_true",
                    help="install, remove: only show what would be done")
    sub.add_parser("claude", add_help=False, help=(
        "claude [its options...]: run claude here so that cck can restart it (R, A, "
        "cck restart) without tmux, in this terminal with --resume; "
        "alias claude='cck claude' to always do it"))
    cmd("skill", "turn skills on or off in a directory (.claude/settings.local.json), "
                 "after y",
        (("action",), dict(choices=("on", "off"))),
        (("names",), dict(nargs="+", metavar="NAME")), *change)
    pf = sub.add_parser("profile", help="settings profiles (~/.config/cck/profiles): "
                                        "list, show, suggest, apply, command")
    pf.add_argument("action", choices=("list", "show", "suggest", "apply", "command"))
    pf.add_argument("name", nargs="?", default=None)
    pf.add_argument(*dir_arg[0], **dir_arg[1])
    pf.add_argument("--artifacts", action="store_true",
                    help="suggest: deny claude-artifacts (sessions can no longer publish "
                         "artifacts)")
    pf.add_argument("--save", default=None, metavar="NAME",
                    help="suggest: save the suggestion as this profile")
    return p


COMMANDS = {"restart": restartcmd.main, "skill": switchcmd.skill_main, "overview": cmd_overview, "sessions": cmd_sessions,
            "explain": cmd_explain, "search": cmd_search, "unused": cmd_unused,
            "hooks": cmd_hooks, "mcp": cmd_mcp, "disk": cmd_disk,
            "context": cmd_context, "context-start": cmd_context_start,
            "tokens": cmd_tokens, "inventory": cmd_inventory, "remote": cmd_remote,
            "profile": cmd_profile, "trigger": trigger.main}


class CleanWriter:
    """Text output with control and bidi characters (not newline or tab) blanked."""

    def __init__(self, out):
        self.out = out

    def write(self, text):
        return self.out.write("\n".join(
            "\t".join(tui.clean(part) for part in line.split("\t"))
            for line in str(text).split("\n")))

    def flush(self):
        self.out.flush()


def main(argv=None, out=None):
    out = out or sys.stdout
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["claude"]:   # its options are claude's, not cck's
        return wrap.main(argv[1:])
    args = build_parser().parse_args(argv)
    if not getattr(args, "json", False):
        out = CleanWriter(out)
    args.dir_given = args.dir is not None
    args.dir = args.dir or os.getcwd()
    if not os.path.isdir(args.dir):
        # A typo would otherwise look like a project with no settings.
        sys.stderr.write("cck: no such directory: %s\n" % tui.clean(args.dir))
        return 2
    if args.cmd is None:
        if not sys.stdout.isatty():
            sys.stderr.write("cck: the interactive UI needs a terminal; "
                             "try 'cck overview' or 'cck --help'\n")
            return 2
        return tui.run(args.dir)
    try:
        return COMMANDS[args.cmd](args, out)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        # claude runs in its own session: the terminal's SIGINT did not reach
        # it, and no thread is left to enforce its timeout.
        sources.stop_running()
        sources.finish_context()
        sys.stderr.write("cck: interrupted\n")
        return 130
