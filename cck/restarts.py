"""Which sessions a restart would change and restarting them: the TUI's A and R and
cck restart share these."""

import os
import time

from . import remote, resolve, sources
from . import tui as _tui  # text helpers only, looked up at call time
from .model import DIFF_ADD, DIFF_REMOVE, UNKNOWN
from .sources import _plural

IDLE_MINUTES = 10   # --unattended: idle at least this long


class Rules:
    """What counts and what holds a restart back. only: marketplaces; only their
    plugins on an old copy count as reasons (None: every reason). unattended: also hold
    back a session idle for less than idle_minutes, with a /loop wakeup or session cron
    job to come, or whose input box cannot be read. Unsent text in an input box always
    holds it back."""

    def __init__(self, only=None, unattended=False, idle_minutes=IDLE_MINUTES):
        self.only = tuple(only) if only else None
        self.unattended = unattended
        self.idle_minutes = idle_minutes


DEFAULT = Rules()


class Skip(str):
    """Why a plan was not run at the last check (not a failure: a timer runs again)."""


def _list(sessions):
    return sessions if isinstance(sessions, list) else []


def one(text):
    """Untrusted text (a title, a state, an error) as one line: control characters,
    newlines included, and bidi marks blanked."""
    return _tui.clean(text)


def name(s):
    return one(resolve.session_display(s))


def _state(s):
    return one(_tui.unk(s.state) or s.state)


def _marketplace(pid):
    return pid.rpartition("@")[2] if isinstance(pid, str) and "@" in pid else None


def reasons(s, loading=False, only=None):
    """Why session s needs a restart ('adds 2 skills', 'lean-dev-flow 1.20.1 → 1.23.0',
    '2.1.346 → 2.1.347'): [] when
    it does not, None while its skill diff is still being made (loading: the
    details are not ready yet, as the ! marks). only (marketplaces): only their
    plugins on an old copy count."""
    if only:
        if loading:
            return None
        return [t for t, pid in zip(getattr(s, "plugin_restart", None) or [],
                                    getattr(s, "plugin_restart_ids", None) or [])
                if _marketplace(pid) in only]
    p = UNKNOWN if loading else s.pending
    out = []
    if isinstance(p, dict):
        add, drop = p.get(DIFF_ADD) or 0, p.get(DIFF_REMOVE) or 0
        if add or drop:
            out.append(_tui.restart_words(add, drop, agents=s.pending_agents)[len("restart "):])
    mcp = (getattr(s, "mcp_restart", None) or []) if isinstance(p, dict) else []
    if mcp:
        out.append("drops " + _plural(len(mcp), "MCP server"))
    out += [] if loading else (getattr(s, "plugin_restart", None) or [])
    up = resolve.version_update(s.version)
    if up:
        out.append(up)
    if not out and not isinstance(p, dict):
        return None
    return out


def needed(sessions, loading=False, only=None):
    """The sessions a restart would change (the ! ones; only: see reasons)."""
    return [x for x in _list(sessions) if reasons(x, loading, only)]


def hold(x, rules=DEFAULT, now=None):
    """Why restarting session x now could lose work (Rules), or None."""
    if not isinstance(x.pid, int) or remote.bridge_of(x.pid) is None:
        # its own input box: a remote-control session's is in the claude.ai client
        box = remote.input_box(x.tmux, x.pid)
        if box == remote.BOX_TEXT:
            return "unsent text in its input box"
        if box is None and rules.unattended:
            return "its input box cannot be read"
    if not rules.unattended:
        return None
    now = time.time() if now is None else now
    since = x.state_since_ms
    if not sources._is_int(since):
        return "how long it has been idle is unknown"
    idle = now - since / 1000.0
    if idle < rules.idle_minutes * 60:
        return "idle %d min, less than %d" % (max(idle, 0) // 60, rules.idle_minutes)
    if not x.transcript:
        return "its transcript cannot be read"
    start = x.started_at_ms / 1000.0 if sources._is_int(x.started_at_ms) else 0
    todo = sources.pending_schedules(x.transcript, start, now)
    if todo is UNKNOWN:
        return "its transcript cannot be read"
    if todo:
        return "has " + ", ".join(todo)
    return None


def _later(plan, under):
    """The sessions of a remote-control's worktrees: after its restart they come back
    only when next opened (its own folder's session reconnects at once)."""
    if plan.get("kind") != "bridge" or not plan.get("cwd"):
        return []
    home = os.path.realpath(plan["cwd"])
    return [x for x in under if x.cwd and os.path.realpath(x.cwd) != home]


def group(s, sessions):
    """(restart plan of s, the sessions it restarts: s and the others under the same
    remote-control), or why it cannot."""
    plan = remote.restart_plan(s.pid, s.tmux, s.session_id)
    if isinstance(plan, str):
        return plan
    under = [x for x in _list(sessions)
             if x is not s and isinstance(x.pid, int)
             and (remote.bridge_of(x.pid) or {}).get("pid") == plan["pid"]]
    return plan, [s] + under


MANUAL_HEAD = "To restart it yourself, quit it in its terminal, then run there:"


def manual(s, why):
    """(name, the command to run by hand) of a session cck cannot restart for reason
    why, or None: only when it runs in a terminal of its own (not under a supervisor
    that would start a second copy), and its command has nothing that cannot be shown
    as it is."""
    if why not in remote.BY_HAND:
        return None
    cmd = remote.manual_command(s.pid, s.session_id)
    return (name(s), cmd) if cmd and cmd == one(cmd) else None


class Command(str):
    """A command line the TUI never wraps (a wrapped one pasted runs something else):
    shown whole when it fits, else TOO_WIDE with where."""
    where = "cck restart --dry-run"   # the cck command that prints it too


TOO_WIDE = "    (wider than the screen: %s prints it on one line)"


def add_manual(found, m):
    """Add manual()'s m to found, the sessions of one remote-control under one command."""
    for i, (names, cmd) in enumerate(found):
        if cmd == m[1]:
            found[i] = (names + ", " + m[0], cmd)
            return
    found.append(m)


def manual_lines(found):
    """The how-to-restart-it-yourself lines for (names, command) pairs; the commands
    as Command lines."""
    if not found:
        return []
    head = MANUAL_HEAD if len(found) == 1 else \
        "To restart them yourself, quit each in its terminal, then run there:"
    out = ["", head]
    for n, cmd in found:
        out += ["  " + n + ":", Command("    " + cmd)]
    return out


def entry(plan, under):
    """A plan for run(): names, and the conversations to find idle again at y."""
    return dict(plan, names=", ".join(name(x) for x in under),
                sids=[x.session_id for x in under],
                pids={x.session_id: x.pid for x in under},
                later=[name(x) for x in _later(plan, under)])


def plan_all(sessions, loading=False, wanted=None, rules=DEFAULT):
    """What A (or cck restart) would do: {"plans": entries for run(), "rows": (name,
    reasons, None or the name of the session it comes along with: listed only as under
    the same remote-control), "busy", "cannot": "name (why)" skipped, "checking": names not
    known yet, "need": how many sessions need it, "held": "name (why)" held back by
    rules (hold)}. wanted(s): only these count (the sessions under the same
    remote-control still come along)."""
    sessions = _list(sessions)
    only = rules.only
    need = [x for x in needed(sessions, loading, only) if wanted is None or wanted(x)]
    plans, rows, busy, cannot, manuals, held, seen = [], [], [], [], [], [], set()
    for s in need:
        if id(s) in seen:
            continue
        g = group(s, sessions)
        if isinstance(g, str):
            cannot.append("%s (%s)" % (name(s), one(g)))
            m = manual(s, g)
            if m:
                add_manual(manuals, m)
            continue
        plan, under = g
        seen.update(id(x) for x in under)
        b = ["%s (%s)" % (name(x), _state(x)) for x in under if x.state != "idle"]
        if b:
            busy += b
            continue
        h = ["%s (%s)" % (name(x), one(w)) for x, w in ((x, hold(x, rules)) for x in under)
             if w]
        if h:
            held += h
            continue
        for x in under:
            why = reasons(x, loading, only)
            rows.append((name(x), one(" · ".join(why)), None) if why else
                        (name(x), "", name(s)))
        plans.append(entry(plan, under))
    checking = [name(x) for x in sessions
                if id(x) not in seen and (wanted is None or wanted(x))
                and reasons(x, loading, only) is None]
    return {"plans": plans, "rows": rows, "busy": busy, "cannot": cannot,
            "manual": manuals, "checking": checking, "need": len(need), "held": held}


def lines(p, again="pressing A again later"):
    """The question's text for plan_all's p (it has plans), without the keys line."""
    rows = p["rows"]
    n = sum(1 for _, why, _ in rows if why)
    w = max((_tui.dwidth(a) for a, why, _ in rows if why), default=0)
    out = ["Restart %s?" % _plural(n, "session"), ""]
    out += ["  " + (a + " " * (w - _tui.dwidth(a)) + "  " + why if why else
                    "  + %s (same remote-control)" % a)
            for a, why, _ in rows]
    out.append("")
    later = [n for pl in p["plans"] for n in pl.get("later") or []]
    if later:
        out += _tui.wrap(LATER_TEXT % ", ".join(later), 70) + [""]
    moves = [move_line(pl) for pl in p["plans"] if pl.get("via") == "move"]
    for m in moves:
        out += _tui.wrap(m, 70)
    out += [""] if moves else []
    out += skipped_lines(p)
    checking = p["checking"]
    if checking:
        out += _tui.wrap("Still checking: %s (%s includes %s if %s a restart)" % (
            ", ".join(checking), again, "it" if len(checking) == 1 else "them",
            "it needs" if len(checking) == 1 else "they need"), 70)
    return out


def move_line(pl):
    """What happens to a remote-control outside tmux that plan pl restarts."""
    return ("%s: its remote-control is not in tmux, so it moves to a new tmux session "
            "%s (its terminal goes back to the shell; t or tmux attach shows it)"
            % (pl["names"], one(pl["session"])))


AGAIN = "skills, plugins, MCP servers and settings read again"


def how_lines(pl):
    """What restarting plan pl does, for R's question."""
    cmd = one(" ".join(pl["argv"]))
    via = pl.get("via", "tmux")
    if via == "wrapper":
        text = ("cck asks cck claude to stop claude and run `%s` in the same terminal: "
                "the same conversation, with %s." % (cmd, AGAIN))
    elif via == "move":
        text = ("cck starts a tmux session %s (same folder and environment), sends "
                "Ctrl-C to the remote-control and runs `%s` in the new session; its old "
                "terminal goes back to the shell. It reconnects (the conversation "
                "stays), with %s." % (one(pl["session"]), cmd, AGAIN))
    elif pl.get("kind") == "claude":
        text = ("cck presses Ctrl-C in tmux pane %s until claude exits, then runs `%s` "
                "there: the same conversation, with %s." % (pl["pane"], cmd, AGAIN))
    else:
        text = ("cck presses Ctrl-C in tmux pane %s and runs `%s` there again. It "
                "reconnects (the conversation stays), with %s." % (pl["pane"], cmd, AGAIN))
    return _tui.wrap(text, 70)


LATER_TEXT = ("Back only when next opened (in claude.ai or the app), as the sessions of "
              "a remote-control's worktrees are: %s")


def done_words(pl):
    """'myapp' or 'myapp (now in tmux session cck-myapp)' after plan pl restarted, and
    which of its sessions come back only when next opened."""
    out = pl["names"]
    if pl.get("via") == "move":
        out = "%s (now in tmux session %s)" % (out, one(pl["session"]))
    if pl.get("later"):
        out += " (back when next opened: %s)" % ", ".join(pl["later"])
    return out


def skipped_lines(p):
    out = []
    if p["busy"]:
        out += _tui.wrap("Skipped, busy: " + ", ".join(p["busy"]), 70)
    if p.get("held"):
        out += _tui.wrap("Skipped, would lose work or not idle long enough: "
                         + ", ".join(p["held"]), 70)
    if p["cannot"]:
        out += _tui.wrap("Skipped, cannot restart: " + ", ".join(p["cannot"]), 70)
    out += manual_lines(p.get("manual"))
    return out


def members(pl, sessions):
    """The sessions in sessions that plan pl restarts now: its own, and any under the
    same remote-control (one started since the question counts too)."""
    sids = set(pl["sids"])
    return [x for x in _list(sessions)
            if x.session_id in sids or (isinstance(x.pid, int) and (
                remote.bridge_of(x.pid) or {}).get("pid") == pl["pid"])]


def why_not(pl, sessions, rules=DEFAULT):
    """Why plan pl must not run now (a whole line naming the session; a Skip unless
    the sessions cannot be read), or None: sessions are the ones read just before it."""
    if not isinstance(sessions, list):
        return "%s: the sessions cannot be read again: not restarted" % pl["names"]
    now = members(pl, sessions)
    have = {x.session_id for x in now}
    gone = [i for i in pl["sids"] if i not in have]
    if gone:
        return Skip("%s: no longer running: not restarted" % pl["names"])
    pids = pl.get("pids") or {}
    again = [x for x in now if x.session_id in pids and x.pid != pids[x.session_id]]
    if again:   # another run (A, or a second cck restart) restarted it: a new process
        return Skip("%s was restarted meanwhile: not restarted again" % name(again[0]))
    new = [x for x in now if x.session_id not in pl["sids"]]
    if new:
        return Skip("%s: %s started under the same remote-control since: not restarted" % (
            pl["names"], ", ".join(name(x) for x in new)))
    busy = [x for x in now if x.state != "idle"]
    if busy:
        return Skip("%s is %s now: not restarted" % (name(busy[0]), _state(busy[0])))
    for x in now:
        w = hold(x, rules)
        if w:
            return Skip("%s: %s now: not restarted" % (name(x), one(w)))
    return None


def run(plans, fresh, rules=DEFAULT):
    """y: restart each plan, one after another, each only if fresh() (the sessions
    read again just before it) still has all of its sessions, all idle, none held back
    (hold, with rules), and no other under its remote-control. [(plan, None or what
    went wrong: a whole line naming the sessions; a Skip when a check held it back)],
    in order."""
    out = []
    for pl in plans:
        no = why_not(pl, fresh(), rules)
        if no:
            out.append((pl, no))
            continue
        err = remote.restart(pl)
        out.append((pl, "%s: %s" % (pl["names"], one(err)) if err else None))
    return out
