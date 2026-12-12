"""Remote-control sessions (found in /proc; their bridge-spawn files are only
read, and no url, header value or session id is shown or cached) and what
their own MCP server and appended prompt cost (measure)."""

import datetime
import hashlib
import json
import os
import re
import shlex
import statistics
import subprocess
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


def _tmux(*args):
    """tmux's output, or None when it fails."""
    try:
        return subprocess.run(("tmux",) + args, check=True, capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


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


def restart_plan(pid, tmux, session_id=None):
    """How to restart session pid in tmux pane tmux ("0:@0.%0"): its
    remote-control (run again, it reconnects), or a claude started in the pane
    (exited, then "claude --resume <session_id>"): {"pid", "argv", "cwd",
    "pane", "shell", "kind": "bridge" | "claude"}, or the reason it cannot."""
    bridge = bridge_of(pid)
    if bridge is None:
        return _claude_plan(pid, tmux, session_id)
    if not isinstance(tmux, str) or "%" not in tmux:
        return "its remote-control does not run in tmux"
    pane = "%" + tmux.rsplit("%", 1)[1]
    shell = _tmux("display-message", "-p", "-t", pane, "#{pane_pid}")
    if not shell or not shell.isdigit() or _stat_field(bridge["pid"], 4) != int(shell):
        return "its remote-control is not the command of tmux pane %s" % pane
    argv = _read_cmdline(bridge["pid"])
    try:
        cwd = os.readlink(os.path.join(PROC_DIR, str(bridge["pid"]), "cwd"))
    except OSError:
        cwd = None
    if not argv or cwd is None:
        return "its remote-control cannot be read"
    return {"pid": bridge["pid"], "argv": argv, "cwd": cwd, "pane": pane, "shell": int(shell),
            "kind": "bridge"}


def _claude_plan(pid, tmux, session_id):
    """restart_plan of a claude typed into a tmux pane's shell."""
    if not isinstance(tmux, str) or "%" not in tmux:
        return "it does not run in tmux"
    if not isinstance(session_id, str) or not re.match(r"^[0-9a-f-]{8,}$", session_id):
        return "its conversation id is not known"
    pane = "%" + tmux.rsplit("%", 1)[1]
    shell = _tmux("display-message", "-p", "-t", pane, "#{pane_pid}")
    if not shell or not shell.isdigit() or _stat_field(pid, 4) != int(shell):
        return "it is not the command typed into tmux pane %s" % pane
    argv = _read_cmdline(pid)
    try:
        cwd = os.readlink(os.path.join(PROC_DIR, str(pid), "cwd"))
    except OSError:
        cwd = None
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
    return {"pid": pid, "argv": new, "cwd": cwd, "pane": pane, "shell": int(shell),
            "kind": "claude"}


def restart(plan, wait=15.0):
    """Ctrl-C what plan (see restart_plan) runs in its tmux pane until it stops, then
    run plan's command there: a remote-control reconnects its sessions, a claude
    resumes its conversation. None, or what went wrong."""
    # An interactive claude exits on a second Ctrl-C (a first one clears a draft
    # or asks again): send two, and two more each second and a half it still runs.
    presses = 2 if plan.get("kind") == "claude" else 1
    what = "claude" if plan.get("kind") == "claude" else "remote-control"
    end = time.monotonic() + wait
    again, first = 0.0, True
    while first or os.path.exists(os.path.join(PROC_DIR, str(plan["pid"]))):
        now = time.monotonic()
        if now > end:
            return "%s did not stop within %d s; nothing started" % (what, wait)
        if first or now >= again:
            first = False
            for k in range(presses):
                if _tmux("send-keys", "-t", plan["pane"], "C-c") is None:
                    return "tmux could not send Ctrl-C to pane %s" % plan["pane"]
                if k + 1 < presses:
                    time.sleep(0.3)
            again = now + (1.5 if presses > 1 else wait + 1)
        time.sleep(0.2)
    try:
        here = os.readlink(os.path.join(PROC_DIR, str(plan["shell"]), "cwd"))
    except OSError:
        here = None
    cmd = " ".join(shlex.quote(a) for a in plan["argv"])
    if here != plan["cwd"]:
        cmd = "cd %s && %s" % (shlex.quote(plan["cwd"]), cmd)
    if _tmux("send-keys", "-t", plan["pane"], "-l", cmd) is None \
            or _tmux("send-keys", "-t", plan["pane"], "Enter") is None:
        return "%s stopped, but tmux could not start it again: run %s" % (what, cmd)
    return None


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


def deny_rules(cwd):
    """The permissions.deny rules of the folder's .claude/settings*.json."""
    out = []
    for name in ("settings.local.json", "settings.json"):
        data = sources.read_json(os.path.join(cwd, ".claude", name)) if cwd else UNKNOWN
        perms = data.get("permissions") if isinstance(data, dict) else None
        deny = perms.get("deny") if isinstance(perms, dict) else None
        if isinstance(deny, list):
            out += [x for x in deny if isinstance(x, str) and x not in out]
    return out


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
