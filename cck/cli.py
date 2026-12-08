"""Command line entry for cck (read-only).

    cck                                   interactive UI
    cck overview [--dir DIR] [--json]
    cck sessions [--json]
    cck explain NAME [--dir DIR] [--json]
    cck search QUERY... [--dir DIR] [--json]
"""

import argparse
import json
import os
import shutil
import sys

from . import resolve, sources, tui
from .model import UNKNOWN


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
    out.write("%s\n%s\n" % (tui.short_path(ov.dir, sources.home()), ov.summary))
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


def cmd_sessions(args, out):
    details = resolve.session_details()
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
    # cwd varies in width, so it comes last and the other columns line up.
    row = "%-8s %-12s %-11s %-5s %-" + str(vw) + "s %-10s %-16s %s\n"
    out.write(row % ("id", "name", "kind", "state", "version", "tmux", "pending", "cwd"))
    behind = None
    for d, ver in zip(details, vers):
        s = d.session
        behind = behind or resolve.version_behind(s.version)
        out.write(row % (
            s.short_id, tui.fit(str(s.name), 12).rstrip(), tui.unk(s.kind) or s.kind,
            tui.fmt_state(s.state), ver,
            tui.unk(s.tmux) or str(s.tmux), tui.fmt_pending(s.pending),
            tui.short_path(s.cwd, home)))
        out.write("  %s\n" % tui.mcp_text(d))   # as in the TUI description bar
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
                lines += pending_lines(detail.diffs)
            lines += not_compared_lines(detail.not_compared)
            continue
        lines.append("  " + _node_text(node, home))
        leaves = [x.title for x in node.children if x.kind == "skill"]
        if leaves:
            lines += ["    " + x for x in tui.wrap(", ".join(leaves), width - 4)]
        for c in node.children:
            if c.kind != "skill":
                lines.append("    " + _node_text(c, home))
    return lines


def _node_text(node, home):
    if node.kind == "plugin":
        title = "%s %s" % (tui.fmt_mark(node.mark) if node.mark is not None else "",
                           node.title)
        if node.version is not None:
            title += " " + tui.fmt_version(node.version)
    elif node.kind == "dir":
        title = tui.short_path(node.title, home)
    else:
        title = node.title
    text = "%s  %d/%d loaded" % (title.strip(), node.loaded, node.expected)
    if node.src is not None:
        text += "  [%s]" % tui.fmt_src(node.src)
    agg = tui._aggregate(node)
    return text + ("  " + agg if agg else "")


def pending_lines(diffs):
    """Diffs grouped by kind, source and reason (e.g. all skills of one
    plugin): the names on one line, the reason indented below it."""
    groups = {}
    for x in diffs:
        groups.setdefault((x.kind, tui.fmt_src(x.src), x.reason), []).append(x.name)
    lines = []
    for (kind, src, reason), names in groups.items():
        what = names[0] if len(names) == 1 else "%d skills: %s" % (
            len(names), ", ".join(names))
        lines.append("    %s %s  [%s]" % (kind, what, src))
        lines.append("        " + reason)
    return lines


def not_compared_lines(items):
    """Names the diff could not judge, grouped by reason."""
    groups = {}
    for x in items or []:
        groups.setdefault(x.reason, []).append(x.name)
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
    return p


COMMANDS = {"overview": cmd_overview, "sessions": cmd_sessions,
            "explain": cmd_explain, "search": cmd_search}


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
        sys.stderr.write("cck: interrupted\n")
        return 130
