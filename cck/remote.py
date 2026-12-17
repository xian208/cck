"""Remote-control sessions (found in /proc; their bridge-spawn files are only
read, and no url, header value or session id is shown or cached) and what
their own MCP server and appended prompt cost (measure)."""

import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from . import sources
from .model import UNKNOWN

PROC_DIR = "/proc"          # tests point this at a fake /proc
REMOTE_SERVER = "claude-code-remote"
ARTIFACTS_SERVER = "claude-artifacts"
RUNS = 3                    # /context runs per configuration
CACHE_VERSION = 1
HISTORY_KEEP = 5
# What a session cannot do without a claude-code-remote tool: {tool: (a few words, the
# rest of "a session ...")}, the worst first. Only what the tool's own description, or
# another tool's that names it, says (2.1.351); a tool not here gets no text.
LOSES = {
    "add_repo": ("other repositories", "cannot work on any repository but its own"),
    "register_repo_root": ("an added repository's setup", "does not load an added "
                           "repository's CLAUDE.md, skills and plugins"),
    "confirm_repository_trust": (
        "trust questions", "cannot ask you to trust what is attached, or to allow it your "
        "computers and other sessions; what needs that stays refused"),
    "request_computer_folder": ("folders on your computers", "cannot ask to use a folder on "
                                "your own computers"),
    "create_session": ("starting sessions", "cannot start other Claude Code sessions"),
    "create_trigger": ("scheduled tasks", "cannot create scheduled tasks"),
    "send_later": ("messages to itself later", "cannot schedule a message back to itself"),
    "subscribe_pr_activity": ("pull request news", "is not told of comments, reviews and CI "
                              "results on a pull request"),
}
# Not pre-approved, but never suggested for a deny: another repository needs all three.
KEEP = ("add_repo", "confirm_repository_trust", "register_repo_root")
WITH_DENY = "With this deny, a session started here:"
WITHOUT_SERVER = "Without claude-code-remote, a remote-control session started here:"
BRIDGE_DEPTH = 4   # ancestors looked at (a bg-pty-host wrapper sits between)
TIME = "%Y-%m-%dT%H:%M:%S"
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{12}")

# What cck cannot change: to report to Claude Code.
REPORT_TO_CLAUDE_CODE = (
    "remote-control always sets claude-code-remote to alwaysLoad; there is no option "
    "to turn that off.",
    "The appended system prompt is written for cloud containers and is not right "
    "for a session on your own machine.",
    "When every tool of a server is denied, its instructions still stay in context.",
    "/context does not say which tools are loaded at the start.",
    "`claude mcp` has no disable command.",
    "The claude.ai \"Installed locally\" switch is not written back to this machine.",
    "Where claude-artifacts comes from, and how to turn it off, is not documented.",
)

ARTIFACTS_WHY = (
    "claude-artifacts is not in the session's mcp.json or its appended prompt; it "
    "seems to be added while the session runs, through its connection to claude.ai "
    "(--sdk-url). A /context run from cck never gets it, so its size cannot be "
    "measured. The only switch is a deny rule; with it the session can no longer "
    "publish artifacts.")
SETTINGS_WARNING = (
    "With remote-control --settings, sessions started from a project lose the "
    "auto-compact and auto mode that remote-control otherwise turns on for them.")


# ---------------------------------------------------------------- finding

def _split_values(args, i):
    """(values, next index) of the option at args[i]: "--opt=a" or "--opt a b"."""
    a = args[i]
    if "=" in a:
        return [a.split("=", 1)[1]], i + 1
    j = i + 1
    while j < len(args) and not args[j].startswith("--"):
        j += 1
    return args[i + 1:j], j


def is_claude(args):
    """Is this Claude Code's own command line (claude, a versions/ binary, the
    bg-pty-host wrapper, or node/bun running a claude script)?"""
    first = os.path.basename(args[0])
    if first == "claude" or "/claude/" in args[0] or first.startswith("claude"):
        return True
    return first in ("node", "bun", "nodejs") and len(args) > 1 and "claude" in args[1]


def parse_cmdline(args):
    """{"mcp_config", "append_file", "allowed", "session_id" (memory only)} of
    a claude command line whose --mcp-config is in bridge-spawn, else None."""
    if not args or not is_claude(args):
        return None
    out = {"mcp_config": None, "append_file": None, "allowed": [], "session_id": None}
    i = 0
    while i < len(args):
        a = args[i]
        opt = a.split("=", 1)[0]
        if opt in ("--mcp-config", "--append-system-prompt-file", "--allowedTools",
                   "--allowed-tools"):
            vals, i = _split_values(args, i)
            if opt == "--mcp-config":
                v = next((v for v in vals if sources.is_bridge_file(v)), None)
                out["mcp_config"] = out["mcp_config"] or v
            elif opt == "--append-system-prompt-file":
                if vals and sources.is_bridge_file(vals[0]):
                    out["append_file"] = vals[0]
            else:
                out["allowed"] += [x for v in vals for x in re.split(r"[,\s]+", v) if x]
            continue
        if opt in ("--session-id", "--resume") and "=" not in a and i + 1 < len(args) \
                and _UUID_RE.match(args[i + 1]):
            out["session_id"] = args[i + 1]
        i += 1
    if out["mcp_config"] is None:
        return None
    if out["session_id"] is None:
        m = _UUID_RE.match(os.path.basename(os.path.dirname(out["mcp_config"])))
        out["session_id"] = m.group(0) if m else None
    return out


def short_tool(name):
    """A claude-code-remote tool name without its "mcp__claude-code-remote__"
    prefix; None for another server's tool or a non-MCP pattern."""
    head = "mcp__%s__" % REMOTE_SERVER
    if name.startswith(head):
        return name[len(head):] or None
    if name.startswith("mcp__") or "(" in name or not re.match(r"^[a-z0-9_]+$", name):
        return None
    return name   # a bare name: taken as the server's tool


def read_mcp_summary(path):
    """{"servers": [...]} of a bridge mcp.json (header names only), or {"error"}."""
    if not os.path.lexists(path):
        return {"error": "its mcp.json is gone (remote-control removed its bridge-spawn "
                         "folder while the session runs)"}
    data = sources.read_json(path)
    if data is UNKNOWN or not isinstance(data, dict):
        return {"error": "its mcp.json cannot be read"}
    servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else data
    return {"servers": [{
        "name": str(name), "type": s.get("type") if isinstance(s.get("type"), str) else None,
        "always_load": s.get("alwaysLoad") is True,
        "headers": sorted(str(h) for h in (s.get("headers") if isinstance(
            s.get("headers"), dict) else {})),
        "url": isinstance(s.get("url"), str)} for name, s in servers.items()
        if isinstance(s, dict)]}


def _read_cmdline(pid):
    try:
        with open(os.path.join(PROC_DIR, str(pid), "cmdline"), "rb") as f:
            raw = f.read(1 << 20)
    except OSError:
        return None
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def _stat_field(pid, n):
    """Field n (from 1, as in proc(5)) of /proc/<pid>/stat as an int, or None."""
    try:
        with open(os.path.join(PROC_DIR, str(pid), "stat"), "rb") as f:
            raw = f.read(4096).decode("utf-8", "replace")
    except OSError:
        return None
    rest = raw[raw.rfind(")") + 1:].split()   # comm may hold spaces and ")"
    try:
        return int(rest[n - 3])
    except (IndexError, ValueError):
        return None


def _proc_started(pid):
    """When process pid started (local time, TIME format), or None."""
    ticks = _stat_field(pid, 22)
    try:
        with open(os.path.join(PROC_DIR, "stat"), "rb") as f:
            btime = next((int(ln.split()[1]) for ln in f.read(1 << 16).split(b"\n")
                          if ln.startswith(b"btime ")), None)
        hz = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None
    if ticks is None or btime is None or not hz:
        return None
    return datetime.datetime.fromtimestamp(btime + ticks / hz).strftime(TIME)


def bridge_of(pid):
    """{"pid", "name" (its --name or None)} of the "claude remote-control"
    process among pid's nearest ancestors, or None."""
    p = pid
    for _ in range(BRIDGE_DEPTH):
        p = _stat_field(p, 4)   # the parent
        if not p or p <= 1:
            return None
        args = _read_cmdline(p)
        if not args or not is_claude(args) or "remote-control" not in args[1:3]:
            continue
        name = None
        for i, a in enumerate(args):
            if a == "--name" and i + 1 < len(args):
                name = args[i + 1]
            elif a.startswith("--name="):
                name = a.split("=", 1)[1]
        return {"pid": p, "name": name.strip() or None if isinstance(name, str) else None}
    return None


def _tmux(*args, sock=None, env=None):
    """tmux's output, or None when it fails. sock: the server's socket (else the one
    the client's environment names); env: the environment for the tmux client (so tmux
    resolves its default socket itself, checking its folder's owner and mode), and for
    the server when a new-session starts one: in a systemd scope of its own when cck
    runs as a systemd service, so it does not end with the service."""
    cmd = ("tmux",) + (("-S", sock) if sock else ()) + args
    if env is not None and args[:1] == ("new-session",) \
            and os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        cmd = ("systemd-run", "--user", "--scope", "--quiet", "--collect") + cmd
        env = dict({k: os.environ[k] for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
                    if k in os.environ}, **env)   # systemd-run needs them
    try:
        return subprocess.run(cmd, check=True, capture_output=True, text=True, env=env,
                              timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _tmux_on(sock, *args, env=None):
    """_tmux on server sock, or (env) the one environment env names; neither: the one
    cck's environment names."""
    kw = dict(({"sock": sock} if sock else {}), **({"env": env} if env is not None else {}))
    return _tmux(*args, **kw)


def socket_of(pid):
    """The socket of the tmux server process pid runs under (its TMUX variable), or
    None: a pane id (%4) means something only on its own server, and cck may run
    without TMUX or TMUX_TMPDIR (as a systemd service). Only a socket this user owns:
    another user's file named in TMUX is not used (cck then asks its own default
    server, and _pane_shell's and input_box's ancestor checks refuse a pane that is
    not pid's)."""
    tmux = (_read_environ(pid) or {}).get("TMUX", "") if isinstance(pid, int) else ""
    path = tmux.split(",", 1)[0]
    if not path.startswith("/"):
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    return path if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid() else None


def detach_keys():
    """'Ctrl-a d': the keys that detach from tmux, by its prefix (else Ctrl-b)."""
    p = _tmux("show-options", "-gv", "prefix") or "C-b"
    return ("Ctrl-" + p[2:] if p.startswith("C-") else p) + " d"


def go_to_pane(tmux):
    """Show tmux pane tmux ("0:@0.%0", a session's tmux field): in the tmux
    client cck runs in (None), or, when cck is not in tmux, the argv of a
    "tmux attach-session" for cck to run in its own terminal (a list); a str
    says why it cannot."""
    if not isinstance(tmux, str) or "%" not in tmux:
        return "it does not run in tmux"
    pane = "%" + tmux.rsplit("%", 1)[1]
    where = _tmux("display-message", "-p", "-t", pane, "#{session_id} #{window_id}")
    if not where or len(where.split()) != 2:
        return "tmux pane %s no longer exists" % pane
    session, window = where.split()
    inside = bool(os.environ.get("TMUX"))
    steps = ((("switch-client", "-t", session),) if inside else ()) + (
        ("select-window", "-t", window), ("select-pane", "-t", pane))
    for args in steps:
        if _tmux(*args) is None:
            return "tmux could not go to pane %s" % pane
    if inside:
        return None
    return ["tmux", "attach-session", "-t", session, ";", "display-message", "-d", "5000",
            "cck: %s goes back to cck" % detach_keys()]


# "  -c, --continue   ...", "  --model <model>  ...", "  -r, --resume [value] ..."
_HELP_OPTION = re.compile(r"^  ((?:-[A-Za-z], )?--[\w-]+(?:, --[\w-]+)*)(?: ([<\[][^>\]]*[>\]]))?")
# Options that start or pick a conversation: a restart resumes this one instead.
_NOT_KEPT = {"-c", "--continue", "-r", "--resume", "--session-id", "--fork-session",
             "--from-pr", "-p", "--print"}
_help_memo = {}


def parse_help_options(text):
    """{option: "flag" | "one" | "many" | "optional"} from claude --help."""
    out = {}
    for line in text.splitlines() if isinstance(text, str) else []:
        m = _HELP_OPTION.match(line)
        if not m:
            continue
        arg = m.group(2) or ""
        kind = "flag" if not arg else "optional" if arg.startswith("[") else \
            "many" if arg.endswith("...>") else "one"
        for name in m.group(1).split(", "):
            out[name] = kind
    return out


def claude_options():
    """parse_help_options of this claude's --help (memoized), or {} when it cannot run."""
    if "opts" not in _help_memo:
        text = sources.run_claude(["--help"], timeout=20)
        _help_memo["opts"] = parse_help_options(text) if isinstance(text, str) else {}
    return _help_memo["opts"]


def resume_argv(argv, session_id, opts):
    """argv of an interactive claude made to resume session_id: its options
    kept, except those that pick a conversation, and its prompt dropped (it is
    in the conversation already); or why it cannot be read safely."""
    out, i = [argv[0]], 1
    while i < len(argv):
        a = argv[i]
        if a == "--":
            break   # the rest is the prompt
        if not a.startswith("-") or a == "-":
            i += 1   # the first prompt
            continue
        name = a.split("=", 1)[0]
        kind = opts.get(name)
        if kind is None:
            return "it was started with %s, an option cck does not know" % name
        take = 0
        if "=" not in a:
            rest = argv[i + 1:]
            if kind in ("one",) and rest:
                take = 1
            elif kind in ("many", "optional"):
                while take < len(rest) and not rest[take].startswith("-") \
                        and (kind == "many" or take == 0):
                    take += 1
        if name not in _NOT_KEPT:
            out += argv[i:i + 1 + take]
        i += 1 + take
    return out + ["--resume", session_id]


WRAPPER_ENV = "CCK_WRAPPER"   # cck claude sets it to its pid in the claude it runs
# Terminal variables of the old terminal that a new tmux pane sets itself, or that
# would point at the old terminal.
TERMINAL_VARS = ("TERM", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "WINDOWID",
                 "TMUX", "TMUX_PANE", "SSH_TTY", "STY", "VTE_VERSION", "KONSOLE_VERSION",
                 "WT_SESSION", "ITERM_SESSION_ID", "TERM_SESSION_ID", "GNOME_TERMINAL_SCREEN")
# Run in a new tmux pane: the saved environment (but the pane's own TMUX*, TERM and
# COLORTERM), the saved folder, then the user's shell; the file is deleted first.
LAUNCH = ("import json,os,sys\n"
          "p=sys.argv[1]\n"
          "f=open(p);d=json.load(f);f.close();os.unlink(p)\n"
          "e=d['env']\n"
          "e.update({k:v for k,v in os.environ.items() if k.startswith('TMUX') "
          "or k in ('TERM','COLORTERM')})\n"
          "os.chdir(d['cwd'])\n"
          "sh=e.get('SHELL') or '/bin/sh'\n"
          "os.execve(sh,[sh],e)\n")


# restart_plan's reasons after which the user can restart it by hand (manual_command):
# it runs in a terminal of its own, not under something that would start it again
_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
_ESC = re.compile(r"\x1b(\[[0-9;:?]*[A-Za-z]|\][^\x07\x1b]*(\x07|\x1b\\)|.)")
BOX_EMPTY, BOX_TEXT = "empty", "text"


def _plain(line):
    return _ESC.sub("", line)


def _typed(line):
    """line (with SGR codes) without its dim parts (a placeholder or a suggestion) and
    without escape codes."""
    out, dim, pos = [], False, 0
    for m in _SGR.finditer(line):
        if not dim:
            out.append(line[pos:m.start()])
        codes = m.group(1).split(";") if m.group(1) else ["0"]
        i = 0
        while i < len(codes):
            c = codes[i]
            if c in ("38", "48", "58") and i + 1 < len(codes):
                # a colour: 5;n or 2;r;g;b follow (a 2 there is not dim)
                i += {"5": 2, "2": 4}.get(codes[i + 1], 1)
            elif c == "2":
                dim = True
            elif c in ("0", "22"):
                dim = False
            i += 1
        pos = m.end()
    if not dim:
        out.append(line[pos:])
    return _plain("".join(out))


def parse_input_box(screen):
    """BOX_EMPTY, BOX_TEXT (unsent text) or None (no input box seen) of a claude's
    screen as tmux capture-pane -e shows it: the box is the lines between its last two
    rules (lines of ─ only), the first starting with ❯; dim text in it is a placeholder
    or a suggestion, not typed."""
    lines = screen.split("\n")
    rules = [i for i, ln in enumerate(lines)
             if len(_plain(ln).strip()) >= 10 and set(_plain(ln).strip()) == {"─"}]
    if len(rules) < 2 or rules[-1] - rules[-2] < 2:
        return None
    box = lines[rules[-2] + 1:rules[-1]]
    first = _typed(box[0]).lstrip()
    if not first.startswith("❯"):
        return None
    rest = [first[1:]] + [_typed(ln) for ln in box[1:]]
    return BOX_TEXT if any(x.strip() for x in rest) else BOX_EMPTY


def input_box(tmux, pid=None):
    """BOX_EMPTY, BOX_TEXT or None (cannot be read: no tmux pane, the pane is in copy
    mode, or no claude input box on its screen, e.g. a dialog) of the claude (pid) in
    tmux pane tmux ("0:@0.%0"). With pid, also None unless the pane's shell is one
    of pid's nearest ancestors (its parent, or cck claude's): a pane id means something
    only on its own server, and cck may ask another server that has a pane of that id
    (no socket known for pid)."""
    if not isinstance(tmux, str) or "%" not in tmux:
        return None
    pane, sock = "%" + tmux.rsplit("%", 1)[1], socket_of(pid)
    info = (_tmux_on(sock, "display-message", "-p", "-t", pane,
                     "#{pane_in_mode} #{pane_pid}") or "").split()
    if len(info) != 2 or info[0] != "0":
        return None
    if pid is not None and not (isinstance(pid, int) and info[1].isdigit()
                                and int(info[1]) in _ancestors(pid)):
        return None
    screen = _tmux_on(sock, "capture-pane", "-p", "-e", "-t", pane)
    return parse_input_box(screen) if screen else None


NOT_IN_TMUX = "it does not run in tmux or under cck claude"
NO_TMUX_TO_MOVE = ("its remote-control does not run in tmux, and tmux is not installed to "
                   "move it there")
BY_HAND = (NOT_IN_TMUX, NO_TMUX_TO_MOVE)


def restart_plan(pid, tmux, session_id=None):
    """How to restart session pid in tmux pane tmux ("0:@0.%0"): its
    remote-control (run again, it reconnects), or a claude started in the pane
    (exited, then "claude --resume <session_id>"): {"pid", "argv", "cwd",
    "pane", "shell", "kind": "bridge" | "claude", "via": "tmux"}; a claude run by
    cck claude ("via": "wrapper", "wrapper": its pid); a remote-control started
    from a shell outside tmux ("via": "move": into a new tmux session, "session":
    the name asked for); or the reason it cannot."""
    bridge = bridge_of(pid)
    if bridge is None:
        return _claude_plan(pid, tmux, session_id)
    if not isinstance(tmux, str) or "%" not in tmux:
        return _move_plan(bridge)
    pane, shell = _pane_shell(tmux, bridge["pid"])
    if shell is None:
        return "its remote-control is not the command of tmux pane %s" % pane
    argv = _read_cmdline(bridge["pid"])
    cwd = _read_cwd(bridge["pid"])
    if not argv or cwd is None:
        return "its remote-control cannot be read"
    return {"pid": bridge["pid"], "argv": argv, "cwd": cwd, "pane": pane, "shell": shell,
            "kind": "bridge", "via": "tmux", "socket": socket_of(bridge["pid"])}


def _ancestors(pid, depth=BRIDGE_DEPTH):
    """pid's parent, its parent, ... (at most depth, none past pid 1)."""
    out, p = [], pid
    for _ in range(depth):
        p = _stat_field(p, 4)
        if not p:
            break
        out.append(p)
        if p <= 1:
            break
    return out


def _pane_shell(tmux, pid):
    """(pane "%4" of tmux "0:@3.%4", the pid of its shell when that is pid's parent,
    else None)."""
    pane = "%" + tmux.rsplit("%", 1)[1]
    shell = _tmux_on(socket_of(pid), "display-message", "-p", "-t", pane, "#{pane_pid}")
    if not shell or not shell.isdigit() or _stat_field(pid, 4) != int(shell):
        return pane, None
    return pane, int(shell)


def _proc_link(pid, *parts):
    """Where /proc/<pid>/<parts> points (cwd, fd/0), or None."""
    try:
        return os.readlink(os.path.join(PROC_DIR, str(pid), *parts))
    except OSError:
        return None


def _read_cwd(pid):
    return _proc_link(pid, "cwd")


def _read_environ(pid):
    """{name: value} of process pid's environment, or None (bytes kept as surrogates)."""
    try:
        with open(os.path.join(PROC_DIR, str(pid), "environ"), "rb") as f:
            raw = f.read(1 << 22)
    except OSError:
        return None
    out = {}
    for item in raw.split(b"\0"):
        k, eq, v = item.partition(b"=")
        if eq and k:
            out[os.fsdecode(k)] = os.fsdecode(v)
    return out


def wrapped_by_itself(wrapper):
    """Was this process started, through no claude, by cck claude pid wrapper (a
    claude script that runs cck claude again, with or without exec)?"""
    p = os.getppid()
    for _ in range(16):
        if not p or p <= 1:
            return False
        if str(p) == str(wrapper):
            return True
        args = _read_cmdline(p)
        if args and is_claude(args):
            return False   # cck claude typed in a claude's shell: a new session
        p = _stat_field(p, 4)
    return False


def wrapper_of(pid):
    """The pid of the cck claude that runs claude pid (its parent, which put its own
    pid in claude's CCK_WRAPPER), or None."""
    parent = _stat_field(pid, 4)
    env = _read_environ(pid) or {}
    if parent and parent > 1 and env.get(WRAPPER_ENV) == str(parent):
        return parent
    return None


def tmux_name(name):
    """The tmux session a moved remote-control asks for: cck-<its --name>."""
    return "cck-" + (re.sub(r"[^A-Za-z0-9_-]+", "-", name or "").strip("-")
                     or "remote-control")


def _move_plan(bridge):
    """restart_plan of a remote-control typed into a shell outside tmux."""
    pid = bridge["pid"]
    # Ctrl-C reaches it the same way only when it is the foreground job of a terminal:
    # not under a supervisor (systemd, a script) that would start it again
    if not _stat_field(pid, 7) or _stat_field(pid, 5) != pid or _stat_field(pid, 8) != pid:
        return "its remote-control does not run in tmux, and was not started from a " \
               "terminal's shell"
    if shutil.which("tmux") is None:
        return NO_TMUX_TO_MOVE
    if _state(pid) == "T":
        return "its remote-control is stopped (Ctrl-Z): fg it first"
    argv, cwd = _read_cmdline(pid), _read_cwd(pid)
    if not argv or cwd is None or _read_environ(pid) is None:
        return "its remote-control cannot be read"
    tty = _proc_link(pid, "fd", "0")
    return {"pid": pid, "argv": argv, "cwd": cwd, "kind": "bridge", "via": "move",
            "session": tmux_name(bridge.get("name")),
            "tty": tty if isinstance(tty, str) and tty.startswith("/dev/pts/") else None}


def resume_command(pid, session_id):
    """(argv of claude pid made to resume session_id, its cwd), or why not. A
    conversation with no transcript yet (nothing typed) cannot be resumed: claude
    starts again without --resume (nothing is lost)."""
    if not isinstance(session_id, str) or not re.match(r"^[0-9a-f-]{8,}$", session_id):
        return "its conversation id is not known"
    argv, cwd = _read_cmdline(pid), _read_cwd(pid)
    if not argv or cwd is None:
        return "its command cannot be read"
    if os.path.basename(argv[0]) != "claude" or any(
            a in ("remote-control", "-p", "--print") for a in argv[1:]):
        return "it was not started as an interactive claude"
    opts = claude_options()
    if not opts:
        return "claude --help could not be read, so its options cannot be kept"
    new = resume_argv(argv, session_id, opts)
    if isinstance(new, str):
        return new
    if sources.transcript_path(cwd, session_id) is None:
        new = new[:-2]   # resume_argv ends with --resume <id>
    return new, cwd


def manual_command(pid, session_id):
    """What to run by hand, after quitting session pid, to start it again: "cd <its
    folder> && <its remote-control>", or the same for claude --resume <session_id>;
    None when it cannot be read."""
    if not isinstance(pid, int):
        return None
    bridge = bridge_of(pid)
    if bridge is not None:
        argv, cwd = _read_cmdline(bridge["pid"]), _read_cwd(bridge["pid"])
    else:
        r = resume_command(pid, session_id)
        argv, cwd = r if isinstance(r, tuple) else (None, None)
    if not argv or cwd is None:
        return None
    return "cd %s && %s" % (shlex.quote(cwd), shlex.join(argv))


def _claude_plan(pid, tmux, session_id):
    """restart_plan of a claude run by cck claude, or typed into a tmux pane's shell."""
    wrapper = wrapper_of(pid)
    if wrapper is None and (not isinstance(tmux, str) or "%" not in tmux):
        return NOT_IN_TMUX
    r = resume_command(pid, session_id)
    if isinstance(r, str):
        return r
    argv, cwd = r
    if wrapper is not None:
        return {"pid": pid, "argv": argv, "cwd": cwd, "kind": "claude", "via": "wrapper",
                "wrapper": wrapper}
    pane, shell = _pane_shell(tmux, pid)
    if shell is None:
        return "it is not the command typed into tmux pane %s" % pane
    return {"pid": pid, "argv": argv, "cwd": cwd, "pane": pane, "shell": shell,
            "kind": "claude", "via": "tmux", "socket": socket_of(pid)}


def _state(pid):
    """The state letter of process pid (R, S, T stopped, Z zombie...), None when gone,
    "" when unreadable."""
    try:
        with open(os.path.join(PROC_DIR, str(pid), "stat"), "rb") as f:
            raw = f.read(4096)
    except OSError:
        return "" if os.path.isdir(os.path.join(PROC_DIR, str(pid))) else None
    return (raw[raw.rfind(b")") + 1:].split()[:1] or [b""])[0].decode("ascii", "replace")


def _running(pid):
    """Is process pid there and not a zombie (exited, its parent has not reaped it yet)?"""
    return _state(pid) not in (None, "Z")


def _stop(pid, press, wait, every, what, tail="nothing started"):
    """press() (None, or what went wrong) until process pid is gone: at once, then each
    every seconds. None, or what went wrong."""
    end = time.monotonic() + wait
    again, first = 0.0, True
    while first or _running(pid):
        now = time.monotonic()
        if now > end:
            return "%s did not stop within %d s; %s" % (what, wait, tail)
        if first or now >= again:
            first = False
            err = press()
            if err:
                return err
            again = now + every
        time.sleep(0.2)
    return None


def _children(pid):
    try:
        with open(os.path.join(PROC_DIR, str(pid), "task", str(pid), "children")) as f:
            return [int(x) for x in f.read().split()]
    except (OSError, ValueError):
        return []


def restart(plan, wait=15.0):
    """Restart what plan (see restart_plan) runs: a remote-control reconnects its
    sessions, a claude resumes its conversation. None, or what went wrong."""
    via = plan.get("via", "tmux")
    if via == "wrapper":
        return _restart_wrapped(plan, wait)
    if via == "move":
        return _restart_moved(plan, wait)
    return _restart_in_pane(plan, wait)


def _restart_in_pane(plan, wait):
    """Ctrl-C what plan runs in its tmux pane until it stops, then run plan's command
    there."""
    # An interactive claude exits on a second Ctrl-C (a first one clears a draft
    # or asks again): send two, and two more each second and a half it still runs.
    presses = 2 if plan.get("kind") == "claude" else 1
    what = "claude" if plan.get("kind") == "claude" else "remote-control"

    def press():
        for k in range(presses):
            if _tmux_on(plan.get("socket"), "send-keys", "-t", plan["pane"], "C-c") is None:
                return "tmux could not send Ctrl-C to pane %s" % plan["pane"]
            if k + 1 < presses:
                time.sleep(0.3)
        return None
    err = _stop(plan["pid"], press, wait, 1.5 if presses > 1 else wait + 1, what)
    return err or _type_command(plan, what)


def _type_command(plan, what):
    """Type plan's command (cd first when the pane's shell is elsewhere) into its pane."""
    here = _read_cwd(plan["shell"])
    cmd = " ".join(shlex.quote(a) for a in plan["argv"])
    if here != plan["cwd"]:
        cmd = "cd %s && %s" % (shlex.quote(plan["cwd"]), cmd)
    sock, env = plan.get("socket"), plan.get("tmux_env")
    if _tmux_on(sock, "send-keys", "-t", plan["pane"], "-l", cmd, env=env) is None \
            or _tmux_on(sock, "send-keys", "-t", plan["pane"], "Enter", env=env) is None:
        return "%s stopped, but tmux could not start it again: run %s" % (what, cmd)
    return None


def _wrap_request_path(wrapper):
    return os.path.join(_private_dir(), "wrap-%d.json" % wrapper)


def take_wrap_request(wrapper, child=None):
    """For cck claude (pid wrapper): (argv, cwd, when cck wrote it) cck asked it to run
    in place of its claude child, removed; None when there is none; why not, when it
    is not for child or too old (a cck that died after writing it)."""
    try:
        path = _wrap_request_path(wrapper)
    except OSError:
        return None
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    finally:
        _unlink(path)
    ok = isinstance(data, dict) and isinstance(data.get("argv"), list) and data["argv"] \
        and all(isinstance(a, str) for a in data["argv"]) and isinstance(data.get("cwd"), str)
    if not ok or data.get("pid") != child:
        return "the request is not for this claude"
    if not isinstance(data.get("time"), (int, float)) or abs(time.time() - data["time"]) > 30:
        return "the request is too old"
    return data["argv"], data["cwd"], data["time"]


def _write_private(data, name=None):
    """data as JSON in a new 0600 file in cck's restart folder (named name, else a new
    name): its path. OSError when it cannot."""
    fd, tmp = tempfile.mkstemp(prefix="launch-", suffix=".json", dir=_private_dir())
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        if name:
            os.replace(tmp, os.path.join(os.path.dirname(tmp), name))
            return os.path.join(os.path.dirname(tmp), name)
    except OSError:
        _unlink(tmp)
        raise
    return tmp


def _restart_wrapped(plan, wait):
    """Hand cck claude the command to run (plan's, as the question showed it) and ask it
    (SIGUSR1) to stop its claude and run that; done once the old claude is gone and the
    wrapper runs a new one."""
    wrapper, pid = plan["wrapper"], plan["pid"]
    if wrapper_of(pid) != wrapper:
        return "it no longer runs under cck claude; nothing done"
    try:
        req = _write_private({"pid": pid, "argv": plan["argv"], "cwd": plan["cwd"],
                              "time": time.time()}, "wrap-%d.json" % wrapper)
        os.kill(wrapper, signal.SIGUSR1)
    except OSError as e:
        _unlink(_wrap_request_path(wrapper))
        return "cck claude could not be asked to restart it (%s)" % e.strerror
    try:
        return _wait_wrapped(pid, wrapper, wait)
    finally:
        _unlink(req)   # read by the wrapper, or not wanted any more


def _wait_wrapped(pid, wrapper, wait):
    err = _stop(pid, lambda: None, wait, wait + 1, "claude",
                tail="cck claude cancelled the restart")
    if err:
        return err
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if not _running(wrapper):
            return "claude stopped, and cck claude exited without starting it again"
        if any(c != pid for c in _children(wrapper)):
            return None
        time.sleep(0.2)
    return "claude stopped, but cck claude did not start it again within 10 s"


PRIVATE_KEEP = 600   # s: a file left there longer (cck or a pane died) is removed


def _private_dir():
    """cck's restart folder (0700), with files older than PRIVATE_KEEP removed: a
    launch file holds a whole environment."""
    d = os.path.join(sources.cache_dir(), "restart")
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    now = time.time()
    for name in os.listdir(d):
        path = os.path.join(d, name)
        try:
            if now - os.lstat(path).st_mtime > PRIVATE_KEEP:
                os.unlink(path)
        except OSError:
            pass
    return d


# spaces, not tabs: tmux prints a tab as _ when its environment has no UTF-8 locale
NEW_SESSION_FORMAT = "#{pane_id} #{pane_pid} #{session_name}"


def _restart_moved(plan, wait):
    """Make a tmux session whose shell has the remote-control's environment and folder,
    then Ctrl-C the remote-control (its process group, as a typed Ctrl-C) and type its
    command into the new pane. Nothing is stopped when tmux cannot start."""
    pid = plan["pid"]
    env = _read_environ(pid)
    if env is None:
        return "its remote-control cannot be read; nothing done"
    env = {k: v for k, v in env.items() if k not in TERMINAL_VARS}
    try:   # 0600: the environment may hold secrets; never on a command line
        launch = _write_private({"env": env, "cwd": plan["cwd"]})
    except OSError as e:
        return "cck could not save its environment (%s); nothing done" % e.strerror
    # every tmux call with the remote-control's environment (TMUX gone, TMUX_TMPDIR
    # kept): tmux picks the server its own shell would, checking that socket folder's
    # owner and mode itself, and a server this starts gets that environment (not that
    # of cck, e.g. a systemd service's)
    name = plan.get("session")
    if not name or _tmux("has-session", "-t", "=" + name, env=env) is not None:
        name = None   # taken: tmux picks one
    out = _tmux("new-session", "-d", "-P", "-F", NEW_SESSION_FORMAT,
                "-c", plan["cwd"], *(("-s", name) if name else ()),
                # -I: the pane starts in the remote-control's folder, whose json.py
                # (or os.py) must not be imported by the launcher
                sys.executable, "-I", "-c", LAUNCH, launch, env=env)
    parts = (out or "").split(" ", 2)
    if len(parts) != 3 or not parts[1].isdigit():
        _unlink(launch)
        return "tmux could not start a session for it; nothing done"
    pane, shell, session = parts[0], int(parts[1]), parts[2]
    err = _stop(pid, lambda: _killpg(pid), wait, wait + 1, "remote-control")
    if err:
        _tmux("kill-session", "-t", "=" + session, env=env)
        _unlink(launch)
        return err
    plan["session"] = session
    err = _type_command(dict(plan, pane=pane, shell=shell, socket=None, tmux_env=env),
                        "remote-control")
    if err:
        return err + " (in tmux session %s)" % session
    if plan.get("tty"):
        try:
            with open(plan["tty"], "w") as f:
                f.write("\ncck: remote-control moved to tmux session %s "
                        "(tmux attach -t %s)\n" % (session, shlex.quote(session)))
        except OSError:
            pass
    return None


def _killpg(pid):
    try:
        os.killpg(pid, signal.SIGINT)
    except ProcessLookupError:
        return None
    except OSError as e:
        return "remote-control could not be sent Ctrl-C (%s)" % e.strerror
    return None


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def find_sessions():
    """The running remote-control sessions (dicts), oldest first; a
    bg-pty-host wrapper with the same --mcp-config counts once."""
    try:
        pids = sorted(int(p) for p in os.listdir(PROC_DIR) if p.isdigit())
    except OSError:
        return []
    found = {}
    for pid in pids:
        args = _read_cmdline(pid)
        info = parse_cmdline(args) if args else None
        if info is None:
            continue
        wrapper = any("bg-pty-host" in a for a in args[:3])
        old = found.get(info["mcp_config"])
        if old is None or (old["wrapper"] and not wrapper):
            found[info["mcp_config"]] = dict(info, pid=pid, wrapper=wrapper)
    out = []
    for info in found.values():
        try:
            started = datetime.datetime.fromtimestamp(
                os.stat(info["mcp_config"]).st_mtime).strftime(TIME)
        except OSError:   # its bridge-spawn folder is gone: when the process started
            started = _proc_started(info["pid"])
        try:
            size = os.stat(info["append_file"]).st_size if info["append_file"] else None
        except OSError:
            size = None
        try:
            cwd = os.readlink(os.path.join(PROC_DIR, str(info["pid"]), "cwd"))
        except OSError:
            cwd = None
        out.append({"pid": info["pid"], "cwd": cwd, "mcp_config": info["mcp_config"],
                    "append_file": info["append_file"],
                    "allowed": list(dict.fromkeys(
                        s for s in map(short_tool, info["allowed"]) if s)),
                    "session_id": info["session_id"], "started": started,
                    "mcp": read_mcp_summary(info["mcp_config"]), "append_bytes": size,
                    "bridge": bridge_of(info["pid"])})
    for s in out:
        b = s["bridge"]
        s["siblings"] = sum(1 for x in out if x["bridge"] and x["bridge"]["pid"] == b["pid"]) \
            if b else 0
    out.sort(key=lambda s: (s["started"] or "", s["pid"]))
    return out


def bridge_words(sess, short=False):
    """'started by remote-control cck (2 sessions)' (short: 'remote-control
    cck'; without a --name 'remote-control pid 1234'), or None."""
    b = sess.get("bridge") if isinstance(sess, dict) else None
    if not b:
        return None
    who = "remote-control " + (b.get("name") or "pid %s" % b.get("pid"))
    if short:
        return who
    n = sess.get("siblings") or 0
    return "started by %s%s" % (who, " (%d sessions)" % n if n > 1 else "")


def ended_count(sessions=None):
    """How many bridge-spawn folders belong to no running session."""
    try:
        names = [n for n in os.listdir(sources.bridge_dir())
                 if os.path.isdir(os.path.join(sources.bridge_dir(), n))]
    except OSError:
        return 0
    live = {os.path.basename(os.path.dirname(s["mcp_config"]))
            for s in (find_sessions() if sessions is None else sessions)}
    return sum(1 for n in names if n not in live)


def is_remote(pid):
    """Is process pid a session remote-control started (as find_sessions finds them)?"""
    args = _read_cmdline(pid) if sources._is_int(pid) else None
    return bool(args) and parse_cmdline(args) is not None


def still_running(sess):
    """Is the session's process still the one found (same --mcp-config)?"""
    args = _read_cmdline(sess["pid"])
    info = parse_cmdline(args) if args else None
    return info is not None and info["mcp_config"] == sess["mcp_config"]


def public(sess):
    """A session without its id, url, header values or bridge-spawn paths."""
    b = sess.get("bridge")
    return {"pid": sess["pid"], "cwd": sess["cwd"], "started": sess["started"],
            "bridge": {"pid": b["pid"], "name": b["name"]} if b else None,
            "siblings": sess.get("siblings", 0),
            "allowed": list(sess["allowed"]), "mcp": sess["mcp"],
            "append_prompt": sess["append_file"] is not None,
            "append_bytes": sess["append_bytes"]}


def label(sess, name=None, short=False):
    """'remote-control <name>' or 'remote-control session started 10:32'
    (short: 'remote-control 10:32')."""
    if name:
        return "remote-control " + name
    try:
        t = datetime.datetime.strptime(sess.get("started"), TIME)
    except (TypeError, ValueError):
        return "remote-control session"
    return ("remote-control " if short else "remote-control session started ") + (
        t.strftime("%H:%M" if t.date() == datetime.date.today() else "%b %d %H:%M"))


# ---------------------------------------------------------------- measuring

def _args(sess, with_prompt):
    args = ["-p", "--no-session-persistence", "--output-format", "stream-json",
            "--verbose", "--strict-mcp-config", "--mcp-config", sess["mcp_config"]]
    if with_prompt:
        args += ["--append-system-prompt-file", sess["append_file"]]
    return args + ["--settings", sources.CONTEXT_NO_HOOKS, "/context"]


def _digest(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read(sources.MAX_FILE_BYTES)).hexdigest()
    except OSError:
        return None


def _key(sess):
    """A hash of what a measurement depends on."""
    h = hashlib.sha256()
    cwd = sess["cwd"] or ""
    for v in (_digest(sess["mcp_config"]),
              _digest(sess["append_file"]) if sess["append_file"] else None, cwd,
              _digest(os.path.join(cwd, ".claude", "settings.local.json")),
              _digest(os.path.join(cwd, ".claude", "settings.json")),
              _digest(os.path.join(sources.claude_dir(), "settings.json")),
              sources.claude_bin(), sources._bin_stamp()):
        h.update(json.dumps(v, default=str).encode("utf-8"))
    return h.hexdigest()[:32]


def cache_path(cwd):
    return sources._dir_cache("remote", cwd)


def history(cwd):
    """The cached measurements of folder cwd, oldest first."""
    data = sources.read_json(cache_path(cwd)) if cwd else UNKNOWN
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION \
            or data.get("cwd") != cwd or not isinstance(data.get("history"), list):
        return []
    return [h for h in data["history"] if isinstance(h, dict)]


def _save(cwd, entry):
    hist = [h for h in history(cwd) if h.get("key") != entry["key"]] + [entry]
    sources._write_cache(cache_path(cwd), json.dumps({
        "version": CACHE_VERSION, "cwd": cwd, "history": hist[-HISTORY_KEEP:]}, indent=1))


def _median(vals):
    return round(statistics.median(vals)) if vals else None


def _spread(vals):
    return max(vals) - min(vals) if vals else None


def summarize(runs_with, runs_without):
    """A measurement from the parsed /context runs (UNKNOWN: a failed run)."""
    ok_with = [r for r in runs_with if isinstance(r, dict)]
    ok_without = [r for r in runs_without if isinstance(r, dict)]
    status = None
    for r in ok_without + ok_with:
        for s in r.get("servers") or []:
            if sources.mcp_tool_prefix(s.get("name", "")) == REMOTE_SERVER:
                status = s.get("status")
    per = {}
    for r in ok_without or ok_with:
        for t in r.get("tools") or []:
            s = short_tool(t["name"]) if t.get("server") == REMOTE_SERVER else None
            if s:
                per.setdefault(s, []).append(t["tokens"])
    tools = {s: _median(vals) for s, vals in per.items()}
    tw = [r["total"] for r in ok_with]
    tn = [r["total"] for r in ok_without]
    if not ok_with and not ok_without:
        st = "failed"
    elif tools:
        st = "ok"
    elif status is None:
        st = "left out"    # not even listed (see LEFT_OUT)
    elif status != "connected":
        st = "not connected: %s" % status
    else:
        st = "no tools"
    return {"tools": tools, "status": st, "server_status": status,
            # Not below 0: a prompt smaller than the run-to-run noise.
            "append_tokens": max(0, _median(tw) - _median(tn)) if tw and tn else None,
            "totals": {"with_prompt": tw, "without": tn},
            "spread": {"with_prompt": _spread(tw), "without": _spread(tn)},
            "instructions": _median([c["tokens"] for r in ok_without
                                     for c in r.get("categories") or []
                                     if c.get("name") == "MCP server instructions"]),
            "failed_runs": len(runs_with) + len(runs_without) - len(ok_with) - len(ok_without)}


def _deny_in(path):
    """The permissions.deny rules of a settings file; [] when it has none or cannot be read."""
    data = sources.read_json(path)
    perms = data.get("permissions") if isinstance(data, dict) else None
    deny = perms.get("deny") if isinstance(perms, dict) else None
    return list(dict.fromkeys(x for x in deny if isinstance(x, str))) \
        if isinstance(deny, list) else []


def deny_rules(cwd):
    """The permissions.deny rules of the folder's .claude/settings*.json."""
    return list(dict.fromkeys(
        x for name in ("settings.local.json", "settings.json") if cwd
        for x in _deny_in(os.path.join(cwd, ".claude", name))))


def denying(tools, cwd):
    """[(settings file, its rules that deny one of these claude-code-remote tools, the
    tools they deny)] of the user, project, local and the repository's local settings
    of cwd. Not looked at: managed settings, and a file given with remote-control
    --settings (a cck profile)."""
    layers = sources.read_settings_layers(cwd).values()
    # each file on its own: the layers hold the two local files merged, and only one path
    paths = [x.path for x in layers if not x.same_as_user] + [
        os.path.join(cwd, ".claude", "settings.local.json")]
    found = [(p, [r for r in _deny_in(p) if any(denied(t, [r]) for t in tools)])
             for p in dict.fromkeys(paths)]
    return [(p, rules, [t for t in tools if denied(t, rules)]) for p, rules in found if rules]


def denied(tool, rules):
    """Is the claude-code-remote tool (short name) denied by rules?"""
    return any(r in ("mcp__%s__%s" % (REMOTE_SERVER, tool), "mcp__" + REMOTE_SERVER,
                     "mcp__%s__*" % REMOTE_SERVER) for r in rules)


# Measured on 2.1.340: a server named claude-code-remote in --mcp-config is
# dropped silently outside a session remote-control started.
LEFT_OUT = ("Claude Code leaves a server named claude-code-remote out of a /context "
            "run that remote-control did not start")
CHARS_PER_TOKEN = 3.0      # as resolve.CHARS_PER_TOKEN (tool definitions, measured)


def transcript_estimate(sess):
    """{tool: estimated tokens} from the session's own transcript, or {}."""
    sid, cwd = sess.get("session_id"), sess.get("cwd")
    path = sources.transcript_path(cwd, sid) if sid and cwd else None
    data = sources.session_mcp_tools(path) if path else UNKNOWN
    if not isinstance(data, dict):
        return {}
    out = {}
    for name, chars in (data.get("start") or {}).items():
        s = short_tool(name) if name.startswith("mcp__%s__" % REMOTE_SERVER) else None
        if s and isinstance(chars, int):
            out[s] = max(1, round(chars / CHARS_PER_TOKEN))
    return out


_locks = {}
_locks_lock = threading.Lock()
_failed = {}     # key -> {"why"} of a measurement whose every run failed (this process)


def forget_failures():
    """r in the TUI: let failed measurements run again."""
    _failed.clear()


def measure(sess, refresh=False, allow_untrusted=False, run=None, cache_only=False):
    """The (cached) measurement of a running session, or {"why": sentence}.
    run: tests only; cache_only: never run claude."""
    cwd = sess.get("cwd")
    if not cwd or not os.path.isdir(cwd):
        return {"why": "not measured: the session's folder cannot be read"}
    with _locks_lock:
        lock = _locks.setdefault(cwd, threading.Lock())
    with lock:
        key = _key(sess)
        if not refresh:
            hit = next((h for h in reversed(history(cwd)) if h.get("key") == key), None)
            if hit is not None:
                return dict(hit, cached=True)
            if key in _failed:
                return _failed[key]
        if cache_only:
            return {"why": "not measured yet: cck runs /context only in the interactive "
                           "view or with cck remote --measure"}
        if not still_running(sess):
            return {"why": "not measured: the session has ended (its connection details "
                           "work only while it runs)"}
        if not sess.get("append_file"):
            return {"why": "not measured: the session has no appended prompt file, so "
                           "cck cannot tell it apart (not a remote-control session?)"}
        if not all(os.path.isfile(p) for p in (sess["mcp_config"], sess["append_file"])):
            return {"why": "not measured: its mcp.json or appended prompt is gone "
                           "(remote-control removed its bridge-spawn folder while the "
                           "session runs), so /context cannot run with them"}
        if not (allow_untrusted or sources.context_trust(cwd)["auto"]):
            return {"why": "not measured: folder not trusted (m measures anyway, after "
                           "a warning)", "untrusted": True}
        runner = run or sources._run_context
        with_p, without = [], []
        for _ in range(RUNS):
            without.append(runner(cwd, _args(sess, False)))
            with_p.append(runner(cwd, _args(sess, True)))
        entry = summarize(with_p, without)
        if entry["status"] == "failed":
            why = {"why": "not measured: Claude Code's /context failed or timed out in "
                          "all %d runs (r tries again)" % (2 * RUNS)}
            _failed[key] = why    # not again on every refresh, only after r
            return why
        entry["estimated"] = False
        if not entry["tools"]:
            est = transcript_estimate(sess)
            if est:
                entry.update({"tools": est, "estimated": True})
        entry.update({"key": key, "allowed": list(sess["allowed"]),
                      "deny": deny_rules(cwd),
                      "measured_at": datetime.datetime.now(
                          datetime.timezone.utc).strftime(sources._ISO)})
        _save(cwd, entry)
        return dict(entry, cached=False)


def previous(cwd, entry):
    """The measurement before entry in the folder's history, or None."""
    hist = history(cwd)
    keys = [h.get("key") for h in hist]
    if entry.get("key") not in keys:
        return hist[-1] if hist else None
    i = keys.index(entry["key"])
    return hist[i - 1] if i > 0 else None


def remote_total(entry):
    """Tokens of all claude-code-remote tools plus the appended prompt."""
    if not isinstance(entry, dict) or not isinstance(entry.get("tools"), dict) \
            or not entry["tools"]:
        return None
    return sum(entry["tools"].values()) + (entry.get("append_tokens") or 0)


def unapproved(entry, allowed=None):
    """{tool: tokens} of the measured tools not pre-approved."""
    allowed = set(entry.get("allowed") or [] if allowed is None else allowed)
    return {t: n for t, n in (entry.get("tools") or {}).items() if t not in allowed}


def deniable(entry, allowed=None):
    """{tool: tokens} of the tools a suggested profile denies: unapproved without KEEP."""
    return {t: n for t, n in unapproved(entry, allowed).items() if t not in KEEP}


def kept(entry, allowed=None):
    """{tool: tokens} of the tools not pre-approved that the suggestion leaves out."""
    return {t: n for t, n in unapproved(entry, allowed).items() if t in KEEP}


def loss_lines(tools, head):
    """head and what a session cannot do without these tools, one line each; [] when
    LOSES has none of them."""
    out = ["  - %s (%s)" % (LOSES[t][1], t) for t in LOSES if t in tools]
    return [head] + out if out else []


def rule_loss_lines(rules):
    """loss_lines of what deny rules take away (a whole-server rule: everything)."""
    return loss_lines([t for t in LOSES if denied(t, rules)], WITH_DENY)


def server_off_lines():
    """What a session loses with the server turned off: no tool names, short enough to be
    seen above a list on an 80x24 screen."""
    return [WITHOUT_SERVER] + ["  - " + long for _, long in LOSES.values()]


def loss_forms(tools):
    """"loses: a, b, c", then shorter forms ("loses: a +2 more"); [] when LOSES has none."""
    words = [LOSES[t][0] for t in LOSES if t in tools]
    return ["loses: " + ", ".join(words[:k]) + (
        " +%d more" % (len(words) - k) if k < len(words) else "")
        for k in range(len(words), 0, -1)]
