"""Interactive curses UI for cck (read-only).

Everything except run() is pure: App holds the state and turns it into a
list of screen lines (render), so it can be tested without a terminal.
curses is imported only inside run().
"""

import os
import re
import sys
import textwrap
import threading
import time
import unicodedata

from . import resolve, sources
from .model import (
    DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED, LATEST_OUTDATED, LAYER_ACCOUNT,
    LAYER_BUNDLED, LAYER_PROJECT_COMMANDS, LAYER_PROJECT_SKILLS, LAYER_SKILLS,
    LAYER_USER_COMMANDS, NA, NONE_RECORDED, SKILL_OVERRIDE_HIDDEN, SRC_ABBR, UNKNOWN,
    UNKNOWN_SHORT,
)

_T0 = time.monotonic()
OPEN_MARK, CLOSED_MARK = "▾", "▸"   # tree nodes ("v" / ">" in ASCII mode)
MIN_W, MIN_H = 60, 14
PENDING = "pending"   # a value still loading in the background (tok column: "…")
# Loader job kinds, in the order the header names them while they load.
LOADING = ("sessions", "diffs", "plugins", "skills", "tokens")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"   # header while loading; "|/-\\" in ASCII mode
LEGEND_PLUGINS = ("[G]user [P]project [x]off here [ ]off [=]r/o [-]r/o off [!]missing"
                  " *=update unk=unknown ·=n/a")
# In ~ the project settings file is the user settings file: [G] means "on here".
LEGEND_HOME = "[G]on here [ ]off [=]r/o [-]r/o off [!]missing *=update unk=unknown ·=n/a"
LEGEND_SESSION = ("+appear -disappear ?no source n/c=not compared bndl=bundled"
                  " unk=unknown ·=n/a")
# What the src column's codes mean (CLI text output; the TUI has it in help).
LEGEND_SRC = ("src: user/proj/locl = the settings layer that decides; acct = account "
              "sync, bltn = built-in, skls = ~/.claude/skills, pskl = <dir>/.claude/skills, "
              "ucmd = ~/.claude/commands, pcmd = <dir>/.claude/commands, bndl = bundled "
              "with Claude Code")
# Written on the bottom border when the legend line in use has no room for it.
LEGEND_TAIL = "unk=unknown ·=n/a"
CLOSE_TEXT = "j/k scroll, space/b page, g/G top/end; any other key closes."
BUNDLED_SEARCH_NOTE = ("(bundled skills are searched only if a recent session "
                       "loaded them)")
KEYS_LINE = "tab pane  enter/z fold  / search  e explain  t tmux  r reload  h help  q quit"
SEARCH_KEYS_LINE = "type to filter  enter keep filter  esc clear  backspace delete"
# Compact variants for panes narrower than the full lines (60 to 79 columns).
# Every plugin mark and the "*" update flag stay in each variant; the TINY
# ones (57 columns) leave "unk" and "·" to LEGEND_TAIL on the bottom border.
LEGEND_PLUGINS_SHORT = ("[G]user [P]proj off:[ ][x]here [=]r/o [-]r/o off [!]miss *=upd"
                        " unk=unkn ·=n/a")   # 77
LEGEND_PLUGINS_TINY = "[G]user [P]proj [=]r/o [!]miss *upd off:[ ][x]here [-]r/o"  # 57
LEGEND_HOME_TINY = "[G]on here [ ]off [=]r/o [-]r/o off [!]miss *=upd"
LEGEND_SESSION_SHORT = "+appear -vanish ?no src n/c=not compared unk=unkn ·=n/a"
KEYS_LINE_SHORT = "tab pane / search e explain t tmux r reload h help q quit"  # 57
SEARCH_KEYS_LINE_SHORT = "type to filter  enter keep  esc clear  backspace delete"
HELP_TEXT = [
    "cck is read-only: it never changes settings or other sessions.",
    "",
    "Keys",
    "  up/down, k/j   move",
    "  pgup/pgdn      move one screen (also space/b in this help and",
    "                 the explain and tmux overlays)",
    "  home/end, g/G  first / last row",
    "  tab            switch pane",
    "  enter, space   open or close the selected node (group, plugin,",
    "                 directory) in the right pane",
    "  right / left   open / close it; left on a skill or a closed node",
    "                 moves to the node above it",
    "  z              open every node, or close them all if all are open",
    "  /              search plugins and skills (esc ends); in a session,",
    "                 skills by name or description, opening their nodes",
    "  e              explain the selected plugin or skill",
    "  t              show tmux info of the selected session",
    "  r              reload everything",
    "  h              this help",
    "  q              quit",
    "",
    "Marks",
    "  [G] on in user settings and on here (in ~: on here)",
    "  [P] off in user settings, on only here",
    "  [x] on in user settings, turned off here",
    "  [ ] off",
    "  [=] read-only (r/o), on: account-synced or built-in; cck does not",
    "      toggle it, but enabledPlugins in settings still applies",
    "  [-] read-only, off (src shows the settings layer if one decides)",
    "  [!] named in enabledPlugins but not installed",
    "  ver 1.0.0*   the local marketplace copy has a newer version",
    "  +1P -1x      under a project: plugins turned on [P] / off [x] there",
    "               (under ~: by local settings, compared with user settings)",
    "",
    "Columns",
    "  st      mark (above)",
    "  ver     installed version    latest  from the local marketplace copy",
    "  uses    times used, as counted by Claude Code; none: a skill with",
    "          no entry in skillUsage (it lists only skills used so far)",
    "  tok     always-on token estimate (from claude plugin details;",
    "          … while that still runs in the background)",
    "  src     the deciding settings layer: user, proj (project), locl",
    "          (local); or where it comes from: acct (account sync),",
    "          bltn (built-in), skls (~/.claude/skills), pskl (project",
    "          .claude/skills), ucmd (~/.claude/commands), pcmd (project",
    "          .claude/commands), bndl (bundled with Claude Code)",
    "  act     loaded in the session now    exp  expected from settings",
    "  status  why a session row differs (the full reason: e):",
] + ["          %-8s %s" % pair for pair in resolve.STATUS_TEXT] + [
    "  3/4     on a node: skills loaded / expected (n/c ones included)",
    "",
    "Session detail",
    "  A tree, two columns of indent per level (" + OPEN_MARK + " open, " + CLOSED_MARK
    + " closed):",
    "  NEEDS ATTENTION   every + - ? n/c row, with its plugin prefix;",
    "                    shown only when there is one",
    "  Bundled with Claude Code <version>   bndl; comes with Claude Code;",
    "                    starts closed",
    "  Plugins           one node per plugin: mark, version, loaded/",
    "                    expected; account-synced (anthropic-skills) and",
    "                    built-in ones too; start closed (rows that need",
    "                    attention are in NEEDS ATTENTION)",
    "  Your skills & commands   ~/.claude and this directory's .claude",
    "                    skills and commands, one node per directory",
    "  A closed node's status column counts what needs attention below",
    "  it (+2 -1 n/c9). The description bar says what a skill does",
    "  (e shows all of it); its status is in the columns.",
    "  d       diff: + would appear after reload, - would disappear,",
    "          ? loaded but no known source; blank when the row is not a",
    "          difference (a not-compared row shows exp unk)",
    "  n/c     not compared: a skill the diff cannot judge (loaded with",
    "          no checkable source, or expected but possibly not loaded by",
    "          this session kind or version); not counted as pending;",
    "          select the row to see why",
    "  state   busy, idle, wait (waiting), blkd (blocked)",
    "  v2.1.317 < 2.1.339  under a session: it runs an older Claude Code",
    "          than the newest installed; bundled skills and account-synced",
    "          plugin loading depend on the version (a restart updates it)",
    "  shadowed      a skill or command whose name an earlier source uses",
    "          (personal over project, skill over command); not loaded",
    "  seen in X     a bundled skill this directory's newest session did",
    "          not load; seen in Claude Code X in another session",
    "",
    "Explain: a row starting with '>' is the settings layer that decides.",
    "unk = unknown, · = not applicable.",
    "In ~ the project settings file is the user settings file, so [G] means",
    "'on here' (user settings, or local settings in ~/.claude); the badge",
    "under ~ counts plugins that local settings turn on (+P) or off (-x).",
    "",
    CLOSE_TEXT,
]

_HEX = re.compile(r"^[0-9a-f]{8,40}$")
# C0 and C1 controls (U+009B is an 8-bit CSI), DEL, and bidi marks,
# embeddings, overrides and isolates, which can reorder what is shown.
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")

BOX_ASCII = str.maketrans({"─": "-", "│": "|", "┌": "+", "┐": "+",
                           "└": "+", "┘": "+", "├": "+", "┤": "+",
                           "┴": "+", "┬": "+", "·": ".", "…": "~", "▾": "v", "▸": ">",
                           **dict(zip(SPINNER, "|/-\\|/-\\|/"))})


# ---------------------------------------------------------------- text helpers

def cwidth(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def dwidth(text):
    return sum(cwidth(c) for c in text)


def clean(text):
    return _CTRL.sub(" ", str(text))


def fit(text, width, align="left"):
    """Truncate (with an ellipsis) or pad text to exactly width columns."""
    if width <= 0:
        return ""
    text = clean(text)
    if dwidth(text) > width:
        out, w = [], 0
        for c in text:
            if w + cwidth(c) > width - 1:
                break
            out.append(c)
            w += cwidth(c)
        text = "".join(out) + "…"
    pad = " " * (width - dwidth(text))
    return pad + text if align == "right" else text + pad


def unk(value, short=True):
    if value is UNKNOWN:
        return UNKNOWN_SHORT if short else "unknown"
    if value is NA:
        return NA.text
    return None


def fmt_version(v):
    u = unk(v)
    if u is not None:
        return u
    v = str(v)
    return v[:7] if _HEX.match(v) else v


def fmt_installed(plugin, width=7):
    """Installed version; a trailing '*' marks an available update."""
    v = fmt_version(plugin.version)
    if plugin.latest_status != LATEST_OUTDATED:
        return v
    while v and dwidth(v) >= width:
        v = v[:-1]   # keep the marker visible in a narrow column
    return v + "*"


def fmt_count(usage):
    c = getattr(usage, "count", UNKNOWN)
    if c is NONE_RECORDED:
        return NONE_RECORDED.text
    u = unk(c)
    return u if u is not None else "%dx" % c


def fmt_tokens(t):
    if t is PENDING:
        return "…"
    u = unk(t)
    if u is not None:
        return u
    if not isinstance(t, int):
        return UNKNOWN_SHORT
    return str(t) if t < 1000 else "%.1fk" % (t / 1000.0)


def fmt_src(src):
    u = unk(src)
    if u is not None:
        return u
    return SRC_ABBR.get(src, str(src)[:4])


def fmt_mark(mark):
    return UNKNOWN_SHORT if mark is UNKNOWN else "[%s]" % mark


def fmt_state(state):
    u = unk(state)
    if u is not None:
        return u
    return {"blocked": "blkd", "waiting": "wait"}.get(state, str(state)[:4])


def fmt_mcp(mcp):
    """'mcp ok', 'mcp: 1 pend 0 fail', 'mcp unknown' (unknown parts: unk)."""
    if mcp is UNKNOWN:
        return "mcp unknown"
    pend, fail = mcp.pending, mcp.failed
    if pend is UNKNOWN and fail is UNKNOWN:
        return "mcp unknown"
    if pend or fail:
        return "mcp: %s pend %s fail" % (
            UNKNOWN_SHORT if pend is UNKNOWN else len(pend),
            UNKNOWN_SHORT if fail is UNKNOWN else len(fail))
    if pend is UNKNOWN or fail is UNKNOWN:
        return "mcp: %s pend %s fail" % (unk(pend) or 0, unk(fail) or 0)
    return "mcp ok"


def fmt_pending(p):
    if p is UNKNOWN or not isinstance(p, dict):
        return "pending unk"
    parts = ["%s%d" % (k, p.get(k, 0)) for k in (DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED)
             if p.get(k)]
    return "pending " + " ".join(parts) if parts else "pending none"


def fmt_not_compared(n, short=False):
    """'10 not compared' ('10 n/c' when short): names the diff could not
    judge (loaded with no checkable source, or expected but possibly not
    loaded by this session kind or version). Not part of pending."""
    return "%d %s" % (n, "n/c" if short else "not compared")


def short_path(path, home, width=None):
    """~ for home; abbreviate middle components to one letter if too long."""
    if not path:
        return UNKNOWN_SHORT
    p = path
    if home and (p == home or p.startswith(home.rstrip("/") + "/")):
        p = "~" + p[len(home.rstrip("/")):]
    if width is None or dwidth(p) <= width:
        return p
    parts = p.split("/")
    for i in range(len(parts) - 1):
        if parts[i] not in ("", "~"):
            parts[i] = parts[i][0]
            if dwidth("/".join(parts)) <= width:
                break
    return fit("/".join(parts), width).rstrip()


def _pick(width, full, short):
    """The full text if it fits in width columns, else the compact one."""
    return full if dwidth(full) <= width else short


def _value_text(value):
    """A settings value as shown in explain: JSON spelling, not Python's."""
    if value is UNKNOWN:
        return "unknown"
    if value is None:
        return "not set"
    if value is True or value is False:
        return "true" if value else "false"
    u = unk(value, short=False)
    return u if u is not None else str(value)


DECIDES = "> "        # starts the deciding row, so wrapping cannot split it off
DECIDES_NOTE = "(> marks the layer that decides)"


def layer_lines(layers, path_text, inline=False):
    """Explain rows grouped under a heading per setting ("enabledPlugins[id]:",
    "skillOverrides[name]:"); the deciding row starts with "> " and a last
    line says so. The file path goes in parentheses (inline) or on its own
    line."""
    lines, key, decided = [], None, False
    for r in layers:
        k = getattr(r, "key", "")
        if k and k != key:
            key = k
            lines.append(k + ":")
        mark = DECIDES if getattr(r, "decides", False) else "  "
        decided = decided or mark == DECIDES
        text = "%s%-8s %-8s %s" % (mark, r.layer, _value_text(r.value), r.note)
        if inline:
            text += "  (%s)" % (path_text(r.path) if r.path else "-")
        lines.append(text)
        if not inline and r.path:
            lines.append("           " + path_text(r.path))
    if decided:
        lines.append(DECIDES_NOTE)
    return lines


def wrap(text, width):
    """Wrap each line; continuation lines keep the line's leading indent and
    paths are not split at hyphens."""
    out = []
    width = max(1, width)
    for para in clean_lines(text):
        indent = para[:len(para) - len(para.lstrip(" "))]
        if not indent and para.startswith(DECIDES):
            indent = " " * len(DECIDES)   # continuation of a deciding explain row
        if dwidth(indent) > width // 2:
            indent = ""
        out.extend(textwrap.wrap(para, width, subsequent_indent=indent,
                                 break_on_hyphens=False) or [""])
    return [fit(x, width).rstrip() for x in out]


def clean_lines(text):
    return [clean(x) for x in str(text).split("\n")]


# ---------------------------------------------------------------- right pane rows
#
# A row is a dict: {"kind": ..., "text": str, "sel": bool, ...payload}.

MIN_NAME = 10
_PLUGIN_COLS = [("st", 3), ("ver", 7), ("latest", 7), ("uses", 5), ("tok", 4), ("src", 4)]


def plugin_cols(width):
    """[(column, width)] for the plugin table, plugin name taking the rest.
    In a narrow pane the latest and then the tok column are dropped so that
    the src column always stays visible."""
    cols = list(_PLUGIN_COLS)
    for drop in ("latest", "tok"):
        if width - 1 - sum(w for _, w in cols) - len(cols) >= MIN_NAME:
            break
        cols = [c for c in cols if c[0] != drop]
    name = max(6, width - 1 - sum(w for _, w in cols) - len(cols))
    return cols[:1] + [("plugin", name)] + cols[1:]


_RIGHT = ("uses", "tok")


def _plugin_line(width, values):
    return fit(" " + " ".join(fit(values[c], w, "right" if c in _RIGHT else "left")
                              for c, w in plugin_cols(width)), width)


def plugin_header(width):
    return _plugin_line(width, {c: c for c, _ in plugin_cols(width)})


def plugin_row_text(state, width):
    p = state.plugin
    ver = dict(plugin_cols(width))["ver"]
    return _plugin_line(width, {
        "st": fmt_mark(state.mark), "plugin": p.name, "ver": fmt_installed(p, ver),
        "latest": fmt_version(p.latest), "uses": fmt_count(state.usage),
        "tok": fmt_tokens(state.tokens), "src": fmt_src(state.src)})


def _short_label(parts):
    """The one mark a skill row has room for (the CLI writes them all): the
    first of resolve.skill_label_parts, except that shadowed goes before an
    override that does not hide the skill (it is not loaded either way)."""
    kinds = dict(parts)
    if not parts:
        return ""
    kind, v = parts[0]
    if resolve.LABEL_SHADOWED in kinds and kind == resolve.LABEL_OVERRIDE \
            and v not in SKILL_OVERRIDE_HIDDEN:
        kind, v = resolve.LABEL_SHADOWED, kinds[resolve.LABEL_SHADOWED]
    if kind == resolve.LABEL_BUNDLED_UNKNOWN:
        return "unk (disableBundledSkills)"
    if kind == resolve.LABEL_BUNDLED_OFF:
        return "off (disableBundledSkills)"
    if kind == resolve.LABEL_OVERRIDE:
        return v
    if kind == resolve.LABEL_IGNORED:
        return "(ignored %s)" % v
    if kind == resolve.LABEL_SHADOWED:
        return "shadowed"
    ver = v.get("version") if isinstance(v, dict) else None
    return "seen in %s" % (ver if isinstance(ver, str) else "another dir")


def skill_row_text(skill, width, src=None):
    """Skill line under a plugin: name (and override) span the plugin table's
    name/ver/latest columns, uses and src line up with the plugin row."""
    label = skill.short if ":" in skill.name else skill.name
    ov = _short_label(resolve.skill_label_parts(skill))
    cols = plugin_cols(width)
    names = [c for c, _ in cols]
    left = 1 + sum(w + 1 for c, w in cols[:names.index("uses")]) - 7
    lw = max(4, left)
    if ov:
        # The name keeps up to 60% of the space (all of it if shorter); the
        # override is cut first. explain and the description bar show it whole.
        nw = min(dwidth(clean(label)), max(4, lw * 3 // 5))
        ow = min(dwidth(ov), max(0, lw - nw - 1))
        text = fit(label, lw - ow - 1) + " " + fit(ov, ow) \
            if ow >= min(3, dwidth(ov)) else fit(label, lw)
    else:
        text = fit(label, lw)
    tail = [fit(fmt_count(skill.usage), 5, "right")]
    if "tok" in names:
        tail.append(fit("", 4))
    tail.append(fit(fmt_src(src) if src is not None else "", 4))
    return fit("      " + text + " " + " ".join(tail), width)


def group_row_text(title, count, width, src, is_open=None):
    """A skill group row of the project view; is_open (True / False) adds
    the fold mark before the title, None leaves the space blank."""
    mark = " " if is_open is None else OPEN_MARK if is_open else CLOSED_MARK
    text = "   %s %s (%s)" % (mark, title, unk(count) or count)
    return fit(fit(text, width - 5) + " " + fit(fmt_src(src), 4), width)


def overview_rows(overview, expanded, width, query="", groups=None):
    """Rows for the project view. Search filters plugins and skills."""
    rows = []
    groups = groups or []
    if query:
        hits = resolve.filter_hits(query, overview.states, groups)
        for h in hits:
            if h.state is not None:
                rows.append(_plugin_row(h.state, width))
                skills = h.state.skills if h.plugin_matched and h.state.plugin.id in expanded \
                    else h.skills
                for s in ([] if skills is UNKNOWN else skills):
                    rows.append(_skill_row(s, width, h.state))
            else:
                src = h.skills[0].source if h.skills else LAYER_SKILLS
                rows.append({"kind": "group", "sel": True, "key": "group:" + src,
                             "skills": h.skills,
                             "text": group_row_text(_group_title(src), len(h.skills),
                                                    width, src)})
                for s in h.skills:
                    rows.append(_skill_row(s, width, None))
        if not rows:
            rows.append({"kind": "empty", "sel": False,
                         "text": fit("  no plugin or skill matches %r" % query, width)})
            rows.append({"kind": "empty", "sel": False, "text": fit(
                "  " + BUNDLED_SEARCH_NOTE, width)})
        return rows
    for st in overview.states:
        rows.append(_plugin_row(st, width, st.plugin.id in expanded))
        if st.plugin.id in expanded:
            if st.skills is UNKNOWN:
                rows.append({"kind": "note", "sel": False,
                             "text": fit("      skills: unknown", width)})
            elif not st.skills:
                rows.append({"kind": "note", "sel": False,
                             "text": fit("      (no skills)", width)})
            else:
                for s in st.skills:
                    rows.append(_skill_row(s, width, st))
    for i, group in enumerate(groups):
        if group is UNKNOWN:
            # extra_skill_groups() order (resolve.GROUP_SOURCES).
            src = resolve.GROUP_SOURCES[min(i, len(resolve.GROUP_SOURCES) - 1)]
            rows.append({"kind": "group", "sel": True, "key": "group:" + src,
                         "skills": UNKNOWN,
                         "text": group_row_text(_group_title(src), UNKNOWN, width, src)})
            continue
        if not group:
            continue
        src = group[0].source
        key = "group:" + src
        rows.append({"kind": "group", "sel": True, "key": key, "skills": group,
                     "text": group_row_text(_group_title(src), len(group), width, src,
                                            key in expanded)})
        if key in expanded:
            for s in group:
                rows.append(_skill_row(s, width, None))
    return rows


GROUP_TITLES = {LAYER_SKILLS: "user skills", LAYER_PROJECT_SKILLS: "project skills",
                LAYER_USER_COMMANDS: "user commands",
                LAYER_PROJECT_COMMANDS: "project commands",
                LAYER_ACCOUNT: "account skills", LAYER_BUNDLED: "bundled skills"}
GROUP_TEXT = {
    LAYER_SKILLS: "Skills in ~/.claude/skills are not plugins; they load in every directory.",
    LAYER_PROJECT_SKILLS: ("Skills in this directory's .claude/skills are not plugins; "
                           "they load only in this directory."),
    LAYER_USER_COMMANDS: ("Commands in ~/.claude/commands (*.md) load as skills named by "
                          "the file name, in every directory."),
    LAYER_PROJECT_COMMANDS: ("Commands in this directory's .claude/commands (*.md) load "
                             "as skills named by the file name, only here."),
    LAYER_ACCOUNT: "Account-synced skills are not plugins; they load in every directory.",
    LAYER_BUNDLED: ("Skills bundled with Claude Code that recent sessions loaded "
                    "(found in the executable); skillOverrides can hide them, and "
                    "disableBundledSkills turns them all off."),
}


SESSION_GROUP_TEXT = {
    "group:attention": ("Skills whose loaded state differs from the settings (+ - ?) or "
                        "could not be compared (n/c); e explains a row."),
    "group:bundled": ("Skills compiled into Claude Code; they come with the version the "
                      "session runs and cannot be uninstalled."),
    "group:plugins": ("Skills of installed plugins, including account-synced and built-in "
                      "ones; enabledPlugins turns a plugin on or off."),
    "group:yours": ("Your own skills and commands: ~/.claude/skills and commands, and this "
                    "directory's .claude/skills and commands."),
    "group:other": "Loaded names that no known source provides.",
}


def node_lines(node, home=None):
    """Explain overlay of a session tree node that is not a plugin: what
    the group is, its counts, and every row below it that needs attention
    with its full reason."""
    text = SESSION_GROUP_TEXT.get(node.key) or GROUP_TEXT.get(node.src, node.description)
    title = short_path(node.title, home) if node.kind == "dir" else node.title
    lines = [title, text or ""]
    if node.key != "group:attention":
        lines += ["", "loaded %d of %d expected (n/c included)" % (node.loaded,
                                                                   node.expected)]
    leaves = [x for x in resolve._leaves(node.children) if x.diff]
    if leaves:
        lines += ["", "Needs attention:"]
    for x in leaves:
        lines.append("  %s %s [%s]: %s" % (x.diff, x.title, fmt_src(x.src), x.reason))
    return lines


def plugin_text(p):
    """'<id>: what it does' for the description bar (plugin.json or
    marketplace description, and the MCP servers it brings)."""
    text = "%s: %s" % (p.id, p.description or resolve.NO_DESCRIPTION)
    if p.mcp_servers:
        text += " MCP servers it brings: %s." % ", ".join(p.mcp_servers)
    return text


def row_description(row):
    """The full description of a plugin or skill row (for e)."""
    if row["kind"] == "plugin":
        return plugin_text(row["state"].plugin).split(": ", 1)[1]
    if row["kind"] == "skill":
        s, st = row["skill"], row["state"]
        if s.source == LAYER_BUNDLED:
            return resolve.skill_description(bundled=s.description)
        return resolve.skill_description(frontmatter=s.description,
                                         plugin=st.plugin if st is not None else None)
    return row["node"].description


def skill_status_text(s, summary=""):
    """Sentences about a project-view skill's status (override, bundled
    off, shadowed, seen in, uses); shown by e, not in the description bar.
    Sentences that summary (the explain summary shown below them) already
    holds are left out."""
    parts = []
    if isinstance(s.override_ignored, str):
        parts.append("skillOverrides %r is set but has no effect on plugin skills."
                     % s.override_ignored)
    elif isinstance(s.override, str):
        parts.append("Override: %s." % s.override)
    if s.off_by is UNKNOWN:
        parts.append("Unknown: %s, so whether it loads here is unknown." % (
            resolve.BUNDLED_OFF_UNKNOWN))
    elif s.off_by:
        parts.append("Off: disableBundledSkills is true in %s (inferred from the "
                     "Claude Code executable, not tested)." % resolve.LAYER_TEXT.get(
                         s.off_by, s.off_by))
    if s.shadowed_by:
        parts.append("Shadowed: a %s of the same name takes precedence, so this "
                     "one is not loaded." % resolve.shadow_text(s.shadowed_by))
    if s.seen_in:
        parts.append(resolve.seen_sentence(s.seen_in))
    uses = resolve._uses(s.usage)
    parts.append(uses[0].upper() + uses[1:] + ".")
    low = summary.lower()
    return " ".join(p for p in parts if p.rstrip(".").lower() not in low)


def _group_title(src):
    return GROUP_TITLES.get(src, "user skills")


def group_overlay(row):
    """(title, lines) of e on a project-view skill group row: what the
    group is (as in the description bar), its count and its skills."""
    src = row["key"][len("group:"):]
    title = _group_title(src)
    skills = row.get("skills")
    lines = [GROUP_TEXT.get(src, GROUP_TEXT[LAYER_SKILLS]), ""]
    if skills is UNKNOWN:
        lines.append("Skills: unknown (the directory could not be read).")
    else:
        skills = skills or []
        lines.append("%d skill%s: %s" % (len(skills), "" if len(skills) == 1 else "s",
                                         ", ".join(s.name for s in skills)))
        lines += ["", "Open the group (enter) and select a skill; e explains it."]
    return ("explain " + title, lines + ["", CLOSE_TEXT])


def _plugin_row(st, width, is_open=None):
    """is_open (True / False): the fold mark goes in the blank first column,
    so the name keeps its width."""
    text = plugin_row_text(st, width)
    if is_open is not None and text.startswith(" "):
        text = (OPEN_MARK if is_open else CLOSED_MARK) + text[1:]
    return {"kind": "plugin", "sel": True, "key": st.plugin.id, "state": st,
            "text": text}


def _skill_row(skill, width, st):
    off = skill.off_by
    if st is not None:
        src = st.src
    elif off is UNKNOWN:
        src = UNKNOWN
    else:
        src = off or skill.source
    return {"kind": "skill", "sel": True, "skill": skill, "state": st,
            "parent": st.plugin.id if st is not None else "group:" + skill.source,
            "text": skill_row_text(skill, width, src)}


# Session view columns after the name: (column, width).
_SESSION_COLS = (("act", 3), ("exp", 3), ("src", 4), ("status", 8))


def _session_line(width, d, name, cols):
    """' d   name  act exp src  status' (cols: column -> text; a "k/n"
    count spans act and exp)."""
    nw = max(6, width - 1 - 4 - sum(w + 1 for _, w in _SESSION_COLS))
    parts = [fit(d, 3), fit(name, nw)]
    if "count" in cols:
        parts.append(fit(cols["count"], 7, "right"))
    else:
        parts += [fit(cols.get("act", ""), 3), fit(cols.get("exp", ""), 3)]
    parts += [fit(cols.get("src", ""), 4), fit(cols.get("status", ""), 8)]
    return fit(" " + " ".join(parts), width)


def session_header(width):
    return _session_line(width, "d", "skill", {c: c for c, _ in _SESSION_COLS})


def _aggregate(node):
    """'+2 -1 n/c9' (without spaces when longer than the 8-column status
    column): the diff kinds among a node's leaves ("" if none)."""
    counts = {}
    for x in resolve._leaves(node.children):
        if x.diff:
            counts[x.diff] = counts.get(x.diff, 0) + 1
    parts = ["%s%d" % (k, counts[k]) for k in resolve.DIFF_ORDER if k in counts]
    text = " ".join(parts)
    return text if len(text) <= 8 else "".join(parts)


def default_open(node):
    """Groups and directories start open; plugins and Bundled start closed
    (their counts are on the row, and every row that needs attention is
    already in NEEDS ATTENTION)."""
    return node.kind != "plugin" and node.key != "group:bundled"


def _node_matches(node, terms):
    if node.kind == "skill":
        return resolve.matches(terms, node.title, node.description)
    return any(_node_matches(c, terms) for c in node.children)


def _container_title(node, avail, home):
    if node.kind == "plugin":
        mark = fmt_mark(node.mark) if node.mark is not None else "   "
        ver = "" if node.version is None else " " + fmt_version(node.version)
        if dwidth("%s %s%s" % (mark, clean(node.title), ver)) > avail:
            ver = ""   # let fit cut the name, not leave a version stub
        return "%s %s%s" % (mark, node.title, ver)
    if node.kind == "dir":
        return short_path(node.title, home, avail)
    if node.short and dwidth(node.title) > avail:
        return node.short
    return node.title


def session_rows(detail, width, open_state=None, query="", home=None):
    """Rows for Session detail: the tree of resolve.session_tree (NEEDS
    ATTENTION, bundled, plugins, your skills & commands), two columns of
    indent per level. open_state: node key -> open (else default_open).
    A query keeps the skills that match (name or description) and opens
    every node above them."""
    rows = []
    if detail.loaded is UNKNOWN:
        why = ("no transcript found" if not detail.session.transcript
               else "transcript has no skill listing or cannot be read")
        rows.append({"kind": "note", "sel": False,
                     "text": fit("  loaded skills: unknown (%s)" % why, width)})
    if detail.expected is UNKNOWN:
        rows.append({"kind": "note", "sel": False,
                     "text": fit("  expected skills: unknown", width)})
    tree = detail.tree or resolve.session_tree(detail)
    terms = resolve.query_terms(query) if query else None
    open_state = open_state or {}
    nw = max(6, width - 1 - 4 - sum(w + 1 for _, w in _SESSION_COLS))

    def visit(node, depth, parent):
        if terms and not _node_matches(node, terms):
            return
        pad = "  " * depth
        if node.kind == "skill":
            label = node.short if parent and parent.kind == "plugin" and node.short \
                else node.title
            rows.append({"kind": "sskill", "sel": True, "name": node.title, "node": node,
                         "reason": node.reason, "parent": parent.key if parent else None,
                         "text": _session_line(width, node.diff, pad + label, {
                             "act": node.act, "exp": node.exp,
                             "src": fmt_src(node.src) if node.src is not None else "",
                             "status": node.status})})
            return
        is_open = True if terms else open_state.get(node.key, default_open(node))
        title = _container_title(node, nw - len(pad) - 2, home)
        count = "" if node.key == "group:attention" else "%d/%d" % (node.loaded,
                                                                     node.expected)
        rows.append({"kind": "snode", "sel": True, "key": node.key, "node": node,
                     "open": is_open, "parent": parent.key if parent else None,
                     "text": _session_line(width, "", "%s%s %s" % (
                         pad, OPEN_MARK if is_open else CLOSED_MARK, title), {
                             "count": count,
                             "src": fmt_src(node.src) if node.src is not None else "",
                             "status": _aggregate(node)})})
        if is_open:
            for c in node.children:
                visit(c, depth + 1, node)

    for node in tree:
        visit(node, 0, None)
    if not any(r["kind"] in ("sskill", "snode") for r in rows) and not terms:
        rows.append({"kind": "empty", "sel": False, "text": fit("  no skills", width)})
    return rows


def session_summary(detail, width=None):
    """'loaded 70 (53 expected + 17 bundled), pending none, 10 not
    compared, mcp ok': the loaded count is split by where the names come
    from, so it adds up; names the diff could not judge (loaded, or expected
    but not loaded) are counted after pending, apart from it. In a narrow
    pane the split and the not-compared part are abbreviated (exp / bndl /
    n/c), then the MCP part (also in the description bar) is dropped, and
    last the split itself ("loaded N" stays), so pending and n/c fit."""
    full = _session_summary(detail, False)
    if width is None or dwidth(full) <= width:
        return full
    short = _session_summary(detail, True)
    if dwidth(short) <= width:
        return short
    narrow = _session_summary(detail, True, mcp=False)
    if dwidth(narrow) <= width:
        return narrow
    # Narrowest: "loaded N" without its split, so pending and n/c still fit.
    return _session_summary(detail, True, mcp=False, split=False)


def _session_summary(detail, short, mcp=True, split=True):
    exp = detail.expected
    loaded = detail.loaded
    if loaded is UNKNOWN:
        head = "loaded unknown" + (", expected %d" % len(exp.skills)
                                   if exp is not UNKNOWN else ", expected unknown")
    elif exp is UNKNOWN:
        head = "loaded %d (expected unknown)" % len(loaded)
    else:
        names = set(loaded)
        expected = {s.name for s in exp.skills}
        bundled = set(detail.bundled or {})
        n_set = len(names & expected)
        n_bndl = len((names - expected) & bundled)
        n_other = len(names) - n_set - n_bndl
        split_parts = ["%d %s" % (n_set, "exp" if short else "expected")]
        if n_bndl:
            split_parts.append("%d %s" % (n_bndl, "bndl" if short else "bundled"))
        if n_other:
            split_parts.append("%d other" % n_other)
        head = "loaded %d (%s)" % (len(names), " + ".join(split_parts)) if split \
            else "loaded %d" % len(names)
    parts = [head, fmt_pending(detail.session.pending)]
    n = len(detail.not_compared or [])
    if n:
        parts.append(fmt_not_compared(n, short))
    if not mcp:
        return ", ".join(parts)
    parts.append(fmt_mcp(detail.mcp))
    return ", ".join(parts)


_DEFERRED_KIND = re.compile(r"^not loaded; (account-synced|built-in) plugin skills")


def not_compared_text(detail, version=None):
    """Short clause for the session description bar about names the diff
    could not judge, or "": e.g. '10 account-synced plugin skills not loaded
    (session kind or version 2.1.317 may not load them); select a row for
    details.'"""
    items = (detail.not_compared or []) if detail is not None else []
    if not items:
        return ""
    kinds, loaded, bundled = {}, 0, 0
    for x in items:
        m = _DEFERRED_KIND.match(x.reason or "")
        if m:
            kinds[m.group(1)] = kinds.get(m.group(1), 0) + 1
        elif resolve.BUNDLED_OFF_UNKNOWN in (x.reason or ""):
            bundled += 1
        else:
            loaded += 1
    ver = version if isinstance(version, str) else "unknown"
    parts = []
    for kind in ("account-synced", "built-in"):
        if kinds.get(kind):
            n = kinds[kind]
            parts.append("%d %s plugin skill%s not loaded (session kind or version %s "
                         "may not load them)" % (n, kind, "" if n == 1 else "s", ver))
    if bundled:
        parts.append("%d bundled skill%s not compared (disableBundledSkills unknown)"
                     % (bundled, "" if bundled == 1 else "s"))
    if loaded:
        parts.append("%d loaded skill%s not compared (no checkable source)"
                     % (loaded, "" if loaded == 1 else "s"))
    return "; ".join(parts) + "; select a row for details."


def mcp_text(detail):
    mcp = detail.mcp if detail is not None else UNKNOWN
    if mcp is UNKNOWN:
        return "MCP status unknown (no deferred_tools_delta in transcript)."
    if mcp.pending is UNKNOWN and mcp.failed is UNKNOWN:
        return "MCP status unknown (no deferred_tools_delta record names MCP servers)."

    def names(v):
        return "unknown" if v is UNKNOWN else (", ".join(v) or "none")
    if mcp.pending == [] and mcp.failed == []:
        return "MCP: none pending or failed."
    return "MCP pending: %s; failed: %s." % (names(mcp.pending), names(mcp.failed))


# ---------------------------------------------------------------- left pane

LEFT_NARROW = 24   # left pane width below 100 columns


def left_items(projects, sessions, home, badges=None, not_compared=None, loading=False):
    """Left pane items: dicts with kind header / project / session / info.
    badges: project path -> "+1P -1x" ("" or absent: matches user settings).
    not_compared: session id -> number of loaded names the diff could not
    judge; a non-zero count gets an info line, as pending does. sessions
    None: the list is loading; loading: the diffs are (pending "…")."""
    items = [{"kind": "header", "sel": False, "text": " PROJECTS"}]
    for p in projects:
        items.append({"kind": "project", "sel": True, "project": p})
        badge = (badges or {}).get(p.path)
        if badge:
            items.append({"kind": "info", "sel": False, "text": "    " + badge})
    items.append({"kind": "blank", "sel": False, "text": ""})
    items.append({"kind": "header", "sel": False, "text": " SESSIONS"})
    if sessions is None:
        items.append({"kind": "info", "sel": False, "text": "  loading…"})
    elif sessions is UNKNOWN:
        items.append({"kind": "info", "sel": False, "text": "  unknown"})
    elif not sessions:
        items.append({"kind": "info", "sel": False, "text": "  none"})
    else:
        for s in sessions:
            items.append({"kind": "session", "sel": True, "session": s})
            p = s.pending
            info = []
            if loading:
                info.append("pending …")
            elif p is UNKNOWN or (isinstance(p, dict) and any(p.values())):
                info.append(fmt_pending(p))
            n = (not_compared or {}).get(s.session_id) or 0
            if n:
                info.append(fmt_not_compared(n))
                if dwidth("    " + ", ".join(info)) > LEFT_NARROW:
                    info[-1] = fmt_not_compared(n, short=True)
            if info:
                items.append({"kind": "info", "sel": False,
                              "text": "    " + ", ".join(info)})
            cur = resolve.version_behind(s.version)
            if cur:
                # Older than the newest installed Claude Code (help: Session list).
                items.append({"kind": "info", "sel": False,
                              "text": "    v%s < %s" % (s.version, cur)})
    return items


def session_name(s):
    """The name the left pane shows for a session instead of its short id,
    or None (no name, the name is the id, or a background session)."""
    if s.kind == "background" or not isinstance(s.name, str) or not s.name \
            or s.name == s.short_id:
        return None
    return s.name


def left_text(item, width, home, selected):
    mark = ">" if selected else " "
    if item["kind"] == "project":
        p = item["project"]
        text = " %s %s" % (mark, short_path(p.path, home, width - 3))
        if not p.exists:
            text += " (gone)"
        return fit(text, width)
    if item["kind"] == "session":
        s = item["session"]
        st = fmt_state(s.state)
        name = session_name(s) or s.short_id
        rest = width - 3 - 1 - 4
        nw = max(4, min(12, dwidth(clean(name)), rest - 5))
        where = short_path(s.cwd, home, rest - nw - 1)
        return fit(" %s %s %s %s" % (mark, fit(name, nw), fit(where, rest - nw - 1), fit(st, 4)),
                   width)
    return fit(item.get("text", ""), width)


# ---------------------------------------------------------------- data loading

def timing(event):
    """With CCK_TIMING set, append "<seconds since start> <event>" to
    ~/.cache/cck/timing.log (stderr belongs to curses)."""
    if not os.environ.get("CCK_TIMING"):
        return
    try:
        os.makedirs(sources.cache_dir(), exist_ok=True)
        with open(os.path.join(sources.cache_dir(), "timing.log"), "a") as f:
            f.write("%.3f %s\n" % (time.monotonic() - _T0, event))
    except OSError:
        pass


class Loader:
    """Fetches data through resolve/sources and caches it per key.

    With background=True (the curses UI) every slow value is computed once
    in a daemon thread: the getters return None until it is ready, busy()
    names what is still loading, and version changes whenever a job ends,
    so the UI can draw at once and repaint as data arrives. Without it (the
    default, used by tests) the getters compute inline and never return
    None."""

    def __init__(self, background=False):
        self.background = background
        self._lock = threading.Lock()
        self.version = 0
        self.reset()

    def reset(self):
        sources.reset_memo()
        with self._lock:
            self._jobs = {}   # key -> job dict; threads of older jobs are ignored
            self.version += 1
        self._projects = None
        if self.background:
            # "claude plugin list" (about 0.6 s; most data waits for it),
            # then "plugin details" (seconds when not cached), and the
            # bundled-skill check (seconds per executable when not cached)
            # start before anything asks for them.
            resolve.prefetch_list(details=True)
            resolve.prefetch_bundled()

    def _get(self, key, fn):
        """fn()'s value once ready, else None (background only). An
        exception in fn is raised here, where the UI shows it."""
        with self._lock:
            job = self._jobs.get(key)
            new = job is None
            if new:
                job = self._jobs[key] = {"done": False, "value": None, "error": None}
        if new:
            if self.background:
                threading.Thread(target=self._run, args=(key, job, fn), daemon=True,
                                 name="cck-%s" % key[0]).start()
            else:
                self._run(key, job, fn)
        if job["error"] is not None:
            raise job["error"]
        return job["value"] if job["done"] else None

    def _run(self, key, job, fn):
        try:
            value, error = fn(), None
        except Exception as e:   # shown by the UI, never lost in a thread
            value, error = None, e
        with self._lock:
            job["value"], job["error"], job["done"] = value, error, True
            self.version += 1
        timing("ready " + " ".join(str(k) for k in key))

    def busy(self):
        """Labels of the kinds of data still loading ([] when idle)."""
        with self._lock:
            kinds = {k[0] for k, j in self._jobs.items() if not j["done"]}
        return [k for k in LOADING if k in kinds]

    def projects(self):
        if self._projects is None:
            self._projects = [p for p in sources.projects() if p.exists] or []
        return self._projects

    def sessions(self):
        """The session list (claude agents --json; fast), or None."""
        return self._get(("sessions",), resolve.session_list)

    def session_details(self):
        """Diffs of the listed sessions (their pending counts get filled),
        UNKNOWN if the list failed, or None while either loads."""
        sessions = self.sessions()
        if sessions is None or sessions is UNKNOWN:
            return sessions
        return self._get(("diffs",), lambda: resolve.session_details(sessions))

    def overview(self, d):
        """The overview of d without waiting for tokens: each plugin's
        tokens come from cached_tokens, PENDING until its "plugin details"
        ran (a background job started with the overview)."""
        ov = self._get(("plugins", d), lambda: resolve.overview(d, with_tokens=False))
        if ov is None:
            return None
        def tokens():
            resolve.prefetch_tokens(ov.states)
            return True
        done = self._get(("tokens", d), tokens)
        for st in ov.states:
            known, tokens = resolve.cached_tokens(st)
            st.tokens = tokens if known or done else PENDING
        return ov

    def groups(self, states=None, d=None):
        """User, account and bundled skill groups, with the skillOverrides
        values of directory d, cached per directory."""
        return self._get(("skills", d), lambda: resolve.extra_skill_groups(states, d))

    def badge(self, d):
        return resolve.project_badge(d)

    def explain(self, name, d):
        return resolve.explain(name, d)

    def home(self):
        return sources.home()


# ---------------------------------------------------------------- app state

RELOADING = "reloading…"


def _tail_fit(head, text, width):
    """head + the end of text, at most width columns."""
    tail, w = "", width - dwidth(head)
    for ch in reversed(clean(text)):
        if dwidth(ch + tail) > w:
            break
        tail = ch + tail
    return head + tail


class App:
    def __init__(self, start_dir=None, loader=None):
        self.loader = loader or Loader()
        self.home = self.loader.home()
        self.start_dir = os.path.abspath(start_dir) if start_dir else None
        self.focus = "left"
        self.left_sel = 0
        self.right_sel = 0
        self.right_top = 0
        self.expanded = set()      # project view: open plugin and group keys
        self.open = {}             # session view: session id -> {node key: open}
                                   # (else default_open), so each session keeps its own
        self.query = ""
        self.searching = False
        self._overlay = None       # (title, [lines]) or None
        self.overlay_top = 0       # first shown line of the overlay
        self._overlay_max = 0      # largest overlay_top at the last render
        self.status = ""
        self.done = False
        self.too_small = False
        self._right_sel_ok = True
        self._page = {"left": 10, "right": 10, "overlay": 10}   # rows at the last render
        self._restore = None       # (left item id, right row id) to reselect after r
        self.load()

    @property
    def overlay(self):
        return self._overlay

    @overlay.setter
    def overlay(self, value):
        self._overlay = value
        self.overlay_top = 0
        self._overlay_max = 10 ** 6   # clamped at the next render

    # -------------------------------------------------- data
    def load(self):
        projects = list(self.loader.projects())
        if self.start_dir and not any(os.path.realpath(p.path) == os.path.realpath(
                self.start_dir) for p in projects):
            from .model import Project
            projects.insert(0, Project(path=self.start_dir, encoded="", exists=True))
        self.projects = projects
        self.badges = {}
        badge = getattr(self.loader, "badge", None)
        if badge is not None:
            for p in self.projects:
                if p.exists:
                    self.badges[p.path] = badge(p.path)
        self.details = self._synced = None
        self._sync(force=True)
        sel = [i for i, it in enumerate(self.items) if it["sel"]]
        self.left_sel = sel[0] if sel else 0
        if self.start_dir:
            for i, it in enumerate(self.items):
                if it["kind"] == "project" and os.path.realpath(it["project"].path) == \
                        os.path.realpath(self.start_dir):
                    self.left_sel = i
                    break

    def _sync(self, force=False):
        """Build the left pane (force), and again when the session list and
        then the session diffs have loaded. The projects come first, so a
        selected project keeps its index."""
        if self.details is not None and not force:
            return
        sessions = details = UNKNOWN
        try:
            sessions = self.loader.sessions()   # None while loading
            details = None if sessions is None else self.loader.session_details()
        except Exception as e:   # a failed job: unknown, and say why (keys still work)
            self.status = "error loading sessions: %s" % e
        state = (sessions is None, details is None)
        if state == self._synced and not force:
            return
        self._synced = state
        self.sessions, self.details = sessions, details
        nc = {} if details is None or details is UNKNOWN else {
            d.session.session_id: len(d.not_compared or []) for d in details}
        self.items = left_items(self.projects, sessions, self.home, self.badges, nc,
                                loading=details is None)
        if not self.items[min(self.left_sel, len(self.items) - 1)]["sel"]:
            self.left_sel = next((i for i, it in enumerate(self.items) if it["sel"]), 0)
        self._apply_restore()

    @staticmethod
    def _item_id(it):
        if it is None:
            return None
        if it["kind"] == "project":
            return ("project", os.path.realpath(it["project"].path))
        return ("session", it["session"].session_id)

    @staticmethod
    def _row_id(row):
        if row is None:
            return None
        name = row.get("key") or row.get("name") or (
            row["skill"].name if row.get("skill") is not None else None)
        return (row["kind"], name, row.get("parent")) if name else None

    def _apply_restore(self):
        """After r: select the left item and right row that were selected
        before, once they are there again (the session list and the right
        pane load in the background); give up when loading ends without
        them, keeping the fallback selection."""
        if self._restore is None:
            return
        left_id, right_id = self._restore
        idle = not self.loader.busy()
        if left_id is not None and self._item_id(self.current()) != left_id:
            i = next((i for i, it in enumerate(self.items)
                      if it["sel"] and self._item_id(it) == left_id), None)
            if i is None:
                if idle:
                    self._restore = None
                return
            self.left_sel = i
            self.right_sel = self.right_top = 0
        if right_id is None or self.focus != "right":
            self._restore = None
            return
        rows = self.right_rows(80)
        i = next((i for i, r in enumerate(rows) if r["sel"] and self._row_id(r) == right_id),
                 None)
        if i is not None:
            self.right_sel = i
            self._restore = None
        elif idle:
            self._restore = None

    def current(self):
        if not self.items or not self.items[self.left_sel]["sel"]:
            return None
        return self.items[self.left_sel]

    def current_dir(self):
        it = self.current()
        if it is None:
            return self.home
        if it["kind"] == "project":
            return it["project"].path
        return it["session"].cwd or self.home

    def session_open(self):
        """Fold state of the selected session's tree: {node key: open}."""
        it = self.current()
        sid = it["session"].session_id if it is not None and it["kind"] == "session" \
            else None
        return self.open.setdefault(sid, {})

    def current_detail(self):
        it = self.current()
        if it is None or it["kind"] != "session" or self.details is UNKNOWN \
                or self.details is None:
            return None
        for d in self.details:
            if d.session is it["session"]:
                return d
        return None

    def right_rows(self, width):
        it = self.current()
        if it is None:
            return []
        if it["kind"] == "session":
            d = self.current_detail()
            if d is None:
                return [] if self.details is not None else [{
                    "kind": "empty", "sel": False, "text": fit("  loading skills…", width)}]
            rows = session_rows(d, width, self.session_open(), self.query, self.home)
            if self.query and not any(r["kind"] == "sskill" for r in rows):
                rows.append({"kind": "empty", "sel": False, "text": fit(
                    "  no skill in this session matches %r" % self.query, width)})
            return rows
        d = it["project"].path
        ov = self.loader.overview(d)
        if ov is None:
            return [{"kind": "empty", "sel": False, "text": fit("  loading plugins…", width)}]
        groups = self.loader.groups(ov.states, d)
        rows = overview_rows(ov, self.expanded, width, self.query, groups)
        if groups is None:
            rows.append({"kind": "empty", "sel": False, "text": fit(
                "  loading skills…", width)})
        return rows

    # -------------------------------------------------- keys
    def handle_key(self, key):
        """key: 'up','down','tab','enter','esc','backspace','resize' or one char."""
        self._sync()
        if key != "resize":
            self._restore = None   # the user moves on; do not pull them back
        if self.too_small:
            # The too-small screen offers only "q quit"; other keys would
            # change state the user cannot see.
            if key == "q":
                self.done = True
            return
        if self.overlay is not None:
            page = max(1, self._page["overlay"])
            step = {"down": 1, "j": 1, "up": -1, "k": -1, "pgdn": page, " ": page,
                    "pgup": -page, "b": -page}.get(key)
            if step is not None:
                self.overlay_top = max(0, min(self.overlay_top + step, self._overlay_max))
            elif key in ("home", "g"):
                self.overlay_top = 0
            elif key in ("end", "G"):
                self.overlay_top = self._overlay_max
            elif key != "resize":
                self.overlay = None
            return
        if key == "resize":
            return
        if self.searching:
            return self._search_key(key)
        if key == "q":
            self.done = True
        elif key in ("up", "k"):
            self._move(-1)
        elif key in ("down", "j"):
            self._move(1)
        elif key in ("pgdn", "pgup"):
            page = max(1, self._page[self.focus])
            self._jump(page if key == "pgdn" else -page)
        elif key in ("home", "g"):
            self._jump(None, last=False)
        elif key in ("end", "G"):
            self._jump(None, last=True)
        elif key == "tab":
            self.focus = "right" if self.focus == "left" else "left"
            self.right_sel = self._first_right(0)
        elif key in ("enter", " "):
            self._toggle()
        elif key in ("left", "right"):
            self._fold(key == "right")
        elif key == "z":
            self._fold_all()
        elif key == "/":
            self.searching = True
            self.focus = "right"
            self.right_sel = self.right_top = 0
        elif key == "esc":
            self.query = ""
            self.right_top = 0
            self.right_sel = self._first_right(0)
        elif key == "e":
            self._explain()
        elif key == "t":
            self._tmux()
        elif key == "r":
            # Reload is mostly used to re-check a session: keep it (and the
            # selected row) selected once the reloaded data has it.
            want = (self._item_id(self.current()), self._row_id(self.selected_row()))
            self.loader.reset()
            self.load()
            self.right_top = 0
            self.right_sel = self._first_right(0) if self.focus == "right" else 0
            self._restore = want
            self._apply_restore()
            self.status = RELOADING if self.loader.busy() else "reloaded"
        elif key == "h":
            self.overlay = ("help", HELP_TEXT)

    def _search_key(self, key):
        if key == "esc":
            self.searching = False
            self.query = ""
        elif key == "enter":
            self.searching = False
        elif key == "backspace":
            self.query = self.query[:-1]
        elif key in ("up", "down", "tab", "pgup", "pgdn", "home", "end"):
            self.searching = False
            return self.handle_key(key)
        elif len(key) == 1 and key.isprintable():
            self.query += key
        self.right_top = 0
        self.right_sel = self._first_right(0)

    def _move(self, step):
        if self.focus == "left":
            i = self.left_sel + step
            while 0 <= i < len(self.items) and not self.items[i]["sel"]:
                i += step
            if 0 <= i < len(self.items):
                self.left_sel = i
                self.right_sel = self.right_top = 0
        else:
            rows = self.right_rows(80)
            i = self.right_sel + step
            while 0 <= i < len(rows) and not rows[i]["sel"]:
                i += step
            if 0 <= i < len(rows):
                self.right_sel = i

    def _jump(self, rows, last=False):
        """Move the selection about `rows` rows (one screen for pgup/pgdn)
        to the nearest selectable row; rows None: to the first (or last)
        selectable row."""
        if self.focus == "left":
            items, cur = self.items, self.left_sel
        else:
            items, cur = self.right_rows(80), self.right_sel
        sel = [i for i, x in enumerate(items) if x["sel"]]
        if not sel:
            return
        if rows is None:
            i = sel[-1] if last else sel[0]
        else:
            target = max(0, min(len(items) - 1, cur + rows))
            # Nearest selectable row, preferring the side moved toward.
            i = min(sel, key=lambda j: (abs(j - target), (j < target) == (rows > 0)))
        if self.focus == "left":
            if i != self.left_sel:
                self.left_sel = i
                self.right_sel = self.right_top = 0
        else:
            self.right_sel = i

    def _first_right(self, start):
        rows = self.right_rows(80)
        for i in range(start, len(rows)):
            if rows[i]["sel"]:
                return i
        return 0

    def selected_row(self, width=80):
        if self.focus != "right":
            return None
        rows = self.right_rows(width)
        if 0 <= self.right_sel < len(rows):
            return rows[self.right_sel]
        return None

    def _toggle(self):
        if self.focus == "left":
            self.focus = "right"
            self.right_sel = self._first_right(0)
            return
        row = self.selected_row()
        if row and row["kind"] in ("plugin", "group"):
            self.expanded.symmetric_difference_update({row["key"]})
        elif row and row["kind"] == "snode":
            self.session_open()[row["key"]] = not row["open"]

    def _is_open(self, row):
        return row["open"] if row["kind"] == "snode" else row["key"] in self.expanded

    def _set_open(self, row, value):
        if row["kind"] == "snode":
            self.session_open()[row["key"]] = value
        elif value:
            self.expanded.add(row["key"])
        else:
            self.expanded.discard(row["key"])

    def _fold(self, expand):
        """right opens the selected node; left closes it, or on a closed
        node or a skill moves to the node above it."""
        row = self.selected_row()
        if self.focus != "right" or row is None:
            return
        if row["kind"] in ("plugin", "group", "snode"):
            if expand != self._is_open(row):
                self._set_open(row, expand)
                return
        if not expand and row.get("parent"):
            rows = self.right_rows(80)
            for i in range(self.right_sel - 1, -1, -1):
                if rows[i].get("key") == row["parent"]:
                    self.right_sel = i
                    break

    def _fold_all(self):
        """z: open every node if any is closed, else close them all; the
        selected node stays selected."""
        rows = self.right_rows(80)
        nodes = []
        if self.current() is not None and self.current()["kind"] == "session":
            d = self.current_detail()

            def walk(ns):
                for n in ns:
                    if n.kind != "skill":
                        nodes.append({"kind": "snode", "key": n.key,
                                      "open": self.session_open().get(
                                          n.key, default_open(n))})
                        walk(n.children)
            walk((d.tree or resolve.session_tree(d)) if d is not None else [])
        else:
            nodes = [r for r in rows if r["kind"] in ("plugin", "group")]
        expand = not all(self._is_open(r) for r in nodes)
        sel = rows[self.right_sel] if 0 <= self.right_sel < len(rows) else None
        for r in nodes:
            self._set_open(r, expand)
        # Keep the selected node, or the nearest node above it that is shown.
        parents = {r.get("key"): r.get("parent") for r in rows if r.get("key")}
        want = (sel.get("key") or sel.get("parent")) if sel else None
        rows = self.right_rows(80)
        keys = {r.get("key"): i for i, r in enumerate(rows) if r.get("key")}
        while want and want not in keys:
            want = parents.get(want)
        self.right_sel = keys[want] if want else self._first_right(0)

    def _explain(self):
        row = self.selected_row()
        it = self.current()
        d = self.current_dir()
        name = None
        if row is not None:
            if row["kind"] == "plugin":
                name = row["state"].plugin.id
            elif row["kind"] == "skill":
                name = row["skill"].name
            elif row["kind"] == "sskill":
                name = row["name"]
            elif row["kind"] == "snode" and row["node"].kind == "plugin" \
                    and row["node"].src is not UNKNOWN:
                name = row["key"][len("plugin:"):]
            elif row["kind"] == "snode":
                self.overlay = ("explain " + row["node"].title, node_lines(
                    row["node"], self.home) + ["", CLOSE_TEXT])
                return
            elif row["kind"] == "group":
                self.overlay = group_overlay(row)
                return
        if name is None:
            self.status = "select a plugin or skill in the right pane to explain"
            return
        ex = self.loader.explain(name, d)
        lines = [ex.summary, ""]
        status = ""
        if row["kind"] == "sskill" and row.get("reason"):
            status = "Session: " + row["reason"]
        elif row["kind"] == "skill":
            status = skill_status_text(row["skill"], ex.summary)
        elif row["kind"] == "plugin":
            st = row["state"]
            status = resolve._plugin_summary(st, self._is_home(d))
            status = "" if status == ex.summary else status
        if status:
            lines = [status, ""] + lines
        lines = ["What it does: %s" % row_description(row), ""] + lines
        lines += layer_lines(ex.layers, lambda p: short_path(p, self.home))
        if it is not None:
            lines += ["", "directory: " + short_path(d, self.home)]
        lines += ["", CLOSE_TEXT]
        self.overlay = ("explain " + name, lines)

    def _tmux(self):
        it = self.current()
        if it is None or it["kind"] != "session":
            self.status = "select a session in the left pane first"
            return
        s = it["session"]

        def v(x):
            return unk(x, short=False) or str(x)
        lines = ["session   %s" % s.session_id, "name      %s" % v(s.name),
                 "kind      %s" % v(s.kind), "state     %s" % v(s.state),
                 "waiting   %s" % v(s.waiting_for), "tmux      %s" % v(s.tmux),
                 "pid       %s" % v(s.pid), "procStart %s" % v(s.proc_start),
                 "version   %s" % v(s.version), "cwd       %s" % short_path(s.cwd, self.home),
                 "", "cck v1 only shows this; it does not jump to the pane.",
                 "", CLOSE_TEXT]
        self.overlay = ("tmux info", lines)

    # -------------------------------------------------- render
    def detail_text(self, width):
        if self.status:
            return self.status
        it = self.current()
        if it is None:
            return ""
        row = self.selected_row(width)
        if row is not None:
            # What the row does, never its status: that is in the columns,
            # and "e" explains it in full.
            if row["kind"] == "plugin":
                return plugin_text(row["state"].plugin)
            if row["kind"] == "skill":
                s = row["skill"]
                return "%s: %s" % (s.short if ":" in s.name else s.name,
                                   row_description(row))
            if row["kind"] == "sskill":
                node = row["node"]
                return "%s: %s" % (node.short if ":" in node.title and node.short
                                   else node.title, node.description)
            if row["kind"] == "snode":
                node = row["node"]
                if node.kind == "plugin":
                    return "%s: %s" % (node.title, node.description)
                if node.kind == "dir":
                    return GROUP_TEXT.get(node.src, GROUP_TEXT[LAYER_SKILLS])
                return SESSION_GROUP_TEXT.get(node.key, "")
            if row["kind"] == "group":
                return GROUP_TEXT.get(row["key"][len("group:"):], GROUP_TEXT[LAYER_SKILLS])
        if it["kind"] == "session":
            s = it["session"]
            detail = self.current_detail()
            nc = not_compared_text(detail, s.version)
            mcp = mcp_text(detail) if self.details is not None else "MCP: loading…"
            cur = resolve.version_behind(s.version)
            ver = unk(s.version, False) or resolve.version_text(s.version)
            if cur:
                ver += "; " + resolve.VERSION_NOTE % cur
            name = session_name(s)
            return "%s (%s, %s). %s%s Version %s, tmux %s." % (
                "%s / %s" % (name, s.short_id) if name else s.short_id,
                unk(s.kind, False) or s.kind, unk(s.state, False) or s.state,
                nc + " " if nc else "", mcp, ver,
                unk(s.tmux, False) or s.tmux)
        badge = next((x["text"].strip() for x in self.items[self.left_sel + 1:
                                                             self.left_sel + 2]
                      if x["kind"] == "info"), "")
        if self._is_home(it["project"].path):
            text = ("Home: the project settings file is the user settings file, so only "
                    "[G] (on here), [ ], [=], [-] and [!] apply here.")
            if badge:
                text += (" %s: plugins that local settings (~/.claude/settings.local.json) "
                         "turn on / off compared with user settings." % badge)
            return text
        if badge:
            return ("%s: plugins turned on [P] / off [x] here by project or local "
                    "settings. enter/tab to browse, e explain, / search." % badge)
        return "enter/tab to browse plugins, e to explain, / to search."

    def _is_home(self, d):
        return os.path.realpath(d) == os.path.realpath(self.home)

    def right_title(self, width):
        it = self.current()
        if it is None:
            return ""
        if self.searching or self.query:
            search = "/ search: %s%s" % (self.query, "_" if self.searching else "")
        else:
            search = "/ search"
        if it["kind"] == "session":
            s = it["session"]
            ver = unk(s.version)
            ver = "ver " + ver if ver is not None else "v" + resolve.version_text(s.version)
            name = session_name(s)
            label = "%s (%s)" % (name, s.short_id) if name else s.short_id
            head = "session %s %s tmux %s" % (label, ver, unk(s.tmux) or s.tmux)
            title = "%s  %s" % (head, short_path(
                s.cwd, self.home, max(4, width - dwidth(search) - dwidth(head) - 6)))
        else:
            title = short_path(it["project"].path, self.home,
                               max(4, width - dwidth(search) - 3))
            if self._is_home(it["project"].path):
                title += "  (home: project = user)"
        # While typing, the query may take most of the title, and a long one
        # loses its start rather than its end and the cursor.
        sw = min(dwidth(search), max(0, width - 12 if self.searching else width // 2))
        if self.query and dwidth(search) > sw:
            search = _tail_fit("/ search: …", self.query + ("_" if self.searching else ""),
                               sw)
        return fit(" " + fit(title, width - sw - 2).rstrip(), width - sw) + fit(search, sw)

    def right_summary(self, width):
        it = self.current()
        if it is None:
            return ""
        if it["kind"] == "session":
            d = self.current_detail()
            if d is None:
                return " loading…" if self.details is None else " unknown"
            return " " + session_summary(d, width - 1)
        ov = self.loader.overview(it["project"].path)
        if ov is None:
            return " loading…"
        return " " + ov.summary.replace(" (home: project settings = user settings)", "")

    def _layout(self, height, width):
        """(left width, right width, body rows) for a normal-size screen."""
        lw = min(24 if width < 100 else 32, max(16, (width - 3) // 3))
        return lw, width - lw - 3, height - 7

    def render(self, height, width):
        """Return exactly height strings, each at most width columns."""
        self._sync()
        self._apply_restore()
        self.too_small = width < MIN_W or height < MIN_H
        if self.too_small:
            msg = ["cck: terminal too small", "need %dx%d, have %dx%d" % (
                MIN_W, MIN_H, width, height), "q quit"]
            lines = [fit(m, width) for m in msg][:height]
            return lines + [fit("", width)] * (height - len(lines))
        lw, rw, body = self._layout(height, width)
        it = self.current()
        session_view = it is not None and it["kind"] == "session"
        H, V = "─", "│"
        title = "┌ cck "
        busy = getattr(self.loader, "busy", list)()
        if self.status == RELOADING and not busy:
            self.status = "reloaded"
        if busy:
            spin = SPINNER[int(time.monotonic() * 10) % len(SPINNER)]
            title += "%s loading %s " % (spin, ", ".join(busy))
        out = [fit(title + H * (width - dwidth(title) - 1), width - 1) + "┐"]

        if self.overlay is not None:
            # Overlays (help, explain, tmux info) use the full width and scroll.
            ow = width - 2
            otitle, lines = self.overlay
            text = []
            for ln in lines:
                text += [" " + x for x in wrap(ln, ow - 2)]
            avail = body - 1
            self._page["overlay"] = avail
            self._overlay_max = max(0, len(text) - avail)
            self.overlay_top = max(0, min(self.overlay_top, self._overlay_max))
            shown = text[self.overlay_top:self.overlay_top + avail]
            more = ""
            if self._overlay_max:
                more = "j/k scroll  %d-%d of %d " % (
                    self.overlay_top + 1, self.overlay_top + len(shown), len(text))
            more = fit(more, min(dwidth(more), ow // 2))
            pane = [fit(fit(" " + otitle, ow - dwidth(more)) + more, ow)]
            pane += [fit(x, ow) for x in shown]
            pane += [fit("", ow)] * (body - len(pane))
            for i in range(body):
                out.append(V + pane[i] + V)
            out.append("├" + H * ow + "┤")
        else:
            # left pane
            left = [left_text(x, lw, self.home, i == self.left_sel)
                    for i, x in enumerate(self.items)]
            ltop = max(0, self.left_sel - body + 1)
            left = left[ltop:ltop + body]
            self._page["left"] = body
            left += [fit("", lw)] * (body - len(left))

            # right pane
            rows = self.right_rows(rw)
            head = session_header(rw) if session_view else plugin_header(rw)
            right = [self.right_title(rw), fit(self.right_summary(rw), rw), head]
            avail = body - 3
            self._page["right"] = avail
            if self.right_sel < self.right_top:
                self.right_top = self.right_sel
            if self.right_sel >= self.right_top + avail:
                self.right_top = self.right_sel - avail + 1
            self._right_sel_ok = (0 <= self.right_sel < len(rows)
                                  and rows[self.right_sel]["sel"])
            for i in range(self.right_top, min(len(rows), self.right_top + avail)):
                text = rows[i]["text"]
                if self.focus == "right" and i == self.right_sel and rows[i]["sel"]:
                    text = ">" + text[1:]
                right.append(text)
            right += [fit("", rw)] * (body - len(right))
            for i in range(body):
                out.append(V + left[i] + V + right[i] + V)
            out.append("├" + H * lw + "┴" + H * rw + "┤")

        out.append(V + fit(" " + self.detail_text(width - 3), width - 2) + V)
        out.append("├" + H * (width - 2) + "┤")
        if session_view:
            legend = _pick(width - 3, LEGEND_SESSION, LEGEND_SESSION_SHORT)
        elif it is not None and self._is_home(self.current_dir()):
            legend = _pick(width - 3, LEGEND_HOME, LEGEND_HOME_TINY)
        else:
            legend = _pick(width - 3, LEGEND_PLUGINS,
                           _pick(width - 3, LEGEND_PLUGINS_SHORT, LEGEND_PLUGINS_TINY))
        if self.searching:
            keys = _pick(width - 3, SEARCH_KEYS_LINE, SEARCH_KEYS_LINE_SHORT)
        else:
            keys = _pick(width - 3, KEYS_LINE, KEYS_LINE_SHORT)
        out.append(V + fit(" " + legend, width - 2) + V)
        out.append(V + fit(" " + keys, width - 2) + V)
        tail = "" if "unk=" in legend else " %s " % LEGEND_TAIL
        out.append("└" + tail + H * (width - 2 - dwidth(tail)) + "┘")
        return out

    def working(self, lines, width):
        """The last screen with "working..." in the detail line (borders kept)."""
        if self.too_small or len(lines) < 5:
            return lines
        return lines[:-5] + ["│" + fit(" working...", width - 2) + "│"] + lines[-4:]

    def highlight(self, height, width):
        """(row, col, length) of the selected line in the focused pane, or None."""
        if width < MIN_W or height < MIN_H or self.overlay is not None:
            return None
        lw, rw, body = self._layout(height, width)
        if self.focus == "left":
            ltop = max(0, self.left_sel - body + 1)
            return (1 + self.left_sel - ltop, 1, lw)
        if not self._right_sel_ok:
            return None
        r = self.right_sel - self.right_top
        if 0 <= r < body - 3:
            return (1 + 3 + r, lw + 2, rw)
        return None


# ---------------------------------------------------------------- curses

def _key_name(ch, curses):
    names = {curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_RESIZE: "resize",
             curses.KEY_LEFT: "left", curses.KEY_RIGHT: "right",
             curses.KEY_BACKSPACE: "backspace", curses.KEY_ENTER: "enter",
             curses.KEY_NPAGE: "pgdn", curses.KEY_PPAGE: "pgup",
             curses.KEY_HOME: "home", curses.KEY_END: "end"}
    if isinstance(ch, int):
        return names.get(ch, "")
    return {"\t": "tab", "\n": "enter", "\r": "enter", "\x1b": "esc",
            "\x7f": "backspace", "\x08": "backspace"}.get(ch, ch)


def ascii_terminal():
    """True when the locale's character set (what curses writes in, after
    setlocale) is not UTF-8. Not getpreferredencoding(): in the C locale
    Python's UTF-8 mode makes that say utf-8 while curses can only write
    ASCII, which would turn every box and marker character into a blank."""
    import locale
    return "utf" not in (locale.nl_langinfo(locale.CODESET) or "").lower()


def run(start_dir=None):
    import curses
    import locale
    locale.setlocale(locale.LC_ALL, "")
    ascii_only = ascii_terminal()

    def main(scr):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        try:
            curses.set_escdelay(25)
        except (AttributeError, curses.error):
            pass
        scr.keypad(True)
        app = App(start_dir, loader)
        painted = loaded = False
        while not app.done:
            h, w = scr.getmaxyx()
            seen = app.loader.version
            try:
                lines = app.render(h, w)
            except Exception as e:  # never leave the terminal broken
                lines = [fit("render error: %s" % e, w), fit("q quit", w)]
                lines += [""] * (h - len(lines))
            _paint(scr, lines, w, app.highlight(h, w), ascii_only, curses)
            if not painted:
                painted = True
                timing("first paint")
            # While anything loads, wake up every 100 ms to move the spinner
            # and show what arrived; a job that ended during this render
            # changed the version. Otherwise wait for a key.
            loading = app.loader.busy() or app.loader.version != seen
            scr.timeout(100 if loading else -1)
            if not loading and not loaded:
                loaded = True
                timing("all loaded")
            try:
                ch = scr.get_wch()
            except curses.error:
                continue   # timeout: repaint
            key = _key_name(ch, curses)
            if key == "resize":
                continue
            if app.overlay is None and key == "e":
                _paint(scr, app.working(lines, w), w, None, ascii_only, curses)
            app.status = ""
            try:
                app.handle_key(key)
            except Exception as e:   # like render: show it, q still quits
                app.done = key == "q"
                app.status = "error: %s" % e

    loader = Loader(background=True)
    code = 0
    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass
    except Exception:
        import traceback
        traceback.print_exc()
        code = 1
    # Do not wait for loading threads (q while loading; a prefetch still
    # running): interpreter exit would join the "plugin details" pool. The
    # claude processes they started are stopped (nothing would enforce their
    # timeouts any more), and cache files are written by rename, so none is
    # left half-written. This runs after an error too.
    sources.stop_running()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def _paint(scr, lines, width, hl, ascii_only, curses):
    scr.erase()
    for y, line in enumerate(lines):
        if ascii_only:
            line = line.translate(BOX_ASCII).encode("ascii", "replace").decode("ascii")
        try:
            scr.addstr(y, 0, line)
        except curses.error:
            pass   # writing the bottom-right cell or a too-small window
    if hl is not None:
        y, x, n = hl
        try:
            scr.chgat(y, x, n, curses.A_REVERSE)
        except curses.error:
            pass
    scr.refresh()
