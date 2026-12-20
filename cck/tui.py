"""Interactive curses UI for cck."""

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

from . import disk, mcpswitch, profiles, remote, resolve, restarts, sources, switchcmd
from . import inventory as invmod
from .model import (
    DIFF_ADD,
    DIFF_REMOVE,
    DIFF_UNEXPLAINED,
    LATEST_OUTDATED,
    LAYER_ACCOUNT,
    LAYER_BUNDLED,
    LAYER_PROJECT_COMMANDS,
    LAYER_PROJECT_SKILLS,
    LAYER_SKILLS,
    LAYER_USER_COMMANDS,
    MARK_MISSING,
    NA,
    NONE_RECORDED,
    NOT_TRUSTED,
    SRC_ABBR,
    SYNCED_SKILL_PREFIX,
    UNKNOWN,
    UNKNOWN_SHORT,
    PluginState,
    Skill,
    TokenRow,
    TreeNode,
)
from .sources import _plural

_T0 = time.monotonic()
OPEN_MARK, CLOSED_MARK = "▾", "▸"   # tree nodes ("v" / ">" in ASCII mode)
SWITCH_ON, SWITCH_OFF, SWITCH_MIXED = "◉", "○", "◐"
MIXED = "mixed"   # group_switch: some rows below on, some off
MARKED = "✓"
KEPT_MARK = "⊘"
MIN_W, MIN_H = 60, 14
PENDING = "pending"   # a value still loading in the background (tok column: "…")
LOADING = ("sessions", "diffs", "plugins", "skills", "tokens", "inventory", "disk",
           "switches")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"   # header while loading; "|/-\\" in ASCII mode
LEGEND_PLUGINS = ("[G]user [P]project [x]off here [ ]off [=]r/o [-]r/o off [!]missing"
                  " *=update unk=unknown ·=n/a")
LEGEND_HOME = "[G]on here [ ]off [=]r/o [-]r/o off [!]missing *=update unk=unknown ·=n/a"
LEGEND_SESSION = ("+=a restart adds it -=a restart drops it ?=source not found "
                  "n/c=not compared\nbndl=bundled unk=unknown ·=n/a")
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
    "cck mostly reads. Only o, O, x, m, p, R and u change things; see",
    "'What cck changes' below. A running session keeps its skills until",
    "you restart it (! in the left pane; R on it restarts it):",
    "/reload-plugins applies plugins turned on or off and their agents,",
    "but not skills.",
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
    "  z              in Switches: show or hide the rows that cost nothing",
    "                 at start",
    "  /              search the whole list shown, every level (esc",
    "                 ends); enter on a match goes there. Sessions whose",
    "                 name or folder match are highlighted in the",
    "                 left pane",
    "  e              explain the selected row in full, or the project",
    "                 or session selected in the left pane",
    "  o              turn the selected row on or off where you are: a",
    "                 plugin in ~ for every directory (user settings), in a",
    "                 project or a session only in that directory, for you",
    "                 (local settings); an MCP server for that folder only,",
    "                 the way /mcp does; your own skill (not a plugin's) in",
    "                 the folder's .claude/settings.local.json",
    "                 skillOverrides. On a group or skill folder row, o",
    "                 turns off everything switchable below it (or on, when",
    "                 all are off); with marks (space), every marked row.",
    "                 It lists each change, the file it writes and the",
    "                 tokens saved, and asks for y (backup in",
    "                 ~/.cache/cck/backup/ first); o again or U undoes it.",
    "                 The keys line says what o does here: off everywhere,",
    "                 on here only, or overridden here (a later settings",
    "                 layer still wins)",
    "  O              the same, but first asks where plugins go (also: for",
    "                 everyone using the repo, in its .claude/settings.json)",
    "  space          in the right pane: mark the selected row (o / O",
    "                 switch the marks); on a group, mark every switchable",
    "                 row below it (again: unmark); esc clears the marks",
    "                 A marked row shows %s in color; a group row says how" % MARKED,
    "                 many rows below it are marked; the panel names them",
    "  u              in Switches: mark every row with a suggestion",
    "                 (again: unmark them); the title says marked N: -X",
    "                 at start (what the marks save in every session)",
    "                 elsewhere, on a plugin or one of its skills: update",
    "                 the plugin (ver 1.0.0* shows a newer one is known)",
    "  U              undo the last batch applied with o / O: the same",
    "                 confirmation lists each row switched back (a row",
    "                 gone or already back is listed as left as it is)",
    "  s              sort the list in the right pane by the next column",
    "                 (in the order they appear); numbers start most",
    "                 first, words a to z",
    "  S              the same column the other way (▲ a to z or least",
    "                 first, ▼ z to a or most first, on the column name)",
    "                 cck remembers the choice for each kind of list:",
    "                 the drill-down, Context over time, Largest tool",
    "                 results, Disk usage, Switches. Rows without",
    "                 a number or value come last both ways; Needs",
    "                 attention stays on top; Largest tool results keeps",
    "                 what is still in the context before what was",
    "                 compacted away; the Conversation group's two parts",
    "                 keep their order",
    "  t              go to the selected session's tmux pane; when cck is not",
    "                 in tmux it opens tmux here (prefix d comes back to cck);",
    "                 when it cannot, shows its tmux info and why",
    "  x              in Disk usage: delete the selected row for good, after",
    "                 a confirmation (only y deletes; any other key cancels)",
    "                 ⊘ marks a row cck keeps (it cannot be deleted); its",
    "                 note says why, the panel and e in a full sentence",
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
    "  A              in the left pane: restart every idle session marked !",
    "                 (skills, agents or MCP servers changed, or an older",
    "                 Claude Code), after a list with the reason for each",
    "                 and y; busy ones and ones still being checked are",
    "                 skipped and named",
    "  R              on a session: restart it (see below); elsewhere: restart",
    "                 cck (quit and start again in the same place) to load a",
    "                 new version; the keys line says R when cck's own files",
    "                 changed since it started",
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
    "  o / O on a skill    skillOverrides in <dir>/.claude/settings.local.json",
    "                      (backup in ~/.cache/cck/backup/ first); several",
    "                      marked rows: one write per file, then claude",
    "                      for each plugin",
    "  U                   the last o / O batch switched back, after the",
    "                      same confirmation (the same files written)",
    "  u on a plugin       claude plugin marketplace update, then claude",
    "                      plugin update, after y; sessions use the new",
    "                      version once they restart; on a plugin of your",
    "                      claude.ai account: how to update it there",
    "  R on a session      in tmux: Ctrl-C in its pane, then its command",
    "                      again: a remote-control reconnects its sessions, a",
    "                      claude typed there runs as claude --resume <id>",
    "                      (conversations stay) with skills, MCP and settings",
    "                      read again; asks for y, all idle. Outside tmux: a",
    "                      claude started with cck claude restarts in its own",
    "                      terminal; a remote-control started from a shell",
    "                      moves to a new tmux session (cck-<its name>);",
    "                      otherwise it shows the command to run yourself",
    "  A                   R for every idle session marked !, after one y",
    "  Without this screen the same, after y (--yes: no question, --dry-run:",
    "  only the list): cck restart (A), cck skill on|off NAME and",
    "  cck mcp on|off NAME (o on a skill or MCP server, in the current",
    "  folder or --dir)",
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
    "  readable only by you, newest 20 of each kept. It never writes in",
    "  ~/.claude/bridge-spawn and never changes claude.ai account settings.",
    "",
    "Tools (left pane, below the sessions)",
    "  Switches   what to turn off: one row per thing o can switch (a",
    "          plugin, an MCP server or connector, your own skill), each",
    "          token counted once. The first row chooses the project",
    "          (enter). Columns: at start (what every session saves when",
    "          it is off), when used, times used (30 days of transcripts)",
    "          in the project and in all projects, and a suggestion: off",
    "          everywhere (used in no project) or off in <project> (used",
    "          elsewhere, never here, at least 5 sessions here); none when",
    "          it is used here or there is little evidence (line 2 says",
    "          how many sessions). Suggested rows first, then most at",
    "          start (s, S: another column). The last row, ▸ N more cost",
    "          nothing at start, opens the rest (each says why). u marks",
    "          the suggested rows, space one row; o / O switch the marks",
    "          after the same confirmation as elsewhere (O asks where",
    "          plugins go; o asks too for a plugin suggested off",
    "          everywhere); U undoes the last batch. After y the status",
    "          names the running sessions there that need a restart.",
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
    "  Line 1  Project or Session (Remote-control session; Remote session",
    "          when not in the session list), its name, its folder.",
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
    "    On a group or skill folder: ◉ all on, ○ all off, ◐ some on",
    "    (o turns the ones on off, or all on when all are off)",
    "    (the bottom panel says why). Switches rows have it too;",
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
    "  A remote-control session ('r' before the state of its session in",
    "  SESSIONS; state 'remote' when the session list does not have it):",
    "  its rows plus claude-code-remote (each tool pre-approved",
    "  or not), its appended prompt and claude-artifacts (cannot be",
    "  measured). cck only reads the session's files and runs /context",
    "  3 times with and 3 without its prompt in the background; p",
    "  suggests a deny profile; e lists what to report to Claude Code.",
    "",
    "Marks (cck's plugin tables)",
    "  [G] on in user settings and on here (in ~: on here)",
    "  [P] off in user settings, on only here",
    "  [x] on in user settings, turned off here",
    "  [ ] off",
    "  [=] read-only (r/o), on: account-synced or built-in; cck does not",
    "      toggle it, but enabledPlugins in settings still applies",
    "  [-] read-only, off (src shows the settings layer if one decides)",
    "  [!] named in enabledPlugins but not installed",
    "  ver 1.0.0*   the local marketplace copy has a newer version; for a",
    "               plugin of your claude.ai account, a marketplace Claude",
    "               Code keeps here, else a folder in code_dirs",
    "               (~/.config/cck/config.json or CCK_CODE_DIRS)",
    "",
    "Left pane",
    "  under a project:",
    "  context7 off here   project or local settings turn this plugin off",
    "               (or on: 'on here') in that directory, unlike user",
    "               settings; with more than one, '2 plugins off here'",
    "               (under ~: local settings compared with user settings).",
    "               Not repeated under a git worktree or subfolder with",
    "               the same plugins on and off as its repository",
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
    "               restart would add or drop skills, agents or MCP servers",
    "               (the settings changed since it started), or it runs an",
    "               older Claude Code than the newest downloaded (auto-",
    "               update downloads it; a restart switches to it, no",
    "               claude update needed; bundled skills and account-",
    "               synced plugin loading depend on the version). A",
    "               restarts all of them",
    "  r            before the state (and the !): remote-control started",
    "               the session. Its right pane is the session's own, plus",
    "               what remote-control adds (see Right pane).",
    "  Select a session for three lines in the bottom panel: its name,",
    "               state and folder; then the one point that matters,",
    "               '! restart ...' when a restart of the session would",
    "               add or drop skills (restart adds 2 skills, restart",
    "               drops 1 skill) or switch to a downloaded Claude Code",
    "               (Claude Code 2.1.317 → 2.1.339), else 'no restart",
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
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")

BOX_ASCII = str.maketrans({"─": "-", "│": "|", "┌": "+", "┐": "+",
                           "└": "+", "┘": "+", "├": "+", "┤": "+",
                           "┴": "+", "┬": "+", "·": ".", "…": "~", "▾": "v", "▸": ">",
                           SWITCH_ON: "+", SWITCH_OFF: "-", SWITCH_MIXED: "~", MARKED: "*", KEPT_MARK: "#",
                           "→": ">", "←": "<", "▲": "^", "▼": "v", "≤": "<",
                           "‹": "<", "›": ">", "█": "#", "░": ".",
                           **dict(zip("▏▎▍▌▋▊▉", "#######")),
                           **dict(zip(SPINNER, "|/-\\|/-\\|/"))})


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
    return unk(v) or (str(v)[:7] if _HEX.match(str(v)) else str(v))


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
    return NONE_RECORDED.text if c is NONE_RECORDED else unk(c) or "%dx" % c


def fmt_tokens(t):
    if t is PENDING:
        return "…"
    if not isinstance(t, int):
        return unk(t) or UNKNOWN_SHORT
    return str(t) if t < 1000 else "%.1fk" % (t / 1000.0)


def fmt_src(src):
    return unk(src) or SRC_ABBR.get(src, str(src)[:4])


def fmt_mark(mark):
    return UNKNOWN_SHORT if mark is UNKNOWN else "[%s]" % mark


def fmt_state(state):
    return unk(state) or {"blocked": "blkd", "waiting": "wait"}.get(state, str(state)[:4])


def word_state(state):
    """The session state as a word: busy, idle, working, waiting, blocked."""
    return unk(state, short=False) or clean(str(state))


def fmt_pending(p):
    if p is UNKNOWN or not isinstance(p, dict):
        return "pending unk"
    parts = ["%s%d" % (k, p.get(k, 0)) for k in (DIFF_ADD, DIFF_REMOVE) if p.get(k)]
    return "pending " + " ".join(parts) if parts else "pending none"


def _skills(n):
    return _plural(n, "skill")


def _what(n, agents=0):
    """'30 skills', '29 skills and 1 agent', '1 agent': n changes of which agents are agents."""
    a = min(max(agents or 0, 0), n)
    return " and ".join(([_skills(n - a)] if n - a else []) + ([_plural(a, "agent")] if a else []))


RELISTING_LONG, RELISTING_SHORT = resolve.RELISTING_LONG, resolve.RELISTING_SHORT


def pending_words(p, agents=None):
    """A session's pending diff in plain words; '1 skill: source not found' last."""
    if p is UNKNOWN or not isinstance(p, dict):
        return ["pending unknown"]
    ag = agents if isinstance(agents, dict) else {}
    out = ["restart %s %s" % (verb, _what(p[k], ag.get(k)))
           for k, verb in ((DIFF_ADD, "adds"), (DIFF_REMOVE, "drops")) if p.get(k)]
    if p.get(DIFF_UNEXPLAINED):
        out.append(unknown_source_words(p[DIFF_UNEXPLAINED]))
    return out


def unknown_source_words(n, long=False):
    """'1 skill: source not found' (long: '1 skill whose source was not found')."""
    return ("%s whose source was not found" if long else "%s: source not found") % _skills(n)


def restart_words(add, drop, short=False, agents=None):
    """'restart adds 2 skills and drops 1' ('restart adds 2 and drops 1' when short)."""
    if short:
        parts = (["adds %d" % add] if add else []) + (["drops %d" % drop] if drop else [])
        return "restart " + " and ".join(parts) if parts else ""
    ag = agents if isinstance(agents, dict) else {}
    a_add, a_drop = ag.get(DIFF_ADD) or 0, ag.get(DIFF_REMOVE) or 0
    if add and drop:
        if a_add or a_drop:
            return "restart adds %s, drops %s" % (_what(add, a_add), _what(drop, a_drop))
        return "restart adds %s and drops %d" % (_skills(add), drop)
    if add or drop:
        return "restart %s %s" % ("adds" if add else "drops",
                                  _what(add or drop, a_add if add else a_drop))
    return ""


def badge_lines(badge):
    """Left pane info items under a project for project_badge_plugins."""
    if isinstance(badge, str):
        if not badge:
            return []
        text = "settings unreadable" if badge == "settings unk" else word_badge(badge)
        return [{"kind": "info", "sel": False, "badge": True, "text": "    " + text,
                 "phrase": text}]
    out = []
    for names, what in zip(badge, ("on", "off")):
        if names:
            plugins = _plural(len(names), "plugin")
            texts = [t % (x, what) for x in ([names[0]] if len(names) == 1 else []) + [plugins]
                     for t in ("%s turned %s here", "%s %s here")]
            out.append({"kind": "info", "sel": False, "badge": True,
                        "text": "    %d %s here" % (len(names), what),
                        "wide": ["    " + t for t in texts],
                        "phrase": "%s turned %s here (%s)" % (plugins, what, ", ".join(names))})
    return out


def own_badge(path, badges):
    """path's badge, or "" when it only repeats that of the repository it is a worktree
    or subfolder of, listed too: Claude Code reads the repository's local settings there."""
    badge = badges.get(path) or ""
    if not badge:
        return ""
    root, real = sources.git_root(path), os.path.realpath(path)
    same = root not in (None, real) and any(
        b == badge and os.path.realpath(p) == root for p, b in badges.items())
    return "" if same else badge


RELOAD_WHY = ("/reload-plugins applied the plugin change, but it does not add or "
              "remove skills in a running session: restart the session for the new "
              "skill list.")
RELOAD_NOTE_TEXT = "%s: " + RELOAD_WHY


def reload_note(s):
    """'reloaded 18:35, skills need restart' when /reload-plugins left a skill diff, else ""."""
    at = getattr(s, "reloaded_at", None)
    p = getattr(s, "pending", None)
    if not isinstance(at, str) or not isinstance(p, dict) \
            or not (p.get(DIFF_ADD) or p.get(DIFF_REMOVE)):
        return ""
    t = sources.iso_time(at)
    if t is None:
        return ""
    return "reloaded %s, skills need restart" % t.astimezone().strftime("%H:%M")


def fmt_not_compared(n, short=False):
    """'10 not compared' ('10 n/c' when short)."""
    return "%d %s" % (n, "n/c" if short else "not compared")


def short_path(path, home, width=None):
    """~ for home; abbreviate middle components to one letter if too long."""
    if not path:
        return UNKNOWN_SHORT
    p = sources.tilde(path, home) if home else path
    if width is None or dwidth(p) <= width:
        return p
    parts = p.split("/")
    for i in range(len(parts) - 1):
        if parts[i] not in ("", "~"):
            parts[i] = parts[i][0]
            if dwidth("/".join(parts)) <= width:
                break
    return fit("/".join(parts), width).rstrip()


def layer_word(layer):
    """A settings layer as text ("user settings"), else its unknown/NA word."""
    return resolve.LAYER_TEXT.get(layer, unk(layer, False) or str(layer))


def _pick(width, full, short):
    """The full text if it fits in width columns, else the compact one."""
    return full if dwidth(full) <= width else short


def _value_text(value):
    """A settings value as shown in explain: JSON spelling, not Python's."""
    if value is None:
        return "not set"
    if isinstance(value, bool):
        return "true" if value else "false"
    return unk(value, short=False) or str(value)


DECIDES = "> "        # starts the deciding row, so wrapping cannot split it off
DECIDES_NOTE = "(> marks the layer that decides)"


def layer_lines(layers, path_text, inline=False):
    """Explain rows grouped under a heading per setting; "> " marks the deciding row."""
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


def _overlay_line(ln, width):
    """An overlay line wrapped to width; a command (restarts.Command) whole, or when it
    does not fit, the note that says where to get it."""
    if isinstance(ln, restarts.Command):
        return [ln] if dwidth(ln) <= width else wrap(restarts.TOO_WIDE % ln.where,
                                                                width)
    return wrap(ln, width)


def set_apart(lines, width):
    """Lines wrapped to width, each with "! " before it."""
    return ["! " + x for ln in lines for x in wrap(ln, width - 2)]


def wrap(text, width):
    """Wrap each line, keeping its leading indent; paths are not split at hyphens."""
    out = []
    width = max(1, width)
    for para in clean_lines(text):
        indent = para[:len(para) - len(para.lstrip(" "))]
        if not indent and para.startswith(DECIDES):
            indent = " " * len(DECIDES)   # continuation of a deciding explain row
        if dwidth(indent) > width // 2:
            indent = ""
        out.extend(_wrap_cols(para, width, indent))
    return [fit(x, width).rstrip() for x in out]


def _wrap_cols(para, width, indent):
    """textwrap.wrap by display columns (a CJK character takes two), never at hyphens."""
    lines = textwrap.wrap(para, width, subsequent_indent=indent, break_on_hyphens=False)
    if all(dwidth(x) <= width for x in lines):
        return lines or [""]
    lead = para[:len(para) - len(para.lstrip(" "))]
    out, cur = [], lead
    for word in para.split():
        trial = cur + (" " if cur.strip() else "") + word
        if dwidth(trial) <= width or not cur.strip():
            cur = trial
        else:
            out.append(cur)
            cur = indent + word
    return out + [cur]


def clean_lines(text):
    return [clean(x) for x in str(text).split("\n")]


MIN_NAME = 10
_PLUGIN_COLS = [("st", 3), ("ver", 7), ("latest", 7), ("uses", 5), ("tok", 4), ("src", 4)]
MARK_WORD = {"G": "on", "P": "on here", "x": "off here", " ": "off", "=": "on",
             "-": "off", "!": "missing"}
SRC_WORD = {"user": "user", "proj": "project", "locl": "local", "acct": "account",
            "bltn": "built-in", "skls": "~/skills", "pskl": "./skills", "ucmd": "~/cmds",
            "pcmd": "./cmds", "bndl": "bundled", "uagt": "~/agents", "pagt": "./agents",
            "unk": "unknown"}


def disk_lead(width):
    """Columns before the first disk table column."""
    return 2 if width >= 50 else 1


plugin_switch = resolve.plugin_switch
node_switch = resolve.node_switch
switch_id = resolve.switch_id


def switchable_count(n):
    """How many switches o on a node that has no on/off itself (a group, a skill folder) turns."""
    return len(switchable_below(n))


def switchable_below(n):
    """The rows below n that o can switch, one per switch_id; cached on the node."""
    if n is None or not n.children or node_switch(n) is not None:
        return []
    below = n.__dict__.get("_switchable_below")
    if below is None:
        out = {}
        for c in _walk_nodes(n.children):
            sid = switch_id(c)
            if sid is not None and (sid not in out or out[sid].tokens is None
                                    and c.tokens is not None):
                out[sid] = c
        below = n._switchable_below = list(out.values())
    return below


def group_switch(n):
    """The state of a row o switches as a whole (group_targets)."""
    ons = {bool(node_switch(c)) for c in switchable_below(n)}
    return None if not ons else MIXED if len(ons) == 2 else ons.pop()


def group_targets(n):
    """[(node, on)] that o on group / skill folder n switches."""
    below = switchable_below(n)
    return [(c, False) for c in below if node_switch(c)] or [(c, True) for c in below]


BATCH_KIND = {"skill": "skill", "mcp": "MCP", "plugin": "plug"}
BATCH_ORDER = ("skill", "mcp", "plugin")   # the order a batch writes in


def shared_write_notes(d, kinds, home=None):
    """Notes for a write in d that lands in its repository's shared files (a worktree
    or subfolder): Claude Code reads those there, so every worktree gets the change."""
    here = os.path.realpath(os.path.abspath(d))
    root = sources.git_root(d)
    if root is None or root == here:
        return []
    out, root = [], short_path(root, home)
    if "skill" in kinds and profiles.settings_path(d) == sources.root_local_settings(d):
        out.append("! Also changes every worktree of %s (its settings.local.json)." % root)
    if "mcp" in kinds:
        out.append("! MCP: also changes every worktree of %s." % root)
    return out


def batch_sort_key(it):
    """Apply order (skill, MCP, plugin), then most tokens first."""
    return (BATCH_ORDER.index(it["kind"]), it["tokens"] is None, -(it["tokens"] or 0))


def batch_tokens(it):
    """'-6.1k' saved (turned off), '+200' added (turned on), '·' without a number."""
    if it["tokens"] is None:
        return "·"
    return "%s%s%s" % ("~" if it["estimate"] else "", "+" if it["on"] else "-",
                       resolve.fmt_k(it["tokens"]))


def batch_lines(items, cannot, here, width):
    """The item lines of the batch confirm overlay, width columns."""
    names = max([4] + [dwidth(clean(it["name"])) for it in items])
    wheres = max([0] + [dwidth(it["where"]) for it in items])
    one = 2 + 6 + names + 1 + wheres + 1 + INV_TOK <= width
    nw = names if one else max(4, width - 2 - 6 - 1 - INV_TOK)
    out, totals = [], []
    for on, sign, what in ((False, "-", "at session start"), (True, "+", "when turned on")):
        part = [it for it in items if it["on"] is on]
        if not part:
            continue
        out += ([""] if out else []) + ["Turn %s %d in %s:" % ("on" if on else "off",
                                                                len(part), here)]
        for it in part:
            head = "  %s %s" % (fit(BATCH_KIND[it["kind"]], 5), fit(clean(it["name"]), nw))
            tok = fit(batch_tokens(it), INV_TOK, "right")
            if one:
                out.append("%s %s %s" % (head, fit(it["where"], wheres), tok))
            else:
                out += ["%s %s" % (head, tok), " " * 8 + it["where"]]
            if it.get("note"):
                out.append(" " * 8 + "(%s)" % it["note"])
        nums = [it["tokens"] for it in part if it["tokens"] is not None]
        if not nums:
            totals.append("Tokens %s: no item has a number" % what)
            continue
        totals.append("~ %s%s tokens %s" % (sign, resolve.fmt_k(sum(nums)), what))
        if len(nums) < len(part):
            totals[-1] += " (items without a number not counted: %d)" % (len(part) - len(nums))
    if totals:
        out += [""] + totals
    if cannot:
        out += ["", "Cannot change %d (left as they are):" % len(cannot)]
        for kind, name, why in cannot:
            out += wrap("  %s %s: %s" % (fit(BATCH_KIND[kind], 5), clean(name), why), width)
    return out


def toggle_choice_lines(choices):
    """O's "where?" lines: each choice (toggle_choices), then the file it writes and its note."""
    return [x for c in choices for x in (
        "%s  %s" % (c["key"], c["label"]),
        "   writes %s%s" % (c["path"], "  (%s)" % c["note"] if c["note"] else ""))]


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
    """The switch column: on, off, mixed, or blank (cannot switch)."""
    return SWITCH_ON if on is True else SWITCH_OFF if on is False else \
        SWITCH_MIXED if on == MIXED else " "


def word_mark(mark):
    return "unknown" if mark is UNKNOWN else MARK_WORD.get(mark, str(mark))


def word_src(src):
    return SRC_WORD.get(fmt_src(src), fmt_src(src))


def word_badge(badge):
    """'+1P -1x' -> '+1 on, -1 off here' (left pane, description)."""
    parts = ["%s %s" % (n, "on" if m == "P" else "off")
             for n, m in re.findall(r"([+-]\d+)([Px])", badge or "")]
    return ", ".join(parts) + " here" if parts else badge


PANEL_SEP = "  ·  "


def _badge_texts(badge):
    """How project or local settings differ from user settings, most detailed first."""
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


MARK_TAILS = ("; o switches them, esc unmarks", "; o switches them", "")


def marks_text(names, width):
    """'2 marked: context7, local-db; o switches them, esc unmarks', cut to width:
    the names past the room become '+N more', then the keys go."""
    total = len(names)

    def text(k, tail):
        shown = list(names[:k]) + (["+%d more" % (total - k)] if k < total else [])
        return "%d marked: %s%s" % (total, ", ".join(shown), tail)
    for tail in MARK_TAILS:
        for k in range(total, (min(total, 2) if tail else 1) - 1, -1):
            if dwidth(text(k, tail)) <= width:
                return text(k, tail)
    return fit(text(min(total, 1), ""), width)


def panel_lines(head, key, facts, width, warn=False, stop=False):
    """The bottom panel [(text, role)]: a fact that does not fit is left out (stop: and the rest)."""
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
        if pick is None and stop:
            break
        line = pick or line
    if line:
        out.append((line, "dim"))
    return out


def project_panel(label, kind, sessions, badge, missing, updates, width):
    """The bottom panel for a project in the left pane: [(text, role)], at most three lines."""
    home = kind == "home"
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
        key, facts = todo[0], todo[1:] + ([diff] if diff else [])
    else:
        key = diff or ["its folder no longer exists" if kind == "folder gone" else
                       "user settings: a plugin on or off here is on or off everywhere"
                       if home else "plugins here follow user settings"]
        facts = []
    if updates:
        facts.append([_plural(updates, "plugin update"), _plural(updates, "update")])
    head = [label, kind] + ([_plural(len(sessions), "session")] if sessions else [])
    return panel_lines(head, key, facts, width, warn=bool(todo), stop=True)


def detail_rows(height):
    """Lines of the detail panel: three on a screen of 20 rows or more, four from 30."""
    return 4 if height >= 30 else 3 if height >= 20 else 1


def keys_line(pairs, width, spots=None):
    """'key what key what' for (key, what) pairs, shortened to fit width."""
    pairs = list(pairs)
    while True:
        for sep in ("  ", " "):
            text = sep.join("%s %s" % p for p in pairs)
            if dwidth(text) <= width:
                if spots is not None:   # (start, end, key a click sends, key width)
                    x = 0
                    for k, what in pairs:
                        w = dwidth("%s %s" % (k, what))
                        spots.append((x, x + w, KEY_CLICK.get(k, k), dwidth(k)))
                        x += w + len(sep)
                return text
        if len(pairs) <= 2:
            return fit(text, width).rstrip()
        drop = next((i for i, p in enumerate(pairs[:-2]) if p[0] in DROP_FIRST),
                    len(pairs) - 3)
        pairs.pop(drop)


# A click on a keys-line key sends the key itself, except these.
KEY_CLICK = {"enter/→": "enter", "←": "left", "s/S": "s", "space": "v", "j/k": None}


DROP_FIRST = ("tab", "j/k", "r", "z", "/", "s/S")


def plugin_cols(width):
    """[(column, width)] for the plugin table (the CLI), plugin name taking the rest."""
    cols = list(_PLUGIN_COLS)
    for drop in ("latest", "tok"):
        if width - 1 - sum(w + 1 for _, w in cols) >= MIN_NAME:
            break
        cols = [c for c in cols if c[0] != drop]
    name = max(6, width - 1 - sum(w + 1 for _, w in cols))
    return cols[:1] + [("plugin", name)] + cols[1:]


def _plugin_line(width, values):
    """A plugin table line: one space, then the columns."""
    return fit(" " + " ".join(
        fit(values[c], w, "right" if c in ("uses", "tok") else "left")
        for c, w in plugin_cols(width)), width)


def plugin_header(width):
    """The plugin table header."""
    return _plugin_line(width, {c: c for c, _ in plugin_cols(width)})


def plugin_row_text(state, width):
    p = state.plugin
    ver = dict(plugin_cols(width))["ver"]
    tok = fmt_tokens(state.tokens)
    bound = getattr(state, "tokens_max", None)
    if state.tokens is UNKNOWN and isinstance(bound, int):
        tok = "≤" + resolve.fmt_k(bound)   # /context: at most this at the start
    return _plugin_line(width, {
        "st": fmt_mark(state.mark), "plugin": p.name,
        "ver": fmt_installed(p, ver), "latest": fmt_version(p.latest),
        "uses": fmt_count(state.usage), "tok": tok, "src": fmt_src(state.src)})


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


RUNS_UNKNOWN = ("Runs: unknown. Claude Code records a run in the session's transcript "
                "only when the hook prints something, so no record does not mean it "
                "never ran.")
FAILED_UNKNOWN = ("Failures: unknown (cck has not seen how Claude Code records a "
                  "failed hook).")


def _hook_unk(v):
    return unk(v) or v


def hook_label(h):
    """'Stop' or 'PostToolUse Bash' (the matcher when it is not '*')."""
    ev = _hook_unk(h.event)
    m = resolve.matcher_text(h)
    return ev if m == "*" else "%s %s" % (ev, _hook_unk(m))


DISK_KIND = {"version": "version", "plugin-cache": "plugin cache", "project": "project",
             "other": "other"}
DISK_KIND_SHORT = {"version": "ver", "plugin-cache": "cache", "project": "proj",
                   "other": "other"}


def disk_cols(width):
    """[(column, width)] of the disk table: size, kind, item, note."""
    kind, note = (12, 24) if width >= 70 else (5, 12)
    item = max(6, width - disk_lead(width) - 7 - kind - note - 3)
    return [("size", 7), ("kind", kind), ("item", item), ("note", note)]


def _disk_line(width, values, kept=False):
    lead = (KEPT_MARK if kept else " ") + " " * (disk_lead(width) - 1)
    return fit(lead + " ".join(
        fit(values[c], w, "right" if c == "size" else "left")
        for c, w in disk_cols(width)), width)


def disk_header(width, sort="size", desc=None):
    """The disk table header, ▼ / ▲ on the sort column (desc None: only size descends)."""
    cols = dict(disk_cols(width))
    head = {c: c for c in cols}
    head[sort] = _head_word(sort, cols[sort], sort,
                            (sort, sort == "size" if desc is None else desc))
    return _disk_line(width, head)


def header_spans(cols, x):
    """[(start, end, column)] of table columns [(column, width)] starting at x (mouse clicks)."""
    out = []
    for c, cw in cols:
        out.append((x, x + cw + 1, c))
        x += cw + 1
    return out


def disk_label_text(item, width, home=None):
    """The item column: a project's folder with its middle components cut to one letter."""
    if item.kind == "project" and item.label[:1] in ("/", "~"):
        return short_path(item.path, home or sources.home(), width)
    return item.label


def tui_size(size):
    """disk.fmt_size in words: never a bare "unk" on screen."""
    return "not readable" if size is UNKNOWN else disk.fmt_size(size)


def disk_row_text(item, size, width):
    cols = dict(disk_cols(width))
    kinds = DISK_KIND if cols["kind"] >= 12 else DISK_KIND_SHORT
    if item.why_not:
        for short in disk.why_forms(item.why_not):
            note = disk.note_text(dataclasses.replace(item, why_not=short))
            if dwidth(note) <= cols["note"]:
                break
    else:
        note = disk.note_text(item) or ("can delete" if item.deletable else "")
    if size is UNKNOWN:   # "?" in the size column, the words in the note
        note = "not readable" + ("; " + note if note else "")
    return _disk_line(width, {"size": "?" if size is UNKNOWN else disk.fmt_size(size),
                              "kind": kinds.get(item.kind, item.kind),
                              "item": disk_label_text(item, cols["item"]), "note": note},
                      kept=bool(item.why_not))


DISK_TEXT = ("Disk usage: Claude Code versions, plugin cache versions, each "
             "project's transcripts and file history, and the rest of ~/.claude. "
             "Largest first (s, S: another column). Sizes are computed in the background (…); "
             "? (not readable): a folder could not be read. x deletes a row that is not "
             "kept, after you confirm with y.")


def disk_lines(item, size):
    """The explain overlay of a disk row."""
    lines = list(item.detail) + ["", "Size: %s%s." % (tui_size(size), (
        " (%d bytes)" % size) if isinstance(size, int) and size >= 1024 else "")]
    if size is UNKNOWN:
        lines.append("Not readable: a folder under it could not be read, or sizing took "
                     "longer than %d seconds." % sources.DIR_SIZE_LIMIT)
    lines.append("Kept: %s. %s" % (item.why_not, disk.why_explained(item.why_not))
                 if item.why_not else
                 "Nothing uses it now (checked when the list was made); x deletes it.")
    return lines + ["", CLOSE_TEXT]


def hook_lines(r, home, where):
    """The e page lines of a hook: the full command as written, where it comes from, its runs."""
    h, fired, avg, _ = r
    if h.event is UNKNOWN:
        return ["Hooks: unknown. %s could not be read." % (
            short_path(h.path, home) if h.path else h.origin), ""]
    lines = (["Command, as written:", "  " + h.command] if h.type == "command"
             else ["A %s hook (no command)." % h.type])
    lines += ["", "Event: %s. Matcher: %s." % (h.event, h.matcher)]
    if h.cond:
        lines.append("Runs only if: %s." % h.cond)
    layer = layer_word(h.src)
    lines.append("From: " + ("plugin %s (on here; %s decides)" % (h.origin, layer)
                             if h.path and os.path.basename(h.path) == "hooks.json"
                             else "%s (%s)" % (layer, h.origin)))
    if h.path:
        lines.append("File: " + short_path(h.path, home))
    if fired is NA:
        runs = ("Runs: counted on the row above with the same event and command "
                "(cck cannot tell them apart).")
    elif not isinstance(fired, int):
        runs = RUNS_UNKNOWN
    else:
        runs = "Ran %s in %s%s (runs that printed something)." % (
            _plural(fired, "time"), where, ", %d ms on average" % avg
            if isinstance(avg, int) else "")
    lines += ["", runs, FAILED_UNKNOWN, ""]
    if "${CLAUDE_PLUGIN_ROOT}" in str(h.command):
        lines.append("${CLAUDE_PLUGIN_ROOT} is the plugin's install directory "
                     "(shown as written).")
    return lines + ["Hook output is never shown.", ""]


MCP_RUNNING_TEXT = ("Sessions running in this folder keep the old setting: restart them "
                    "after o. Until then a running session might write its old setting "
                    "back to ~/.claude.json and undo the change (not tested).")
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


def ctx_when(ctx):
    """'measured 2026-12-08 18:01 (cached)' in local time."""
    try:
        when = datetime.datetime.strptime(ctx.measured_at, sources._ISO).replace(
            tzinfo=datetime.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        when = UNKNOWN_SHORT
    return "measured %s%s" % (when, " (cached)" if ctx.cached else "")


def ctx_overview_lines(ctx, trust=None, home=None):
    """e on the Context at start group (and the end of the other e pages of its rows)."""
    if ctx is NOT_TRUSTED:
        files = [short_path(f, home) if home else f for f in (trust or {}).get("settings", [])]
        return ["Context at start: not measured: folder not trusted.", "",
                "This folder has project settings%s, and Claude Code has not trusted it or "
                "a folder above it (the trust question when you first start claude there). "
                "\"claude -p\" does not ask that question, so running /context here could "
                "start the MCP servers these files name. Hooks stay off either way." % (
                    " (%s)" % ", ".join(files) if files else ""), "",
                "To measure: start claude in this folder once and accept the trust question "
                "(cck then measures by itself), or press m, read the warning and press y to "
                "measure anyway (CLI: cck context-start --allow-untrusted).", ""] + CTX_ABOUT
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
        lines += ["", "%s of /context could not be read and are left out." % _plural(
            ctx.skipped, "row")]
    return lines + [""] + CTX_ABOUT


def _short_forms(text):
    """text (whitespace collapsed), then shorter leading clauses of it, longest first."""
    text = " ".join(str(text).split())
    out = [text[:i].rstrip(".,;: ") for i in (text.find(sep) for sep in (
        ". ", " — ", " - ", "; ", ": ", " (", ", ")) if i > 0]
    return [text] + sorted(dict.fromkeys(t for t in out if t and t != text),
                           key=lambda t: -dwidth(t))


def mcp_auth_text(auth):
    if auth.startswith("needs auth"):
        return ("Auth: Claude Code's own cache flagged it as needing a login (%s); "
                "whether it still does is unknown." % auth[len("needs auth ("):-1])
    if auth == UNKNOWN_SHORT:
        return "Auth: unknown (~/.claude/mcp-needs-auth-cache.json could not be read)."
    return "Auth: not flagged as needing a login."


def mcp_account_steps(name):
    """How to turn a claude.ai connector off in every folder."""
    short = name.removeprefix("claude.ai ")
    return wrap("To turn it off in every folder, change your claude.ai account (cck "
                "does not do this):", 70) + [
        "  1. Open %s in a browser." % mcpswitch.CONNECTORS_URL,
        "  2. Find %s and click \"Disconnect\"." % short,
    ] + wrap("This also removes it from claude.ai and the Claude apps. (cck has not "
             "opened this page; its wording may differ.)", 70)


def mcp_lines(r, off=None):
    """The e page lines of a server row (nothing when it could not be read). Never its
    instructions."""
    name, origin, auth, last = r
    if name is UNKNOWN:
        return []
    lines = ["From: %s." % origin]
    if origin.endswith("not approved"):
        lines.append("Its .mcp.json entry is in neither enabledMcpjsonServers nor "
                     "disabledMcpjsonServers: Claude Code asks before using it.")
    lines += {resolve.MCP_CONNECTOR: [
        "A claude.ai connector of the account; only a transcript or Claude Code's /context "
        "names it on this machine."], resolve.MCP_SESSION_ONLY: [
        "Known only from the session (built into Claude Code, or a server no file here "
        "names)."]}.get(origin, [])
    if off in (True, False):
        lines += ["", "Turned off for this folder only (disabledMcpServers in ~/.claude.json, "
                  "the list /mcp \"Disable in this project\" uses); o turns it back on." if off
                  else "o turns it off for this folder only (disabledMcpServers in "
                  "~/.claude.json), after showing what changes.", MCP_RUNNING_TEXT]
    if origin == resolve.MCP_CONNECTOR:
        lines += [""] + mcp_account_steps(name)
    lines += ["", mcp_auth_text(auth), "", "Last session: %s. %s" % (
        "unknown" if last == UNKNOWN_SHORT else last, MCP_STATE_TEXT.get(
        last, "")), "", "Its instructions are never shown; cck never reads "
        ".credentials.json.", ""]
    return lines


def plugin_facts(st):
    """The plugin table's numbers in a sentence (detail panel)."""
    p = st.plugin
    parts = []
    ver, latest = fmt_version(p.version), fmt_version(p.latest)
    if p.synced:   # the summary says whether there is a newer one, and how to get it
        if ver not in (UNKNOWN_SHORT, NA.text):
            parts.append("Version %s." % ver)
    elif p.installed is not False and ver not in (UNKNOWN_SHORT, NA.text):
        if p.latest_status == LATEST_OUTDATED:
            parts.append("Version %s; %s is available (update with /plugin)." % (ver, latest))
        elif latest not in (UNKNOWN_SHORT, NA.text):
            parts.append("Version %s, the newest." % ver if latest == ver
                         else "Version %s (marketplace: %s)." % (ver, latest))
        else:
            parts.append("Version %s." % ver)
    c = getattr(st.usage, "count", UNKNOWN)
    if isinstance(c, int):
        parts.append("Used %s." % _plural(c, "time"))
    t = st.tokens
    if isinstance(t, int) and t > 0:
        parts.append("Adds about %s tokens to every session." % fmt_tokens(t))
    elif t is NA or t == 0:
        parts.append("Adds no tokens to sessions.")
    return " ".join(parts)


def skill_status_text(s, summary=""):
    """Sentences about a skill's status for e, less those summary already holds."""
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


def mcp_words(mcp):
    """'MCP ok', 'MCP: 1 pending, 1 failed', 'MCP unknown'."""
    if mcp is UNKNOWN or (mcp.pending is UNKNOWN and mcp.failed is UNKNOWN):
        return "MCP unknown"
    if mcp.pending == [] and mcp.failed == []:
        return "MCP ok"
    return "MCP: " + ", ".join("%s unknown" % w if v is UNKNOWN else "%d %s" % (len(v), w)
                               for v, w in ((mcp.pending, "pending"), (mcp.failed, "failed"))
                               if v is UNKNOWN or v)


_DEFERRED_KIND = re.compile(r"^not loaded; (account-synced|built-in) plugin skills")


def not_compared_text(detail, version=None):
    """Short clause for the session description bar about names the diff could not judge, or ""."""
    items = (detail.not_compared or []) if detail is not None else []
    if not items:
        return ""
    n = dict.fromkeys(("account-synced", "built-in", "bundled", "loaded"), 0)
    for x in items:
        m = _DEFERRED_KIND.match(x.reason or "")
        n[m.group(1) if m else "bundled" if resolve.BUNDLED_OFF_UNKNOWN in (x.reason or "")
          else "loaded"] += 1
    ver = version if isinstance(version, str) else "unknown"
    parts = ["%s not loaded (session kind or version %s may not load them)" % (
        _plural(n[k], k + " plugin skill"), ver) for k in ("account-synced", "built-in") if n[k]]
    parts += [_plural(n[k], k + " skill") + " not compared (%s)" % why for k, why in (
        ("bundled", "disableBundledSkills unknown"), ("loaded", "no checkable source")) if n[k]]
    return "; ".join(parts) + "; select a row for details."


def mcp_text(detail):
    mcp = detail.mcp if detail is not None else UNKNOWN
    if mcp is UNKNOWN:
        return "MCP status unknown (no deferred_tools_delta in transcript)."
    if mcp.pending is UNKNOWN and mcp.failed is UNKNOWN:
        return "MCP status unknown (no deferred_tools_delta record names MCP servers)."
    if mcp.pending == [] and mcp.failed == []:
        return "MCP: none pending or failed."
    return "MCP pending: %s; failed: %s." % tuple(
        "unknown" if v is UNKNOWN else (", ".join(v) or "none") for v in (mcp.pending,
                                                                         mcp.failed))


def left_items(projects, sessions, home, badges=None, loading=False, tools=None,
               remotes=None):
    """Left pane items: dicts with kind header / project / session / tool / info."""
    def row(kind, text):
        return {"kind": kind, "sel": False, "text": text}
    items = [row("header", " PROJECTS")]
    for p in projects:
        items.append({"kind": "project", "sel": True, "project": p})
        items.extend(badge_lines(own_badge(p.path, badges or {})))
    items += [row("blank", ""), row("header", " SESSIONS")]
    if sessions is None or sessions is UNKNOWN or not (sessions or remotes):
        items.append(row("info", "  loading…" if sessions is None else "  unknown"
                         if sessions is UNKNOWN else "  none"))
    else:
        resolve.label_sessions(sessions, home)
        items += [{"kind": "session", "sel": True, "session": s,
                   "attention": not loading and session_attention(s)} for s in sessions]
    listed = [it for it in items if it["kind"] == "session"]
    for r, name in remotes or []:
        it = next((x for x in listed if remote_matches(r, x["session"])), None)
        if it is not None:
            it["remote"] = r
        else:
            items.append({"kind": "remote", "sel": True, "remote": r, "name": name})
    if tools:
        items += [row("blank", ""), row("header", " TOOLS")] + [
            {"kind": "tool", "sel": True, "tool": tool, "label": label} for tool, label in tools]
    return items


def remote_matches(r, s):
    """Is remote-control session r (remote.find_sessions) the listed session s."""
    pid = getattr(s, "pid", None)
    if sources._is_int(pid) and pid == r.get("pid"):
        return True
    return bool(r.get("session_id")) and r.get("session_id") == getattr(s, "session_id", None)


def session_attention(s):
    """True when a session needs something done."""
    p = s.pending
    return bool(isinstance(p, dict) and (p.get(DIFF_ADD) or p.get(DIFF_REMOVE))
                or resolve.version_behind(s.version) or getattr(s, "mcp_restart", None)
                or getattr(s, "plugin_restart", None))


def _with_stale_diffs(sessions, details):
    """The session list for the left pane, an unknown diff replaced by the shown one."""
    if not isinstance(sessions, list) or not isinstance(details, list):
        return sessions
    old = {d.session.session_id: d.session for d in details}
    out = []
    for s in sessions:
        o = old.get(s.session_id)
        if s.pending is UNKNOWN and o is not None and o is not s:
            s = dataclasses.replace(s, pending=o.pending, pending_agents=o.pending_agents,
                                    reloaded_at=o.reloaded_at, relisting=o.relisting,
                                    mcp_restart=o.mcp_restart,
                                    plugin_restart=o.plugin_restart,
                                    plugin_restart_ids=o.plugin_restart_ids)
        out.append(s)
    return out


def session_facts(s, home, loading=False):
    """What the left pane's one line leaves out, most important first, for the bottom panel."""
    words = [] if loading else pending_words(s.pending, s.pending_agents)
    out = ["restart diff checking…"] if loading else [RELISTING_SHORT] \
        if s.relisting and words == ["pending unknown"] else ["restart diff unknown"] \
        if words == ["pending unknown"] else [w for w in words if w.startswith("restart ")]
    if not loading:
        out += ["plugin " + x for x in getattr(s, "plugin_restart", None) or []]
    cur = resolve.version_behind(s.version)
    if cur:
        out.append("Claude Code " + resolve.version_update(s.version))
    out += [x for x in [reload_note(s)] if x]
    out += [w for w in words if w.endswith("source not found")]
    return out + ["folder " + short_path(s.cwd, home)]


def _combos(parts, sep=PANEL_SEP):
    """Alternatives of a line made of parts (each a list of its forms, longest first)."""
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


def session_panel(s, detail, home, width, loading=False, remote_sess=None):
    """The bottom panel of a session in the left pane: [(text, role)]."""
    head = [resolve.session_display(s), word_state(s.state)]
    room = width - dwidth(PANEL_SEP.join(head)) - dwidth(PANEL_SEP)
    if room >= 8:
        head.append(short_path(s.cwd, home, room))
    ver = "Claude Code " + clean(s.version) if isinstance(s.version, str) and s.version \
        else ""
    if ver and dwidth(PANEL_SEP.join(head + [ver])) <= width:
        head.append(ver)
    p = s.pending if not loading else UNKNOWN
    add, drop, q = [p.get(k) or 0 for k in (DIFF_ADD, DIFF_REMOVE, DIFF_UNEXPLAINED)] \
        if isinstance(p, dict) else [0, 0, 0]
    cur = resolve.version_behind(s.version)
    todo = []
    if add or drop:
        long = restart_words(add, drop, agents=s.pending_agents)
        todo.append([long.replace("restart ", "restart to apply the settings: ", 1),
                     long, restart_words(add, drop, short=True)])
    mcp = list(getattr(s, "mcp_restart", None) or []) if not loading else []
    if mcp:
        n = _plural(len(mcp), "MCP server")
        todo.append(([] if todo else ["restart drops %s turned off here (%s)" % (
            n, ", ".join(mcp))]) + ["restart drops %s turned off here" % n,
                                     "drops %s" % n])
    plug = list(getattr(s, "plugin_restart", None) or []) if not loading else []
    if plug:
        todo.append(([] if todo else ["restart loads the installed plugin: " +
                                      ", ".join(plug)])
                    + ["plugin " + ", ".join(plug) if len(plug) == 1 else
                       "plugins " + ", ".join(plug), _plural(len(plug), "plugin") + " old"])
    if cur:
        up = resolve.version_update(s.version)
        todo.append(([] if todo else ["Claude Code %s: downloaded, restart to switch" % up])
                    + ["Claude Code " + up, "Claude " + up])
    key = _combos(todo) or (
        ["checking what a restart would change", "checking"] if loading else
        [RELISTING_LONG, RELISTING_SHORT] if not isinstance(p, dict) and s.relisting else
        ["restart effect unknown: the skill diff could not be made", "restart effect unknown"]
        if not isinstance(p, dict) else
        ["no restart needed: it would not add or drop skills", "no restart needed"])
    note = reload_note(s)
    facts = [[note]] if note and not loading else []
    if q:
        facts.append([unknown_source_words(q)])
    n = len(detail.not_compared or []) if detail is not None and not loading else 0
    if n:
        facts.append([fmt_not_compared(n)])
    mcp = mcp_words(detail.mcp if detail is not None else UNKNOWN)
    if mcp not in ("MCP ok", "MCP unknown"):
        facts.append([mcp])
    if remote_sess:
        by = remote.bridge_words(remote_sess)
        facts.append([by, remote.bridge_words(remote_sess, short=True)] if by
                     else ["started by remote-control", "remote-control"])
    if isinstance(s.tmux, str) and s.tmux:
        facts.append(["tmux " + clean(s.tmux)])
    if isinstance(s.kind, str) and s.kind:
        facts.append([clean(s.kind)])
    return panel_lines(head, key, facts, width, warn=bool(todo))


def disk_panel(item, size, width, home=None):
    """A row of Disk usage: what and how big."""
    head = [disk_label_text(item, max(8, width // 2), home),
            DISK_KIND.get(item.kind, item.kind), tui_size(size)]
    key = ["kept: %s. %s" % (item.why_not, disk.why_explained(item.why_not)),
           "kept: %s" % item.why_not, "kept"] if item.why_not else [
        "can be deleted: x deletes it after you confirm with y",
        "can be deleted: x deletes it", "can be deleted"] if item.deletable else ["kept"]
    facts = [["its folder is gone", "folder gone"]] if item.note == "folder gone" else []
    return panel_lines(head, key, facts + [["e shows the path"]], width)


def disk_totals(items, sizes):
    """(items still being sized, bytes known, unreadable count, deletable bytes, kept count)."""
    known, unknown = disk.total(items, sizes)
    return (sum(1 for v in sizes.values() if v is None), known, unknown,
            disk.total([i for i in items if i.deletable], sizes)[0],
            sum(1 for i in items if i.why_not))


def disk_tool_panel(items, sizes, width):
    """The Disk usage item of the left pane."""
    if items is None:
        return panel_lines(["Disk usage", "listing"], ["Claude Code's data on disk"], [],
                           width)
    waiting, known, unknown, free, kept = disk_totals(items, sizes)
    if waiting:
        head = ["Disk usage", "%s so far" % disk.fmt_size(known)]
        key = ["sizing: %d of %d done" % (len(items) - waiting, len(items))]
    else:
        kept = "%s can be deleted; %d kept" % (disk.fmt_size(free), kept)
        head = ["Disk usage", "%s%s in %d items" % (">=" if unknown else "",
                                                    disk.fmt_size(known), len(items))]
        key = [kept + " (%s, e says why)" % KEPT_MARK, kept]
    return panel_lines(head, key, [
        ["Claude Code versions, plugin caches, projects", "versions, caches, projects"],
        ["largest first (s: by name)"], ["? = a folder could not be read"]], width)


SW_PICK = "sw:pick"
SW_FREE = "sw:free"
SW_SCOPE = {"everywhere": "user", "here": "local"}
SW_SUFFIX = {"plugin": " (plugin)", "skill": " (skill)"}
SW_KIND_WORD = {"plugin": "plugin", "mcp": "MCP server", "skill": "skill"}
SW_ATTR = {"start": "at_start", "when": "when_used", "here": "used_here", "all": "used_all"}
SWITCHES_TEXT = (
    "Switches: one row per thing o can turn on or off (a plugin, an MCP server or "
    "connector, a skill that is not a plugin's), each token counted once. at start: "
    "what it adds to every session from the first message (what turning it off "
    "saves); when used: what it adds only when used. times used: in how many "
    "sessions of the last 30 days it was used, in the project chosen in the first "
    "row and in all projects (from the transcripts Claude Code keeps). suggestion: "
    "off everywhere (used in no project), off in <project> (used elsewhere, never "
    "here, with at least %d sessions here); none when it is used here or there is "
    "little evidence. Suggestions only mark: u marks them, o asks before anything "
    "is written, U undoes the last batch." % resolve.SWITCH_MIN_SESSIONS)


def sw_count(v):
    """A times-used count for the table: '' for none, '?' when unknown."""
    if v is UNKNOWN:
        return "?"
    return str(v) if sources._is_int(v) else ""


SW_LEAD = 4   # like INV_LEAD: a blank, the switch mark, MARKED and a space


def _sw_tier_cols(tier, project):
    """[(column, width)] after the name column: 0 every column, 1 short words, 2 fewest."""
    return ([("start", 9), ("when", 9), ("here", min(max(9, dwidth("in " + project)), 13)),
             ("all", 12), ("sugg", 14)],
            [("start", 8), ("when", 9), ("here", 9), ("all", 5), ("sugg", 8)],
            [("start", 6), ("here", 9), ("sugg", 8)])[tier]


def sw_name_width(width, project, tier):
    return width - SW_LEAD - sum(w + 1 for _, w in _sw_tier_cols(tier, project))


def sw_tier(width, project):
    """The widest tier of columns whose name column still has room."""
    return next((t for t in (0, 1) if sw_name_width(width, project, t) >= (18, 10)[t]), 2)


def sw_cols(width, project):
    """[(column, width)] of the Switches table."""
    tier = sw_tier(width, project)
    return [("name", max(4, sw_name_width(width, project, tier)))] + \
        _sw_tier_cols(tier, project)


def sw_suggestion_text(sug, project, w):
    if sug == "everywhere":
        return "off everywhere" if w >= 14 else "off all"
    if sug != "here":
        return ""
    if w < 14:
        return "off here"
    full = "off in " + project
    return full if dwidth(full) <= w else "off in " + fit(project, w - 7)


def _sw_line(width, project, values, lead=" " * SW_LEAD):
    return fit(lead + " ".join(fit(values.get(c, ""), w, "left" if c in ("name", "sugg")
                                   else "right") for c, w in sw_cols(width, project)), width)


def sw_header(width, project, order=None):
    """Line 4 of Switches: the column names; the sort column gets ▲ / ▼."""
    tier = sw_tier(width, project)
    words = {"name": "name", "start": "at start" if tier < 2 else "start",
             "when": "when used", "all": "all projects" if tier == 0 else "all",
             "sugg": "suggestion" if tier == 0 else "suggest"}
    full = "in " + project
    head = {c: _head_word(words.get(c) or (full if dwidth(full) <= w else "in " + fit(
        project, w - 3) if w - 3 >= 8 else "this proj"), w, c, order)
        for c, w in sw_cols(width, project)}
    return _sw_line(width, project, head)


def sw_super_header(width, project, left=""):
    """Line 3 of Switches: left text, and '─ times used ─' over both count columns if it fits."""
    spans = {c: (a, b) for a, b, c in header_spans(sw_cols(width, project), SW_LEAD)}
    if "here" not in spans or "all" not in spans:
        return fit(left, width)
    a, room = spans["here"][0], spans["all"][1] - 1 - spans["here"][0]
    label = _first_fit(("─ times used ─", "times used"), room) or ""
    if not label:
        return fit(left, width)
    start = a + (room - dwidth(label)) // 2
    if dwidth(left) > start - 1:
        left = fit(left, max(0, start - 1)).rstrip()
        left = "" if left.endswith("…") else left
    return fit(fit(left, start) + label, width)


def sw_name_text(sw, w):
    """The name with its kind (' (plugin)', ' (skill)')."""
    suffix = SW_SUFFIX.get(sw.kind, "")
    name = clean(sw.name)
    if dwidth(name + suffix) <= w:
        return name + suffix
    if suffix and w - dwidth(suffix) >= 6:
        return fit(name, w - dwidth(suffix)) + suffix
    return fit(name, w)


def sw_lead(sw, marked):
    return " " + switch_mark(sw.on) + (MARKED if marked else " ") + " "


def sw_marked_spans(sw, width, project, free=False):
    """[(column, width)] a marked Switches row colors: MARKED, the space and the name."""
    w = sw_free_name_width(sw, width) if free else dict(sw_cols(width, project))["name"]
    x = 2 if free else 0
    return [(x + 2, SW_LEAD - 2 + dwidth(sw_name_text(sw, w)))]


def sw_row_text(sw, width, project, marked=False):
    cols = dict(sw_cols(width, project))
    return _sw_line(width, project, {
        "name": sw_name_text(sw, cols["name"]),
        "start": token_num(sw.at_start, False, cols["start"]),
        "when": token_num(sw.when_used, False, cols.get("when")),
        "here": sw_count(sw.used_here), "all": sw_count(sw.used_all),
        "sugg": sw_suggestion_text(sw.suggestion, project, cols["sugg"])},
        lead=sw_lead(sw, marked))


def sw_free_name_width(sw, width):
    return min(max(10, (width - 4) // 2), max(10, dwidth(sw_name_text(sw, 200))))


def sw_free_text(sw, width, marked=False):
    """A row under '▸ N more cost nothing at start'."""
    nw = sw_free_name_width(sw, width)
    why = sw.why_none or ("%s when used" % resolve.fmt_k(sw.when_used)
                          if isinstance(sw.when_used, int) else "nothing at start")
    return fit("  " + sw_lead(sw, marked) + sw_name_text(sw, nw) + "  " + clean(why), width)


def sw_sort_value(col, sw):
    if col == "name":
        return natural_key(sw.name + SW_SUFFIX.get(sw.kind, ""))
    if col == "sugg":
        return {"everywhere": (0,), "here": (1,)}.get(sw.suggestion)
    return sources._int(getattr(sw, SW_ATTR[col])) if col in SW_ATTR else None


def sort_switches(rows, order):
    """Switch rows in order (column, descending)."""
    col, desc = order or ("order", False)
    if col == "order" or col not in dict(SORT_COLUMNS["switches"]):
        return list(reversed(rows)) if desc else list(rows)
    return sort_rows(rows, lambda s: sw_sort_value(col, s), desc)


def sw_evidence(sl, width=None):
    """'12 sessions in cck, 41 in all projects (30 days)' ('little evidence here' if few)."""
    here = sl.sessions_here
    little = isinstance(here, int) and here < resolve.SWITCH_MIN_SESSIONS
    every = sw_count(sl.sessions_all) or "?"
    text = "%s in %s, %s in all projects (30 days)%s" % (
        _plural(here, "session") if isinstance(here, int) else "? sessions",
        clean(sl.project_name), every, "; little evidence here" if little else "")
    if width is not None and dwidth(text) > width:
        text = "%s here, %s in all (30 days)%s" % (
            sw_count(here) or "?", every, "; little evidence" if little else "")
    return text


def sw_used_text(sw, project):
    """'used 3 times in cck, 9 in all projects (30 days)'."""
    return "used %s %s in %s, %s in all projects (30 days)" % (
        sw_count(sw.used_here) or "?", "time" if sw.used_here == 1 else "times",
        clean(project), sw_count(sw.used_all) or "?")


def sw_key_forms(sw, sl):
    """The one point of a switch row (bottom panel line 2), longest first."""
    project = clean(sl.project_name)
    if sw.suggestion == "everywhere":
        return ["used in no project in 30 days: off everywhere suggested (u marks it)",
                "used in no project: off everywhere suggested", "off everywhere suggested"]
    if sw.suggestion == "here":
        return ["used elsewhere, never in %s in %s sessions: off here suggested (u marks "
                "it)" % (project, sl.sessions_here),
            "never used in %s: off here suggested" % project, "off here suggested"]
    if isinstance(sw.used_here, int) and sw.used_here:
        return [sw_used_text(sw, project), "used %d times here" % sw.used_here]
    if isinstance(sl.sessions_here, int) and sl.sessions_here < resolve.SWITCH_MIN_SESSIONS:
        return ["only %s in %s: little evidence, nothing suggested" % (
            _plural(sl.sessions_here, "session"), project), "little evidence here"]
    return [sw_used_text(sw, project), "no suggestion"]


def sw_panel(sw, sl, width, marked=False):
    """The bottom panel of a Switches row."""
    k = resolve.fmt_k
    head = [sw_name_text(sw, 200)] + (["marked"] if marked else []) + [
        SW_KIND_WORD.get(sw.kind, sw.kind),
        "%s at start" % k(sw.at_start) if isinstance(sw.at_start, int)
        else (sw.why_none or "no number")]
    facts = [["%s when used" % k(sw.when_used)]] if isinstance(sw.when_used, int) else []
    word = "off" if sw.on else "on"
    facts.append(["o turns it %s here" % word, "o: " + word] if sw.on is not None
                 else ["cck cannot switch it here", "no switch"])
    return panel_lines(head, sw_key_forms(sw, sl), facts + [["e: more"]], width)


def sw_lines(sw, sl, home=None):
    """e on a Switches row."""
    on = sw.on
    return ["%s: %s" % (SW_KIND_WORD.get(sw.kind, sw.kind), clean(sw.name)), "",
            "At start: %s" % ("{:,} tokens in every session".format(sw.at_start)
                              if isinstance(sw.at_start, int) else
                              "no number" + (" (%s)" % sw.why_none if sw.why_none else "")),
            "When used: %s" % ("{:,} tokens".format(sw.when_used)
                               if isinstance(sw.when_used, int) else "none"),
            "Times used: " + sw_used_text(sw, sl.project_name),
            "Evidence: " + sw_evidence(sl), "",
            "Suggestion: " + sw_key_forms(sw, sl)[0], "",
            "Now: %s in %s" % ("on" if on else "off" if on is False else
                               "cannot be switched by cck",
                               short_path(sl.dir, home or sources.home())), "",
            SWITCHES_TEXT, "", CLOSE_TEXT]


def switches_tool_panel(sl, why, width):
    """The Switches item of the left pane (sl None: loading, or why)."""
    if sl is None:
        return panel_lines(["Switches", why or "loading"],
                           ["what to turn off: tokens at start and times used"], [], width)
    sug = [s for s in list(sl.rows) + list(sl.free) if s.suggestion]
    save = "%d suggested: -%s at start" % (len(sug), resolve.fmt_k(sum(
        s.at_start for s in sug if isinstance(s.at_start, int))))
    key = [save + " (u marks them, o applies)", save] if sug else [
        "nothing suggested in %s" % clean(sl.project_name), "nothing suggested"]
    return panel_lines(["Switches", clean(sl.project_name),
                        "%d switches" % (len(sl.rows) + len(sl.free))],
                       key, [[sw_evidence(sl)], ["e: more"]], width)


TOKEN_KIND_WORD = {"MCP": "MCP server"}
def token_num(v, estimate=False, width=None):
    """A token count for the table ('' when there is none)."""
    if not sources._is_int(v):
        return ""
    text = ("~" if estimate else "") + resolve.fmt_k(v)
    if width is not None and len(text) > width and 1000 <= v < 999500:
        text = ("~" if estimate else "") + "%dk" % round(v / 1000.0)
    return text


def token_item_text(r, home=None, width=None):
    """The item column: a short path for a CLAUDE.md, "<server> (plugin <p>)" for a plugin's."""
    if r.kind == "CLAUDE.md":
        return short_path(r.item, home or sources.home(), width)
    parts = r.item.split(":")
    if r.kind == "MCP" and len(parts) == 3 and parts[0] == "plugin":
        return "%s (plugin%s)" % (parts[2], "" if parts[1] == parts[2] else " " + parts[1])
    return r.item


def _token_numbers(r):
    est = "~" if r.estimate else ""
    return ", ".join("%s%s %s" % (est, "{:,}".format(v), when) for v, when in (
        (r.at_start, "at start"), (r.when_used, "when used")) if isinstance(v, int)) \
        or "no number"


REMOTE_KEPT_KEY = (False, ["not pre-approved, yet loaded at the start; better kept",
                           "not pre-approved; better kept", "better kept"])
REMOTE_TOOL_KEY = {
    "not pre-approved": (True, ["not pre-approved, yet loaded at the start: p makes a deny "
                                "profile", "not pre-approved: p denies it", "not pre-approved"]),
    "pre-approved": (False, ["pre-approved by remote-control; loaded at the start",
                             "pre-approved by remote-control", "pre-approved"]),
    "denied": (False, ["denied in this folder's settings: gone from new sessions",
                       "denied in this folder", "denied"]),
}


def _remote_row_deny(r):
    """{tool: tokens} p denies of the claude-code-remote row r ({} for any other row)."""
    if not r.by_remote or r.item != remote.REMOTE_SERVER or r.kind != "MCP":
        return {}
    return remote.deniable({"tools": {k.item: k.at_start for k in r.children
                                      if k.state == "not pre-approved"}})


def _remote_row_loss(r):
    """The panel forms of what a deny of remote-control row r loses: one a deny is
    suggested for or applied to, [] for any other."""
    if r.kind == "MCP tool" and r.by_remote and r.state in ("not pre-approved", "denied"):
        return ["without it, a session " + remote.LOSES[r.item][1]] + remote.loss_forms(
            [r.item]) if r.item in remote.LOSES else []
    return ["denied, a session " + x for x in remote.loss_forms(_remote_row_deny(r))[:1]] \
        + remote.loss_forms(_remote_row_deny(r))


def _remote_row_key(r):
    """(warn, key line forms) of a remote-control row of Token usage, or None for any other row."""
    if not r.by_remote:
        return None
    first = r.detail.split(". ")[0].rstrip(".")
    why = [first, "%s (e says why)" % r.state, r.state]
    if r.kind == "MCP tool":
        return REMOTE_KEPT_KEY if r.state == "not pre-approved" and r.item in remote.KEEP \
            else REMOTE_TOOL_KEY.get(r.state)
    if r.item == remote.REMOTE_SERVER and r.kind == "MCP":
        deny = _remote_row_deny(r)
        if deny:
            return True, resolve.deny_forms(deny)
        if r.state == "not measured" and remote.LEFT_OUT in r.detail:
            return False, ["not measured: Claude Code leaves this server out of /context runs "
                           "(e says more)", "not measured: left out of /context (e)",
                           "not measured"]
        return False, why
    if r.item == remote.ARTIFACTS_SERVER and r.state == "not measurable":
        return False, ["size cannot be measured (added at run time); p offers a deny",
                       "cannot be measured; p offers a deny", "not measurable"]
    if r.item == resolve.REMOTE_PROMPT:
        return False, ["appended by remote-control; written for cloud containers",
                       "written for cloud containers", "appended prompt"] \
            if r.state == "at start" else why
    return None


def token_row_panel(r, width, home=None):
    """A row of Token usage: what it is and its tokens."""
    kind = TOKEN_KIND_WORD.get(r.kind, r.kind)
    head = [token_item_text(r, home, max(8, width // 2)), kind, _token_numbers(r)]
    first = r.detail.split(". ")[0].rstrip(".")
    warn, key = _remote_row_key(r) or (False, list(invmod.CHANGED_KEYS) if r.state == "changed"
                                       else [first, r.state] if first else [r.state or kind])
    loss = _remote_row_loss(r)
    facts = ([loss] if loss else []) + (
        [["~: estimated from characters", "~ estimate"]] if r.estimate else [])
    facts += [["enter shows its tools"]] if r.children else []
    return panel_lines(head, key, facts + [["e explains it", "e: more"]], width, warn=warn)


def remote_panel(u, sess, d, name, width, home=None):
    """A remote-control session in the left pane (u: its TokenUsage, None while it is read)."""
    head = [remote.label(sess, name), short_path(d, home or sources.home())]
    by = remote.bridge_words(sess)
    by = [[by, remote.bridge_words(sess, short=True)]] if by else []
    report = by + [["e: what to report to Claude Code", "e explains"]]
    if u is None:
        return panel_lines(head, ["reading the session and its folder", "reading"], by, width)
    entry = (u.remote or {}).get("entry")
    if entry is None:
        return panel_lines(head, ["measuring: /context runs %d times in the background" % (
            2 * remote.RUNS), "measuring"], by, width)
    if "why" in entry:
        key = ["not measured: folder not trusted (m measures after a warning)",
               NOT_TRUSTED.text] if entry.get("untrusted") else [entry["why"], "not measured"]
        return panel_lines(head, key, by + [["e explains"]], width)
    if not entry.get("tools"):
        p = entry.get("append_tokens")
        return panel_lines(head, ["claude-code-remote not measured (e says why)%s" % (
            "; its prompt: %s tokens" % resolve.fmt_k(p) if isinstance(p, int) else ""),
            "claude-code-remote not measured", "not measured"], report, width)
    allowed = sess.get("allowed")
    return panel_lines(head, invmod.remote_forms(entry, allowed), report, width,
                       warn=bool(remote.deniable(entry, allowed)))


def token_lines(r, u):
    """The e page lines of a Token usage row."""
    lines = ["Tokens: " + _token_numbers(r), "State: " + (r.state or "none"), "", r.detail]
    if r.children:
        nw = min(40, max(len("tool"), max(dwidth(k.item) for k in r.children)))
        lines += ["", "Its tools:", "  %s %9s %9s  %s" % (fit("tool", nw), "at start",
                                                         "when used", "state")] + [
            "  %s %9s %9s  %s" % (fit(k.item, nw), token_num(k.at_start, k.estimate),
                                  token_num(k.when_used, k.estimate), k.state)
            for k in r.children]
    loss = remote.loss_lines(_remote_row_deny(r), "With the deny p suggests, a session "
                             "started here:")
    lines += [""] + loss if loss else []
    if r.by_remote:
        lines += [""] + remote_help_lines()
    return lines + [""] + (u.notes if u is not None else []) + [""]


REMOTE_ROLE = (
    "What cck does here: it measures (reads the running session's command line and "
    "files, never changes them, and runs /context in the background), suggests (marks "
    "the tools remote-control does not pre-approve and what denying them saves), "
    "applies a profile only after you press y (merged into the folder's "
    ".claude/settings.local.json, with a backup), and lists below what only Claude "
    "Code can fix. It never intercepts remote-control, never changes the files under "
    "~/.claude/bridge-spawn, and never changes claude.ai account settings.")


def remote_off_page(pid, cwd):
    """resolve.remote_off_lines as e page lines, an empty one last; [] when there are none."""
    out = []
    for text, cmd in resolve.remote_off_lines(pid, cwd):
        out.append("! " + clean(text))
        if cmd:
            out.append(restarts.Command("    " + clean(cmd)))
            out[-1].where = "cck sessions"
    return out + [""] if out else []


def remote_help_lines():
    """The e page part on remote-control."""
    return [REMOTE_ROLE, "", remote.ARTIFACTS_WHY, "",
            "p on these rows: a profile (~/.config/cck/profiles/) that denies the tools "
            "not pre-approved, but not " + " or ".join(remote.KEEP) + " (or that denies "
            "claude-artifacts, on its row). y merges it into the "
            "folder's .claude/settings.local.json; c saves it and shows the "
            "remote-control --settings command instead. " + remote.SETTINGS_WARNING, "",
            "To report to Claude Code (cck cannot fix these):"] + [
        "  - " + x for x in remote.REPORT_TO_CLAUDE_CODE]


def session_name(s):
    """The session's name (resolve.pick_session_name), or None: untitled."""
    name = getattr(s, "name", None)
    return name if isinstance(name, str) and name.strip() else None


def state_width(width):
    """Columns of the state at the right edge of a session row."""
    return 7 if width - 3 - 1 - 7 >= 12 else 4


def remote_short(r):
    """A remote-control session without a name: 'started 10:32'."""
    text = remote.label(r, None, short=True)
    return "started " + text[len("remote-control "):] if text.startswith(
        "remote-control ") else text


def left_text(item, width, home, selected):
    mark = ">" if selected else " "
    kind = item["kind"]
    if kind == "project":
        p = item["project"]
        return fit(" %s %s%s" % (mark, short_path(p.path, home, width - 3),
                                 "" if p.exists else " (gone)"), width)
    if kind == "tool":
        return fit(" %s %s" % (mark, item["label"]), width)
    if kind == "remote":
        label = item.get("name") or remote_short(item["remote"])
        name = fit(label, max(1, width - 3 - 1 - len("remote"))).rstrip()
        return fit(" %s %s" % (mark, name), width - len("remote")) + "remote"
    if kind == "session":
        s = item["session"]
        sw = state_width(width)
        marks = ("r " if item.get("remote") else "") + ("! " if item.get("attention") else "")
        room = max(1, width - 3 - 1 - sw - len(marks))
        full = resolve.session_display(s)
        forms = [full, full.replace(resolve.NAME_SEP + "started ", resolve.NAME_SEP),
                 resolve.session_display(s, True)]
        label = _first_fit(forms, room) or forms[-1]
        head = fit(" %s %s" % (mark, fit(label, room).rstrip()), width - sw - len(marks))
        st = word_state(s.state) if sw == 7 else fmt_state(s.state)
        return head + fit(marks + st, sw + len(marks), "right")
    return next((fit(t, width) for t in item.get("wide", ()) if dwidth(t) <= width),
                fit(item.get("text", ""), width))


PATH_SEP = " › "
BACK_MARK = "‹"
BAR_FULL, BAR_EMPTY = "█", "░"
BAR_PART = " ▏▎▍▌▋▊▉"
INV_TOK = 7           # tokens column: "~138.5k"
INV_LEAD = 4          # before the name: fold mark, switch mark, MARKED, space
INV_BAR = 10          # the widest bar of a row
INV_NOTE_MIN = 16     # the narrowest note column worth showing
INV_PCT = 6           # share of the context window: "100.0%", "<0.1%"
MODE_WORD = {"project": "Project", "session": "Session", "remote": "Remote session",
             "session-remote": "Remote-control session"}   # a listed session it started


def remote_token_row(inv, ref):
    """Is ref a TokenRow shown the remote-control way."""
    if inv is None or not isinstance(ref, TokenRow):
        return False
    return ref.by_remote or (inv.mode == "remote" and getattr(inv.usage, "remote", None)
                             is not None)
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
    "rows without a number come last. Account-synced skills (anthropic-skills) "
    "are listed by who made them (uploaded by you, Anthropic, Anthropic example) "
    "with the day claude.ai last updated each one. "
    "Needs attention, when there is something, is on top: only things you can act "
    "on (a restart would add or drop skills, agents, MCP servers or plugins; the "
    "session runs an older Claude Code; an MCP server failed; a plugin named in "
    "settings is not installed). A changed CLAUDE.md or memory file and a skill "
    "whose source is not found are shown in their groups, dim. Line 2 is the context: at start (a "
    "project: what a new session here starts with, from Claude Code's /context in "
    "the folder, hooks off) or now (a session: its last reply). ~ marks a number "
    "estimated from characters.")


def inv_label(n):
    """The name column of a node; a memory file relative to the folder shown."""
    if n.label or (n.kind == "group" and n.children):
        return invmod.label(n)
    if n.kind != "file":
        return n.name
    folder = _INV_DIR[0].rstrip("/")
    if _INV_DIR[0] and n.name.startswith(folder + "/"):
        return n.name[len(folder) + 1:]
    m = re.match(r"^~/\.claude/projects/[^/]+/memory/(.+)$", n.name)
    return "%s (auto memory)" % m.group(1) if m else n.name


_INV_DIR = [""]   # the short folder of the inventory being drawn


def inv_tokens(n):
    """The tokens column: '~6.1k', '·' without a number."""
    if n.tokens is None:
        return "·"
    return ("~" if n.estimate else "") + resolve.fmt_k(n.tokens)


def _eighths(n):
    full, part = divmod(n, 8)
    return BAR_FULL * full + (BAR_PART[part] if part else "")


def tok_bar(value, top, width):
    """A bar of value / top, width columns (blank without a number)."""
    if not isinstance(value, int) or not isinstance(top, int) or value <= 0 or top <= 0:
        return " " * width
    return fit(_eighths(max(1, round(8.0 * width * min(1.0, float(value) / top)))), width)


def common_state(nodes):
    """The state every node of a level shares (shown once, on the path row), or None."""
    states = {n.state for n in nodes}
    return (next(iter(states)) or None) if len(nodes) >= 2 and len(states) == 1 else None


def _cuts(text, seps):
    """text cut at its last separator, again and again: its shorter forms."""
    out = []
    while True:
        cut = max(text.rfind(s) for s in seps)
        if cut <= 0:
            return out
        text = text[:cut]
        out.append(text)


def state_forms(n, below=0):
    """The state of a node, longest first; below: the marked rows below it."""
    out = [clean(n.state)] + ([clean(n.state_short)] if n.state_short else [])
    if below:
        first = out[0].split(",")[0]
        extra = " · %d marked" % below
        return [f + extra for f in out + ([first] if first != out[0] else []) if f] + [
            extra[3:]]
    k = switchable_count(n)
    if k:
        extra = " · %d switchable" % k
        first = out[0].split(",")[0]     # "28 on, 7 off" -> "28 on"
        out = [f + extra for f in out] + ([first + extra] if first != out[0] else []) + out
    return out + _cuts(clean(n.state), (", ", ": ", "; "))


def inv_layout(width, nodes, common=None, below=None, window=None):
    """Column widths of a level: {"name", "state", "bar", "note", "pct", "window"};
    below: marked counts. With a window (the context window), the share of it after
    the tokens when name, state and the bar still fit (it goes first when narrow)."""
    lay = _inv_layout(width, nodes, common, below)
    lay.update(pct=False, window=None)
    need = INV_PCT + 1
    if sources._int(window) and window > 0:
        # Room from the note's unused columns, the bar (down to 3), the note (down to
        # its minimum), in that order.
        longest = max([dwidth(inv_note(n, 999)[0]) for n in nodes] or [0])
        spare = min(need, max(0, lay["note"] - max(longest, INV_NOTE_MIN))) \
            if lay["note"] else 0
        bar = min(need - spare, max(0, lay["bar"] - 3))
        rest = need - spare - bar
        if rest <= (max(0, lay["note"] - spare - INV_NOTE_MIN) if lay["note"] else 0):
            lay.update(bar=lay["bar"] - bar, note=lay["note"] - spare - rest, pct=True,
                       window=window)
            return lay
        less = _inv_layout(width - need, nodes, common, below)
        if less["name"] == lay["name"] and less["state"] == lay["state"] \
                and less["short"] == lay["short"] and less["mid"] == lay["mid"] and (less["bar"] or not lay["bar"]) \
                and (less["note"] or not lay["note"]):
            less.update(pct=True, window=window)
            return less
    return lay


def _inv_layout(width, nodes, common=None, below=None):
    names = max([4] + [dwidth(clean(inv_label(n))) for n in nodes])
    full = 5 if common is not None else max([5] + [dwidth(clean(n.state)) for n in nodes])
    for n in nodes:
        if below and below.get(n.key):
            full = max(full, dwidth(state_forms(n, below[n.key])[-1 if common else 0]))
    base = width - INV_LEAD - INV_TOK - 2
    src, upd = _source_cols(nodes, base - names - min(full, 6))
    mid = (src + 1 if src else 0) + (upd + 1 if upd else 0)
    sw = min(full, max(6, base - names - mid))   # 6: "+63.6k" fits
    nw = max(4, min(names, base - sw - mid))
    extra = base - nw - sw - mid
    bar = min(INV_BAR, extra - 1) if extra >= 4 else 0
    extra -= bar + 1 if bar else 0
    note = 0
    if bar == INV_BAR and any(n.note or n.note_warn for n in nodes) \
            and extra - 2 >= INV_NOTE_MIN:
        note = extra - 2
        give = min(2, max(0, max(dwidth(inv_note(n, 999)[0]) for n in nodes) - note))
        bar, note = bar - give, note + give
    return {"name": nw, "state": sw, "short": sw < full, "bar": bar, "note": note,
            "src": src, "src_short": src and src < max(
                dwidth(clean(n.source)) for n in nodes), "upd": upd, "mid": mid}


INV_UPD = 7    # the updated column: "updated" over "11-23"
MID_COLS = (("source", "src"), ("updated", "upd"))   # after the name, when a level has them


def _source_cols(nodes, room):
    """(source, updated) column widths of a level with synced skills in room
    columns (the state in its short words): both, then source alone, then the
    narrow source words; (0, 0) for other levels."""
    full = max([dwidth(clean(n.source)) for n in nodes if n.source] or [0])
    if not full:
        return 0, 0
    full = max(full, len("source"))
    short = max([len("source")] + [dwidth(clean(n.source_short or n.source))
                                   for n in nodes if n.source])
    upd = INV_UPD if any(n.updated for n in nodes) else 0
    tries = ([(full, upd)] if upd else []) + [(full, 0), (short, 0)]
    return next(((src, up) for src, up in tries if src + 1 + (up + 1 if up else 0) <= room),
                (short, 0))


def inv_source(n, lay):
    """The source column of a row: its words, or the narrow ones."""
    words = n.source_short or n.source if lay.get("src_short") else n.source
    return fit(clean(words), lay["src"])


def inv_note(n, width):
    """(note column text, columns of it in the warn color): the warn note first."""
    forms = invmod.warn_forms(n.note_warn)
    warn = next((f for f in forms if dwidth(f) <= width), "")
    if not warn:
        note = fit_clauses(clean(n.note), width)
        return ("" if note.endswith("…") else note), 0   # the panel has a cut note
    rest = width - dwidth(warn) - 2
    note = fit_clauses(clean(n.note), rest) if n.note and rest >= INV_NOTE_MIN else ""
    return warn + ("; " + note if note and not note.endswith("…") else ""), dwidth(warn)


def inv_row_text(n, lay, top, width, common=None, marked=False, below=0):
    """One row: fold mark, switch mark, MARKED, name, state, tokens, bar, note
    (below: the marked rows below it, a group's MARKED and state say so)."""
    on = node_switch(n)
    mark = (CLOSED_MARK if n.children else " ") + switch_mark(
        on if on is not None else group_switch(n)) + (MARKED if marked or below else " ") + " "
    used = n.when_used if isinstance(n.when_used, int) and n.when_used \
        and not n.reserved and not n.tokens else None
    tok = resolve.fmt_k(used) if used and n.tokens is None and common is not None \
        and "when used" in common else inv_tokens(n)
    forms = state_forms(n, below)
    state = ("%d marked" % below if below else "") if common is not None else next(
        (f for f in forms if dwidth(f) <= lay["state"]), None) or fit(
        min(forms, key=dwidth), lay["state"])
    text = "%s%s %s%s %s" % (mark, fit(inv_label(n), lay["name"]), _inv_mid(n, lay),
                             fit(state, lay["state"]), fit(tok, INV_TOK, "right"))
    if lay.get("pct"):
        text += " " + fit(invmod.percent_text(n.tokens, lay["window"]), INV_PCT, "right")
    if used and tok == "·" and not lay["note"]:
        if width - dwidth(text) - 1 >= dwidth(resolve.fmt_k(used) + " when used"):
            return fit("%s %s when used" % (text, resolve.fmt_k(used)), width)
        if not lay.get("pct") and width - dwidth(text) - 1 >= dwidth(" when used"):
            return fit(text[:-INV_TOK] + fit(resolve.fmt_k(used), INV_TOK, "right")
                       + " when used", width)
    if lay["bar"]:
        text += " " + tok_bar(n.tokens if not n.reserved else None, top, lay["bar"])
    if lay["note"]:
        text += "  " + inv_note(n, lay["note"])[0]
    return fit(text, width)


def _inv_mid(n, lay):
    """The source and updated columns of a row, each with its space after."""
    out = inv_source(n, lay) + " " if lay.get("src") else ""
    if lay.get("upd"):
        out += fit(n.updated[5:], lay["upd"]) + " "
    return out


def _head_word(word, width, col, order):
    """A column name with ▲ (ascending) or ▼ (descending) when the rows are sorted by col."""
    if order is None or order[0] != col:
        return word
    if width and dwidth(word) + 1 > width:
        word = word[:max(0, width - 1)]
    return word + (SORT_DOWN if order[1] else SORT_UP)


def inv_header(lay, width, order=None, kind="inventory"):
    """Line 4: the column names, the sorted one marked ('turn' in Context over time)."""
    mid = "".join(fit(_head_word(c, lay[k], c, order), lay[k]) + " "
                  for c, k in MID_COLS if lay.get(k))
    text = " " * INV_LEAD + "%s %s%s %s" % (
        fit(_head_word("turn" if kind == "turns" else "name", lay["name"], "name", order),
            lay["name"]), mid,
        fit(_head_word("state", lay["state"], "state", order), lay["state"]),
        fit(("" if order is None or order[0] != "tokens" else
             SORT_DOWN if order[1] else SORT_UP) + "tokens", INV_TOK, "right"))
    if lay.get("pct"):
        text += " " + fit("%", INV_PCT, "right")
    if lay["bar"]:
        text += " " * (lay["bar"] + 1)
    if lay["note"]:
        text += "  " + _head_word("note", lay["note"], "note", order)
    return fit(text, width)


def inv_header_spans(lay, width):
    """[(start, end, column)] of the inventory header (mouse clicks)."""
    a = INV_LEAD + lay["name"]
    out = [(0, a, "name")]
    for col, k in MID_COLS:
        if lay.get(k):
            out.append((a, a + 1 + lay[k], col))
            a += 1 + lay[k]
    b = a + 1 + lay["state"]
    c = b + 1 + INV_TOK + (1 + INV_PCT if lay.get("pct") else 0)
    out += [(a, b, "state"), (b, c, "tokens")]
    if lay["note"]:
        out.append((c + (lay["bar"] + 1 if lay["bar"] else 0) + 2, width, "note"))
    return out


SORT_UP, SORT_DOWN = "▲", "▼"
SORT_COLUMNS = {
    "inventory": [("name", "name"), ("source", "source"), ("updated", "updated"),
                  ("state", "state"), ("tokens", "tokens"), ("note", "note")],
    "turns": [("name", "turn"), ("state", "change"), ("tokens", "tokens"), ("note", "note")],
    "results": [("name", "name"), ("state", "turn"), ("tokens", "tokens"),
                ("note", "characters")],
    "disk": [("size", "size"), ("kind", "kind"), ("item", "item"), ("note", "note")],
    "switches": [("name", "name"), ("start", "at start"), ("when", "when used"),
                 ("here", "times used here"), ("all", "times used in all projects"),
                 ("sugg", "suggestion"), ("order", "suggested first")],
}
SORT_DEFAULT = {"inventory": ("tokens", True), "turns": ("name", False),
                "results": ("tokens", True), "disk": ("size", True),
                "switches": ("order", False)}
SORT_NUMERIC = {("inventory", "tokens"), ("inventory", "updated"), ("turns", "state"), ("turns", "tokens"),
                ("results", "tokens"), ("results", "note"), ("disk", "size"),
                ("switches", "start"), ("switches", "when"), ("switches", "here"),
                ("switches", "all")}
_ORDER_WORDS = {("turns", "name"): ("oldest first", "newest first"),
                ("inventory", "updated"): ("oldest first", "newest first"),
                ("inventory", "source"): ("uploaded by you first", "uploaded by you last"),
                ("switches", "order"): ("then most at start", "reversed"),
                ("switches", "sugg"): ("off everywhere first", "off here first")}


def sort_word(kind, col):
    return dict(SORT_COLUMNS.get(kind, ())).get(col, col)


def sort_order_words(kind, col, desc):
    """'most first', 'a to z', 'oldest first'... of a sort."""
    words = _ORDER_WORDS.get((kind, col)) or (
        ("least first", "most first") if (kind, col) in SORT_NUMERIC else ("a to z", "z to a"))
    return words[bool(desc)]


def natural_key(text):
    """Case-insensitive, numbers in number order; None for no text (it goes last)."""
    text = clean(text or "").strip().lower()
    if not text:
        return None
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p)
                 for p in re.split(r"(\d+)", text) if p)


def sort_rows(items, value, desc, pin=None):
    """items by value(item), None last both ways, stable; pin(item) ranks go first."""
    ranks = {}
    for it in items:
        ranks.setdefault(pin(it) if pin is not None else 0, []).append(it)
    out = []
    for rank in sorted(ranks):
        vals = [(value(it), it) for it in ranks[rank]]
        known = sorted((x for x in vals if x[0] is not None), key=lambda x: x[0], reverse=desc)
        out += [it for _, it in known] + [it for v, it in vals if v is None]
    return out


def node_sort_value(kind, col, n):
    r = n.ref if isinstance(n.ref, dict) else {}
    if col == "tokens":   # rows that only load when used go after every row with tokens
        if n.tokens is not None:
            return (1, n.tokens, n.when_used or 0)
        return None if n.when_used is None else (0, n.when_used, 0)
    if kind == "turns" and col == "state":
        if n.kind != "compact":
            return sources._int(r.get("change"))
        cp = r.get("compact") or {}
        pre, post = sources._int(cp.get("pre")), sources._int(cp.get("post"))
        return post - pre if pre is not None and post is not None else None
    if kind == "results" and col in ("note", "state"):
        return sources._int(r.get("chars" if col == "note" else "turn"))
    if col == "source":
        return (invmod.source_rank(n), natural_key(inv_label(n))) if n.source else None
    if col == "updated":
        return n.updated or None
    if col in ("name", "state", "note"):
        return natural_key(inv_label(n) if col == "name" else getattr(n, col))
    return None


_LEVEL_KIND = {"conversation": None, "conversation/turns": "turns",
               "conversation/results": "results"}


def level_kind(node):
    """The sort kind of the level below node, or None for a fixed order."""
    return _LEVEL_KIND.get(node.key if node is not None else "", "inventory")


SOURCE_ORDER = ("source", False)   # synced skills: uploaded by you first, then by name


def level_sort_key(node):
    """The sorts key of a level with its own order (synced skills), else None."""
    return "inventory@" + node.key if node is not None else None


def sort_level(nodes, kind, order, top=False):
    """A level of the inventory in order (column, descending)."""
    col, desc = order
    if kind == "turns" and col == "name":
        return list(reversed(nodes)) if desc else list(nodes)

    def pin(n):
        if top:
            return not (n.group == "attention" and n.kind == "group")
        return n.state_short == "compacted"
    return sort_rows(nodes, lambda n: node_sort_value(kind, col, n), desc,
                     pin if top or kind == "results" else None)


def sort_disk(items, sizes, order, width=None):
    """Disk items in order (column, descending); ties by name."""
    col, desc = order
    kinds = DISK_KIND if width is None or dict(disk_cols(width))["kind"] >= 12 \
        else DISK_KIND_SHORT

    def value(it):
        if col == "size":
            return sources._int(sizes.get(it.id))
        if col == "kind":   # by the words shown
            return natural_key(kinds.get(it.kind, it.kind))
        return natural_key(it.label if col == "item" else disk.note_text(it))
    items = sorted(items, key=lambda it: (natural_key(it.label) or (), it.id))
    return sort_rows(items, value, desc)


def inv_path_text(names, node, lay, width, common=None):
    """The first row inside a node: where you are, the state all share, its tokens."""
    tok = fit(inv_tokens(node), INV_TOK, "right")
    if lay.get("pct"):
        tok += " " + fit(invmod.percent_text(node.tokens, lay["window"]), INV_PCT, "right")
    hw = INV_LEAD + lay["name"] + 1 + lay.get("mid", 0) + lay["state"]
    tail = "   all " + common if common else ""
    head = BACK_MARK + " " + PATH_SEP.join(names)
    if dwidth(head) > hw:
        names, wide = list(names), width - INV_TOK - 1
        while len(names) > 1 and dwidth(head) > wide:
            names.pop(0)
            head = BACK_MARK + " …" + PATH_SEP + PATH_SEP.join(names)
        hw = max(hw, min(wide, dwidth(head)))
    elif dwidth(head + tail) <= hw:
        head, tail = head + tail, ""
    after = tail if tail and width - hw - 1 - INV_TOK >= dwidth(tail) else ""
    return fit(fit(head, hw) + " " + tok + after, width)


def node_at(nodes, path):
    """(node, [nodes from the top down]) of a path of keys, or (None, []) if gone."""
    trail, level = [], nodes
    for key in path:
        n = next((x for x in level if x.key == key), None)
        if n is None:
            return None, []
        trail.append(n)
        level = n.children
    return (trail[-1] if trail else None), trail


def inv_find(nodes, terms):
    """[(node, [parent nodes])] of every node that matches the search terms, depth first."""
    out, seen = [], set()

    def walk(ns, parents):
        for n in ns:
            if n.group == "attention" and n.kind == "group":
                continue
            desc = getattr(n.ref, "description", None)
            extra = desc if isinstance(desc, str) else ""
            if isinstance(n.target, PluginState):
                p = n.target.plugin
                extra = " ".join(x for x in (p.id, p.description or "") if isinstance(x, str))
            if id(n) not in seen and resolve.matches(terms, n.name, n.state, n.note, extra):
                seen.add(id(n))
                out.append((n, parents))
            walk(n.children, parents + [n])
    walk(nodes, [])
    return out


def marked_below(nodes, marks):
    """{key: how many marked switches are below it} of the nodes with marks below."""
    out = {}
    for n in nodes if marks else ():
        sids = {switch_id(c) or c.key for c in _walk_nodes(n.children or [])
                if c.key in marks}
        if sids:
            out[n.key] = len(sids)
    return out


def inv_marked_spans(n, text, lay, marked, below):
    """[(column, width)] a row colors "marked": MARKED with the name, or a group's
    'N marked'."""
    if not marked and not below:
        return []
    out = [(2, 1)]
    if marked:
        out = [(2, INV_LEAD - 2 + dwidth(fit(inv_label(n), lay["name"]).rstrip()))]
    if below:
        word = "%d marked" % below
        k = text.find(word, len(fit(text, INV_LEAD + lay["name"])))
        if k >= 0:
            out.append((dwidth(text[:k]), dwidth(word)))
    return out


def inv_rows(inv, path, width, query="", sorts=None, marks=frozenset()):
    """(rows, layout) of the level of inv at path (a list of node keys)."""
    _INV_DIR[0] = sources.tilde(inv.dir) if inv.dir else ""
    sorts = sorts or {}
    rows, common = [], None
    if query:
        order = sorts.get("inventory", SORT_DEFAULT["inventory"])
        found = sort_rows(inv_find(inv.nodes, resolve.query_terms(query)), lambda x:
                          node_sort_value("inventory", order[0], x[0]), order[1])
        below = marked_below([n for n, _ in found], marks)
        lay = inv_layout(width, [n for n, _ in found], below=below, window=inv.max)
        lay.update(note=0, sort=("inventory", order))
        empty = "  nothing here matches %r" % query
    else:
        node, trail = node_at(inv.nodes, path)
        level = node.children if node is not None else inv.nodes
        common = common_state(level) if node is not None else None
        below = marked_below(level, marks)
        lay = inv_layout(width, level, common, below, inv.max)
        kind = level_kind(node)
        order = sorts.get(kind, SORT_DEFAULT.get(kind)) if kind else None
        if kind == "inventory" and node is not None and any(n.source for n in level):
            order = sorts.get(level_sort_key(node), SOURCE_ORDER)
        if kind is not None:
            level = sort_level(level, kind, order, top=node is None)
        lay["sort"] = (kind, order)
        found = [(n, None) for n in level]
        empty = "  nothing listed here"
        if node is not None:
            rows.append({"kind": "path", "sel": False, "key": node.key, "node": node,
                         "common": common, "text": inv_path_text(
                             [n.name for n in trail], node, lay, width, common)})
    top = max([n.tokens for n, _ in found if n.tokens is not None and not n.reserved] or [0])
    for n, parents in found:
        text = inv_row_text(n, lay, top, width, common, n.key in marks, below.get(n.key, 0))
        row = {"kind": "node", "sel": True, "key": n.key, "node": n, "lay": lay, "text": text,
               "marked": n.key in marks, "below": below.get(n.key, 0),
               "hl": inv_marked_spans(n, text, lay, n.key in marks, below.get(n.key, 0))}
        if query:
            row.update(parents=parents, where=PATH_SEP.join(p.name for p in parents))
        else:
            row["common"] = common
        rows.append(row)
    if not found:
        rows.append({"kind": "empty", "sel": False, "text": fit(empty, width)})
    return rows, lay


def inv_title(mode, name, folder, width, search, version=None):
    """Line 1: 'Session · <name> · <folder> · Claude Code <version>' and
    '/ search' at the end (the version, then the folder, left out when narrow).
    An old version reads '<version> → <the downloaded one a restart switches to>' and is kept
    longer than the folder."""
    sw = dwidth(search)
    room = width - sw - 3
    head = "%s · %s" % (MODE_WORD.get(mode, "Project"), clean(name))
    full = head + " · " + folder if folder else head
    update = resolve.version_update(version)
    ver = " · Claude Code " + clean(update or version) \
        if isinstance(version, str) and version else ""
    forms = [full + ver] + ([head + ver] if update else []) + [full]
    title = next((t for t in forms if dwidth(t) <= room), head)
    return fit(" " + fit(title, room).rstrip(), width - sw) + search


def fit_clauses(text, width):
    """text in width columns: trailing ': ...', '; ...' and ' (...' parts dropped first."""
    forms = [text] + _cuts(text, (": ", "; ", " ("))
    return fit(next((f for f in forms if dwidth(f) <= width), forms[-1]), width)


def ctx_bar_line(used, cmax, when, why, width, measuring=None, max_why=""):
    """Line 2: '142k of 400k now ███░░░ 35%', or why there is no number."""
    if used is None:
        return fit_clauses(" " + measuring if measuring else
                           " tokens %s: %s" % (when, why), width)
    text = " %s%s %s" % (resolve.fmt_k(used), " of " + resolve.fmt_k(cmax)
                         if isinstance(cmax, int) and cmax else "", when)
    if not isinstance(cmax, int) or not cmax:
        forms = [" (window size %s)" % ("not known: " + max_why if max_why else
                                         "being measured" if measuring else "not measured")]
        if max_why:
            forms += [" (window size not known; e says why)", " (window size not known)"]
        return fit(text + next((x for x in forms if dwidth(text + x) <= width), ""), width)
    pct = "%3d%%" % round(100.0 * used / cmax)
    bw = min(40, width - dwidth(text) - dwidth(pct) - 5)
    if bw < 5:
        return fit(text + "  " + pct.strip(), width)
    bar = _eighths(round(8.0 * bw * min(1.0, float(used) / cmax)))
    return fit("%s  %s %s" % (text, bar + BAR_EMPTY * (bw - dwidth(bar)), pct), width)


def node_kind_word(n):
    return "" if n.kind == "group" else INV_KIND_WORD.get(n.kind, n.kind)


TOKEN_KINDS = ("server", "skill", "agent", "plugin")


def node_panel(n, parent, width, inv=None, home=None, off=None, marked=""):
    """The bottom panel of a row (marked: 'marked' or 'N marked below', said in the head)."""
    if isinstance(n.ref, TokenRow) and n.ref.by_remote:
        return token_row_panel(n.ref, width, home)
    word = node_kind_word(n)
    name = " ".join(n.name.split()) if n.group == "conversation" else n.name
    head = ["%s %s" % (word, name) if word else inv_label(n)] + ([marked] if marked else [])
    if parent is not None and parent.kind != "group":
        head.append("in " + parent.name)
    state = n.state or (common_state(parent.children) if parent is not None else None) \
        or ""
    warn = bool(n.attention)
    facts = []
    first = n.detail.split(". ")[0].rstrip(".") if n.detail else ""
    if n.kind == "group" and n.group == "attention" and inv is not None and inv.headline:
        key = [inv.headline] + list(inv.headline_forms) + [state or "needs attention"]
        warn = bool(inv.warn)
    elif n.attention or n.warn:
        key = _short_forms(n.attention or n.warn) + [state or "needs attention"]
        warn = True
        if state and not n.attention:
            facts.append([state] + _cuts(state, (", ", ": ")))
    elif n.state == invmod.CHANGED_STATE[0]:
        key = list(invmod.CHANGED_KEYS)
    elif n.state == invmod.NOT_FOUND_STATE[0]:
        key = list(invmod.NOT_FOUND_KEYS)
    elif n.kind in ("turn", "compact", "result") and n.detail:
        key = [first]
        if re.search(r" \([^)]*\)", first):
            key.append(re.sub(r" \([^)]*\)", "", first))
        key += _cuts(key[-1], (" (", ", ", "; "))
        key.append(state or key[-1])
    elif off is True:
        key = ["off for this folder only (%s): o turns it back on" % state,
               "off for this folder only: o turns it on", "off here"]
        facts.append(["new sessions here start without it", "not in new sessions"])
    else:
        key = [x for x in (state, first, n.note) if x][:2] or [word or "group"]
    facts += [_short_forms(f) for f in n.facts]
    note = re.sub(r"^[~0-9.,k]+ (more )?when used(; )?", "", n.note)
    used = resolve.fmt_k(n.when_used) if isinstance(n.when_used, int) and n.when_used \
        and not n.reserved else None
    num = ("~" if n.estimate else "") + "{:,}".format(n.tokens or 0)
    if n.tokens is not None and n.reserved:
        facts.append(["%s tokens kept free" % num, "%s kept free" % resolve.fmt_k(n.tokens)])
    elif n.tokens is not None:
        facts.append(["%s tokens in context, %s more when used" % (num, used)
                      if used else "%s tokens" % num, "%s tokens" % inv_tokens(n)])
    elif used:
        facts.append(["%s tokens when used (none before)" % used, "%s when used" % used])
    elif n.kind in TOKEN_KINDS and getattr(inv, "mode", "") == "project" \
            and inv.used is None and inv.used_why:
        facts.append(["tokens " + inv.used_why, "tokens unknown"])
    if n.estimate:
        facts.append(["~: estimated from characters", "~ estimate"])
    if note and note != key[0]:
        facts.append([note] + _cuts(note, ("; ", ". ", ", ")))
    if n.children:
        facts.append(["enter: %s" % _plural(len(n.children), "item"), "enter: items"])
    facts.append(["e explains it", "e: more"])
    return panel_lines(head, key, facts, width, warn=warn)


def timing(event):
    """With CCK_TIMING set, log '<seconds since start> <event>' to ~/.cache/cck/timing.log."""
    if not os.environ.get("CCK_TIMING"):
        return
    try:
        os.makedirs(sources.cache_dir(), exist_ok=True)
        with open(os.path.join(sources.cache_dir(), "timing.log"), "a") as f:
            f.write("%.3f %s\n" % (time.monotonic() - _T0, event))
    except OSError:
        pass


class Loader:
    """Fetches data through resolve/sources and caches it per key."""

    def __init__(self, background=False, context=None):
        self.background = background
        self.context = background if context is None else context
        self._lock = threading.Lock()
        self.version = self._resets = self._next_serial = 0
        self._serials = {}   # id -> (object, serial)
        self._sw_last = {}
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
            resolve.prefetch_list(details=True)
            resolve.prefetch_bundled()

    def refresh(self):
        """Compute everything again, showing the old values until the new ones are ready."""
        with self._lock:
            stale = {k: j for k, j in self._stale.items()
                     if k in self._jobs and not self._jobs[k]["done"]}
            stale.update({k: j for k, j in self._jobs.items()
                          if j["done"] and j["error"] is None})
            self._stale = stale
            self._jobs = {k: j for k, j in self._jobs.items()
                          if k[:2] == ("disk", "size") and j["done"]}
            self.version += 1
        self._projects = None

    def _get(self, key, fn):
        """fn()'s value once ready, else None (background only)."""
        with self._lock:
            job = self._jobs.get(key)
            new = job is None
            if new:
                job = self._jobs[key] = {"done": False, "value": None, "error": None}
        if new and self.background:
            threading.Thread(target=self._run, args=(key, job, fn), daemon=True,
                             name="cck-%s" % key[0]).start()
        elif new:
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
            self._projects = [p for p in sources.projects() if p.exists]
        return self._projects

    def sessions(self):
        """The session list (claude agents --json; fast), or None."""
        return self._get(("sessions",), resolve.session_list)

    def session_details(self):
        """Diffs of the listed sessions, UNKNOWN if the list failed, None while loading."""
        sessions = self.sessions()
        if sessions is None or sessions is UNKNOWN:
            return sessions
        return self._get(("diffs",), lambda: resolve.session_details(sessions))

    def overview(self, d):
        """The overview of d without waiting for tokens."""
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
            st.tokens_max = st.context = None
            if isinstance(ctx, resolve.ContextStart) and st.effective is True:
                st.context = resolve.context_plugin(ctx, st.plugin.name)
            c = st.context
            if c and st.plugin.mcp_servers and c["start"] is not UNKNOWN:
                st.tokens = c["start"]
            elif c and st.plugin.mcp_servers:
                st.tokens = UNKNOWN
                st.tokens_max = c["skills"] + c["agents"] + c["mcp_all"]
        return ov

    def _peek(self, key):
        """The value of a finished (or stale) job without starting it; None if none."""
        with self._lock:
            job = self._jobs.get(key)
            if job is not None and job["done"] and job["error"] is None:
                return job["value"]
            old = self._stale.get(key)
            return old["value"] if old is not None else None

    def context_start(self, d, model=None):
        """resolve.context_start of d (with a session's model), None while it runs;
        after r it runs again."""
        if not self.context:
            return None
        refresh = self._resets > 1 and (d, model) not in self._ctx_fresh
        self._ctx_fresh.add((d, model))
        return self._get(("context-start", d, model),
                         lambda: resolve.context_start(d, refresh, model=model))

    def measure_untrusted(self, d, model=None):
        """m, after y: run /context in d although its trust does not allow it on its own."""
        key = ("context-start", d, model)
        with self._lock:
            self._jobs.pop(key, None)
        self._ctx_fresh.add((d, model))
        return self._get(key, lambda: resolve.context_start(d, True, allow_untrusted=True,
                                                            model=model))

    def loaded(self, key):
        """True if the job of key has finished (or a stale value is shown), without starting it."""
        with self._lock:
            job = self._jobs.get(key)
            return (job is not None and job["done"] and job["error"] is None) \
                or key in self._stale


    def remote_sessions(self):
        """The running remote-control sessions, or None while they are looked for."""
        return self._get(("remote-list",), remote.find_sessions)

    def remote_measure(self, sess, force=False):
        """remote.measure of a remote-control session in the background; force: m after y."""
        if not self.context:
            return remote.measure(sess, cache_only=True)
        key = ("remote-measure", sess["pid"], sess["cwd"])
        if not force:
            return self._get(key, lambda: remote.measure(sess))
        with self._lock:
            self._jobs.pop(key, None)
            self._stale.pop(key, None)
        return self._get(key, lambda: remote.measure(sess, refresh=True, allow_untrusted=True))

    def inventory(self, d, detail=None, remote_sess=None, name=None):
        """(Inventory or the last one of the same place, measuring) of a project or session."""
        model = sources.session_model(detail.session.transcript) \
            if detail is not None and detail.session.transcript else None
        ctx = self.context_start(d, model) if self.context else UNKNOWN
        measuring = ctx is None
        ctx = UNKNOWN if measuring else ctx
        sid = detail.session.session_id if detail is not None else None
        place = (d, sid, remote_sess["pid"] if remote_sess else None)
        last = self._inv_last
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
            mine = (pub, entry, prev) if remote_sess is not None else None
            return resolve.inventory(d, ctx, detail, states=ov.states, remote=mine)
        ekey = json.dumps(entry, sort_keys=True, default=str) if entry is not None else None
        key = ("inventory",) + place + (self._serial(ctx), self._serial(detail), ekey,
                                        self._serial(ov), done)
        last_key = self._inv_running.get(place)
        if last_key is not None and last_key != key:
            with self._lock:   # a refresh moves a running job to _stale
                pj = self._jobs.get(last_key) or self._stale.get(last_key)
            if pj is not None and not pj["done"]:
                return last.get(place), measuring
            if pj is not None and pj["error"] is None and pj["value"] is not None:
                last[place] = pj["value"]
        self._inv_running[place] = key
        inv = self._get(key, job)
        if inv is not None:
            last[place] = inv
        return last.get(place), measuring

    def _serial(self, obj):
        """A number no other object gets (obj is kept while in use, unlike id()); None for None."""
        if obj is None:
            return None
        hit = self._serials.get(id(obj))
        if hit is not None and hit[0] is obj:
            return hit[1]
        self._next_serial += 1
        if len(self._serials) > 512:   # forget the oldest; their objects may go
            for k in list(self._serials)[:256]:
                del self._serials[k]
        self._serials[id(obj)] = (obj, self._next_serial)
        return self._next_serial

    def switches(self, d):
        """resolve.switches of folder d, or None while it loads."""
        inv, _ = self.inventory(d)
        if inv is None:
            return None
        out = self._get(("switches", d, self._serial(inv)), lambda: resolve.switches(d, inv))
        if out is not None:
            self._sw_last[d] = out
        return self._sw_last.get(d)

    def disk(self):
        """The disk items without sizes (fast), or None while they load."""
        return self._get(("disk",), lambda: disk.items(sizes=False))

    def disk_size(self, item):
        """The size of one disk item (its own background job), or None."""
        return self._get(("disk", "size", item.id), lambda: disk.item_size(item))

    def badge(self, d):
        return resolve.project_badge_plugins(d)

    def explain(self, name, d):
        return resolve.explain(name, d)

    def home(self):
        return sources.home()


RELOADING = "reloading…"


def _tail_fit(head, text, width):
    """head + the end of text, at most width columns."""
    tail, w = "", width - dwidth(head)
    for ch in reversed(clean(text)):
        if dwidth(ch + tail) > w:
            break
        tail = ch + tail
    return head + tail


def load_sorts(prefs):
    """{kind: (column, descending)} remembered in ui_prefs ("sorts"), defaults for the rest."""
    out = dict(SORT_DEFAULT)
    old = prefs.get("disk_sort")
    if old in disk.SORTS:
        out["disk"] = ("size", True) if old == "size" else ("item", False)
    saved = prefs.get("sorts")
    for kind, v in (saved.items() if isinstance(saved, dict) else ()):
        if isinstance(v, (list, tuple)) and len(v) == 2 and \
                v[0] in dict(SORT_COLUMNS.get(kind, ())) and v[1] in ("asc", "desc"):
            out[kind] = (v[0], v[1] == "desc")
    return out


class App:
    PLANS = ("measure_plan", "profile_plan", "batch_scope_plan", "batch_plan",
             "delete_plan", "session_restart_plan", "update_plan")   # the question asked

    def __init__(self, start_dir=None, loader=None):
        self.loader = loader or Loader()
        self.home = self.loader.home()
        self.start_dir = os.path.abspath(start_dir) if start_dir else None
        self.restart = False
        self.foreground = None   # argv run() runs in this terminal, then cck resumes
        self._update = None      # (thread, plugin id, result list) of a running u
        self._code = code_stamp()
        self.code_changed = False
        self.focus = "left"
        self.left_sel = self.right_sel = self.right_top = 0
        self._sel_mark = None      # (where, index, row id) of the selected right row
        self._sel_lost = False     # that row went away in a rebuild (see _keep_sel)
        self.expanded = set()      # open fold keys (Switches)
        self.open = {}             # session id -> {node key: open}
        self.query = ""
        self.searching = self.done = self.too_small = False
        self._overlay = None       # (title, [lines]) or None
        self.overlay_top = self._overlay_max = 0
        self.status = ""
        self._right_sel_ok = True
        self._shown = []           # (screen row, right-pane row) at the last render
        self._why_from = 1         # first detail panel line that says why
        self._panel_roles = None   # project panel: role of each line
        self._page = {"left": 10, "right": 10, "overlay": 10}   # rows at the last render
        self._restore = None       # (left item id, right row id) to reselect after r
        for plan in self.PLANS:
            setattr(self, plan, None)
        self.marks = {}            # left item (_item_id) -> node keys marked with v
        self._marks_memo = None    # (Inventory, stored keys, marked nodes): _marks
        self._marks_dropped = 0    # marks dropped since the last v said so
        self.inv_paths = {}        # left item id -> [node keys]: the level shown
        self._inv_lays = {}        # pane width -> column layout of the rows made last
        self.sorts = load_sorts(sources.ui_prefs())   # kind -> (column, descending)
        self.sw_dir = None         # the folder Switches shows (_sw_dir)
        self.last_batch = None     # {dir, scope, items: [{sid, prev, kind, name}]}: U
        self.load()

    @property
    def overlay(self):
        return self._overlay

    @overlay.setter
    def overlay(self, value):
        self._overlay = value
        self.overlay_top = 0
        self._overlay_max = 10 ** 6   # clamped at the next render

    def load(self):
        real = os.path.realpath(self.start_dir) if self.start_dir else None
        self.projects = list(self.loader.projects())
        if real and not any(os.path.realpath(p.path) == real for p in self.projects):
            from .model import Project
            self.projects.insert(0, Project(path=self.start_dir, encoded="", exists=True))
        self.badges = {p.path: self.loader.badge(p.path) for p in self.projects if p.exists}
        self.details = self._synced = None
        self._sync(force=True)
        self.left_sel = next((i for i, it in enumerate(self.items) if it["sel"]), 0)
        self.left_sel = next((i for i, it in enumerate(self.items) if real and it["kind"] ==
                              "project" and os.path.realpath(it["project"].path) == real),
                             self.left_sel)

    def _remotes(self):
        try:
            return self.loader.remote_sessions()
        except Exception:   # /proc unreadable: none listed
            return None

    def _sync(self, force=False):
        """Build the left pane (force), and again when the sessions and their diffs load."""
        sessions = details = UNKNOWN
        try:
            sessions = self.loader.sessions()   # None while loading
            details = None if sessions is None else self.loader.session_details()
        except Exception as e:   # a failed job: unknown, and say why (keys still work)
            self.status = "error loading sessions: %s" % e
        state = (id(sessions), id(details), id(self._remotes()))
        if state == self._synced and not force:
            return
        self._synced = state
        self.sessions, self.details = sessions, details
        keep = self._current_id() if getattr(self, "items", None) else None
        self.items = left_items(self.projects, _with_stale_diffs(sessions, details),
                                self.home, self.badges, loading=details is None,
                                tools=self.tools(), remotes=self.remote_items())
        at = next((i for i, it in enumerate(self.items)
                   if it["sel"] and keep is not None and self._item_id(it) == keep), None)
        if at is not None:
            self.left_sel = at
        elif not self.items[min(self.left_sel, len(self.items) - 1)]["sel"]:
            self.left_sel = next((i for i, it in enumerate(self.items) if it["sel"]), 0)
        self._apply_restore()

    def _current_id(self):
        """_item_id(current()), kept while the same left item is selected."""
        it = self.current()
        memo = getattr(self, "_current_id_memo", None)
        if memo is None or memo[0] is not it:
            memo = self._current_id_memo = (it, self._item_id(it))
        return memo[1]

    @staticmethod
    def _item_id(it):
        if it is None:
            return None
        if it["kind"] == "project":
            return ("project", os.path.realpath(it["project"].path))
        if it["kind"] == "remote":
            return ("remote", it["remote"]["pid"])
        return (it["kind"], it["tool"] if it["kind"] == "tool" else it["session"].session_id)

    def _apply_restore(self):
        """After r: reselect the left item and right row selected before, once they load."""
        if self._restore is None:
            return
        left_id, right_id = self._restore
        if left_id is not None and self._current_id() != left_id:
            i = next((i for i, it in enumerate(self.items)
                      if it["sel"] and self._item_id(it) == left_id), None)
            if i is None:
                if not self.loader.busy():
                    self._restore = None
                return
            self.left_sel = i
            self.right_sel = self.right_top = 0
        if right_id is None or self.focus != "right":
            self._restore = None
            return
        self.right_sel = next((i for i, r in enumerate(self.right_rows(80))
                               if r["sel"] and r.get("key") == right_id), self.right_sel)
        if not self.loader.pending():
            self._restore = None

    def current(self):
        if not self.items or not self.items[self.left_sel]["sel"]:
            return None
        return self.items[self.left_sel]

    def current_dir(self):
        it = self.current()
        if it is None or it["kind"] == "tool" and it["tool"] != "switches":
            return self.home   # tools work on user settings, as seen in ~
        if it["kind"] == "tool":
            return self._sw_dir()
        if it["kind"] == "project":
            return it["project"].path
        return it["remote"]["cwd"] if it["kind"] == "remote" else it["session"].cwd or self.home


    def current_detail(self):
        it = self.current()
        if it is None or it["kind"] != "session" or not isinstance(self.details, list):
            return None
        sid = it["session"].session_id
        return next((d for d in self.details if d.session.session_id == sid), None)

    def tools(self):
        """[(tool id, left pane label)] of the TOOLS section."""
        return [("switches", "Switches"), ("disk", self.disk_label())]

    def remote_items(self):
        """[(remote-control session dict, name or None)] of the running remote-control sessions."""
        out = []
        for r in self._remotes() or []:
            if r.get("cwd"):
                s = next((x for x in self.sessions if remote_matches(r, x)), None) \
                    if isinstance(self.sessions, list) else None
                out.append((r, session_name(s) if s is not None else None))
        return out

    def place(self):
        """{"mode", "dir", "name", ...} of the project or session selected, or None."""
        it = self.current()
        if it is None or it["kind"] == "tool":
            return None
        if it["kind"] == "project":
            p = it["project"]
            name = "home" if self._is_home(p.path) else os.path.basename(
                p.path.rstrip("/")) or p.path
            return {"mode": "project", "dir": p.path, "name": name, "exists": p.exists}
        if it["kind"] == "remote":
            r = it["remote"]
            return {"mode": "remote", "dir": r["cwd"], "remote": r, "exists": True,
                    "name": it.get("name") or remote_short(r), "label": it.get("name")}
        s = it["session"]
        out = {"mode": "session", "dir": s.cwd, "session": s, "name": resolve.session_display(s),
               "detail": self.current_detail(), "exists": bool(s.cwd)}
        if it.get("remote") is not None and s.cwd:
            out.update(remote=it["remote"], label=session_name(s))
        return out

    def inventory(self):
        """(Inventory or None, why there is none, measuring) of the place shown (see place)."""
        pl = self.place()
        if pl is None:
            return None, "", False
        if pl["mode"] == "session" and pl["detail"] is None:
            return None, ("loading skills…" if self.details is None else
                          "not compared: the session list could not be read"), False
        if pl["mode"] == "session" and not pl["dir"]:
            return None, "this session has no folder", False
        if pl["mode"] == "project" and not pl["exists"]:
            return None, "this folder no longer exists (Disk usage lists its data)", False
        try:
            inv, measuring = self.loader.inventory(
                pl["dir"], detail=pl.get("detail"), remote_sess=pl.get("remote"),
                name=pl.get("label"))
        except Exception as e:   # shown in the pane, keys still work
            return None, "error: %s" % e, False
        return inv, "loading…", measuring

    def inv_path(self):
        """The level shown for the selected item."""
        return self.inv_paths.setdefault(self._current_id(), [])

    @staticmethod
    def _note_row(text, width):
        return {"kind": "empty", "sel": False, "text": fit("  " + text, width)}

    def _inv_rows(self, width):
        inv, why, _ = self.inventory()
        if inv is None:
            self._inv_lays[width] = None
            return [self._note_row(why, width)]
        path = self.inv_path()
        while path and node_at(inv.nodes, path)[0] is None:
            path.pop()
        marks = self._marks()
        key = (id(inv), tuple(path), width, self.query, tuple(sorted(self.sorts.items())),
               marks)
        memo = self.__dict__.setdefault("_inv_rows_memo", {})
        if key in memo and memo[key][0] is inv:
            rows, lay = memo[key][1]
            _INV_DIR[0] = sources.tilde(inv.dir) if inv.dir else ""
        else:
            rows, lay = inv_rows(inv, path, width, self.query, self.sorts, marks)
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
        """(items without sizes, {id: size or None while computed}), or (None, {}) while listing."""
        items = self.loader.disk()
        if items is None:
            return None, {}
        return items, {it.id: it.size if it.size is not None else self.loader.disk_size(it)
                       for it in items}

    def disk_label(self):
        """'Disk usage (1.1 GB)'; nothing is sized until the tool is shown."""
        if not self.loader.loaded(("disk",)):
            return "Disk usage"
        try:
            items, sizes = self.disk_items()
        except Exception:   # the right pane says why
            return "Disk usage (unk)"
        if items is None:
            return "Disk usage (…)"
        waiting, known, unknown = disk_totals(items, sizes)[:3]
        if waiting:
            return "Disk usage (…)"
        return "Disk usage (%s%s)" % (">=" if unknown else "", disk.fmt_size(known))

    def _disk_rows(self, width):
        items, sizes = self.disk_items()
        if items is None:
            return [self._note_row("listing…", width)]
        if self.query:
            terms = resolve.query_terms(self.query)
            items = [i for i in items if resolve.matches(
                terms, i.label, i.path, DISK_KIND.get(i.kind, i.kind), disk.note_text(i))]
            if not items:
                return [self._note_row("no disk item matches %r" % self.query, width)]
        if not items:
            return [self._note_row("no Claude Code data found", width)]
        return [{"kind": "disk", "sel": True, "key": i.id, "item": i, "size": sizes[i.id],
                 "text": disk_row_text(i, sizes[i.id], width)}
                for i in sort_disk(items, sizes, self.sorts["disk"], width)]

    def _sw_dir(self):
        """The folder Switches shows (its first row chooses it)."""
        if self.sw_dir is None:
            first = next((p.path for p in self.projects if p.exists), None)
            self.sw_dir = self.start_dir or first or self.home
        return self.sw_dir

    def _sw_choices(self):
        """[folder] the first row of Switches offers: ~, then each project."""
        out, seen = [self.home], {os.path.realpath(self.home)}
        for p in self.projects:
            real = os.path.realpath(p.path) if p.exists else None
            if real is not None and real not in seen:
                seen.add(real)
                out.append(p.path)
        return out

    def switch_list(self):
        """(SwitchList or None, why there is none) of the folder chosen."""
        stamp = (self._sw_dir(), self.loader.version)
        memo = self.__dict__.get("_sl_memo")
        if memo is not None and memo[0] == stamp:
            return memo[1]
        try:
            out = self.loader.switches(stamp[0]), "reading this folder and its transcripts…"
        except Exception as e:   # shown in the pane, keys still work
            out = None, "error: %s" % e
        self._sl_memo = (stamp, out)
        return out

    def _sw_project(self, sl=None):
        """The project name of the folder Switches shows."""
        sl = sl or self.switch_list()[0]
        if sl is not None:
            return clean(sl.project_name)
        d = self._sw_dir()
        return clean("~" if self._is_home(d) else os.path.basename(d.rstrip("/")) or d)

    def _sw_all(self):
        """Every Switch of the folder shown (the free ones too)."""
        sl = self.switch_list()[0]
        return [] if sl is None else list(sl.rows) + list(sl.free)

    def _sw_marked(self):
        """The marked Switch rows o can still switch."""
        stored = self.marks.get(self._current_id())
        if not stored:
            return []
        out, seen = [], set()
        for sw in self._sw_all():
            if sw.on is not None and sw.node.key in stored and sw.node.key not in seen:
                seen.add(sw.node.key)
                out.append(sw)
        stored.intersection_update(seen)
        return out

    def _sw_marked_text(self):
        """'marked 3: -12.4k at start', or '' with no marks."""
        marked = self._sw_marked()
        if not marked:
            return ""
        save = sum(s.at_start for s in marked if isinstance(s.at_start, int))
        return "marked %d: -%s at start" % (len(marked), resolve.fmt_k(save))

    def _switch_rows(self, width):
        d = self._sw_dir()
        picking = SW_PICK in self.expanded
        head = "for " + short_path(d, self.home)
        hint = "" if picking else "   (enter: choose another)"
        if dwidth(" x %s%s" % (head, hint)) > width:
            hint = ""
        if dwidth(" x " + head) > width:
            head = "for " + short_path(d, self.home, max(8, width - 7))
        rows = [{"kind": "swpick", "sel": True, "key": SW_PICK, "fold": True,
                 "text": fit(" %s %s%s" % (OPEN_MARK if picking else CLOSED_MARK, head,
                                           hint), width)}]
        if picking:
            for c in self._sw_choices():
                here = os.path.realpath(c) == os.path.realpath(d)
                rows.append({"kind": "swchoice", "sel": True, "key": "sw:choice:" + c,
                             "parent": SW_PICK, "dir": c,
                             "text": fit("   %s%s" % (short_path(
                                 c, self.home, width - 4 - (13 if here else 0)),
                                 "  (shown now)" if here else ""), width)})
            rows.append({"kind": "blank", "sel": False, "text": fit("", width)})
        sl, why = self.switch_list()
        if sl is None:
            return rows + [self._note_row(why, width)]
        project = self._sw_project(sl)
        marks = self.marks.get(self._current_id()) or set()
        terms = resolve.query_terms(self.query) if self.query else None
        def hit(sw):
            return not terms or resolve.matches(
                terms, sw.name, SW_KIND_WORD.get(sw.kind, sw.kind),
                sw_suggestion_text(sw.suggestion, project, 99), sw.why_none or "")

        def marked(sw):
            return sw.node is not None and sw.node.key in marks
        shown = [sw for sw in sort_switches(list(sl.rows), self.sorts["switches"]) if hit(sw)]
        free = [sw for sw in sl.free if hit(sw)]
        for sw in shown:
            rows.append({"kind": "switch", "sel": True, "key": "sw:" + sw.key, "sw": sw,
                         "text": sw_row_text(sw, width, project, marked(sw)),
                         "marked": marked(sw),
                         "hl": sw_marked_spans(sw, width, project) if marked(sw) else []})
        if free:
            is_open = bool(terms) or SW_FREE in self.expanded
            rows.append({"kind": "swfree", "sel": True, "key": SW_FREE, "fold": True,
                         "text": fit(" %s %d more cost nothing at start" % (
                             OPEN_MARK if is_open else CLOSED_MARK, len(free)), width)})
            for sw in free if is_open else []:
                rows.append({"kind": "switch", "sel": True, "key": "sw:" + sw.key,
                             "sw": sw, "free": True, "parent": SW_FREE,
                             "text": sw_free_text(sw, width, marked(sw)), "marked": marked(sw),
                             "hl": sw_marked_spans(sw, width, project, True)
                             if marked(sw) else []})
        if not shown and not free:
            rows.append(self._note_row("nothing here matches %r" % self.query if terms else
                                       "nothing here that o can switch", width))
        return rows

    def _sw_choose(self, d):
        """enter on a folder under the first row: show it (marks go)."""
        self.sw_dir = d
        self.expanded.discard(SW_PICK)
        self.marks.pop(self._current_id(), None)
        self.right_top = 0
        self.right_sel = self._first_right(0)
        self.status = "Switches for %s" % short_path(d, self.home)

    def _sw_row(self, none_text):
        """The selected Switch o can switch, or None after a status saying why not."""
        row = self.selected_row()
        sw = row.get("sw") if row is not None else None
        if sw is None:
            self.status = none_text
        elif sw.on is None:
            self.status = "%s cannot be switched by cck here%s" % (
                clean(sw.name), ": " + sw.why_none if sw.why_none else "")
        else:
            return sw
        return None

    def _sw_mark(self):
        """space (or v) on a Switches row: mark or unmark it."""
        sw = self._sw_row("space marks a switch row")
        if sw is None:
            return
        self._sw_marked()
        stored = self.marks.setdefault(self._current_id(), set())
        stored ^= {sw.node.key}
        self.status = self._marks_status()

    def _sw_mark_suggested(self):
        """u: mark every row with a suggestion (all marked already: unmark them)."""
        sug = [sw for sw in self._sw_all() if sw.suggestion and sw.on is not None]
        if not sug:
            self.status = ("nothing to mark: no row has a suggestion"
                           if self.switch_list()[0] is not None else "still reading…")
            return
        self._sw_marked()
        stored = self.marks.setdefault(self._current_id(), set())
        keys = {sw.node.key for sw in sug}
        if keys <= stored:
            stored -= keys
            self.status = self._marks_status("suggested rows unmarked; ") if stored \
                else "suggested rows unmarked"
            return
        stored |= keys
        self.status = self._marks_status()

    def _sw_switch(self, ask_scope=False):
        """o / O in Switches: the marks, else the selected row; O asks where plugins go."""
        marked = self._sw_marked() or [
            self._sw_row("select a switch row (or mark some with space or u)")]
        if marked[0] is None:
            return
        scopes = {sw.node.key: SW_SCOPE[sw.suggestion] for sw in marked
                  if sw.kind == "plugin" and sw.suggestion in SW_SCOPE}
        local = [clean(sw.name) for sw in marked if sw.kind != "plugin"
                 and sw.suggestion and sw.used_all == 0]
        notes = ["Used in no project, but cck can turn MCP servers and skills off in "
                 "this folder only (no setting for every folder): %s." % ", ".join(local)
                 ] if local else []
        self._ask_pairs([(sw.node, not sw.on) for sw in marked], ask_scope, notes=notes,
                        scopes=scopes)

    def _undo_batch(self):
        """U: ask to switch every row of the last applied batch back (the same confirm as o)."""
        last = self.last_batch
        if not last:
            self.status = "nothing to undo: no batch was applied"
            return
        d = self.current_dir()
        if os.path.realpath(d) != os.path.realpath(last["dir"]):
            self.status = "U undoes the last batch in %s: show that folder first" % (
                short_path(last["dir"], self.home))
            return
        inv = (self.inventory() if self._tool() is None and self.place() is not None
               else self.loader.inventory(d))[0]
        if inv is None:
            self.status = "still reading this folder; U again in a moment"
            return
        by = {}
        for n in resolve.switchable_nodes(inv):
            by.setdefault(switch_id(n), n)
        pairs, cannot, scopes = [], [], {}
        for e in last["items"]:
            n = by.get(e["sid"])
            now = resolve.switch_now(e["sid"], d, e.get("scope"))
            if n is None:
                cannot.append((e["kind"], e["name"], "no longer here"))
            elif (node_switch(n) if now is None else now) is e["prev"]:
                cannot.append((e["kind"], e["name"], "already %s" % (
                    "on" if e["prev"] else "off")))
            else:
                pairs.append((n, e["prev"]))
                if e.get("scope"):
                    scopes[n.key] = e["scope"]
        self._ask_batch(pairs, last["scope"], cannot=cannot, undo=True, scopes=scopes)

    def right_rows(self, width):
        it = self.current()
        if it is None:
            return []
        rows = self._inv_rows(width) if it["kind"] != "tool" else \
            self._disk_rows(width) if it["tool"] == "disk" else self._switch_rows(width)
        self._keep_sel(rows)
        return rows

    def _keep_sel(self, rows):
        """Keep the selected right-pane row by what it is, not by its index."""
        where = (self._current_id(), tuple(self.inv_paths.get(self._current_id(), ())),
                 self.query)
        sel, mark = self.right_sel, self._sel_mark

        def row_id(i):
            return rows[i].get("key") if 0 <= i < len(rows) and rows[i]["sel"] else None
        if mark is not None and mark[:2] == (where, sel) and mark[2] is not None:
            if row_id(sel) != mark[2]:
                j = next((i for i in range(len(rows)) if row_id(i) == mark[2]), None)
                if j is not None:
                    self.right_sel = sel = j
                else:
                    self._sel_lost = True
        elif mark is None or mark[:2] != (where, sel):
            self._sel_lost = False   # the user (or a key) moved the selection
        self._sel_mark = (where, sel, row_id(sel))

    def _sel_changed(self):
        """True (with a status) when the row selected for o / O / x went away in a rebuild."""
        self.selected_row()   # brings the selection up to date
        if not self._sel_lost:
            return False
        self._sel_lost = False
        self.status = ("the list changed while it loaded and the row you selected is "
                       "gone; check the selection and press the key again")
        return True

    def _asking(self):
        """The plan attribute of the question shown in the overlay, or None."""
        if self.overlay is None:
            return None
        return next((a for a in self.PLANS if getattr(self, a) is not None), None)

    def _answer(self, attr, plan, key):
        """Act on key as the answer to plan; False: it cancels."""
        if attr == "batch_scope_plan":
            choice = next((c for c in plan["choices"] if c["key"] == key), None)
            if choice is None:
                return False
            self._ask_batch(plan["pairs"], choice["scope"], notes=plan.get("notes", ()))
        elif attr == "profile_plan" and key in ("y", "c"):
            self._do_profile(plan, key == "y")
        elif key != "y" or attr == "profile_plan":
            return False
        elif attr == "measure_plan" and plan.get("remote") is not None:
            self.loader.remote_measure(plan["remote"], force=True)
            self.status = ("measuring claude-code-remote in %s in the background "
                           "(%d /context runs)" % (short_path(plan["dir"], self.home),
                                                   2 * remote.RUNS))
        elif attr == "update_plan":
            self._start_update(plan)
        elif attr == "session_restart_plan":
            self._do_restarts(plan)
        elif attr == "measure_plan":
            self.loader.measure_untrusted(plan["dir"], plan.get("model"))
            self.status = "measuring /context in %s (hooks off)" % short_path(
                plan["dir"], self.home)
        else:
            {"batch_plan": self._do_batch, "delete_plan": self._do_delete}[attr](plan)
        return True

    def handle_key(self, key):
        """key: 'up','down','tab','enter','esc','backspace','resize' or one char."""
        self._sync()
        if key != "resize":
            self._restore = None   # the user moves on; do not pull them back
        if self.too_small:
            self.done = self.done or key == "q"
            return
        attr = self._asking()
        if attr is not None:
            if key == "resize" or attr == "batch_plan" and self._overlay_scroll(key):
                return
            plan = getattr(self, attr)
            setattr(self, attr, None)
            self.overlay = None
            if not self._answer(attr, plan, key):
                self.status = {"measure_plan": "not measured",
                               "delete_plan": "nothing deleted"}.get(attr, "nothing changed")
            return
        if self.overlay is not None:
            if not self._overlay_scroll(key) and key != "resize":
                self.overlay = None
            return
        if key == "resize":
            return
        if self.searching:
            return self._search_key(key)
        if key in ("o", "O", "x", "m", "p") and self.focus == "right" and self._sel_changed():
            return   # the selected row went away in a rebuild: nothing done
        sw = self._tool() == "switches"
        page = max(1, self._page[self.focus])
        act = {"q": lambda: setattr(self, "done", True), "up": lambda: self._move(-1),
               "down": lambda: self._move(1),
               "pgdn": lambda: self._jump(page), "pgup": lambda: self._jump(-page),
               "home": lambda: self._jump(None, last=False),
               "end": lambda: self._jump(None, last=True), "tab": self._tab,
               "enter": self._toggle, "left": lambda: self._fold(False),
               "right": self._toggle if self.focus == "left" else lambda: self._fold(True),
               "z": self._z_key, "/": self._start_search, "esc": self._esc,
               "v": self._sw_mark if sw else self._mark, "U": self._undo_batch,
               "u": self._sw_mark_suggested if sw else self._update_key, "e": self._explain,
               "t": self._tmux, "r": self._r_key, "s": self._cycle_sort,
               "S": lambda: self._cycle_sort(flip=True), "x": self._ask_delete,
               "o": (lambda: self._sw_switch()) if sw else lambda: self._plugin_key(False),
               "O": (lambda: self._sw_switch(True)) if sw else lambda: self._plugin_key(True),
               "m": self._ask_measure, "p": self._ask_profile, "R": self._restart,
               "A": self._ask_restart_all if self.focus == "left" else lambda: None,
               "h": lambda: setattr(self, "overlay", ("help", HELP_TEXT))}
        alias = {"k": "up", "j": "down", "g": "home", "G": "end",
                 " ": "v" if self.focus == "right" else "enter",
                 "backspace": "left", "?": "h"}
        fn = act.get(alias.get(key, key))
        if fn is not None:
            fn()

    def _restart(self):
        """R: restart the selected session; elsewhere quit, and run() starts cck again."""
        it = self.current()
        if it is not None and it["kind"] == "session":
            return self._ask_restart_session(it["session"])
        self.restart = True
        self.done = True

    def _restart_group(self, s):
        """(restart plan of s, the sessions it restarts), or why it cannot."""
        return restarts.group(s, self.sessions)

    @staticmethod
    def _restart_entry(plan, under):
        """A plan for _do_restarts: names, and the conversations to find idle again at y."""
        return restarts.entry(plan, under)

    def _do_restarts(self, plans):
        """y: restart each plan whose sessions are all still idle, one after another."""
        done = restarts.run(plans, lambda: self.sessions)   # the list as it is now
        ok = [restarts.done_words(pl) for pl, err in done if err is None]
        out = [err for _, err in done if err is not None]
        self.status = "; ".join(
            (["restarted %s: back in a few seconds" % ", ".join(ok)] if ok else []) + out)

    def _ask_restart_session(self, s):
        group = self._restart_group(s)
        if isinstance(group, str):
            m = restarts.manual(s, group)
            if m is None:
                self.status = "cannot restart %s: %s" % (resolve.session_display(s), group)
                return
            lines = wrap("cck cannot restart %s: %s." % (m[0], restarts.one(group)), 70)
            self.overlay = ("restart " + m[0], lines + restarts.manual_lines([m])
                            + ["", CLOSE_TEXT])
            return
        plan, under = group
        busy = [x for x in under if x.state != "idle"]
        if busy:
            self.status = "%s is %s: restart it once it is idle" % (
                resolve.session_display(busy[0]), unk(busy[0].state) or busy[0].state)
            return
        held = [(x, w) for x, w in ((x, restarts.hold(x)) for x in under) if w]
        if held:
            self.status = "%s: %s; not restarted" % (
                resolve.session_display(held[0][0]), held[0][1])
            return
        names = ", ".join(resolve.session_display(x) for x in under)
        lines = ["Restart %s?" % names, ""]
        lines += restarts.how_lines(plan)
        ups = sorted({u for u in (resolve.version_update(x.version) for x in under) if u})
        plugs = sorted({u for x in under for u in getattr(x, "plugin_restart", None) or []})
        if plugs or ups:
            lines += [""] + ["plugin " + clean(u) for u in plugs] + \
                ["Claude Code " + u for u in ups]
        lines += ["", "y restart   any other key: cancel"]
        self.overlay = ("restart " + names, lines)
        self.session_restart_plan = [self._restart_entry(plan, under)]

    def _listed_sessions(self):
        """The sessions as the left pane shows them: a refreshed list keeps the last
        diffs until its own are made, so A follows the ! marks."""
        return _with_stale_diffs(self.sessions, self.details)

    def _restart_needed(self):
        """The listed sessions a restart would change (the ! ones)."""
        return restarts.needed(self._listed_sessions(), loading=self.details is None)

    def _ask_restart_all(self):
        """A: restart every idle session a restart would change, after y."""
        p = restarts.plan_all(self._listed_sessions(), self.details is None)
        if not p["need"]:
            self.status = ("no session needs a restart" + (
                " (still checking %d)" % len(p["checking"]) if p["checking"] else ""))
            return
        if not p["plans"] and p["manual"]:
            self.overlay = ("restart sessions", ["Nothing cck can restart.", ""]
                            + restarts.skipped_lines(p) + ["", CLOSE_TEXT])
            return
        if not p["plans"]:
            self.status = "nothing restarted: " + "; ".join(
                (["busy: " + ", ".join(p["busy"])] if p["busy"] else [])
                + (["would lose work: " + ", ".join(p["held"])] if p["held"] else [])
                + (["cannot restart: " + ", ".join(p["cannot"])] if p["cannot"] else []))
            return
        lines = restarts.lines(p)
        lines += ([""] if p["busy"] or p["held"] or p["cannot"] or p["checking"]
                  else []) + [
            "y restart   any other key: cancel"]
        self.overlay = ("restart sessions", lines)
        self.session_restart_plan = p["plans"]

    def _tab(self):
        self.focus = "right" if self.focus == "left" else "left"
        self.right_sel = self._first_right(0)

    def _z_key(self):
        if self.place() is not None:
            self.status = "nothing folds here: enter goes into a row, left or backspace goes back"
        else:
            self._fold_all()

    def _start_search(self):
        self.searching = True
        self.focus = "right"
        self.right_sel = self.right_top = 0

    def _esc(self):
        if self._marks():
            self.marks.clear()
            self.status = "marks cleared"
        else:
            self.query = ""
            self.right_top = 0
            self.right_sel = self._first_right(0)

    def _r_key(self):
        self._reload()
        self.status = RELOADING if self.loader.busy() else "reloaded"

    def _overlay_scroll(self, key):
        """j/k, space/b, pgup/pgdn, g/G move the overlay; True if key did."""
        page = max(1, self._page["overlay"])
        step = {"down": 1, "j": 1, "up": -1, "k": -1, "pgdn": page, " ": page,
                "pgup": -page, "b": -page, "home": -10 ** 9, "g": -10 ** 9,
                "end": 10 ** 9, "G": 10 ** 9}.get(key)
        if step is None:
            return False
        self.overlay_top = max(0, min(self.overlay_top + step, self._overlay_max))
        return True

    WHEEL_STEP = 3

    def mouse_key(self, y, x, button, height, width):
        """A mouse event at row y, column x: button "click", "up" or "down" (the wheel)."""
        if width < MIN_W or height < MIN_H:
            return None
        lw, rw, body = self._layout(height, width)
        wheel = {"up": -1, "down": 1}.get(button)
        if self.overlay is not None:
            return self._overlay_mouse(y, wheel)
        if wheel:
            pane = "left" if x <= lw else "right"
            if pane != self.focus:
                self.focus = pane
                if pane == "right":
                    self.right_sel = self._first_right(self.right_top)
            for _ in range(self.WHEEL_STEP):
                self._move(wheel)
            return None
        if y == height - 2:                       # the keys line
            return next((k for x0, x1, k, _ in getattr(self, "_key_spots", [])
                         if x0 <= x < x1), None)
        if not 1 <= y <= body:
            return None
        if 1 <= x <= lw:                          # left pane
            i = max(0, self.left_sel - body + 1) + y - 1
            if not (0 <= i < len(self.items)) or not self.items[i]["sel"]:
                return None
            if i == self.left_sel and self.focus == "left":
                return "enter"                    # a second click opens it
            if i != self.left_sel:
                self.left_sel = i
                self.right_sel = self.right_top = 0
            self.focus = "left"
            return None
        if not lw + 2 <= x < lw + 2 + rw:
            return None
        col = x - lw - 2                          # right pane
        if y == 1:
            return "/" if col >= rw - 10 else None    # "/ search" at the end
        if y == 4:
            return self._header_click(col, rw)
        i = self.right_top + y - 5
        rows = self.right_rows(rw)
        if y < 5 or not (0 <= i < len(rows)):
            return None
        if rows[i]["kind"] == "path":
            self.focus = "right"
            return "left"                         # the path row: one level up
        if not rows[i]["sel"]:
            return None
        text = rows[i]["text"]
        again = self.focus == "right" and i == self.right_sel
        self.focus = "right"
        self.right_sel = i
        if again or col < len(text) and text[col] in (OPEN_MARK, CLOSED_MARK):
            return "enter"
        return None

    def _header_click(self, col, rw):
        """A click on a column name sorts the table by that column."""
        kind = self.sort_kind()
        c = next((c for a, b, c in self.header_spans(rw) if a <= col < b), None)
        if kind is None or c is None:
            return
        cur, desc = self.table_sort(kind)
        self.set_table_sort(kind, (c, not desc if c == cur else (kind, c) in SORT_NUMERIC))

    def header_spans(self, rw):
        """[(start, end, column)] of line 4 of the right pane at width rw."""
        tool = self._tool()
        if tool == "disk":
            return header_spans(disk_cols(rw), disk_lead(rw))
        if tool == "switches":
            return header_spans(sw_cols(rw, self._sw_project()), SW_LEAD)
        lay = self._inv_lays.get(rw)
        return inv_header_spans(lay, rw) if lay else []

    def _overlay_mouse(self, y, wheel):
        if wheel:
            self.overlay_top = max(0, min(self.overlay_top + wheel * self.WHEEL_STEP,
                                          self._overlay_max))
            return None
        if self.batch_scope_plan is None:
            return "esc"   # a click closes help, explain and tmux info
        shown, i = getattr(self, "_overlay_shown", []), y - 2
        for j in (i, i - 1):
            m = re.match(r"^ (\d)  ", shown[j]) if 0 <= j < len(shown) else None
            if m and (j == i or shown[i].startswith("    writes")):
                return m.group(1)
        return None

    POLL_SECONDS = 2.0

    def watched_files(self):
        """(path, kind) of the files whose change cck shows by itself."""
        cd = sources.claude_dir()
        out = [(os.path.join(cd, "settings.json"), "settings"),
               (os.path.join(cd, "settings.local.json"), "settings"),
               (os.path.join(cd, "plugins", "installed_plugins.json"), "installs"),
               (os.path.join(cd, "plugins", "known_marketplaces.json"), "installs")]
        out += [(os.path.join(p.path, ".claude", name), "settings")
                for p in self.projects for name in ("settings.json", "settings.local.json")]
        sdir = os.path.join(cd, "sessions")
        out.append((sdir, "sessions"))
        try:
            out += [(os.path.join(sdir, n), "sessions") for n in os.listdir(sdir)]
        except OSError:
            pass
        sessions = self.loader.sessions()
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
        """Every POLL_SECONDS: refresh when a watched file changed."""
        now = time.monotonic() if now is None else now
        if now - getattr(self, "_last_poll", -1e9) < self.POLL_SECONDS:
            return []
        self._last_poll = now
        self._update_done()
        if not self.code_changed and code_stamp() != self._code:
            self.code_changed = True
            self.status = "cck was updated: R restarts it to load the new version"
        fp = self.fingerprint()
        old, self._fp = getattr(self, "_fp", None), fp
        if old is None:
            return []
        changed = sorted(k for k in set(fp) | set(old) if fp.get(k) != old.get(k))
        if changed:
            self.refresh(full="installs" in changed)
        return changed

    def refresh(self, full=False):
        """Show the current files without losing the place."""
        top = self.right_top
        self._reload(full, keep=True)
        self.right_top = top

    def _reload(self, full=True, keep=False):
        want = (self._current_id(), (self.selected_row() or {}).get("key"))
        if full:
            self.loader.reset()
        else:
            self.loader.refresh()
        self.load()
        if not keep:
            self.right_top = 0
            self.right_sel = self._first_right(0) if self.focus == "right" else 0
        self._restore = want
        self._apply_restore()

    def sort_kind(self):
        """The kind of table in the right pane (SORT_COLUMNS), or None for a fixed order."""
        it = self.current()
        if it is None:
            return None
        if it["kind"] == "tool":
            return "disk" if it["tool"] == "disk" else "switches"
        inv = self.inventory()[0] if self.place() is not None else None
        if inv is None:
            return None
        return "inventory" if self.query else level_kind(node_at(inv.nodes,
                                                                 self.inv_path())[0])

    def _sort_key(self, kind):
        """Where the order of the table shown is kept: kind, or a level of its own."""
        if kind != "inventory" or self.query:
            return kind
        inv = self.inventory()[0] if self.place() is not None else None
        node = node_at(inv.nodes, self.inv_path())[0] if inv is not None else None
        if node is not None and any(n.source for n in node.children):
            return level_sort_key(node)
        return kind

    def table_sort(self, kind):
        """(column, descending) of the table shown."""
        key = self._sort_key(kind)
        return self.sorts[kind] if key == kind else self.sorts.get(key, SOURCE_ORDER)

    def sort_columns(self, kind):
        """The columns s steps through."""
        cols = [c for c, _ in SORT_COLUMNS[kind]]
        rw = getattr(self, "_right_w", None)
        if rw:
            shown = {c for _, _, c in self.header_spans(rw)}
            if kind == "switches":
                shown.add("order")   # s comes back to the suggested order
            if shown:
                cols = [c for c in cols if c in shown] or cols
        return cols

    def _cycle_sort(self, flip=False):
        """s: sort by the next column (numbers most first, words a to z)."""
        kind = self.sort_kind()
        if kind is None:
            self.status = ("these two parts keep their order; go into one to sort it"
                           if self.place() is not None else "nothing to sort here")
            return
        col, desc = self.table_sort(kind)
        if flip:
            self.set_table_sort(kind, (col, not desc))
            return
        cols = self.sort_columns(kind)
        nxt = cols[(cols.index(col) + 1) % len(cols)] if col in cols else cols[0]
        self.set_table_sort(kind, (nxt, (kind, nxt) in SORT_NUMERIC))

    def set_table_sort(self, kind, order):
        """Sort tables of kind by order (column, descending), remembered in ui_prefs."""
        row = self.selected_row()
        key = self._sort_key(kind)
        self.sorts[key] = order
        if key != kind:   # this level only, until cck quits
            if row is not None and row.get("sel") and row.get("key") is not None:
                self.right_rows(getattr(self, "_right_w", None) or 80)
            self.status = self.sort_status(kind)
            return
        prefs = sources.ui_prefs()
        saved = prefs.get("sorts") if isinstance(prefs.get("sorts"), dict) else {}
        saved[kind] = [order[0], "desc" if order[1] else "asc"]
        prefs["sorts"] = saved
        prefs.pop("disk_sort", None)
        prefs.pop("sort", None)
        sources.save_ui_prefs(prefs)
        if row is not None and row.get("sel") and row.get("key") is not None:
            self.right_rows(getattr(self, "_right_w", None) or 80)
        self.status = self.sort_status(kind)

    def sort_status(self, kind):
        """'sorted by state, a to z (s next column, S reverses)' and what stays apart."""
        col, desc = self.table_sort(kind)
        text = "sorted by %s, %s" % (sort_word(kind, col), sort_order_words(kind, col, desc))
        if kind == "results":
            text += "; still in context first, then compacted away"
        elif kind == "inventory" and not self.inv_path() and not self.query:
            text += "; Needs attention stays on top"
        hint = " (s next column, S reverses)"
        return text + hint if dwidth(text + hint) <= 76 else text

    def slow_key(self, key):
        """True if key starts something slow (the UI shows "working...")."""
        attr = self._asking()
        if attr == "profile_plan":
            return key in ("y", "c")   # saves the profile (y also writes settings)
        if attr is not None:   # batch_scope and measure only show or start something
            return key == "y" and attr in ("delete_plan", "batch_plan")
        return self.overlay is None and key in ("e", "o")

    def _scope(self, d):
        """Where o switches a plugin in d: user settings in ~, else local settings."""
        return "user" if self._is_home(d) else "local"

    def toggle_choices(self, st, on, d):
        """[{key, scope, label, path, note}] for turning st on (or off) in d."""
        home = self._is_home(d)
        here = short_path(d, self.home)
        user = ("user", "In every directory",
                short_path(os.path.join(sources.claude_dir(), "settings.json"), self.home))
        dot = here.rstrip("/") + "/.claude/"
        choices = [user, ("local", "Only when Claude Code runs in ~", dot + "settings.local.json")
                   ] if home else [
            ("local", "Only in %s, just for you" % here, dot + "settings.local.json"),
            ("project", "Only in %s, for everyone using this repo" % here, dot + "settings.json"),
            user]
        order = ["user", "project", "local"]   # later layers win
        values = {r.layer: r.value for r in st.layers}
        out = []
        for i, (scope, label, path) in enumerate(choices, 1):
            block = [x for x in order[order.index(scope) + 1:]
                     if not (home and x == "project") and isinstance(values.get(x), bool)
                     and values.get(x) != on]
            note = "but %s settings still turn it %s here" % (
                block[-1], "off" if on else "on") if block else ""
            out.append({"key": str(i), "scope": scope, "label": label, "path": path,
                        "note": note})
        return out

    def toggle_hint(self, st):
        """What o does to st where you are looking, for the keys line."""
        p = st.plugin
        current = st.configured if p.installed is False else st.effective
        if current is UNKNOWN or current is None and p.installed is False:
            return "on/off"
        d = self.current_dir()
        scope = self._scope(d)
        choice = next((c for c in self.toggle_choices(st, not current, d)
                       if c["scope"] == scope), None)
        if choice is None:
            return "on/off"
        if choice["note"]:
            return "overridden here"
        return "%s %s" % ("off" if current else "on",
                          "everywhere" if scope == "user" else "here only")

    @staticmethod
    def _why_no_plugin_switch(st):
        """Why o does not switch plugin st (status text)."""
        p = st.plugin
        if not invmod._togglable(st) and st.mark is not UNKNOWN:
            return ("%s cannot be turned on or off by cck: it is built in or comes from "
                    "your claude.ai account" % p.name)
        if p.installed is False and st.configured is not UNKNOWN:
            return "%s is not installed; install it first (/plugin in Claude Code)" % p.name
        return "%s: its state is unknown, so cck does not change it" % p.name

    def _plugin_key(self, ask):
        """o / O in the right pane: the marks, else the selected row; O asks where
        plugins go."""
        if self.place() is not None and self._marks():
            return self._ask_pairs(self._marked_pairs(), ask_scope=ask)
        row = self.selected_row()
        n = row["node"] if row is not None and row["kind"] == "node" else None
        if n is None:
            self.status = "select a row in the right pane to turn it on or off"
        elif node_switch(n) is not None:
            self._ask_pairs([(n, not node_switch(n))], ask)
        elif switchable_count(n):
            self._ask_pairs(group_targets(n), ask)
        else:
            self.status = self._why_no_switch(n)
        return None

    def _ask_where(self, title, head, choices, tail):
        """The overlay of O's "where?" question: head, the choices, tail."""
        self.overlay = (title, [head, ""] + toggle_choice_lines(choices) + [""] + tail + [
            "", "%s choose, any other key cancels." % "/".join(c["key"] for c in choices)])

    def _update_target(self, n):
        """The PluginState that u on node n updates: a plugin row, or a skill's plugin."""
        if n is None:
            return None
        if isinstance(n.target, PluginState):
            return n.target
        pid = getattr(n.target, "plugin_id", None)
        inv = self.inventory()[0]
        for x in getattr(inv, "plugins", None) or []:
            if isinstance(x.target, PluginState) and x.target.plugin.id == pid:
                return x.target
        return None

    def _update_key(self):
        """u: update the selected plugin (or a skill's plugin) after y."""
        if self._update is not None:
            self.status = "%s is still being updated" % self._update[1]
            return
        row = self.selected_row() if self.focus == "right" else None
        n = row["node"] if row is not None and row["kind"] == "node" else None
        st = self._update_target(n)
        if st is None:
            self.status = "u updates a plugin: select a plugin, or a skill of one, on the right"
            return
        p = st.plugin
        steps = resolve.account_update_steps(p)
        if steps:
            self.overlay = ("update " + p.name, self._account_update_lines(p, steps))
            return
        if p.builtin or p.synced or not p.marketplace or p.installed is False:
            self.status = "%s %s: cck cannot update it" % (p.name, (
                "is built in" if p.builtin else "is not loaded (%s is)" % p.shadowed_by if p.synced
                else "is not installed" if p.installed is False else "has no marketplace"))
            return
        cur = p.version if isinstance(p.version, str) else "unknown"
        if p.latest_status == LATEST_OUTDATED and isinstance(p.latest, str):
            seen = "the local copy of its catalog has %s." % p.latest
        else:
            seen = ("the local copy of its catalog has no newer one, but it may be old; "
                    "cck refreshes it first.")
        lines = ["Update %s?" % p.id, ""]
        lines += wrap("Installed: %s; %s" % (cur, seen), 70) + [""]
        lines += wrap("cck runs `claude plugin marketplace update %s` (downloads the newest "
                      "catalog), then `claude plugin update %s`. Running sessions keep the "
                      "old version until they restart (R on one)." % (p.marketplace, p.id), 70)
        lines += ["", "y update   any other key: cancel"]
        self.overlay = ("update " + p.name, lines)
        self.update_plan = {"id": p.id, "marketplace": p.marketplace,
                            "scope": p.scope if p.scope in sources.TOGGLE_SCOPES else None,
                            "dir": self.current_dir()}

    @staticmethod
    def _account_update_lines(p, steps):
        """What u shows for a synced plugin: cck cannot update it, the user can."""
        lines = ["Update %s" % p.name, ""]
        lines += wrap(resolve.account_update_text(p).split(" To update:")[0], 70)
        lines += wrap("It is synced from your claude.ai account, which cck never changes.", 70)
        for i, step in enumerate(steps, 1):
            lines += [""] + wrap("%d. %s" % (i, step), 70)
        return lines

    def _start_update(self, plan):
        """Run the update of plan in the background; poll reports it."""
        import threading
        result = []

        def work():
            try:
                result.append(sources.update_plugin(plan["id"], plan["marketplace"],
                                                    plan["scope"], plan["dir"]))
            except Exception as e:   # never lose the answer
                result.append((False, str(e)))
        t = threading.Thread(target=work, daemon=True)
        self._update = (t, plan["id"], result)
        t.start()
        self.status = "updating %s in the background…" % plan["id"]

    def _update_done(self):
        """Report a finished u, and show the plugins as they are now."""
        if self._update is None or self._update[0].is_alive():
            return
        _, pid, result = self._update
        self._update = None
        ok, msg = result[0] if result else (False, "no result")
        self.status = ("updated %s (%s): restart sessions to use it" % (pid, msg) if ok
                       else "%s not updated: %s" % (pid, msg))
        self._refreshed()

    def _refreshed(self, memo=True):
        """Show a change cck just wrote (it is not news to the next poll)."""
        if memo:
            sources.reset_memo()
        self.refresh()
        self._fp = self.fingerprint()

    def _running_here(self, d):
        """The running sessions started in exactly folder d (the setting is per folder)."""
        if not isinstance(self.sessions, list):
            return []
        real = os.path.realpath(d)
        return [x for x in self.sessions if x.cwd and os.path.realpath(x.cwd) == real]

    def _running_text(self, d):
        """': name, name' of the sessions running in d, or ''."""
        running = self._running_here(d)
        return ": " + ", ".join(resolve.session_display(x) for x in running) if running else ""

    def _why_no_switch(self, n):
        """Why o (and v) does nothing on node n (status text)."""
        if isinstance(n.target, PluginState):
            if "o" in n.actions:
                return self._why_no_plugin_switch(n.target)
            return ("%s cannot be turned on or off by cck: %s" % (
                n.name, "its settings could not be read" if n.target.mark is UNKNOWN else
                "it is built in or comes from your claude.ai account"))
        if n.kind == "server":
            if n.target is None or resolve.mcp_switch_name(n.target) is None \
                    or "o" not in n.actions:
                return ("%s is not one of this folder's MCP servers in ~/.claude.json or "
                        "the settings, so cck cannot turn it on or off" % n.name)
            return ("%s: whether it is on or off here could not be read from "
                    "~/.claude.json, so cck does not change it" % n.name)
        if n.kind == "tool" and n.group == "mcp":
            return "o turns a whole MCP server on or off: go back (left) and select the server"
        why = n.kind == "skill" and resolve.skill_switch_blocker(
            n.ref if isinstance(n.ref, Skill) else n.target)
        return "%s %s" % (n.name, why or "has no on/off (no %s / %s mark)" % (
            SWITCH_ON, SWITCH_OFF))

    def _marks(self):
        """The node keys marked with space for the left item shown (a frozenset)."""
        place = self._current_id()
        if place not in self.marks:
            self.marks = {place: set()}
        stored = self.marks[place]
        inv = self.inventory()[0] if stored else None
        if inv is None:
            return frozenset(stored)
        memo = self._marks_memo
        if memo is None or memo[0] is not inv or memo[1] != stored:
            by = {n.key: n for n in _walk_nodes(inv.nodes)}
            nodes = [by[k] for k in sorted(stored)
                     if k in by and node_switch(by[k]) is not None]
            dropped = len(stored) - len(nodes)
            if dropped:
                stored.intersection_update(n.key for n in nodes)
                self._marks_dropped += dropped
                self.status = "%s dropped (changed)" % _plural(dropped, "mark")
            memo = self._marks_memo = (inv, frozenset(stored), nodes)
        return memo[1]

    def _mark(self):
        """space (or v): mark or unmark the selected row."""
        row = self.selected_row() if self.focus == "right" else None
        if self.place() is None or row is None or row["kind"] != "node":
            self.status = "space marks rows in the right pane of a project or session"
            return
        keys = self._mark_keys(row["node"])
        if not keys:
            self.status = self._why_no_switch(row["node"])
            return
        marks = self._marks()
        stored = self.marks[self._current_id()]
        if keys <= marks:
            stored -= keys
        else:
            stored |= keys
        self.status = self._marks_status()
        dropped, self._marks_dropped = self._marks_dropped, 0
        if dropped:
            self.status = "%s dropped (changed); %s" % (_plural(dropped, "mark"),
                                                       self.status)

    @staticmethod
    def _mark_keys(n):
        """The node keys space marks on node n."""
        if n is None:
            return frozenset()
        if node_switch(n) is not None:
            return frozenset((n.key,))
        return frozenset(c.key for c in switchable_below(n))

    def _marked_pairs(self):
        """[(node, on)]: every marked row flips."""
        if not self._marks() or self.inventory()[0] is None:
            return []
        return [(n, not node_switch(n)) for n in self._marks_memo[2]]

    def _ask_pairs(self, pairs, ask_scope=False, notes=(), scopes=None):
        """o / O on a row, the marks or a group: [(node, on)]; O asks where plugins go."""
        plugin = next(((n, on) for n, on in pairs if isinstance(n.target, PluginState)),
                      None)
        if not ask_scope or plugin is None:
            return self._ask_batch(pairs, notes=notes, scopes=scopes)
        choices = self.toggle_choices(plugin[0].target, plugin[1], self.current_dir())
        k = sum(1 for x, _ in pairs if isinstance(x.target, PluginState))
        if len(pairs) == 1:
            title = "turn %s %s" % (plugin[0].name, "on" if plugin[1] else "off")
            head = "%s: where?" % (title[0].upper() + title[1:])
        else:
            title = "switch %d" % len(pairs)
            head = "Switch %s: where?" % _plural(k, "plugin")
        tail = ["MCP servers and skills always change in this folder only."] \
            if len(pairs) > k else []
        self._ask_where(title + ": where", head, choices, tail + [
            "The next screen lists every change and asks for y."])
        self.batch_scope_plan = {"pairs": pairs, "choices": choices, "notes": notes}
        return None

    def _batch_item(self, n, on, d, scope, off_now, layers):
        """One row of a batch (a dict), or (kind, name, why) when it cannot be changed."""
        tokens = n.at_start if isinstance(n.at_start, int) else n.tokens
        it = {"name": n.name, "on": on, "tokens": tokens, "estimate": n.estimate,
              "note": "", "keys": [n.key]}
        if isinstance(n.target, PluginState):
            st = n.target
            if not sources.plugin_id_ok(st.plugin.id):
                return ("plugin", n.name, "claude plugin would refuse its id %r" %
                        st.plugin.id)
            choice = next((c for c in self.toggle_choices(st, on, d)
                           if c["scope"] == scope), None)
            if choice is None:
                return ("plugin", n.name, "cck cannot switch it with scope %s" % scope)
            it.update(kind="plugin", id=st.plugin.id, choice=choice, note=choice["note"],
                      scope=scope, where="claude plugin %s --scope %s" % (
                          "enable" if on else "disable", scope))
            return it
        if n.kind == "server":
            return switchcmd.server_item(it, n, on, off_now)
        return switchcmd.skill_item(it, n, on, d, layers)

    def _ask_batch(self, pairs, scope=None, cannot=None, undo=False, notes=(),
                   scopes=None):
        """The confirm overlay of a batch [(node, on)]; y applies all of it."""
        d = self.current_dir()
        scope = scope or self._scope(d)
        off_now = sources.disabled_mcp_servers(d) if any(
            n.kind == "server" for n, _ in pairs) else set()
        layers = sources.read_settings_layers(d) if any(
            on and isinstance(n.target, Skill) for n, on in pairs) else None
        items, cannot, seen = [], list(cannot or []), {}
        for n, on in pairs:
            sid = switch_id(n)
            if sid in seen:   # the same switch marked twice: once, keep both keys
                seen[sid]["keys"].append(n.key)
                continue
            it = self._batch_item(n, on, d, (scopes or {}).get(n.key, scope), off_now,
                                  layers)
            if isinstance(it, tuple):
                cannot.append(it)
                continue
            it["sid"] = sid
            seen[sid] = it
            items.append(it)
        items.sort(key=batch_sort_key)
        if not items and not cannot:
            self.status = "nothing to switch (the marked rows are gone)"
            return
        lines = ["Undo the last batch: switch it back.", ""] if undo else []
        width = getattr(self, "_screen_w", 80) - 4
        lost = switchcmd.loss_notice(items)   # above the list: seen without scrolling
        lines += set_apart(lost, width) + [""] if lost else []
        lines += batch_lines(items, cannot, short_path(d, self.home), width)
        if not items:
            self.overlay = ("cannot switch", lines + ["", CLOSE_TEXT])
            return
        for note in list(notes) + shared_write_notes(d, {it["kind"] for it in items},
                                                     self.home):
            lines += [""] + wrap(note, width)
        lines += [""] + wrap("Running sessions here keep the old setting until restarted%s."
                             % self._running_text(d), width)
        servers = [it for it in items if it["kind"] == "mcp"]
        if servers and self._running_here(d):
            lines += wrap("Restart them after this: until then one of them might write its "
                          "old MCP setting back to ~/.claude.json and undo the change (not "
                          "tested).", width)
        for it in servers:
            if it["connector"] and not it["on"]:
                lines += [""] + mcp_account_steps(it["name"])
        if any(it["kind"] != "plugin" for it in items):
            lines.append("Backup first: ~/.cache/cck/backup/")
        lines += ["", "y apply   j/k scroll   any other key cancels."]
        verbs = {it["on"] for it in items}
        title = ("turn %s %d" % ("on" if True in verbs else "off", len(items))
                 if len(verbs) == 1 else "switch %d" % len(items))
        self.overlay = (("undo: " if undo else "") + title, lines)
        self.batch_plan = {"dir": d, "items": items, "scope": scope}

    def _do_batch(self, plan):
        """Apply a batch: skills and MCP servers in one write each, then each plugin."""
        d, items = plan["dir"], plan["items"]
        place = self._current_id()
        results = {}   # id(item) -> (ok, why)
        skills = [it for it in items if it["kind"] == "skill"]
        if skills:
            res = profiles.set_skill_overrides(
                d, {it["plan"]["key"]: it["plan"]["value"] for it in skills})
            results.update((id(it), (res["ok"], self._write_failure(res))) for it in skills)
        servers = [it for it in items if it["kind"] == "mcp"]
        if servers:
            res = mcpswitch.set_disabled_many(d, {it["switch"]: not it["on"] for it in servers})
            results.update((id(it), (res["ok"], self._write_failure(res))) for it in servers)
        for it in items:
            if it["kind"] == "plugin":
                ok, msg = sources.set_plugin_enabled(it["id"], it["on"],
                                                     it["choice"]["scope"], d)
                results[id(it)] = (ok, "" if ok else msg)
        self._refreshed(memo=any(it["kind"] != "plugin" for it in items))
        failed = [it for it in items if not results[id(it)][0]]
        self.marks = {place: {k for it in failed for k in it["keys"]}}
        self._marks_dropped = 0
        here = short_path(d, self.home)
        ok = [it for it in items if results[id(it)][0]]
        self.last_batch = {"dir": d, "scope": plan.get("scope"), "items": [
            {"sid": it.get("sid"), "prev": not it["on"], "kind": it["kind"],
             "name": it["name"], "scope": it.get("scope")} for it in ok]} if ok else None
        restart = "running sessions keep the old setting until restarted%s" % (
            self._running_text(d))
        if any(it["kind"] == "mcp" for it in items) and self._running_here(d):
            restart += "; restart them: until then one might undo it (untested)"
        if any(it["kind"] == "plugin" for it in items):
            restart += " (/reload-plugins does not add or remove skills)"
        if not failed and len(items) == 1:
            it = items[0]
            where = {"user": "for every directory", "project": "in %s for everyone" % here
                     }.get(it.get("scope"), "in %s only" % here)
            self.status = "%s turned %s %s%s; o again or U undoes it; %s" % (
                it["name"], "on" if it["on"] else "off", where,
                " (%s)" % it["note"] if it["kind"] == "plugin" and it["note"] else "",
                restart)
            return
        if not failed:
            off = sum(1 for it in items if not it["on"])
            done = ", ".join(x for x in ("%d turned off" % off if off else "",
                                         "%d turned on" % (len(items) - off)
                                         if len(items) - off else "") if x)
            self.status = "%s in %s; U undoes; %s" % (done, here, restart)
            return
        lines = ["In %s:" % here, ""]
        for it in items:
            worked, why = results[id(it)]
            lines += wrap("  %s %s %s %s%s" % (
                fit("ok" if worked else "failed", 6), fit(BATCH_KIND[it["kind"]], 5),
                clean(it["name"]), "on" if it["on"] else "off", ": " + why if why else ""), 70)
        lines += [""] + wrap("What failed is still marked: o tries it again.%s" % (
            " U undoes what worked." if ok else ""), 70)
        lines += wrap(restart[0].upper() + restart[1:] + ".", 70)
        self.overlay = ("switched %d of %d" % (len(items) - len(failed), len(items)),
                        lines + ["", CLOSE_TEXT])

    def _write_failure(self, res):
        """The reason of a failed guarded write (mcpswitch / profiles result); "" when it worked."""
        if res["ok"]:
            return ""
        if res.get("changed"):
            return "%s (the file may have changed%s)" % (
                res["message"], "; backup %s" % short_path(res["backup"], self.home)
                if res.get("backup") else "")
        return "%s (nothing written)" % res["message"]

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
        keys = [r.get("key") for r in self.right_rows(80) if r["sel"]]
        i = keys.index(row["key"]) if row["key"] in keys else -1
        after = keys[i + 1] if 0 <= i < len(keys) - 1 else (keys[i - 1] if i > 0 else None)
        self.overlay = ("delete " + item.label, lines)
        self.delete_plan = {"id": item.id, "label": item.label, "after": after}

    def _remote_entry(self):
        """The measure entry of the remote-control session shown, or None."""
        u = getattr(self.inventory()[0], "usage", None)
        return (getattr(u, "remote", None) or {}).get("entry") if u is not None else None

    def _ask_measure(self):
        """m: ask before running /context in a folder cck does not measure on its own."""
        pl = self.place()
        d = pl["dir"] if pl is not None and pl.get("dir") else None
        if pl is not None and pl.get("remote") is not None and self.loader.context:
            entry = self._remote_entry()
            if self.loader.context_start(d, self._place_model(pl)) is not NOT_TRUSTED \
                    and isinstance(entry, dict) \
                    and entry.get("untrusted"):
                lines = ["Measure claude-code-remote in a folder Claude Code has not "
                         "trusted?", ""]
                lines += wrap("cck would run /context %d times in %s with only this "
                              "session's MCP config (hooks off). claude -p does not ask "
                              "whether to trust a folder, and each run connects to the "
                              "remote server of this running session."
                              % (2 * remote.RUNS, short_path(d, self.home)), 70)
                self.overlay = ("measure " + remote.label(pl["remote"], pl.get("label")),
                                lines + ["", "y measure   any other key: cancel"])
                self.measure_plan = {"dir": d, "remote": pl["remote"]}
                return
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
        self.measure_plan = {"dir": d, "model": self._place_model(pl)}

    def _ask_profile(self):
        """p in Token usage of a remote-control session."""
        pl = self.place()
        if pl is None or pl.get("remote") is None:
            self.status = "p makes a profile for a remote-control session (select one in SESSIONS)"
            return
        u = getattr(self.inventory()[0], "usage", None)
        if u is None or getattr(u, "remote", None) is None:
            self.status = "this remote-control session is still being read; p works after that"
            return
        row = self.selected_row()
        art = row is not None and row["kind"] == "node" and \
            row["node"].name == remote.ARTIFACTS_SERVER
        entry = u.remote.get("entry")
        if art:
            name = profiles.SUGGESTED_ARTIFACTS
            prof = profiles.suggest(None, artifacts=True, tools=False)
        else:
            name = profiles.SUGGESTED
            prof = profiles.suggest(entry, pl["remote"].get("allowed")) \
                if entry is not None and "why" not in entry and entry.get("tools") else None
            if not prof:
                self.status = (
                    "claude-code-remote is still being measured; p works after that"
                    if entry is None else
                    "nothing to suggest: claude-code-remote is " + entry["why"]
                    if "why" in entry else
                    "claude-code-remote was not measured (e says why), so there is nothing "
                    "to suggest; p on claude-artifacts offers its deny"
                    if not entry.get("tools") else
                    resolve.nothing_to_deny_text(entry, pl["remote"].get("allowed")))
                return
        d = pl["dir"]
        plan = profiles.plan(d, prof)
        here = short_path(d, self.home)
        lost = remote.rule_loss_lines(prof["permissions"]["deny"])
        lines = set_apart(lost, 70) + [""] if lost else []
        left_out = "" if art else resolve.kept_text(entry, pl["remote"].get("allowed"))
        lines += wrap(left_out, 70) + [""] if left_out else []
        lines += ["Profile %s (saved as %s):" % (name, short_path(
            profiles.profile_path(name), self.home))]
        lines += ["  " + x for x in json.dumps(prof, indent=2).splitlines()] + [""]
        if profiles.differs(name, prof):
            lines += set_apart([
                "A different profile %s is saved already: y or c replaces it (a copy of "
                "the old one goes to ~/.cache/cck/backup/ first)." % name], 70) + [""]
        if art:
            lines += set_apart([
                "With this deny, sessions started here can no longer publish artifacts "
                "(claude-artifacts is turned off for them)."], 70) + [""]
        if plan["error"]:
            lines += wrap("y is not offered: " + plan["error"], 70)
        else:
            lines += wrap("y merges it into %s:" % short_path(plan["path"], self.home), 70)
            for note in shared_write_notes(d, {"skill"}, self.home):
                lines += wrap(note, 70)
            lines += ["  " + x for x in plan["lines"]] or ["  nothing: it is already there"]
            lines += wrap("Other keys stay as they are. Backup first: ~/.cache/cck/backup/. "
                          "Running sessions keep their tools until they restart; a new "
                          "remote-control session started in %s reads it." % here, 70)
            if not plan["exists"] and sources.context_trust(d)["trusted_by"] is None:
                lines += wrap("This creates the file: after that cck measures %s on its "
                              "own only once Claude Code trusts the folder." % here, 70)
        lines += [""] + wrap("c saves the profile only and shows the command instead:", 70)
        lines += ["  " + profiles.command_line(name, self.home)]
        lines += wrap(remote.SETTINGS_WARNING, 70)
        lines += ["", ("" if plan["error"] else "y write settings.local.json   ") +
                  "c save profile, show command   any other key: cancel"]
        self.overlay = ("profile " + name, lines)
        self.profile_plan = {"dir": d, "name": name, "profile": prof, "ok": not plan["error"]}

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
            lines += ["", "To start remote-control with it:", "",
                      "  " + profiles.command_line(plan["name"], self.home), ""]
            lines += wrap(remote.SETTINGS_WARNING, 70)
            lines += wrap("remote-control reads the file once, at start; keep it where "
                          "sessions cannot write.", 70)
            self.overlay = ("profile " + plan["name"], lines + ["", CLOSE_TEXT])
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
            return
        self._refreshed()
        pre = "old profile %s copied to ~/.cache/cck/backup; " % plan["name"] if old else ""
        if not res["changed"]:
            self.status = pre + "%s already has it; nothing written" % target
            return
        self.status = pre + ("written (%s%s): new sessions in %s start with it; running "
                             "ones keep their tools until they restart." % (
                                 _plural(len(res["lines"]), "change"),
                                 "; backup in ~/.cache/cck/backup" if res["backup"] else "",
                                 short_path(plan["dir"], self.home)))

    def _do_delete(self, plan):
        ok, msg = disk.delete(plan["id"])
        if not ok:
            self.status = "%s: %s" % (plan["label"], msg)
            return
        left = self._current_id()
        self._refreshed(memo=False)
        self._restore = (left, plan["after"])
        self._apply_restore()
        self.status = "%s deleted (%s)" % (plan["label"], msg)

    def _search_key(self, key):
        if key in ("up", "down", "tab", "pgup", "pgdn", "home", "end"):
            self.searching = False
            return self.handle_key(key)
        if key == "esc":
            self.query = ""
        if key in ("esc", "enter"):
            self.searching = False
        elif key == "backspace":
            self.query = self.query[:-1]
        elif len(key) == 1 and key.isprintable():
            self.query += key
        self._show()

    def _pane(self):
        """(rows, selected index) of the focused pane."""
        if self.focus == "left":
            return self.items, self.left_sel
        return self.right_rows(80), self.right_sel

    def _select(self, i):
        if self.focus == "right":
            self.right_sel = i
        elif i != self.left_sel:
            self.left_sel = i
            self.right_sel = self.right_top = 0

    def _move(self, step):
        items, i = self._pane()
        i += step
        while 0 <= i < len(items) and not items[i]["sel"]:
            i += step
        if 0 <= i < len(items):
            self._select(i)

    def _jump(self, rows, last=False):
        """Move about `rows` rows to the nearest selectable one; None: the first (last)."""
        items, cur = self._pane()
        sel = [i for i, x in enumerate(items) if x["sel"]]
        if not sel:
            return
        if rows is None:
            self._select(sel[-1] if last else sel[0])
            return
        target = max(0, min(len(items) - 1, cur + rows))
        self._select(min(sel, key=lambda j: (abs(j - target), (j < target) == (rows > 0))))

    def _first_right(self, start):
        rows = self.right_rows(80)
        return next((i for i in range(start, len(rows)) if rows[i]["sel"]), 0)

    def _show(self, key=None):
        """Scroll the right pane to the top and select the row of key, else the first."""
        rows = self.right_rows(80)
        self.right_top = 0
        self.right_sel = next((i for i, r in enumerate(rows) if key is not None
                               and r.get("key") == key and r["sel"]), self._first_right(0))

    def selected_row(self, width=80):
        rows = self.right_rows(width) if self.focus == "right" else []
        return rows[self.right_sel] if 0 <= self.right_sel < len(rows) else None

    def _toggle(self):
        if self.focus == "left":
            self.focus = "right"
            self.right_sel = self._first_right(0)
            return
        row = self.selected_row()
        kind = row["kind"] if row else None
        if kind == "swchoice":
            self._sw_choose(row["dir"])
        elif self._enter(row):
            pass
        elif kind in ("switch", "node"):
            self._explain()   # nothing below it: say what it is
        elif row and row.get("fold"):
            self.expanded ^= {row["key"]}

    def _enter(self, row):
        """Open a drill-down row: show a search match, or go into a node with children."""
        if row is None or row["kind"] != "node":
            return False
        if row.get("parents") is not None:   # a search match
            self._inv_go(row)
        elif row["node"].children:
            self._inv_in(row["node"])
        else:
            return False
        return True

    def _fold(self, expand):
        """right opens the selected node; left goes back."""
        if self.focus != "right":
            return
        row = self.selected_row()
        if self.place() is not None:
            if not expand:
                self._inv_out()
            else:
                self._enter(row)
        elif row is not None and row.get("fold") and expand != (row["key"] in self.expanded):
            self.expanded ^= {row["key"]}
        elif not expand and row is not None and row.get("parent"):
            rows = self.right_rows(80)
            self.right_sel = next((i for i in range(self.right_sel - 1, -1, -1)
                                   if rows[i].get("key") == row["parent"]), self.right_sel)
        elif not expand:
            self.focus = "left"

    def _inv_in(self, node):
        self.inv_path().append(node.key)
        self._show()

    def _inv_out(self):
        """left / backspace: one level up, with the node left selected."""
        path = self.inv_path()
        if self.query:
            self.query = ""
            self._show()
        elif not path:
            self.focus = "left"
        else:
            self._show(path.pop())

    def _inv_go(self, row):
        """enter on a search match: clear the search and show it."""
        n = row["node"]
        self.inv_path()[:] = [p.key for p in row["parents"]] + ([n.key] if n.children else [])
        self.query = ""
        self.searching = False
        self._show(None if n.children else n.key)

    def _fold_all(self):
        """z: open every node if any is closed, else close them all."""
        rows = self.right_rows(80)
        keys = {r["key"] for r in rows if r.get("fold") and r["kind"] != "swpick"}
        if keys <= self.expanded:
            self.expanded -= keys
        else:
            self.expanded |= keys
        sel = rows[self.right_sel] if 0 <= self.right_sel < len(rows) else None
        parents = {r.get("key"): r.get("parent") for r in rows if r.get("key")}
        want = (sel.get("key") or sel.get("parent")) if sel else None
        keys = {r.get("key"): i for i, r in enumerate(self.right_rows(80)) if r.get("key")}
        while want and want not in keys:
            want = parents.get(want)
        self.right_sel = keys[want] if want else self._first_right(0)

    def _explain(self):
        row = self.selected_row()
        it = self.current()
        kind = row["kind"] if row is not None else None
        sl = self.switch_list()[0] if kind == "switch" else None
        if kind == "disk":
            self.overlay = ("explain " + row["item"].label, disk_lines(row["item"], row["size"]))
        elif sl is not None:
            self.overlay = ("explain " + clean(row["sw"].name),
                            sw_lines(row["sw"], sl, self.home))
        elif kind in ("node", "path"):
            self._explain_node(row)
        elif row is not None or it is None:
            self.status = "select a plugin or skill in the right pane to explain"
        elif it["kind"] == "remote":
            self._explain_remote()
        elif it["kind"] == "project":
            self._explain_project(it["project"])
        elif it["kind"] == "session":
            self._explain_session(it["session"])
        else:
            text = DISK_TEXT if it["tool"] == "disk" else SWITCHES_TEXT
            self.overlay = ("explain " + dict(self.tools())[it["tool"]], [
                text, "", self.right_summary(400).strip(), "", CLOSE_TEXT])

    def _explain_node(self, row):
        """e on a row of the inventory view (or its path row)."""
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
        if n.source:
            lines.append("Source: %s." % invmod.origin_text(n))
        if n.note_warn:
            lines.append("! %s%s: that repository has commits made after this copy was "
                         "updated%s. %s" % (n.note_warn[:1].upper(), n.note_warn[1:],
                                            " (%s)" % n.updated if n.updated else "",
                                            invmod.UPDATE_HOW))
        state = n.state or (parent is not None and common_state(parent.children))
        if state:
            lines.append("State: %s." % state)
        used = "{:,}".format(n.when_used) if isinstance(n.when_used, int) and n.when_used \
            and not n.reserved else None
        deferred = "deferred tools load when Claude looks them up; not added to any total"
        if n.tokens is not None:
            lines.append("Tokens: %s%s%s%s." % (
                "~" if n.estimate else "", "{:,}".format(n.tokens),
                " in the context" if not n.reserved else "",
                ", kept free (not used, not added to its group)" if n.reserved else ""))
            if used:
                lines.append("When used: %s more (%s)." % (used, deferred))
            if n.estimate:
                lines.append("~: estimated from the length of the text (about 3 characters "
                             "a token).")
        elif used:
            lines.append("Tokens: none in the context until used; %s when used (%s)."
                         % (used, deferred))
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
            lines += ["", n.detail]
        other = next((x for _, x in invmod.walk(inv.nodes) if x.key == n.link), None) \
            if n.link and inv is not None else None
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
        if "o" in n.actions:
            lines += ["", "o turns it off or on for this folder only (asks for y)"
                      if n.kind == "server" else
                      "o turns it off or on in this folder (skillOverrides in "
                      ".claude/settings.local.json; asks for y)" if n.kind == "skill"
                      else "o turns it on or off here (asks for y; O asks where)"]
        elif switchable_count(n):
            lines += ["", "o turns off every switchable row below it (or on, when all are "
                      "off), after one confirmation; space marks them"]
        if n.kind == "group" and inv is not None and inv.notes:
            lines += ["", "About the numbers:"] + ["  " + x for x in inv.notes]
        lines += ["", "Folder: " + short_path(d, self.home)]
        if n.kind == "group" and inv is not None and inv.mode == "session":
            s = self.place()["session"]
            cur = resolve.version_behind(s.version)
            lines.append("Claude Code version: %s%s" % (
                unk(s.version, False) or s.version, "; " + resolve.VERSION_NOTE % cur if cur else ""))
            if isinstance(s.tmux, str) and s.tmux:
                lines.append("Tmux: %s (t shows more)" % clean(s.tmux))
        self.overlay = ("explain " + ("%s %s" % (word, n.name) if word else n.name),
                        lines + ["", CLOSE_TEXT])

    def _node_extra(self, n, inv, d):
        """The e page lines the old views had for this kind of row."""
        out = []
        ref, target = n.ref, n.target
        if n.kind == "server" and isinstance(target, (list, tuple)) and len(target) == 4:
            off = sources.disabled_mcp_servers(d)
            switch = resolve.mcp_switch_name(target)
            is_off = None if switch is None else UNKNOWN if off is UNKNOWN else switch in off
            out += [""] + mcp_lines(target, is_off)
        if n.kind == "server" and n.name == remote.REMOTE_SERVER:
            out += [""] + remote.server_off_lines()
        if isinstance(ref, PluginState) and plugin_facts(ref):
            out += ["", plugin_facts(ref)]
        if remote_token_row(inv, ref):
            out += [""] + token_lines(ref, inv.usage)
        elif isinstance(ref, TokenRow) and ref.detail and ref.detail != n.detail:
            out += ["", ref.detail]
        if n.kind == "group" and n.group == "system" and inv is not None \
                and self.loader.context:
            ctx = self.loader.context_start(d, self._place_model(self.place()))
            try:
                trust = sources.context_trust(d) if ctx is NOT_TRUSTED else None
            except OSError:
                trust = None
            out += [""] + ctx_overview_lines(ctx, trust, self.home)
        if isinstance(ref, tuple) and len(ref) == 4 and n.kind == "hook":
            where = "this session" if inv is not None and inv.mode == "session" \
                else "this directory's newest session"
            out += [""] + hook_lines(ref, self.home, where)
        owner = n.key.split("/", 1)[1] if n.group == "skills" and n.key.count("/") == 1 \
            else None
        layer = {"bundled": LAYER_BUNDLED}.get(owner) or (
            owner[len("dir:"):] if owner and owner.startswith("dir:") else None)
        if layer in GROUP_TEXT:
            out += ["", GROUP_TEXT[layer]]
        name = SYNCED_SKILL_PREFIX if owner == "plugin:" + SYNCED_SKILL_PREFIX else \
            ref.plugin.id if isinstance(ref, PluginState) else \
            None if n.kind != "skill" else ref.title if isinstance(ref, TreeNode) else \
            None if isinstance(ref, TokenRow) else getattr(ref, "name", None) or None
        if name is None:
            return out
        try:
            ex = self.loader.explain(name, d)
        except Exception as e:   # the rest of the page still shows
            return out + ["", "Settings: could not be read (%s)." % e]
        status = skill_status_text(ref, ex.summary) if isinstance(ref, Skill) else ""
        out += (["", status] if status else []) + ["", ex.summary, ""]
        return out + layer_lines(ex.layers, lambda p: short_path(p, self.home))

    def _explain_remote(self):
        """e on a remote-control session in the left pane."""
        pl = self.place()
        inv = self.inventory()[0]
        label = remote.label(pl["remote"], pl.get("label"))
        lines = [INV_TEXT, "", "Shown: %s in %s." % (label, short_path(pl["dir"], self.home)),
                 ""] + remote_off_page(pl["remote"].get("pid"), pl["dir"]) + (
                     inv.notes if inv is not None else [])
        self.overlay = ("explain " + label, lines + [""] + remote_help_lines() + ["", CLOSE_TEXT])

    def _tmux(self):
        it = self.current()
        if it is None or it["kind"] != "session":
            self.status = "select a session in the left pane first"
            return
        s = it["session"]
        err = remote.go_to_pane(s.tmux)
        if err is None:
            self.status = "went to tmux pane of %s" % resolve.session_display(s)
            return
        if isinstance(err, list):   # cck is not in tmux: run() attaches in its terminal
            self.foreground = err
            self.status = "back from the tmux pane of %s" % resolve.session_display(s)
            return
        fields = [("kind", s.kind), ("state", s.state), ("waiting", s.waiting_for),
                  ("tmux", s.tmux), ("pid", s.pid), ("procStart", s.proc_start),
                  ("version", s.version)]
        lines = ["session   %s" % resolve.session_display(s)]
        lines += ["%-9s %s" % (k, unk(v, short=False) or str(v)) for k, v in fields]
        lines += ["cwd       %s" % short_path(s.cwd, self.home), "",
                  "t cannot go to its pane: %s." % err, "", CLOSE_TEXT]
        self.overlay = ("tmux info", lines)

    def detail_lines(self, width, n):
        """n lines about the selection."""
        self._why_from = n
        self._panel_roles = None
        panel = self.panel(width)
        if panel is None:
            return [self.detail_text(width)][:n] + [""] * (n - 1)
        if len(panel) > n >= 3 and panel[-1][1] == "marked":   # the marks line stays
            panel = panel[:n - 1] + panel[-1:]
        panel = panel[:n]
        self._panel_roles = [role for _, role in panel]
        return [t for t, _ in panel] + [""] * (n - len(panel))

    def panel(self, width):
        """[(text, role)] of the bottom panel of the selection (help: Left pane), or None;
        with marks, its last line names them."""
        panel = self._panel(width)
        line = self.marks_line(width) if panel is not None else ""
        return panel + [(line, "marked")] if line else panel

    def marks_line(self, width):
        """'2 marked: context7, local-db; o switches them, esc unmarks', or ''."""
        names = self._marked_names()
        return marks_text(names, width) if names else ""

    def _marked_names(self):
        """The names of the marked rows o switches (Switches or the drill-down shown)."""
        it = self.current()
        if it is None:
            return []
        if it["kind"] == "tool":
            return [clean(sw.name) for sw in self._sw_marked()] \
                if it["tool"] == "switches" else []
        if self.place() is None or not self._marks() or self.inventory()[0] is None:
            return []
        return [clean(n.name) for n in self._marks_memo[2]]

    def _marks_status(self, pre=""):
        """The status after a mark changes: pre, then the named marks or 'no marks'."""
        names = self._marked_names()
        room = getattr(self, "_screen_w", 100) - 3 - dwidth(pre)
        return pre + (marks_text(names, room) if names else "no marks")

    def _panel(self, width):
        it = self.current()
        if self.status or it is None:
            return None
        row = self.selected_row(width)
        kind = row["kind"] if row is not None else None
        if it["kind"] == "tool":
            sl = self.switch_list()[0] if kind == "switch" else None
            if sl is not None:
                return sw_panel(row["sw"], sl, width, bool(row.get("marked")))
            if kind == "disk":
                return disk_panel(row["item"], row["size"], width, self.home)
            return self.tool_panel(width)
        if kind == "node":
            return self._node_panel(row, width)
        if it["kind"] == "project":
            return self.project_panel(width)
        if it["kind"] == "remote":
            pl = self.place()
            return remote_panel(getattr(self.inventory()[0], "usage", None), pl["remote"],
                                pl["dir"], pl.get("label"), width, self.home)
        return session_panel(it["session"], self.current_detail(), self.home,
                             width, loading=self.details is None,
                             remote_sess=it.get("remote"))

    def _node_panel(self, row, width):
        """The bottom panel of a row of the drill-down."""
        n = row["node"]
        marked = "marked" if row.get("marked") else \
            "%d marked below" % row["below"] if row.get("below") else ""
        return node_panel(n, self._inv_parent(row), width, self.inventory()[0], self.home,
                          self._node_off(n) if n.kind == "server" else None, marked)

    def tool_panel(self, width):
        """The bottom panel of the selected TOOLS item."""
        if self._tool() == "disk":
            return disk_tool_panel(*self.disk_items(), width)
        return switches_tool_panel(*self.switch_list(), width)

    @staticmethod
    def _nav_keys(enter=None, sort=True):
        """The keys line's start: move, enter (a (key, what) pair), back, explain, sort."""
        return [("j/k", "move")] + ([enter] if enter else []) + [
            ("←", "back"), ("e", "explain")] + ([("s/S", "sort")] if sort else [])

    def _search_keys(self, marked=False):
        """The keys line's search part: / and what esc does."""
        if marked:
            return [("/", "search"), ("esc", "unmark")]
        return [("/", "search")] + ([("esc", "clear")] if self.query else [])

    def keys_text(self, width):
        """The keys that do something for the current selection."""
        self._key_spots = []
        if self.searching:
            text = _pick(width, SEARCH_KEYS_LINE, SEARCH_KEYS_LINE_SHORT)
            self._key_spots = [(m.start() + 2, m.end() + 2, None, len(m.group()))
                               for m in re.finditer(r"\b(enter|esc|backspace)\b", text)]
            return text
        it = self.current()
        if self.focus == "left":
            pairs = [("j/k", "move"), ("enter/→", "open"), ("/", "search")]
            if it is not None and it["kind"] == "session":
                pairs.append(("t", "go to pane"))
            if self._needs_measure():
                pairs.append(("m", "measure"))
        elif self.place() is not None:
            pairs = self._inv_keys()
        elif self._tool() == "switches":
            pairs = self._sw_keys()
        else:
            row = self.selected_row()
            pairs = self._nav_keys(("enter", "fold") if row is not None and row.get("fold")
                                   else None)
            if row is not None and row["kind"] == "disk":
                pairs.append(("x", "delete"))
            if self._tool() != "disk":
                pairs.append(("z", "fold all"))
            pairs += self._search_keys()
        on_session = it is not None and it["kind"] == "session"
        if self.focus == "left" and self._restart_needed():
            pairs.append(("A", "restart all !"))
        pairs += [("tab", "pane"), ("r", "reload"),
                  ("R", "restart session" if on_session else "restart"), ("?", "help"),
                  ("q", "quit")]
        if self.code_changed and not on_session:   # first, and never dropped
            pairs = [("R", "restart: cck updated")] + [p for p in pairs if p[0] != "R"]
        if dwidth(" ".join("%s %s" % p for p in pairs)) > width:   # A goes first (? lists it)
            pairs = [p for p in pairs if p[0] != "A"]
        if dwidth(" ".join("%s %s" % p for p in pairs)) > width:
            trial = [p for p in pairs if p[0] not in ("tab", "j/k", "R")
                     or p == ("R", "restart: cck updated")]
            if dwidth(" ".join("%s %s" % p for p in trial)) <= width:
                pairs = trial
            else:
                pairs = [("o", "on/off") if k == "o" and not w.startswith("apply")
                         else (k, w) for k, w in pairs]
        text = keys_line(pairs, width, self._key_spots)
        self._key_spots = [(a + 2, b + 2, k, n) for a, b, k, n in self._key_spots]   # "│ "
        return text

    @staticmethod
    def _place_model(pl):
        """The model a session place's /context runs with (its last reply's), else None."""
        s = pl.get("session") if pl is not None and pl.get("mode") == "session" else None
        return sources.session_model(s.transcript) if s is not None and s.transcript \
            else None

    def _needs_measure(self):
        """True when m has something to measure for the place shown."""
        pl = self.place()
        if pl is None or not pl.get("dir") or not self.loader.context:
            return False
        try:
            if self.loader.context_start(pl["dir"], self._place_model(pl)) is NOT_TRUSTED:
                return True
            entry = self._remote_entry() if pl.get("remote") is not None else None
        except Exception:
            return False
        return isinstance(entry, dict) and bool(entry.get("untrusted"))

    def _node_off(self, n):
        """True / False: the MCP server of node n is off / on for the folder shown."""
        row = n.target
        switch = resolve.mcp_switch_name(row) if isinstance(row, (list, tuple)) else None
        if switch is None:
            return None
        off = sources.disabled_mcp_servers(self.current_dir())
        return None if off is UNKNOWN else switch in off

    def _sw_keys(self):
        """The keys line of Switches (right pane focused)."""
        row = self.selected_row()
        sw = row.get("sw") if row is not None else None
        kind = row["kind"] if row is not None else None
        pairs = self._nav_keys(("enter", {"swpick": "choose", "swfree": "fold",
                                          "swchoice": "show it"}[kind])
                               if kind in ("swpick", "swfree", "swchoice") else None)
        marked = self._sw_marked()
        on = sw.on if sw is not None else None
        if marked:
            pairs.append(("o", "apply %d marked" % len(marked)))
        elif on is not None:
            pairs.append(("o", "off here" if on else "on here"))
        if on is not None:
            keys = self.marks.get(self._current_id()) or set()
            pairs.append(("space", "unmark" if sw.node.key in keys else "mark"))
        pairs.append(("u", "mark suggested"))
        if self.last_batch:
            pairs.append(("U", "undo"))
        return pairs + self._search_keys(bool(marked))

    def _inv_keys(self):
        """The keys line of the inventory view (right pane focused)."""
        row = self.selected_row()
        n = row["node"] if row is not None and row["kind"] == "node" else None
        pairs = self._nav_keys(("enter/→", "open") if n is not None and (
            n.children or row.get("parents") is not None) else None,
            self.sort_kind() is not None)
        marks = self._marks()
        on = node_switch(n)
        if marks:
            pairs.append(("o", "apply %d marked" % len(marks)))
        elif on is not None and n.kind in ("server", "skill"):
            pairs.append(("o", "off here" if on else "on here"))
        elif on is not None and isinstance(n.target, PluginState):
            pairs.append(("o", self.toggle_hint(n.target)))
        elif n is not None and switchable_count(n):
            targets = group_targets(n)
            pairs.append(("o", "%s %d" % ("on" if targets[0][1] else "off", len(targets))))
        keys = self._mark_keys(n)
        if keys:
            pairs.append(("space", "unmark" if keys <= marks else "mark"))
        st = n.target if n is not None and isinstance(n.target, PluginState) else None
        if st is not None and st.plugin.latest_status == LATEST_OUTDATED:
            pairs.append(("u", "update"))
        if self._needs_measure():
            pairs.append(("m", "measure"))
        if n is not None and isinstance(n.ref, TokenRow) and n.ref.by_remote \
                and n.ref.item != resolve.REMOTE_PROMPT:
            pairs.append(("p", "profile"))
        if self.place()["mode"] == "session":
            pairs.append(("t", "go to pane"))
        return pairs + self._search_keys(bool(marks))

    def detail_text(self, width):
        """The bottom panel as one line of text (a status message, else the panel's lines)."""
        if self.status:
            return self.status
        panel = self.panel(width)
        return " ".join(t for t, _ in panel) if panel else ""

    def _explain_session(self, s):
        """The e page of a session in the left pane: what its panel leaves out."""
        detail = self.current_detail()
        cur = resolve.version_behind(s.version)
        lines = ["%s: %s, %s." % (resolve.session_display(s), unk(s.kind, False) or s.kind,
                                  unk(s.state, False) or s.state), "",
                 "Folder: %s" % short_path(s.cwd, self.home),
                 "Claude Code version: %s%s." % (unk(s.version, False) or s.version, (
                     "; " + resolve.VERSION_NOTE % cur)
                     if cur else ""), ""]
        p = s.pending
        if self.details is None:
            lines.append("The skill diff is still being made.")
        elif not isinstance(p, dict):
            lines.append("What a restart would change is unknown: the skill diff could "
                         "not be made.")
        else:
            add, drop = p.get(DIFF_ADD) or 0, p.get(DIFF_REMOVE) or 0
            lines.append("A restart of the session %s: the settings changed since it "
                         "started." % restart_words(add, drop, agents=s.pending_agents)[
                             len("restart "):] if add or drop else
                         "No restart needed: a restart would not add or drop skills.")
            lines.append(RELOAD_NOTE_TEXT % reload_note(s) if reload_note(s) else
                         "/reload-plugins does not add or remove skills in a running "
                         "session; only a restart does.")
            q = p.get(DIFF_UNEXPLAINED)
            if q:
                lines.append("%s: loaded, but cck found no plugin, skill folder or Claude "
                             "Code version that has %s (a restart does not change that)."
                             % (unknown_source_words(q, long=True), "it" if q == 1 else "them"))
        nc = not_compared_text(detail, s.version)
        if nc:
            lines.append(nc[:1].upper() + nc[1:])
        if self.details is not None and detail is not None:
            lines += [clean(x) for x in resolve.plugin_loads_lines(detail)]
        off = remote_off_page(s.pid, s.cwd)
        lines += [""] + off[:-1] if off else []
        lines += ["", mcp_text(detail) if self.details is not None else "MCP: loading…",
                  "Tmux: %s (t shows more)." % (unk(s.tmux, False) or s.tmux), "",
                  "Select a row in the right pane; e there explains it.", "", CLOSE_TEXT]
        self.overlay = ("explain session " + resolve.session_display(s), lines)

    def _project_data(self, p):
        """(sessions here, badge, missing plugin names, plugins with an update, overview)."""
        here = os.path.realpath(p.path)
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
                             [(resolve.session_display(it["session"]), bool(it.get("attention")))
                              for it in sessions], badge, missing, len(updates or []), width)

    def _explain_project(self, p):
        """The e page of a project in the left pane: what the panel leaves out."""
        sessions, badge, missing, updates, ov = self._project_data(p)
        path = short_path(p.path, self.home)
        home = self._is_home(p.path)
        if not p.exists:
            lines = ["%s: this folder no longer exists; Claude Code still has data "
                     "for it (Disk usage lists it)." % path]
        elif home:
            lines = ["%s: home. Its project settings file is the user settings file, so a "
                     "plugin is on or off for every directory here (no 'on here' / 'off "
                     "here')." % path]
        else:
            lines = ["%s: a project. Its project settings (.claude/settings.json, for "
                     "everyone using the repo) and local settings (.claude/settings."
                     "local.json, only you) can turn a plugin on or off in this "
                     "directory only." % path]
        diff = "; ".join(x["phrase"] for x in badge_lines(badge))
        lines += ["", "A settings file here cannot be read, so which plugins are on is "
                  "unknown." if badge == "settings unk" else
                  "Local settings (~/.claude/settings.local.json) differ from user "
                  "settings: %s." % diff if diff and home else
                  "Project or local settings differ from user settings in this "
                  "directory only: %s." % diff if diff else
                  "Plugins here follow user settings."]
        if missing:
            lines.append("Named in enabledPlugins but not installed: %s." % ", ".join(missing))
        if updates:
            lines.append("Updates known on this machine: %s." % ", ".join(
                "%s %s -> %s" % (st.plugin.name, st.plugin.version,
                                 unk(st.plugin.latest, False) or st.plugin.latest)
                for st in updates))
        if ov is not None:
            lines.append("Plugins: %s." % ov.summary.replace(
                " (home: project settings = user settings)", ""))
        if sessions:
            lines += ["", "Sessions here:"]
            for s in (it["session"] for it in sessions):
                facts = [f for f in session_facts(s, self.home, loading=self.details is None)
                         if not f.startswith("folder ")]
                lines.append("  %s (%s): %s" % (resolve.session_display(s), unk(s.state, False)
                                                or s.state, "; ".join(facts) or "nothing pending"))
        lines += ["", "enter opens the plugin list; e on a row explains it.", "", CLOSE_TEXT]
        self.overlay = ("explain " + path, lines)

    def session_hits(self):
        """The sessions whose name, id or directory match the search query (every word)."""
        if not self.query or not isinstance(self.sessions, list):
            return []
        terms = resolve.query_terms(self.query)
        return [s for s in self.sessions
                if resolve.matches(terms, resolve.session_display(s), s.session_id, s.cwd or "")]

    def _is_home(self, d):
        return os.path.realpath(d) == os.path.realpath(self.home)

    def right_title(self, width):
        it = self.current()
        if it is None:
            return ""
        search = "/ search: %s%s" % (self.query, "_" if self.searching else "") \
            if self.searching or self.query else "/ search"
        title = None
        if it["kind"] == "tool" and it["tool"] == "disk":
            title = "Disk usage"
        elif it["kind"] == "tool":
            marked = self._sw_marked_text()
            title = "Switches" + (" · " + marked if marked else "")
            if marked and dwidth(title) + 10 > width:
                title = marked
        sw = min(dwidth(search), max(0, width - 12 if self.searching else width // 2))
        if self.query and dwidth(search) > sw:
            search = _tail_fit("/ search: …", self.query + ("_" if self.searching else ""),
                               sw)
        search = fit(search, sw)
        if title is not None:
            return fit(" " + fit(title, width - sw - 2).rstrip(), width - sw) + search
        marks = self._marks()
        if marks and dwidth(search) + 12 < width // 2:
            search = "%d marked · %s" % (len(marks), search)
        pl = self.place()
        mode = "session-remote" if pl["mode"] == "session" and pl.get("remote") \
            else pl["mode"]
        room = width - dwidth(search) - 3 - dwidth("%s · %s · " % (
            MODE_WORD.get(mode, ""), clean(pl["name"])))
        folder = short_path(pl["dir"] or "?", self.home, max(8, room))
        s = pl.get("session") if pl["mode"] == "session" else None
        return inv_title(mode, pl["name"], "" if "…" in folder else folder, width, search,
                         getattr(s, "version", None))

    def right_summary(self, width):
        """Line 2 of the right pane: the context size, or the size of a tool's list."""
        it = self.current()
        if it is None:
            return ""
        if it["kind"] == "tool" and it["tool"] == "disk":
            items, sizes = self.disk_items()
            if items is None:
                return " loading…"
            waiting, known, unknown, free, kept = disk_totals(items, sizes)
            if waiting:
                return " sizing… %d of %d done, %s so far" % (
                    len(items) - waiting, len(items), disk.fmt_size(known))
            return " %s in %d items%s; %s can be deleted, %d kept" % (
                disk.fmt_size(known), len(items),
                " (+%d not readable)" % unknown if unknown else "", disk.fmt_size(free),
                kept)
        if it["kind"] == "tool":
            sl, why = self.switch_list()
            return fit(" " + (why if sl is None else sw_evidence(sl, width - 1)), width)
        inv, why, measuring = self.inventory()
        meas = "measuring: /context runs in %s…" % short_path(
            self.place()["dir"] or "?", self.home) if measuring else None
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
        tool = self._tool()
        if tool is not None:
            col, desc = self.sorts[tool]
            order = {"switches": "suggested first", "disk": "largest first"}[tool] \
                if (col, desc) == SORT_DEFAULT[tool] else "by %s, %s" % (
                    sort_word(tool, col), sort_order_words(tool, col, desc))
            if tool == "switches":
                return sw_super_header(width, self._sw_project(), " " + order), False
            forms = ["Claude Code data, %s; %s kept (e: why), x deletes the others "
                     "after y" % (order, KEPT_MARK),
                     "%s; %s kept (e: why), x deletes after y" % (order, KEPT_MARK),
                     "Claude Code data, %s; x deletes after y" % order,
                     "Claude Code data, %s" % order, order]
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
        if self._tool() == "switches":
            return sw_header(width, self._sw_project(), self.sorts["switches"])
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
        if self.too_small:
            msg = ["cck: terminal too small", "need %dx%d, have %dx%d" % (
                MIN_W, MIN_H, width, height), "q quit"] + [""] * height
            return [fit(m, width) for m in msg[:height]]
        lw, rw, body = self._layout(height, width)
        self._right_w = rw
        self._screen_w = width   # the batch overlay lays its columns out for it
        H, V = "─", "│"
        title = "┌ cck "
        busy = self.loader.busy()
        if self.status == RELOADING and not busy:
            self.status = "reloaded"
        if busy:
            spin = SPINNER[int(time.monotonic() * 10) % len(SPINNER)]
            title += "%s loading %s " % (spin, ", ".join(busy))
        out = [fit(title + H * (width - dwidth(title) - 1), width - 1) + "┐"]

        if self.overlay is not None:
            ow = width - 2
            otitle, lines = self.overlay
            text = [" " + x for ln in lines for x in _overlay_line(ln, ow - 2)]
            avail = body - 1
            self._page["overlay"] = avail
            self._overlay_max = max(0, len(text) - avail)
            self.overlay_top = max(0, min(self.overlay_top, self._overlay_max))
            shown = self._overlay_shown = text[self.overlay_top:self.overlay_top + avail]
            more = "j/k scroll  %d-%d of %d " % (
                self.overlay_top + 1, self.overlay_top + len(shown), len(text)) \
                if self._overlay_max else ""
            more = fit(more, min(dwidth(more), ow // 2))
            pane = [fit(fit(" " + otitle, ow - dwidth(more)) + more, ow)]
            pane += [fit(x, ow) for x in shown] + [fit("", ow)] * (body - 1 - len(shown))
            out += [V + p + V for p in pane]
            out.append("├" + H * ow + "┤")
        else:
            rows = self.right_rows(rw)   # first: it may load what the labels count
            labels = dict(self.tools())
            for x in self.items:
                if x["kind"] == "tool":
                    x["label"] = labels.get(x["tool"], x["label"])
            ltop = max(0, self.left_sel - body + 1)
            left = [left_text(x, lw, self.home, i == self.left_sel)
                    for i, x in enumerate(self.items[ltop:ltop + body], ltop)]
            self._page["left"] = body
            left += [fit("", lw)] * (body - len(left))
            right = [self.right_title(rw), fit(self.right_summary(rw), rw),
                     self.right_line3(rw)[0], self.right_head(rw)]
            avail = body - 4
            self._page["right"] = avail
            self.right_top = max(min(self.right_top, self.right_sel),
                                 self.right_sel - avail + 1)
            self._right_sel_ok = (0 <= self.right_sel < len(rows)
                                  and rows[self.right_sel]["sel"])
            self._shown = [(5 + i, r) for i, r in
                           enumerate(rows[self.right_top:self.right_top + avail])]
            right += [r["text"] for _, r in self._shown]
            right += [fit("", rw)] * (body - len(right))
            out += [V + a + V + b + V for a, b in zip(left, right)]
            out.append("├" + H * lw + "┴" + H * rw + "┤")

        out += [V + fit(" " + line, width - 2) + V
                for line in self.detail_lines(width - 3, detail_rows(height))]
        return out + ["├" + H * (width - 2) + "┤",
                      V + fit(" " + self.keys_text(width - 3), width - 2) + V,
                      "└" + H * (width - 2) + "┘"]

    def working(self, lines, width):
        """The last screen with "working..." in the detail panel (borders kept)."""
        n = detail_rows(len(lines))
        if self.too_small or len(lines) < n + 4:
            return lines
        y = len(lines) - n - 3
        return lines[:y] + ["│" + fit(" working...", width - 2) + "│"] + lines[y + 1:]

    def _left_hl(self, height, width):
        if width < MIN_W or height < MIN_H or self.overlay is not None:
            return None
        lw, _rw, body = self._layout(height, width)
        return (1 + min(self.left_sel, body - 1), 1, lw)

    def dim_highlight(self, height, width):
        """(row, col, length) of the left selection while the right pane has the focus."""
        return None if self.focus == "left" else self._left_hl(height, width)

    def highlight(self, height, width):
        """(row, col, length) of the selected line in the focused pane, or None."""
        hl = self._left_hl(height, width)
        if self.focus == "left" or hl is None:
            return hl
        lw, rw, body = self._layout(height, width)
        r = self.right_sel - self.right_top
        if self._right_sel_ok and 0 <= r < body - 4:
            return (1 + 4 + r, lw + 2, rw)
        return None

    def styles(self, lines, height, width):
        """(row, column, length, role) color spans for the lines of the last render."""
        sp = _Spans(lines)
        sp.borders()
        if not lines:
            return sp.out
        if self.too_small:
            sp.add(0, 0, dwidth(lines[0].rstrip()), "err")
            return sp.out
        lw, rw, body = self._layout(height, width)
        sp.text(0, "cck", "title")
        if "loading" in lines[0]:
            sp.chars(0, 6, len(lines[0].rstrip("─┐ ")), "busy")
        if self.overlay is not None:
            _overlay_spans(sp, self, lines, body, width)
        else:
            _pane_spans(sp, self, lines, lw, rw, body, width)
        n = detail_rows(height)
        first = 2 + body
        if self.status.startswith("error"):
            sp.add(first, 1, width - 2, "err")
        elif self._panel_roles is not None:
            for i, role in enumerate(self._panel_roles):
                text = lines[first + i][2:-1] if first + i < len(lines) else ""
                if role == "head":
                    sp.match(first + i, _MARKED_HEAD_RE, "marked", 2, width - 1)
                    text = text.split(PANEL_SEP)[0]
                    role = "path"
                if role:
                    sp.add(first + i, 2, dwidth(text.rstrip()), role)
        else:
            for y in range(first + self._why_from, first + n):
                sp.add(y, 1, width - 2, "why")
        y = first + n + 1
        sp.add(y, 1, width - 2, "dim")
        for x0, _, _, n in getattr(self, "_key_spots", []):   # the keys keys_text listed
            sp.add(y, x0, n, "key")
        return sp.out


BOX_CHARS = "─│┌┐└┘├┤┴┬"
MARK_ROLE = {"G": "on", "P": "proj", "x": "warn", " ": "dim", "=": "ro", "-": "dim",
             "!": "err"}
STATE_ROLE = {"busy": "ok", "idle": "dim", "wait": "warn", "blkd": "err",
              "working": "ok", "work": "ok", "waiting": "warn", "blocked": "err"}
HELP_HEADINGS = {a for a, b in zip(HELP_TEXT, HELP_TEXT[1:])
                 if a[:1].strip() and b.startswith("  ")}
_MARK_RE = re.compile(r"\[([GPx =\-!])\]")
_BOX_RE = re.compile("[%s]+" % BOX_CHARS)
_SCROLL_RE = re.compile(r"j/k scroll .*$")
_CHOICE_RE = re.compile(r"^│ (\d)  ")
_BUT_RE = re.compile(r"\((?:but [^)]*)\)")
_HELP_KEY_RE = re.compile(r"^│   (\S(?:\S| (?=\S))*)(?=  +[^\s│])")
_GONE_RE = re.compile(r"\(gone\)")
_MARKED_HEAD_RE = re.compile(r"(?<=%s)(?:\d+ )?marked(?: below)?(?=%s|\s*$)" % (
    re.escape(PANEL_SEP), re.escape(PANEL_SEP)))
_DIM_RE = re.compile(r"(?<![\w/])(unk|·|…|none)(?![\w/])")
_SUMMARY_ROLES = tuple((re.compile(regex), role) for regex, role in (
    (r"pending( [+\-?](?:\d+|unk))+|pending unk|restart( [+\-]\d+)+|"
     r"restart (?:adds|drops) \d+(?: and drops \d+)?", "warn"),
    (r"(?:mcp|MCP) ok", "ok"), (r"\d+ fail(?:ed)?", "err"),
    (r"\d+ not compared|n/c ?\d+|" + BAR_EMPTY + "+", "dim")))


class _Spans:
    def __init__(self, lines):
        self.lines = lines
        self.out = []
        self._cols = {}

    def cols(self, y):
        """Display column where each character of line y starts (and the end)."""
        if y not in self._cols:
            c = [0]
            for ch in self.lines[y] if 0 <= y < len(self.lines) else "":
                c.append(c[-1] + cwidth(ch))
            self._cols[y] = c
        return self._cols[y]

    def _at(self, y, x):
        """Index of the first character of line y at or after column x."""
        return next((k for k, v in enumerate(self.cols(y)) if v >= x), len(self.lines[y]))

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
        j = len(self.lines[y]) if x1 is None else self._at(y, x1)
        for m in regex.finditer(self.lines[y], self._at(y, x0), j):
            if m.group(group) is None:
                continue
            r = role(m) if callable(role) else role
            if r:
                self.chars(y, m.start(group), m.end(group), r)

    def text(self, y, needle, role, x0=0):
        k = self.lines[y].find(needle, self._at(y, x0))
        if k >= 0:
            self.chars(y, k, k + len(needle), role)
        return k

    def borders(self):
        for y, line in enumerate(self.lines):
            for m in _BOX_RE.finditer(line):
                self.chars(y, m.start(), m.end(), "border")


def _overlay_spans(sp, app, lines, body, width):
    otitle = app.overlay[0]
    ow = width - 2
    sp.add(1, 2, dwidth(otitle), "path")
    sp.match(1, _SCROLL_RE, "dim", 1, width - 1)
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
        if app.batch_scope_plan is not None:
            sp.match(y, _CHOICE_RE, "key", group=1)
            sp.match(y, _BUT_RE, "warn")
        if is_help:
            sp.match(y, _HELP_KEY_RE, "key", group=1)
        sp.match(y, _MARK_RE, lambda m: MARK_ROLE.get(m.group(1)), 1, width - 1)
        sp.match(y, _DIM_RE, "dim", 1, width - 1)


def _pane_spans(sp, app, lines, lw, rw, body, width):
    for y in range(1, 1 + body):
        for x in ((0, lw + 1) if app.focus == "left" else (lw + 1, width - 1)):
            sp.add(y, x, 1, "focus")
    hits = {x.session_id for x in app.session_hits()}
    ltop = max(0, app.left_sel - body + 1)
    for y, it in enumerate(app.items[ltop:ltop + body], 1):
        kind = it["kind"]
        if kind == "header":
            sp.add(y, 2, dwidth(it["text"].strip()), "heading")
        elif kind == "session":
            sw = state_width(lw)
            st = (lines[y][1 + lw - sw:1 + lw].split() or [""])[-1] \
                if len(lines[y]) > lw else ""
            x = 1 + lw - dwidth(st)
            sp.add(y, 1, lw - sw, "search" if it["session"].session_id in hits else "name")
            sp.add(y, x, dwidth(st), STATE_ROLE.get(st, "dim"))
            if it.get("attention"):   # the "!" just before the state
                x -= 2
                sp.add(y, x, 1, "warn")
            if it.get("remote"):      # the "r" before them
                sp.add(y, x - 2, 1, "ok")
        elif kind == "remote":
            sp.add(y, 1, lw - 6, "name")
            sp.add(y, 1 + lw - 6, 6, "ok")
        elif kind == "project":
            sp.add(y, 1, lw, "name")
            sp.match(y, _GONE_RE, "dim", 1, 1 + lw)
        elif kind == "info":
            sp.add(y, 1, lw, "proj" if it.get("badge") else "dim")
    x0 = lw + 2
    k = sp.text(1, "/ search", "search" if app.query or app.searching else "dim", x0)
    end = sp.cols(1)[k] if k >= 0 else x0 + rw
    sp.add(1, x0, end - x0, "path")
    for regex, role in _SUMMARY_ROLES:
        sp.match(2, regex, role, x0, x0 + rw)
    sp.add(3, x0, rw, "warn" if app.right_line3(rw)[1] else "dim")
    sp.add(4, x0, rw, "colhead")
    for y, row in app._shown:
        _row_spans(sp, y, row, x0, rw)


def _row_spans(sp, y, row, x0, w):
    """Colors of one right-pane row at screen row y, columns x0..x0+w."""
    kind, text = row.get("kind"), row.get("text", "")
    if kind in ("note", "empty"):
        sp.add(y, x0, w, "dim")
    elif kind == "path":
        sp.add(y, x0, dwidth(text.rstrip()), "path")
    elif kind == "node":
        node, lay = row["node"], row.get("lay")
        if text[:1] == CLOSED_MARK:
            sp.add(y, x0, 1, "fold")
        if text[1:2] in (SWITCH_ON, SWITCH_OFF, SWITCH_MIXED):
            sp.add(y, x0 + 1, 1, "dim" if text[1:2] == SWITCH_OFF else "on")
        if node.kind == "group":
            sp.add(y, x0 + INV_LEAD, dwidth(inv_label(node)),
                   "attention" if node.group == "attention" else "node")
        if lay:
            sx = x0 + INV_LEAD + lay["name"] + 1
            if lay.get("upd"):   # the date; an older-than row's in the warn color
                sp.add(y, sx + lay["src"] + 1, lay["upd"], "warn" if node.note_warn else "dim")
            elif lay.get("src") and node.note_warn:
                sp.add(y, sx, dwidth(inv_source(node, lay).rstrip()), "warn")
            sx += lay.get("mid", 0)
            sp.add(y, sx, lay["state"], "warn" if node.attention else "dim")
            bx = sx + lay["state"] + 1 + INV_TOK + 1 + (INV_PCT + 1 if lay.get("pct") else 0)
            sp.add(y, bx, lay["bar"], "bar")
            nx = bx + (lay["bar"] + 2 if lay["bar"] else 1)
            sp.add(y, nx, lay["note"], "dim")
            if lay["note"] and node.note_warn:
                sp.add(y, nx, inv_note(node, lay["note"])[1], "warn")
        sp.match(y, _DIM_RE, "dim", x0, x0 + w)
    else:
        sp.match(y, _DIM_RE, "dim", x0, x0 + w)
        if text[:1] in (OPEN_MARK, CLOSED_MARK):
            sp.add(y, x0, 1, "fold")
        if kind == "disk" and text[:1] == KEPT_MARK:
            sp.add(y, x0, 1, "warn")
    for x, n in row.get("hl") or ():   # marked rows: last, over the other colors
        sp.add(y, x0 + x, min(n, w - x), "marked")


def _key_name(ch, curses):
    if isinstance(ch, int):
        names = {getattr(curses, "KEY_" + k): k.lower() for k in (
            "UP", "DOWN", "RESIZE", "LEFT", "RIGHT", "BACKSPACE", "ENTER", "HOME", "END",
            "MOUSE")}
        names.update({curses.KEY_NPAGE: "pgdn", curses.KEY_PPAGE: "pgup"})
        return names.get(ch, "")
    return {"\t": "tab", "\n": "enter", "\r": "enter", "\x1b": "esc",
            "\x7f": "backspace", "\x08": "backspace"}.get(ch, ch)


def _try(curses, fn, *args):
    """fn(*args), ignoring curses errors."""
    try:
        fn(*args)
    except curses.error:
        pass


def setup_mouse(curses):
    """Turn on mouse reports (clicks and the wheel)."""
    wheel_down = getattr(curses, "BUTTON5_PRESSED", 0)
    click = curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED | curses.BUTTON1_RELEASED
    try:
        avail, _ = curses.mousemask(click | curses.BUTTON4_PRESSED | wheel_down)
        curses.mouseinterval(0)   # report a click at once, not after a delay
    except (curses.error, AttributeError):
        return None
    return {"click": curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED,
            "up": curses.BUTTON4_PRESSED, "down": wheel_down or 0x200000} if avail else None


def read_mouse(app, curses, masks, height, width):
    """The key a mouse event means (selecting what it points at), or None."""
    if masks is None:
        return None
    try:
        _, x, y, _, state = curses.getmouse()
    except curses.error:
        return None
    button = next((b for b in ("up", "down", "click") if state & masks[b]), None)
    return button and app.mouse_key(y, x, button, height, width)


def ascii_terminal():
    """True when the locale's charset, which curses writes in, is not UTF-8."""
    import locale
    return "utf" not in (locale.nl_langinfo(locale.CODESET) or "").lower()


def code_stamp():
    """mtimes of cck's own .py files: changes when a new version is checked out."""
    d = os.path.dirname(os.path.abspath(__file__))
    out = {}
    for n in sources._ls(d):
        if n.endswith(".py"):
            try:
                out[n] = os.stat(os.path.join(d, n)).st_mtime_ns
            except OSError:
                pass
    return out


def restart_argv(start_dir):
    """The command that starts cck again in start_dir: __main__.py by its path, which
    a checkout and an installed cck both have (-m could find a cck in the folder)."""
    exe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "__main__.py")
    return [sys.executable, exe] + (["--dir", start_dir] if start_dir else [])


def _run_foreground(curses, scr, argv):
    """Hand the terminal to argv (tmux attach) until it ends, then repaint cck."""
    import subprocess
    curses.def_prog_mode()
    curses.endwin()
    try:
        subprocess.run(argv, check=False)
    except OSError:
        pass
    finally:
        curses.reset_prog_mode()
        scr.clear()
        scr.refresh()


def run(start_dir=None):
    import curses
    import locale
    locale.setlocale(locale.LC_ALL, "")
    ascii_only = ascii_terminal()

    def main(scr):
        _try(curses, curses.curs_set, 0)
        try:
            curses.set_escdelay(25)
        except (AttributeError, curses.error):
            pass
        scr.keypad(True)
        mouse = None if sources.ui_prefs().get("mouse") == "off" else setup_mouse(curses)
        app = App(start_dir, loader)
        colors = Colors(curses)
        timed = set()
        while not app.done:
            h, w = scr.getmaxyx()
            seen = app.loader.version
            try:
                lines = app.render(h, w)
            except Exception as e:  # never leave the terminal broken
                lines = [fit("render error: %s" % e, w), fit("q quit", w)] + [""] * (h - 2)
            try:
                spans = app.styles(lines, h, w) if colors.ok else ()
            except Exception:   # colors are optional: never break the screen
                spans = ()
            _paint(scr, lines, w, app.highlight(h, w), ascii_only, curses, colors, spans,
                   app.dim_highlight(h, w))
            loading = app.loader.busy() or app.loader.version != seen
            quiet = getattr(app.loader, "pending", lambda: False)()
            scr.timeout(100 if loading or quiet else 1000)
            for event, now in (("first paint", True), ("all loaded", not loading)):
                if now and event not in timed:
                    timed.add(event)
                    timing(event)
            try:
                ch = scr.get_wch()
            except curses.error:
                app.poll()
                continue   # timeout: repaint
            key = _key_name(ch, curses)
            if key == "mouse":
                key = read_mouse(app, curses, mouse, h, w) or "resize"
            if key == "resize":
                continue
            if key == "M" and app.overlay is None:
                if mouse is None:
                    mouse = setup_mouse(curses)
                    app.status = ("mouse on: click and scroll work; M turns it off to "
                                  "select text")
                else:
                    _try(curses, curses.mousemask, 0)
                    mouse = None
                    app.status = ("mouse off: drag to select and copy text; M turns it "
                                  "back on")
                sources.save_ui_prefs(dict(sources.ui_prefs(),
                                           mouse="on" if mouse is not None else "off"))
                continue
            if app.slow_key(key):
                _paint(scr, app.working(lines, w), w, None, ascii_only, curses, colors, spans)
            app.status = ""
            try:
                app.handle_key(key)
            except Exception as e:   # like render: show it, q still quits
                app.done = key == "q"
                app.status = "error: %s" % e
            if app.foreground:
                _run_foreground(curses, scr, app.foreground)
                app.foreground = None
        return app

    loader = Loader(background=True)
    code = 0
    state = {}

    def keep(scr):
        app = main(scr)
        state["restart"] = app is not None and app.restart
        state["dir"] = app.current_dir() if app is not None else None
    try:
        curses.wrapper(keep)
    except KeyboardInterrupt:
        pass
    except Exception:
        import traceback
        traceback.print_exc()
        code = 1
    sources.stop_running()
    sources.finish_context()
    sys.stdout.flush()
    sys.stderr.flush()
    if state.get("restart"):
        argv = restart_argv(state.get("dir") or start_dir)
        try:
            os.execv(argv[0], argv)
        except OSError as e:
            sys.stderr.write("cck: restart failed (%s); start it again by hand\n" % e)
            code = 1
    os._exit(code)


PALETTE = {
    "border": (67, "BLUE", False), "title": (81, "CYAN", True), "bar": (73, "CYAN", False),
    "busy": (179, "YELLOW", False), "heading": (140, "MAGENTA", True),
    "colhead": (109, "CYAN", True), "path": (117, "CYAN", True), "name": (-1, None, False),
    "node": (-1, None, True), "on": (114, "GREEN", True), "proj": (80, "CYAN", True),
    "ro": (111, "BLUE", False), "ok": (114, "GREEN", False), "warn": (179, "YELLOW", False),
    "err": (203, "RED", True), "attention": (209, "RED", True), "dim": (244, None, False),
    "src": (139, "MAGENTA", False), "fold": (73, "CYAN", False), "key": (81, "CYAN", True),
    "search": (221, "YELLOW", True), "decides": (114, "GREEN", True),
    "focus": (81, "CYAN", True), "why": (180, "YELLOW", False),
    "marked": (213, "MAGENTA", True)}
SELECT_BG = (24, "BLUE")   # background of the selected row (256 / 8 colors)
SELECT_FG = (255, "WHITE")
DIM_SELECT_BG = (237, "BLACK")   # the other pane's selection


def use_color():
    """Colors unless NO_COLOR is set (https://no-color.org)."""
    return not os.environ.get("NO_COLOR")


class Colors:
    """curses attributes per role, plain and on the selected row."""

    def __init__(self, curses):
        self.attr, self.sel, self.dsel, self.ok = {}, {}, {}, False
        self.select, self.dim_select = curses.A_REVERSE, 0
        if not use_color() or not curses.has_colors():
            return
        try:
            curses.start_color()
            curses.use_default_colors()
        except curses.error:
            return
        rich = getattr(curses, "COLORS", 8) >= 256 and getattr(curses, "COLOR_PAIRS", 0) > 64

        def color(spec):
            if rich:
                return spec[0]
            return getattr(curses, "COLOR_" + spec[1]) if spec[1] else -1

        bg = color(SELECT_BG)
        dbg = color(DIM_SELECT_BG) if rich else -1
        under = 0 if rich else curses.A_UNDERLINE
        attr, sel, dsel = {}, {}, {}
        try:
            curses.init_pair(1, color(SELECT_FG), bg)
            curses.init_pair(2, -1, dbg)
            for n, (role, spec) in enumerate(sorted(PALETTE.items())):
                fg = color(spec)
                extra = (curses.A_BOLD if spec[2] else 0) | (
                    curses.A_DIM if role == "dim" and not rich else 0)
                pairs = ((fg, -1, attr, 0), (fg if fg != -1 else color(SELECT_FG), bg, sel, 0),
                         (fg, dbg, dsel, under))
                for i, (f, b, table, more) in enumerate(pairs, 3 + 3 * n):
                    curses.init_pair(i, f, b)
                    table[role] = curses.color_pair(i) | extra | more
        except curses.error:
            return
        self.select = curses.color_pair(1)
        self.dim_select = curses.color_pair(2) | under
        self.attr, self.sel, self.dsel, self.ok = attr, sel, dsel, True


def _paint(scr, lines, width, hl, ascii_only, curses, colors=None, spans=(), dim_hl=None):
    scr.erase()
    for y, line in enumerate(lines):
        if ascii_only:
            line = line.translate(BOX_ASCII).encode("ascii", "replace").decode("ascii")
        _try(curses, scr.addstr, y, 0, line)   # the bottom-right cell or a too-small window
    ok = colors is not None and colors.ok
    if ok and dim_hl is not None:
        _try(curses, scr.chgat, *dim_hl, colors.dim_select)
    if hl is not None:
        _try(curses, scr.chgat, *hl, colors.select if ok else curses.A_REVERSE)

    def on(h, y, x):
        return h is not None and y == h[0] and h[1] <= x < h[1] + h[2]

    for y, x, n, role in spans if ok else ():
        table = colors.sel if on(hl, y, x) else colors.dsel if on(dim_hl, y, x) else colors.attr
        if x < width and role in table:
            _try(curses, scr.chgat, y, x, min(n, width - x), table[role])
    scr.refresh()
