"""Command line entry for cck. Subcommands only read, except
context-start / tokens / remote --measure (run /context; see model.py) and
profile suggest --save / apply (write a profile, merge it after y).

    cck                                   interactive UI
    cck overview [--dir DIR] [--json]
    cck sessions [--json]
    cck explain NAME [--dir DIR] [--json]
    cck search QUERY... [--dir DIR] [--json]
    cck unused [--dir DIR] [--json]
    cck hooks [--dir DIR] [--session NAME] [--json]
    cck mcp [--dir DIR] [--json]
    cck disk [--sort size|name] [--json]
    cck context SESSION [--json]
    cck context-start [--dir DIR] [--refresh] [--allow-untrusted] [--json]
    cck tokens [--dir DIR | --session NAME] [--json]
    cck tokens --session NAME --turns | --results [--top N] [--json]
    cck remote [--measure] [--refresh] [--allow-untrusted] [--json]
    cck profile list | show NAME | suggest [--dir DIR] [--artifacts] [--save NAME]
                | apply NAME [--dir DIR] | command NAME

A SESSION / --session NAME is the session's name as cck shows it (exact;
quote it), or its id or an id prefix.
"""

import argparse
import dataclasses
import json
import os
import shlex
import shutil
import sys

from . import disk, profiles, remote, resolve, sources, tui
from .model import DIFF_UNEXPLAINED, NOT_TRUSTED, UNKNOWN, ContextStart


def _print_json(obj, out):
    json.dump(resolve.to_json(obj), out, indent=2, ensure_ascii=False)
    out.write("\n")


def _width():
    return max(60, min(120, shutil.get_terminal_size((80, 24)).columns))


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


def _skill_label(s):
    """'name', then each of resolve.skill_label_parts in parentheses:
    'name (off)', 'name (ignored off)', 'name (shadowed by user skill)',
    'name (off: disableBundledSkills in local) (seen in 2.1.317, ~/x)'."""
    return s.name + "".join(" (%s)" % _LABEL_FORMAT[k](v)
                            for k, v in resolve.skill_label_parts(s))


SEARCH_LEGEND = ("skill: name (skillOverrides value) [uses: Nx = used N times, "
                 "none = no skillUsage entry, unk = unknown]")


def group_lines(groups, width):
    """Short lines for the skill groups that are not plugins (user, project,
    commands, account, bundled)."""
    lines = []
    for src, group in zip(resolve.GROUP_SOURCES, groups):
        title = tui._group_title(src)
        if group is resolve.UNKNOWN:
            lines.append("%s: unknown" % title)
            continue
        if not group:
            continue
        head = "%s (%d): " % (title, len(group))
        names = ", ".join(_skill_label(s) for s in group)
        for i, line in enumerate(tui.wrap(head + names, width)):
            lines.append(line if i == 0 else "    " + line.lstrip())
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
        json.dump(data, out, indent=2, ensure_ascii=False)
        out.write("\n")
        return 0
    w = _width()
    # No description bar here: say which "latest" values come from an old index.
    out.write("%s\n%s\n" % (_short(ov.dir, sources.home()), ov.summary))
    if stale:
        out.write(resolve.stale_text(stale) + "\n")
    out.write(tui.plugin_header(w, words=False).rstrip() + "\n")
    for st in ov.states:
        out.write(tui.plugin_row_text(st, w, words=False).rstrip() + "\n")
    extra = group_lines(groups, w)
    if extra:
        out.write("\n" + "\n".join(extra) + "\n")
    out.write("\n%s\n%s\n" % (tui.LEGEND_HOME if ov.is_home else tui.LEGEND_PLUGINS,
                               tui.LEGEND_SRC))
    return 0


SESSION_HELP = ("its name as cck shows it, exact, in quotes; or its id or an id "
                "prefix")


def _session_matches(s, terms):
    return resolve.matches(terms, tui.session_label(s), s.session_id, s.cwd or "")


def _find_session(value):
    """The transcript of the session a --session value names (id, id
    prefix or exact name: resolve.find_session), or None after saying why
    on stderr."""
    t, why = resolve.find_session(value)
    if t is None:
        sys.stderr.write("cck: %s\n" % tui.clean(why))
    return t


def _session_words(transcript):
    """What the text output calls the session of a transcript: its label
    (name, or untitled with folder and start), never its id."""
    return tui.clean(resolve.session_display(resolve.transcript_session(transcript)))


def cmd_sessions(args, out):
    details = resolve.session_details()
    query = " ".join(getattr(args, "query", None) or [])
    if query and details is not UNKNOWN:
        terms = resolve.query_terms(query)
        details = [d for d in details if _session_matches(d.session, terms)]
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
    names = [tui.session_label(d.session) for d in details]
    nw = min(44, max([4] + [tui.dwidth(tui.clean(n)) for n in names]))
    # cwd varies in width, so it comes last and the other columns line up.
    # No id column: the name (or "untitled · folder · started ...") tells
    # sessions apart; --json keeps the id.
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
        for line in tree_lines(d, home, _width()):
            out.write(line + "\n")
    if behind:
        out.write("\nOlder sessions: " + resolve.VERSION_NOTE % behind + ".\n")
    out.write("\n%s\n%s\n" % (tui.LEGEND_SESSION, tui.LEGEND_SRC))
    return 0


def tree_lines(detail, home, width):
    """The session tree of the interactive UI, as text: groups (2 spaces),
    then plugins and directories (4 spaces) with loaded / expected counts
    and what needs attention below them; NEEDS ATTENTION lists the diffs
    and not-compared names grouped by reason (reason at 8 spaces). Skills
    under a plugin or directory are left out (closed, as in the UI); the
    bundled group lists its names."""
    lines = []
    for node in detail.tree:
        if node.key == "group:attention":
            lines.append("  " + node.title)
            if detail.diffs is not UNKNOWN:
                lines += pending_lines([x for x in detail.diffs
                                        if x.kind != DIFF_UNEXPLAINED])
            lines += not_compared_lines(detail.not_compared)
            continue
        lines.append("  " + _node_text(node, home))
        leaves = [x.title for x in node.children if x.kind in resolve.LEAF_KINDS]
        if leaves:
            lines += ["    " + x for x in tui.wrap(", ".join(leaves), width - 4)]
        if node.key == "group:other" and detail.diffs is not UNKNOWN:
            # why cck found no source (not in NEEDS ATTENTION: a restart
            # does not change it)
            lines += pending_lines([x for x in detail.diffs if x.kind == DIFF_UNEXPLAINED])
        for c in node.children:
            if c.kind not in resolve.LEAF_KINDS:
                lines.append("    " + _node_text(c, home))
    return lines


def _node_text(node, home):
    if node.kind == "plugin":
        title = "%s %s" % (tui.fmt_mark(node.mark) if node.mark is not None else "",
                           node.title)
        if node.version is not None:
            title += " " + tui.fmt_version(node.version)
    elif node.kind == "dir":
        title = _short(node.title, home)
    else:
        title = node.title
    text = "%s  %s loaded" % (title.strip(), resolve.count_text(node))
    if node.src is not None:
        text += "  [%s]" % tui.fmt_src(node.src)
    agg = tui._aggregate(node, None)
    return text + ("  " + agg if agg else "")


def pending_lines(diffs):
    """Diffs grouped by kind, source and reason (e.g. all skills of one
    plugin): the names on one line, the reason indented below it."""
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
        lines.append("    %s %s  [%s]" % (kind, what, src))
        lines.append("        " + reason)
    return lines


def not_compared_lines(items):
    """Names the diff could not judge, grouped by reason."""
    groups = {}
    for x in items or []:
        groups.setdefault(x.reason, []).append(
            "agent " + x.name if getattr(x, "item", "skill") == "agent" else x.name)
    lines = []
    for reason, names in groups.items():
        lines.append("    not compared: %s" % ", ".join(names))
        lines.append("        " + reason)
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


def _date(iso):
    return iso[:10] if isinstance(iso, str) else tui.UNKNOWN_SHORT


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
    home = sources.home()
    out.write("%s\nnever used, on here (%d):\n" % (_short(
        os.path.abspath(args.dir), home), len(cands)))
    nw = max([len("plugin")] + [tui.dwidth(tui.clean(st.plugin.name)) for st in cands])
    row = "  %s  %6s  %6s  %-14s  %s\n"
    out.write(row % (tui.fit("plugin", nw), "tokens", "skills", "installed/last", "src"))
    for st in cands:
        n = len(st.skills) if isinstance(st.skills, list) else tui.UNKNOWN_SHORT
        out.write(row % (tui.fit(st.plugin.name, nw), tui.fmt_tokens(st.tokens), n,
                         _date(st.usage.last), tui.fmt_src(st.src)))
    out.write("total: ~%d tokens per session%s\n" % (
        total, " (+%d unknown)" % unknown if unknown else ""))
    out.write("\n%s\n" % "\n".join(tui.wrap(UNUSED_NOTE, _width())))
    return 0


HOOKS_NOTE = ("fired and avg ms come from the hook_success records of the transcript "
              "above; Claude Code records a run only when the hook prints something, "
              "so unk is not 0. Failures are not counted (unknown). Commands are cut "
              "to the program name; the interactive UI's e shows one in full, and "
              "hook output is never shown.")


def _hook_cell(v):
    return tui.unk(v) or str(v)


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
    cells = [(_hook_cell(h.event), tui.fit(_hook_cell(resolve.matcher_text(h)), 28).rstrip(),
              tui.fmt_src(h.src), h.origin, _hook_cell(resolve.command_text(h)),
              _hook_cell(f), _hook_cell(a)) for h, f, a, _ in rows]
    head = ("event", "matcher", "src", "from", "command", "fired", "avg ms")
    ws = [max([len(head[i])] + [tui.dwidth(tui.clean(c[i])) for c in cells])
          for i in range(5)]
    def line(c):
        left = "  ".join(tui.fit(c[i], ws[i]) for i in range(5))
        return "%s  %5s  %6s" % (left, c[5], c[6])
    out.write(line(head).rstrip() + "\n")
    for c in cells:
        out.write(line(c).rstrip() + "\n")
    if not rows:
        out.write("(no hooks in effect here)\n")
    blank, other = resolve.unmatched_hook_runs(rows, sources.hook_events(transcript)) \
        if transcript else (0, 0)
    notes = []
    if blank:
        notes.append(
            "%d recorded run%s no command ('command hook N'): Claude Code records some "
            "hooks this way, those of plugins that are on too, so %s no row above and "
            "a row showing unk may still have fired."
            % (blank, " has" if blank == 1 else "s have", "it matches" if blank == 1
               else "they match"))
    if other:
        notes.append("%d recorded run%s no hook above (a hook removed or a plugin turned "
                     "off since)." % (other, " matches" if other == 1 else "s match"))
    for text in notes:
        out.write("\n".join(tui.wrap(text, _width())) + "\n")
    out.write("\n%s\n" % "\n".join(tui.wrap(HOOKS_NOTE, _width())))
    return 0


CONTEXT_NOTE = ("Sizes are characters of text as the transcript records it, not an "
                "estimate of the model's input. CLAUDE.md: the files of the last "
                "instructions record (sent again after a compaction); file now: the "
                "file's length today, 'changed' when it differs (the session still "
                "has the version from its start; a new session reads the new text). "
                "The text itself is never shown.")


def _chars_cell(v):
    return tui.unk(v) or "{:,}".format(v)


def cmd_context(args, out):
    home = sources.home()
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
    cells = [(k, _short(src, home, 60) if k == "CLAUDE.md" and isinstance(src, str)
              else tui.unk(src) or src, _chars_cell(c),
              "" if now is None else "%s%s" % (_chars_cell(now), " changed"
                                               if resolve.context_changed((k, src, c, now))
                                               else ""))
             for k, src, c, now in rows]
    cells.append(("total", "", _chars_cell(total) + (" +%d unk" % unknown if unknown else ""),
                  ""))
    head = ("kind", "source", "chars", "file now")
    sw = min(60, max([len(head[1])] + [tui.dwidth(tui.clean(c[1])) for c in cells]))
    cw = max([len(head[2])] + [len(c[2]) for c in cells])
    kw = max(len(c[0]) for c in cells + [head])
    for c in [head] + cells:
        out.write(("%s  %s  %s  %s" % (tui.fit(c[0], kw), tui.fit(tui.clean(c[1]), sw),
                                       c[2].rjust(cw), c[3])).rstrip() + "\n")
    if not rows:
        out.write("(no context records in this transcript)\n")
    out.write("\n%s\n" % "\n".join(tui.wrap(CONTEXT_NOTE, _width())))
    return 0


MCP_NOTE = ("auth: Claude Code's own cache (~/.claude/mcp-needs-auth-cache.json) "
            "flagged the server as needing a login on that date; whether it still "
            "does is unknown. last session: the newest transcript here (loaded: it "
            "sent instructions or listed tools; unk: no record, not 'not loaded'). "
            "claude.ai connectors are known only from a transcript. cck never reads "
            ".credentials.json.")


def cmd_mcp(args, out):
    home = sources.home()
    d = os.path.abspath(args.dir)
    transcript = sources.latest_transcript(d)
    rows = resolve.mcp_table(d, transcript=transcript)
    if args.json:
        _print_json({"dir": d, "transcript": transcript,
                     "servers": [resolve.mcp_json(r) for r in rows]}, out)
        return 0
    out.write("%s\nlast session: %s\n" % (_short(d, home), _session_words(
        transcript) if transcript else "none (last session: unknown)"))
    head = ("server", "from", "auth", "last session")
    cells = [(_hook_cell(n), o, a, s) for n, o, a, s in rows]
    ws = [min(40, max([len(head[i])] + [tui.dwidth(tui.clean(c[i])) for c in cells]))
          for i in range(3)]

    def line(c):
        return "  ".join([tui.fit(c[i], ws[i]) for i in range(3)] + [c[3]])
    out.write(line(head).rstrip() + "\n")
    for c in cells:
        out.write(line(c).rstrip() + "\n")
    if not rows:
        out.write("(no MCP server configured here)\n")
    out.write("\n%s\n" % "\n".join(tui.wrap(MCP_NOTE, _width())))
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
    c = resolve.context_start(d, refresh=args.refresh, allow_untrusted=args.allow_untrusted)
    if c is NOT_TRUSTED:
        if args.json:
            _print_json({"dir": d, "context": NOT_TRUSTED, "trusted_by": trust["trusted_by"],
                         "project_settings": trust["settings"]}, out)
        else:
            out.write("%s: context at start %s\n%s\n" % (
                _short(d, home), NOT_TRUSTED.text, "\n".join(tui.wrap(
                    untrusted_text(trust, home), _width()))))
        return 1
    if c is UNKNOWN:
        if args.json:
            _print_json({"dir": d, "context": UNKNOWN}, out)
        else:
            out.write("%s: context at start unknown (claude /context failed, timed out "
                      "or printed nothing cck can read)\n" % _short(d, home))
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
        sw = max([len("MCP server")] + [tui.dwidth(tui.clean(m.name)) for m in c.servers])
        out.write("\n  %s  %8s  %9s  tools\n" % (tui.fit("MCP server", sw), "at start",
                                                 "all tools"))
        for m in c.servers:
            out.write("  %s  %8s  %9s  %d\n" % (tui.fit(tui.clean(m.name), sw),
                                               k(m.at_start), k(m.all_tools), len(m.tools)))
        for name, status in c.not_listed:
            out.write("  %s  no tools in /context (%s)\n" % (
                tui.fit(tui.clean(name), sw), status))
    out.write("\n%s\n" % "\n".join(tui.wrap(CONTEXT_START_NOTE, _width())))
    return 0


def cmd_tokens(args, out):
    """cck tokens: TOOLS -> Token usage for a folder or one session."""
    home = sources.home()
    sid = transcript = None
    if getattr(args, "turns", False) or getattr(args, "results", False):
        return cmd_conversation(args, out)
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
    ctx = resolve.context_start(d)
    parts = resolve.session_token_parts(transcript) if sid else None
    u = resolve.token_usage(d, ctx, sid, parts)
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
        cells.append(r)
        cells += [dataclasses.replace(k, item="  " + k.item) for k in r.children]
    iw = min(48, max([len("item")] + [tui.dwidth(tui.clean(tui.token_item_text(
        r, home))) for r in cells]))
    head = "%s  %-10s  %8s  %9s  %s" % (tui.fit("item", iw), "kind", "at start",
                                        "when used", "state")
    out.write(head + "\n")
    for r in cells:
        out.write(("%s  %-10s  %8s  %9s  %s" % (
            tui.fit(tui.clean(tui.token_item_text(r, home, iw)), iw),
            tui.TOKEN_KIND_WORD.get(r.kind, r.kind), tui.token_num(r.at_start, r.estimate),
            tui.token_num(r.when_used, r.estimate), r.state)).rstrip() + "\n")
    if not u.rows:
        out.write("(nothing measured)\n")
    out.write("\n%s\n" % "\n".join(line for n in u.notes for line in tui.wrap(n, _width())))
    return 0


def cmd_conversation(args, out):
    """cck tokens --session NAME --turns / --results: a session's context at
    each reply and its largest tool results, from its transcript
    (read-only; names, numbers and short target labels only)."""
    from . import inventory
    if not args.session:
        sys.stderr.write("cck: --turns and --results need --session NAME\n")
        return 2
    t = _find_session(args.session)
    if t is None:
        return 1
    sid = os.path.basename(t)[:-len(".jsonl")]
    conv = sources.conversation(t)
    if conv is UNKNOWN:
        sys.stderr.write("cck: the transcript of session %s cannot be read\n"
                         % _session_words(t))
        return 1
    top = args.top if isinstance(args.top, int) and args.top > 0 else inventory.CONV_TOP
    rows = inventory.conversation_rows(conv)
    largest = inventory.largest_results(conv, top)
    if args.json:
        data = {"session": sid, "name": _session_words(t), "transcript": t,
                "turns": len(conv["turns"]),
                "compactions": len(conv["compacts"]),
                "subagent_records_skipped": conv["sidechain"],
                "chars_per_token": resolve.CHARS_PER_TOKEN}
        if args.turns:
            data["rows"] = [{
                "kind": r["kind"], "turn": r["n"], "at": r["at"], "tokens": r["tokens"],
                "change": r["change"], "after_compaction": r["after_compact"],
                "user": list(r["turn"]["asked"]) if r["kind"] == "turn" else [],
                "tools": [dict(x) for x in r["turn"]["tools"]] if r["kind"] == "turn"
                else [],
                "input": r["turn"]["input"] if r["kind"] == "turn" else None,
                "cache_read": r["turn"]["cache_read"] if r["kind"] == "turn" else None,
                "cache_written": r["turn"]["cache_made"] if r["kind"] == "turn" else None,
                "before": r["compact"]["pre"] if r["kind"] == "compact" else None,
                "trigger": r["compact"]["trigger"] if r["kind"] == "compact" else None}
                for r in rows]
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
        out.write("%*s  %-12s  %9s  %9s  %s\n" % (w, "turn", "time", "context", "change",
                                                  "what it did"))
        for r in rows:
            ch = "" if r["change"] is None else ("+" if r["change"] >= 0 else "-") + \
                resolve.fmt_k(abs(r["change"]))
            tok = resolve.fmt_k(r["tokens"]) if isinstance(r["tokens"], int) else "?"
            if r["kind"] == "compact":
                out.write("%*s  %-12s  %9s  %9s  %s\n" % (
                    w, "", inventory._local(r["at"], True), tok, ch,
                    "compacted (from %s)" % (resolve.fmt_k(r["compact"]["pre"])
                                             if isinstance(r["compact"]["pre"], int)
                                             else "size not recorded")))
                continue
            did = ", ".join(list(r["turn"]["asked"]) + [
                inventory._call_text(x) for x in r["turn"]["tools"]]) or "reply only"
            out.write(("%*d  %-12s  %9s  %9s  %s" % (
                w, r["n"], inventory._local(r["at"], True), tok, ch,
                tui.clean(did))).rstrip() + "\n")
    if args.results:
        out.write("\nLargest tool results (~ = estimated from characters, %.0f a token)\n"
                  % resolve.CHARS_PER_TOKEN)
        nw = min(48, max([4] + [tui.dwidth(tui.clean(inventory._call_text(r)))
                                for r, _, _ in largest]))
        out.write("%s  %9s  %6s  %s\n" % (tui.fit("tool", nw), "tokens", "turn", "note"))
        for r, tok, live in largest:
            out.write(("%s  %9s  %6s  %s" % (
                tui.fit(tui.clean(inventory._call_text(r)), nw), "~" + resolve.fmt_k(tok),
                r["turn"] or "?", "" if live else "compacted away")).rstrip() + "\n")
        if not largest:
            out.write("(no tool results)\n")
    out.write("\n%s\n" % "\n".join(tui.wrap(inventory.SIDECHAIN_TEXT, _width())))
    return 0


def cmd_inventory(args, out):
    """cck inventory: the right pane's drill-down tree (kind -> owner ->
    item) of a folder or one session, as an indented list (read-only;
    /context as in cck tokens)."""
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
    inv = resolve.inventory(d, resolve.context_start(d), sess)
    if args.json:
        _print_json(inventory.inventory_json(inv), out)
        return 0
    where = "Session %s in %s" % (tui.clean(inv.name), _short(d, home)) if sess \
        else "Project %s" % _short(d, home)
    out.write(where + "\n")
    if inv.used is not None:
        out.write("%s%s tokens %s%s\n" % (resolve.fmt_k(inv.used), " of %s" % resolve.fmt_k(
            inv.max) if inv.max else "", inv.used_when,
            " (window size not known: %s)" % inv.max_why if inv.max_why else ""))
    else:
        out.write("tokens %s: %s\n" % (inv.used_when, inv.used_why))
    out.write(("! " if inv.warn else "") + inv.headline + "\n\n")
    rows = [(dep, n) for dep, n in inventory.walk(inv.nodes)]
    nw = min(56, max([4] + [tui.dwidth(tui.clean(inventory.label(n))) + 2 * dep
                            for dep, n in rows]))
    out.write("%s  %-34s  %8s  %s\n" % (tui.fit("name", nw), "state", "tokens", "note"))
    for dep, n in rows:
        tok = "" if n.tokens is None else ("~" if n.estimate else "") + resolve.fmt_k(n.tokens)
        name = "  " * dep + tui.clean(inventory.label(n))
        out.write(("%s  %-34s  %8s  %s" % (tui.fit(name, nw), tui.clean(n.state), tok,
                                          tui.clean(n.note))).rstrip() + "\n")
    out.write("\n%s\n" % "\n".join(line for x in inv.notes for line in tui.wrap(x, _width())))
    return 0


REMOTE_ITEMS = (remote.REMOTE_SERVER, resolve.REMOTE_PROMPT, remote.ARTIFACTS_SERVER)



def _short(path, home, width=None):
    """tui.short_path without control characters: folder names come from
    transcripts and /proc and are printed to a terminal."""
    return tui.clean(tui.short_path(path, home, width))

def cmd_remote(args, out):
    """cck remote: running remote-control sessions and what claude-code-remote
    and the appended prompt cost (read-only; --measure runs /context)."""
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
            r for r in resolve.token_usage_json(u)["rows"] if r["item"] in REMOTE_ITEMS])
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
            out.write("\n".join("  " + x for x in tui.wrap(line, w - 2)) + "\n")
        if "why" in entry:
            out.write("  %s\n" % entry["why"])
        out.write("\n  %s  %8s  %s\n" % (tui.fit("item", 32), "at start", "state"))
        for r in [r for r in u.rows if r.item in REMOTE_ITEMS]:
            for depth, x in [(0, r)] + [(1, k) for k in r.children]:
                out.write(("  %s  %8s  %s" % (tui.fit("  " * depth + tui.clean(x.item), 32),
                                               tui.token_num(x.at_start, x.estimate),
                                               x.state)).rstrip() + "\n")
            if r.state == "not measured" and r.item == remote.REMOTE_SERVER:
                out.write("\n".join("      " + x for x in tui.wrap(r.detail, w - 6)) + "\n")
        un = remote.unapproved(entry, sess["allowed"]) if "why" not in entry else {}
        if un:
            # The folder comes from /proc: quoted for the shell, then
            # control characters removed for the terminal.
            out.write("\n" + tui.clean("  Suggestion: deny the %d tools not pre-approved to save "
                                "%s tokens at the start: cck profile suggest --dir %s --save "
                                "%s" % (len(un), resolve.fmt_k(sum(un.values())),
                                        shlex.quote(sess["cwd"] or "."),
                                        profiles.SUGGESTED)) + "\n")
        out.write("\n")
    if ended:
        out.write("%d ended remote-control session%s under ~/.claude/bridge-spawn: not "
                  "measured (their connection details work only while they run).\n"
                  % (ended, "" if ended == 1 else "s"))
    out.write("\n" + "\n".join(tui.wrap(remote.ARTIFACTS_WHY, w)) + "\n")
    out.write("\nTo report to Claude Code (cck cannot fix these):\n")
    for x in remote.REPORT_TO_CLAUDE_CODE:
        out.write("\n".join(("  - " if i == 0 else "    ") + line
                            for i, line in enumerate(tui.wrap(x, w - 4))) + "\n")
    return 0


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
        out.write(profiles.command_line(args.name) + "\n\n" + "\n".join(
            tui.wrap(remote.SETTINGS_WARNING, _width())) + "\n")
        return 0
    d = os.path.abspath(args.dir)
    if args.action == "suggest":
        if args.artifacts:
            prof = profiles.suggest(None, artifacts=True, tools=False)
            out.write("\n".join(tui.wrap("Warning: with this deny, sessions can no longer "
                                         "publish artifacts. " + remote.ARTIFACTS_WHY,
                                         _width())) + "\n\n")
        else:
            hist = remote.history(d)
            if not hist:
                sys.stderr.write("cck: no measurement of a remote-control session in %s "
                                 "(run cck remote --measure while one runs there)\n"
                                 % _short(d, home))
                return 1
            prof = profiles.suggest(hist[-1])
            if not prof:
                out.write("Every claude-code-remote tool is pre-approved: nothing to deny.\n")
                return 0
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
    out.write("Type y and enter to write it (anything else: cancel): ")
    out.flush()
    answer = sys.stdin.readline().strip()
    if answer != "y":
        out.write("nothing changed\n")
        return 1
    res = profiles.apply(d, prof)
    out.write("%s%s\n" % (res["message"], " (backup: %s)" % res["backup"]
                           if res["backup"] else ""))
    return 0 if res["ok"] else 1


CONTEXT_KIND_TEXT = {"deferred": "loaded when used", "free": "free",
                     "buffer": "kept free for compaction"}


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
    kinds = {k: k.replace("-", " ") for k in disk.KINDS}
    lw = max([len("item")] + [tui.dwidth(tui.clean(it.label)) for it in items])
    lw = min(lw, 48)
    row = "%-8s  %-12s  %s  %s"
    out.write((row % ("size", "kind", tui.fit("item", lw), "note")).rstrip() + "\n")
    for it in items:
        out.write((row % (disk.fmt_size(it.size), kinds.get(it.kind, it.kind),
                          tui.fit(tui.disk_label_text(it, lw), lw),
                          disk.note_text(it))).rstrip() + "\n")
    out.write("total: %s%s\n" % (disk.fmt_size(known), " (+%d unknown)" % unknown
                                  if unknown else ""))
    out.write("\n%s\n" % "\n".join(tui.wrap(DISK_NOTE, _width())))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="cck", description=(
        "Read-only view of Claude Code plugins, skills and sessions. "
        "With no subcommand, starts the interactive UI."))
    p.add_argument("--dir", default=None,
                   help="directory to inspect (default: the current directory); "
                        "may also be given after the subcommand")
    sub = p.add_subparsers(dest="cmd")
    # SUPPRESS: a --dir after the subcommand overrides one before it, and a
    # missing one does not reset the top-level value.
    d_help = "directory to inspect (default: the current directory)"
    o = sub.add_parser("overview", help="plugin states for a directory")
    o.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    o.add_argument("--json", action="store_true")
    s = sub.add_parser("sessions", help="sessions and their pending skill differences")
    s.add_argument("query", nargs="*",
                   help="only sessions whose name, folder or id has all these words")
    s.add_argument("--json", action="store_true")
    e = sub.add_parser("explain", help="why a plugin or skill is on or off here")
    e.add_argument("name")
    e.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    e.add_argument("--json", action="store_true")
    q = sub.add_parser("search", help="search plugins and skills by name and description")
    q.add_argument("query", nargs="+",
                   help="words that must all match (quotes are not needed)")
    q.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    q.add_argument("--json", action="store_true")
    u = sub.add_parser("unused", help="plugins that are on but were never used")
    u.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    u.add_argument("--json", action="store_true")
    h = sub.add_parser("hooks", help="hooks in effect in a directory and how often they ran")
    h.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    h.add_argument("--session", default=None, metavar="NAME",
                   help="count runs in this session's transcript (" + SESSION_HELP +
                        "; default: the newest session of the directory)")
    h.add_argument("--json", action="store_true")
    m = sub.add_parser("mcp", help="MCP servers for a directory: where from, auth, "
                                   "last session")
    m.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    m.add_argument("--json", action="store_true")
    k = sub.add_parser("disk", help="disk space used by Claude Code data (lists only)")
    k.add_argument("--sort", choices=disk.SORTS, default="size",
                   help="size (largest first, the default) or name")
    k.add_argument("--json", action="store_true")
    c = sub.add_parser("context", help="what a session's context holds at the start, "
                                       "by size (chars)")
    c.add_argument("session", metavar="SESSION", help="the session: " + SESSION_HELP)
    c.add_argument("--json", action="store_true")
    x = sub.add_parser("context-start", help="what a new session here holds at the "
                                             "start, in tokens (Claude Code's /context)")
    x.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    x.add_argument("--refresh", action="store_true",
                   help="run /context again instead of using the cached result")
    x.add_argument("--allow-untrusted", action="store_true",
                   help="run /context even in a folder with project settings that "
                        "Claude Code has not trusted (its MCP servers may start)")
    x.add_argument("--json", action="store_true")
    t = sub.add_parser("tokens", help="everything that takes context in a folder or a "
                                      "session, one row each, in tokens")
    tw = t.add_mutually_exclusive_group()
    tw.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    tw.add_argument("--session", default=None, metavar="NAME",
                    help="a session (" + SESSION_HELP + "): its folder's numbers, marked "
                         "with what the session loaded")
    t.add_argument("--turns", action="store_true",
                   help="with --session: the context size at each reply (turn), with "
                        "the compactions")
    t.add_argument("--results", action="store_true",
                   help="with --session: the largest tool results (tokens estimated "
                        "from characters)")
    t.add_argument("--top", type=int, default=None, metavar="N",
                   help="with --results: how many (default %d)" % 20)
    t.add_argument("--json", action="store_true")
    iv = sub.add_parser("inventory", help="the drill-down tree of a folder or a session: "
                                          "kind, owner, item, with state and tokens")
    iw = iv.add_mutually_exclusive_group()
    iw.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    iw.add_argument("--session", default=None, metavar="NAME",
                    help="a session (" + SESSION_HELP + ")")
    iv.add_argument("--json", action="store_true")
    rc = sub.add_parser("remote", help="running remote-control sessions: what their own "
                                       "MCP server and appended prompt cost")
    rc.add_argument("--measure", action="store_true",
                    help="run /context %d times with and %d without the appended prompt, "
                         "with only the session's MCP config (contacts its remote "
                         "server)" % (remote.RUNS, remote.RUNS))
    rc.add_argument("--refresh", action="store_true",
                    help="with --measure: measure again even if cached")
    rc.add_argument("--allow-untrusted", action="store_true",
                    help="with --measure: also in a folder Claude Code has not trusted")
    rc.add_argument("--json", action="store_true")
    pf = sub.add_parser("profile", help="settings profiles (~/.config/cck/profiles): "
                                        "list, show, suggest, apply, command")
    pf.add_argument("action", choices=("list", "show", "suggest", "apply", "command"))
    pf.add_argument("name", nargs="?", default=None)
    pf.add_argument("--dir", default=argparse.SUPPRESS, help=d_help)
    pf.add_argument("--artifacts", action="store_true",
                    help="suggest: deny claude-artifacts (sessions can no longer publish "
                         "artifacts)")
    pf.add_argument("--save", default=None, metavar="NAME",
                    help="suggest: save the suggestion as this profile")
    return p


COMMANDS = {"overview": cmd_overview, "sessions": cmd_sessions,
            "explain": cmd_explain, "search": cmd_search, "unused": cmd_unused,
            "hooks": cmd_hooks, "mcp": cmd_mcp, "disk": cmd_disk,
            "context": cmd_context, "context-start": cmd_context_start,
            "tokens": cmd_tokens, "inventory": cmd_inventory, "remote": cmd_remote,
            "profile": cmd_profile}


class CleanWriter:
    """Text-mode output: every control or bidi character except newline and
    tab becomes a space (tui.clean), so a skill name or plugin id from a
    third-party SKILL.md cannot send escape sequences to the terminal."""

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
    args = build_parser().parse_args(argv)
    if not getattr(args, "json", False):
        out = CleanWriter(out)
    args.dir_given = args.dir is not None
    args.dir = args.dir or os.getcwd()
    if not os.path.isdir(args.dir):
        # A typo would otherwise look like a project with no project or
        # local settings.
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
        # claude runs in its own session, so the terminal's SIGINT did not
        # reach it, and no thread is left to enforce its timeout.
        sources.stop_running()
        sources.finish_context()
        sys.stderr.write("cck: interrupted\n")
        return 130
