"""Interactive curses UI for cck. What it may write is listed in model.py.

Everything except run() is pure: App holds the state and turns it into a
list of screen lines (render), so it can be tested without a terminal.
curses is imported only inside run().
"""

import dataclasses
import datetime
import json
import os
import re
import sys
import textwrap
import threading
import time
import unicodedata

from . import disk, mcpswitch, profiles, remote, resolve, sources
from . import inventory as invmod
from .model import (
    DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED, LATEST_DIFFERENT, LATEST_OUTDATED,
    LAYER_ACCOUNT, LAYER_BUILTIN, LAYER_BUNDLED, LAYER_USER, MARK_GLOBAL, MARK_OFF,
    MARK_OFF_HERE, MARK_PROJECT, LAYER_PROJECT_COMMANDS, LAYER_PROJECT_SKILLS, LAYER_SKILLS,
    LAYER_USER_COMMANDS, MARK_MISSING, NA, NONE_RECORDED, NOT_TRUSTED, SKILL_OVERRIDE_HIDDEN,
    SRC_ABBR,
    UNKNOWN, UNKNOWN_SHORT, PluginState, Skill, TokenRow, TreeNode, SYNCED_SKILL_PREFIX,
)

_T0 = time.monotonic()
OPEN_MARK, CLOSED_MARK = "▾", "▸"   # tree nodes ("v" / ">" in ASCII mode)
# The switch column after the fold mark: on and o turns it off, off and o
# turns it on; blank: o cannot switch it ("+" / "-" in ASCII mode).
SWITCH_ON, SWITCH_OFF = "◉", "○"
MIN_W, MIN_H = 60, 14
PENDING = "pending"   # a value still loading in the background (tok column: "…")
# Loader job kinds, in the order the header names them while they load.
LOADING = ("sessions", "diffs", "plugins", "skills", "tokens", "inventory", "disk")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"   # header while loading; "|/-\\" in ASCII mode
LEGEND_PLUGINS = ("[G]user [P]project [x]off here [ ]off [=]r/o [-]r/o off [!]missing"
                  " *=update unk=unknown ·=n/a")
# In ~ the project settings file is the user settings file: [G] means "on here".
LEGEND_HOME = "[G]on here [ ]off [=]r/o [-]r/o off [!]missing *=update unk=unknown ·=n/a"
LEGEND_SESSION = ("+=a restart adds it -=a restart drops it ?=source not found "
                  "n/c=not compared\nbndl=bundled unk=unknown ·=n/a")
# What the src column's codes mean (CLI text output; the TUI has it in help).
LEGEND_SRC = ("src: user/proj/locl = the settings layer that decides; acct = account "
              "sync, bltn = built-in, skls = ~/.claude/skills, pskl = <dir>/.claude/skills, "
              "ucmd = ~/.claude/commands, pcmd = <dir>/.claude/commands, bndl = bundled "
              "with Claude Code, uagt = ~/.claude/agents, pagt = <dir>/.claude/agents")
CLOSE_TEXT = "j/k scroll, space/b page, g/G top/end; any other key closes."
BUNDLED_SEARCH_NOTE = ("(bundled skills are searched only if a recent session "
                       "loaded them)")
SEARCH_KEYS_LINE = "type to filter  enter keep filter  esc clear  backspace delete"
SEARCH_KEYS_LINE_SHORT = "type to filter  enter keep  esc clear  backspace delete"
HELP_TEXT = [
    "cck mostly reads. Only o, O, x, m and p change things; see 'What",
    "cck changes' below. A running session keeps its skills until you",
    "restart it (! in the left pane): /reload-plugins applies plugins",
    "turned on or off and their agents, but not skills.",
    "",
    "Keys",
    "  up/down, k/j   move",
    "  pgup/pgdn      move one screen (also space/b in this help and",
    "                 the explain and tmux overlays)",
    "  home/end, g/G  first / last row",
    "  tab            switch pane; right in the list also goes to the",
    "                 right pane, and left at the top level comes back",
    "  enter, right   go into the selected row (the items below it); on",
    "                 a row with nothing below it, explain it",
    "  left, backspace   back one level (the row you came from stays",
    "                 selected); at the top level, back to the list",
    "  z              in Unused plugins: open or close every plugin",
    "  /              search the whole list shown, every level (esc",
    "                 ends); enter on a match goes there. Sessions whose",
    "                 name or folder match are highlighted in the",
    "                 left pane",
    "  e              explain the selected row in full, or the project",
    "                 or session selected in the left pane",
    "  o              turn the selected plugin on or off where you are: in ~",
    "                 for every directory (user settings), in a project or",
    "                 a session only in that directory, for you (local",
    "                 settings); o again undoes it. The keys line says what",
    "                 o does here: off everywhere, on here only, or",
    "                 overridden here (a later settings layer still wins)",
    "  O              the same, but asks where (also: for everyone using",
    "                 the repo, in its .claude/settings.json)",
    "                 On an MCP server row, o",
    "                 turns that server off (or back on) for that folder",
    "                 only, the way /mcp does: it shows what changes and",
    "                 asks for y",
    "                 (backup in ~/.cache/cck/backup/ first)",
    "  s              sort the list in the right pane by the next column",
    "                 (in the order they appear); numbers start most",
    "                 first, words a to z",
    "  S              the same column the other way (▲ a to z or least",
    "                 first, ▼ z to a or most first, on the column name)",
    "                 cck remembers the choice for each kind of list:",
    "                 the drill-down, Context over time, Largest tool",
    "                 results, Disk usage, Unused plugins. Rows without",
    "                 a number or value come last both ways; Needs",
    "                 attention stays on top; Largest tool results keeps",
    "                 what is still in the context before what was",
    "                 compacted away; the Conversation group's two parts",
    "                 keep their order",
    "  t              show tmux info of the selected session",
    "  x              in Disk usage: delete the selected row for good, after",
    "                 a confirmation (only y deletes; any other key cancels)",
    "  m              where it says not measured: folder not trusted (a",
    "                 project or session, or claude-code-remote of a",
    "                 remote-control session): run /context there anyway,",
    "                 after a warning (only y measures; hooks off)",
    "  p              on claude-code-remote, its tools or claude-artifacts",
    "                 of a remote-control session: a profile",
    "                 that denies the tools remote-control does not",
    "                 pre-approve (on claude-artifacts: deny it, which",
    "                 stops artifact publishing); y merges it into the",
    "                 folder's .claude/settings.local.json (backup first),",
    "                 c saves it and shows the remote-control --settings",
    "                 command; any other key cancels",
    "  r              reload everything, claude plugin list included (rarely",
    "                 needed: cck shows changed settings, installs and",
    "                 sessions by itself within a few seconds)",
    "  h, ?           this help",
    "  q              quit",
    "",
    "Mouse",
    "  click          select a project, session or row; click it again",
    "                 (or its ▸ mark) to go into it; the ‹ row goes back",
    "  wheel          move through the list under the pointer",
    "  column name    sort by that column; click it again for the other",
    "                 way",
    "  keys line      a key at the bottom does what it says",
    "  in a question  click a choice; elsewhere a click closes the overlay",
    "  M              mouse off / on (remembered): off lets you drag to",
    "                 select and copy text; or hold Shift while you drag",
    "",
    "What cck changes (nothing else is written)",
    "  o / O on a plugin   turns it on or off by running claude plugin",
    "                      enable/disable (claude edits the settings)",
    "  o / O on an MCP     turns that server off or on for this folder",
    "    server row        only, in ~/.claude.json (the list /mcp uses);",
    "                      shows the change, asks for y, backs up first;",
    "                      restart sessions running there (until then",
    "                      one might undo it: not tested)",
    "  x in Disk usage     deletes the row for good; only y deletes",
    "  p on a remote-      shows a profile; y or c saves it in",
    "    control row       ~/.config/cck/profiles/, and y also adds it to",
    "                      the folder's .claude/settings.local.json",
    "                      (backup first)",
    "  /context runs       counts tokens in the background (claude -p,",
    "                      no session saved, hooks off), on its own only",
    "                      in a folder Claude Code trusts or one without",
    "                      project settings; elsewhere m asks first. For",
    "                      a running remote-control session it also runs",
    "                      with that session's MCP config",
    "  Its cache and backups: ~/.cache/cck/. The backups are full copies",
    "  of ~/.claude.json (with any secrets in it, such as MCP keys), of",
    "  settings files and of replaced profiles,",
    "  readable only by you, newest 20 of each kept. It never runs",
    "  claude plugin update, never writes in ~/.claude/bridge-spawn and",
    "  never changes claude.ai account settings.",
    "",
    "Tools (left pane, below the sessions)",
    "  Unused plugins (N)   plugins on in ~ (user settings) that were never",
    "          used (pluginUsage 0) and have skills or tokens, most tokens",
    "          first (s, S: another column). Candidates only: cck",
    "          does not say to turn them off. o turns the selected one",
    "          off everywhere. LSP-only,",
    "          built-in and account plugins are not listed.",
    "  Disk usage (size)    Claude Code versions, plugin cache versions,",
    "          each project's transcripts and file history, and the rest",
    "          of ~/.claude; largest first (s, S: another column).",
    "          Sizes are",
    "          computed in the background (…); ? and 'not readable': a",
    "          folder could not be read. The note says why a row is kept",
    "          (current version, used by session, projects under it,",
    "          installed version, in use, folder gone). claude purge also",
    "          deletes the projects",
    "          under a project's path, so such a project is kept.",
    "          x deletes a row that is not kept, after you confirm with y:",
    "          an old version file, an old plugin cache directory, or a",
    "          project's data through claude purge (its memory/ too; the",
    "          question says how many files). cck checks again at y and",
    "          deletes nothing if the row is in use by then.",
    "",
    "Right pane (a project, a session, a remote-control session)",
    "  One list you go into level by level: the kind, then who it comes",
    "  from, then each item.",
    "    MCP servers   each server, then its tools",
    "    Skills        each plugin or skill folder, then its skills",
    "    Agents        each agent type",
    "    CLAUDE.md     each file (in a session: changed since the session",
    "                  started, when it was edited since)",
    "    System        system prompt, system tools (at start and when",
    "                  used), MCP server instructions, Autocompact buffer",
    "                  (kept free for compaction; not added to the total)",
    "                  and, in a session, what each hook added to the",
    "                  context (a project is measured with hooks off)",
    "    Hooks         each hook; in a session how often it ran (Claude",
    "                  Code records every Stop; other events only when a",
    "                  hook printed something)",
    "    Plugins       each plugin and its setting here (o / O)",
    "    Conversation  a session only: Context over time (the context at",
    "                  each reply of Claude, a turn, oldest first, with the",
    "                  compactions) and Largest tool results (~ tokens,",
    "                  the turn that asked, compacted away when a",
    "                  compaction removed it). Subagents have their own",
    "                  context and are not counted.",
    "    Needs attention   on top when there is something: only things",
    "                  you can act on: a restart would add or drop",
    "                  skills, agents, MCP servers or plugins; the",
    "                  session runs an older Claude Code; an MCP server",
    "                  failed; a plugin in settings is not installed.",
    "                  A changed CLAUDE.md or memory file ('changed since",
    "                  the session started': the session keeps the",
    "                  version from its start, a new session reads the",
    "                  new text) and a skill whose source is not found",
    "                  are not in it",
    "  Line 1  Project or Session (Remote session), its name, its folder.",
    "  Line 2  the context used of the window and a bar: at start for a",
    "          project (what a new session here starts with, from",
    "          Claude Code's /context in the folder, hooks off), now for",
    "          a session (its last reply); without a number, why.",
    "  Line 3  the one thing that matters; '! ' when something needs",
    "          doing.",
    "  Line 4  the columns: name, state, tokens with a bar (the largest",
    "          row of the level is the full bar), note (wide panes).",
    "  Inside a row the first line (‹) says where you are and its total;",
    "  a state every row below shares is written there once.",
    "  Before the name: ▸ has items below (enter), then the switch mark:",
    "    ◉ on, ○ off: o switches it; no mark: cannot be switched here",
    "    (the bottom panel says why). Unused plugins rows have it too;",
    "    + and - on a terminal without Unicode.",
    "  tokens  what is in the context: at the start for a project, now",
    "          for a session. What loads only when used (deferred tools)",
    "          is shown apart ('1.2k when used') and never added. The",
    "          top-level totals add up to line 2 (a session's",
    "          Conversation is the rest of the context now); e on a group",
    "          says what is left out.",
    "  Every level is sorted by tokens, most first, until you choose",
    "  another column (s, S or a click on its name); rows without a",
    "  number (·) come last. Context over time is in time order.",
    "  ~ = estimated from characters.",
    "  state   the setting, and in a session what it actually has: on,",
    "          loaded; on, not loaded: restart (a restart adds it); off",
    "          here, still loaded: restart (a restart drops it); not",
    "          compared and why. A narrow pane shows the start of it;",
    "          the bottom panel and e say it in full.",
    "  The bottom panel of a row: what it is, the one point that",
    "  matters, its tokens; e explains it in full. For a skill it says",
    "  how often it was used, as counted by Claude Code; none: a skill with",
    "  no entry in skillUsage (it lists only skills used so far).",
    "  A remote-control session is listed in SESSIONS (state 'remote'):",
    "  its folder's rows plus claude-code-remote (each tool pre-approved",
    "  or not), its appended prompt and claude-artifacts (cannot be",
    "  measured). cck only reads the session's files and runs /context",
    "  3 times with and 3 without its prompt in the background; p",
    "  suggests a deny profile; e lists what to report to Claude Code.",
    "",
    "Marks (Unused plugins)",
    "  [G] on in user settings and on here (in ~: on here)",
    "  [P] off in user settings, on only here",
    "  [x] on in user settings, turned off here",
    "  [ ] off",
    "  [=] read-only (r/o), on: account-synced or built-in; cck does not",
    "      toggle it, but enabledPlugins in settings still applies",
    "  [-] read-only, off (src shows the settings layer if one decides)",
    "  [!] named in enabledPlugins but not installed",
    "  ver 1.0.0*   the local marketplace copy has a newer version",
    "",
    "Left pane",
    "  under a project:",
    "  context7 off here   project or local settings turn this plugin off",
    "               (or on: 'on here') in that directory, unlike user",
    "               settings; with more than one, '2 plugins off here'",
    "               (under ~: local settings compared with user settings)",
    "  Select a project for three lines in the bottom panel: its path,",
    "               home or project, and its sessions; then the one point",
    "               that matters, '! ...' when something needs doing (a",
    "               plugin in settings but not installed, a session here",
    "               that needs a restart), else how its plugins differ",
    "               from user settings; then a few facts, dim. e explains",
    "               it in full.",
    "  a session: one line, its name, then its state at the right edge",
    "               (busy, idle, working, waiting, blocked; blkd / wait /",
    "               work when the pane is too narrow). The name is the one",
    "               set with /rename, else Claude Code's session name",
    "               unless it only repeats the folder, else the agent",
    "               name or the title Claude Code gave the conversation;",
    "               without one, 'untitled · <folder> · started 10:32'",
    "               ('10:32 in <folder>' when narrow). Two sessions with",
    "               the same name also show their folder, then their",
    "               start time. cck never shows session ids.",
    "  !            before the state: the session needs attention. A",
    "               restart would add or drop skills (the settings changed",
    "               since it started), or it runs an older Claude Code",
    "               than the newest installed (bundled skills and",
    "               account-synced plugin loading depend on the version;",
    "               a restart updates it)",
    "  Select a session for three lines in the bottom panel: its name,",
    "               state and folder; then the one point that matters,",
    "               '! restart ...' when a restart of the session would",
    "               add or drop skills (restart adds 2 skills, restart",
    "               drops 1 skill) or update an old Claude Code (old",
    "               version 2.1.317 (2.1.339 installed)), else 'no restart",
    "               needed'; then a few facts, dim:",
    "    reloaded 18:35, skills need restart   /reload-plugins ran then;",
    "               /reload-plugins does not add or remove skills in a",
    "               running session, so skills still need a restart",
    "    1 skill: source not found   a loaded skill that no plugin, skill",
    "               folder or examined Claude Code version has (a",
    "               restart does not change it; nothing to do)",
    "    10 not compared    names the diff could not judge (n/c)",
    "    MCP trouble, tmux pane, kind   e shows all of it; t the tmux",
    "               pane.",
    "",
    "Explain: a row starting with '>' is the settings layer that decides.",
    "· = no number, or not applicable.",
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
                           SWITCH_ON: "+", SWITCH_OFF: "-",
                           "→": ">", "←": "<", "▲": "^", "▼": "v", "≤": "<",
                           "‹": "<", "›": ">", "█": "#", "░": ".",
                           **dict(zip("▏▎▍▌▋▊▉", "#######")),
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


def fmt_chars(n):
    """'812', '33.1k', '1.2M' characters ('unk' for UNKNOWN)."""
    u = unk(n)
    if u is not None:
        return u
    if n < 1000:
        return str(n)
    return "%.1fk" % (n / 1000.0) if n < 1000000 else "%.1fM" % (n / 1000000.0)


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


def word_state(state):
    """The session state as a word: busy, idle, working, waiting, blocked."""
    u = unk(state, short=False)
    return u if u is not None else clean(str(state))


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
    # A skill whose source is not found is not pending: a restart does not
    # change it (pending_words says it in words).
    parts = ["%s%d" % (k, p.get(k, 0)) for k in (DIFF_ADD, DIFF_REMOVE) if p.get(k)]
    return "pending " + " ".join(parts) if parts else "pending none"


def _skills(n):
    return "%d skill%s" % (n, "" if n == 1 else "s")


def _what(n, agents=0):
    """'30 skills', '29 skills and 1 agent', '1 agent': n changes of which
    agents are agents."""
    a = min(max(agents or 0, 0), n)
    parts = ([_skills(n - a)] if n - a else []) + (
        ["%d agent%s" % (a, "" if a == 1 else "s")] if a else [])
    return " and ".join(parts)


def pending_words(p, agents=None):
    """A session's pending diff in plain words (e on a project,
    session_facts): 'restart adds 2 skills' and 'restart drops 1 skill'
    (or '... 29 skills and 1 agent': agents, the session's pending_agents)
    for a restart diff, then '1 skill: source not found' for loaded skills
    cck cannot place (a restart does not change those)."""
    if p is UNKNOWN or not isinstance(p, dict):
        return ["pending unknown"]
    out = []
    add, drop = p.get(DIFF_ADD) or 0, p.get(DIFF_REMOVE) or 0
    ag = agents if isinstance(agents, dict) else {}
    if add:
        out.append("restart adds " + _what(add, ag.get(DIFF_ADD)))
    if drop:
        out.append("restart drops " + _what(drop, ag.get(DIFF_REMOVE)))
    q = p.get(DIFF_UNEXPLAINED) or 0
    if q:
        out.append(unknown_source_words(q))
    return out


def unknown_source_words(n, long=False, short=False):
    """'1 skill: source not found' (the ?N code in words: loaded, but cck
    found no plugin, skill folder or Claude Code version that has it);
    long: '1 skill whose source was not found'; short (session header):
    '1 source not found', '4 sources not found'."""
    if long:
        return "%s whose source was not found" % _skills(n)
    if short:
        return "%d source%s not found" % (n, "" if n == 1 else "s")
    return "%s: source not found" % _skills(n)


def not_compared_words(n):
    """'10 skills not compared' (bottom panel, session_facts)."""
    return _skills(n) + " not compared"


def restart_words(add, drop, short=False, agents=None):
    """'restart adds 2 skills and drops 1' ('restart adds 2 and drops 1'
    when short): what a restart of the session changes (the +N -N codes
    in words); "" when nothing. agents: {"+": n, "-": n}, the agents among
    add and drop ('restart drops 29 skills and 1 agent')."""
    if not add and not drop:
        return ""
    if short:
        parts = (["adds %d" % add] if add else []) + (["drops %d" % drop] if drop else [])
        return "restart " + " and ".join(parts)
    ag = agents if isinstance(agents, dict) else {}
    a_add, a_drop = ag.get(DIFF_ADD) or 0, ag.get(DIFF_REMOVE) or 0
    if add and drop and (a_add or a_drop):
        return "restart adds %s, drops %s" % (_what(add, a_add), _what(drop, a_drop))
    if add and drop:
        return "restart adds %s and drops %d" % (_skills(add), drop)
    return "restart %s %s" % ("adds" if add else "drops",
                              _what(add or drop, a_add if add else a_drop))


def badge_lines(badge):
    """Left pane info items under a project for project_badge_plugins:
    one line for the plugins turned on here, one for those turned off,
    each naming the plugin when there is one and it fits, else counting
    them ("1 plugin turned off here", "3 plugins off here"). A string
    badge is "settings unk" (or old "+1P -1x" codes, spelled out)."""
    if isinstance(badge, str):
        if not badge:
            return []
        text = "settings unreadable" if badge == "settings unk" else word_badge(badge)
        return [{"kind": "info", "sel": False, "badge": True, "text": "    " + text,
                 "phrase": text}]
    out = []
    for names, what in zip(badge, ("on", "off")):
        if not names:
            continue
        n = len(names)
        plugins = "%d plugin%s" % (n, "" if n == 1 else "s")
        texts = (["%s turned %s here" % (names[0], what), "%s %s here" % (names[0], what)]
                 if n == 1 else [])
        texts += ["%s turned %s here" % (plugins, what), "%s %s here" % (plugins, what),
                  "%d %s here" % (n, what)]
        phrase = "%s turned %s here (%s)" % (plugins, what, ", ".join(names))
        out.append({"kind": "info", "sel": False, "badge": True,
                    "text": "    " + texts[-1], "wide": ["    " + t for t in texts[:-1]],
                    "phrase": phrase})
    return out


# After reload_note: why the skill diff stays (description bar, cck sessions).
RELOAD_WHY = ("/reload-plugins applied the plugin change, but it does not add or "
              "remove skills in a running session: restart the session for the new "
              "skill list.")
RELOAD_NOTE_TEXT = "%s: " + RELOAD_WHY


def reload_note(s):
    """'reloaded 18:35, skills need restart' (local time) for a session that
    ran /reload-plugins after its last full skill listing and still has a
    restart diff; else "". /reload-plugins does not re-list skills (live
    test, 2.1.339), so the skill diff stays until a restart."""
    at = getattr(s, "reloaded_at", None)
    p = getattr(s, "pending", None)
    if not isinstance(at, str) or not isinstance(p, dict) \
            or not (p.get(DIFF_ADD) or p.get(DIFF_REMOVE)):
        return ""
    hhmm = _local_hhmm(at)
    return "reloaded %s, skills need restart" % hhmm if hhmm else ""


def _local_hhmm(iso):
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.astimezone().strftime("%H:%M")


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
# Panes at least this wide spell marks, sources and session states out in
# words; narrower ones keep the short codes (see the help).
WIDE = 50
_PLUGIN_COLS_WIDE = [("state", 8), ("ver", 7), ("latest", 7), ("uses", 5), ("tok", 6),
                     ("source", 8)]
# Header words of the wide plugin table (the help explains each).
HEAD_WORD = {"ver": "version", "latest": "newest", "uses": "used", "tok": "tokens"}
MARK_WORD = {"G": "on", "P": "on here", "x": "off here", " ": "off", "=": "on",
             "-": "off", "!": "missing"}
SRC_WORD = {"user": "user", "proj": "project", "locl": "local", "acct": "account",
            "bltn": "built-in", "skls": "~/skills", "pskl": "./skills", "ucmd": "~/cmds",
            "pcmd": "./cmds", "bndl": "bundled", "uagt": "~/agents", "pagt": "./agents",
            "unk": "unknown"}


def is_wide(width):
    return width >= WIDE


def lead(width, words=None):
    """Columns before the first plugin column: the fold mark, in the TUI
    (words None) the switch mark (switch_mark), and in a wide pane a space.
    words True / False (the CLI): no switch mark."""
    if words is None:
        return 3 if is_wide(width) else 2
    return 2 if words else 1


def disk_lead(width):
    """Columns before the first disk table column: the fold mark, and in a
    wide pane a space after it."""
    return 2 if is_wide(width) else 1


def plugin_switch(st):
    """What o does to a plugin (PluginState) here: True = it is on and o
    turns it off, False = it is off and o turns it on, None = o does not
    switch it (built in or from the claude.ai account, state unknown, or
    off and not installed). The o / O handlers and the switch mark both
    use this, so they never disagree."""
    if st is None or not invmod._togglable(st):
        return None
    p = st.plugin
    current = st.configured if p.installed is False else st.effective
    if current is UNKNOWN:
        return None
    if not current and p.installed is False:
        return None
    return bool(current)


def node_switch(n):
    """What o does to a right-pane node: True / False as plugin_switch
    (plugins, plugin owners under Skills, MCP servers: on or off here),
    None = o does not switch it (Node.actions has no o, or its on/off
    could not be read)."""
    if n is None or "o" not in n.actions:
        return None
    if isinstance(n.target, PluginState):
        return plugin_switch(n.target)
    if n.kind == "server" and n.target is not None \
            and resolve.mcp_switch_name(n.target) is not None:
        return n.switch_on if isinstance(n.switch_on, bool) else None
    return None


def switchable_count(n):
    """How many rows below a group node o can switch (node_switch), each
    counted once; 0 for other nodes."""
    if n is None or n.kind != "group" or not n.children:
        return 0
    return sum(1 for c in _walk_nodes(n.children) if node_switch(c) is not None)


def _walk_nodes(nodes):
    seen = set()
    todo = list(nodes)
    while todo:
        c = todo.pop()
        if id(c) in seen:
            continue
        seen.add(id(c))
        yield c
        todo.extend(c.children or [])


def switch_mark(on):
    """The switch column: SWITCH_ON, SWITCH_OFF, or blank (cannot switch)."""
    return SWITCH_ON if on is True else SWITCH_OFF if on is False else " "


def word_mark(mark):
    return "unknown" if mark is UNKNOWN else MARK_WORD.get(mark, str(mark))


def word_src(src):
    abbr = fmt_src(src)
    return SRC_WORD.get(abbr, abbr)


def word_badge(badge):
    """'+1P -1x' -> '+1 on, -1 off here' (left pane, description)."""
    parts = []
    for m in re.finditer(r"([+-]\d+)([Px])", badge or ""):
        parts.append("%s %s" % (m.group(1), "on" if m.group(2) == "P" else "off"))
    return ", ".join(parts) + " here" if parts else badge


PANEL_SEP = "  ·  "


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def _badge_texts(badge):
    """How project or local settings differ from user settings, most
    detailed first ('pyright-lsp on here, frontend-design off here', then
    counts); [] when they do not differ."""
    if isinstance(badge, str):
        return [word_badge(badge)] if badge and badge != "settings unk" else []
    on, off = badge
    pairs = [(names, what) for names, what in ((on, "on"), (off, "off")) if names]
    if not pairs:
        return []
    return [", ".join("%s %s here" % (", ".join(n), w) for n, w in pairs),
            ", ".join("%s %s here" % (n[0] if len(n) == 1 else _plural(len(n), "plugin"), w)
                      for n, w in pairs),
            ", ".join("%d %s here" % (len(n), w) for n, w in pairs)]


def _first_fit(texts, width):
    return next((t for t in texts if dwidth(t) <= width), None)


def panel_lines(head, key, facts, width, warn=False):
    """The bottom panel of a row, like project_panel: [(text, role)].
    head: the parts of line 1 (what it is; parts dropped from the end to
    fit); key: alternatives of line 2, the one point that matters (most
    detailed first; "! " and role "warn" with warn); facts: alternatives of
    each fact of line 3 (dim), least important last; one that does not fit
    in what is left is dropped."""
    head = [h for h in head if h]
    while len(head) > 1 and dwidth(PANEL_SEP.join(head)) > width:
        head.pop()
    out = [(fit(PANEL_SEP.join(head), width).rstrip(), "head")]
    if key:
        key = ["! " + k for k in key] if warn else list(key)
        out.append((_first_fit(key, width) or fit(key[-1], width).rstrip(),
                    "warn" if warn else None))
    line = ""
    for alts in facts:
        alts = [alts] if isinstance(alts, str) else alts
        pick = _first_fit([(line + PANEL_SEP if line else "") + t for t in alts], width)
        if pick is not None:   # a fact that does not fit is left out, never cut
            line = pick
    if line:
        out.append((line, "dim"))
    return out


def project_panel(label, kind, sessions, badge, missing, updates, width):
    """The bottom panel for a project in the left pane: [(text, role)],
    at most three lines. label: its short path; kind: home, project or
    folder gone; sessions: [(name, needs a restart)] of the sessions in
    it; badge: project_badge_plugins (or "settings unk"); missing: names
    of plugins named in settings but not installed (None: not known yet);
    updates: plugins with a newer version in the local marketplace copy.

    Line 1 ("head") says what it is; line 2 the one point that matters,
    "! ..." ("warn") only when something needs doing, else how its plugins
    differ from user settings; line 3 ("dim") a few facts, the least
    important dropped first so that nothing is cut. e explains it all."""
    home = kind == "home"
    head = [label, kind] + ([_plural(len(sessions), "session")] if sessions else [])
    while len(head) > 1 and dwidth(PANEL_SEP.join(head)) > width:
        head.pop()
    if dwidth(head[0]) > width:
        head = [fit(label, width).rstrip()]
    out = [(PANEL_SEP.join(head), "head")]
    # Things to do, most pressing first: each as its alternatives.
    todo = []
    if badge == "settings unk":
        todo.append(["a settings file here cannot be read: plugin states unknown",
                     "settings unreadable"])
    if missing:
        n = len(missing)
        todo.append(["%s is in settings but not installed" % missing[0]] if n == 1 else [])
        todo[-1] += ["%s are in settings but not installed" % ", ".join(missing),
                     "%s in settings, not installed" % _plural(n, "plugin"),
                     "%d not installed" % n]
    restart = [name for name, attention in sessions if attention]
    if restart:
        n = len(restart)
        todo.append(["%s needs a restart" % restart[0]] if n == 1 else [])
        todo[-1] += ["%s here need a restart" % _plural(n, "session"),
                     "%d need a restart" % n]
    diff = _badge_texts(badge)
    if diff and home:
        diff = ["local settings: " + t for t in diff] + diff
    if todo:
        key = _first_fit(["! " + t for t in todo[0]], width) or fit("! " + todo[0][-1], width)
        out.append((key, "warn"))
        facts = todo[1:] + ([diff] if diff else [])
    else:
        if diff:
            key = _first_fit(diff, width) or fit(diff[-1], width)
        elif kind == "folder gone":
            key = "its folder no longer exists"
        elif home:
            key = "user settings: a plugin on or off here is on or off everywhere"
        else:
            key = "plugins here follow user settings"
        out.append((key, None))
        facts = []
    if updates:
        facts.append([_plural(updates, "plugin update"), _plural(updates, "update")])
    line = ""
    for alts in facts:
        pick = _first_fit([(line + PANEL_SEP if line else "") + t for t in alts], width)
        if pick is None:
            break
        line = pick
    if line:
        out.append((line, "dim"))
    return out


def detail_rows(height):
    """Lines of the detail panel: three on a screen of 20 rows or more,
    four from 30."""
    return 4 if height >= 30 else 3 if height >= 20 else 1


def _cut(lines, n, width):
    """The first n lines; the last one ends in "…" when lines were left out."""
    if n <= 0:
        return []
    if len(lines) <= n:
        return lines
    out = lines[:n]
    last = out[-1].rstrip()
    while last and dwidth(last) > width - 1:
        last = last[:-1]
    out[-1] = last.rstrip() + "…"
    return out


def keys_line(pairs, width, spots=None):
    """'key what  key what' for (key, what) pairs, shortened to fit width:
    one space between pairs, then pairs dropped from the front (the last
    ones, help and quit, always stay)."""
    pairs = list(pairs)
    while True:
        for sep in ("  ", " "):
            text = sep.join("%s %s" % p for p in pairs)
            if dwidth(text) <= width or len(pairs) <= 2:
                if dwidth(text) <= width:
                    if spots is not None:   # (start, end, key) of each pair
                        x = 0
                        for k, what in pairs:
                            w = dwidth("%s %s" % (k, what))
                            if k in KEY_CLICK:
                                spots.append((x, x + w, KEY_CLICK[k]))
                            x += w + len(sep)
                    return text
        if len(pairs) <= 2:
            return fit(text, width).rstrip()
        # Drop the least useful pair: the first that is not the last two.
        drop = next((i for i, p in enumerate(pairs[:-2]) if p[0] in DROP_FIRST),
                    len(pairs) - 3)
        pairs.pop(drop)


# What clicking a key in the keys line does (the key handle_key gets).
KEY_CLICK = {"enter/→": "enter", "←": "left", "enter": "enter", "tab": "tab",
             "/": "/", "e": "e", "o": "o", "z": "z", "s": "s", "s/S": "s", "t": "t",
             "r": "r",
             "?": "?", "q": "q", "esc": "esc"}


# keys_line drops these first, in this order of appearance.
DROP_FIRST = ("tab", "j/k", "r", "z", "/", "s/S")


def plugin_cols(width, words=None):
    """[(column, width)] for the plugin table, plugin name taking the rest.
    In a narrow pane the latest and then the tok column are dropped so that
    the src column always stays visible."""
    ld = lead(width, words)
    words = is_wide(width) if words is None else words
    cols = list(_PLUGIN_COLS_WIDE if words else _PLUGIN_COLS)
    for drop in ("latest", "tok"):
        if width - ld - sum(w for _, w in cols) - len(cols) >= MIN_NAME:
            break
        cols = [c for c in cols if c[0] != drop]
    name = max(6, width - ld - sum(w for _, w in cols) - len(cols))
    return cols[:1] + [("plugin", name)] + cols[1:]


_RIGHT = ("uses", "tok")


def _plugin_line(width, values, words=None):
    """The plugin table line; words False keeps the short codes (the CLI)."""
    return fit(" " * lead(width, words) + " ".join(
        fit(values[c], w, "right" if c in _RIGHT else "left")
        for c, w in plugin_cols(width, words)), width)


def plugin_header(width, words=None, sort=None, order=None):
    """The plugin table header; sort ("name", "used", "tokens") marks the
    column the rows are sorted by (▲ a to z, ▼ most first); order
    (column, descending) does the same for any column (Unused plugins:
    SORT_COLUMNS["unused"] ids)."""
    wide = is_wide(width) if words is None else words
    head = {c: HEAD_WORD.get(c, c) if wide else c for c, _ in plugin_cols(width, words)}
    col = SORT_COLUMN.get(sort)
    mark = "▲" if sort == "name" else "▼"
    if order is not None:
        col = next((c for c in head if PLUGIN_COL_ID.get(c, c) == order[0]), None)
        mark = SORT_DOWN if order[1] else SORT_UP
    if col in head:
        cw = dict(plugin_cols(width, words))[col]
        # A word with the mark too wide for its column: the short code.
        head[col] = head[col] + mark if dwidth(head[col]) < cw else col + mark
    return _plugin_line(width, head, words)


def plugin_row_text(state, width, words=None):
    p = state.plugin
    ver = dict(plugin_cols(width, words))["ver"]
    tok = fmt_tokens(state.tokens)
    bound = getattr(state, "tokens_max", None)
    if state.tokens is UNKNOWN and isinstance(bound, int):
        tok = "≤" + resolve.fmt_k(bound)   # /context: at most this at the start
    return _plugin_line(width, {
        "st": fmt_mark(state.mark), "state": word_mark(state.mark), "plugin": p.name,
        "ver": fmt_installed(p, ver), "latest": fmt_version(p.latest),
        "uses": fmt_count(state.usage), "tok": tok,
        "src": fmt_src(state.src), "source": word_src(state.src)}, words)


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


def skill_row_text(skill, width, src=None, tok=None):
    """Skill line under a plugin: name (and override) span the plugin table's
    name/ver/latest columns, uses and src line up with the plugin row."""
    label = skill.short if ":" in skill.name else skill.name
    ov = _short_label(resolve.skill_label_parts(skill))
    cols = plugin_cols(width)
    names = [c for c, _ in cols]
    # The name starts under the plugin's name (the fold mark shows the
    # nesting) and runs up to the uses column, which lines up.
    indent = skill_indent(width)
    uses_at = lead(width) + sum(w + 1 for c, w in cols[:names.index("uses")])
    lw = max(4, uses_at - 1 - indent)
    # The uses column is right-aligned: a name a little too long takes its
    # blank start (one space stays), so the switch mark column of the
    # plugin rows costs no name its end.
    uses = fmt_count(skill.usage)
    need = dwidth(clean(label)) + (1 + dwidth(ov) if ov else 0)
    borrow = max(0, min(5 - dwidth(uses) - 1, need - lw))
    lw += borrow
    if ov:
        # The name comes first while the override keeps 3 columns; the
        # override is cut first. explain and the description bar show it whole.
        nw = min(dwidth(clean(label)), max(4, lw - 4))
        ow = min(dwidth(ov), max(0, lw - nw - 1))
        text = fit(label, lw - ow - 1) + " " + fit(ov, ow) \
            if ow >= min(3, dwidth(ov)) else fit(label, lw)
    else:
        text = fit(label, lw)
    tail = [fit(uses, 5 - borrow, "right")]
    if "tok" in names:
        # Its tokens in Claude Code's /context, when that lists it.
        tail.append(fit("" if tok is None else resolve.fmt_k(tok), dict(cols)["tok"],
                        "right"))
    if is_wide(width):
        tail.append(fit(word_src(src) if src is not None else "", 8))
    else:
        tail.append(fit(fmt_src(src) if src is not None else "", 4))
    return fit(" " * indent + text + " " + " ".join(tail), width)


def skill_indent(width):
    """Column where a skill name starts: under its plugin's name."""
    cols = plugin_cols(width)
    names = [c for c, _ in cols]
    return lead(width) + sum(w + 1 for c, w in cols[:names.index("plugin")])


def group_row_text(title, count, width, src, is_open=None):
    """A skill group row of the project view; is_open (True / False) adds
    the fold mark before the title, None leaves the space blank."""
    mark = " " if is_open is None else OPEN_MARK if is_open else CLOSED_MARK
    # Like a plugin row: the fold mark first, the title in the name column.
    text = fit(mark, skill_indent(width)) + "%s (%s)" % (title, unk(count) or count)
    sw = 8 if is_wide(width) else 4
    return fit(fit(text, width - sw - 1) + " " + fit(
        word_src(src) if is_wide(width) else fmt_src(src), sw), width)


# s cycles the plugin order inside each section of the project view.
SORTS = ("name", "used", "tokens")
SORT_COLUMN = {"name": "plugin", "used": "uses", "tokens": "tok"}


def sort_states(states, sort):
    """Plugin states in the order of sort: by name, or most used / most
    tokens first (unknown and not applicable last), then by name."""
    def name(st):
        return (st.plugin.name.lower(), st.plugin.id)
    if sort == "used":
        def key(st):
            c = getattr(st.usage, "count", UNKNOWN)
            return (0, -c) + name(st) if isinstance(c, int) else (1, 0) + name(st)
    elif sort == "tokens":
        def key(st):
            t = st.tokens
            return (0, -t) + name(st) if isinstance(t, int) else (1, 0) + name(st)
    else:
        key = name
    return sorted(states, key=key)


def overview_rows(overview, expanded, width, query="", groups=None, sort="name", ctx=None):
    """Rows for the project view. Search filters plugins and skills. ctx:
    the directory's ContextStart (skill rows show their tokens), if known."""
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
                    rows.append(_skill_row(s, width, h.state, ctx))
            else:
                src = h.skills[0].source if h.skills else LAYER_SKILLS
                rows.append({"kind": "group", "sel": True, "key": "group:" + src,
                             "skills": h.skills,
                             "text": group_row_text(_group_title(src), len(h.skills),
                                                    width, src)})
                for s in h.skills:
                    rows.append(_skill_row(s, width, None, ctx))
        if not rows:
            rows.append({"kind": "empty", "sel": False,
                         "text": fit("  no plugin or skill matches %r" % query, width)})
            rows.append({"kind": "empty", "sel": False, "text": fit(
                "  " + BUNDLED_SEARCH_NOTE, width)})
        return rows
    by_section = {}
    for st in sort_states(overview.states, sort):
        by_section.setdefault(plugin_section(st.mark), []).append(st)
    for title in SECTIONS:
        states = by_section.get(title)
        if not states:
            continue
        rows.append(section_row(title, len(states), width))
        for st in states:
            _plugin_rows(rows, st, expanded, width, ctx)
    shown = [g for g in groups if g is UNKNOWN or g]
    if shown:
        rows.append(section_row(SECTION_SKILLS, None, width))
    _group_rows(rows, groups, expanded, width, ctx)
    return rows


# Project view sections, in order; plugin_section says which a mark is in.
SECTIONS = ("On", "Turned off here", "Account & built-in", "Off", "Missing", "Unknown")
SECTION_SKILLS = "Skills outside plugins"
_MARK_SECTION = {"G": "On", "P": "On", "x": "Turned off here", "=": "Account & built-in",
                 "-": "Account & built-in", " ": "Off", "!": "Missing"}


def plugin_section(mark):
    return "Unknown" if mark is UNKNOWN else _MARK_SECTION.get(mark, "Unknown")


def section_row(title, count, width):
    text = title if count is None else "%s (%d)" % (title, count)
    return {"kind": "section", "sel": False, "title": title, "text": fit(" " + text, width)}


def _plugin_rows(rows, st, expanded, width, ctx=None):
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
                rows.append(_skill_row(s, width, st, ctx))


def _group_rows(rows, groups, expanded, width, ctx=None):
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
                rows.append(_skill_row(s, width, None, ctx))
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
    "group:attention": ("Things to act on: skills or agents a restart would add or "
                        "drop (the settings changed since the session started); e "
                        "explains a row."),
    "group:bundled": ("Skills compiled into Claude Code; they come with the version the "
                      "session runs and cannot be uninstalled."),
    "group:plugins": ("Skills of installed plugins, including account-synced and built-in "
                      "ones; enabledPlugins turns a plugin on or off."),
    "group:yours": ("Your own skills and commands: ~/.claude/skills and commands, and this "
                    "directory's .claude/skills and commands."),
    "group:other": "Loaded names whose source was not found (no plugin, skill folder or "
                   "examined Claude Code version has them).",
    "group:builtin-agents": ("Agent types built into Claude Code, as the session listed "
                             "them; they come with the version it runs."),
    "group:your-agents": ("Your own agents: ~/.claude/agents and this directory's "
                          ".claude/agents (the frontmatter name is the agent type)."),
    "group:hooks": ("Hooks in effect in this session's directory (settings and the plugins "
                    "on there) and how often they ran in this session; e shows a command."),
    "group:context": ("What this session's context holds at the start, by size in "
                      "characters (not a token estimate): CLAUDE.md files, the skill "
                      "listing, MCP instructions and agent descriptions. Never the text."),
}


# ---------------------------------------------------------------- hooks

HOOKS_KEY = "hooks"   # project view: the key of the Hooks group in App.expanded
HOOKS_TEXT = ("Hooks in effect here: the hooks of the user, project and local settings "
              "and of the plugins on here. fired counts this directory's newest session. "
              "e shows a hook's full command; hook output is never shown.")
RUNS_UNKNOWN = ("Runs: unknown. Claude Code records a run in the session's transcript "
                "only when the hook prints something, so no record does not mean it "
                "never ran.")
FAILED_UNKNOWN = ("Failures: unknown (cck has not seen how Claude Code records a "
                  "failed hook).")


def fmt_fired(fired, wide=False):
    """'3x' ('ran 3x' when wide), 'unk', or '·' (counted on another row)."""
    if fired is NA:
        return NA.text
    u = unk(fired)
    if u is not None:
        return u
    return ("ran %dx" if wide else "%dx") % fired


def fmt_ms(avg):
    if avg is NA:
        return NA.text
    return unk(avg) or "%dms" % avg


def _hook_unk(v):
    return unk(v) or v


def hook_label(h):
    """'Stop' or 'PostToolUse Bash' (the matcher when it is not '*')."""
    ev = _hook_unk(h.event)
    m = resolve.matcher_text(h)
    return ev if m == "*" else "%s %s" % (ev, _hook_unk(m))


def hook_row_text(r, width):
    """A hook row of the project view: event and matcher under the plugin
    names, where it comes from, the program name only, fired, src."""
    h, fired, _, _ = r
    ind = skill_indent(width)
    sw = 8 if is_wide(width) else 4
    fw = 5
    rem = max(0, width - ind - fw - 1 - sw - 1)
    ew = min(24, max(4, rem * 3 // 8))
    rest = max(0, rem - ew - 1)
    ow = min(18, rest // 2)
    cw = max(0, rest - ow - 1)
    text = (" " * ind + fit(hook_label(h), ew) + " " + fit(h.origin, ow) + " "
            + fit(_hook_unk(resolve.command_text(h)), cw))
    return fit(fit(text, width - fw - sw - 2) + " " + fit(fmt_fired(fired), fw, "right")
               + " " + fit(word_src(h.src) if is_wide(width) else fmt_src(h.src), sw),
               width)


def hgroup_row(rows, width, is_open):
    mark = OPEN_MARK if is_open else CLOSED_MARK
    return {"kind": "hgroup", "sel": True, "key": HOOKS_KEY, "hooks": rows,
            "text": fit("%s Hooks (%d)" % (mark, len(rows)), width)}


# ---------------------------------------------------------------- disk usage

DISK_KIND = {"version": "version", "plugin-cache": "plugin cache", "project": "project",
             "other": "other"}
DISK_KIND_SHORT = {"version": "ver", "plugin-cache": "cache", "project": "proj",
                   "other": "other"}
DISK_SORT_COLUMN = {"size": "size", "name": "item"}


def disk_cols(width):
    """[(column, width)] of the disk table: size, kind, item, note."""
    wide = is_wide(width)
    kind, note = (12, 24) if wide and width >= 70 else (5, 12)
    item = max(6, width - disk_lead(width) - 7 - kind - note - 3)
    return [("size", 7), ("kind", kind), ("item", item), ("note", note)]


def _disk_line(width, values):
    return fit(" " * disk_lead(width) + " ".join(
        fit(values[c], w, "right" if c == "size" else "left")
        for c, w in disk_cols(width)), width)


def disk_header(width, sort="size", desc=None):
    """The disk table header; the sort column (size, kind, item, note; or
    "name" for item) gets ▼ (descending: size largest first) or ▲
    (ascending: a to z). desc None: size descending, the rest ascending."""
    head = {c: c for c, _ in disk_cols(width)}
    col = DISK_SORT_COLUMN.get(sort, sort)
    if desc is None:
        desc = col == "size"
    if col in head:
        head[col] = _head_word(head[col], dict(disk_cols(width))[col], col, (col, desc))
    return _disk_line(width, head)


def plugin_header_spans(width):
    """[(start, end, column)] of the plugin table header (mouse clicks)."""
    out, x = [], lead(width)
    for c, cw in plugin_cols(width):
        out.append((x, x + cw + 1, PLUGIN_COL_ID.get(c, c)))
        x += cw + 1
    return out


def disk_header_spans(width):
    """[(start, end, column)] of the disk table header (mouse clicks)."""
    out, x = [], disk_lead(width)
    for c, cw in disk_cols(width):
        out.append((x, x + cw + 1, c))
        x += cw + 1
    return out


def disk_label_text(item, width, home=None):
    """The item column: a project's folder with its middle components cut to
    one letter, so the end that tells two folders apart stays."""
    if item.kind == "project" and item.label[:1] in ("/", "~"):
        return short_path(item.path, home or sources.home(), width)
    return item.label


def tui_size(size):
    """disk.fmt_size in words: never a bare "unk" on screen."""
    return "not readable" if size is UNKNOWN else disk.fmt_size(size)


def disk_row_text(item, size, width):
    cols = dict(disk_cols(width))
    kinds = DISK_KIND if cols["kind"] >= 12 else DISK_KIND_SHORT
    note = disk.note_text(item)
    if dwidth(note) > cols["note"] and item.why_not.startswith("used by session "):
        # The session's name is in the panel and on the e page; cutting it
        # here would leave half a name.
        for short in ("used by a session", "in use"):
            note = disk.note_text(dataclasses.replace(item, why_not=short))
            if dwidth(note) <= cols["note"]:
                break
    if size is UNKNOWN:   # "?" in the size column, the words in the note
        note = "not readable" + ("; " + note if note else "")
    return _disk_line(width, {"size": "?" if size is UNKNOWN else disk.fmt_size(size),
                              "kind": kinds.get(item.kind, item.kind),
                              "item": disk_label_text(item, cols["item"]), "note": note})


DISK_TEXT = ("Disk usage: Claude Code versions, plugin cache versions, each "
             "project's transcripts and file history, and the rest of ~/.claude. "
             "Largest first (s, S: another column). Sizes are computed in the background (…); "
             "? (not readable): a folder could not be read. x deletes a row that is not "
             "kept, after "
             "you confirm with y.")


def disk_lines(item, size):
    """The explain overlay of a disk row."""
    lines = list(item.detail) + ["", "Size: %s%s." % (tui_size(size), (
        " (%d bytes)" % size) if isinstance(size, int) and size >= 1024 else "")]
    if size is UNKNOWN:
        lines.append("Not readable: a folder under it could not be read, or sizing took "
                     "longer than %d seconds." % sources.DIR_SIZE_LIMIT)
    lines.append("Kept: %s." % item.why_not if item.why_not else
                 "Nothing uses it now (checked when the list was made).")
    return lines + ["", CLOSE_TEXT]


def hook_rows(hooks, expanded, width, query=""):
    """The Hooks group of the project view (after the skills outside
    plugins), closed at first; a query keeps the hooks that match and
    opens the group."""
    if not hooks:
        return []
    if query:
        terms = resolve.query_terms(query)
        hooks = [r for r in hooks if _hook_matches(r[0], terms)]
        if not hooks:
            return []
    is_open = bool(query) or HOOKS_KEY in expanded
    rows = [hgroup_row(hooks, width, is_open)]
    if is_open:
        for i, r in enumerate(hooks):
            rows.append({"kind": "hook", "sel": True, "key": "hook:%d" % i, "hook": r,
                         "parent": HOOKS_KEY, "text": hook_row_text(r, width)})
    return rows


def _hook_matches(h, terms):
    return resolve.matches(terms, str(h.event), str(resolve.matcher_text(h)), h.origin,
                           str(resolve.command_text(h)))


def hook_runs_text(fired, avg, where):
    if fired is NA:
        return ("Runs: counted on the row above with the same event and command "
                "(cck cannot tell them apart).")
    if not isinstance(fired, int):
        return RUNS_UNKNOWN
    ms = "" if not isinstance(avg, int) else ", %d ms on average" % avg
    return "Ran %d time%s in %s%s (runs that printed something)." % (
        fired, "" if fired == 1 else "s", where, ms)


def hook_from_text(h, home=None):
    if h.path and os.path.basename(h.path) == "hooks.json":
        return "plugin %s (on here; %s decides)" % (
            h.origin, resolve.LAYER_TEXT.get(h.src, unk(h.src, False) or str(h.src)))
    return "%s (%s)" % (resolve.LAYER_TEXT.get(h.src, str(h.src)), h.origin)


def hook_lines(r, home=None, where="this directory's newest session"):
    """Explain overlay of a hook: the full command as written, where it
    comes from and its runs. Never its output."""
    h, fired, avg, _ = r
    if h.event is UNKNOWN:
        return ["Hooks: unknown. %s could not be read." % (
            short_path(h.path, home) if h.path else h.origin), "", CLOSE_TEXT]
    if h.type == "command":
        cmd = ["Command, as written:", "  " + h.command]
    else:
        cmd = ["A %s hook (no command)." % h.type]
    lines = cmd + ["", "Event: %s. Matcher: %s." % (h.event, h.matcher)]
    if h.cond:
        lines.append("Runs only if: %s." % h.cond)
    lines += ["From: " + hook_from_text(h, home)]
    if h.path:
        lines.append("File: " + short_path(h.path, home))
    lines += ["", hook_runs_text(fired, avg, where), FAILED_UNKNOWN, ""]
    if "${CLAUDE_PLUGIN_ROOT}" in str(h.command):
        lines.append("${CLAUDE_PLUGIN_ROOT} is the plugin's install directory "
                     "(shown as written).")
    lines += ["Hook output is never shown.", "", CLOSE_TEXT]
    return lines


def hooks_overview_lines(rows):
    """e on a Hooks group: one line per hook (program name only)."""
    lines = []
    for h, fired, avg, _ in rows:
        lines.append("  %s  [%s %s]  %s  %s, %s" % (
            hook_label(h), fmt_src(h.src), h.origin, _hook_unk(resolve.command_text(h)),
            fmt_fired(fired, True), fmt_ms(avg)))
    return lines + ["", "Select a hook; e shows its full command. Hook output is "
                    "never shown.", FAILED_UNKNOWN]


# ---------------------------------------------------------------- MCP servers

MCP_KEY = "mcp"   # project view: the key of the MCP servers group in App.expanded
# After o on an MCP server: what running sessions in that folder do (the
# write-back is a guess, not measured; review of round 3).
MCP_RUNNING_TEXT = ("Sessions running in this folder keep the old setting: restart them "
                    "after o. Until then a running session might write its old setting "
                    "back to ~/.claude.json and undo the change (not tested).")
MCP_OFF_TEXT = "off here"   # a server turned off for this folder (disabledMcpServers)
MCP_TEXT = ("MCP servers for this directory: those of the plugins on here, the local, "
            ".mcp.json and user ones, and the claude.ai connectors and others seen in its "
            "newest session. auth: Claude Code flagged a login as needed. e explains a row.")
MCP_STATE_TEXT = {
    "loaded": "Its newest session here loaded it (it sent instructions or listed tools).",
    "pending": "Its newest session here lists it as pending (still connecting, or "
               "waiting for a login).",
    "failed": "Its newest session here lists it as failed to connect.",
    UNKNOWN_SHORT: "Whether its newest session here loaded it is unknown (no record; "
                   "that does not mean it was not loaded).",
}


def mcp_auth_short(auth):
    """'auth' when flagged as needing a login, else the value ('·', 'unk')."""
    return "auth" if auth.startswith("needs auth") else auth


def _tail_cols(width):
    """(start of the uses column, [(column, width)] from uses on) of the
    plugin table: rows under a group put their numbers in these columns."""
    cols = plugin_cols(width)
    names = [c for c, _ in cols]
    i = names.index("uses")
    return lead(width) + sum(w + 1 for _, w in cols[:i]), cols[i:]


def _tail_row(width, span, values, mark=None, depth=0):
    """A row under a group: span (text from the skill name column, nested
    depth levels deeper, with an optional fold mark before it) up to the
    uses column, then values {"uses", "tok", "src"} right-aligned in the
    plugin table's columns (left-aligned in the source column)."""
    ind = skill_indent(width) + 2 * depth
    uses_at, cols = _tail_cols(width)
    pre = " " * (ind - 2) + (mark + " " if mark else "  ")
    text = fit(pre + clean(span), max(0, uses_at - 1)) + " "
    cells = []
    for c, w in cols:
        key = "src" if c in ("src", "source") else c
        v = values.get(key, "")
        cells.append(fit(v, w, "left" if key == "src" else "right"))
    return fit(text + " ".join(cells), width)


def mcp_row_text(r, width, tok=None, is_open=None, off=False):
    """A server row of the project view: name, where it comes from and
    auth up to the uses column; then the tokens of all its tools (uses
    column) and of those loaded at the start (tokens column) from
    /context (tok: McpTokens, or None), and its last-session state in the
    source column ("off here" instead when it is turned off for this
    folder)."""
    name, origin, auth, last = r
    flag = " auth" if mcp_auth_short(auth) == "auth" else ""
    span = "%s  %s%s" % (_hook_unk(name), origin, flag)
    values = {"src": MCP_OFF_TEXT if off is True else last}
    if tok is not None:
        values.update({"uses": resolve.fmt_k(tok.all_tools), "tok": resolve.fmt_k(tok.at_start)})
    mark = None if is_open is None else OPEN_MARK if is_open else CLOSED_MARK
    return _tail_row(width, span, values, mark)


def mcp_head_text(width):
    """The column names over the server rows (when /context is known)."""
    wide = is_wide(width)
    return _tail_row(width, "server  from", {"uses": "all", "tok": "start" if wide else "strt",
                                             "src": "last"})


def mgroup_row(rows, width, is_open):
    mark = OPEN_MARK if is_open else CLOSED_MARK
    return {"kind": "mgroup", "sel": True, "key": MCP_KEY, "mcps": rows,
            "text": fit("%s MCP servers (%d)" % (mark, len(rows)), width)}


def _mcp_matches(r, terms):
    return resolve.matches(terms, str(r[0]), r[1], r[2], r[3])


def mcp_tool_text(tool, width):
    """A tool row under a server: its tokens (uses column), the same in the
    tokens column when it loads at the start, and at start / deferred."""
    name, tokens, on = tool
    wide = is_wide(width)
    values = {"uses": resolve.fmt_k(tokens)}
    if on is True:
        values.update({"tok": resolve.fmt_k(tokens), "src": "at start" if wide else "now"})
    elif on is False:
        values.update({"tok": NA.text, "src": "deferred" if wide else "defr"})
    return _tail_row(width, name, values, depth=1)


def mcp_rows(servers, expanded, width, query="", ctx=None, off=None):
    """The MCP servers group of the project view (after Hooks), closed at
    first; a query keeps the servers that match and opens the group. ctx:
    the directory's ContextStart, if known: a server it lists gets its
    token numbers and opens to its tools. off: the names turned off for
    this folder (sources.disabled_mcp_servers; UNKNOWN when unreadable,
    None when not looked up)."""
    if not servers:
        return []
    if query:
        terms = resolve.query_terms(query)
        servers = [r for r in servers if _mcp_matches(r, terms)]
        if not servers:
            return []
    is_open = bool(query) or MCP_KEY in expanded
    rows = [mgroup_row(servers, width, is_open)]
    known = isinstance(ctx, resolve.ContextStart)
    if is_open:
        if known:
            rows.append({"kind": "note", "sel": False, "text": mcp_head_text(width)})
        for i, r in enumerate(servers):
            tok = resolve.context_server(ctx, r) if known else None
            key = "mcp:%s" % (r[0] if isinstance(r[0], str) else i)
            fold = tok is not None and bool(tok.tools)
            open_ = fold and key in expanded
            switch = resolve.mcp_switch_name(r)
            is_off = None if off is None or switch is None else \
                UNKNOWN if off is UNKNOWN else switch in off
            rows.append({"kind": "mcp", "sel": True, "key": key, "mcp": r, "tok": tok,
                         "ctx": ctx if known else None, "cstate": ctx, "fold": fold,
                         "parent": MCP_KEY, "switch": switch, "off": is_off,
                         "text": mcp_row_text(r, width, tok, open_ if fold else None,
                                              is_off)})
            if open_:
                for t in tok.tools:
                    rows.append({"kind": "mtool", "sel": True, "tool": t, "server": tok,
                                 "parent": key, "text": mcp_tool_text(t, width)})
    return rows


# ---------------------------------------------------------------- context at start

CTX_KEY = "ctxstart"   # project view: the key of the Context at start group
CTX_AGENTS = "Custom agents"
CTX_TEXT = ("What a new session in this directory holds at the start, in tokens, from "
            "Claude Code's own /context (run here in the background: no model call, no "
            "session saved). Deferred tools are loaded when used.")
CTX_KIND_NOTE = {"deferred": "loaded when used", "buffer": "kept free for compaction",
                 "free": "free"}
CTX_ABOUT = [
    "How cck measures it: it runs \"claude -p --no-session-persistence --settings "
    "'{\"disableAllHooks\": true}' /context\" in this directory (about 4 s; no model "
    "call, nothing billed, no session saved). No hooks run, so the total is a little "
    "smaller than in a real session: it leaves out what hooks would add (such as "
    "SessionStart output). Claude Code creates an empty ~/.claude/projects/<dir>/memory "
    "folder; cck removes it again if it did not exist before and is still empty.",
    "",
    "When it runs on its own: \"claude -p\" never asks whether to trust a folder, so "
    "cck measures by itself only where Claude Code trusts the folder (or a folder "
    "above it) or where there are no project settings that could start MCP servers: "
    "no .mcp.json in the folder or a folder above it (Claude Code reads those too) "
    "and no .claude/settings.json or .claude/settings.local.json in the folder. "
    "Elsewhere it shows \"not measured: folder not trusted\"; m measures anyway "
    "after a warning.",
    "",
    "Cached in ~/.cache/cck/context until the settings files, .mcp.json, the MCP "
    "parts of ~/.claude.json, installed plugins, the skill, agent or command "
    "folders, a CLAUDE.md or the claude binary change; r measures again.",
    "",
    "Deferred (loaded when used): at the start only the names of these tools are "
    "in context; a tool's full definition is loaded when Claude searches for it.",
]
CTX_SPLIT_UNKNOWN = ("Which MCP tools load at the start: /context gives only the total "
                     "of the loaded tools and of the deferred ones, and more than one set "
                     "of tools adds up to it, so a server's \"at start\" is unk; its "
                     "\"all tools\" is exact.")


def _ctx_pct(tokens, c):
    return "%.1f%%" % (100.0 * tokens / c.max) if c.max else UNKNOWN_SHORT


def ctx_title(ctx, width=None):
    if ctx is None:
        return "Context at start (measuring…)"
    if ctx is NOT_TRUSTED:
        long = "Context at start (%s)" % NOT_TRUSTED.text
        return long if width is None or dwidth(long) + 2 <= width \
            else "Context at start (not trusted: m)"
    if not isinstance(ctx, resolve.ContextStart):
        return "Context at start (unknown)"
    return "Context at start (%s / %s)" % (resolve.fmt_k(ctx.total), resolve.fmt_k(ctx.max))


def ctx_cat_text(cat, ctx, width, is_open=None):
    name, tokens, kind = cat
    note = CTX_KIND_NOTE.get(kind)
    # The note only when it fits: the name alone still says "(deferred)".
    room = _tail_cols(width)[0] - 1 - skill_indent(width)
    span = "%s: %s" % (name, note) if note and kind != "free" else name
    if dwidth(span) > room:
        span = name
    mark = None if is_open is None else OPEN_MARK if is_open else CLOSED_MARK
    return _tail_row(width, span, {"uses": _ctx_pct(tokens, ctx),
                                   "tok": resolve.fmt_k(tokens)}, mark)


def ctx_agent_text(agent, width):
    return _tail_row(width, agent["name"], {"tok": resolve.fmt_k(agent["tokens"]),
                                            "src": agent["source"]}, depth=1)


def ctx_rows(ctx, expanded, width, query="", trust=None):
    """The Context at start group of the project view (after MCP servers),
    closed at first: one row per /context category, the agents under
    Custom agents. ctx: ContextStart, UNKNOWN, NOT_TRUSTED, or None while
    measuring. trust: sources.context_trust of the directory, if known."""
    if query:
        return []
    known = isinstance(ctx, resolve.ContextStart)
    is_open = known and CTX_KEY in expanded
    mark = OPEN_MARK if is_open else CLOSED_MARK
    rows = [{"kind": "cgroup", "sel": True, "key": CTX_KEY, "ctx": ctx, "fold": known,
             "trust": trust, "text": fit("%s %s" % (mark, ctx_title(ctx, width)), width)}]
    if not is_open:
        return rows
    rows.append({"kind": "note", "sel": False, "text": _tail_row(
        width, "category", {"uses": "%", "tok": "tokens" if is_wide(width) else "tok"})})
    for cat in ctx.categories:
        key = "ccat:" + cat[0]
        fold = cat[0] == CTX_AGENTS and bool(ctx.agents)
        open_ = fold and key in expanded
        rows.append({"kind": "ccat", "sel": True, "key": key, "cat": cat, "ctx": ctx,
                     "fold": fold, "parent": CTX_KEY,
                     "text": ctx_cat_text(cat, ctx, width, open_ if fold else None)})
        if open_:
            for a in ctx.agents:
                rows.append({"kind": "cagent", "sel": True, "agent": a, "ctx": ctx,
                             "parent": key, "text": ctx_agent_text(a, width)})
    return rows


def ctx_when(ctx):
    """'measured 2026-12-08 18:01 (cached)' in local time."""
    t = ctx.measured_at
    when = UNKNOWN_SHORT
    if isinstance(t, str):
        try:
            dt = datetime.datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=datetime.timezone.utc).astimezone()
            when = dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    return "measured %s%s" % (when, " (cached)" if ctx.cached else "")


def untrusted_lines(trust, home=None):
    """Why /context did not run on its own here, and how to measure."""
    files = [short_path(f, home) if home else f for f in (trust or {}).get("settings", [])]
    lines = ["Context at start: not measured: folder not trusted.", "",
             "This folder has project settings%s, and Claude Code has not trusted it or "
             "a folder above it (the trust question when you first start claude there). "
             "\"claude -p\" does not ask that question, so running /context here could "
             "start the MCP servers these files name. Hooks stay off either way." % (
                 " (%s)" % ", ".join(files) if files else ""), "",
             "To measure: start claude in this folder once and accept the trust question "
             "(cck then measures by itself), or press m, read the warning and press y to "
             "measure anyway (CLI: cck context-start --allow-untrusted)."]
    return lines


def ctx_overview_lines(ctx, trust=None, home=None):
    """e on the Context at start group (and the end of the other e pages
    of its rows)."""
    if ctx is NOT_TRUSTED:
        return untrusted_lines(trust, home) + [""] + CTX_ABOUT
    if ctx is None:
        return ["Context at start: Claude Code's /context is still running in this "
                "directory.", ""] + CTX_ABOUT
    if not isinstance(ctx, resolve.ContextStart):
        return ["Context at start: unknown. Claude Code's /context failed, timed out or "
                "printed nothing cck can read; r tries again.", ""] + CTX_ABOUT
    k = resolve.fmt_k
    lines = ["A new session here starts with %s of %s tokens in context (%s, %s)%s." % (
        k(ctx.total), k(ctx.max), ctx.model or "model unknown", ctx_when(ctx),
        "" if ctx.exact else "; numbers rounded by /context" ), ""]
    nw = max(len(n) for n, _, _ in ctx.categories)
    for name, tokens, kind in ctx.categories:
        lines.append(("  %s  %6s  %6s  %s" % (fit(name, nw), k(tokens), _ctx_pct(tokens, ctx),
                                             CTX_KIND_NOTE.get(kind, ""))).rstrip())
    if ctx.servers or ctx.not_listed:
        lines += ["", "MCP servers (at start / all tools):"]
        for m in ctx.servers:
            lines.append("  %s  %s / %s  (%d tools)" % (clean(m.name), k(m.at_start),
                                                        k(m.all_tools), len(m.tools)))
        for name, status in ctx.not_listed:
            lines.append("  %s  no tools in /context (%s when it ran)" % (clean(name), status))
        if not ctx.split_known:
            lines += ["", CTX_SPLIT_UNKNOWN]
    if ctx.skipped:
        lines += ["", "%d row%s of /context could not be read and are left out." % (
            ctx.skipped, "" if ctx.skipped == 1 else "s")]
    return lines + [""] + CTX_ABOUT


def ctx_cat_panel(cat, ctx, width):
    name, tokens, kind = cat
    k = resolve.fmt_k
    head = [name, "%s tokens" % k(tokens), "%s of %s" % (_ctx_pct(tokens, ctx), k(ctx.max))]
    if kind == "deferred":
        key = ["loaded when used: at the start only their names are in context",
               "loaded when used"]
    elif kind == "buffer":
        key = ["kept free so Claude Code can compact the conversation",
               "kept free for compaction"]
    elif kind == "free":
        key = ["room left for the conversation", "free"]
    elif name == resolve.CTX_LOADED and not ctx.split_known:
        key = ["MCP tools loaded at the start; which ones is not known (e)",
               "loaded at the start"]
    elif name == CTX_AGENTS:
        key = ["the agent list, in context from the start (enter lists them)",
               "in context from the start"]
    else:
        key = ["in context from the start of every new session here",
               "in context from the start"]
    return panel_lines(head, key, [["from /context, " + ctx_when(ctx), "/context"],
                                   ["e explains"]], width)


def _settings_name(path):
    """.mcp.json, .claude/settings.json, ... of a project settings path."""
    up, name = os.path.split(path)
    return ".claude/" + name if os.path.basename(up) == ".claude" else name


def ctx_group_panel(ctx, width, trust=None):
    k = resolve.fmt_k
    auto = trust is None or trust.get("auto")
    if ctx is NOT_TRUSTED:
        files = list(dict.fromkeys(_settings_name(f) for f in (trust or {}).get("settings", [])))
        found = ["project settings: " + ", ".join(files)]
        if len(files) > 1:
            found.append("project settings: %s and %d more" % (files[0], len(files) - 1))
        return panel_lines(
            ["Context at start", NOT_TRUSTED.text],
            ["m measures anyway (it warns first): MCP servers here may start",
             "m measures anyway (warns first)", "m: measure"],
            [found + ["project settings"] if files else ["project settings found"],
             ["e explains"]], width, warn=True)
    if ctx is None:
        return panel_lines(["Context at start", "measuring…"], [
            "Claude Code's /context is running in this directory (no model call)",
            "/context is running"], [], width)
    if not isinstance(ctx, resolve.ContextStart):
        return panel_lines(["Context at start", "unknown"], [
            "/context failed or printed nothing cck can read; r tries again",
            "/context failed; r tries again"], [], width, warn=True)
    used = sorted((c for c in ctx.categories if c[2] == "used"), key=lambda c: -c[1])
    top = ", ".join("%s %s" % (n, k(t)) for n, t, _ in used[:3])
    pct = "%d%%" % round(100.0 * ctx.total / ctx.max) if ctx.max else UNKNOWN_SHORT
    return panel_lines(["Context at start", "%s / %s tokens" % (k(ctx.total), k(ctx.max)),
                        pct],
                       ["most of it: " + top, "most: " + ", ".join(n for n, _, _ in used[:2])],
                       [[ctx_when(ctx), "/context"],
                        ["r measures again" if auto else "m measures again"],
                        ["e explains"]], width)


def mcp_tool_panel(tool, server, width):
    name, tokens, on = tool
    k = resolve.fmt_k
    if on is True:
        key = ["loaded at the start: its full definition is in context",
               "loaded at the start"]
    elif on is False:
        key = ["deferred: only its name is in context until Claude searches for it",
               "deferred: loaded when used"]
    else:
        key = ["whether it loads at the start is unknown (e)", "at start unknown"]
    return panel_lines([name, clean(server.name), "%s tokens" % k(tokens)], key,
                       [["from /context"]], width)


def ctx_agent_panel(agent, ctx, width):
    return panel_lines([agent["name"], agent["source"], "%s tokens" % resolve.fmt_k(
        agent["tokens"])], ["its entry in the agent list, in context from the start",
                            "in context from the start"],
                       [["from /context, " + ctx_when(ctx), "/context"]], width)


def mcp_ctx_lines(tok, ctx):
    """The /context part of a server's e page."""
    k = resolve.fmt_k
    if tok is None:
        return ["Tokens: /context lists no tools of it (it was not connected when "
                "/context ran, or has no tools).", ""]
    lines = ["Tokens (/context, %s): %s at the start, %s with all %d tools." % (
        ctx_when(ctx), k(tok.at_start), k(tok.all_tools), len(tok.tools))]
    if tok.at_start is UNKNOWN:
        lines.append(CTX_SPLIT_UNKNOWN)
    lines.append("")
    for name, tokens, on in tok.tools:
        lines.append("  %s  %s%s" % (clean(name), k(tokens), {True: "  at start",
                                                               False: "  deferred"}.get(on, "")))
    return lines + [""]


def ctx_overlay(row):
    """e on a row of the Context at start group or an MCP tool row."""
    kind = row["kind"]
    ctx = row.get("ctx")
    if kind == "mtool":
        name, tokens, on = row["tool"]
        server = row["server"]
        state = {True: "It loads at the start: its full definition is in context.",
                 False: "It is deferred: only its name is in context at the start; its "
                        "definition is loaded when Claude searches for it."}.get(
            on, CTX_SPLIT_UNKNOWN)
        return ("explain MCP tool " + clean(name), [
            "%s, a tool of %s: %s tokens (/context)." % (clean(name), clean(server.name),
                                                        resolve.fmt_k(tokens)), "", state,
            "", CLOSE_TEXT])
    if kind == "cagent":
        a = row["agent"]
        return ("explain agent " + clean(a["name"]), [
            "%s (%s): %s tokens, its entry in the agent list a new session here holds "
            "at the start (/context)." % (clean(a["name"]), a["source"],
                                          resolve.fmt_k(a["tokens"])), "",
            "The agent's own prompt is loaded only when it runs.", "", CLOSE_TEXT])
    lines = [CTX_TEXT, ""]
    if kind == "ccat":
        name, tokens, ck = row["cat"]
        lines = ["%s: %s tokens, %s of the context window. %s" % (
            name, resolve.fmt_k(tokens), _ctx_pct(tokens, ctx), CTX_CAT_TEXT.get(
                name, CTX_KIND_TEXT.get(ck, ""))), ""]
    if kind == "cgroup" and ctx is NOT_TRUSTED:
        lines = []
    return ("explain context at start", lines + ctx_overview_lines(
        ctx, row.get("trust"), sources.home()) + ["", CLOSE_TEXT])


CTX_CAT_TEXT = {
    "System prompt": "Claude Code's own instructions.",
    "System tools": "Claude Code's tools loaded at the start (Read, Edit, Bash, ...).",
    "System tools (deferred)": "Claude Code's tools that are loaded only when used.",
    "MCP tools": "The MCP tools loaded at the start.",
    "MCP tools (deferred)": "MCP tools loaded only when used: at the start only their "
                            "names are in context.",
    "MCP server instructions": "What the MCP servers tell Claude about themselves "
                               "(cck never shows the text).",
    "Custom agents": "The list of agents Claude can start (their descriptions).",
    "Skills": "The skill listing: each skill's name and description.",
    "Messages": "What a new session holds as messages at the start (reminders, "
                "attachments).",
    "Memory files": "CLAUDE.md files (cck never shows the text).",
    "Free space": "Room left for the conversation.",
    "Autocompact buffer": "Kept free so Claude Code can compact the conversation.",
}
CTX_KIND_TEXT = {"deferred": "Loaded only when used.", "used": "In context from the start.",
                 "free": "Room left.", "buffer": "Kept free."}


def plugin_ctx_lines(st):
    """The /context lines of a plugin's e page."""
    c = st.context
    k = resolve.fmt_k
    parts = ["skills %s" % k(c["skills"]), "agents %s" % k(c["agents"])]
    if c["mcp_all"] or st.plugin.mcp_servers:
        parts.append("MCP tools %s at the start of %s" % (k(c["mcp_start"]), k(c["mcp_all"])))
    lines = ["Tokens at the start (Claude Code's /context in this directory): %s; "
             "total %s." % (", ".join(parts), k(c["start"]))]
    if st.plugin.mcp_servers:
        if c["start"] is UNKNOWN:
            lines.append("The tokens column shows at most %s (all its MCP tools loaded): %s"
                         % (k(getattr(st, "tokens_max", None)), CTX_SPLIT_UNKNOWN))
        else:
            lines.append("The tokens column shows this number: \"claude plugin details\" "
                         "cannot count MCP tools.")
    else:
        lines.append("The tokens column keeps \"claude plugin details\" (%s), which also "
                     "covers plugins that are off; /context counts only what loads here, "
                     "and estimates differently." % fmt_tokens(st.tokens))
    return lines


def skill_ctx_line(ctx, skill):
    if ctx is None:
        return "Tokens: /context is still measuring this directory."
    if ctx is NOT_TRUSTED:
        return ("Tokens: not measured: folder not trusted (Context at start says why; "
                "m measures anyway).")
    if not isinstance(ctx, resolve.ContextStart):
        return "Tokens: unknown (/context failed)."
    tok = resolve.context_skill_tokens(ctx, skill)
    if tok is None:
        return ("Tokens: /context does not list it in this directory (not loaded here, "
                "or listed under another name).")
    return ("Tokens: %s, its entry in the skill listing at the start (/context); the "
            "skill's full text loads only when it runs." % resolve.fmt_k(tok))


def row_panel(row, width, measured=True):
    """The bottom panel [(text, role)] of a project-view row, in the head /
    key point / facts form of project_panel; None for a row without one of
    its own (a section or note row: the project panel is shown). measured:
    whether /context runs for this view (Loader(context=True))."""
    kind = row["kind"]
    if kind == "cgroup":
        return ctx_group_panel(row["ctx"], width, row.get("trust"))
    if kind == "ccat":
        return ctx_cat_panel(row["cat"], row["ctx"], width)
    if kind == "cagent":
        return ctx_agent_panel(row["agent"], row["ctx"], width)
    if kind == "mtool":
        return mcp_tool_panel(row["tool"], row["server"], width)
    if kind == "mcp":
        return mcp_panel(row["mcp"], row.get("tok"), row.get("cstate"), width, measured,
                         row.get("off"))
    if kind == "mgroup":
        return mgroup_panel(row["mcps"], width)
    if kind == "plugin":
        return plugin_panel(row["state"], width)
    if kind == "skill":
        return skill_panel(row["skill"], row["state"], row.get("ctx"), width)
    if kind == "group":
        return group_panel(row, width)
    if kind == "hgroup":
        return hgroup_panel(row["hooks"], width)
    if kind == "hook":
        return hook_panel(row["hook"], width)
    return None


def _short_forms(text):
    """text (whitespace collapsed), then shorter forms of it made of whole
    leading sentences or clauses, longest first."""
    text = " ".join(str(text).split())
    out = []
    for sep in (". ", " — ", " - ", "; ", ": ", " (", ", "):
        i = text.find(sep)
        if i > 0:
            out.append(text[:i].rstrip(".,;: "))
    return [text] + sorted(dict.fromkeys(t for t in out if t and t != text),
                           key=lambda t: -dwidth(t))


def _word_cut(text, width):
    """text cut at a word to fit width, ending in "…" (the last resort for
    a description; e shows it in full)."""
    if dwidth(text) <= width:
        return text
    out = fit(text, width).rstrip()[:-1]
    if " " in out:
        out = out[:out.rindex(" ")]
    return out.rstrip(".,;: ") + "…"


def _description_key(desc, width):
    forms = _short_forms(desc)
    return forms + [_word_cut(forms[-1], width)]


_READONLY_KIND = {True: "built-in plugin", False: "synced plugin"}


def plugin_state_key(st):
    """(alternatives of the key point, needs doing) for a plugin: what
    decides its state here."""
    p = st.plugin
    layer = lambda src: resolve.LAYER_TEXT.get(src, unk(src, False) or str(src))
    if p.installed is False:
        if st.configured is UNKNOWN or st.src is UNKNOWN:
            return ["named in settings but not installed; its setting is unknown",
                    "not installed"], True
        return ["%s in %s, but not installed" % (resolve._onoff(st.configured),
                                                 layer(st.src)), "not installed"], True
    if resolve._is_readonly(p):
        kind = _READONLY_KIND[resolve._is_builtin(p)]
        eff = resolve._onoff(st.effective)
        if st.src in (LAYER_BUILTIN, LAYER_ACCOUNT):
            return ["%s, %s: no settings file names it" % (kind, eff), "%s, %s" % (
                kind, eff)], st.effective is UNKNOWN
        if st.src is UNKNOWN:
            return ["%s, %s; which settings file decides is unknown" % (kind, eff),
                    "%s, %s (decided by unk)" % (kind, eff)], True
        return ["%s, %s here by %s" % (kind, eff, layer(st.src)), "%s, %s here" % (
            kind, eff)], False
    if st.mark is UNKNOWN or st.src is UNKNOWN:
        return ["state unknown: a settings file could not be read", "state unknown"], True
    user = st.layers[0].value if st.layers else None
    src = layer(st.src)
    if user is None and st.src == LAYER_USER:
        text = "%s: no settings file names it (plugin list's flag)" % resolve._onoff(
            st.effective)
    elif st.mark == MARK_GLOBAL and st.src == LAYER_USER:
        text = "on in user settings, on here"
    elif st.mark == MARK_OFF and st.src == LAYER_USER:
        text = "off in user settings"
    elif st.mark == MARK_OFF_HERE:
        text = "on in user settings, turned off here by %s" % src
    elif st.mark == MARK_PROJECT:
        text = "off in user settings, turned on here by %s" % src
    else:
        text = "%s here, decided by %s" % (resolve._onoff(st.effective), src)
    return [text, word_mark(st.mark)], False


def plugin_panel(st, width):
    """The bottom panel of a plugin row: its name, marketplace and MCP
    servers; what decides its state ("! " when it is not installed or
    unknown); an update, then what it does."""
    p = st.plugin
    head = [p.name]
    if resolve._is_builtin(p):
        head.append("built-in")
    elif resolve._is_synced(p):
        head.append("synced from your account")
    elif p.marketplace:
        head.append(p.marketplace)
    if p.mcp_servers:
        head.append("MCP: " + ", ".join(p.mcp_servers))
    key, warn = plugin_state_key(st)
    facts = []
    if p.installed is True:
        latest = fmt_version(p.latest)
        if p.latest_status == LATEST_OUTDATED:
            facts.append(["%s available (update with /plugin)" % latest,
                          "%s available" % latest] if latest != UNKNOWN_SHORT
                         else ["update available (/plugin)", "update available"])
        elif p.latest_status == LATEST_DIFFERENT:
            facts.append(["marketplace has %s" % latest])
    if p.description:
        facts.append(_short_forms(p.description))
    return panel_lines(head, key, facts, width, warn=warn)


def skill_panel(s, st, ctx, width):
    """The bottom panel of a skill row: its name, owner and tokens; the
    status that matters ("! " when skillOverrides is ignored, it is
    shadowed or its state is unknown), else what it does."""
    owner = st.plugin.name if st is not None else _group_title(s.source)
    tok = _ctx_skill(ctx, s)
    head = [s.short if ":" in s.name else s.name, owner] + (
        ["%s tokens" % resolve.fmt_k(tok)] if tok is not None else [])
    desc = row_description({"kind": "skill", "skill": s, "state": st})
    key, warn = None, False
    facts = []
    for label, value in resolve.skill_label_parts(s):
        if label == resolve.LABEL_IGNORED:
            k, w = ["skillOverrides %r has no effect on plugin skills" % value,
                    "skillOverrides ignored"], True
        elif label == resolve.LABEL_BUNDLED_UNKNOWN:
            k, w = ["whether it loads is unknown (disableBundledSkills unreadable)",
                    "load state unknown"], True
        elif label == resolve.LABEL_BUNDLED_OFF:
            k, w = ["off: disableBundledSkills is true in %s" % resolve.LAYER_TEXT.get(
                value, value), "off (disableBundledSkills)"], False
        elif label == resolve.LABEL_OVERRIDE:
            k, w = ["skillOverrides: %s" % value], False
        elif label == resolve.LABEL_SHADOWED:
            k, w = ["not loaded: a %s of the same name takes precedence" %
                    resolve.shadow_text(value), "shadowed: not loaded"], True
        else:   # seen in
            k, w = ["seen in %s" % resolve.seen_text(value)], False
        if key is None:
            key, warn = k, w
        else:
            facts.append(k)
    if key is None:
        key = _description_key(desc, width) if desc else ["no description"]
    elif desc:
        facts.append(_short_forms(desc))
    facts.insert(0, [resolve._uses(s.usage)])
    return panel_lines(head, key, facts, width, warn=warn)


GROUP_KEY = {
    LAYER_SKILLS: ["~/.claude/skills: not plugins, they load in every directory",
                   "load in every directory"],
    LAYER_PROJECT_SKILLS: [".claude/skills here: they load only in this directory",
                           "load only here"],
    LAYER_USER_COMMANDS: ["~/.claude/commands/*.md: load as skills in every directory",
                          "load in every directory"],
    LAYER_PROJECT_COMMANDS: [".claude/commands/*.md here: load as skills only here",
                             "load only here"],
    LAYER_ACCOUNT: ["synced from your claude.ai account: they load in every directory",
                    "synced from your account"],
    LAYER_BUNDLED: ["compiled into Claude Code; disableBundledSkills turns them all off",
                    "compiled into Claude Code"],
}


def group_panel(row, width):
    src = row["key"][len("group:"):]
    skills = row.get("skills")
    title = _group_title(src)
    if skills is UNKNOWN:
        return panel_lines([title, "unknown"], [
            "the directory could not be read: its skills are unknown",
            "unreadable"], [], width, warn=True)
    skills = skills or []
    names = ", ".join(s.short if ":" in s.name else s.name for s in skills)
    return panel_lines([title, _plural(len(skills), "skill")],
                       GROUP_KEY.get(src, GROUP_KEY[LAYER_SKILLS]), [[names]], width)


def _counts(items):
    """'2 from settings.json, 1 from superpowers' style counts, in order."""
    seen = {}
    for x in items:
        seen[x] = seen.get(x, 0) + 1
    return seen


def hgroup_panel(rows, width, session=False):
    """The Hooks group: where its hooks come from. session: the group of a
    session tree (runs counted in that session)."""
    bad = [r[0].origin for r in rows if r[0].event is UNKNOWN]
    head = ["Hooks", _plural(len(rows), "hook")]
    if bad:
        return panel_lines(head, ["%s could not be read: its hooks are unknown" %
                                  ", ".join(bad), "a hooks file is unreadable"],
                           [], width, warn=True)
    by = _counts(r[0].origin for r in rows)
    key = [", ".join("%d from %s" % (n, o) for o, n in by.items()),
           "from " + ", ".join(by)]
    fired = (["runs counted in this session", "runs: this session"] if session else
             ["fired counts this directory's newest session", "fired: newest session"])
    return panel_lines(head, key, [fired, ["e shows a command"]], width)


def hook_panel(r, width, session=False):
    """A hook row; session: a row of a session tree."""
    h, fired, avg, _ = r
    if h.event is UNKNOWN:
        return panel_lines(["Hooks", h.origin], [
            "the file could not be read: its hooks are unknown", "unreadable"],
            [], width, warn=True)
    head = [hook_label(h), "from " + h.origin]
    if h.type == "command":
        key = ["runs " + _hook_unk(resolve.command_text(h))]
    else:
        key = ["a %s hook" % h.type]
    if fired is NA:
        runs = ["runs counted on the row above (same event and command)",
                "runs: on the row above"]
    elif isinstance(fired, int):
        ms = ", %d ms on average" % avg if isinstance(avg, int) else ""
        where = "this session" if session else "the newest session here"
        runs = ["ran %s in %s%s" % (_plural(fired, "time"), where, ms), "ran %dx" % fired]
    else:
        runs = ["runs unknown (recorded only when it prints)", "runs unknown"]
    facts = [runs]
    if h.cond:
        facts.append(["only if " + str(h.cond)])
    facts.append(["e shows the full command", "e: full command"])
    return panel_lines(head, key, facts, width)


MCP_LAST_TEXT = {
    "loaded": "loaded in its newest session here",
    "pending": "pending in its newest session here (connecting or waiting for a login)",
    "failed": "failed to connect in its newest session here",
}
MCP_LAST_UNKNOWN = "not recorded in its newest session here"


def mcp_issues(r):
    """[(long, short)] of what needs doing about a server: unreadable,
    flagged as needing a login, failed to connect, not approved."""
    name, origin, auth, last = r
    if name is UNKNOWN:
        return [("%s could not be read" % origin, "unreadable")]
    out = []
    if mcp_auth_short(auth) == "auth":
        out.append(("needs a login (%s)" % auth[len("needs auth ("):-1], "needs a login"))
    if last == "failed":
        out.append(("failed to connect last session", "failed"))
    if origin.endswith("not approved"):
        out.append(("not approved: Claude Code asks before using it", "not approved"))
    return out


def mcp_panel(r, tok, ctx, width, measured=True, off=None):
    """The bottom panel of a server row: its name and origin; what needs
    doing ("! "), else its tokens from /context, else its last-session
    state; the rest as facts. off True: turned off for this folder, which
    is then the key point (issues of an unused server do not matter)."""
    name, origin, auth, last = r
    k = resolve.fmt_k
    head = [_hook_unk(name), origin]
    if off is True:
        lastt = MCP_LAST_TEXT.get(last, MCP_LAST_UNKNOWN)
        return panel_lines(head, [
            "turned off for this folder only (in ~/.claude.json); o turns it back on",
            "off for this folder only; o turns it on", "off here; o: on"],
            [["new sessions here start without it", "not in new sessions"], [lastt]],
            width)
    issues = mcp_issues(r)
    if isinstance(ctx, resolve.ContextStart):
        if tok is None:
            tokens = ["/context lists no tools of it (not connected when it ran, or none)",
                      "no tools in /context"]
        elif tok.at_start is UNKNOWN:
            tokens = ["%s tokens with all %d tools; how many load at the start is not "
                      "known (/context did not split them by server)" % (
                          k(tok.all_tools), len(tok.tools)),
                      "%s tokens with all %d tools; at the start: not split by /context" % (
                          k(tok.all_tools), len(tok.tools)),
                      "%s with all tools" % k(tok.all_tools)]
        else:
            tokens = ["%s tokens at the start, %s with all %d tools" % (
                k(tok.at_start), k(tok.all_tools), len(tok.tools)),
                "%s at start, %s all tools" % (k(tok.at_start), k(tok.all_tools))]
    elif not measured:
        tokens = None
    elif ctx is NOT_TRUSTED:
        tokens = ["tokens not measured: folder not trusted (m measures anyway)",
                  "tokens not measured: folder not trusted", "not measured: not trusted"]
    elif ctx is None:
        tokens = ["tokens: /context is measuring…", "measuring…"]
    else:
        tokens = ["tokens unknown (/context failed)", "tokens unknown"]
    lastt = MCP_LAST_TEXT.get(last, MCP_LAST_UNKNOWN)
    facts = []
    if issues:
        key = ["; ".join(a for a, _ in issues), ", ".join(b for _, b in issues)]
        if tokens:
            facts.append(tokens)
        if last != "failed":
            facts.append([lastt])
    elif tokens and isinstance(ctx, resolve.ContextStart):
        key = tokens
        facts.append([lastt])
    else:
        key = [lastt, {"loaded": "loaded", "pending": "pending"}.get(last, "not recorded")]
        if tokens:
            facts.append(tokens)
    if name is not UNKNOWN and tok is not None and tok.tools:
        facts.append(["enter lists its tools", "enter: tools"])
    return panel_lines(head, key, facts, width, warn=bool(issues))


def mgroup_panel(rows, width):
    head = ["MCP servers", _plural(len(rows), "server")]
    bad = [(r, mcp_issues(r)) for r in rows]
    bad = [(r, i) for r, i in bad if i]
    states = _counts({"loaded": "loaded", "pending": "pending", "failed": "failed"}.get(
        r[3], "not recorded") for r in rows)
    count = ", ".join("%d %s" % (states[s], s) for s in ("loaded", "pending", "failed",
                                                         "not recorded") if s in states)
    facts = []
    if bad:
        name = lambda r: _hook_unk(r[0])
        key = ["; ".join("%s %s" % (name(r), ", ".join(b for _, b in i)) for r, i in bad),
               "%s need%s attention" % (", ".join(name(r) for r, _ in bad),
                                         "s" if len(bad) == 1 else ""),
               "%s need attention" % _plural(len(bad), "server")]
        facts.append(["newest session: " + count, count])
    else:
        key = ["newest session: " + count, count]
    facts.append(["e explains a server", "e explains"])
    return panel_lines(head, key, facts, width, warn=bool(bad))


def mcp_auth_text(auth):
    if auth.startswith("needs auth"):
        return ("Auth: Claude Code's own cache flagged it as needing a login (%s); "
                "whether it still does is unknown." % auth[len("needs auth ("):-1])
    if auth == UNKNOWN_SHORT:
        return "Auth: unknown (~/.claude/mcp-needs-auth-cache.json could not be read)."
    return "Auth: not flagged as needing a login."


def mcp_item_text(r):
    """The bottom panel for a server row."""
    name, origin, auth, last = r
    if name is UNKNOWN:
        return "MCP servers of %s: unknown (the file could not be read)." % origin
    where = ("seen only in the newest session" if origin == resolve.MCP_SESSION_ONLY
             else "from " + origin)
    return "%s, %s. %s e explains it." % (name, where, mcp_auth_text(auth))


def mcp_account_steps(name):
    """How to turn a claude.ai connector off in every folder: that is a
    setting of the claude.ai account, which cck never changes."""
    short = name[len("claude.ai "):] if name.startswith("claude.ai ") else name
    return wrap("To turn it off in every folder, change your claude.ai account (cck "
                "does not do this):", 70) + [
        "  1. Open %s in a browser." % mcpswitch.CONNECTORS_URL,
        "  2. Find %s and click \"Disconnect\"." % short,
    ] + wrap("This also removes it from claude.ai and the Claude apps. (cck has not "
             "opened this page; its wording may differ.)", 70)


def mcp_lines(r, off=None):
    """Explain overlay of a server row. Never its instructions."""
    name, origin, auth, last = r
    if name is UNKNOWN:
        return ["MCP servers: unknown. %s could not be read." % origin, "", CLOSE_TEXT]
    lines = ["MCP server %s" % name, "", "From: %s." % origin]
    if origin.endswith("not approved"):
        lines.append("Its .mcp.json entry is in neither enabledMcpjsonServers nor "
                     "disabledMcpjsonServers: Claude Code asks before using it.")
    if origin == resolve.MCP_CONNECTOR:
        lines.append("A claude.ai connector of the account; only a transcript or "
                     "Claude Code's /context names it on this machine.")
    if origin == resolve.MCP_SESSION_ONLY:
        lines.append("Known only from the session (built into Claude Code, or a server "
                     "no file here names).")
    if off is True:
        lines += ["", "Turned off for this folder only (disabledMcpServers in "
                  "~/.claude.json, the list /mcp \"Disable in this project\" uses); "
                  "o turns it back on."]
    elif off is False:
        lines += ["", "o turns it off for this folder only (disabledMcpServers in "
                  "~/.claude.json), after showing what changes."]
    if off is True or off is False:
        lines += [MCP_RUNNING_TEXT]
    if origin == resolve.MCP_CONNECTOR:
        lines += [""] + mcp_account_steps(name)
    lines += ["", mcp_auth_text(auth), "", "Last session: %s. %s" % (
        "unknown" if last == UNKNOWN_SHORT else last, MCP_STATE_TEXT.get(
        last, "")), "", "Its instructions are never shown; cck never reads "
        ".credentials.json.", "", CLOSE_TEXT]
    return lines


def mcp_overview_lines(rows):
    """e on the MCP servers group: one line per server."""
    lines = ["  %s  [%s]  %s  %s" % (_hook_unk(n), o, a, s) for n, o, a, s in rows]
    return lines + ["", "Select a server; e explains it."]


def hooks_node(rows):
    """The Hooks group of a session tree (hook_table rows), or None."""
    if not isinstance(rows, list) or not rows:
        return None
    kids = [TreeNode(key="hook:%d" % i, kind="hook", title=hook_label(r[0]),
                     short=r[0].origin, src=r[0].src, hook=r) for i, r in enumerate(rows)]
    return TreeNode(key="group:hooks", kind="group", title="Hooks (%d)" % len(rows),
                    children=kids)


def context_node(rows, home=None):
    """The Context group of a session tree (context_table rows): None
    without rows; 'Context (unknown)' with no children when the transcript
    cannot be read."""
    if rows is UNKNOWN:
        return TreeNode(key="group:context", kind="group", title="Context (unknown)")
    if not isinstance(rows, list) or not rows:
        return None
    kids = [TreeNode(key="ctx:%d" % i, kind="ctx", title=r[0], short=context_source(r, home),
                     context=r) for i, r in enumerate(rows)]
    return TreeNode(key="group:context", kind="group", title="Context", children=kids)


def context_size(rows):
    """'33.1k' characters of context_table rows ('+2 more' unknown sizes)."""
    total, unknown = resolve.context_total(rows)
    return fmt_chars(total) + (" +%d more" % unknown if unknown else "")


def context_source(row, home=None):
    kind, src, _, _ = row
    if kind == "CLAUDE.md" and isinstance(src, str):
        return short_path(src, home)
    return unk(src) or src


def context_why(row):
    """The state of a context row in a word: 'changed' (a CLAUDE.md whose
    length differs now: the bottom panel says how), 'no file' (gone or
    unreadable now) or ''."""
    kind, _, _, now = row
    if kind != "CLAUDE.md":
        return ""
    if now is UNKNOWN:
        return "no file"
    return "changed" if resolve.context_changed(row) else ""


def context_text(row, home=None):
    """One sentence about a context row (bottom panel)."""
    kind, src, chars, now = row
    size = "%s characters" % ("{:,}".format(chars) if isinstance(chars, int) else "unknown")
    if kind == "CLAUDE.md":
        where = context_source(row, home)
        if now is UNKNOWN:
            tail = "the file is gone or cannot be read now."
        elif resolve.context_changed(row):
            tail = ("the file now has %s: changed since the session started (the "
                    "session still has the version from its start; a new session reads "
                    "the new text)." % "{:,}".format(now))
        else:
            tail = "the file now has the same length."
        return "%s: %s in this session; %s" % (where, size, tail)
    what = {"skills": "The skill listing", "MCP": "MCP server instructions",
            "agents": "Agent descriptions"}.get(kind, kind)
    return "%s (%s): %s in this session." % (what, unk(src) or src, size)


def context_lines(rows, home=None):
    """e on the Context group, or on one of its rows."""
    lines = [SESSION_GROUP_TEXT["group:context"], ""]
    if rows is UNKNOWN:
        return lines + ["The transcript could not be read: sizes unknown."]
    for r in rows:
        why = context_why(r)
        if why == "changed":
            why = "changed: the file now has %s characters" % fmt_chars(r[3])
        elif why == "no file":
            why = "the file is gone or unreadable now"
        lines.append("  %-9s %8s  %s%s" % (r[0], fmt_chars(r[2]) if isinstance(r[2], int)
                                          else "unknown", context_source(r, home),
                                          "  (%s)" % why if why else ""))
    lines += ["  %-9s %8s" % ("total", context_size(rows)), "",
        "CLAUDE.md: the files of the last instructions record (sent again after a "
        "compaction). Sizes are characters of text, not a token count."]
    return lines


def node_lines(node, home=None):
    """Explain overlay of a session tree node that is not a plugin: what
    the group is, its counts, and every row below it that needs attention
    with its full reason."""
    if node.key == "group:hooks":
        return [SESSION_GROUP_TEXT[node.key], ""] + hooks_overview_lines(
            [c.hook for c in node.children])
    if node.key == "group:context":
        return context_lines([c.context for c in node.children]
                             if node.children else UNKNOWN, home)
    text = SESSION_GROUP_TEXT.get(node.key) or GROUP_TEXT.get(node.src, node.description)
    title = short_path(node.title, home) if node.kind == "dir" else node.title
    lines = [title, text or ""]
    if node.key != "group:attention":
        lines += ["", "loaded %s expected (n/c included)" % resolve.count_text(
            node).replace("/", " of ")]
    leaves = [x for x in resolve._leaves(node.children) if x.diff]
    if leaves:
        lines += ["", "Needs attention:"]
    for x in leaves:
        lines.append("  %s %s [%s]: %s" % (x.diff, x.title, fmt_src(x.src), x.reason))
    return lines


def plugin_facts(st):
    """The plugin table's numbers in a sentence (detail panel)."""
    p = st.plugin
    parts = []
    ver = fmt_version(p.version)
    if p.installed is not False and ver not in (UNKNOWN_SHORT, NA.text):
        latest = fmt_version(p.latest)
        if p.latest_status == LATEST_OUTDATED:
            parts.append("Version %s; %s is available (update with /plugin)." % (ver, latest))
        elif latest not in (UNKNOWN_SHORT, NA.text):
            parts.append("Version %s, the newest." % ver if latest == ver
                         else "Version %s (marketplace: %s)." % (ver, latest))
        else:
            parts.append("Version %s." % ver)
    c = getattr(st.usage, "count", UNKNOWN)
    if isinstance(c, int):
        parts.append("Used %d time%s." % (c, "" if c == 1 else "s"))
    t = st.tokens
    if isinstance(t, int) and t > 0:
        parts.append("Adds about %s tokens to every session." % fmt_tokens(t))
    elif t is NA or t == 0:
        parts.append("Adds no tokens to sessions.")
    return " ".join(parts)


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
    so the name keeps its width; the switch mark in the second."""
    text = plugin_row_text(st, width)
    if text.startswith("  "):   # lead(): the fold mark, then the switch mark
        text = (" " if is_open is None else OPEN_MARK if is_open else CLOSED_MARK) \
            + switch_mark(plugin_switch(st)) + text[2:]
    return {"kind": "plugin", "sel": True, "key": st.plugin.id, "state": st,
            "text": text}


def _skill_row(skill, width, st, ctx=None):
    off = skill.off_by
    if st is not None:
        src = st.src
    elif off is UNKNOWN:
        src = UNKNOWN
    else:
        src = off or skill.source
    return {"kind": "skill", "sel": True, "skill": skill, "state": st, "ctx": ctx,
            "parent": st.plugin.id if st is not None else "group:" + skill.source,
            "text": skill_row_text(skill, width, src, _ctx_skill(ctx, skill))}


FOLD_KINDS = ("plugin", "group", "hgroup", "mgroup", "snode")


def _foldable(row):
    """Rows that enter opens and closes: those of FOLD_KINDS, and rows that
    say so ("fold": an MCP server with tools, Context at start once known,
    Custom agents)."""
    return row["kind"] in FOLD_KINDS or bool(row.get("fold"))


def _ctx_skill(ctx, skill):
    """A skill's tokens in /context, or None (not known, or not listed)."""
    if not isinstance(ctx, resolve.ContextStart):
        return None
    return resolve.context_skill_tokens(ctx, skill)


# Session view columns after the name: (column, width).
_SESSION_COLS = (("act", 3), ("exp", 3), ("src", 4), ("status", 8))


# Wide panes: one state column in words instead of d, act and exp.
STATE_W = 15   # "+ after restart"
_SESSION_COLS_WIDE = (("state", STATE_W), ("source", 8), ("why", 8))
# The reason column spells its codes out in a pane this wide.
REASON_WIDE = 70
REASON_WORD = {
    "not yet": "not loaded yet", "override": "skillOverrides",
    "plug off": "plugin off here", "uninst": "not installed",
    "bndl off": "bundled off", "unsynced": "no longer synced", "no src": "no source",
    "kind/ver": "session kind/ver", "old CC": "old Claude Code",
    "ovr unk": "override unknown", "bndl unk": "bundled unknown",
    "src unk": "source unknown", "plug unk": "plugin unknown",
    "unlisted": "not in plugin", "list unk": "plugin list fail",
}


def reason_width(width):
    return 16 if width >= REASON_WIDE else 8


_AGG_WORD = {DIFF_ADD: "restart adds %s", DIFF_REMOVE: "restart drops %s",
             DIFF_UNEXPLAINED: "%s not found", "n/c": "%s not compared"}


def reason_text(code, width):
    """The reason column: the status code, in words when there is room.
    An aggregate of a node ("-30", "n/c16") in words when it has one kind
    and fits ("restart drops 30", "16 not compared"); else the codes."""
    if reason_width(width) < 16 or not code:
        return code
    if code in REASON_WORD:
        return REASON_WORD[code]
    m = re.fullmatch(r"(n/c|[+\-?])(\d+)", code)
    if m:
        out = _AGG_WORD[m.group(1)] % m.group(2)
        return out if dwidth(out) <= 16 else code
    return code


def session_state(diff, act, exp):
    """The state column of a wide session row, from the d/act/exp codes."""
    word = {DIFF_ADD: "+ after restart", DIFF_REMOVE: "- after restart",
            DIFF_UNEXPLAINED: "no source found", "n/c": "not compared"}.get(diff)
    if word:
        return word
    if act == "yes":
        return "loaded"
    if act == "no":
        return "not loaded"
    return "unknown" if act else ""


def session_name_width(width):
    if is_wide(width):
        return max(6, width - 1 - (STATE_W + 1) - (8 + 1) - (reason_width(width) + 1))
    return max(6, width - 1 - 4 - sum(w + 1 for _, w in _SESSION_COLS))


def _session_line(width, d, name, cols):
    """' d   name  act exp src  status' (cols: column -> text; a "k/n"
    count spans act and exp; "used": the session ran the skill, "u" after
    d). Wide: ' name  state  source  why', a count right-aligned in the
    state column, "used" in the state column when there is no diff."""
    if is_wide(width):
        nw = session_name_width(width)
        state = cols.get("count")
        if state and dwidth(state + " loaded") <= STATE_W:
            state += " loaded"
        if state is None and "state" not in cols:
            state = session_state(d, cols.get("act", ""), cols.get("exp", ""))
            if cols.get("used") and not d:
                # invoked_skills: the session ran it
                state = "loaded, used" if state == "loaded" else "used"
        elif state is None:
            state = cols["state"]
        state = fit(state, STATE_W)
        src = cols.get("source")
        if src is None:
            src = SRC_WORD.get(cols.get("src", ""), cols.get("src", ""))
        why = cols.get("why")
        if why is None:
            why = cols.get("status", "")
            if d == DIFF_UNEXPLAINED and why == resolve.ST_NO_SOURCE:
                why = ""   # the state already says it
            why = reason_text(why, width)
        rw = reason_width(width)
        return fit(" " + " ".join([fit(name, nw), state, fit(src, 8), fit(why, rw)]),
                   width)
    nw = max(6, width - 1 - 4 - sum(w + 1 for _, w in _SESSION_COLS))
    parts = [fit(d + ("u" if cols.get("used") else ""), 3), fit(name, nw)]
    if "count" in cols:
        parts.append(fit(cols["count"], 7, "right"))
    else:
        parts += [fit(cols.get("act", ""), 3), fit(cols.get("exp", ""), 3)]
    parts += [fit(cols.get("src", ""), 4), fit(cols.get("status", ""), 8)]
    return fit(" " + " ".join(parts), width)


def session_header(width):
    if is_wide(width):
        return _session_line(width, "", "skill", {"state": "state", "source": "source",
                                                   "why": "reason"})
    return _session_line(width, "d", "skill", {c: c for c, _ in _SESSION_COLS})


def _aggregate(node, width=8):
    """'+2 -1 n/c9': the diff kinds among a node's leaves ("" if none).
    Longer than width (the status column; None: no limit): without spaces
    when that fits ('+2-1n/c9'), else the whole codes
    that fit and "…" ('-30 ?1 …'), so no code is cut in two; the panel
    and the header say all of them."""
    counts = {}
    for x in resolve._leaves(node.children):
        if x.diff:
            counts[x.diff] = counts.get(x.diff, 0) + 1
    parts = ["%s%d" % (k, counts[k]) for k in resolve.DIFF_ORDER if k in counts]
    text = " ".join(parts)
    if width is None or len(text) <= width:
        return text
    if len("".join(parts)) <= width:
        return "".join(parts)   # '+2-1n/c1': all of them, without spaces
    for n in range(len(parts) - 1, 0, -1):
        short = " ".join(parts[:n]) + " \u2026"
        if len(short) <= width:
            return short
    return parts[0]


def _aggregate_words(node, width):
    """Words for a node whose leaves have several diff kinds, where
    reason_text would keep the codes ('?1 n/c6'): all kinds in words when
    they fit ('1 unknown source, 6 not compared'), else the total
    ('7 to check'; the panel and the header say which). '' when the node
    has at most one kind (reason_text already says it in words)."""
    counts = diff_counts(node)
    if len(counts) < 2:
        return ""
    words = ", ".join(_AGG_WORD[k] % counts[k] for k in resolve.DIFF_ORDER if k in counts)
    if dwidth(words) <= width:
        return words
    return "%d to check" % sum(counts.values())


def diff_counts(node):
    """{diff code: number of leaves below node with it}."""
    counts = {}
    for x in resolve._leaves(node.children):
        if x.diff:
            counts[x.diff] = counts.get(x.diff, 0) + 1
    return counts


def default_open(node):
    """Groups and directories start open; plugins and Bundled start closed
    (their counts are on the row, and every row that needs attention is
    already in NEEDS ATTENTION)."""
    return node.kind != "plugin" and node.key not in (
        "group:bundled", "group:hooks", "group:context", "group:builtin-agents")


def _node_matches(node, terms):
    if node.kind == "hook":
        return _hook_matches(node.hook[0], terms)
    if node.kind == "ctx":
        return resolve.matches(terms, node.title, str(node.short))
    if node.kind in resolve.LEAF_KINDS:
        return resolve.matches(terms, node.title, node.description)
    return any(_node_matches(c, terms) for c in node.children)


# Wide session view: a plugin node names its mark only when it is not on.
NODE_OFF_WORD = {"x": " (off here)", " ": " (off)", "-": " (off)", "!": " (missing)"}


def _agents_suffix(node):
    """', agents 1/1' for a plugin with both skills and agents (its count
    column holds the skills count), else ''."""
    if node.kind != "plugin":
        return ""
    full, short = resolve.count_text(node), resolve.count_text(node, short=True)
    return "" if full == short else ", agents " + full.rsplit(" ", 1)[1]


def _container_title(node, avail, home, wide=False):
    agents = _agents_suffix(node)
    if node.kind == "plugin":
        if wide:
            head = ""
            off = "unknown" if node.mark is UNKNOWN else NODE_OFF_WORD.get(node.mark, "")
        else:
            head = (fmt_mark(node.mark) if node.mark is not None else "   ") + " "
            off = ""
        ver = "" if node.version is None else " " + fmt_version(node.version)
        # Drop the version first, then the agents count; let fit cut the
        # name rather than leave a stub of either.
        for v, a in ((ver, agents), ("", agents), (ver, ""), ("", "")):
            if dwidth("%s%s%s%s%s" % (head, clean(node.title), v, off, a)) <= avail:
                break
        return "%s%s%s%s%s" % (head, node.title, v, off, a)
    if node.kind == "dir":
        return short_path(node.title, home, avail)
    if node.short and dwidth(node.title + agents) > avail:
        return node.short + (agents if dwidth(node.short + agents) <= avail else "")
    return node.title + agents


def session_rows(detail, width, open_state=None, query="", home=None, hooks=None,
                 context=None):
    """Rows for Session detail: the tree of resolve.session_tree (NEEDS
    ATTENTION, bundled, plugins, your skills & commands), two columns of
    indent per level. open_state: node key -> open (else default_open).
    A query keeps the skills that match (name or description) and opens
    every node above them. hooks: hook_table rows of the session, shown
    as a Hooks group after the tree; context: its context_table rows, a
    Context group after that."""
    rows = []
    if detail.loaded is UNKNOWN:
        why = ("no transcript found" if not detail.session.transcript
               else "transcript has no skill listing or cannot be read")
        rows.append({"kind": "note", "sel": False,
                     "text": fit("  loaded skills: unknown (%s)" % why, width)})
    if detail.expected is UNKNOWN:
        rows.append({"kind": "note", "sel": False,
                     "text": fit("  expected skills: unknown", width)})
    tree = list(detail.tree or resolve.session_tree(detail))
    for extra in (hooks_node(hooks), context_node(context, home)):
        if extra is not None:
            tree.append(extra)
    terms = resolve.query_terms(query) if query else None
    open_state = open_state or {}
    nw = session_name_width(width)

    def visit(node, depth, parent):
        if terms and not _node_matches(node, terms):
            return
        pad = "  " * depth
        if node.kind == "hook":
            h, fired, avg, _ = node.hook
            label = "%s%s  %s" % (pad, node.title, node.short)
            src = node.src if node.src is not None else ""
            cols = ({"state": fmt_fired(fired, True), "source": word_src(src),
                     "why": fmt_ms(avg)} if is_wide(width) else
                    {"count": fmt_fired(fired), "src": fmt_src(src), "status": fmt_ms(avg)})
            rows.append({"kind": "shook", "sel": True, "key": node.key, "node": node,
                         "hook": node.hook, "parent": parent.key if parent else None,
                         "text": _session_line(width, "", label, cols)})
            return
        if node.kind == "ctx":
            r = node.context
            label = "%s%s  %s" % (pad, node.title, node.short)
            why = context_why(r)
            size = fmt_chars(r[2]) if isinstance(r[2], int) else "size unknown"
            cols = ({"state": size + (" chars" if isinstance(r[2], int) else ""),
                     "source": "", "why": why}
                    if is_wide(width) else {"count": size if isinstance(r[2], int) else "",
                                            "src": "", "status": why})
            rows.append({"kind": "sctx", "sel": True, "key": node.key, "node": node,
                         "ctx": r, "parent": parent.key if parent else None,
                         "text": _session_line(width, "", label, cols)})
            return
        if node.kind in resolve.LEAF_KINDS:
            label = node.short if parent and parent.kind == "plugin" and node.short \
                else node.title
            # An agent says so in the status column when nothing else is there.
            status = node.status or ("agent" if node.kind == "agent" else "")
            rows.append({"kind": "sskill", "sel": True, "name": node.title, "node": node,
                         "reason": node.reason, "parent": parent.key if parent else None,
                         "text": _session_line(width, node.diff, pad + label, {
                             "act": node.act, "exp": node.exp, "used": node.used,
                             "src": fmt_src(node.src) if node.src is not None else "",
                             "status": status})})
            return
        is_open = True if terms else open_state.get(node.key, default_open(node))
        title = _container_title(node, nw - len(pad) - 2, home, is_wide(width))
        count = "" if node.key in ("group:attention", "group:hooks",
                                   "group:context") else resolve.count_text(node, short=True)
        cols = {"count": count, "src": fmt_src(node.src) if node.src is not None else "",
                "status": _aggregate(node, reason_width(width) if is_wide(width) else 8)}
        if is_wide(width) and reason_width(width) >= 16:
            mixed = _aggregate_words(node, reason_width(width))
            if mixed:
                cols["why"] = mixed
        if node.key == "group:context" and node.children:
            # The size in the count / state column, "changed" when a
            # CLAUDE.md file changed since (the panel says which).
            crows = [c.context for c in node.children]
            changed = any(resolve.context_changed(r) for r in crows)
            size = context_size(crows)
            cols = {"src": "", "status": "changed" if changed else ""}
            if is_wide(width):
                cols.update(state=size + " chars", source="", why=cols.pop("status"))
            else:
                cols["count"] = size
        rows.append({"kind": "snode", "sel": True, "key": node.key, "node": node,
                     "open": is_open, "parent": parent.key if parent else None,
                     "text": _session_line(width, "", "%s%s %s" % (
                         pad, OPEN_MARK if is_open else CLOSED_MARK, title), cols)})
        if is_open:
            for c in node.children:
                visit(c, depth + 1, node)

    for node in tree:
        visit(node, 0, None)
    if not any(r["kind"] in ("sskill", "snode", "shook", "sctx") for r in rows) \
            and not terms:
        rows.append({"kind": "empty", "sel": False, "text": fit("  no skills", width)})
    return rows


def session_summary(detail, width=None):
    """'loaded 70 (53 expected + 17 bundled), restart drops 30, 1 unknown
    source, 10 not compared, MCP ok': the loaded count is split by where the
    names come from, so it adds up; names the diff could not judge (loaded,
    or expected but not loaded) are counted after the restart diff, apart
    from it. When that is too wide: "MCP ok" left out (no news; MCP trouble
    stays), then the split abbreviated (exp / bndl), then
    the MCP part dropped, then the split, then "loaded N"; only then the
    codes ('loaded 70, pending -30 ?1, 16 n/c'), narrowed the same way."""
    tries = [dict(short=False)]
    if mcp_words(detail.mcp) == "MCP ok":
        # "MCP ok" is no news: leave it out before the words get short
        tries.append(dict(short=False, mcp=False))
    tries += [dict(short=True), dict(short=True, mcp=False),
             dict(short=True, mcp=False, split=False),
             dict(short=True, mcp=False, loaded=False)]
    for kw in tries:
        text = _session_words(detail, **kw)
        if width is None or dwidth(text) <= width:
            return text
    short = _session_summary(detail, True)
    if dwidth(short) <= width:
        return short
    narrow = _session_summary(detail, True, mcp=False)
    if dwidth(narrow) <= width:
        return narrow
    # Narrowest: "loaded N" without its split, so pending and n/c still fit.
    return _session_summary(detail, True, mcp=False, split=False)


def mcp_words(mcp):
    """'MCP ok', 'MCP: 1 pending, 1 failed', 'MCP unknown'."""
    if mcp is UNKNOWN or (mcp.pending is UNKNOWN and mcp.failed is UNKNOWN):
        return "MCP unknown"
    pend, fail = mcp.pending, mcp.failed
    if pend == [] and fail == []:
        return "MCP ok"
    parts = []
    for v, word in ((pend, "pending"), (fail, "failed")):
        if v is UNKNOWN:
            parts.append("%s unknown" % word)
        elif v:
            parts.append("%d %s" % (len(v), word))
    return "MCP: " + ", ".join(parts)


def pending_summary_words(p):
    """The restart diff in the session header: 'restart adds 2 and drops 1,
    1 source not found', 'no restart needed', 'restart effect unknown'."""
    if p is UNKNOWN or not isinstance(p, dict):
        return ["restart effect unknown"]
    out = []
    restart = restart_words(p.get(DIFF_ADD) or 0, p.get(DIFF_REMOVE) or 0, short=True)
    if restart:
        out.append(restart)
    if p.get(DIFF_UNEXPLAINED):
        out.append(unknown_source_words(p[DIFF_UNEXPLAINED], short=True))
    return out or ["no restart needed"]


def _session_words(detail, short, mcp=True, split=True, loaded=True):
    parts = [_loaded_head(detail, short, split)] if loaded else []
    parts += pending_summary_words(detail.session.pending)
    n = len(detail.not_compared or [])
    if n:
        parts.append(fmt_not_compared(n))
    if mcp:
        parts.append(mcp_words(detail.mcp))
    return ", ".join(parts)


def _session_summary(detail, short, mcp=True, split=True):
    """The header in codes (the narrow fallback of session_summary)."""
    parts = [_loaded_head(detail, short, split), fmt_pending(detail.session.pending)]
    n = len(detail.not_compared or [])
    if n:
        parts.append(fmt_not_compared(n, short))
    if not mcp:
        return ", ".join(parts)
    parts.append(fmt_mcp(detail.mcp))
    return ", ".join(parts)


def _loaded_head(detail, short, split=True):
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
    return head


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


def left_items(projects, sessions, home, badges=None, loading=False, tools=None,
               remotes=None):
    """Left pane items: dicts with kind header / project / session / tool / info.
    tools: [(tool id, label)] for the TOOLS section after the sessions
    (none: no section).
    badges: project path -> project_badge_plugins result ((on names, off
    names), "settings unk", or "+1P -1x" codes; empty: matches user settings).
    sessions None: the list is loading; loading: the diffs are (no "!"
    yet). One line per session: its name, " !" when session_attention,
    and its state; the rest is in the bottom panel (session_facts).
    remotes: [(remote-control session dict, name or None)], listed after
    the sessions (state "remote")."""
    items = [{"kind": "header", "sel": False, "text": " PROJECTS"}]
    for p in projects:
        items.append({"kind": "project", "sel": True, "project": p})
        items.extend(badge_lines((badges or {}).get(p.path) or ""))
    items.append({"kind": "blank", "sel": False, "text": ""})
    items.append({"kind": "header", "sel": False, "text": " SESSIONS"})
    if sessions is None:
        items.append({"kind": "info", "sel": False, "text": "  loading…"})
    elif sessions is UNKNOWN:
        items.append({"kind": "info", "sel": False, "text": "  unknown"})
    elif not sessions and not remotes:
        items.append({"kind": "info", "sel": False, "text": "  none"})
    else:
        resolve.label_sessions(sessions, home)
        for s in sessions:
            # One line per session; the details are in the right pane
            # header and the bottom panel (help: Left pane).
            items.append({"kind": "session", "sel": True, "session": s,
                          "attention": not loading and session_attention(s)})
    for r, name in remotes or []:
        items.append({"kind": "remote", "sel": True, "remote": r, "name": name})
    if tools:
        items.append({"kind": "blank", "sel": False, "text": ""})
        items.append({"kind": "header", "sel": False, "text": " TOOLS"})
        for tool, label in tools:
            items.append({"kind": "tool", "sel": True, "tool": tool, "label": label})
    return items


UNTITLED = resolve.UNTITLED


def session_attention(s):
    """True when a session needs something done: a restart would add or
    drop skills, or it runs an older Claude Code than the newest one
    installed. The left pane marks its row with "!"."""
    p = s.pending
    if isinstance(p, dict) and (p.get(DIFF_ADD) or p.get(DIFF_REMOVE)):
        return True
    return bool(resolve.version_behind(s.version))


def _with_stale_diffs(sessions, details):
    """The session list for the left pane. After a refresh the new list can
    arrive long before its diffs (a working session changes its transcript
    every poll, so the diff job starts over): until then, a session whose
    pending is still unknown shows the diff of the details on screen (a
    copy, so the running job's results are not overwritten)."""
    if not isinstance(sessions, list) or not isinstance(details, list):
        return sessions
    old = {d.session.session_id: d.session for d in details}
    out = []
    for s in sessions:
        o = old.get(s.session_id)
        if s.pending is UNKNOWN and o is not None and o is not s:
            s = dataclasses.replace(s, pending=o.pending, pending_agents=o.pending_agents,
                                    reloaded_at=o.reloaded_at)
        out.append(s)
    return out


def session_facts(s, home, not_compared=0, loading=False):
    """What the left pane's one line leaves out, in plain words and in
    order of importance, for the bottom panel: the restart diff, an older
    Claude Code version, the /reload-plugins note, skills with no known
    source, names not compared, then the folder."""
    p = s.pending
    words = [] if loading else pending_words(p, s.pending_agents)
    restart = [w for w in words if w.startswith("restart ")]
    if words == ["pending unknown"]:
        restart = ["restart diff unknown"]
    if loading:
        restart = ["restart diff checking…"]
    out = restart
    cur = resolve.version_behind(s.version)
    if cur:
        out.append("old version %s (current %s)" % (s.version, cur))
    note = reload_note(s)
    if note:
        out.append(note)
    out += [w for w in words if w.endswith("source not found")]
    if not_compared and not loading:
        out.append(not_compared_words(not_compared))
    out.append("folder " + short_path(s.cwd, home))
    return out


# ---------------------------------------------------------------- session and tool panels
#
# The bottom panel of the session side and of the TOOLS, in the head / key
# point / facts form of project_panel: line 1 what it is, line 2 the one
# point that matters ("! " and the warn color only when something needs
# doing, here a restart of the session), line 3 a few facts (dim). e shows
# the rest.

def _combos(parts, sep=PANEL_SEP):
    """Alternatives of a line made of parts (each a list of its forms,
    longest first): all parts in their first form, then the widest part
    shortened one step at a time until every part is in its last form."""
    parts = [p for p in parts if p]
    if not parts:
        return []
    idx = [0] * len(parts)
    out = [sep.join(p[0] for p in parts)]
    while True:
        can = [k for k in range(len(parts)) if idx[k] < len(parts[k]) - 1]
        if not can:
            return out
        k = max(can, key=lambda k: dwidth(parts[k][idx[k]]))
        idx[k] += 1
        out.append(sep.join(p[i] for p, i in zip(parts, idx)))


def _version_forms(version, cur, alone):
    """An old Claude Code version in words, longest first."""
    full = "runs old version %s (%s installed)" % (version, cur)
    out = [full + ": a restart updates it"] if alone else []
    return out + [full, "old version %s (%s installed)" % (version, cur),
                  "old version %s" % version]


def session_panel(s, detail, home, width, loading=False):
    """The bottom panel of a session in the left pane: [(text, role)].
    Line 1: its name, state and folder; line 2: '! restart ...' when a
    restart would add or drop skills or update an old Claude Code, else
    'no restart needed' (or why that is not known yet); line 3 (dim): the
    /reload-plugins note, skills with no known source, names not compared,
    MCP trouble, its tmux pane and kind (never its id). detail: its SessionDetail or None;
    loading: the diffs are still being made."""
    head = [session_label(s), word_state(s.state)]
    room = width - dwidth(PANEL_SEP.join(head)) - dwidth(PANEL_SEP)
    if room >= 8:
        head.append(short_path(s.cwd, home, room))
    p = s.pending if not loading else UNKNOWN
    add = drop = q = 0
    if isinstance(p, dict):
        add, drop, q = (p.get(DIFF_ADD) or 0, p.get(DIFF_REMOVE) or 0,
                        p.get(DIFF_UNEXPLAINED) or 0)
    cur = resolve.version_behind(s.version)
    todo = []
    if add or drop:
        long = restart_words(add, drop, agents=s.pending_agents)
        todo.append([long.replace("restart ", "restart to apply the settings: ", 1),
                     long, restart_words(add, drop, short=True)])
    if cur:
        todo.append(_version_forms(s.version, cur, alone=not todo))
    if todo:
        key, warn = _combos(todo), True
    elif loading:
        key, warn = ["checking what a restart would change", "checking"], False
    elif not isinstance(p, dict):
        key, warn = ["restart effect unknown: the skill diff could not be made",
                     "restart effect unknown"], False
    else:
        key, warn = ["no restart needed: it would not add or drop skills",
                     "no restart needed"], False
    facts = []
    note = reload_note(s)
    if note and not loading:
        facts.append([note])
    if q:
        facts.append([unknown_source_words(q)])
    n = len(detail.not_compared or []) if detail is not None and not loading else 0
    if n:
        facts.append([fmt_not_compared(n)])
    mcp = detail.mcp if detail is not None else UNKNOWN
    if mcp is not UNKNOWN and mcp_words(mcp) not in ("MCP ok", "MCP unknown"):
        facts.append([mcp_words(mcp)])
    if isinstance(s.tmux, str) and s.tmux:
        facts.append(["tmux " + clean(s.tmux)])
    if isinstance(s.kind, str) and s.kind:
        facts.append([clean(s.kind)])
    return panel_lines(head, key, facts, width, warn=warn)


def _verdict_rest(reason):
    """A diff reason without its verdict ('added by a restart: ')."""
    for v in (resolve.VERDICT_AGENT_ADD, resolve.VERDICT_AGENT_REMOVE, resolve.VERDICT_ADD,
              resolve.VERDICT_REMOVE, resolve.VERDICT_UNEXPLAINED):
        if reason.startswith(v):
            return reason[len(v):]
    return reason


def _leaf_state(node):
    word = {"yes": "loaded", "no": "not loaded"}.get(node.act, "load state unknown")
    return word + (", used" if node.used else "")


def sskill_panel(node, width):
    """A skill or agent row of a session tree: its name, owner and state;
    '! restart adds it: <why>' / '! restart drops it: <why>' (an agent:
    '/reload-plugins or a restart', which re-lists agents), else the
    unknown source or not-compared reason, else what it does; then what it
    does (dim)."""
    if ":" in node.title:
        owner, name = node.title.split(":", 1)
    else:
        owner, name = (word_src(node.src) if node.src is not None else ""), node.title
    if node.kind == "agent":
        owner = (owner + " agent").strip()
    head = [name, owner, _leaf_state(node)]
    desc = node.description or ""
    rest = _verdict_rest(node.reason or "")
    word = REASON_WORD.get(node.status)
    lead, warn = None, False
    if node.diff in (DIFF_ADD, DIFF_REMOVE):
        who = "/reload-plugins or a restart" if node.kind == "agent" else "restart"
        lead = "%s %s it" % (who, "adds" if node.diff == DIFF_ADD else "drops")
        warn = True
    elif node.diff == DIFF_UNEXPLAINED:
        lead = "source not found"
    elif node.diff:
        lead = "not compared"
    facts = []
    if lead is not None:
        key = [lead + ": " + f for f in _short_forms(rest)] if rest else []
        key += ([lead + ": " + word] if word and word != lead else []) + [lead]
        if desc:
            facts.append(_short_forms(desc))
    else:
        key = _description_key(desc, width) if desc else [_leaf_state(node)]
    m = re.search(r"found in another version's program file \(Claude Code ([^)]+)\), "
                  r"not in the program text of ([0-9][0-9A-Za-z.+-]*[0-9A-Za-z])",
                  node.reason or "")
    if m:
        # built in, though this version's program text does not show it
        head[1] = "built in (Claude Code)"
        facts.insert(0, ["found in Claude Code %s's program file, not in %s's" % (
            m.group(1), m.group(2)), "found in another version's program file",
            "found in %s" % m.group(1)])
    facts.append(["e explains it"])
    return panel_lines(head, key, facts, width, warn=warn)


def _over_words(n, exp, noun):
    """'2 skills loaded, none expected', '52 skills loaded, 39 expected':
    more loaded than expected (not "2 of 0")."""
    return "%d %s%s loaded, %s expected" % (n, noun, "" if n == 1 else "s",
                                           exp if exp else "none")


def _count_words(node):
    """'12 of 12 skills loaded', 'skills 2 of 2, agents 1 of 1 loaded';
    more loaded than expected: '1 agent loaded, none expected'."""
    text = resolve.count_text(node)
    al, ae = node.agents_loaded, node.agents_expected
    if ae is not None and text.count("/") == 1:
        if al > ae:
            return _over_words(al, ae, "agent")
        return "%s of %s agents loaded" % tuple(text.split("/"))
    if ae is not None:
        if node.loaded > node.expected or al > ae:
            return "%s; %s" % (
                _over_words(node.loaded, node.expected, "skill") if node.loaded >
                node.expected else "%d of %d skills loaded" % (node.loaded, node.expected),
                _over_words(al, ae, "agent") if al > ae
                else "%d of %d agents loaded" % (al, ae))
        return text.replace("/", " of ") + " loaded"
    if node.loaded > node.expected:
        return _over_words(node.loaded, node.expected, "skill")
    return "%d of %d skills loaded" % (node.loaded, node.expected)


def snode_panel(node, width, home=None):
    """A group, plugin or directory node of a session tree: what it is; '!
    restart adds 2 and drops 1' when a restart changes rows below it, else
    how many of its skills are loaded; then unknown sources, names not
    compared and what it is for (dim)."""
    if node.key == "group:hooks":
        return hgroup_panel([c.hook for c in node.children], width, session=True)
    if node.key == "group:context":
        return context_group_panel(node, width)
    counts = diff_counts(node)
    add, drop = counts.get(DIFF_ADD, 0), counts.get(DIFF_REMOVE, 0)
    if node.kind == "plugin":
        head = [node.title, word_mark(node.mark) if node.mark is not None else "",
                "version " + fmt_version(node.version) if node.version is not None else ""]
        about = node.description if node.description != resolve.NO_DESCRIPTION else ""
    elif node.kind == "dir":
        head = [short_path(node.title, home), word_src(node.src)]
        about = GROUP_TEXT.get(node.src) or SESSION_GROUP_TEXT.get("group:your-agents")
    else:
        head = [node.title]
        about = SESSION_GROUP_TEXT.get(node.key, "")
    count = _count_words(node)
    facts = []
    if add or drop:
        changing = [x for x in resolve._leaves(node.children)
                    if x.diff in (DIFF_ADD, DIFF_REMOVE)]
        agents = {k: sum(1 for x in changing if x.kind == "agent" and x.diff == k)
                  for k in (DIFF_ADD, DIFF_REMOVE)}
        # "restart drops 30 skills", "restart drops 29 skills and 1 agent"
        change = restart_words(add, drop, agents=agents)
        if not any(x.kind == "skill" for x in changing):
            # agents only: /reload-plugins re-lists those
            change = change.replace("restart", "/reload-plugins or a restart", 1)
        key = [change + ": the settings changed since the session started", change]
        warn = True
    else:
        rest = [unknown_source_words(counts[DIFF_UNEXPLAINED])] \
            if counts.get(DIFF_UNEXPLAINED) else []
        rest += [fmt_not_compared(counts["n/c"])] if counts.get("n/c") else []
        if node.key == "group:attention":
            key = [", ".join(rest) + ": a restart does not change them", ", ".join(rest)]
            rest = []
        else:
            key = [count]
        warn = False
        facts += [[r] for r in rest]
    if warn:
        if counts.get(DIFF_UNEXPLAINED):
            facts.append([unknown_source_words(counts[DIFF_UNEXPLAINED])])
        if counts.get("n/c"):
            facts.append([fmt_not_compared(counts["n/c"])])
        if node.key != "group:attention":
            facts.append([count])
    if about:
        facts.append(_short_forms(about))
    if node.key == "group:attention":
        facts.append(["e explains every row"])
    return panel_lines(head, key, facts, width, warn=warn)


def context_group_panel(node, width):
    """The Context group of a session tree."""
    rows = [c.context for c in node.children]
    if not rows:
        return panel_lines(["Context", "unknown"], [
            "sizes unknown: the transcript could not be read", "sizes unknown"],
            [], width)
    size = context_size(rows)
    changed = sum(1 for r in rows if resolve.context_changed(r))
    facts = [[_plural(changed, "CLAUDE.md file") + " changed since"]] if changed else []
    facts += [["characters, not tokens"], ["e lists every part"]]
    return panel_lines(["Context", _plural(len(rows), "part"), size + " characters"], [
        "what the session's context held at the start, largest first",
        "held at the start"], facts, width)


def sctx_panel(r, width, home=None):
    """A row of the Context group: its size at the start, and whether a
    CLAUDE.md file changed since."""
    kind, _, chars, now = r
    size = "{:,}".format(chars) if isinstance(chars, int) else "unknown"
    key = ["%s characters at the start of this session" % size, "%s characters" % size]
    if kind == "CLAUDE.md" and now is UNKNOWN:
        key = [k + "; the file is gone or unreadable now" for k in key[:1]] + key
    elif kind == "CLAUDE.md" and resolve.context_changed(r):
        key = ["%s; the file now has %s (changed)" % (key[0], "{:,}".format(now)),
               "%s; changed since" % key[1]] + key
    return panel_lines([kind, context_source(r, home)], key,
                       [["characters, not tokens"], ["e lists every part"]], width)


def session_row_panel(row, width, home=None):
    """The bottom panel of a session tree row, or None (a note row: the
    session's own panel is shown)."""
    kind = row["kind"]
    if kind == "sskill":
        return sskill_panel(row["node"], width)
    if kind == "snode":
        return snode_panel(row["node"], width, home)
    if kind == "shook":
        return hook_panel(row["hook"], width, session=True)
    if kind == "sctx":
        return sctx_panel(row["ctx"], width, home)
    return None


def unused_plugin_panel(st, width):
    """A row of Unused plugins: never used since it was installed, its
    tokens; what it does (dim)."""
    last = getattr(st.usage, "last", UNKNOWN)
    when = last[:10] if isinstance(last, str) else None
    tok = st.tokens
    head = [st.plugin.name, "never used"]
    if tok is not UNKNOWN and tok is not PENDING and tok is not NA:
        head.append("%s tokens per session" % fmt_tokens(tok))
    key = (["on in user settings since %s, never used" % when, "never used since %s" % when]
           if when else ["on in user settings, never used", "never used"])
    facts = [_short_forms(st.plugin.description)] if st.plugin.description else []
    facts.append(["o turns it off everywhere", "o: off everywhere"])
    return panel_lines(head, key, facts, width)


def disk_panel(item, size, width, home=None):
    """A row of Disk usage: what and how big; why it is kept, or that x
    deletes it; the folder gone (dim)."""
    head = [disk_label_text(item, max(8, width // 2), home),
            DISK_KIND.get(item.kind, item.kind), tui_size(size)]
    if item.why_not:
        key = ["kept: %s" % item.why_not, "kept"]
    elif item.deletable:
        key = ["not in use: x deletes it after you confirm with y",
               "not in use: x deletes it", "not in use"]
    else:
        key = ["not in use"]
    facts = [["its folder is gone", "folder gone"]] if item.note == "folder gone" else []
    facts.append(["e shows the path"])
    return panel_lines(head, key, facts, width)


def unused_tool_panel(cands, total, unknown, width):
    """The Unused plugins item of the left pane (cands None: loading)."""
    if cands is None:
        return panel_lines(["Unused plugins", "loading"], [
            "plugins on in user settings that were never used"], [], width)
    tok = "~%d tokens per session%s" % (total, " (+%d unknown)" % unknown if unknown else "")
    return panel_lines(["Unused plugins", _plural(len(cands), "candidate")], [
        "on in user settings, never used, adding skills or tokens", "on, never used"],
        [[tok], ["candidates only: cck does not say to turn them off",
                 "candidates only"],
         ["LSP-only, built-in and account plugins are not listed",
          "no LSP, built-in or account plugins"]],
        width)


def disk_tool_panel(items, sizes, width):
    """The Disk usage item of the left pane."""
    if items is None:
        return panel_lines(["Disk usage", "listing"], ["Claude Code's data on disk"], [],
                           width)
    waiting = sum(1 for v in sizes.values() if v is None)
    known, unknown = disk.total(items, sizes)
    if waiting:
        head = ["Disk usage", "%s so far" % disk.fmt_size(known)]
        key = ["sizing: %d of %d done" % (len(items) - waiting, len(items))]
    else:
        free = disk.total([i for i in items if i.deletable], sizes)[0]
        head = ["Disk usage", "%s%s in %d items" % (">=" if unknown else "",
                                                    disk.fmt_size(known), len(items))]
        key = ["%s not in use: x deletes such a row after you confirm with y" %
               disk.fmt_size(free), "%s not in use" % disk.fmt_size(free)]
    return panel_lines(head, key, [
        ["Claude Code versions, plugin caches, projects", "versions, caches, projects"],
        ["largest first (s: by name)"], ["? = a folder could not be read"]], width)


# ---------------------------------------------------------------- token usage
#
# TOOLS -> Token usage: one row per thing that takes context in a project,
# or in one session (resolve.token_usage). The first row says which one
# and opens a list to choose another (enter).

TOKENS_PICK = "tok:pick"
TOKENS_FULL = 70   # panes at least this wide show the kind column and long states
TOKEN_KIND_WORD = {"MCP": "MCP server"}
TOKENS_TEXT = (
    "Token usage: everything that takes context in a project, or in one session, one "
    "row each, most tokens first (at start + when used); rows without a number come "
    "last. at start: in context from the first message. when used: added only when it "
    "is used (deferred tools: only their names are there before). Numbers come from "
    "Claude Code's own /context run in the folder (hooks off; cached). A session is "
    "shown with its folder's numbers and marked from its transcript: loaded, not "
    "loaded (a new session would have it, this one does not), when used (deferred in "
    "it), changed (a CLAUDE.md edited since it read it). ~: estimated from the length "
    "of the text, for items the session had that /context does not list. In project "
    "view /context does not say which MCP tools load at the start: state 'split "
    "unknown' (tokens under when used), or 'inferred at start' for an alwaysLoad "
    "server. The first row chooses the project or session (enter). Below "
    "%d columns the kind column is left out (the bottom panel names it)." % TOKENS_FULL)


def token_cols(width):
    """[(column, width)] of the Token usage table: item, kind (wide panes
    only), at start, when used, state."""
    if width >= TOKENS_FULL:
        cols = [("kind", 10), ("at start", 8), ("when used", 9), ("state", 17)]
    else:
        cols = [("at start", 5), ("when used", 5), ("state", 10)]
    item = max(6, width - 1 - sum(w + 1 for _, w in cols))
    return [("item", item)] + cols


def _token_line(width, values):
    return fit(" " + " ".join(
        fit(values.get(c, ""), w, "right" if c in ("at start", "when used") else "left")
        for c, w in token_cols(width)), width)


def token_header(width):
    full = width >= TOKENS_FULL
    return _token_line(width, {"item": "item", "kind": "kind",
                               "at start": "at start" if full else "start",
                               "when used": "when used" if full else "used",
                               "state": "state"})


def token_num(v, estimate=False, width=None):
    """A token count for the table ('' when there is none); without the
    decimal when it would not fit width ('~12k')."""
    if not isinstance(v, int) or isinstance(v, bool):
        return ""
    text = ("~" if estimate else "") + resolve.fmt_k(v)
    if width is not None and len(text) > width and 1000 <= v < 999500:
        text = ("~" if estimate else "") + "%dk" % round(v / 1000.0)
    return text


def token_state_word(state, width):
    return state if width >= TOKENS_FULL else resolve.TOKEN_STATES.get(state, state)


def token_item_text(r, home=None, width=None):
    """The item column: a CLAUDE.md as a short path, a plugin's MCP server
    "plugin:<p>:<server>" as "<server> (plugin <p>)" ("(plugin)" when both
    names are the same)."""
    if r.kind == "CLAUDE.md":
        return short_path(r.item, home or sources.home(), width)
    parts = r.item.split(":")
    if r.kind == "MCP" and len(parts) == 3 and parts[0] == "plugin":
        return "%s (plugin%s)" % (parts[2], "" if parts[1] == parts[2] else " " + parts[1])
    return r.item


def token_row_text(r, width, depth=0, is_open=None, home=None):
    iw = token_cols(width)[0][1]
    # Rows that do not fold get two spaces, so that every name lines up.
    mark = "  " if is_open is None else (OPEN_MARK if is_open else CLOSED_MARK) + " "
    pad = "  " * depth
    room = max(4, iw - len(pad) - len(mark))
    text = token_item_text(r, home, room)
    parts = text.split(":")
    if r.kind == "skill" and dwidth(text) > room and len(parts) == 2 \
            and parts[0] == parts[1]:
        text = parts[1] + " (plugin)"   # "frontend-design:frontend-design"
    item = pad + mark + text
    cols = dict(token_cols(width))
    return _token_line(width, {
        "item": item, "kind": TOKEN_KIND_WORD.get(r.kind, r.kind),
        "at start": token_num(r.at_start, r.estimate, cols["at start"]),
        "when used": token_num(r.when_used, r.estimate, cols["when used"]),
        "state": token_state_word(r.state, width)})


def token_target_text(target, home, width=None):
    """'project ~/cck' or 'session <name> (~/cck)'; the folder shortened
    to fit width when given."""
    if target["mode"] == "remote":
        for short in (False, True):
            head = remote.label(target["session"], target.get("name"), short) + " ("
            room = None if width is None else max(8, width - dwidth(head) - 1)
            text = head + short_path(target["dir"], home, room) + ")"
            if width is None or "…" not in text:
                break
        return text
    if target["mode"] == "session":
        head = "session %s (" % session_label(target["session"])
        room = None if width is None else max(8, width - dwidth(head) - 1)
        return head + short_path(target["dir"], home, room) + ")"
    return "project " + short_path(target["dir"], home,
                                   None if width is None else max(8, width - 8))


def token_rows(u, target, expanded, width, query="", home=None, choices=None):
    """Rows of the Token usage view: the "for ..." row (enter: choose), the
    choices when it is open, then the table (u None: measuring)."""
    picking = TOKENS_PICK in expanded
    head = token_target_text(target, home)
    hint = "" if picking else "   (enter: choose another)"
    if dwidth(" x for %s%s" % (head, hint)) > width:
        hint = ""
    if dwidth(" x for " + head) > width:
        head = token_target_text(target, home, width - 7)
    rows = [{"kind": "tpick", "sel": True, "key": TOKENS_PICK, "fold": True,
             "text": fit(" %s for %s%s" % (OPEN_MARK if picking else CLOSED_MARK, head,
                                            hint), width)}]
    if picking:
        for c in choices or []:
            here = c["id"] == target["id"]
            rows.append({"kind": "tchoice", "sel": True, "key": "tok:choice:%s" % (c["id"],),
                         "parent": TOKENS_PICK, "choice": c,
                         "text": fit("   %s%s" % (token_target_text(
                             c, home, width - 4 - (13 if here else 0)),
                             "  (shown now)" if here else ""), width)})
        rows.append({"kind": "blank", "sel": False, "text": fit("", width)})
    if u is None:
        rows.append({"kind": "empty", "sel": False, "text": fit(
            "  measuring: Claude Code's /context runs in %s…" % short_path(
                target["dir"], home), width)})
        return rows
    if not u.rows:
        why = (NOT_TRUSTED.text + " (m measures)" if u.context is NOT_TRUSTED else
               "unknown: /context failed or printed nothing cck can read (r tries again)")
        rows.append({"kind": "empty", "sel": False, "text": fit("  " + why, width)})
        return rows
    terms = resolve.query_terms(query) if query else None

    def hit(r):
        return resolve.matches(terms, r.item, r.kind, r.state)
    shown = 0
    for r in u.rows:
        kids = [k for k in r.children if not terms or hit(k) or hit(r)]
        if terms and not hit(r) and not kids:
            continue
        key = "tok:" + r.key
        is_open = (bool(terms) or key in expanded) if r.children else None
        shown += 1
        rows.append({"kind": "tok", "sel": True, "key": key, "tok": r, "usage": u,
                     "fold": bool(r.children),
                     "text": token_row_text(r, width, 0, is_open, home)})
        if is_open:
            for k in kids:
                rows.append({"kind": "tok", "sel": True, "key": "tok:" + k.key, "tok": k,
                             "usage": u, "parent": key, "server": r,
                             "text": token_row_text(k, width, 1, None, home)})
    if terms and not shown:
        rows.append({"kind": "empty", "sel": False, "text": fit(
            "  nothing here matches %r" % query, width)})
    return rows


def _token_numbers(r):
    parts = []
    if isinstance(r.at_start, int):
        parts.append("%s%s at start" % ("~" if r.estimate else "", "{:,}".format(r.at_start)))
    if isinstance(r.when_used, int):
        parts.append("%s%s when used" % ("~" if r.estimate else "",
                                         "{:,}".format(r.when_used)))
    return ", ".join(parts) or "no number"


def token_row_panel(r, width, home=None):
    """A row of Token usage: what it is and its tokens; its state in a
    sentence (a CLAUDE.md changed since the session started is said
    plainly, no "! ": nothing to act on); how it is known (dim)."""
    kind = TOKEN_KIND_WORD.get(r.kind, r.kind)
    head = [token_item_text(r, home, max(8, width // 2)), kind, _token_numbers(r)]
    first = r.detail.split(". ")[0].rstrip(".")
    warn = False
    remote_key = _remote_row_key(r)
    if remote_key is not None:
        warn, key = remote_key
    elif r.state == "changed":
        key = list(invmod.CHANGED_KEYS)
    else:
        key = [first, r.state] if first else [r.state or kind]
    facts = []
    if r.estimate:
        facts.append(["~: estimated from characters", "~ estimate"])
    if r.children:
        facts.append(["enter shows its tools"])
    facts.append(["e explains it", "e: more"])
    return panel_lines(head, key, facts, width, warn=warn)


def _remote_row_key(r):
    """(warn, key line forms) of a remote-control row of Token usage, or
    None for any other row."""
    if r.kind == "MCP tool" and r.state == "not pre-approved":
        return True, ["not pre-approved, yet loaded at the start: p makes a deny profile",
                      "not pre-approved: p denies it", "not pre-approved"]
    if r.kind == "MCP tool" and r.state == "pre-approved":
        return False, ["pre-approved by remote-control; loaded at the start",
                       "pre-approved by remote-control", "pre-approved"]
    if r.kind == "MCP tool" and r.state == "denied":
        return False, ["denied in this folder's settings: gone from new sessions",
                       "denied in this folder", "denied"]
    if r.item == remote.REMOTE_SERVER and r.kind == "MCP":
        n = sum(1 for k in r.children if k.state == "not pre-approved")
        save = sum(k.at_start for k in r.children
                   if k.state == "not pre-approved" and isinstance(k.at_start, int))
        if n:
            return True, ["%d tools not pre-approved: deny them to save %s tokens (p)" % (
                n, resolve.fmt_k(save)), "%d not pre-approved: p saves %s" % (
                n, resolve.fmt_k(save)), "p saves %s" % resolve.fmt_k(save)]
        first = r.detail.split(". ")[0].rstrip(".")
        if r.state == "not measured" and remote.LEFT_OUT in r.detail:
            return False, ["not measured: Claude Code leaves this server out of /context runs "
                           "(e says more)", "not measured: left out of /context (e)",
                           "not measured"]
        return False, [first, "%s (e says why)" % r.state, r.state]
    if r.item == remote.ARTIFACTS_SERVER and r.state == "not measurable":
        return False, ["size cannot be measured (added at run time); p offers a deny",
                       "cannot be measured; p offers a deny", "not measurable"]
    if r.item == resolve.REMOTE_PROMPT:
        first = r.detail.split(". ")[0].rstrip(".")
        if r.state == "at start":
            return False, ["appended by remote-control; written for cloud containers",
                           "written for cloud containers", "appended prompt"]
        return False, [first, "%s (e says why)" % r.state, r.state]
    return None


def remote_panel(u, target, width, home=None):
    """A remote-control session in the left pane (u: its TokenUsage, None
    while it is read)."""
    head = [remote.label(target["session"], target.get("name")),
            short_path(target["dir"], home or sources.home())]
    if u is None:
        return panel_lines(head, ["reading the session and its folder", "reading"], [],
                           width)
    entry = (u.remote or {}).get("entry")
    if entry is not None and "why" not in entry and not entry.get("tools"):
        p = entry.get("append_tokens")
        key = ["claude-code-remote not measured (e says why)%s" % (
            "; its prompt: %s tokens" % resolve.fmt_k(p) if isinstance(p, int) else ""),
            "claude-code-remote not measured", "not measured"]
        return panel_lines(head, key, [["e: what to report to Claude Code", "e explains"]],
                           width)
    if entry is not None and "why" not in entry:
        un = remote.unapproved(entry, target["session"].get("allowed"))
        total = remote.remote_total(entry)
        if un:
            key = ["%s from remote-control; %d tools not pre-approved could save %s (p)" % (
                resolve.fmt_k(total), len(un), resolve.fmt_k(sum(un.values()))),
                "%d not pre-approved: p saves %s" % (len(un), resolve.fmt_k(sum(
                    un.values()))), "p saves %s" % resolve.fmt_k(sum(un.values()))]
            return panel_lines(head, key, [["e: what to report to Claude Code",
                                            "e explains"]], width, warn=True)
        key = ["%s tokens from remote-control; every tool is pre-approved" % (
            resolve.fmt_k(total)), "%s from remote-control" % resolve.fmt_k(total)]
        return panel_lines(head, key, [["e: what to report to Claude Code", "e explains"]],
                           width)
    if entry is not None:
        key = [entry["why"], "not measured"]
        if entry.get("untrusted"):
            key = ["not measured: folder not trusted (m measures after a warning)",
                   NOT_TRUSTED.text]
        return panel_lines(head, key, [["e explains"]], width)
    return panel_lines(head, ["measuring: /context runs %d times in the background" % (
        2 * remote.RUNS), "measuring"], [], width)


def token_lines(r, u, home=None):
    """e on a Token usage row."""
    lines = ["%s: %s" % (TOKEN_KIND_WORD.get(r.kind, r.kind), token_item_text(r, home)), "",
             "Tokens: " + _token_numbers(r), "State: " + (r.state or "none"), "",
             r.detail]
    if r.children:
        nw = min(40, max(len("tool"), max(dwidth(k.item) for k in r.children)))
        lines += ["", "Its tools:", "  %s %9s %9s  %s" % (fit("tool", nw), "at start",
                                                         "when used", "state")]
        for k in r.children:
            lines.append("  %s %9s %9s  %s" % (fit(k.item, nw), token_num(
                k.at_start, k.estimate), token_num(k.when_used, k.estimate), k.state))
    if u is not None and u.mode == "remote" and (
            r.item in (remote.REMOTE_SERVER, remote.ARTIFACTS_SERVER, resolve.REMOTE_PROMPT)
            or r.key.startswith("MCP tool:mcp__%s__" % remote.REMOTE_SERVER)):
        lines += [""] + remote_help_lines()
    return lines + [""] + (u.notes if u is not None else []) + ["", CLOSE_TEXT]


REMOTE_ROLE = (
    "What cck does here: it measures (reads the running session's command line and "
    "files, never changes them, and runs /context in the background), suggests (marks "
    "the tools remote-control does not pre-approve and what denying them saves), "
    "applies a profile only after you press y (merged into the folder's "
    ".claude/settings.local.json, with a backup), and lists below what only Claude "
    "Code can fix. It never intercepts remote-control, never changes the files under "
    "~/.claude/bridge-spawn, and never changes claude.ai account settings.")


def remote_help_lines():
    """The e page part on remote-control: cck's role, claude-artifacts,
    --settings, and what to report to Claude Code."""
    lines = [REMOTE_ROLE, "", remote.ARTIFACTS_WHY, "",
             "p on these rows: a profile (~/.config/cck/profiles/) that denies the tools "
             "not pre-approved (or claude-artifacts, on its row). y merges it into the "
             "folder's .claude/settings.local.json; c saves it and shows the "
             "remote-control --settings command instead. " + remote.SETTINGS_WARNING, "",
             "To report to Claude Code (cck cannot fix these):"]
    lines += ["  - " + x for x in remote.REPORT_TO_CLAUDE_CODE]
    return lines


def session_name(s):
    """The session's name (resolve.pick_session_name), or None: untitled."""
    name = getattr(s, "name", None)
    return name if isinstance(name, str) and name.strip() else None


def session_label(s, short=False):
    """What the screen calls a session (resolve.session_display): its name,
    made unique in the list, or "untitled · <folder> · started <when>";
    short: the form for narrow places. Never its id."""
    return resolve.session_display(s, short)


def state_width(width):
    """Columns of the state at the right edge of a session row: the word
    (7: blocked, waiting, working) unless the name would get fewer than 12
    columns, then the 4-letter code."""
    return 7 if width - 3 - 1 - 7 >= 12 else 4


def remote_short(r):
    """A remote-control session without a name: 'started 10:32'."""
    text = remote.label(r, None, short=True)
    return "started " + text[len("remote-control "):] if text.startswith(
        "remote-control ") else text


def left_text(item, width, home, selected):
    mark = ">" if selected else " "
    if item["kind"] == "project":
        p = item["project"]
        text = " %s %s" % (mark, short_path(p.path, home, width - 3))
        if not p.exists:
            text += " (gone)"
        return fit(text, width)
    if item["kind"] == "tool":
        return fit(" %s %s" % (mark, item["label"]), width)
    if item["kind"] == "remote":
        st = "remote"
        label = item.get("name") or remote_short(item["remote"])
        name = fit(label, max(1, width - 3 - 1 - len(st))).rstrip()
        return fit(" %s %s" % (mark, name), width - len(st)) + st
    if item["kind"] == "session":
        s = item["session"]
        sw = state_width(width)
        st = word_state(s.state) if sw == 7 else fmt_state(s.state)
        bang = 2 if item.get("attention") else 0
        room = max(1, width - 3 - 1 - sw - bang)
        full = session_label(s)
        forms = [full, full.replace(resolve.NAME_SEP + "started ", resolve.NAME_SEP),
                 session_label(s, short=True)]
        label = next((x for x in forms if dwidth(x) <= room), forms[-1])
        name = fit(label, room).rstrip()
        head = fit(" %s %s" % (mark, name), width - sw - bang)
        # "name ! blocked", "name     ! idle": the mark sits next to the state
        return head + fit(("! " if bang else "") + st, sw + bang, "right")
    for text in item.get("wide", ()):
        if dwidth(text) <= width:
            return fit(text, width)
    return fit(item.get("text", ""), width)


# ---------------------------------------------------------------- inventory view
#
# The right pane of a project, a session or a remote-control session: one
# drill-down view of resolve.inventory (kind -> owner -> item). Line 1 says
# what is shown, line 2 the context size, line 3 the one thing that matters
# ("! " in warn color only when something needs doing), line 4 the column
# names; then the rows of the level shown, most tokens first. Inside a
# node the first row is its path ("‹ MCP servers › claude.ai Notion").

PATH_SEP = " › "
BACK_MARK = "‹"
BAR_FULL, BAR_EMPTY = "█", "░"
BAR_PART = " ▏▎▍▌▋▊▉"
INV_TOK = 7           # tokens column: "~138.5k"
INV_LEAD = 3          # before the name: fold mark, switch mark, space
INV_BAR = 10          # the widest bar of a row
INV_NOTE_MIN = 16     # the narrowest note column worth showing
MODE_WORD = {"project": "Project", "session": "Session", "remote": "Remote session"}
INV_KIND_WORD = {
    "group": "group", "plugin": "plugin", "source": "skill folder", "server": "MCP server",
    "tool": "MCP tool", "skill": "skill", "agent": "agent", "file": "CLAUDE.md file",
    "system": "system part", "buffer": "reserved space", "injection": "hook injection",
    "hook": "hook", "part": "", "turn": "reply", "compact": "compaction",
    "result": "tool result", "version": "",
}
INV_TEXT = (
    "The right pane of a project or a session is one list you go into, level by "
    "level: kind (MCP servers, Skills, Agents, CLAUDE.md, System, Hooks, Plugins, and "
    "for a session its Conversation), "
    "then who it comes from (a server, a plugin, a skill folder), then each item. "
    "enter or right goes into the selected row, left or backspace goes back. Every "
    "level is sorted by tokens, most first (s picks another column, S reverses); "
    "rows without a number come last. "
    "Needs attention, when there is something, is on top: only things you can act "
    "on (a restart would add or drop skills, agents, MCP servers or plugins; the "
    "session runs an older Claude Code; an MCP server failed; a plugin named in "
    "settings is not installed). A changed CLAUDE.md or memory file and a skill "
    "whose source is not found are shown in their groups, dim. Line 2 is the context: at start (a "
    "project: what a new session here starts with, from Claude Code's /context in "
    "the folder, hooks off) or now (a session: its last reply). ~ marks a number "
    "estimated from characters.")


def inv_label(n):
    """The name column of a node: a group with its count (invmod.label); a
    CLAUDE.md file shortened (see file_label)."""
    if n.label or (n.kind == "group" and n.children):
        return invmod.label(n)
    if n.kind == "file":
        return file_label(n.name, _INV_DIR[0])
    return n.name


_INV_DIR = [""]   # the short folder of the inventory being drawn (file_label)


def file_label(name, folder=""):
    """A memory file as the name column shows it: relative to the folder
    shown ("CLAUDE.md"), an auto-memory file of ~/.claude/projects as
    "MEMORY.md (auto memory)", else as given."""
    if folder and name.startswith(folder.rstrip("/") + "/"):
        return name[len(folder.rstrip("/")) + 1:]
    m = re.match(r"^~/\.claude/projects/[^/]+/memory/(.+)$", name)
    if m:
        return "%s (auto memory)" % m.group(1)
    return name


def inv_tokens(n):
    """The tokens column: '~6.1k', '·' without a number."""
    if n.tokens is None:
        return "·"
    return ("~" if n.estimate else "") + resolve.fmt_k(n.tokens)


def tok_bar(value, top, width):
    """A bar of value / top, width columns (eighth blocks; blank without a
    number)."""
    if width <= 0:
        return ""
    if not isinstance(value, int) or not isinstance(top, int) or value <= 0 or top <= 0:
        return " " * width
    eighths = max(1, int(round(8.0 * width * min(1.0, float(value) / top))))
    full, part = divmod(eighths, 8)
    return fit(BAR_FULL * full + (BAR_PART[part] if part else ""), width)


def common_state(nodes):
    """The state every node of a level shares (shown once, on the path row,
    and left out of the rows), or None."""
    states = {n.state for n in nodes}
    if len(nodes) >= 2 and len(states) == 1:
        s = next(iter(states))
        return s or None
    return None


def state_forms(n):
    """The state of a node, longest first: in full, its narrow form, then
    with the trailing parts dropped ("on, read-only, 1 skill" -> "on,
    read-only" -> "on")."""
    out = [clean(n.state)]
    if n.state_short:
        out.append(clean(n.state_short))
    k = switchable_count(n)
    if k:
        # a group with rows o can switch says how many, so it is clear
        # before opening it where the marks are
        extra = " \u00b7 %d switchable" % k
        first = out[0].split(",")[0]     # "28 on, 7 off" -> "28 on"
        out = [f + extra for f in out] + ([first + extra] if first != out[0] else []) + out
    text = clean(n.state)
    while True:
        cut = max(text.rfind(", "), text.rfind(": "), text.rfind("; "))
        if cut <= 0:
            break
        text = text[:cut]
        out.append(text)
    return out


def state_fit(n, width):
    """The longest form of a node's state that fits width (cut only when
    none does)."""
    forms = state_forms(n)
    return next((f for f in forms if dwidth(f) <= width), None) or fit(
        min(forms, key=dwidth), width)


def inv_layout(width, nodes, common=None):
    """Column widths of a level: {"name", "state", "bar", "note"}. The
    name gets what it needs first, then the state (each row then shows the
    longest form of its state that fits), then the bar; the note column
    only when the full bar fits too (it goes first when narrow)."""
    names = max([4] + [dwidth(clean(inv_label(n))) for n in nodes])
    if common is not None:
        full = 5
    else:
        full = max([5] + [dwidth(clean(n.state)) for n in nodes])
    base = width - INV_LEAD - INV_TOK - 2
    sw = min(full, max(6, base - names))   # 6: "+63.6k" fits
    use_short = sw < full
    nw = max(4, min(names, base - sw))
    extra = base - nw - sw
    bar = min(INV_BAR, extra - 1) if extra >= 4 else 0
    extra -= bar + 1 if bar else 0
    note = 0
    if bar == INV_BAR and any(n.note for n in nodes) and extra - 2 >= INV_NOTE_MIN:
        note = extra - 2
        # The switch mark column took one: a note a column or two too long
        # takes them from the bar instead of being left out.
        need = max(dwidth(clean(n.note)) for n in nodes)
        give = min(2, max(0, need - note))
        bar, note = bar - give, note + give
    return {"name": nw, "state": sw, "short": use_short, "bar": bar, "note": note}


def inv_state_text(n, lay, common=None):
    if common is not None:
        return ""
    return state_fit(n, lay["state"])


def inv_row_text(n, lay, top, width, common=None):
    """One row: mark (▸ when it has items below), switch mark (node_switch),
    name, state, tokens, bar, note."""
    mark = (CLOSED_MARK if n.children else " ") + switch_mark(node_switch(n)) + " "
    used = n.when_used if isinstance(n.when_used, int) and n.when_used \
        and not n.reserved and not n.tokens else None
    # A level whose rows all load only when used says so once (the path
    # row): its rows show that number in the tokens column.
    tok = resolve.fmt_k(used) if used and n.tokens is None and common is not None \
        and "when used" in common else inv_tokens(n)
    text = "%s%s %s %s" % (mark, fit(inv_label(n), lay["name"]),
                           fit(inv_state_text(n, lay, common), lay["state"]),
                           fit(tok, INV_TOK, "right"))
    words = "%s when used" % resolve.fmt_k(used) if used and tok == "·" else ""
    if words and not lay["note"] and width - dwidth(text) - 1 >= dwidth(words):
        # Nothing in the context until used: the bar's place says how much
        # then (the note column, which says it, is not shown).
        return fit(text + " " + words, width)
    if words and not lay["note"] and text.endswith(fit(tok, INV_TOK, "right")) \
            and width - dwidth(text) - 1 >= dwidth(" when used"):
        # A column or so short (the switch mark took one): the number goes
        # in the tokens column with "when used" after it, as in a level
        # whose rows all load only when used.
        return fit(text[:-INV_TOK] + fit(resolve.fmt_k(used), INV_TOK, "right")
                   + " when used", width)
    if lay["bar"]:
        text += " " + tok_bar(n.tokens if not n.reserved else None, top, lay["bar"])
    if lay["note"]:
        note = fit_clauses(clean(n.note), lay["note"])
        if note.endswith("…"):     # a cut note says less than none: the panel has it
            note = ""
        text += "  " + note
    return fit(text, width)


def _head_word(word, width, col, order):
    """A column name with ▲ (ascending) or ▼ (descending) when the rows
    are sorted by col; the word is shortened to keep the mark visible."""
    if order is None or order[0] != col:
        return word
    mark = SORT_DOWN if order[1] else SORT_UP
    if width and dwidth(word) + 1 > width:
        word = word[:max(0, width - 1)]
    return word + mark


def inv_header(lay, width, order=None, kind="inventory"):
    """Line 4: the column names; order (column, descending) marks the
    column the level is sorted by. In Context over time the name column
    is the turn (time order)."""
    first = "turn" if kind == "turns" else "name"
    text = " " * INV_LEAD + "%s %s %s" % (
        fit(_head_word(first, lay["name"], "name", order), lay["name"]),
        fit(_head_word("state", lay["state"], "state", order), lay["state"]),
        # The mark before the word: the column is right-aligned like its numbers.
        fit(("" if order is None or order[0] != "tokens" else
             SORT_DOWN if order[1] else SORT_UP) + "tokens", INV_TOK, "right"))
    if lay["bar"]:
        text += " " * (lay["bar"] + 1)
    if lay["note"]:
        text += "  " + _head_word("note", lay["note"], "note", order)
    return fit(text, width)


def inv_header_spans(lay, width):
    """[(start, end, column)] of the inventory header (mouse clicks)."""
    x = INV_LEAD
    out = [(0, x + lay["name"], "name")]
    x += lay["name"] + 1
    out.append((x - 1, x + lay["state"], "state"))
    x += lay["state"] + 1
    out.append((x - 1, x + INV_TOK, "tokens"))
    x += INV_TOK
    if lay["note"]:
        x += (lay["bar"] + 1 if lay["bar"] else 0) + 2
        out.append((x, width, "note"))
    return out


# ---------------------------------------------------------------- sorting
#
# Every table of the right pane sorts by any of its columns, both ways:
# s picks the next column (in the order they appear), S flips the order, a
# click on a column name sorts by it (again: flips). Numbers sort by value,
# words case-insensitive with numbers in them in number order; rows without
# a value go last both ways. The choice is kept per kind of table in
# ~/.cache/cck/tui.json ("sorts").

SORT_UP, SORT_DOWN = "▲", "▼"
# kind -> [(column id, word)] in the order they appear.
SORT_COLUMNS = {
    "inventory": [("name", "name"), ("state", "state"), ("tokens", "tokens"),
                  ("note", "note")],
    "turns": [("name", "turn"), ("state", "change"), ("tokens", "tokens"),
              ("note", "note")],
    "results": [("name", "name"), ("state", "turn"), ("tokens", "tokens"),
                ("note", "characters")],
    "disk": [("size", "size"), ("kind", "kind"), ("item", "item"), ("note", "note")],
    "unused": [("state", "state"), ("plugin", "plugin"), ("ver", "version"),
               ("latest", "newest"), ("uses", "used"), ("tok", "tokens"),
               ("source", "source")],
}
# kind -> (column, descending) when nothing was chosen.
SORT_DEFAULT = {"inventory": ("tokens", True), "turns": ("name", False),
                "results": ("tokens", True), "disk": ("size", True),
                "unused": ("tok", True)}
# Columns of numbers: s starts them most first; words start a to z.
SORT_NUMERIC = {("inventory", "tokens"), ("turns", "state"), ("turns", "tokens"),
                ("results", "tokens"), ("results", "note"), ("disk", "size"),
                ("unused", "uses"), ("unused", "tok")}
SORT_TABLE_WORD = {"inventory": "this list", "turns": "Context over time",
                   "results": "Largest tool results", "disk": "Disk usage",
                   "unused": "Unused plugins"}
# The plugin table's narrow column codes as SORT_COLUMNS names them.
PLUGIN_COL_ID = {"st": "state", "src": "source"}


def sort_word(kind, col):
    return dict(SORT_COLUMNS.get(kind, ())).get(col, col)


def sort_order_words(kind, col, desc):
    """'most first', 'a to z', 'oldest first'... of a sort."""
    if kind == "turns" and col == "name":
        return "newest first" if desc else "oldest first"
    if (kind, col) in SORT_NUMERIC:
        return "most first" if desc else "least first"
    if kind == "disk" and col == "size":
        return "largest first" if desc else "smallest first"
    return "z to a" if desc else "a to z"


def natural_key(text):
    """Case-insensitive, numbers in number order ("2.4k" before "82.9k",
    "turn 9" before "turn 10"); None for no text (it goes last)."""
    text = clean(text or "").strip().lower()
    if not text:
        return None
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p)
                 for p in re.split(r"(\d+)", text) if p)


def sort_rows(items, value, desc, pin=None):
    """items sorted by value(item) (None: no value, last in both
    directions), stable (ties keep the order given); pin(item) -> rank
    keeps lower ranks first whatever the order (Needs attention)."""
    ranks = {}
    for it in items:
        ranks.setdefault(pin(it) if pin is not None else 0, []).append(it)
    out = []
    for rank in sorted(ranks):
        group = ranks[rank]
        vals = [(value(it), it) for it in group]
        known = [x for x in vals if x[0] is not None]
        known.sort(key=lambda x: x[0], reverse=desc)
        out += [it for _, it in known] + [it for v, it in vals if v is None]
    return out


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _node_tokens(n):
    """A node's number: its tokens, else what it takes when used (shown
    in the tokens column in such a level), after every row with tokens."""
    if n.tokens is not None:
        return (1, n.tokens, n.when_used or 0)
    if n.when_used is not None:
        return (0, n.when_used, 0)
    return None


def _turn_change(n):
    r = n.ref if isinstance(n.ref, dict) else {}
    if n.kind == "compact":
        cp = r.get("compact") or {}
        pre, post = _int(cp.get("pre")), _int(cp.get("post"))
        return post - pre if pre is not None and post is not None else None
    return _int(r.get("change"))


def node_sort_value(kind, col, n):
    if col == "tokens":
        return _node_tokens(n)
    if kind == "turns":
        if col == "name":
            return 0   # the order given is time order (a stable sort keeps it)
        if col == "state":
            return _turn_change(n)
    if kind == "results":
        r = n.ref if isinstance(n.ref, dict) else {}
        if col == "note":
            return _int(r.get("chars"))
        if col == "state":
            return _int(r.get("turn"))
    if col == "name":
        return natural_key(inv_label(n))
    if col == "state":
        return natural_key(n.state)
    if col == "note":
        return natural_key(n.note)
    return None


def level_kind(node):
    """The sort kind of the level below node (None: the top), or None for
    a level with a fixed order (the Conversation group's two parts)."""
    key = node.key if node is not None else ""
    if key == "conversation":
        return None
    if key == "conversation/turns":
        return "turns"
    if key == "conversation/results":
        return "results"
    return "inventory"


def sort_level(nodes, kind, order, top=False):
    """A level of the inventory in order (column, descending). Ties keep
    the model's order (tokens, then name). At the top, Needs attention
    stays first; in Largest tool results, what is still in the context
    stays before what was compacted away."""
    col, desc = order
    if kind == "turns" and col == "name":
        return list(reversed(nodes)) if desc else list(nodes)
    pin = None
    if top:
        def pin(n):
            return 0 if n.group == "attention" and n.kind == "group" else 1
    elif kind == "results":
        def pin(n):
            return 1 if n.state_short == "compacted" else 0
    return sort_rows(nodes, lambda n: node_sort_value(kind, col, n), desc, pin)


def disk_sort_value(col, item, size, kinds=None):
    if col == "size":
        return _int(size)
    if col == "kind":   # by the words shown (a narrow pane: the short ones)
        return natural_key((kinds or DISK_KIND).get(item.kind, item.kind))
    if col == "item":
        return natural_key(item.label)
    if col == "note":
        return natural_key(disk.note_text(item))
    return None


def sort_disk(items, sizes, order, width=None):
    """Disk items in order (column, descending); ties by name. width: the
    pane's, so the kind column sorts by the words it shows."""
    col, desc = order
    kinds = DISK_KIND if width is None or dict(disk_cols(width))["kind"] >= 12 \
        else DISK_KIND_SHORT
    items = sorted(items, key=lambda it: (natural_key(it.label) or (), it.id))
    return sort_rows(items, lambda it: disk_sort_value(col, it, sizes.get(it.id), kinds),
                     desc)


def _version_value(v):
    return None if unk(v) is not None or v is None else natural_key(str(v))


def plugin_sort_value(col, st):
    p = st.plugin
    if col == "state":
        return natural_key(word_mark(st.mark))
    if col == "plugin":
        return natural_key(p.name)
    if col == "ver":
        return _version_value(p.version)
    if col == "latest":
        return _version_value(p.latest)
    if col == "uses":
        return _int(getattr(st.usage, "count", None))
    if col == "tok":
        return _int(st.tokens)
    if col == "source":
        return natural_key(word_src(st.src))
    return None


def sort_plugins(states, order):
    """Plugin states (Unused plugins) in order (column, descending); ties
    by name."""
    col, desc = order
    states = sorted(states, key=lambda st: (st.plugin.name.lower(), st.plugin.id))
    return sort_rows(states, lambda st: plugin_sort_value(col, st), desc)


def inv_path_text(names, node, lay, width, common=None):
    """The first row inside a node: where you are, what every row below
    shares (once), and the node's tokens in the tokens column."""
    tok = fit(inv_tokens(node), INV_TOK, "right")
    room = INV_LEAD + lay["name"] + 1 + lay["state"]
    tail = "   all " + common if common else ""
    names = list(names)
    head = BACK_MARK + " " + PATH_SEP.join(names)
    after = ""
    if dwidth(head + tail) > room:
        # after the tokens, in the bar and note room, when it fits there
        if tail and dwidth(head) <= room and \
                width - room - 1 - INV_TOK >= dwidth(tail):
            after = tail
        tail = ""   # else: every row's state is in its bottom panel
    if dwidth(head) > room:
        # A long path takes the room of the bar and note, tokens after it.
        wide = width - INV_TOK - 1
        while len(names) > 1 and dwidth(head) > wide:
            names.pop(0)
            head = BACK_MARK + " …" + PATH_SEP + PATH_SEP.join(names)
        hw = max(room, min(wide, dwidth(head)))
        if common and width - hw - 1 - INV_TOK >= dwidth("   all " + common):
            after = "   all " + common
        return fit(fit(head, hw) + " " + tok + after, width)
    return fit(fit(head + tail, room) + " " + tok + after, width)


def _short_dir(d):
    """A folder as the inventory names files in it ("~/cck")."""
    h = sources.home()
    if d and h and (d == h or d.startswith(h.rstrip("/") + "/")):
        return "~" + d[len(h.rstrip("/")):]
    return d or ""


def node_at(nodes, path):
    """(node, [nodes from the top down]) of a path of keys, or (None, [])
    when a key is not there any more."""
    trail, level = [], nodes
    for key in path:
        n = next((x for x in level if x.key == key), None)
        if n is None:
            return None, []
        trail.append(n)
        level = n.children
    return (trail[-1] if trail else None), trail


def _search_extra(n):
    """More text / finds a row by: a plugin's id and description (what it
    does) and a skill's description when its note does not have it."""
    st = n.target if isinstance(n.target, PluginState) else None
    if st is not None:
        p = st.plugin
        return " ".join(x for x in (p.id, p.description or "") if isinstance(x, str))
    desc = getattr(n.ref, "description", None)
    return desc if isinstance(desc, str) else ""


def inv_find(nodes, terms):
    """[(node, [parent nodes])] of every node that matches the search
    terms (name, state, note), each once, depth first; the Needs attention
    group's items are found in their own groups."""
    out, seen = [], set()

    def walk(ns, parents):
        for n in ns:
            if n.group == "attention" and n.kind == "group":
                continue
            if id(n) not in seen and resolve.matches(terms, n.name, n.state, n.note,
                                                     _search_extra(n)):
                seen.add(id(n))
                out.append((n, parents))
            walk(n.children, parents + [n])
    walk(nodes, [])
    return out


def inv_rows(inv, path, width, query="", sorts=None):
    """(rows, layout) of the level of inv at path (a list of node keys).
    Rows: {"kind": "node", "node", "key", "sel", "text"} and, inside a
    node, a first {"kind": "path"} row; with a query, every match in the
    whole tree ({"kind": "node", "parents"}: enter goes there). sorts:
    {kind: (column, descending)} (SORT_DEFAULT for a kind not in it); the
    layout says the sort used ("sort": (kind, order), kind None: fixed)."""
    _INV_DIR[0] = _short_dir(inv.dir)
    sorts = sorts or {}
    if query:
        terms = resolve.query_terms(query)
        found = inv_find(inv.nodes, terms)
        order = sorts.get("inventory", SORT_DEFAULT["inventory"])
        found = sort_rows(found, lambda x: node_sort_value(
            "inventory", order[0], x[0]), order[1])
        nodes = [n for n, _ in found]
        lay = inv_layout(width, nodes)
        lay["note"] = 0
        lay["sort"] = ("inventory", order)
        top = max([n.tokens for n in nodes if n.tokens is not None and not n.reserved]
                  or [0])
        rows = []
        for n, parents in found:
            text = inv_row_text(n, lay, top, width)
            where = PATH_SEP.join(p.name for p in parents)
            rows.append({"kind": "node", "sel": True, "key": n.key, "node": n, "lay": lay,
                         "parents": parents, "where": where, "text": text})
        if not rows:
            rows.append({"kind": "empty", "sel": False, "text": fit(
                "  nothing here matches %r" % query, width)})
        return rows, lay
    node, trail = node_at(inv.nodes, path)
    level = node.children if node is not None else inv.nodes
    common = common_state(level) if node is not None else None
    lay = inv_layout(width, level, common)
    kind = level_kind(node)
    order = sorts.get(kind, SORT_DEFAULT.get(kind)) if kind else None
    if kind is not None:
        level = sort_level(level, kind, order, top=node is None)
    lay["sort"] = (kind, order)
    top = max([n.tokens for n in level if n.tokens is not None and not n.reserved] or [0])
    rows = []
    if node is not None:
        rows.append({"kind": "path", "sel": False, "key": node.key, "node": node,
                     "common": common, "text": inv_path_text(
                         [n.name for n in trail], node, lay, width, common)})
    for n in level:
        rows.append({"kind": "node", "sel": True, "key": n.key, "node": n, "lay": lay,
                     "common": common, "text": inv_row_text(n, lay, top, width, common)})
    if not level:
        rows.append({"kind": "empty", "sel": False, "text": fit(
            "  nothing listed here", width)})
    return rows, lay


def inv_title(mode, name, folder, width, search):
    """Line 1: 'Session · <name> · <folder>' and '/ search' at the end."""
    word = MODE_WORD.get(mode, "Project")
    sw = dwidth(search)
    room = width - sw - 3
    head = "%s · %s" % (word, clean(name))
    title = head + " · " + folder if folder else head
    if dwidth(title) > room:
        title = head
    return fit(" " + fit(title, room).rstrip(), width - sw) + search


def fit_clauses(text, width):
    """text in width columns: trailing ": ..." and "; ..." parts dropped
    first (the reason after the point), cut only if still too long."""
    while dwidth(text) > width:
        cut = max(text.rfind(": "), text.rfind("; "), text.rfind(" ("))
        if cut <= 0:
            break
        text = text[:cut]
    return fit(text, width)


def ctx_bar_line(used, cmax, when, why, width, measuring=None, max_why=""):
    """Line 2: '142k of 400k now  ███░░░  35%', or why there is no number.
    max_why: why the window is not known although /context measured one."""
    if used is None:
        if measuring:
            return fit_clauses(" " + measuring, width)
        return fit_clauses(" tokens %s: %s" % (when, why), width)
    text = " %s%s %s" % (resolve.fmt_k(used), " of " + resolve.fmt_k(cmax)
                         if isinstance(cmax, int) and cmax else "", when)
    if not isinstance(cmax, int) or not cmax:
        forms = [" (window size %s)" % ("not known: " + max_why if max_why else
                                         "being measured" if measuring else "not measured")]
        if max_why:
            forms.append(" (window size not known; e says why)")
            forms.append(" (window size not known)")
        extra = next((x for x in forms if dwidth(text + x) <= width), "")
        return fit(text + extra, width)
    pct = "%3d%%" % int(round(100.0 * used / cmax))
    bw = min(40, width - dwidth(text) - dwidth(pct) - 5)
    if bw < 5:
        return fit(text + "  " + pct.strip(), width)
    eighths = int(round(8.0 * bw * min(1.0, float(used) / cmax)))
    full, part = divmod(eighths, 8)
    bar = BAR_FULL * full + (BAR_PART[part] if part else "")
    bar += BAR_EMPTY * (bw - dwidth(bar))
    return fit("%s  %s %s" % (text, bar, pct), width)


def node_kind_word(n):
    if n.kind == "group":
        return ""
    return INV_KIND_WORD.get(n.kind, n.kind)


def _split_text(n):
    parts = []
    if n.at_start is not None and n.when_used is not None:
        parts.append("%s at start" % resolve.fmt_k(n.at_start))
        parts.append("%s when used" % resolve.fmt_k(n.when_used))
    return ", ".join(parts)


def node_panel(n, parent, width, inv=None, home=None, off=None):
    """The bottom panel of a row: what it is (and where), the one point
    that matters ("! " when it needs attention), the tokens and keys.
    off: an MCP server that is off (True) or on (False) for this folder
    (o switches it), None when cck cannot switch it."""
    ref = n.ref
    if inv is not None and inv.mode == "remote" and isinstance(ref, TokenRow) \
            and _remote_row_key(ref) is not None:
        return token_row_panel(ref, width, home)
    word = node_kind_word(n)
    name = " ".join(n.name.split()) if n.group == "conversation" else n.name
    head = ["%s %s" % (word, name) if word else inv_label(n)]
    if parent is not None and parent.kind != "group":
        head.append("in " + parent.name)
    state = n.state or (common_state(parent.children) if parent is not None else None) \
        or ""
    warn = bool(n.attention)
    if n.kind == "group" and n.group == "attention" and inv is not None and inv.headline:
        key = [inv.headline] + list(inv.headline_forms) + [state or "needs attention"]
        warn = bool(inv.warn)
    elif n.attention:
        key = [n.attention + (": " + state if state and state not in n.attention else ""),
               n.attention, state or "needs attention"]
    elif n.state == invmod.CHANGED_STATE[0]:
        # nothing to act on: said plainly, dim (no "!")
        key = list(invmod.CHANGED_KEYS)
    elif n.state == invmod.NOT_FOUND_STATE[0]:
        key = list(invmod.NOT_FOUND_KEYS)
    elif n.kind in ("turn", "compact", "result") and n.detail:
        # a reply, compaction or tool result: its first sentence says it all
        first = n.detail.split(". ")[0].rstrip(".")
        key = [first]
        if re.search(r" \([^)]*\)", first):
            first = re.sub(r" \([^)]*\)", "", first)
            key.append(first)
        while True:
            cut = max(first.rfind(" ("), first.rfind(", "), first.rfind("; "))
            if cut <= 0:
                break
            first = first[:cut]
            key.append(first)
        key.append(state or first)
    elif off is True:
        key = ["off for this folder only (%s): o turns it back on" % state,
               "off for this folder only: o turns it on", "off here"]
    else:
        first = n.detail.split(". ")[0].rstrip(".") if n.detail else ""
        key = [x for x in (state, first, n.note) if x][:2] or [word or "group"]
    facts = []
    # The note starts with what loads only when used ("1.2k more when
    # used"); said here once, with the tokens.
    note = re.sub(r"^[~0-9.,k]+ (more )?when used(; )?", "", n.note)
    used = resolve.fmt_k(n.when_used) if isinstance(n.when_used, int) and n.when_used \
        and not n.reserved else None
    if n.tokens is not None:
        num = ("~" if n.estimate else "") + "{:,}".format(n.tokens)
        if n.reserved:
            facts.append(["%s tokens kept free" % num, "%s kept free" % resolve.fmt_k(
                n.tokens)])
        else:
            facts.append(["%s tokens in context, %s more when used" % (num, used)
                          if used else "%s tokens" % num, "%s tokens" % inv_tokens(n)])
    elif used:
        facts.append(["%s tokens when used (none before)" % used, "%s when used" % used])
    if n.estimate:
        facts.append(["~: estimated from characters", "~ estimate"])
    if note and note not in key:
        facts.append([note])
    if n.children:
        facts.append(["enter: %s" % _plural(len(n.children), "item"), "enter: items"])
    facts.append(["e explains it", "e: more"])
    return panel_lines(head, key, facts, width, warn=warn)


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

    def __init__(self, background=False, context=None):
        self.background = background
        # Run Claude Code's /context for the project shown (Context at
        # start, plugin and MCP tokens): on in the curses UI, off by default
        # in tests (each run is a claude process).
        self.context = background if context is None else context
        self._lock = threading.Lock()
        self.version = 0
        self._resets = 0
        self.reset()

    def reset(self):
        sources.reset_memo()
        remote.forget_failures()
        self._resets += 1
        self._ctx_fresh = set()   # dirs /context ran in since this reset (r)
        self._inv_last = {}       # place -> the last Inventory made of it
        self._inv_running = {}    # place -> key of its last inventory build
        with self._lock:
            self._jobs = {}   # key -> job dict; threads of older jobs are ignored
            self._stale = {}  # key -> done job of before refresh(), shown until redone
            self.version += 1
        self._projects = None
        if self.background:
            # "claude plugin list" (about 0.6 s; most data waits for it),
            # then "plugin details" (seconds when not cached), and the
            # bundled-skill check (seconds per executable when not cached)
            # start before anything asks for them.
            resolve.prefetch_list(details=True)
            resolve.prefetch_bundled()

    def refresh(self):
        """Compute everything again from the files, keeping what claude
        printed (plugin list, details) and showing the old values until
        the new ones are ready, without the loading spinner. File reads are
        memoized by size and mtime, so changed files are read again."""
        with self._lock:
            # A job the last refresh started may still run (a busy session
            # changes its transcript every poll): keep the value shown
            # before it, or the view stays empty while the session works.
            stale = {k: j for k, j in self._stale.items()
                     if k in self._jobs and not self._jobs[k]["done"]}
            stale.update({k: j for k, j in self._jobs.items()
                          if j["done"] and j["error"] is None})
            self._stale = stale
            # Disk sizes stay until r (reset): sizing gigabytes again every
            # time a session writes its transcript would be wasted work.
            self._jobs = {k: j for k, j in self._jobs.items()
                          if k[:2] == ("disk", "size") and j["done"]}
            self.version += 1
        self._projects = None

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
        if not job["done"]:
            old = self._stale.get(key)
            return old["value"] if old is not None else None
        return job["value"]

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
            kinds = {k[0] for k, j in self._jobs.items()
                     if not j["done"] and k not in self._stale}
        return [k for k in LOADING if k in kinds]

    def pending(self):
        """True while any job runs, quiet refresh jobs included."""
        with self._lock:
            return any(not j["done"] for j in self._jobs.values())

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
        ctx = self._peek(("context-start", d))
        for st in ov.states:
            known, tokens = resolve.cached_tokens(st)
            st.tokens = tokens if known or done else PENDING
            st.tokens_max = None
            st.context = None
            if isinstance(ctx, resolve.ContextStart) and st.effective is True:
                st.context = resolve.context_plugin(ctx, st.plugin.name)
            if st.context and st.plugin.mcp_servers:
                # "plugin details" cannot count MCP tools: /context can.
                if st.context["start"] is not UNKNOWN:
                    st.tokens = st.context["start"]
                else:
                    st.tokens = UNKNOWN
                    st.tokens_max = st.context["skills"] + st.context["agents"] \
                        + st.context["mcp_all"]
        return ov

    def _peek(self, key):
        """The value of a finished job (or the one shown from before
        refresh()), without starting it; None if there is none."""
        with self._lock:
            job = self._jobs.get(key)
            if job is not None and job["done"] and job["error"] is None:
                return job["value"]
            old = self._stale.get(key)
            return old["value"] if old is not None else None

    def context_start(self, d):
        """resolve.context_start of d (Claude Code's /context, cached on
        disk), None while it runs; after r (reset) it runs again."""
        if not self.context:
            return None
        refresh = self._resets > 1 and d not in self._ctx_fresh
        self._ctx_fresh.add(d)
        return self._get(("context-start", d), lambda: resolve.context_start(d, refresh))

    def measure_untrusted(self, d):
        """m, after y: run /context in d although sources.context_trust
        does not allow it on its own; the result replaces the shown one."""
        key = ("context-start", d)
        with self._lock:
            self._jobs.pop(key, None)
        self._ctx_fresh.add(d)
        return self._get(key, lambda: resolve.context_start(d, True, allow_untrusted=True))

    def loaded(self, key):
        """True if the job of key has finished (or a value from before
        refresh() is still shown), without starting it."""
        with self._lock:
            job = self._jobs.get(key)
            return (job is not None and job["done"] and job["error"] is None) \
                or key in self._stale

    def groups(self, states=None, d=None):
        """User, account and bundled skill groups, with the skillOverrides
        values of directory d, cached per directory."""
        return self._get(("skills", d), lambda: resolve.extra_skill_groups(states, d))

    def hooks(self, d, states=None):
        """resolve.hook_table of directory d (runs: its newest session)."""
        return self._get(("hooks", d), lambda: resolve.hook_table(d, states=states))

    def mcp(self, d, states=None):
        """resolve.mcp_table of directory d (last session: its newest one)."""
        return self._get(("mcp", d), lambda: resolve.mcp_table(d, states=states))

    def session_hooks(self, s):
        """resolve.hook_table of a session's directory, with the runs of its
        own transcript ([] without a directory)."""
        if not s.cwd:
            return []
        return self._get(("hooks", "session", s.session_id), lambda: resolve.hook_table(
            s.cwd, transcript=s.transcript or ""))

    def session_context(self, s):
        """resolve.context_table of a session (sizes only), cached per
        session id."""
        return self._get(("context", s.session_id), lambda: resolve.context_table(s))

    def token_usage(self, d, s=None):
        """resolve.token_usage of folder d, or of session s in it: None while
        /context runs (or the transcript is read). Without /context in this
        loader (tests) the numbers are unknown."""
        ctx = self.context_start(d) if self.context else UNKNOWN
        if ctx is None:
            return None
        parts = None
        if s is not None:
            parts = self._get(("token-parts", s.session_id),
                              lambda: resolve.session_token_parts(s.transcript))
            if parts is None:
                return None
        key = (d, s.session_id if s else None, id(ctx), id(parts))
        memo = self.__dict__.setdefault("_token_memo", {})
        if key not in memo:
            u = resolve.token_usage(d, ctx, s.session_id if s else None, parts)
            u.transcript = s.transcript if s else None
            memo.clear()
            memo[key] = (ctx, parts, u)   # ctx and parts kept: their ids stay unique
        return memo[key][2]

    def remote_sessions(self):
        """The running remote-control sessions (remote.find_sessions: reads
        /proc only), or None while they are looked for."""
        return self._get(("remote-list",), remote.find_sessions)

    def remote_measure(self, sess, force=False):
        """remote.measure of a running remote-control session, in the
        background (None while it runs). Without /context in this loader
        (tests) only a cached result. force: m after y (folder not
        trusted): measure again even so."""
        if not self.context:
            return remote.measure(sess, cache_only=True)
        key = ("remote-measure", sess["pid"], sess["cwd"])
        if force:
            with self._lock:
                self._jobs.pop(key, None)
                self._stale.pop(key, None)
            return self._get(key, lambda: remote.measure(sess, refresh=True,
                                                         allow_untrusted=True))
        return self._get(key, lambda: remote.measure(sess))

    def remote_usage(self, sess, name=None):
        """resolve.remote_token_usage of a running remote-control session:
        None while the folder's /context runs."""
        d = sess["cwd"]
        ctx = self.context_start(d) if self.context else UNKNOWN
        if ctx is None:
            return None
        entry = self.remote_measure(sess)
        prev = remote.previous(d, entry) if isinstance(entry, dict) and "why" not in entry \
            else None
        pub = dict(remote.public(sess), name=name)
        return resolve.remote_token_usage(d, ctx, pub, entry, prev)

    def inventory(self, d, detail=None, remote_sess=None, name=None):
        """(Inventory or None while it is made, measuring) of folder d (a
        project), of a session in it (detail: its SessionDetail) or of a
        running remote-control session in it. While /context runs it is
        made without numbers (measuring True), then again with them; until
        a new one is ready the last one of the same place is returned."""
        ctx = self.context_start(d) if self.context else UNKNOWN
        measuring = ctx is None
        if measuring:
            ctx = UNKNOWN
        sid = detail.session.session_id if detail is not None else None
        place = (d, sid, remote_sess["pid"] if remote_sess else None)
        last = self.__dict__.setdefault("_inv_last", {})
        ov = self.overview(d)
        if ov is None:
            return last.get(place), measuring
        entry = pub = prev = None
        if remote_sess is not None:
            entry = self.remote_measure(remote_sess)
            if isinstance(entry, dict) and "why" not in entry:
                prev = remote.previous(d, entry)
            pub = dict(remote.public(remote_sess), name=name)
        done = self.loaded(("tokens", d))

        def job():
            usage = None
            if remote_sess is not None:
                usage = resolve.remote_token_usage(d, ctx, pub, entry, prev)
            return resolve.inventory(d, ctx, detail, states=ov.states, usage=usage)
        # The entry by value: without /context in the loader (tests) each
        # remote_measure call reads the cache into a new dict. The other
        # inputs by a serial number of the object (never reused, unlike id()).
        ekey = json.dumps(entry, sort_keys=True, default=str) if entry is not None else None
        key = ("inventory",) + place + (self._serial(ctx), self._serial(detail), ekey,
                                        self._serial(ov), done)
        # One build of a place at a time: while one runs, newer inputs wait
        # for it (its result is shown meanwhile), then only the latest of
        # them is built. A large session's build reads its whole transcript.
        running = self.__dict__.setdefault("_inv_running", {})
        prev = running.get(place)
        if prev is not None and prev != key:
            with self._lock:   # a refresh moves a running job to _stale
                pj = self._jobs.get(prev) or self._stale.get(prev)
            if pj is not None and not pj["done"]:
                return last.get(place), measuring
            if pj is not None and pj["error"] is None and pj["value"] is not None:
                last[place] = pj["value"]
        running[place] = key
        inv = self._get(key, job)
        if inv is not None:
            last[place] = inv
        return last.get(place), measuring

    def _serial(self, obj):
        """A number for obj that no other object gets (the object is kept
        while its number is in use, so its id cannot be reused); None for
        None."""
        if obj is None:
            return None
        serials = self.__dict__.setdefault("_serials", {})
        hit = serials.get(id(obj))
        if hit is not None and hit[0] is obj:
            return hit[1]
        self._next_serial = getattr(self, "_next_serial", 0) + 1
        if len(serials) > 512:   # forget the oldest; their objects may go
            for k in list(serials)[:256]:
                del serials[k]
        serials[id(obj)] = (obj, self._next_serial)
        return self._next_serial

    def disk(self):
        """The disk items without sizes (fast), or None while they load."""
        return self._get(("disk",), lambda: disk.items(sizes=False))

    def disk_size(self, item):
        """The size of one disk item (its own background job; a large
        directory never holds up the others or the UI), or None."""
        return self._get(("disk", "size", item.id), lambda: disk.item_size(item))

    def badge(self, d):
        return resolve.project_badge_plugins(d)

    def explain(self, name, d):
        return resolve.explain(name, d)

    def home(self):
        return sources.home()


# ---------------------------------------------------------------- app state

RELOADING = "reloading…"
UNUSED_TEXT = ("Unused plugins: on in ~ (user settings), never used (pluginUsage 0), "
               "with skills or tokens; most tokens first. Candidates only. o turns "
               "the selected one off everywhere. LSP-only, built-in and account "
               "plugins are not listed.")


def _tail_fit(head, text, width):
    """head + the end of text, at most width columns."""
    tail, w = "", width - dwidth(head)
    for ch in reversed(clean(text)):
        if dwidth(ch + tail) > w:
            break
        tail = ch + tail
    return head + tail


def load_sorts(prefs):
    """{kind: (column, descending)} remembered in ui_prefs ("sorts"), the
    defaults for the rest; an older "disk_sort" (size / name) still
    counts."""
    out = dict(SORT_DEFAULT)
    old = prefs.get("disk_sort")
    if old in disk.SORTS:
        out["disk"] = ("size", True) if old == "size" else ("item", False)
    saved = prefs.get("sorts")
    for kind, v in (saved.items() if isinstance(saved, dict) else ()):
        cols = dict(SORT_COLUMNS.get(kind, ()))
        if isinstance(v, (list, tuple)) and len(v) == 2 and v[0] in cols and \
                v[1] in ("asc", "desc"):
            out[kind] = (v[0], v[1] == "desc")
    return out


class App:
    def __init__(self, start_dir=None, loader=None):
        self.loader = loader or Loader()
        self.home = self.loader.home()
        self.start_dir = os.path.abspath(start_dir) if start_dir else None
        self.focus = "left"
        self.left_sel = 0
        self.right_sel = 0
        self.right_top = 0
        self._sel_mark = None      # (where, index, row id) of the selected right row
        self._sel_lost = False     # that row went away in a rebuild (see _keep_sel)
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
        self._shown = []           # (screen row, right-pane row) at the last render
        self._why_from = 1         # first detail panel line that says why
        self._panel_roles = None   # project panel: role of each line
        self._page = {"left": 10, "right": 10, "overlay": 10}   # rows at the last render
        self._restore = None       # (left item id, right row id) to reselect after r
        self.toggle_plan = None    # the plugin on/off question being asked (o)
        self.delete_plan = None    # the disk row being asked about (x)
        self.measure_plan = None   # the untrusted folder /context would run in (m)
        self.mcp_plan = None       # the MCP server on/off question being asked (o)
        self.profile_plan = None   # the profile being offered (p, remote-control)
        self.inv_paths = {}        # left item id -> [node keys]: the level of the right
                                   # pane shown for it (each item keeps its own)
        self._inv_lays = {}        # pane width -> column layout of the rows made last
        self.sorts = load_sorts(sources.ui_prefs())   # kind -> (column, descending)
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
        sessions = details = UNKNOWN
        try:
            sessions = self.loader.sessions()   # None while loading
            details = None if sessions is None else self.loader.session_details()
        except Exception as e:   # a failed job: unknown, and say why (keys still work)
            self.status = "error loading sessions: %s" % e
        # Rebuild when a new list or new details arrive (a refresh keeps
        # showing the old objects until then), not only when loading ends.
        get = getattr(self.loader, "remote_sessions", None)
        try:
            found = get() if get is not None else None
        except Exception:   # /proc unreadable: none listed
            found = None
        state = (id(sessions), id(details), id(found))
        if state == self._synced and not force:
            return
        self._synced = state
        self.sessions, self.details = sessions, details
        keep = self._item_id(self.current()) if getattr(self, "items", None) else None
        self.items = left_items(self.projects, _with_stale_diffs(sessions, details),
                                self.home, self.badges, loading=details is None,
                                tools=self.tools(), remotes=self.remote_items())
        # Sessions arriving move the items below them (the TOOLS section):
        # the selected item stays selected.
        at = next((i for i, it in enumerate(self.items)
                   if it["sel"] and keep is not None and self._item_id(it) == keep), None)
        if at is not None:
            self.left_sel = at
        elif not self.items[min(self.left_sel, len(self.items) - 1)]["sel"]:
            self.left_sel = next((i for i, it in enumerate(self.items) if it["sel"]), 0)
        self._apply_restore()

    @staticmethod
    def _item_id(it):
        if it is None:
            return None
        if it["kind"] == "project":
            return ("project", os.path.realpath(it["project"].path))
        if it["kind"] == "tool":
            return ("tool", it["tool"])
        if it["kind"] == "remote":
            return ("remote", it["remote"]["pid"])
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
        # Done only when every job is (the ones right_rows just started
        # included): a session's Hooks and Context groups load after its
        # diff, in either order, and one arriving moves the rows below it.
        # A key the user presses ends the restore.
        done = not getattr(self.loader, "pending", self.loader.busy)()
        if i is not None:
            self.right_sel = i
        if done:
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
        if it["kind"] == "tool":
            return self.home   # tools work on user settings, as seen in ~
        if it["kind"] == "remote":
            return it["remote"]["cwd"]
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
        # By id, not identity: after a refresh the new session list can
        # arrive before the new details, which hold the old Session objects.
        sid = it["session"].session_id
        for d in self.details:
            if d.session.session_id == sid:
                return d
        return None

    # -------------------------------------------------- tools
    def tools(self):
        """[(tool id, left pane label)] of the TOOLS section."""
        return [("unused", self.unused_label()), ("disk", self.disk_label())]

    def remote_items(self):
        """[(remote-control session dict, name or None)] of the running
        remote-control sessions (the SESSIONS section lists them); named
        like the session list names it (the id stays in memory)."""
        get = getattr(self.loader, "remote_sessions", None)
        try:
            found = get() if get is not None else None
        except Exception:   # /proc unreadable: none listed
            found = None
        out = []
        for r in found or []:
            if not r.get("cwd"):
                continue
            s = next((x for x in self.sessions if r.get("session_id")
                      and x.session_id == r["session_id"]), None) \
                if isinstance(getattr(self, "sessions", None), list) else None
            out.append((r, session_name(s) if s is not None else None))
        return out

    def place(self):
        """{"mode": "project" | "session" | "remote", "dir", "name", and
        "session" (Session), "detail", "remote" (dict)} of the project or
        session selected in the left pane, or None (a tool, nothing)."""
        it = self.current()
        if it is None or it["kind"] in ("tool", "header", "info", "blank"):
            return None
        if it["kind"] == "project":
            p = it["project"]
            name = "home" if self._is_home(p.path) else os.path.basename(
                p.path.rstrip("/")) or p.path
            return {"mode": "project", "dir": p.path, "name": name, "exists": p.exists}
        if it["kind"] == "remote":
            r = it["remote"]
            return {"mode": "remote", "dir": r["cwd"], "remote": r, "exists": True,
                    "name": it.get("name") or remote_short(r),
                    "label": it.get("name")}
        s = it["session"]
        return {"mode": "session", "dir": s.cwd, "session": s, "name": session_label(s),
                "detail": self.current_detail(), "exists": bool(s.cwd)}

    def inventory(self):
        """(Inventory or None, why there is none, measuring) of the place
        shown (see place)."""
        pl = self.place()
        if pl is None:
            return None, "", False
        try:
            if pl["mode"] == "session":
                if pl["detail"] is None:
                    return None, ("loading skills…" if self.details is None else
                                  "not compared: the session list could not be read"), False
                if not pl["dir"]:
                    return None, "this session has no folder", False
                inv, measuring = self.loader.inventory(pl["dir"], detail=pl["detail"])
            elif pl["mode"] == "remote":
                inv, measuring = self.loader.inventory(pl["dir"], remote_sess=pl["remote"],
                                                       name=pl.get("label"))
            else:
                if not pl["exists"]:
                    return None, "this folder no longer exists (Disk usage lists its " \
                                 "data)", False
                inv, measuring = self.loader.inventory(pl["dir"])
        except Exception as e:   # shown in the pane, keys still work
            return None, "error: %s" % e, False
        return inv, "loading…", measuring

    def inv_path(self):
        """The level shown for the selected item: a list of node keys,
        kept per left item ([] = the top)."""
        return self.inv_paths.setdefault(self._item_id(self.current()), [])

    def _inv_rows(self, width):
        inv, why, _ = self.inventory()
        if inv is None:
            self._inv_lays[width] = None
            return [{"kind": "empty", "sel": False, "text": fit("  " + why, width)}]
        path = self.inv_path()
        node, trail = node_at(inv.nodes, path)
        if path and node is None:
            # What was shown is gone (a refresh): the deepest level still there.
            while path and node_at(inv.nodes, path)[0] is None:
                path.pop()
        # One level may hold thousands of rows (a long session's turns) and
        # a screen asks for them several times: the last few are kept.
        key = (id(inv), tuple(path), width, self.query, tuple(sorted(self.sorts.items())))
        memo = self.__dict__.setdefault("_inv_rows_memo", {})
        if key in memo and memo[key][0] is inv:
            rows, lay = memo[key][1]
            _INV_DIR[0] = _short_dir(inv.dir)
        else:
            rows, lay = inv_rows(inv, path, width, self.query, self.sorts)
            if len(memo) > 8:
                memo.clear()
            memo[key] = (inv, (rows, lay))
        self._inv_lays[width] = lay
        return rows

    def _inv_parent(self, row):
        """The node above a row: the level shown, or a search match's parent."""
        if row.get("parents") is not None:
            return row["parents"][-1] if row["parents"] else None
        inv = self.inventory()[0]
        return node_at(inv.nodes, self.inv_path())[0] if inv is not None else None

    def _tool(self):
        """The selected tool id, or None."""
        it = self.current()
        return it["tool"] if it is not None and it["kind"] == "tool" else None

    def disk_items(self):
        """(items without sizes, {id: size or None while it is computed}),
        or (None, {}) while the list loads."""
        get = getattr(self.loader, "disk", None)
        items = get() if get is not None else disk.items(sizes=False)
        if items is None:
            return None, {}
        size_of = getattr(self.loader, "disk_size", disk.item_size)
        sizes = {it.id: it.size if it.size is not None else size_of(it) for it in items}
        return items, sizes

    def disk_label(self):
        """'Disk usage (1.1 GB)': '(…)' while sizes load, '(>=1.1 GB)' when
        some could not be read. Nothing is sized until the tool is shown."""
        loaded = getattr(self.loader, "loaded", None)
        if loaded is None or not loaded(("disk",)):
            return "Disk usage"
        try:
            items, sizes = self.disk_items()
        except Exception:   # the right pane says why
            return "Disk usage (unk)"
        if items is None or any(v is None for v in sizes.values()):
            return "Disk usage (…)"
        known, unknown = disk.total(items, sizes)
        return "Disk usage (%s%s)" % (">=" if unknown else "", disk.fmt_size(known))

    def _disk_rows(self, width):
        items, sizes = self.disk_items()
        if items is None:
            return [{"kind": "empty", "sel": False, "text": fit("  listing…", width)}]
        if self.query:
            terms = resolve.query_terms(self.query)
            items = [i for i in items if resolve.matches(
                terms, i.label, i.path, DISK_KIND.get(i.kind, i.kind), disk.note_text(i))]
            if not items:
                return [{"kind": "empty", "sel": False, "text": fit(
                    "  no disk item matches %r" % self.query, width)}]
        if not items:
            return [{"kind": "empty", "sel": False, "text": fit(
                "  no Claude Code data found", width)}]
        return [{"kind": "disk", "sel": True, "key": i.id, "item": i, "size": sizes[i.id],
                 "text": disk_row_text(i, sizes[i.id], width)}
                for i in sort_disk(items, sizes, self.sorts["disk"], width)]

    def unused_states(self):
        """resolve.unused_from_states of ~ (on in user settings, as ~ sees
        them), or None while the overview loads. A plugin whose tokens are
        still loading (PENDING) counts as unknown until they arrive."""
        ov = self.loader.overview(self.home)
        if ov is None:
            return None
        return resolve.unused_from_states(ov.states)

    def unused_label(self):
        """'Unused plugins (N)'. The count needs the plugins of ~, which
        this never loads by itself (a session view stays as fast as it
        was): until ~ or the tool has been shown, there is no count."""
        loaded = getattr(self.loader, "loaded", None)
        if loaded is not None and not loaded(("plugins", self.home)):
            return "Unused plugins"
        try:
            cands = self.unused_states()
            ov = self.loader.overview(self.home) if cands is not None else None
        except Exception:   # the right pane says why
            return "Unused plugins (unk)"
        if cands is None or any(st.tokens is PENDING for st in ov.states):
            return "Unused plugins (…)"
        return "Unused plugins (%d)" % len(cands)

    def _tool_rows(self, it, width):
        if it["tool"] == "disk":
            return self._disk_rows(width)
        if it["tool"] == "tokens":
            return self._token_rows(width)
        cands = self.unused_states()
        if cands is None:
            return [{"kind": "empty", "sel": False, "text": fit("  loading plugins…", width)}]
        if self.query:
            terms = resolve.query_terms(self.query)
            cands = [st for st in cands if resolve.matches(
                terms, st.plugin.name, st.plugin.description)]
            if not cands:
                return [{"kind": "empty", "sel": False, "text": fit(
                    "  no unused plugin matches %r" % self.query, width)}]
        if not cands:
            return [{"kind": "empty", "sel": False, "text": fit(
                "  no plugin is on, never used and adding skills or tokens", width)}]
        rows = []
        for st in sort_plugins(cands, self.sorts["unused"]):
            _plugin_rows(rows, st, self.expanded, width)
        return rows

    def right_rows(self, width):
        it = self.current()
        if it is None:
            return []
        if it["kind"] == "tool":
            rows = self._tool_rows(it, width)
        else:
            rows = self._inv_rows(width)
        self._keep_sel(rows)
        return rows

    def _keep_sel(self, rows):
        """Keep the selected right-pane row by what it is, not by its
        index: the rows are rebuilt in the background (/context, plugin
        tokens, a session's details arrive) and re-sorted by tokens, so the
        same index can become another row. When the selected row is gone,
        the next o / O / x is refused once (_sel_lost) so it never acts on
        a row the user did not choose."""
        where = (self._item_id(self.current()),
                 tuple(self.inv_paths.get(self._item_id(self.current()), ()))
                 if hasattr(self, "inv_paths") else (), self.query)
        sel = self.right_sel
        mark = self._sel_mark
        if mark is not None and mark[0] == where and mark[1] == sel and mark[2] is not None:
            here = self._row_id(rows[sel]) if 0 <= sel < len(rows) and rows[sel]["sel"] \
                else None
            if here != mark[2]:
                j = next((i for i, r in enumerate(rows)
                          if r["sel"] and self._row_id(r) == mark[2]), None)
                if j is not None:
                    self.right_sel = sel = j
                else:
                    self._sel_lost = True
        elif mark is None or mark[0] != where or mark[1] != sel:
            self._sel_lost = False   # the user (or a key) moved the selection
        rid = self._row_id(rows[sel]) if 0 <= sel < len(rows) and rows[sel]["sel"] else None
        self._sel_mark = (where, sel, rid)

    def _sel_changed(self):
        """True (with a status) when the row selected for o / O / x went
        away in a background rebuild since the user chose it."""
        self.selected_row()   # brings the selection up to date
        if not self._sel_lost:
            return False
        self._sel_lost = False
        self.status = ("the list changed while it loaded and the row you selected is "
                       "gone; check the selection and press the key again")
        return True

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
        if self.toggle_plan is not None and self.overlay is not None:
            if key == "resize":
                return
            plan, self.toggle_plan = self.toggle_plan, None
            choice = next((c for c in plan["choices"] if c["key"] == key), None)
            self.overlay = None
            if choice is not None:
                self._do_toggle(plan, choice)
            elif key != "resize":
                self.status = "nothing changed"
            return
        if self.measure_plan is not None and self.overlay is not None:
            if key == "resize":
                return
            plan, self.measure_plan = self.measure_plan, None
            self.overlay = None
            if key == "y" and plan.get("remote") is not None:
                self.loader.remote_measure(plan["remote"], force=True)
                self.status = ("measuring claude-code-remote in %s in the background "
                               "(%d /context runs)" % (short_path(plan["dir"], self.home),
                                                       2 * remote.RUNS))
            elif key == "y":
                self.loader.measure_untrusted(plan["dir"])
                self.status = "measuring /context in %s (hooks off)" % short_path(
                    plan["dir"], self.home)
            else:
                self.status = "not measured"
            return
        if self.profile_plan is not None and self.overlay is not None:
            if key == "resize":
                return
            plan, self.profile_plan = self.profile_plan, None
            self.overlay = None
            if key in ("y", "c"):
                self._do_profile(plan, key == "y")
            else:
                self.status = "nothing changed"
            return
        if self.mcp_plan is not None and self.overlay is not None:
            if key == "resize":
                return
            plan, self.mcp_plan = self.mcp_plan, None
            self.overlay = None
            if key == "y":
                self._do_mcp_switch(plan)
            else:
                self.status = "nothing changed"
            return
        if self.delete_plan is not None and self.overlay is not None:
            if key == "resize":
                return
            plan, self.delete_plan = self.delete_plan, None
            self.overlay = None
            if key == "y":
                self._do_delete(plan)
            else:
                self.status = "nothing deleted"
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
        elif key == "right" and self.focus == "left":
            self._toggle()   # into the right pane
        elif key in ("left", "right", "backspace"):
            self._fold(key == "right")
        elif key == "z":
            if self.place() is not None:
                self.status = ("nothing folds here: enter goes into a row, left or "
                               "backspace goes back")
            else:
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
            self._reload()
            self.status = RELOADING if self.loader.busy() else "reloaded"
        elif key in ("o", "O", "x", "m", "p") and self.focus == "right" \
                and self._sel_changed():
            pass   # the selected row went away in a rebuild: nothing done
        elif key == "o":
            self._quick_toggle()
        elif key == "O":
            self._ask_toggle()
        elif key == "s":
            self._cycle_sort()
        elif key == "S":
            self._cycle_sort(flip=True)
        elif key == "x":
            self._ask_delete()
        elif key == "m":
            self._ask_measure()
        elif key == "p":
            self._ask_profile()
        elif key in ("h", "?"):
            self.overlay = ("help", HELP_TEXT)

    # -------------------------------------------------- mouse
    WHEEL_STEP = 3

    def mouse_key(self, y, x, button, height, width):
        """A mouse event at row y, column x: button "click", "up" or "down"
        (the wheel). Selects what was clicked and returns the key that does
        the rest ("enter" to open a clicked selected row, "o", "?"...), or
        None. Uses the layout of the last render."""
        if width < MIN_W or height < MIN_H:
            return None
        lw, rw, body = self._layout(height, width)
        if self.overlay is not None:
            return self._overlay_mouse(y, button, body)
        if button in ("up", "down"):
            step = -self.WHEEL_STEP if button == "up" else self.WHEEL_STEP
            pane = "left" if x <= lw else "right"
            if pane != self.focus:
                self.focus = pane
                if pane == "right":
                    self.right_sel = self._first_right(self.right_top)
            for _ in range(abs(step)):
                self._move(1 if step > 0 else -1)
            return None
        if y == height - 2:                       # the keys line
            return next((k for x0, x1, k in getattr(self, "_key_spots", [])
                         if x0 <= x < x1), None)
        if not 1 <= y <= body:
            return None
        if 1 <= x <= lw:                          # left pane
            ltop = max(0, self.left_sel - body + 1)
            i = ltop + y - 1
            if not (0 <= i < len(self.items)) or not self.items[i]["sel"]:
                return None
            if i == self.left_sel and self.focus == "left":
                return "enter"                    # a second click opens it
            if i != self.left_sel:
                self.left_sel = i
                self.right_sel = self.right_top = 0
            self.focus = "left"
            return None
        if lw + 2 <= x < lw + 2 + rw:             # right pane
            col = x - lw - 2
            if y == 1:
                return "/" if col >= rw - 10 else None    # "/ search" at the end
            if y == 4:
                return self._header_click(col, rw)
            i = self.right_top + y - 5
            rows = self.right_rows(rw)
            if y >= 5 and 0 <= i < len(rows) and rows[i]["kind"] == "path":
                self.focus = "right"
                return "left"                     # the path row: one level up
            if y < 5 or not (0 <= i < len(rows)) or not rows[i]["sel"]:
                return None
            text = rows[i]["text"]
            on_mark = col < len(text) and text[col] in (OPEN_MARK, CLOSED_MARK)
            again = self.focus == "right" and i == self.right_sel
            self.focus = "right"
            self.right_sel = i
            if on_mark or again:
                return "enter"
            return None
        return None

    def _header_click(self, col, rw):
        """A click on a column name sorts the table by that column; a
        click on the column it is sorted by flips the order."""
        kind = self.sort_kind()
        if kind is None:
            return None
        c = next((c for a, b, c in self.header_spans(rw) if a <= col < b), None)
        if c is None:
            return None
        cur, desc = self.sorts[kind]
        if c == cur:
            self.set_table_sort(kind, (c, not desc))
        else:
            self.set_table_sort(kind, (c, (kind, c) in SORT_NUMERIC))
        return None

    def header_spans(self, rw):
        """[(start, end, column)] of line 4 of the right pane at width rw."""
        tool = self._tool()
        if tool == "disk":
            return disk_header_spans(rw)
        if tool is not None:
            return plugin_header_spans(rw)
        lay = self._inv_lays.get(rw)
        return inv_header_spans(lay, rw) if lay else []

    def _overlay_mouse(self, y, button, body):
        if button in ("up", "down"):
            step = -self.WHEEL_STEP if button == "up" else self.WHEEL_STEP
            self.overlay_top = max(0, min(self.overlay_top + step, self._overlay_max))
            return None
        if self.toggle_plan is not None:
            shown = getattr(self, "_overlay_shown", [])
            i = y - 2
            # The choice line, or the "writes ..." line under it.
            for j in (i, i - 1):
                if 0 <= j < len(shown):
                    m = re.match(r"^ (\d)  ", shown[j])
                    if m and (j == i or shown[i].startswith("    writes")):
                        return m.group(1)
            return None
        return "esc"   # a click closes help, explain and tmux info

    # -------------------------------------------------- automatic refresh
    POLL_SECONDS = 2.0

    def watched_files(self):
        """(path, kind) of the files whose change cck shows by itself:
        "settings" (re-read the settings), "installs" (plugins installed or
        removed: run claude plugin list again), "sessions" (sessions started,
        ended, busy or idle, new skill listings)."""
        cd = sources.claude_dir()
        out = [(os.path.join(cd, "settings.json"), "settings"),
               (os.path.join(cd, "settings.local.json"), "settings"),
               (os.path.join(cd, "plugins", "installed_plugins.json"), "installs"),
               (os.path.join(cd, "plugins", "known_marketplaces.json"), "installs")]
        for p in getattr(self, "projects", []):
            for name in ("settings.json", "settings.local.json"):
                out.append((os.path.join(p.path, ".claude", name), "settings"))
        sdir = os.path.join(cd, "sessions")
        out.append((sdir, "sessions"))
        try:
            out += [(os.path.join(sdir, n), "sessions") for n in os.listdir(sdir)]
        except OSError:
            pass
        sessions = self.loader.sessions() if hasattr(self.loader, "sessions") else None
        if isinstance(sessions, list):
            out += [(s.transcript, "sessions") for s in sessions if s.transcript]
        return out

    def fingerprint(self):
        """kind -> stats of its watched files (missing files included)."""
        fp = {}
        for path, kind in self.watched_files():
            try:
                st = os.stat(path)
                stamp = (st.st_mtime_ns, st.st_size)
            except OSError:
                stamp = None
            fp.setdefault(kind, []).append((path, stamp))
        return {k: sorted(v) for k, v in fp.items()}

    def poll(self, now=None):
        """Every POLL_SECONDS: refresh when a watched file changed. Returns
        the kinds that changed (empty when nothing did)."""
        now = time.monotonic() if now is None else now
        if now - getattr(self, "_last_poll", -1e9) < self.POLL_SECONDS:
            return []
        self._last_poll = now
        fp = self.fingerprint()
        old, self._fp = getattr(self, "_fp", None), fp
        if old is None:
            return []
        changed = sorted(k for k in set(fp) | set(old) if fp.get(k) != old.get(k))
        if changed:
            self.refresh(full="installs" in changed)
        return changed

    def refresh(self, full=False):
        """Show the current files without losing the place: the selection
        and the scroll position stay. full: also run claude plugin list
        again (a plugin was installed or removed)."""
        want = (self._item_id(self.current()), self._row_id(self.selected_row()))
        top, focus = self.right_top, self.focus
        if full:
            self.loader.reset()
        else:
            getattr(self.loader, "refresh", self.loader.reset)()
        self.load()
        self.focus = focus
        self._restore = want
        self._apply_restore()
        self.right_top = top

    def _reload(self):
        # Reload is mostly used to re-check a session: keep it (and the
        # selected row) selected once the reloaded data has it.
        want = (self._item_id(self.current()), self._row_id(self.selected_row()))
        self.loader.reset()
        self.load()
        self.right_top = 0
        self.right_sel = self._first_right(0) if self.focus == "right" else 0
        self._restore = want
        self._apply_restore()

    @property
    def disk_sort(self):
        """The column Disk usage is sorted by."""
        return self.sorts["disk"][0]

    def sort_kind(self):
        """The kind of table in the right pane (SORT_COLUMNS), or None when
        it has a fixed order (the Conversation group's two parts) or no
        table."""
        it = self.current()
        if it is None:
            return None
        if it["kind"] == "tool":
            return "disk" if it["tool"] == "disk" else "unused"
        if self.place() is None or self.inventory()[0] is None:
            return None
        if self.query:
            return "inventory"
        inv = self.inventory()[0]
        return level_kind(node_at(inv.nodes, self.inv_path())[0])

    def sort_columns(self, kind):
        """The columns s steps through: those shown at the last width (a
        narrow pane drops the note, newest or tokens column)."""
        cols = [c for c, _ in SORT_COLUMNS[kind]]
        rw = getattr(self, "_right_w", None)
        if rw:
            shown = {c for _, _, c in self.header_spans(rw)}
            if shown:
                cols = [c for c in cols if c in shown] or cols
        return cols

    def _cycle_sort(self, flip=False):
        """s: sort by the next column (numbers most first, words a to z);
        S: the same column the other way."""
        kind = self.sort_kind()
        if kind is None:
            self.status = ("these two parts keep their order; go into one to sort it"
                           if self.place() is not None else "nothing to sort here")
            return
        col, desc = self.sorts[kind]
        if flip:
            self.set_table_sort(kind, (col, not desc))
            return
        cols = self.sort_columns(kind)
        nxt = cols[(cols.index(col) + 1) % len(cols)] if col in cols else cols[0]
        self.set_table_sort(kind, (nxt, (kind, nxt) in SORT_NUMERIC))

    def set_table_sort(self, kind, order):
        """Sort tables of kind by order (column, descending), remembered in
        ui_prefs; the selected row stays selected (by what it is: o, O and x
        act on the same row as before)."""
        row = self.selected_row()
        want = self._row_id(row) if row is not None and row.get("sel") else None
        self.sorts[kind] = order
        prefs = sources.ui_prefs()
        saved = prefs.get("sorts") if isinstance(prefs.get("sorts"), dict) else {}
        saved[kind] = [order[0], "desc" if order[1] else "asc"]
        prefs["sorts"] = saved
        prefs.pop("disk_sort", None)
        prefs.pop("sort", None)
        sources.save_ui_prefs(prefs)
        if want is not None:
            # right_rows keeps the selection on the same row (_keep_sel).
            self.right_rows(getattr(self, "_right_w", None) or 80)
        self.status = self.sort_status(kind)

    def sort_status(self, kind):
        """'sorted by state, a to z (s next column, S reverses)' and what
        stays apart whatever the order."""
        col, desc = self.sorts[kind]
        text = "sorted by %s, %s" % (sort_word(kind, col), sort_order_words(kind, col, desc))
        if kind == "results":
            text += "; still in context first, then compacted away"
        elif kind == "inventory" and not self.inv_path() and not self.query:
            text += "; Needs attention stays on top"
        # The keys line says s/S: the hint only where it fits at 80 columns.
        hint = " (s next column, S reverses)"
        return text + hint if dwidth(text + hint) <= 76 else text

    def slow_key(self, key):
        """True if key starts something slow (the UI shows "working...")."""
        if self.toggle_plan is not None and self.overlay is not None:
            return any(c["key"] == key for c in self.toggle_plan["choices"])
        if self.delete_plan is not None and self.overlay is not None:
            return key == "y"
        if self.mcp_plan is not None and self.overlay is not None:
            return key == "y"
        if self.profile_plan is not None and self.overlay is not None:
            return key in ("y", "c")   # saves the profile (y also writes settings)
        if self.measure_plan is not None and self.overlay is not None:
            return False   # y only starts a background job
        return self.overlay is None and key in ("e", "o")

    # -------------------------------------------------- plugin on/off
    def selected_plugin_state(self):
        """The PluginState of the selected plugin row or session plugin
        node, or None."""
        row = self.selected_row()
        if row is None:
            return None
        if row["kind"] == "plugin":
            return row["state"]
        if row["kind"] == "node" and isinstance(row["node"].target, PluginState):
            return row["node"].target
        if row["kind"] == "snode" and row["node"].kind == "plugin":
            pid = row["key"][len("plugin:"):]
            ov = self.loader.overview(self.current_dir())
            if ov is not None:
                return next((st for st in ov.states if st.plugin.id == pid), None)
        return None

    def toggle_choices(self, st, on, d):
        """[{key, scope, label, path, note}] for turning st on (or off) in d."""
        home = self._is_home(d)
        here = short_path(d, self.home)
        user_file = short_path(os.path.join(sources.claude_dir(), "settings.json"), self.home)
        if home:
            choices = [("user", "In every directory", user_file),
                       ("local", "Only when Claude Code runs in ~",
                        short_path(os.path.join(d, ".claude", "settings.local.json"),
                                   self.home))]
        else:
            choices = [("local", "Only in %s, just for you" % here,
                        here.rstrip("/") + "/.claude/settings.local.json"),
                       ("project", "Only in %s, for everyone using this repo" % here,
                        here.rstrip("/") + "/.claude/settings.json"),
                       ("user", "In every directory", user_file)]
        order = ["user", "project", "local"]   # later layers win
        values = {r.layer: r.value for r in st.layers}
        out = []
        for i, (scope, label, path) in enumerate(choices, 1):
            later = [x for x in order[order.index(scope) + 1:]
                     if not (home and x == "project")]
            block = [x for x in later if isinstance(values.get(x), bool)
                     and values.get(x) != on]
            note = ""
            if block:
                note = "but %s settings still turn it %s here" % (
                    block[-1], "off" if on else "on")
            out.append({"key": str(i), "scope": scope, "label": label, "path": path,
                        "note": note})
        return out

    def toggle_hint(self, st):
        """What o does to st where you are looking, for the keys line:
        "off everywhere", "off here only", "on everywhere", "on here only",
        or "overridden here" when a later settings layer would still win
        (o then has no effect here). "on/off" when the state is unknown."""
        p = st.plugin
        current = st.configured if p.installed is False else st.effective
        if current is UNKNOWN or current is None and p.installed is False:
            return "on/off"
        on = not current
        d = self.current_dir()
        scope = "user" if self._is_home(d) else "local"
        choice = next((c for c in self.toggle_choices(st, on, d) if c["scope"] == scope),
                      None)
        if choice is None:
            return "on/off"
        if choice["note"]:
            return "overridden here"
        return "%s %s" % ("on" if on else "off",
                          "everywhere" if scope == "user" else "here only")

    def _toggle_target(self):
        """(state, current on/off, wanted on/off) of the selected plugin,
        or None after setting a status that says why it cannot change."""
        st = self.selected_plugin_state()
        if st is None:
            self.status = "select a plugin in the right pane to turn it on or off"
            return None
        p = st.plugin
        current = plugin_switch(st)   # the switch mark shows the same
        if current is None:
            if not invmod._togglable(st) and st.mark is not UNKNOWN:
                self.status = ("%s cannot be turned on or off by cck: it is built in or "
                               "comes from your claude.ai account" % p.name)
            elif p.installed is False and (st.configured if p.installed is False
                                           else st.effective) is not UNKNOWN:
                self.status = ("%s is not installed; install it first (/plugin in Claude "
                               "Code)" % p.name)
            else:
                self.status = "%s: its state is unknown, so cck does not change it" % p.name
            return None
        return st, current, not current

    def _quick_toggle(self):
        """o: flip the plugin where you are looking. In ~ that is the
        default for every directory (user settings); in a project or a
        session's directory, that directory only, for you (local). On an
        MCP server row: ask to turn that server off or on for this folder."""
        row = self.selected_row()
        if row is not None and row["kind"] == "mcp":
            return self._ask_mcp_switch(row)
        if row is not None and row["kind"] == "node" and self._node_switch(row["node"]):
            return
        target = self._toggle_target()
        if target is None:
            return
        st, current, on = target
        d = self.current_dir()
        scope = "user" if self._is_home(d) else "local"
        choice = next(c for c in self.toggle_choices(st, on, d) if c["scope"] == scope)
        self._do_toggle({"id": st.plugin.id, "name": st.plugin.name, "on": on, "dir": d},
                        choice)

    def _ask_toggle(self):
        """O: ask where to turn the plugin on or off (an MCP server row:
        the same question as o)."""
        row = self.selected_row()
        if row is not None and row["kind"] == "mcp":
            return self._ask_mcp_switch(row)
        if row is not None and row["kind"] == "node" and self._node_switch(row["node"]):
            return
        target = self._toggle_target()
        if target is None:
            return
        st, current, on = target
        p = st.plugin
        d = self.current_dir()
        choices = self.toggle_choices(st, on, d)
        verb = "on" if on else "off"
        lines = ["%s is %s here now. Turn it %s:" % (p.name, "on" if current else "off",
                                                     verb), ""]
        for c in choices:
            lines.append("%s  %s" % (c["key"], c["label"]))
            lines.append("   writes %s%s" % (c["path"], "  (%s)" % c["note"] if c["note"]
                                             else ""))
        lines += ["", "cck runs: claude plugin %s %s --scope <choice>" % (
            "enable" if on else "disable", p.id),
            "Sessions already running keep the old setting until they restart.",
            "", "%s choose, any other key cancels." % "/".join(c["key"] for c in choices)]
        self.overlay = ("turn %s %s" % (p.name, verb), lines)
        self.toggle_plan = {"id": p.id, "name": p.name, "on": on, "dir": d,
                            "choices": choices}

    def _do_toggle(self, plan, choice):
        ok, msg = sources.set_plugin_enabled(plan["id"], plan["on"], choice["scope"],
                                             plan["dir"])
        verb = "on" if plan["on"] else "off"
        if not ok:
            self.overlay = ("could not turn %s %s" % (plan["name"], verb), [
                "claude plugin %s %s --scope %s failed:" % (
                    "enable" if plan["on"] else "disable", plan["id"], choice["scope"]),
                "", msg, "", "Nothing was changed by cck.", "", CLOSE_TEXT])
            return
        self.refresh()
        self._fp = self.fingerprint()   # this change is shown already
        where = {"user": "for every directory", "local": "in %s only" % short_path(
            plan["dir"], self.home), "project": "in %s for everyone" % short_path(
                plan["dir"], self.home)}[choice["scope"]]
        note = " (%s)" % choice["note"] if choice["note"] else ""
        self.status = ("%s turned %s %s%s; o again undoes it. Running sessions keep "
                       "their skills until restarted (marked !): /reload-plugins does "
                       "not add or remove skills." % (plan["name"], verb, where, note))

    # -------------------------------------------------- MCP server on/off
    def _running_here(self, d):
        """The running sessions started in exactly folder d (the setting is
        per folder, so only these are affected)."""
        if not isinstance(self.sessions, list):
            return []
        real = os.path.realpath(d)
        return [x for x in self.sessions if x.cwd and os.path.realpath(x.cwd) == real]

    def _node_switch(self, n):
        """o / O on a row of the right pane that is not a plugin: an MCP
        server asks to turn it off (or on) for the folder shown; anything
        else says what o works on. False: a plugin row (o handles it)."""
        if isinstance(n.target, PluginState):
            if "o" in n.actions:
                return False
            st = n.target
            self.status = ("%s cannot be turned on or off by cck: %s" % (
                n.name, "its settings could not be read" if st.mark is UNKNOWN else
                "it is built in or comes from your claude.ai account"))
            return True
        if n.kind == "server":
            row = n.target
            switch = resolve.mcp_switch_name(row) if row is not None else None
            if row is None or switch is None or "o" not in n.actions:
                self.status = ("%s is not one of this folder's MCP servers in ~/.claude.json "
                               "or the settings, so cck cannot turn it on or off" % n.name)
                return True
            if node_switch(n) is None:   # the switch mark shows the same
                self.status = ("%s: whether it is on or off here could not be read from "
                               "~/.claude.json, so cck does not change it" % n.name)
                return True
            self._ask_mcp_switch({"mcp": row, "switch": switch}, self.current_dir())
            return True
        if n.kind == "tool" and n.group == "mcp":
            self.status = ("o turns a whole MCP server on or off: go back (left) and "
                           "select the server")
            return True
        k = switchable_count(n)
        if k:
            self.status = ("%s itself has no on/off; enter shows its rows, %d of them "
                           "with %s / %s (o switches those)" % (n.name, k, SWITCH_ON,
                                                                 SWITCH_OFF))
        else:
            self.status = "%s has no on/off (no %s / %s mark)" % (n.name, SWITCH_ON,
                                                                   SWITCH_OFF)
        return True

    def _ask_mcp_switch(self, row, d=None):
        """o on an MCP server row: show what turning it off (or on) for this
        folder changes, and ask for y. d: the folder (default: the project
        view shown)."""
        d = d or self._project_dir()
        name, origin = row["mcp"][0], row["mcp"][1]
        switch = row.get("switch")
        if d is None or switch is None:
            self.status = "this server could not be read, so cck cannot turn it on or off"
            return
        off_now = sources.disabled_mcp_servers(d)
        if off_now is UNKNOWN:
            self.status = ("~/.claude.json cannot be read here, so cck does not change "
                           "MCP servers")
            return
        on = switch in off_now   # o turns it back on
        here = short_path(d, self.home)
        verb = "on" if on else "off"
        lines = []
        lines += wrap("%s is %s in %s now. Turn it %s for this folder only?" % (
            name, "off" if on else "on", here, verb), 70)
        lines += [""]
        lines += wrap("cck %s \"%s\" %s disabledMcpServers of %s in ~/.claude.json: the "
                      "same list /mcp \"Disable in this project\" uses. Only this exact "
                      "folder; subfolders are not affected. Nothing else in the file "
                      "changes." % ("removes" if on else "adds", switch,
                                    "from" if on else "to", here), 70)
        lines += ["Backup first: ~/.cache/cck/backup/"]
        running = self._running_here(d)
        lines += [""]
        if running:
            lines += wrap("Running sessions here keep their servers until they restart: %s. "
                          "Restart them after this. Until then one of them might write its "
                          "old setting back to ~/.claude.json and undo the change (not "
                          "tested; neither is whether /mcp Reconnect picks it up)."
                          % ", ".join(session_label(x) for x in running), 70)
        else:
            lines += wrap("No session is running in this folder now; new ones start %s "
                          "it." % ("with" if on else "without"), 70)
        if origin.startswith("plugin ") and not on:
            plugin = origin[len("plugin "):]
            lines += [""] + wrap("This turns off only this server of the plugin %s. To "
                                 "turn off the whole plugin (its skills too), select the "
                                 "plugin row and press o there." % plugin, 70)
        if origin == resolve.MCP_CONNECTOR and not on:
            lines += [""] + mcp_account_steps(name)
        lines += ["", "y turn %s here   any other key: cancel" % verb]
        self.overlay = ("turn %s %s" % (name, verb), lines)
        self.overlay_top = 0
        self.mcp_plan = {"dir": d, "name": name, "switch": switch, "off": not on}

    def _do_mcp_switch(self, plan):
        res = mcpswitch.set_disabled(plan["dir"], plan["switch"], plan["off"])
        here = short_path(plan["dir"], self.home)
        verb = "off" if plan["off"] else "on"
        if not res["ok"]:
            lines = wrap("cck could not turn %s %s in %s:" % (plan["name"], verb, here), 70)
            lines += [""] + wrap(res["message"], 70)
            lines += ["", ("~/.claude.json may have changed; the backup is %s" % short_path(
                res["backup"], self.home)) if res["changed"] else
                "~/.claude.json was not changed.", "", CLOSE_TEXT]
            self.overlay = ("could not turn %s %s" % (plan["name"], verb), lines)
            self.overlay_top = 0
            return
        sources.reset_memo()
        self.refresh()
        self._fp = self.fingerprint()   # this change is shown already
        if not res["changed"]:
            self.status = "%s is already %s in %s; nothing written" % (plan["name"], verb, here)
            return
        running = self._running_here(plan["dir"])
        if running:
            after = ("%d running session%s here keep%s the old setting until restarted "
                     "(%s): restart them; until then one might undo it (untested)" % (
                         len(running), "" if len(running) == 1 else "s",
                         "s" if len(running) == 1 else "",
                         ", ".join(session_label(x) for x in running)))
        else:
            after = "new sessions here start %s it" % ("without" if plan["off"] else "with")
        self.status = "%s turned %s in %s only; o again undoes it. %s." % (
            plan["name"], verb, here, after[0].upper() + after[1:])

    # -------------------------------------------------- disk delete
    def _ask_delete(self):
        """x in Disk usage: ask before deleting the selected row."""
        row = self.selected_row()
        if row is None or row["kind"] != "disk":
            if self._tool() == "disk":
                self.status = "x deletes the selected row (tab to the list first)"
            return
        item = row["item"]
        if not item.deletable:
            self.status = "%s is kept (%s): nothing to delete" % (item.label, item.why_not)
            return
        lines = ["Delete for good? This cannot be undone.", ""]
        lines += ["  " + x for x in disk.plan_delete(item, row["size"])]
        lines += ["", "cck checks again when you press y and deletes nothing if it is",
                  "in use by then.", "", "y delete   any other key: cancel"]
        rows = [r for r in self.right_rows(80) if r["sel"]]
        keys = [r.get("key") for r in rows]
        i = keys.index(row["key"]) if row["key"] in keys else -1
        # The row to select once this one is gone: the next, else the one above.
        after = keys[i + 1] if 0 <= i < len(keys) - 1 else (keys[i - 1] if i > 0 else None)
        self.overlay = ("delete " + item.label, lines)
        self.overlay_top = 0
        self.delete_plan = {"id": item.id, "label": item.label, "after": after}

    def _project_dir(self):
        """The folder of the project, session or remote-control session
        shown, or None."""
        pl = self.place()
        return pl["dir"] if pl is not None and pl.get("dir") else None

    def _remote_entry(self, pl):
        """The measure entry of the remote-control session shown, or None."""
        inv = self.inventory()[0]
        u = getattr(inv, "usage", None)
        return (getattr(u, "remote", None) or {}).get("entry") if u is not None else None

    def _ask_measure(self):
        """m: ask before running /context in a folder cck does not measure
        on its own (sources.context_trust): the folder of the project or
        session shown, or the claude-code-remote runs of a remote-control
        session there."""
        pl = self.place()
        d = self._project_dir()
        if pl is not None and pl["mode"] == "remote" and self.loader.context:
            entry = self._remote_entry(pl)
            ctx = self.loader.context_start(d)
            if ctx is not NOT_TRUSTED and isinstance(entry, dict) and entry.get("untrusted"):
                return self._ask_measure_remote({"dir": d, "session": pl["remote"],
                                                 "name": pl.get("label")})
        if d is None or not self.loader.context:
            self.status = "m measures the context of a project or session (select one first)"
            return
        trust = sources.context_trust(d)
        if trust["auto"]:
            self.status = "this folder is measured on its own; r measures again"
            return
        lines = ["Measure Context at start in a folder Claude Code has not trusted?", ""]
        lines += wrap("claude -p does not ask whether to trust a folder. Running /context "
                      "here could start the MCP servers named in these project settings:",
                      70)
        lines += ["  " + short_path(f, self.home) for f in trust["settings"]]
        lines += [""] + wrap("Hooks stay off (disableAllHooks). Only do this if you know "
                             "what these files run.", 70)
        lines += ["", "y measure   any other key: cancel"]
        self.overlay = ("measure " + short_path(d, self.home), lines)
        self.overlay_top = 0
        self.measure_plan = {"dir": d}

    def _ask_measure_remote(self, t):
        d = t["dir"]
        lines = ["Measure claude-code-remote in a folder Claude Code has not trusted?", ""]
        lines += wrap("cck would run /context %d times in %s with only this session's MCP "
                      "config (hooks off). claude -p does not ask whether to trust a folder, "
                      "and each run connects to the remote server of this running session."
                      % (2 * remote.RUNS, short_path(d, self.home)), 70)
        lines += ["", "y measure   any other key: cancel"]
        self.overlay = ("measure " + remote.label(t["session"], t.get("name")), lines)
        self.overlay_top = 0
        self.measure_plan = {"dir": d, "remote": t["session"]}

    # -------------------------------------------------- profiles (remote-control)
    def _ask_profile(self):
        """p in Token usage of a remote-control session: offer a profile
        that denies the tools not pre-approved (or claude-artifacts on its
        row); y merges it into the folder's settings.local.json, c saves it
        and shows the remote-control --settings command."""
        pl = self.place()
        if pl is None or pl["mode"] != "remote":
            self.status = ("p makes a profile for a remote-control session (select one in "
                           "SESSIONS)")
            return
        inv = self.inventory()[0]
        u = getattr(inv, "usage", None)
        if u is None or getattr(u, "remote", None) is None:
            self.status = "this remote-control session is still being read; p works after that"
            return
        t = {"mode": "remote", "dir": pl["dir"], "session": pl["remote"],
             "name": pl.get("label")}
        row = self.selected_row()
        art = row is not None and row["kind"] == "node" and \
            row["node"].name == remote.ARTIFACTS_SERVER
        entry = u.remote.get("entry")
        if art:
            name, prof = profiles.SUGGESTED_ARTIFACTS, profiles.suggest(None, artifacts=True,
                                                                         tools=False)
        else:
            if entry is None:
                self.status = "claude-code-remote is still being measured; p works after that"
                return
            if "why" in entry:
                self.status = "nothing to suggest: claude-code-remote is " + entry["why"]
                return
            if not entry.get("tools"):
                self.status = ("claude-code-remote was not measured (e says why), so there "
                               "is nothing to suggest; p on claude-artifacts offers its deny")
                return
            name = profiles.SUGGESTED
            prof = profiles.suggest(entry, t["session"].get("allowed"))
            if not prof:
                self.status = ("every claude-code-remote tool is pre-approved: nothing to "
                               "deny")
                return
        d = t["dir"]
        pl = profiles.plan(d, prof)
        here = short_path(d, self.home)
        lines = ["Profile %s (saved as %s):" % (name, short_path(
            profiles.profile_path(name), self.home))]
        lines += ["  " + x for x in json.dumps(prof, indent=2).splitlines()]
        lines += [""]
        if profiles.differs(name, prof):
            lines += ["! " + x for x in wrap(
                "A different profile %s is saved already: y or c replaces it (a copy of "
                "the old one goes to ~/.cache/cck/backup/ first)." % name, 68)] + [""]
        if art:
            lines += ["! " + x for x in wrap(
                "With this deny, sessions started here can no longer publish artifacts "
                "(claude-artifacts is turned off for them).", 68)] + [""]
        if pl["error"]:
            lines += wrap("y is not offered: " + pl["error"], 70)
        else:
            lines += wrap("y merges it into %s:" % short_path(pl["path"], self.home), 70)
            lines += ["  " + x for x in pl["lines"]] or ["  nothing: it is already there"]
            lines += wrap("Other keys stay as they are. Backup first: ~/.cache/cck/backup/. "
                          "Running sessions keep their tools until they restart; a new "
                          "remote-control session started in %s reads it." % here, 70)
            if not pl["exists"] and sources.context_trust(d)["trusted_by"] is None:
                lines += wrap("This creates the file: after that cck measures %s on its "
                              "own only once Claude Code trusts the folder." % here, 70)
        lines += [""] + wrap("c saves the profile only and shows the command instead:", 70)
        lines += ["  " + profiles.command_line(name, self.home)]
        lines += wrap(remote.SETTINGS_WARNING, 70)
        lines += ["", ("" if pl["error"] else "y write settings.local.json   ") +
                  "c save profile, show command   any other key: cancel"]
        self.overlay = ("profile " + name, lines)
        self.overlay_top = 0
        self.profile_plan = {"dir": d, "name": name, "profile": prof,
                             "ok": not pl["error"]}

    def _do_profile(self, plan, write):
        try:
            path, old = profiles.save(plan["name"], plan["profile"])
        except (OSError, profiles.ProfileError) as e:
            self.status = "could not save the profile: %s; nothing changed" % e
            return
        if not write or not plan["ok"]:
            lines = ["Saved: " + short_path(path, self.home)]
            if old:
                lines += wrap("It replaced a different profile %s; the old one is in %s." % (
                    plan["name"], short_path(old, self.home)), 70)
            lines += ["",
                     "To start remote-control with it:", "",
                     "  " + profiles.command_line(plan["name"], self.home), ""]
            lines += wrap(remote.SETTINGS_WARNING, 70)
            lines += wrap("remote-control reads the file once, at start; keep it where "
                          "sessions cannot write.", 70)
            self.overlay = ("profile " + plan["name"], lines + ["", CLOSE_TEXT])
            self.overlay_top = 0
            return
        res = profiles.apply(plan["dir"], plan["profile"])
        target = short_path(res["path"], self.home)
        if not res["ok"]:
            lines = wrap("cck could not write %s:" % target, 70) + [""] + wrap(
                res["message"], 70)
            lines += ["", ("It may have changed; the backup is %s" % short_path(
                res["backup"], self.home)) if res["changed"] and res["backup"] else
                "It was not changed." if not res["changed"] else
                "It may have changed (there was no file before).", "", CLOSE_TEXT]
            self.overlay = ("could not apply " + plan["name"], lines)
            self.overlay_top = 0
            return
        sources.reset_memo()
        self.refresh()
        self._fp = self.fingerprint()
        pre = "old profile %s copied to ~/.cache/cck/backup; " % plan["name"] if old else ""
        if not res["changed"]:
            self.status = pre + "%s already has it; nothing written" % target
            return
        self.status = pre + ("written (%d change%s%s): new sessions in %s start with it; running "
                       "ones keep their tools until they restart." % (
                           len(res["lines"]), "" if len(res["lines"]) == 1 else "s",
                           "; backup in ~/.cache/cck/backup" if res["backup"] else "",
                           short_path(plan["dir"], self.home)))

    def _do_delete(self, plan):
        ok, msg = disk.delete(plan["id"])
        if not ok:
            self.status = "%s: %s" % (plan["label"], msg)
            return
        left = self._item_id(self.current())
        self.refresh()
        self._fp = self.fingerprint()   # this change is shown already
        self._restore = (left, ("disk", plan["after"], None) if plan["after"] else None)
        self._apply_restore()
        self.status = "%s deleted (%s)" % (plan["label"], msg)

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
        if row and row["kind"] == "node":
            n = row["node"]
            if row.get("parents") is not None:   # a search match: go there
                return self._inv_go(row)
            if n.children:
                return self._inv_in(n)
            return self._explain()   # nothing below it: say what it is
        if row and _foldable(row) and row["kind"] != "snode":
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
        if self.focus != "right":
            return
        if self.place() is not None:
            if expand:
                if row is not None and row["kind"] == "node" and row.get("parents") is not None:
                    self._inv_go(row)
                elif row is not None and row["kind"] == "node" and row["node"].children:
                    self._inv_in(row["node"])
            else:
                self._inv_out()
            return
        if row is None or not expand and not row.get("parent") and not (
                _foldable(row) and self._is_open(row)):
            if not expand:
                self.focus = "left"   # left on a top-level row: back to the list
            return
        if _foldable(row):
            if expand != self._is_open(row):
                self._set_open(row, expand)
                return
        if not expand and row.get("parent"):
            rows = self.right_rows(80)
            for i in range(self.right_sel - 1, -1, -1):
                if rows[i].get("key") == row["parent"]:
                    self.right_sel = i
                    break

    def _inv_in(self, node):
        """enter / right on a row with items below it: show them."""
        self.inv_path().append(node.key)
        self.right_top = 0
        self.right_sel = self._first_right(0)

    def _inv_out(self):
        """left / backspace: one level up, with the node left selected;
        at the top, back to the left pane."""
        path = self.inv_path()
        if self.query:   # left on the search results: back to the level shown
            self.query = ""
            self.right_top = 0
            self.right_sel = self._first_right(0)
            return
        if not path:
            self.focus = "left"
            return
        key = path.pop()
        rows = self.right_rows(80)
        self.right_top = 0
        self.right_sel = next((i for i, r in enumerate(rows) if r.get("key") == key
                               and r["sel"]), self._first_right(0))

    def _inv_go(self, row):
        """enter on a search match: clear the search and show it, inside
        it when it has items below it, else selected in its level."""
        n, parents = row["node"], row["parents"]
        path = self.inv_path()
        path[:] = [p.key for p in parents] + ([n.key] if n.children else [])
        self.query = ""
        self.searching = False
        rows = self.right_rows(80)
        self.right_top = 0
        if n.children:
            self.right_sel = self._first_right(0)
        else:
            self.right_sel = next((i for i, r in enumerate(rows) if r.get("key") == n.key
                                   and r["sel"]), self._first_right(0))

    def _fold_all(self):
        """z: open every node if any is closed, else close them all; the
        selected node stays selected."""
        rows = self.right_rows(80)
        nodes = []
        if self.current() is not None and self.current()["kind"] == "session":
            d = self.current_detail()

            def walk(ns):
                for n in ns:
                    if n.kind not in ("skill", "agent", "hook", "ctx"):
                        nodes.append({"kind": "snode", "key": n.key,
                                      "open": self.session_open().get(
                                          n.key, default_open(n))})
                        walk(n.children)
            tree = list((d.tree or resolve.session_tree(d)) if d is not None else [])
            extra = [hooks_node(self.loader.session_hooks(d.session)),
                     context_node(self.loader.session_context(d.session))] if d else []
            walk(tree + [x for x in extra if x is not None])
        else:
            nodes = [r for r in rows if _foldable(r) and r["kind"] != "tpick"]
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
        if row is not None and row["kind"] in ("hook", "shook"):
            where = ("this session" if row["kind"] == "shook"
                     else "this directory's newest session")
            self.overlay = ("explain hook " + hook_label(row["hook"][0]),
                            hook_lines(row["hook"], self.home, where))
            return
        if row is not None and row["kind"] == "sskill" and row["node"].kind == "agent":
            node = row["node"]
            self.overlay = ("explain agent " + node.title, [
                "What it is: " + node.description, "",
                "Session: " + node.reason, "",
                "Agent types come from the session's agent_listing_delta records; "
                "/reload-plugins re-lists them.", "", CLOSE_TEXT])
            return
        if row is not None and row["kind"] == "sctx":
            self.overlay = ("explain context " + row["ctx"][0], [
                context_text(row["ctx"], self.home), ""] + context_lines(
                    self.loader.session_context(self.current_detail().session),
                    self.home) + ["", CLOSE_TEXT])
            return
        if row is not None and row["kind"] == "disk":
            self.overlay = ("explain " + row["item"].label, disk_lines(row["item"], row["size"]))
            return
        if row is not None and row["kind"] in ("node", "path"):
            return self._explain_node(row)
        if row is None and it is not None and it["kind"] == "remote":
            return self._explain_remote()
        if row is not None and row["kind"] == "mcp":
            lines = mcp_lines(row["mcp"], row.get("off"))
            if row.get("ctx") is not None:
                lines = lines[:-1] + mcp_ctx_lines(row["tok"], row["ctx"]) + ["", CLOSE_TEXT]
            self.overlay = ("explain MCP server " + _hook_unk(row["mcp"][0]), lines)
            return
        if row is not None and row["kind"] in ("cgroup", "ccat", "mtool", "cagent"):
            self.overlay = ctx_overlay(row)
            return
        if row is not None and row["kind"] == "mgroup":
            self.overlay = ("explain MCP servers", [MCP_TEXT, ""] + mcp_overview_lines(
                row["mcps"]) + ["", CLOSE_TEXT])
            return
        if row is not None and row["kind"] == "hgroup":
            self.overlay = ("explain hooks", [HOOKS_TEXT, ""] + hooks_overview_lines(
                row["hooks"]) + ["", CLOSE_TEXT])
            return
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
        if row is None and it is not None and it["kind"] == "project":
            self._explain_project(it["project"])
            return
        if row is None and it is not None and it["kind"] == "session":
            self._explain_session(it["session"])
            return
        if row is None and it is not None and it["kind"] == "tool":
            text = DISK_TEXT if it["tool"] == "disk" else UNUSED_TEXT
            self.overlay = ("explain " + dict(self.tools())[it["tool"]], [
                text, "", self.right_summary(400).strip(), "", CLOSE_TEXT])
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
        if row["kind"] == "plugin" and getattr(row["state"], "context", None):
            lines += plugin_ctx_lines(row["state"]) + [""]
        if row["kind"] == "skill" and self.loader.context:
            lines += [skill_ctx_line(self.loader.context_start(d), row["skill"]), ""]
        lines += layer_lines(ex.layers, lambda p: short_path(p, self.home))
        if it is not None:
            lines += ["", "directory: " + short_path(d, self.home)]
        lines += ["", CLOSE_TEXT]
        self.overlay = ("explain " + name, lines)

    def _explain_node(self, row):
        """e on a row of the inventory view (or its path row): what it is,
        its state, tokens and note in full, its detail, and what the old
        views said about it (MCP server, hook, plugin, skill, Token usage
        row), then the items below it."""
        n = row["node"]
        inv = self.inventory()[0]
        parent = self._inv_parent(row) if row["kind"] == "node" else (
            node_at(inv.nodes, self.inv_path()[:-1])[0] if inv is not None else None)
        d = inv.dir if inv is not None else self.current_dir()
        word = node_kind_word(n)
        head = (word[:1].upper() + word[1:] + ": " if word else "") + n.name
        if parent is not None:
            head += " (in %s)" % parent.name
        lines = [head, ""]
        if n.attention:
            lines.append("! Needs attention: %s." % n.attention)
        state = n.state or (common_state(parent.children) if parent is not None else "") \
            or ""
        if state:
            lines.append("State: %s." % state)
        used = "{:,}".format(n.when_used) if isinstance(n.when_used, int) and n.when_used \
            and not n.reserved else None
        if n.tokens is not None:
            lines.append("Tokens: %s%s%s%s." % (
                "~" if n.estimate else "", "{:,}".format(n.tokens),
                " in the context" if not n.reserved else "",
                ", kept free (not used, not added to its group)" if n.reserved else ""))
            if used:
                lines.append("When used: %s more (deferred tools load when Claude looks "
                             "them up; not added to any total)." % used)
            if n.estimate:
                lines.append("~: estimated from the length of the text (about 3 characters "
                             "a token).")
        elif used:
            lines.append("Tokens: none in the context until used; %s when used (deferred "
                         "tools load when Claude looks them up; not added to any total)."
                         % used)
        else:
            lines.append("Tokens: no number for it%s." % (
                " (%s)" % n.note if n.note and n.kind not in ("skill", "agent") else ""))
        if n.note and n.kind in ("skill", "agent"):
            what = n.note
            if what.startswith(invmod.ELSEWHERE_NOTE):   # said in Session: below
                what = what[len(invmod.ELSEWHERE_NOTE):].lstrip("; ")
            if what:
                lines.append("What it does: %s" % what)
        elif n.note:
            lines.append("Note: %s" % n.note)
        if isinstance(n.ref, TreeNode) and n.ref.reason:
            lines += ["", "Session: %s" % n.ref.reason]
        elif n.detail:
            lines += [""] + [n.detail]
        if n.link and inv is not None:
            other = next((x for _, x in invmod.walk(inv.nodes) if x.key == n.link), None)
            if other is not None:
                lines.append("Related: %s (%s)." % (other.name, invmod.GROUP_NAME.get(
                    other.group, other.group)))
        lines += self._node_extra(n, inv, d)
        if n.children:
            lines += ["", "Below it (enter shows them):"]
            nw = min(44, max(dwidth(clean(k.name)) for k in n.children))
            for k in n.children[:40]:
                lines.append("  %s %8s  %s" % (fit(k.name, nw), inv_tokens(k), k.state))
            if len(n.children) > 40:
                lines.append("  and %d more" % (len(n.children) - 40))
        if n.kind == "group" and n.group == "attention":
            lines += ["", "Why each one needs attention:"]
            for k in n.children:
                why = k.ref.reason if isinstance(k.ref, TreeNode) and k.ref.reason else ""
                lines.append("  %s %s: %s%s" % (node_kind_word(k), k.name, k.attention,
                                                ". " + why if why else ""))
        keys = []
        if "o" in n.actions:
            keys.append("o turns it on or off here (O asks where)" if n.kind != "server"
                        else "o turns it off or on for this folder only (asks for y)")
        if keys:
            lines += [""] + keys
        if n.kind == "group" and inv is not None and inv.notes:
            lines += ["", "About the numbers:"] + ["  " + x for x in inv.notes]
        lines += ["", "Folder: " + short_path(d, self.home)]
        lines += self._session_facts(inv) if n.kind == "group" else []
        lines += ["", CLOSE_TEXT]
        self.overlay = ("explain " + ("%s %s" % (word, n.name) if word else n.name), lines)

    def _session_facts(self, inv):
        """The session's Claude Code version and tmux pane (e page of a
        top-level group in session mode; the left pane's panel has them)."""
        pl = self.place()
        s = pl.get("session") if pl is not None else None
        if s is None or inv is None or inv.mode != "session":
            return []
        ver = unk(s.version, False) or s.version
        cur = resolve.version_behind(s.version)
        out = ["Claude Code version: %s%s" % (ver, "; %s is installed" % cur if cur else "")]
        if isinstance(s.tmux, str) and s.tmux:
            out.append("Tmux: %s (t shows more)" % clean(s.tmux))
        return out

    def _node_extra(self, n, inv, d):
        """The e page lines the old views had for this kind of row."""
        out = []
        ref, target = n.ref, n.target
        if n.kind == "server" and isinstance(target, (list, tuple)) and len(target) == 4:
            off = sources.disabled_mcp_servers(d)
            switch = resolve.mcp_switch_name(target)
            is_off = None if switch is None else UNKNOWN if off is UNKNOWN else switch in off
            out += [""] + [x for x in mcp_lines(target, is_off)[2:] if x != CLOSE_TEXT]
        if isinstance(ref, PluginState):
            facts = plugin_facts(ref)
            if facts:
                out += ["", facts]
        if isinstance(ref, TokenRow) and inv is not None and inv.mode == "remote":
            out += [""] + [x for x in token_lines(ref, inv.usage, self.home)[2:]
                           if x != CLOSE_TEXT]
        elif isinstance(ref, TokenRow) and ref.detail and ref.detail != n.detail:
            out += ["", ref.detail]
        if n.kind == "group" and n.group == "system" and inv is not None \
                and self.loader.context:
            ctx = self.loader.context_start(d)
            try:
                trust = sources.context_trust(d) if ctx is NOT_TRUSTED else None
            except OSError:
                trust = None
            out += [""] + ctx_overview_lines(ctx, trust, self.home)
        if isinstance(ref, tuple) and len(ref) == 4 and n.kind == "hook":
            where = "this session" if inv is not None and inv.mode == "session" \
                else "this directory's newest session"
            out += [""] + [x for x in hook_lines(ref, self.home, where) if x != CLOSE_TEXT]
        name = None
        owner = n.key.split("/", 1)[1] if n.group == "skills" and n.key.count("/") == 1 \
            else None
        layer = {"bundled": LAYER_BUNDLED}.get(owner) or (
            owner[len("dir:"):] if owner and owner.startswith("dir:") else None)
        if layer in GROUP_TEXT:
            out += ["", GROUP_TEXT[layer]]
        if owner == "plugin:" + SYNCED_SKILL_PREFIX:
            name = SYNCED_SKILL_PREFIX
        elif isinstance(ref, PluginState):
            name = ref.plugin.id
        elif n.kind == "skill" and getattr(ref, "name", None) and \
                not isinstance(ref, (TokenRow, TreeNode)):
            name = ref.name
        elif n.kind == "skill" and isinstance(ref, TreeNode):
            name = ref.title
        if name is not None:
            try:
                ex = self.loader.explain(name, d)
            except Exception as e:   # the rest of the page still shows
                return out + ["", "Settings: could not be read (%s)." % e]
            if isinstance(ref, Skill):
                status = skill_status_text(ref, ex.summary)
                if status:
                    out += ["", status]
            out += ["", ex.summary, ""]
            out += layer_lines(ex.layers, lambda p: short_path(p, self.home))
        return out

    def _explain_remote(self):
        """e on a remote-control session in the left pane."""
        pl = self.place()
        inv = self.inventory()[0]
        lines = [INV_TEXT, "", "Shown: %s in %s." % (
            remote.label(pl["remote"], pl.get("label")), short_path(pl["dir"], self.home)),
            ""]
        if inv is not None:
            lines += inv.notes
        lines += [""] + remote_help_lines() + ["", CLOSE_TEXT]
        self.overlay = ("explain " + remote.label(pl["remote"], pl.get("label")), lines)

    def _tmux(self):
        it = self.current()
        if it is None or it["kind"] != "session":
            self.status = "select a session in the left pane first"
            return
        s = it["session"]

        def v(x):
            return unk(x, short=False) or str(x)
        lines = ["session   %s" % session_label(s),
                 "kind      %s" % v(s.kind), "state     %s" % v(s.state),
                 "waiting   %s" % v(s.waiting_for), "tmux      %s" % v(s.tmux),
                 "pid       %s" % v(s.pid), "procStart %s" % v(s.proc_start),
                 "version   %s" % v(s.version), "cwd       %s" % short_path(s.cwd, self.home),
                 "", "cck v1 only shows this; it does not jump to the pane.",
                 "", CLOSE_TEXT]
        self.overlay = ("tmux info", lines)

    # -------------------------------------------------- render
    def detail_lines(self, width, n):
        """n lines about the selection: its panel (what it is, the one
        point that matters, a few facts), or a status message."""
        self._why_from = n
        self._panel_roles = None
        panel = self.panel(width)
        if panel is not None:
            panel = panel[:n]
            self._panel_roles = [role for _, role in panel]
            return [t for t, _ in panel] + [""] * (n - len(panel))
        return [self.detail_text(width)][:n] + [""] * (n - 1)

    def panel(self, width):
        """[(text, role)] of the bottom panel of the selection (help: Left
        pane), or None: a status message, or nothing selected."""
        it = self.current()
        if self.status or it is None:
            return None
        row = self.selected_row(width)
        kind = row["kind"] if row is not None else None
        if it["kind"] == "tool":
            if kind == "plugin":
                return unused_plugin_panel(row["state"], width)
            if kind == "disk":
                return disk_panel(row["item"], row["size"], width, self.home)
            panel = row_panel(row, width) if row is not None else None
            return panel or self.tool_panel(width)
        if kind == "node":
            return self._node_panel(row, width)
        if it["kind"] == "project":
            return self.project_panel(width)
        if it["kind"] == "remote":
            pl = self.place()
            inv = self.inventory()[0]
            return remote_panel(getattr(inv, "usage", None), {
                "mode": "remote", "dir": pl["dir"], "session": pl["remote"],
                "name": pl.get("label")}, width, self.home)
        if it["kind"] == "session":
            return session_panel(it["session"], self.current_detail(), self.home,
                                 width, loading=self.details is None)
        return None

    def _node_panel(self, row, width):
        """The bottom panel of a row of the drill-down: the detailed panel
        the old views had for its kind where there is one (a plugin, an
        MCP server or a skill of a project, a session's skill or agent, a
        hook), else node_panel."""
        n = row["node"]
        parent = self._inv_parent(row)
        inv = self.inventory()[0]
        mode = getattr(inv, "mode", "project")
        off = self._node_off(n) if n.kind == "server" else None
        ref, target = n.ref, n.target
        if mode != "remote":
            if isinstance(ref, TreeNode) and ref.kind in ("skill", "agent"):
                return sskill_panel(ref, width)
            if n.kind == "hook" and isinstance(ref, tuple) and len(ref) == 4:
                return hook_panel(ref, width, session=mode == "session")
            if not n.attention:
                if isinstance(target, PluginState) and n.group == "plugins":
                    return plugin_panel(target, width)
                ctx = self.loader.context_start(inv.dir) if self.loader.context \
                    else UNKNOWN
                if mode == "project" and n.kind == "server" and \
                        isinstance(target, (list, tuple)) and len(target) == 4:
                    tok = resolve.context_server(ctx, target) if isinstance(
                        ctx, resolve.ContextStart) else None
                    return mcp_panel(target, tok, ctx, width, self.loader.context, off=off)
                if mode == "project" and isinstance(ref, Skill):
                    st = parent.target if parent is not None and isinstance(
                        parent.target, PluginState) else None
                    return skill_panel(ref, st, ctx, width)
            elif isinstance(target, PluginState) and target.mark == MARK_MISSING:
                return plugin_panel(target, width)
        return node_panel(n, parent, width, inv, self.home, off)

    def tool_panel(self, width):
        """The bottom panel of the selected TOOLS item."""
        if self._tool() == "disk":
            items, sizes = self.disk_items()
            return disk_tool_panel(items, sizes, width)
        cands = self.unused_states()
        total, unknown = resolve.unused_total(cands) if cands is not None else (0, 0)
        return unused_tool_panel(cands, total, unknown, width)

    def keys_text(self, width):
        """The keys that do something for the current selection."""
        if self.searching:
            self._key_spots = []
            return _pick(width, SEARCH_KEYS_LINE, SEARCH_KEYS_LINE_SHORT)
        it = self.current()
        if self.focus == "left":
            pairs = [("j/k", "move"), ("enter/→", "open"), ("/", "search")]
            if it is not None and it["kind"] == "session":
                pairs.append(("t", "tmux"))
            if self._needs_measure():
                pairs.append(("m", "measure"))
        elif self.place() is not None:
            pairs = self._inv_keys()
        else:
            row = self.selected_row()
            kind = row["kind"] if row else None
            pairs = [("j/k", "move")]
            if row is not None and _foldable(row):
                pairs.append(("enter", "fold"))
            pairs += [("←", "back"), ("e", "explain"), ("s/S", "sort")]
            if kind == "disk":
                pairs.append(("x", "delete"))
            if kind == "plugin":
                st = self.selected_plugin_state()
                pairs.append(("o", self.toggle_hint(st) if st is not None else "on/off"))
            if self._tool() != "disk":   # nothing folds in the disk table
                pairs.append(("z", "fold all"))
            pairs.append(("/", "search"))
            if self.query:
                pairs.append(("esc", "clear"))
        pairs += [("tab", "pane"), ("r", "reload"), ("?", "help"), ("q", "quit")]
        if dwidth(" ".join("%s %s" % p for p in pairs)) > width:
            # Too narrow for every pair: tab and j/k go first (keys_line
            # drops them first anyway), then the o hint goes back to its
            # short form before keys_line drops more.
            trial = [p for p in pairs if p[0] not in ("tab", "j/k")]
            if dwidth(" ".join("%s %s" % p for p in trial)) <= width:
                pairs = trial
            else:
                pairs = [("o", "on/off") if k == "o" else (k, w) for k, w in pairs]
        self._key_spots = []
        text = keys_line(pairs, width, self._key_spots)
        self._key_spots = [(a + 2, b + 2, k) for a, b, k in self._key_spots]   # "│ "
        return text

    def _needs_measure(self):
        """True when m has something to measure for the place shown: its
        folder is not trusted, or claude-code-remote was not measured for
        that reason."""
        pl = self.place()
        if pl is None or not pl.get("dir") or not self.loader.context:
            return False
        try:
            if self.loader.context_start(pl["dir"]) is NOT_TRUSTED:
                return True
            entry = self._remote_entry(pl) if pl["mode"] == "remote" else None
        except Exception:
            return False
        return isinstance(entry, dict) and bool(entry.get("untrusted"))

    def _node_off(self, n):
        """True / False: the MCP server of node n is off / on for the folder
        shown; None: cck cannot switch it."""
        row = n.target
        switch = resolve.mcp_switch_name(row) if isinstance(row, (list, tuple)) else None
        if switch is None:
            return None
        off = sources.disabled_mcp_servers(self.current_dir())
        return None if off is UNKNOWN else switch in off

    def _inv_keys(self):
        """The keys line of the inventory view (right pane focused)."""
        row = self.selected_row()
        n = row["node"] if row is not None and row["kind"] == "node" else None
        pl = self.place()
        pairs = [("j/k", "move")]
        if n is not None and (n.children or row.get("parents") is not None):
            pairs.append(("enter/→", "open"))
        pairs += [("←", "back"), ("e", "explain")]
        if self.sort_kind() is not None:
            pairs.append(("s/S", "sort"))
        # o is offered exactly where the row has a switch mark (node_switch).
        if n is not None and n.kind == "server" and node_switch(n) is not None:
            pairs.append(("o", "off here" if node_switch(n) else "on here"))
        elif n is not None and isinstance(n.target, PluginState) \
                and node_switch(n) is not None:
            pairs.append(("o", self.toggle_hint(n.target)))
        if self._needs_measure():
            pairs.append(("m", "measure"))
        if n is not None and pl["mode"] == "remote" and (
                n.name in (remote.REMOTE_SERVER, remote.ARTIFACTS_SERVER) or
                n.key.startswith("mcp/%s/" % remote.REMOTE_SERVER)):
            pairs.append(("p", "profile"))
        if pl["mode"] == "session":
            pairs.append(("t", "tmux"))
        pairs.append(("/", "search"))
        if self.query:
            pairs.append(("esc", "clear"))
        return pairs

    def detail_text(self, width):
        """The bottom panel as one line of text (a status message, else the
        panel's lines joined)."""
        if self.status:
            return self.status
        panel = self.panel(width)
        return " ".join(t for t, _ in panel) if panel else ""

    def _explain_session(self, s):
        """The e page of a session in the left pane: what its panel leaves
        out."""
        detail = self.current_detail()
        lines = ["%s: %s, %s." % (session_label(s), unk(s.kind, False) or s.kind,
                                  unk(s.state, False) or s.state), "",
                 "Folder: %s" % short_path(s.cwd, self.home)]
        cur = resolve.version_behind(s.version)
        ver = unk(s.version, False) or s.version
        if cur:
            lines.append("Claude Code version: %s; %s is installed. %s." % (
                ver, cur, resolve.VERSION_NOTE[:1].upper() + resolve.VERSION_NOTE[1:] % cur))
        else:
            lines.append("Claude Code version: %s." % ver)
        lines.append("")
        p = s.pending
        if self.details is None:
            lines.append("The skill diff is still being made.")
        elif not isinstance(p, dict):
            lines.append("What a restart would change is unknown: the skill diff could "
                         "not be made.")
        else:
            add, drop = p.get(DIFF_ADD) or 0, p.get(DIFF_REMOVE) or 0
            if add or drop:
                lines.append("A restart of the session %s: the settings changed since it "
                             "started." % restart_words(
                                 add, drop, agents=s.pending_agents)[len("restart "):])
            else:
                lines.append("No restart needed: a restart would not add or drop skills.")
            if reload_note(s):
                lines.append(RELOAD_NOTE_TEXT % reload_note(s))
            else:
                lines.append("/reload-plugins does not add or remove skills in a running "
                             "session; only a restart does.")
            if p.get(DIFF_UNEXPLAINED):
                lines.append("%s: loaded, but cck found no plugin, skill folder or "
                             "Claude Code version that has %s (a restart does not "
                             "change that)." % (
                                 unknown_source_words(p[DIFF_UNEXPLAINED], long=True),
                                 "it" if p[DIFF_UNEXPLAINED] == 1 else "them"))
        nc = not_compared_text(detail, s.version)
        if nc:
            lines.append(nc[:1].upper() + nc[1:])
        lines += ["", mcp_text(detail) if self.details is not None else "MCP: loading…",
                  "Tmux: %s (t shows more)." % (unk(s.tmux, False) or s.tmux), "",
                  "Select a row in the right pane; e there explains it.", "", CLOSE_TEXT]
        self.overlay = ("explain session " + session_label(s), lines)


    def _project_data(self, p):
        """(sessions in it as session objects, badge, missing plugin names
        or None, plugins with an update, overview or None) of a project."""
        here = os.path.realpath(p.path)
        # The left pane's session items: their diffs and "!" (attention).
        sessions = [it for it in self.items if it["kind"] == "session"
                    and it["session"].cwd and os.path.realpath(it["session"].cwd) == here]
        badge = self.badges.get(p.path) or ""
        ov = self.loader.overview(p.path) if p.exists else None
        missing = updates = None
        if ov is not None:
            missing = [st.plugin.name for st in ov.states if st.mark == MARK_MISSING]
            updates = [st for st in ov.states if st.plugin.installed is True
                       and st.plugin.latest_status == LATEST_OUTDATED]
        return sessions, badge, missing, updates, ov

    def project_panel(self, width):
        """The bottom panel of the selected project (project_panel)."""
        p = self.current()["project"]
        sessions, badge, missing, updates, _ = self._project_data(p)
        kind = "folder gone" if not p.exists else "home" if self._is_home(p.path) \
            else "project"
        return project_panel(short_path(p.path, self.home), kind,
                             [(session_label(it["session"]), bool(it.get("attention")))
                              for it in sessions], badge, missing, len(updates or []), width)

    def _explain_project(self, p):
        """The e page of a project in the left pane: what the panel leaves
        out."""
        sessions, badge, missing, updates, ov = self._project_data(p)
        path = short_path(p.path, self.home)
        if not p.exists:
            lines = ["%s: this folder no longer exists; Claude Code still has data "
                     "for it (Disk usage lists it)." % path]
        elif self._is_home(p.path):
            lines = ["%s: home. Its project settings file is the user settings file, so a "
                     "plugin is on or off for every directory here (no 'on here' / 'off "
                     "here')." % path]
        else:
            lines = ["%s: a project. Its project settings (.claude/settings.json, for "
                     "everyone using the repo) and local settings (.claude/settings."
                     "local.json, only you) can turn a plugin on or off in this "
                     "directory only." % path]
        lines.append("")
        diff = "; ".join(x["phrase"] for x in badge_lines(badge))
        if badge == "settings unk":
            lines.append("A settings file here cannot be read, so which plugins are on "
                         "is unknown.")
        elif diff and self._is_home(p.path):
            lines.append("Local settings (~/.claude/settings.local.json) differ from user "
                         "settings: %s." % diff)
        elif diff:
            lines.append("Project or local settings differ from user settings in this "
                         "directory only: %s." % diff)
        else:
            lines.append("Plugins here follow user settings.")
        if missing:
            lines.append("Named in enabledPlugins but not installed: %s." % ", ".join(missing))
        if updates:
            lines.append("Updates in the local marketplace copy: %s." % ", ".join(
                "%s %s -> %s" % (st.plugin.name, st.plugin.version, unk(st.plugin.latest,
                                                                         False)
                                 or st.plugin.latest) for st in updates))
        if ov is not None:
            lines.append("Plugins: %s." % ov.summary.replace(
                " (home: project settings = user settings)", ""))
        if sessions:
            lines += ["", "Sessions here:"]
            for s in (it["session"] for it in sessions):
                facts = [f for f in session_facts(s, self.home, loading=self.details is None)
                         if not f.startswith("folder ")]
                lines.append("  %s (%s): %s" % (session_label(s), unk(s.state, False)
                                                or s.state, "; ".join(facts) or "nothing pending"))
        lines += ["", "enter opens the plugin list; e on a row explains it.", "", CLOSE_TEXT]
        self.overlay = ("explain " + path, lines)

    def session_hits(self):
        """The sessions whose name, id or directory match the search query
        (every word), shown highlighted in the left pane; [] without one."""
        if not self.query or not isinstance(self.sessions, list):
            return []
        terms = resolve.query_terms(self.query)
        return [s for s in self.sessions
                if resolve.matches(terms, session_label(s), s.session_id, s.cwd or "")]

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
        if it["kind"] == "tool" and it["tool"] == "disk":
            title = "Disk usage"
        elif it["kind"] == "tool":
            title = "Unused plugins"
        else:
            title = None
        # While typing, the query may take most of the title, and a long one
        # loses its start rather than its end and the cursor.
        sw = min(dwidth(search), max(0, width - 12 if self.searching else width // 2))
        if self.query and dwidth(search) > sw:
            search = _tail_fit("/ search: …", self.query + ("_" if self.searching else ""),
                               sw)
        search = fit(search, sw)
        if title is None:
            pl = self.place()
            room = width - dwidth(search) - 3 - dwidth("%s · %s · " % (
                MODE_WORD.get(pl["mode"], ""), clean(pl["name"])))
            folder = short_path(pl["dir"] or "?", self.home, max(8, room))
            if "…" in folder:   # rather none (the bottom panel has it) than cut
                folder = ""
            return inv_title(pl["mode"], pl["name"], folder, width, search)
        return fit(" " + fit(title, width - sw - 2).rstrip(), width - sw) + search

    def right_summary(self, width):
        """Line 2 of the right pane: the context size (a project or a
        session), or the size of a tool's list."""
        it = self.current()
        if it is None:
            return ""
        if it["kind"] == "tool" and it["tool"] == "disk":
            items, sizes = self.disk_items()
            if items is None:
                return " loading…"
            waiting = sum(1 for v in sizes.values() if v is None)
            known, unknown = disk.total(items, sizes)
            if waiting:
                return " sizing… %d of %d done, %s so far" % (
                    len(items) - waiting, len(items), disk.fmt_size(known))
            free = disk.total([i for i in items if i.deletable], sizes)[0]
            return " %s in %d items%s; %s not in use" % (
                disk.fmt_size(known), len(items),
                " (+%d not readable)" % unknown if unknown else "", disk.fmt_size(free))
        if it["kind"] == "tool":
            cands = self.unused_states()
            if cands is None:
                return " loading…"
            total, unknown = resolve.unused_total(cands)
            return " %d never used, on in ~: ~%d tokens per session%s" % (
                len(cands), total, " (+%d not known)" % unknown if unknown else "")
        inv, why, measuring = self.inventory()
        pl = self.place()
        meas = "measuring: /context runs in %s…" % short_path(pl["dir"] or "?", self.home) \
            if measuring else None
        if inv is None:
            return fit(" " + (meas or why), width)
        why = inv.used_why
        if why == NOT_TRUSTED.text and self.loader.context:
            why += " (m measures)"
        return ctx_bar_line(inv.used, inv.max, inv.used_when, why, width, meas,
                            inv.max_why)

    def right_line3(self, width):
        """(line 3 of the right pane, warn): the one thing that matters."""
        it = self.current()
        if it is None:
            return "", False
        if it["kind"] == "tool":
            kind = "disk" if it["tool"] == "disk" else "unused"
            col, desc = self.sorts[kind]
            order = sort_order_words(kind, col, desc)
            if kind == "disk":
                if self.sorts["disk"] == SORT_DEFAULT["disk"]:
                    order = "largest first"
                else:
                    order = "by %s, %s" % (sort_word(kind, col), order)
                forms = ["Claude Code data, %s; x deletes the selected item after y" % order,
                         "Claude Code data, %s; x deletes after y" % order,
                         "Claude Code data, %s" % order, order]
            else:
                if self.sorts["unused"] == SORT_DEFAULT["unused"]:
                    order = "most tokens first"
                else:
                    order = "by %s, %s" % (sort_word(kind, col), order)
                forms = ["Candidates only, %s; o turns the selected one off everywhere"
                         % order, "Candidates only, %s; o: off" % order,
                         "Candidates only, %s" % order, "Candidates only", "candidates"]
            text = next((f for f in forms if dwidth(f) + 1 <= width), forms[-1])
            return fit(" " + text, width), False
        inv = self.inventory()[0]
        if inv is None or not inv.headline:
            return fit("", width), False
        mark = " " + ("! " if inv.warn else "")
        for text in [inv.headline] + list(inv.headline_forms):
            if dwidth(mark + text) <= width:
                return fit(mark + text, width), inv.warn
        return fit_clauses(mark + (inv.headline_forms or [inv.headline])[-1], width), \
            inv.warn

    def right_head(self, width):
        """Line 4: the column names."""
        if self._tool() == "disk":
            return disk_header(width, *self.sorts["disk"])
        if self._tool() is not None:
            return plugin_header(width, order=self.sorts["unused"])
        lay = self._inv_lays.get(width)
        if not lay:
            return fit("", width)
        kind, order = lay.get("sort", (None, None))
        return inv_header(lay, width, order, kind)

    def _layout(self, height, width):
        """(left width, right width, body rows) for a normal-size screen."""
        lw = min(24 if width < 100 else 32, max(16, (width - 3) // 3))
        return lw, width - lw - 3, height - 5 - detail_rows(height)

    def render(self, height, width):
        """Return exactly height strings, each at most width columns."""
        self._sync()
        self._apply_restore()
        self.too_small = width < MIN_W or height < MIN_H
        if not self.too_small:
            self._right_w = self._layout(height, width)[1]
        if self.too_small:
            msg = ["cck: terminal too small", "need %dx%d, have %dx%d" % (
                MIN_W, MIN_H, width, height), "q quit"]
            lines = [fit(m, width) for m in msg][:height]
            return lines + [fit("", width)] * (height - len(lines))
        lw, rw, body = self._layout(height, width)
        it = self.current()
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
            self._overlay_shown = shown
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
            rows = self.right_rows(rw)   # first: it may load what the labels count
            labels = dict(self.tools())
            for x in self.items:
                if x["kind"] == "tool":
                    x["label"] = labels.get(x["tool"], x["label"])
            # left pane
            left = [left_text(x, lw, self.home, i == self.left_sel)
                    for i, x in enumerate(self.items)]
            ltop = max(0, self.left_sel - body + 1)
            left = left[ltop:ltop + body]
            self._page["left"] = body
            left += [fit("", lw)] * (body - len(left))

            # right pane: 4 lines (what, context, the one point, columns), rows
            right = [self.right_title(rw), fit(self.right_summary(rw), rw),
                     self.right_line3(rw)[0], self.right_head(rw)]
            avail = body - 4
            self._page["right"] = avail
            if self.right_sel < self.right_top:
                self.right_top = self.right_sel
            if self.right_sel >= self.right_top + avail:
                self.right_top = self.right_sel - avail + 1
            self._right_sel_ok = (0 <= self.right_sel < len(rows)
                                  and rows[self.right_sel]["sel"])
            self._shown = []
            for i in range(self.right_top, min(len(rows), self.right_top + avail)):
                self._shown.append((len(right) + 1, rows[i]))
                # The selected row is shown by its highlight only: a ">" in
                # the first column hid the fold mark and looked like one.
                right.append(rows[i]["text"])
            right += [fit("", rw)] * (body - len(right))
            for i in range(body):
                out.append(V + left[i] + V + right[i] + V)
            out.append("├" + H * lw + "┴" + H * rw + "┤")

        for line in self.detail_lines(width - 3, detail_rows(height)):
            out.append(V + fit(" " + line, width - 2) + V)
        out.append("├" + H * (width - 2) + "┤")
        out.append(V + fit(" " + self.keys_text(width - 3), width - 2) + V)
        out.append("└" + H * (width - 2) + "┘")
        return out

    def working(self, lines, width):
        """The last screen with "working..." in the detail panel (borders kept)."""
        n = detail_rows(len(lines))
        if self.too_small or len(lines) < n + 4:
            return lines
        y = len(lines) - n - 3
        return lines[:y] + ["│" + fit(" working...", width - 2) + "│"] + lines[y + 1:]

    def styles(self, lines, height, width):
        """(row, column, length, role) color spans for the lines of the last
        render; later spans go over earlier ones."""
        return _app_styles(self, lines, height, width)

    def dim_highlight(self, height, width):
        """(row, col, length) of the left pane's selection while the right
        pane has the focus (shown dimmer), or None."""
        if width < MIN_W or height < MIN_H or self.overlay is not None \
                or self.focus == "left":
            return None
        lw, rw, body = self._layout(height, width)
        ltop = max(0, self.left_sel - body + 1)
        return (1 + self.left_sel - ltop, 1, lw)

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
        if 0 <= r < body - 4:
            return (1 + 4 + r, lw + 2, rw)
        return None


# ---------------------------------------------------------------- colors
#
# App.styles turns the lines of the last render into (row, column, length,
# role) spans; _paint gives each role a color. Columns are display columns.
# The terminal's own background stays: only text and borders get a color.

BOX_CHARS = "─│┌┐└┘├┤┴┬"
MARK_ROLE = {"G": "on", "P": "proj", "x": "warn", " ": "dim", "=": "ro", "-": "dim",
             "!": "err"}
STATE_ROLE = {"busy": "ok", "idle": "dim", "wait": "warn", "blkd": "err",
              "working": "ok", "work": "ok", "waiting": "warn", "blocked": "err"}
DIFF_ROLE = {"+": "ok", "-": "err", "?": "dim", "n/c": "dim"}
HELP_HEADINGS = ("Keys", "Mouse", "Marks (Unused plugins)", "Left pane",
                 "Right pane (a project, a session, a remote-control session)",
                 "Tools (left pane, below the sessions)",
                 "What cck changes (nothing else is written)")
KEY_WORDS = {"tab", "enter/z", "/", "e", "t", "r", "h", "q", "esc", "enter", "backspace",
             "j/k", "enter/→", "←", "z", "?", "o", "O", "s", "S", "s/S", "x", "m", "p"}
_MARK_RE = re.compile(r"\[([GPx =\-!])\]")
_DIM_RE = re.compile(r"(?<![\w/])(unk|·|…|none)(?![\w/])")
_PENDING_RE = re.compile(r"pending( [+\-?](?:\d+|unk))+|pending unk|"
                         r"restart( [+\-]\d+)+")


def _columns(line):
    """Display column where each character of line starts (and the end)."""
    cols, c = [], 0
    for ch in line:
        cols.append(c)
        c += cwidth(ch)
    cols.append(c)
    return cols


class _Spans:
    def __init__(self, lines):
        self.lines = lines
        self.out = []
        self._cols = {}

    def cols(self, y):
        if y not in self._cols:
            self._cols[y] = _columns(self.lines[y] if 0 <= y < len(self.lines) else "")
        return self._cols[y]

    def add(self, y, x, n, role):
        if n > 0 and 0 <= y < len(self.lines):
            self.out.append((y, x, n, role))

    def chars(self, y, i, j, role):
        """Span over characters i..j of line y (string indices)."""
        c = self.cols(y)
        i, j = max(0, min(i, len(c) - 1)), max(0, min(j, len(c) - 1))
        self.add(y, c[i], c[j] - c[i], role)

    def match(self, y, regex, role, x0=0, x1=None, group=0):
        """Spans of every match of regex in columns x0..x1 of line y."""
        if not 0 <= y < len(self.lines):
            return
        line, c = self.lines[y], self.cols(y)
        i = next((k for k, v in enumerate(c) if v >= x0), len(line))
        j = len(line) if x1 is None else next((k for k, v in enumerate(c) if v >= x1),
                                               len(line))
        for m in regex.finditer(line, i, j):
            if m.group(group) is not None:
                r = role(m) if callable(role) else role
                if r:
                    self.chars(y, m.start(group), m.end(group), r)

    def text(self, y, needle, role, x0=0):
        line, c = self.lines[y], self.cols(y)
        i = next((k for k, v in enumerate(c) if v >= x0), len(line))
        k = line.find(needle, i)
        if k >= 0:
            self.chars(y, k, k + len(needle), role)
        return k

    def borders(self):
        for y, line in enumerate(self.lines):
            start = None
            for k, ch in enumerate(line + "\0"):
                if ch in BOX_CHARS:
                    start = k if start is None else start
                elif start is not None:
                    self.chars(y, start, k, "border")
                    start = None


def _mark_role(m):
    return MARK_ROLE.get(m.group(1))


def _key_spans(sp, y, x0, x1):
    sp.add(y, x0, x1 - x0, "dim")
    sp.match(y, re.compile(r"(?:(?<= )|^)(\S+)(?= |$)"),
             lambda m: "key" if m.group(1) in KEY_WORDS else None, x0, x1, group=1)


def _row_spans(sp, y, row, x0, w):
    """Colors of one right-pane row at screen row y, columns x0..x0+w."""
    kind = row.get("kind")
    text = row.get("text", "")
    wide = is_wide(w)
    if kind in ("note", "empty"):
        sp.add(y, x0, w, "dim")
        return
    if kind == "path":
        sp.add(y, x0, dwidth(text.rstrip()), "path")
        return
    if kind == "node":
        node = row["node"]
        if text[:1] == CLOSED_MARK:
            sp.add(y, x0, 1, "fold")
        if text[1:2] in (SWITCH_ON, SWITCH_OFF):
            sp.add(y, x0 + 1, 1, "on" if text[1:2] == SWITCH_ON else "dim")
        lay = row.get("lay")
        if node.kind == "group" and node.group == "attention":
            sp.add(y, x0 + INV_LEAD, dwidth(inv_label(node)), "attention")
        elif node.kind == "group":
            sp.add(y, x0 + INV_LEAD, dwidth(inv_label(node)), "node")
        if lay:
            sx = x0 + INV_LEAD + lay["name"] + 1
            sp.add(y, sx, lay["state"], "warn" if node.attention else "dim")
            if lay["bar"]:
                sp.add(y, sx + lay["state"] + 1 + INV_TOK + 1, lay["bar"], "bar")
            if lay["note"]:
                sp.add(y, sx + lay["state"] + 1 + INV_TOK + 1 + lay["bar"] + 2,
                       lay["note"], "dim")
        sp.match(y, _DIM_RE, "dim", x0, x0 + w)
        return
    if kind == "section":
        sp.add(y, x0 + 1, dwidth(text.strip()), "heading")
        return
    sp.match(y, _DIM_RE, "dim", x0, x0 + w)
    if text[:1] in (OPEN_MARK, CLOSED_MARK):
        sp.add(y, x0, 1, "fold")
    srcw = 8 if wide else 4
    if kind == "plugin" and text[1:2] in (SWITCH_ON, SWITCH_OFF):
        sp.add(y, x0 + 1, 1, "on" if text[1:2] == SWITCH_ON else "dim")
    if kind == "plugin":
        st = row.get("state")
        mark = getattr(st, "mark", None)
        role = "dim" if mark is UNKNOWN else MARK_ROLE.get(mark)
        off = lead(w)
        for c, cw in plugin_cols(w):
            if c in ("st", "state") and role:
                sp.add(y, x0 + off, cw, role)
            elif c == "plugin":
                sp.add(y, x0 + off, cw, "dim" if mark in ("-", " ") else "name")
            elif c == "ver" and "*" in text[off:off + cw]:
                sp.add(y, x0 + off, cw, "warn")
            elif c in ("src", "source"):
                sp.add(y, x0 + off, cw, "src")
            off += cw + 1
    elif kind == "group":
        k = len(text) - len(text.lstrip(" " + OPEN_MARK + CLOSED_MARK))
        sp.add(y, x0 + k, max(0, w - srcw - 1 - k), "node")
        sp.add(y, x0 + w - srcw, srcw, "src")
    elif kind in ("hgroup", "mgroup", "cgroup"):
        sp.add(y, x0 + 2, max(0, dwidth(text.rstrip()) - 2), "heading")
    elif kind in ("mcp", "ccat", "mtool", "cagent"):
        k = next((i for i, ch in enumerate(text) if ch in (OPEN_MARK, CLOSED_MARK)), None)
        if k is not None:
            sp.add(y, x0 + k, 1, "fold")
        sp.match(y, re.compile(r": (loaded when used|kept free for compaction)|deferred"),
                 "dim", x0, x0 + w)
        sp.add(y, x0 + w - srcw, srcw, "src")
    elif kind == "hook":
        sp.add(y, x0 + w - srcw, srcw, "src")
    elif kind == "skill":
        sp.match(y, re.compile(r"shadowed|seen in \S+|\(ignored [^)]*\)|off \(\S+\)"),
                 "dim", x0, x0 + w)
        sp.add(y, x0 + w - srcw, srcw, "src")
    elif kind in ("sskill", "snode", "shook", "sctx"):
        node = row.get("node")
        # Column starts from the right edge: why/status 8, src, act/exp or state.
        rsw = reason_width(w) if wide else 8
        why_x = w - rsw
        src_x = why_x - 1 - srcw
        state_x, state_w = (src_x - STATE_W - 1, STATE_W) if wide else (src_x - 8, 7)
        if kind in ("sskill", "shook", "sctx"):
            d = (getattr(node, "diff", "") or "").strip()
            if d in DIFF_ROLE:
                if wide:
                    sp.add(y, x0 + state_x, state_w, DIFF_ROLE[d])
                else:
                    sp.add(y, x0 + 1, 3, DIFF_ROLE[d])
            elif wide and getattr(node, "act", "") == "yes":
                sp.add(y, x0 + state_x, state_w, "ok")
            elif wide:
                sp.add(y, x0 + state_x, state_w, "dim")
            if text[why_x:].strip():
                changed = kind == "sctx" and resolve.context_changed(row["ctx"])
                sp.add(y, x0 + why_x, rsw, "warn" if d in ("+", "-", "?") or changed
                       else "dim")
            if not wide:
                sp.match(y, re.compile(r"(?<= )no(?= )"), "dim", x0 + state_x, x0 + src_x)
        else:
            k = next((i for i, ch in enumerate(text) if ch in (OPEN_MARK, CLOSED_MARK)),
                     None)
            if k is not None:
                attention = row.get("key") == "group:attention"
                sp.add(y, x0 + k, 1, "attention" if attention else "fold")
                sp.add(y, x0 + k + 2, max(0, state_x - k - 2),
                       "attention" if attention else "node")
                sp.match(y, _MARK_RE, _mark_role, x0 + k, x0 + state_x)
                sp.match(y, re.compile(r"\((?:off here|off|missing)\)"), "warn",
                         x0 + k, x0 + state_x)
            sp.add(y, x0 + state_x, state_w, "dim")
            if text[why_x:].strip():
                sp.add(y, x0 + why_x, rsw, "warn")
        sp.add(y, x0 + src_x, srcw, "src")


def _app_styles(app, lines, height, width):
    sp = _Spans(lines)
    sp.borders()
    if not lines:
        return sp.out
    if app.too_small:
        sp.add(0, 0, dwidth(lines[0].rstrip()), "err")
        return sp.out
    lw, rw, body = app._layout(height, width)
    # title bar
    sp.text(0, "cck", "title")
    if "loading" in lines[0]:
        sp.chars(0, 6, len(lines[0].rstrip("─┐ ")), "busy")
    if app.overlay is not None:
        otitle, _ = app.overlay
        ow = width - 2
        sp.add(1, 2, dwidth(otitle), "path")
        sp.match(1, re.compile(r"j/k scroll .*$"), "dim", 1, width - 1)
        is_help = otitle == "help"
        for y in range(2, 1 + body):
            line = lines[y][1:-1] if len(lines[y]) > 2 else ""
            stripped = line.strip()
            if is_help and stripped in HELP_HEADINGS and line.startswith(" " + stripped):
                sp.add(y, 2, dwidth(stripped), "heading")
                continue
            if stripped == CLOSE_TEXT or stripped.startswith("(") and stripped.endswith(")"):
                sp.add(y, 1, ow, "dim")
                continue
            if line.startswith(" " + DECIDES):
                sp.add(y, 2, ow - 1, "decides")
            if app.toggle_plan is not None:
                sp.match(y, re.compile(r"^│ (\d)  "), "key", group=1)
                sp.match(y, re.compile(r"\((?:but [^)]*)\)"), "warn")
            if is_help:
                sp.match(y, re.compile(r"^│   (\S(?:\S| (?=\S))*)(?=  +[^\s│])"),
                         "key", group=1)
            sp.match(y, _MARK_RE, _mark_role, 1, width - 1)
            sp.match(y, _DIM_RE, "dim", 1, width - 1)
    else:
        # the focused pane's borders
        for y in range(1, 1 + body):
            for x in ((0, lw + 1) if app.focus == "left" else (lw + 1, width - 1)):
                sp.add(y, x, 1, "focus")
        # left pane (sessions whose name matches the search stand out)
        hits = {x.session_id for x in app.session_hits()}
        ltop = max(0, app.left_sel - body + 1)
        for i, it in enumerate(app.items[ltop:ltop + body]):
            y = 1 + i
            kind = it["kind"]
            if kind == "header":
                sp.add(y, 2, dwidth(it["text"].strip()), "heading")
            elif kind == "session":
                sw = state_width(lw)
                st = (lines[y][1 + lw - sw:1 + lw].split() or [""])[-1] \
                    if len(lines[y]) > lw else ""
                hit = it["session"].session_id in hits
                sp.add(y, 1, lw - sw, "search" if hit else "name")
                if st:
                    sp.add(y, 1 + lw - dwidth(st), dwidth(st), STATE_ROLE.get(st, "dim"))
                if it.get("attention"):   # the "!" just before the state
                    sp.add(y, 1 + lw - dwidth(st) - 2, 1, "warn")
            elif kind == "remote":
                sp.add(y, 1, lw - 6, "name")
                sp.add(y, 1 + lw - 6, 6, "ok")
            elif kind == "project":
                sp.add(y, 1, lw, "name")
                sp.match(y, re.compile(r"\(gone\)"), "dim", 1, 1 + lw)
            elif kind == "info":
                if it.get("badge"):
                    sp.add(y, 1, lw, "proj")
                else:
                    sp.add(y, 1, lw, "dim")
        # right pane
        x0 = lw + 2
        k = sp.text(1, "/ search", "search" if app.query or app.searching else "dim", x0)
        end = sp.cols(1)[k] if k >= 0 else x0 + rw
        sp.add(1, x0, end - x0, "path")
        sp.match(2, _PENDING_RE, "warn", x0, x0 + rw)
        sp.match(2, re.compile(r"mcp ok"), "ok", x0, x0 + rw)
        sp.match(2, re.compile(r"\d+ fail"), "err", x0, x0 + rw)
        sp.match(2, re.compile(r"\d+ not compared|n/c ?\d+"), "dim", x0, x0 + rw)
        # the same in words (session header)
        sp.match(2, re.compile(r"restart (?:adds|drops) \d+(?: and drops \d+)?"),
                 "warn", x0, x0 + rw)
        sp.match(2, re.compile(r"MCP ok"), "ok", x0, x0 + rw)
        sp.match(2, re.compile(r"\d+ failed"), "err", x0, x0 + rw)
        sp.match(2, re.compile(BAR_EMPTY + "+"), "dim", x0, x0 + rw)
        sp.add(3, x0, rw, "warn" if app.right_line3(rw)[1] else "dim")
        sp.add(4, x0, rw, "colhead")
        for y, row in app._shown:
            _row_spans(sp, y, row, x0, rw)
    # detail panel and keys
    n = detail_rows(height)
    first = 2 + body
    if app.status.startswith("error"):
        sp.add(first, 1, width - 2, "err")
    elif app._panel_roles is not None:
        # project panel: the path, the "!" line, the facts
        for i, role in enumerate(app._panel_roles):
            text = lines[first + i][2:-1] if first + i < len(lines) else ""
            if role == "head":
                sp.add(first + i, 2, dwidth(text.split(PANEL_SEP)[0].rstrip()), "path")
            elif role:
                sp.add(first + i, 2, dwidth(text.rstrip()), role)
    else:
        for y in range(first + app._why_from, first + n):
            sp.add(y, 1, width - 2, "why")
    _key_spans(sp, first + n + 1, 1, width - 1)
    return sp.out

# ---------------------------------------------------------------- curses

def _key_name(ch, curses):
    names = {curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_RESIZE: "resize",
             curses.KEY_LEFT: "left", curses.KEY_RIGHT: "right",
             curses.KEY_BACKSPACE: "backspace", curses.KEY_ENTER: "enter",
             curses.KEY_NPAGE: "pgdn", curses.KEY_PPAGE: "pgup",
             curses.KEY_HOME: "home", curses.KEY_END: "end",
             curses.KEY_MOUSE: "mouse"}
    if isinstance(ch, int):
        return names.get(ch, "")
    return {"\t": "tab", "\n": "enter", "\r": "enter", "\x1b": "esc",
            "\x7f": "backspace", "\x08": "backspace"}.get(ch, ch)


def setup_mouse(curses):
    """Turn on mouse reports (clicks and the wheel); returns the masks
    read_mouse needs, or None when the terminal has no mouse."""
    wheel_down = getattr(curses, "BUTTON5_PRESSED", 0)
    click = curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED | curses.BUTTON1_RELEASED
    want = click | curses.BUTTON4_PRESSED | wheel_down
    try:
        avail, _ = curses.mousemask(want)
        curses.mouseinterval(0)   # report a click at once, not after a delay
    except (curses.error, AttributeError):
        return None
    if not avail:
        return None
    # Without BUTTON5 (older ncurses), wheel down arrives as 0x200000.
    return {"click": curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED,
            "up": curses.BUTTON4_PRESSED, "down": wheel_down or 0x200000}


def read_mouse(app, curses, masks, height, width):
    """The key a mouse event means (selecting what it points at), or None."""
    if masks is None:
        return None
    try:
        _, x, y, _, state = curses.getmouse()
    except curses.error:
        return None
    for button in ("up", "down", "click"):
        if state & masks[button]:
            return app.mouse_key(y, x, button, height, width)
    return None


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
        mouse_off = sources.ui_prefs().get("mouse") == "off"
        mouse = None if mouse_off else setup_mouse(curses)
        app = App(start_dir, loader)
        colors = Colors(curses)
        painted = loaded = False
        while not app.done:
            h, w = scr.getmaxyx()
            seen = app.loader.version
            try:
                lines = app.render(h, w)
            except Exception as e:  # never leave the terminal broken
                lines = [fit("render error: %s" % e, w), fit("q quit", w)]
                lines += [""] * (h - len(lines))
            try:
                spans = app.styles(lines, h, w) if colors.ok else ()
            except Exception:   # colors are optional: never break the screen
                spans = ()
            _paint(scr, lines, w, app.highlight(h, w), ascii_only, curses, colors, spans,
                   app.dim_highlight(h, w))
            if not painted:
                painted = True
                timing("first paint")
            # While anything loads, wake up every 100 ms to move the spinner
            # and show what arrived; a job that ended during this render
            # changed the version. Otherwise wait for a key.
            loading = app.loader.busy() or app.loader.version != seen
            quiet = getattr(app.loader, "pending", lambda: False)()
            # Idle: wake once a second to look for changed files (poll).
            scr.timeout(100 if loading or quiet else 1000)
            if not loading and not loaded:
                loaded = True
                timing("all loaded")
            try:
                ch = scr.get_wch()
            except curses.error:
                app.poll()
                continue   # timeout: repaint
            key = _key_name(ch, curses)
            if key == "resize":
                continue
            if key == "mouse":
                key = read_mouse(app, curses, mouse, h, w)
                if not key:
                    continue
            if key == "M" and app.overlay is None:
                # Mouse reports stop the terminal from selecting text:
                # off lets the user drag to select and copy.
                if mouse is None:
                    mouse = setup_mouse(curses)
                    app.status = ("mouse on: click and scroll work; M turns it off to "
                                  "select text")
                else:
                    try:
                        curses.mousemask(0)
                    except curses.error:
                        pass
                    mouse = None
                    app.status = ("mouse off: drag to select and copy text; M turns it "
                                  "back on")
                prefs = sources.ui_prefs()
                prefs["mouse"] = "on" if mouse is not None else "off"
                sources.save_ui_prefs(prefs)
                continue
            if app.slow_key(key):
                _paint(scr, app.working(lines, w), w, None, ascii_only, curses, colors, spans)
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
    # left half-written. This runs after an error too. A /context run still
    # in progress left an empty ~/.claude/projects/<enc>/memory behind:
    # finish_context waits briefly for claude to exit and removes it.
    sources.stop_running()
    sources.finish_context()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


# role -> (256-color foreground, 8-color foreground name, bold); -1 is the
# terminal's own color. The background is always the terminal's own.
PALETTE = {
    "border": (67, "BLUE", False), "title": (81, "CYAN", True),
    "busy": (179, "YELLOW", False), "heading": (140, "MAGENTA", True),
    "colhead": (109, "CYAN", True), "path": (117, "CYAN", True),
    "name": (-1, None, False), "node": (-1, None, True),
    "on": (114, "GREEN", True), "proj": (80, "CYAN", True), "ro": (111, "BLUE", False),
    "ok": (114, "GREEN", False), "warn": (179, "YELLOW", False),
    "err": (203, "RED", True), "attention": (209, "RED", True),
    "dim": (244, None, False), "src": (139, "MAGENTA", False),
    "fold": (73, "CYAN", False), "key": (81, "CYAN", True),
    "search": (221, "YELLOW", True), "decides": (114, "GREEN", True),
    "focus": (81, "CYAN", True), "why": (180, "YELLOW", False),
    "bar": (73, "CYAN", False),
}
SELECT_BG = (24, "BLUE")   # background of the selected row (256 / 8 colors)
SELECT_FG = (255, "WHITE")
DIM_SELECT_BG = (237, "BLACK")   # the other pane's selection


def use_color():
    """Colors unless NO_COLOR is set (https://no-color.org)."""
    return not os.environ.get("NO_COLOR")


class Colors:
    """curses attributes per role, plain and on the selected row."""

    def __init__(self, curses):
        self.ok = False
        self.attr, self.sel, self.dsel = {}, {}, {}
        self.select = curses.A_REVERSE
        self.dim_select = 0
        if not use_color() or not curses.has_colors():
            return
        try:
            curses.start_color()
            curses.use_default_colors()
        except curses.error:
            return
        rich = getattr(curses, "COLORS", 8) >= 256 and getattr(curses, "COLOR_PAIRS", 0) > 64

        def color(spec):
            v256, name = spec[0], spec[1]
            if rich:
                return v256
            return getattr(curses, "COLOR_" + name) if name else -1

        bg = color(SELECT_BG)
        dbg = color(DIM_SELECT_BG) if rich else -1
        try:
            curses.init_pair(1, color(SELECT_FG), bg)
            curses.init_pair(2, -1, dbg)
            self.select = curses.color_pair(1)
            # 8 colors: no gray to spare, so the other pane's selection is underlined.
            self.dim_select = curses.color_pair(2) | (0 if rich else curses.A_UNDERLINE)
            for n, (role, spec) in enumerate(sorted(PALETTE.items())):
                fg = color(spec)
                extra = curses.A_BOLD if spec[2] else 0
                if role == "dim" and not rich:
                    extra |= curses.A_DIM
                base = 3 + 3 * n
                curses.init_pair(base, fg, -1)
                curses.init_pair(base + 1, fg if fg != -1 else color(SELECT_FG), bg)
                curses.init_pair(base + 2, fg, dbg)
                self.attr[role] = curses.color_pair(base) | extra
                self.sel[role] = curses.color_pair(base + 1) | extra
                self.dsel[role] = curses.color_pair(base + 2) | extra | (
                    0 if rich else curses.A_UNDERLINE)
        except curses.error:
            self.attr, self.sel, self.dsel = {}, {}, {}
            self.select = curses.A_REVERSE
            self.dim_select = 0
            return
        self.ok = True


def _paint(scr, lines, width, hl, ascii_only, curses, colors=None, spans=(), dim_hl=None):
    scr.erase()
    for y, line in enumerate(lines):
        if ascii_only:
            line = line.translate(BOX_ASCII).encode("ascii", "replace").decode("ascii")
        try:
            scr.addstr(y, 0, line)
        except curses.error:
            pass   # writing the bottom-right cell or a too-small window
    ok = colors is not None and colors.ok
    if ok and dim_hl is not None:
        try:
            scr.chgat(dim_hl[0], dim_hl[1], dim_hl[2], colors.dim_select)
        except curses.error:
            pass
    if hl is not None:
        y, x, n = hl
        try:
            scr.chgat(y, x, n, colors.select if ok else curses.A_REVERSE)
        except curses.error:
            pass
    if ok:
        for y, x, n, role in spans:
            if x >= width:
                continue
            n = min(n, width - x)
            on_sel = hl is not None and y == hl[0] and hl[1] <= x < hl[1] + hl[2]
            on_dim = dim_hl is not None and y == dim_hl[0] and \
                dim_hl[1] <= x < dim_hl[1] + dim_hl[2]
            table = colors.sel if on_sel else colors.dsel if on_dim else colors.attr
            attr = table.get(role)
            if attr is None:
                continue
            try:
                scr.chgat(y, x, n, attr)
            except curses.error:
                pass
    scr.refresh()
