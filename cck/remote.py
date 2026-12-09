"""Remote-control sessions: what their own MCP server and system prompt cost
(round 3, Task 5).

`claude remote-control` spawns each session with
  --mcp-config ~/.claude/bridge-spawn/<session>-<suffix>/mcp.json
      (only "claude-code-remote", forced alwaysLoad; url and headers are
      tied to that one session),
  --append-system-prompt-file .../append-system-prompt.txt (written for
      cloud containers), and
  --allowedTools=... (the tools remote-control pre-approves).
cck only reads: /proc/<pid>/cmdline and /proc/<pid>/cwd of running
sessions, and the size and the server/header NAMES of those files. It
never writes, moves or deletes anything under ~/.claude/bridge-spawn, never
prints or caches a url or a header value, and never shows or caches a
session id (session_id is kept in memory only, to name the session).

measure() runs Claude Code's /context in the session's folder with only
that mcp.json (--strict-mcp-config, hooks off), 3 times with the appended
prompt and 3 times without: the tokens of each claude-code-remote tool,
and the prompt's tokens as the difference of the totals. This contacts the
remote server, so it runs only for a session that is still running, only
when the folder passes sources.context_trust (or after the user's y), and
its result is cached in ~/.cache/cck/remote/ (numbers and tool names
only).
"""

import datetime
import hashlib
import json
import os
import re
import statistics
import threading

from . import sources
from .model import UNKNOWN

PROC_DIR = "/proc"          # tests point this at a fake /proc
REMOTE_SERVER = "claude-code-remote"
ARTIFACTS_SERVER = "claude-artifacts"
RUNS = 3                    # /context runs per configuration
CACHE_VERSION = 1
HISTORY_KEEP = 5
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{12}")

# Things cck cannot change: the e page and the spec list them as what to
# report to Claude Code.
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
    """Values of the option at args[i]: "--opt=a,b" or "--opt a b ..."
    (up to the next "--option"). Returns (values, next index)."""
    a = args[i]
    if "=" in a:
        return [a.split("=", 1)[1]], i + 1
    vals = []
    j = i + 1
    while j < len(args) and not args[j].startswith("--"):
        vals.append(args[j])
        j += 1
    return vals, j


def is_claude(args):
    """Is this command line Claude Code's own? Its first word names claude
    (claude, ~/.local/bin/claude, ~/.local/share/claude/versions/<v>; the
    bg-pty-host wrapper too), or node/bun running a claude script (an npm
    install). Any other program that merely names a bridge-spawn file is not
    a remote-control session."""
    first = os.path.basename(args[0])
    if first == "claude" or "/claude/" in args[0] or first.startswith("claude"):
        return True
    return first in ("node", "bun", "nodejs") and len(args) > 1 and "claude" in args[1]


def parse_cmdline(args):
    """{"mcp_config", "append_file", "allowed", "session_id"} of a claude
    command line whose --mcp-config lies under ~/.claude/bridge-spawn, else
    None. allowed: the --allowedTools names as given (comma or space
    separated). session_id: memory only (from --session-id/--resume or the
    bridge-spawn folder name), never shown or cached."""
    if not args or not is_claude(args):
        return None
    out = {"mcp_config": None, "append_file": None, "allowed": [], "session_id": None}
    i = 0
    while i < len(args):
        a = args[i]
        opt = a.split("=", 1)[0]
        if opt == "--mcp-config":
            vals, i = _split_values(args, i)
            for v in vals:
                if out["mcp_config"] is None and sources.is_bridge_file(v):
                    out["mcp_config"] = v
            continue
        if opt == "--append-system-prompt-file":
            vals, i = _split_values(args, i)
            if vals and sources.is_bridge_file(vals[0]):
                out["append_file"] = vals[0]
            continue
        if opt in ("--allowedTools", "--allowed-tools"):
            vals, i = _split_values(args, i)
            for v in vals:
                out["allowed"] += [x for x in re.split(r"[,\s]+", v) if x]
            continue
        if opt in ("--session-id", "--resume") and "=" not in a and i + 1 < len(args) \
                and _UUID_RE.match(args[i + 1]):
            out["session_id"] = args[i + 1]
        i += 1
    if out["mcp_config"] is None:
        return None
    if out["session_id"] is None:
        folder = os.path.basename(os.path.dirname(out["mcp_config"]))
        m = _UUID_RE.match(folder)
        out["session_id"] = m.group(0) if m else None
    return out


def short_tool(name):
    """A claude-code-remote tool name without "mcp__claude-code-remote__",
    or None for a tool of another server or a non-MCP tool pattern."""
    head = "mcp__%s__" % REMOTE_SERVER
    if name.startswith(head):
        return name[len(head):] or None
    if name.startswith("mcp__") or "(" in name or not re.match(r"^[a-z0-9_]+$", name):
        return None
    return name   # a bare name (the plan's list): taken as the server's tool


def read_mcp_summary(path):
    """{"servers": [{"name", "type", "always_load", "headers": [names],
    "url": bool}]} of a bridge mcp.json, or {"error": why}. Header values
    and the url are read but never returned."""
    data = sources.read_json(path)
    if data is UNKNOWN or not isinstance(data, dict):
        return {"error": "its mcp.json cannot be read"}
    servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else data
    out = []
    for name, s in servers.items():
        if not isinstance(s, dict):
            continue
        headers = s.get("headers") if isinstance(s.get("headers"), dict) else {}
        out.append({"name": str(name), "type": s.get("type") if isinstance(
            s.get("type"), str) else None, "always_load": s.get("alwaysLoad") is True,
            "headers": sorted(str(h) for h in headers), "url": isinstance(s.get("url"), str)})
    return {"servers": out}


def _file_size(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size


def _read_cmdline(pid):
    try:
        with open(os.path.join(PROC_DIR, str(pid), "cmdline"), "rb") as f:
            raw = f.read(1 << 20)
    except OSError:
        return None
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def _cwd(pid):
    try:
        return os.readlink(os.path.join(PROC_DIR, str(pid), "cwd"))
    except OSError:
        return None


def find_sessions():
    """The running remote-control sessions: [{"pid", "cwd", "mcp_config",
    "append_file", "allowed" (short names, deduplicated), "session_id"
    (memory only), "started" (ISO time of its mcp.json), "mcp" (see
    read_mcp_summary), "append_bytes"}], oldest first. A wrapper process
    (bg-pty-host) with the same --mcp-config counts once."""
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
        if old is not None and not old["wrapper"]:
            continue
        if old is not None and wrapper:
            continue
        found[info["mcp_config"]] = dict(info, pid=pid, wrapper=wrapper)
    out = []
    for info in found.values():
        cwd = _cwd(info["pid"])
        allowed = []
        for a in info["allowed"]:
            s = short_tool(a)
            if s and s not in allowed:
                allowed.append(s)
        try:
            started = datetime.datetime.fromtimestamp(
                os.stat(info["mcp_config"]).st_mtime).strftime("%Y-%m-%dT%H:%M:%S")
        except OSError:
            started = None
        out.append({"pid": info["pid"], "cwd": cwd, "mcp_config": info["mcp_config"],
                    "append_file": info["append_file"], "allowed": allowed,
                    "session_id": info["session_id"], "started": started,
                    "mcp": read_mcp_summary(info["mcp_config"]),
                    "append_bytes": _file_size(info["append_file"])
                    if info["append_file"] else None})
    out.sort(key=lambda s: (s["started"] or "", s["pid"]))
    return out


def ended_count(sessions=None):
    """How many folders under ~/.claude/bridge-spawn belong to no running
    session (listed only; never measured, never touched)."""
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
    """A session as cck shows and prints it: no session id, no url or
    header values, no bridge-spawn paths (they hold the session id)."""
    return {"pid": sess["pid"], "cwd": sess["cwd"], "started": sess["started"],
            "allowed": list(sess["allowed"]), "mcp": sess["mcp"],
            "append_prompt": sess["append_file"] is not None,
            "append_bytes": sess["append_bytes"]}


def label(sess, name=None, short=False):
    """'remote-control <name>' or 'remote-control session started 10:32'
    (short: 'remote-control 10:32')."""
    if name:
        return "remote-control " + name
    when = sess.get("started")
    try:
        t = datetime.datetime.strptime(when, "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        return "remote-control session"
    same_day = t.date() == datetime.date.today()
    return ("remote-control " if short else "remote-control session started ") + (
        t.strftime("%H:%M") if same_day else t.strftime("%b %d %H:%M"))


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
    """What a measurement depends on, hashed (no value is kept in clear):
    the two bridge files, the folder's settings files, claude's binary."""
    h = hashlib.sha256()
    cwd = sess["cwd"] or ""
    for v in (_digest(sess["mcp_config"]), _digest(sess["append_file"]) if sess[
            "append_file"] else None, cwd,
              _digest(os.path.join(cwd, ".claude", "settings.local.json")),
              _digest(os.path.join(cwd, ".claude", "settings.json")),
              _digest(os.path.join(sources.claude_dir(), "settings.json")),
              sources.claude_bin(), sources._bin_stamp()):
        h.update(json.dumps(v, default=str).encode("utf-8"))
    return h.hexdigest()[:32]


def cache_path(cwd):
    return os.path.join(sources.cache_dir(), "remote", hashlib.sha256(
        cwd.encode("utf-8", "replace")).hexdigest()[:32] + ".json")


def history(cwd):
    """The cached measurements of folder cwd, oldest first ([] if none)."""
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
    return int(round(statistics.median(vals))) if vals else None


def summarize(runs_with, runs_without):
    """A measurement from the parsed /context runs (dicts, or UNKNOWN for a
    failed run): {"tools": {short: tokens}, "append_tokens", "totals":
    {"with_prompt": [...], "without": [...]}, "spread": {...}, "status",
    "failed_runs", "instructions"}. status: "ok", or why there is no tool
    list ("not connected: <status>", "failed")."""
    ok_with = [r for r in runs_with if isinstance(r, dict)]
    ok_without = [r for r in runs_without if isinstance(r, dict)]
    failed = len(runs_with) + len(runs_without) - len(ok_with) - len(ok_without)
    tools = {}
    status = None
    for r in ok_without + ok_with:
        for s in r.get("servers") or []:
            if sources.mcp_tool_prefix(s.get("name", "")) == REMOTE_SERVER:
                status = s.get("status")
    per = {}
    for r in ok_without or ok_with:
        for t in r.get("tools") or []:
            if t.get("server") == REMOTE_SERVER:
                s = short_tool(t["name"])
                if s:
                    per.setdefault(s, []).append(t["tokens"])
    for s, vals in per.items():
        tools[s] = _median(vals)
    tw = [r["total"] for r in ok_with]
    tn = [r["total"] for r in ok_without]
    instr = []
    for r in ok_without:
        for c in r.get("categories") or []:
            if c.get("name") == "MCP server instructions":
                instr.append(c["tokens"])
    if not ok_with and not ok_without:
        st = "failed"
    elif tools:
        st = "ok"
    elif status is None:
        st = "left out"    # not even listed: Claude Code drops the name (see LEFT_OUT)
    elif status != "connected":
        st = "not connected: %s" % status
    else:
        st = "no tools"
    return {"tools": tools, "status": st, "server_status": status,
            # Not below 0: with the prompt smaller than without means the
            # prompt is smaller than the run-to-run noise ("too small to
            # measure" in the Token usage row).
            "append_tokens": max(0, _median(tw) - _median(tn)) if tw and tn else None,
            "totals": {"with_prompt": tw, "without": tn},
            "spread": {"with_prompt": (max(tw) - min(tw)) if tw else None,
                       "without": (max(tn) - min(tn)) if tn else None},
            "instructions": _median(instr), "failed_runs": failed}


def deny_rules(cwd):
    """The permissions.deny rules of the folder's .claude/settings.local.json
    and .claude/settings.json (what a session started there gets)."""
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
    full = "mcp__%s__%s" % (REMOTE_SERVER, tool)
    return any(r in (full, "mcp__" + REMOTE_SERVER, "mcp__%s__*" % REMOTE_SERVER)
               for r in rules)


# Measured 2026-12-09 on 2.1.340 (temp HOME, -p): a server named
# claude-code-remote in --mcp-config is dropped without a word (not in the
# init record's servers; the same stub under another name loads), so
# /context cannot list its tools outside a session remote-control started.
LEFT_OUT = ("Claude Code leaves a server named claude-code-remote out of a /context "
            "run that remote-control did not start")
CHARS_PER_TOKEN = 3.0      # as resolve.CHARS_PER_TOKEN (tool definitions, measured)


def transcript_estimate(sess):
    """{tool: estimated tokens} of the claude-code-remote tools the session's
    own transcript recorded at the start (prompt_snapshot definition
    lengths / CHARS_PER_TOKEN), or {} when it has none."""
    sid, cwd = sess.get("session_id"), sess.get("cwd")
    path = sources.transcript_path(cwd, sid) if sid and cwd else None
    data = sources.session_mcp_tools(path) if path else UNKNOWN
    if not isinstance(data, dict):
        return {}
    out = {}
    for name, chars in (data.get("start") or {}).items():
        s = short_tool(name) if name.startswith("mcp__%s__" % REMOTE_SERVER) else None
        if s and isinstance(chars, int):
            out[s] = max(1, int(round(chars / CHARS_PER_TOKEN)))
    return out


_locks = {}
_locks_lock = threading.Lock()
_failed = {}     # key -> {"why"} of a measurement whose every run failed (this process)


def forget_failures():
    """r in the TUI: let failed measurements run again."""
    _failed.clear()


def measure(sess, refresh=False, allow_untrusted=False, run=None, cache_only=False):
    """The measurement of a running remote-control session (see summarize)
    plus "measured_at", "key", "cached", "allowed"; or {"why": sentence}
    when it is not measured. Cached per folder (the newest for the same
    files is reused unless refresh). run: tests only (dir, args) -> parsed
    /context or UNKNOWN; default sources._run_context. cache_only: never
    run claude (the cached result or a reason)."""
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
        if not (allow_untrusted or sources.context_trust(cwd)["auto"]):
            return {"why": "not measured: folder not trusted (m measures anyway, after "
                           "a warning)", "untrusted": True}
        runner = run or (lambda d, a: sources._run_context(d, a))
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
                      "measured_at": datetime.datetime.now(datetime.timezone.utc).strftime(
                          "%Y-%m-%dT%H:%M:%SZ")})
        _save(cwd, entry)
        return dict(entry, cached=False)


def previous(cwd, entry):
    """The measurement before entry in the folder's history (for the
    before / after comparison), or None."""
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
        return None   # no tool numbers: nothing to compare
    return sum(entry["tools"].values()) + (entry.get("append_tokens") or 0)


def unapproved(entry, allowed=None):
    """{tool: tokens} of the measured tools remote-control did not
    pre-approve."""
    allowed = set(entry.get("allowed") or [] if allowed is None else allowed)
    return {t: n for t, n in (entry.get("tools") or {}).items() if t not in allowed}
