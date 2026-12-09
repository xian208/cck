"""Raw collectors for cck. No policy, no cross-source reasoning.

Read-only: the only place written is cache_dir() (plugin details cache).
Every failure becomes the UNKNOWN sentinel instead of an exception.
"""

import datetime
import hashlib
import json
import mmap
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .model import (
    ALLOWED_CLAUDE_COMMANDS, BUILTIN_SUFFIX, LAYER_ACCOUNT, LAYER_LOCAL,
    LAYER_PROJECT, LAYER_PROJECT_COMMANDS, LAYER_PROJECT_SKILLS, LAYER_SKILLS,
    LAYER_USER, LAYER_USER_COMMANDS, NA, NOT_TRUSTED, SYNCED_SCOPE,
    SYNCED_SKILL_PREFIX, UNKNOWN, MarketplaceInfo, McpStatus, Plugin,
    PluginDetails, Project, SettingsLayer, Skill, Usage,
)

DEFAULT_TIMEOUT = 20.0   # seconds; tests may lower it
DETAILS_TIMEOUT = 10.0   # per "plugin details" call
DETAILS_BUDGET = 30.0    # total seconds spent on failed details calls per run
DETAILS_WORKERS = 8      # concurrent "plugin details" calls
SCAN_CHUNK = 1 << 20     # bytes of an executable searched per regex call
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:+-]*$")


# ---------------------------------------------------------------- paths

def home():
    return os.environ["HOME"]


def claude_dir():
    return os.path.join(home(), ".claude")


def claude_json_path():
    return os.path.join(home(), ".claude.json")


def cache_dir():
    return os.path.join(home(), ".cache", "cck")


def claude_bin():
    return os.environ.get("CCK_CLAUDE_BIN") or "claude"


def encode_path(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def _same_path(a, b):
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except (OSError, ValueError):
        return os.path.normpath(a) == os.path.normpath(b)


# ---------------------------------------------------------------- files

MAX_FILE_BYTES = 64 * 1024 * 1024   # larger config/text files are not read


def _open_checked(path, mode, max_bytes=None, exc=OSError, **kw):
    """File object for path if it is a regular file (of at most max_bytes,
    when given); otherwise raise exc. Opened non-blocking so a FIFO does
    not hang, then switched to blocking."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (
                max_bytes is not None and st.st_size > max_bytes):
            raise exc("not a regular file of acceptable size: %s" % path)
        if hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
        return os.fdopen(fd, mode, **kw)
    except BaseException:
        os.close(fd)
        raise


def _open_regular(path, **kw):
    """Text file object for a regular file of at most MAX_FILE_BYTES.

    Opened non-blocking so a FIFO does not hang; a device (a symlink to
    /dev/zero), FIFO, directory or oversized file raises ValueError. Raises
    FileNotFoundError / OSError like open()."""
    return _open_checked(path, "r", MAX_FILE_BYTES, ValueError, encoding="utf-8", **kw)


def read_json(path):
    try:
        with _open_regular(path) as f:
            text = f.read(MAX_FILE_BYTES + 1)
        if len(text) > MAX_FILE_BYTES:
            return UNKNOWN   # grew after fstat
        return json.loads(text)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return UNKNOWN


def _read_text(path):
    try:
        with _open_regular(path, errors="replace") as f:
            text = f.read(MAX_FILE_BYTES + 1)
    except (OSError, ValueError):
        return None
    return None if len(text) > MAX_FILE_BYTES else text


def _unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse_frontmatter(text):
    """Top-level "key: value" pairs of a leading '---' block.

    Block scalars ('>' / '|') are joined into one line.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out, key, block = {}, None, None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if block is not None and (line.startswith((" ", "\t")) or not line.strip()):
            if line.strip():
                block.append(line.strip())
            continue
        if block is not None:
            out[key] = " ".join(block)
            block = None
        m = re.match(r"^([A-Za-z0-9_-]+):(.*)$", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if value in (">", "|", ">-", "|-", ">+", "|+"):
            block = []
        else:
            out[key] = _unquote(value)
    if block is not None:
        out[key] = " ".join(block)
    return out


def _dict_or_unknown(data, key):
    if data is None:
        return {}
    if not isinstance(data, dict):
        return UNKNOWN
    value = data.get(key, {})
    return dict(value) if isinstance(value, dict) else UNKNOWN


def _layer(layer, path, same_as_user=False):
    data = read_json(path)
    if data is not None and not isinstance(data, dict):
        data = UNKNOWN
    return SettingsLayer(
        layer=layer, path=path, exists=os.path.exists(path), data=data,
        enabled_plugins=_dict_or_unknown(data, "enabledPlugins"),
        skill_overrides=_dict_or_unknown(data, "skillOverrides"),
        same_as_user=same_as_user)


def read_settings_layers(dir):
    user = os.path.join(claude_dir(), "settings.json")
    project = os.path.join(dir, ".claude", "settings.json")
    local = os.path.join(dir, ".claude", "settings.local.json")
    return {
        LAYER_USER: _layer(LAYER_USER, user),
        LAYER_PROJECT: _layer(LAYER_PROJECT, project, _same_path(project, user)),
        LAYER_LOCAL: _layer(LAYER_LOCAL, local),
    }


# ---------------------------------------------------------------- claude CLI

def _allowed(args):
    args = tuple(args)
    for shape in ALLOWED_CLAUDE_COMMANDS:
        if len(shape) != len(args):
            continue
        if all(s == a or (s == "<name>" and isinstance(a, str) and _NAME_RE.match(a))
               or (s == "<bridge-file>" and is_bridge_file(a))
               for s, a in zip(shape, args)):
            return True
    return False


def bridge_dir():
    """Where remote-control keeps each spawned session's files (read only)."""
    return os.path.join(claude_dir(), "bridge-spawn")


def is_bridge_file(path):
    """Is path an absolute, normalized path of a file below bridge_dir()
    (no "..", no NUL)? Only such paths are passed to claude (remote.py)."""
    if not isinstance(path, str) or "\x00" in path or not path.startswith("/"):
        return False
    if os.path.normpath(path) != path or path.startswith("-"):
        return False
    base = bridge_dir() + os.sep
    return path.startswith(base) and len(path) > len(base)


# The one change cck makes (asked for in the TUI, after a confirmation):
# turn a plugin on or off in one settings scope through claude itself.
TOGGLE_VERBS = ("enable", "disable")
TOGGLE_SCOPES = ("user", "project", "local")
TOGGLE_TIMEOUT = 60


def set_plugin_enabled(plugin_id, on, scope, cwd):
    """Run "claude plugin enable|disable <id> --scope <scope> --json" in cwd.
    Returns (ok, message): message is what claude said, or why it failed."""
    verb = "enable" if on else "disable"
    if scope not in TOGGLE_SCOPES or not isinstance(plugin_id, str) \
            or not _NAME_RE.match(plugin_id):
        raise ValueError("bad plugin toggle: %r %r" % (plugin_id, scope))
    args = [claude_bin(), "plugin", verb, plugin_id, "--scope", scope, "--json"]
    try:
        proc = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return False, "could not run claude: %s" % e
    try:
        out, err = proc.communicate(timeout=TOGGLE_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        return False, "claude plugin %s timed out after %ds" % (verb, TOGGLE_TIMEOUT)
    except BaseException:
        _term_groups([proc])
        raise
    return proc.returncode == 0, _toggle_message(out, err, proc.returncode)


# The other change cck makes (the TUI's x on a project in Disk usage, after
# the user confirms with y): delete a project's Claude Code data through
# claude itself. claude purge also deletes the project's memory/.
PURGE_TIMEOUT = 120


def purge_project(path):
    """Run "claude purge <path> --yes". Returns (ok, message): message is
    what claude said, or why it failed. Raises ValueError (running nothing)
    unless path is an absolute path."""
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        raise ValueError("bad purge path: %r" % (path,))
    args = [claude_bin(), "purge", path, "--yes"]
    try:
        proc = subprocess.Popen(args, cwd=home(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return False, "could not run claude: %s" % e
    # Not in _running: a reload must never stop a purge half-way.
    try:
        out, err = proc.communicate(timeout=PURGE_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        return False, "claude purge timed out after %ds" % PURGE_TIMEOUT
    except BaseException:
        _term_groups([proc])
        raise
    return proc.returncode == 0, _toggle_message(out, err, proc.returncode)


def _toggle_message(out, err, code):
    """The message of claude's --json result line, else its text output."""
    for line in reversed((out or "").splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            for key in ("message", "error", "result"):
                if isinstance(data.get(key), str) and data[key].strip():
                    return data[key].strip()
        break
    text = (err or "").strip() or (out or "").strip()
    if not text:
        return "ok" if code == 0 else "exit code %d" % code
    return " ".join(text.splitlines()[-3:])


def run_claude(args, cwd=None, timeout=None):
    """stdout of an allow-listed claude command, or UNKNOWN on any failure."""
    return _run_claude(args, cwd, timeout)[0]


# Why _run_claude failed. RUN_GLOBAL: the failure does not depend on the
# directory (a timeout, or a claude executable that cannot be run).
# RUN_LOCAL: it may (nonzero exit, a cwd that cannot be entered).
RUN_GLOBAL, RUN_LOCAL = "global", "local"


# claude processes still running -> the _list_gen they started under, so
# the UI can stop them when it quits (it does not wait for its loading
# threads, which enforce the timeouts) and a reload can stop the ones
# whose results it will discard.
_running = {}
_running_lock = threading.Lock()


_stopping = False   # set by stop_running: start no more claude commands


def stop_running():
    """SIGTERM the process group of every claude command still running,
    and of any started later (a loading thread going on to its next call).
    claude removes its .in_use entries on SIGTERM."""
    global _stopping
    with _running_lock:
        _stopping = True
        procs = list(_running)
    _term_groups(procs)


def _term_groups(procs):
    """SIGTERM the process group of each proc not yet reaped."""
    for proc in procs:
        if proc.returncode is not None:
            continue   # already reaped
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass


def _run_claude(args, cwd=None, timeout=None):
    """(stdout | UNKNOWN, None | RUN_GLOBAL | RUN_LOCAL)."""
    args = list(args)
    if not _allowed(args):
        raise ValueError("claude command not allowed: %r" % (args,))
    exe = claude_bin()
    if _stopping:
        return UNKNOWN, RUN_GLOBAL
    gen = _list_gen
    try:
        # Own session (process group), so that on a timeout the whole group,
        # including anything claude started, is killed rather than left
        # running under init.
        proc = subprocess.Popen([exe] + args, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
    except OSError as e:
        # A failed chdir names the cwd; a failed exec names the executable.
        if cwd is not None and getattr(e, "filename", None) == cwd:
            return UNKNOWN, RUN_LOCAL
        return UNKNOWN, RUN_GLOBAL
    except (ValueError, subprocess.SubprocessError):
        return UNKNOWN, RUN_GLOBAL
    with _running_lock:
        _running[proc] = gen
        if _stopping or gen != _list_gen:   # stopped or reloaded while it started
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
    try:
        out, _ = proc.communicate(timeout=DEFAULT_TIMEOUT if timeout is None else timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        return UNKNOWN, RUN_GLOBAL
    except (OSError, ValueError, subprocess.SubprocessError):
        _kill_group(proc)
        return UNKNOWN, RUN_GLOBAL
    except BaseException:
        # KeyboardInterrupt in the main thread: the finally below drops proc
        # from _running, so stop_running() would no longer see it.
        _term_groups([proc])
        raise
    finally:
        with _running_lock:
            _running.pop(proc, None)
    if proc.returncode != 0:
        return UNKNOWN, RUN_LOCAL
    return out, None


def _kill_group(proc):
    """SIGKILL proc's process group (it leads its own session), then reap it."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.communicate(timeout=5)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _parse_json(text):
    if text is UNKNOWN:
        return UNKNOWN
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return UNKNOWN


def plugin_list(cwd=None):
    """Parsed "claude plugin list --json" run in cwd, or UNKNOWN. Each cwd
    is run once per run (until reset_memo()); a caller in another thread
    waits for a call in progress and reuses its output. After a timeout or
    a claude executable that cannot be run, later calls in the same run
    return UNKNOWN at once, so many session directories do not each wait
    for the full timeout. Other failures (nonzero exit, a cwd that cannot
    be entered, output that is not a JSON list) are remembered for that cwd
    only."""
    run = (home(), claude_bin())
    here = run + (cwd,)
    with _list_lock:   # this generation's lock (see reset_memo)
        if run in _list_failed or here in _list_failed:
            return UNKNOWN
        data = _list_memo.get(here)
        if data is None:
            gen = _list_gen
            text, why = _run_claude(["plugin", "list", "--json"], cwd=cwd)
            data = _parse_json(text)
            if not isinstance(data, list):
                if gen == _list_gen:
                    _list_failed.add(run if why == RUN_GLOBAL else here)
                return UNKNOWN
            if gen == _list_gen:
                _list_memo[here] = data
    out = []
    for p in data:
        if not isinstance(p, dict) or not isinstance(p.get("id"), str):
            continue
        pid = p["id"]
        name, _, mkt = pid.partition("@")
        version = p.get("version")
        scope = p.get("scope")
        mcp = p.get("mcpServers")
        ip = p.get("installPath") if isinstance(p.get("installPath"), str) else None
        desc = p.get("summary") or p.get("description")
        desc = desc if isinstance(desc, str) else ""
        servers = sorted(mcp) if isinstance(mcp, dict) else []
        if ip and (not desc or not servers):
            m_desc, m_servers = plugin_manifest(ip)
            desc = desc or m_desc
            servers = servers or m_servers
        out.append(Plugin(
            id=pid, name=name, marketplace=mkt or UNKNOWN,
            version=version if isinstance(version, str) and version != "unknown" else UNKNOWN,
            scope=scope if isinstance(scope, str) else UNKNOWN,
            install_path=ip,
            enabled=p["enabled"] if isinstance(p.get("enabled"), bool) else UNKNOWN,
            builtin=pid.endswith(BUILTIN_SUFFIX),
            synced=scope == SYNCED_SCOPE,
            description=desc,
            mcp_servers=servers,
        ))
    return out


def _server_names(data):
    """MCP server names from a .mcp.json / plugin.json "mcpServers" object
    (or a bare {name: config} .mcp.json); [] if none can be read."""
    if not isinstance(data, dict):
        return []
    inner = data.get("mcpServers")
    if isinstance(inner, dict):
        data = inner
    elif inner is not None:
        return []   # e.g. a path string: the names are in another file
    return sorted(k for k, v in data.items() if isinstance(k, str) and isinstance(v, dict))


def plugin_manifest(install_path):
    """(description, [MCP server names]) from <install_path>/.claude-plugin/
    plugin.json and <install_path>/.mcp.json, read with the safe JSON
    reader. "" / [] when a file is absent or cannot be read."""
    pj = _read_json_memo(os.path.join(install_path, ".claude-plugin", "plugin.json"))
    pj = pj if isinstance(pj, dict) else {}
    desc = pj.get("description")
    desc = desc.strip() if isinstance(desc, str) else ""
    servers = _server_names(_read_json_memo(os.path.join(install_path, ".mcp.json")))
    if not servers and isinstance(pj.get("mcpServers"), dict):
        servers = _server_names({"mcpServers": pj["mcpServers"]})
    return desc, servers


def _count(text, label):
    m = re.search(r"^\s*%s \((\d+)\)" % re.escape(label), text, re.M)
    return int(m.group(1)) if m else UNKNOWN


def _tokens(s):
    """'~1,122' -> 1122, '~2.1k' -> 2100."""
    m = re.match(r"~?([\d,]+(?:\.\d+)?)(k?)$", s.strip())
    if not m:
        return UNKNOWN
    n = float(m.group(1).replace(",", ""))
    return int(round(n * 1000)) if m.group(2) else int(n)


def parse_plugin_details(name, text):
    """Parse the plain-text output of "claude plugin details"."""
    lines = text.splitlines()
    head = lines[0].split() if lines else []
    # Header is "<name> [version]" or "<Display Name> (<name>) [version]".
    tag = "(%s)" % name
    if head and head[0] == name:
        rest = head[1:]
    elif tag in head:
        rest = head[head.index(tag) + 1:]
    else:
        return UNKNOWN
    d = PluginDetails(name=name, version=rest[0] if rest else UNKNOWN)
    m = re.search(r"^\s*Skills \((\d+)\)[ \t]*(.*)$", text, re.M)
    if m:
        d.skills = [s.strip() for s in m.group(2).split(",") if s.strip()] \
            if int(m.group(1)) else []
    d.hooks = _count(text, "Hooks")
    d.mcp_servers = _count(text, "MCP servers")
    d.lsp_servers = _count(text, "LSP servers")
    m = re.search(r"Always-on:\s*(~?[\d,.]+k?)\s*tok", text)
    if m:
        d.always_on_tokens = _tokens(m.group(1))
    if re.search(r"^\s*MCP servers \(\d+\).*not counted", text, re.M):
        d.always_on_tokens = UNKNOWN   # MCP tool schemas are not in the estimate
    if (d.always_on_tokens == 0 and d.skills == [] and d.mcp_servers == 0
            and isinstance(d.lsp_servers, int) and d.lsp_servers > 0):
        d.always_on_tokens = NA   # LSP only: no model context
    in_table = False
    for line in lines:
        if line.startswith("Per-component"):
            in_table = True
            continue
        if in_table:
            m = re.match(r"^\s+(\S+)\s+(~\S+)\s+(~\S+)\s*$", line)
            if m:
                d.per_component[m.group(1)] = (m.group(2), m.group(3))
    return d


def _cache_file(name, version):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", "%s@%s" % (name, version))
    return os.path.join(cache_dir(), "details", safe + ".txt")


def _write_cache(path, text):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        pass


def ui_prefs():
    """The TUI's remembered choices (~/.cache/cck/tui.json), {} if none."""
    try:
        with open(os.path.join(cache_dir(), "tui.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_ui_prefs(prefs):
    """Remember the TUI's choices; cck's own cache, never a settings file."""
    _write_cache(os.path.join(cache_dir(), "tui.json"), json.dumps(prefs, sort_keys=True))


_details_memo = {}     # (home, bin, name, version) -> PluginDetails | UNKNOWN
_details_spent = {}    # (home, bin) -> seconds spent on failed details calls
_details_inflight = {}  # (details memo key, gen) -> Event set when the call in progress ends
_list_failed = set()   # (home, bin) or (home, bin, cwd) whose "plugin list" failed
_list_memo = {}        # (home, bin, cwd) -> parsed "plugin list" JSON
_list_lock = threading.Lock()      # one "plugin list" call at a time
_list_gen = 0          # bumped by reset_memo()
_details_lock = threading.Lock()
_listing_memo = {}     # (path, size, mtime_ns) -> (names | UNKNOWN, descriptions)
_reload_memo = {}      # (path, size, mtime_ns) -> ISO time of the last /reload-plugins
_titles_memo = {}      # path -> ((dev, ino), bytes read, {kind: title})
_bundled_memo = {}     # cache file path -> {key: evidence}
_bundled_lock = threading.Lock()   # one bundled_evidence scan at a time
_json_memo = {}        # (path, size, mtime_ns) -> parsed JSON


def reset_memo():
    """Forget in-process results (the TUI calls this on reload)."""
    with _details_lock:
        _details_memo.clear()
        _details_spent.clear()
    # Not under _list_lock, which a running "plugin list" holds: a reload
    # must not wait for it, and calls after the reload take a new lock so
    # they do not wait for it either. The generation keeps its result out
    # of the memo.
    global _list_gen, _list_lock
    with _running_lock:
        _list_gen += 1
        old = [p for p, g in _running.items() if g != _list_gen]
    _list_lock = threading.Lock()
    # Their results are discarded, so end them now rather than at their
    # timeout (repeated reloads would otherwise pile up claude processes).
    # The waiting threads get UNKNOWN, as for any failure.
    _term_groups(old)
    _list_failed.clear()
    _list_memo.clear()
    _listing_memo.clear()
    _reload_memo.clear()
    _titles_memo.clear()
    _bundled_memo.clear()
    _json_memo.clear()
    _context_memo.clear()
    _inject_memo.clear()
    _index_memo.clear()
    _conv_memo.clear()
    _runs_memo.clear()


def _bin_stamp():
    """Identify the installed claude binary (path, size, mtime) so built-in
    plugin details, which have no version, can be cached per binary."""
    exe = shutil.which(claude_bin())
    if not exe:
        return None
    try:
        st = os.stat(exe)
    except OSError:
        return None
    return "bin-%d-%d" % (st.st_size, int(st.st_mtime))


def _details_key(name, version, builtin=None):
    """(run, bare name, cache version). A plugin with no version string is
    keyed on the claude binary only when it is built in (its details change
    only with Claude Code); any other (a local or dev plugin whose version is
    "unknown") gets None: memo only, never the disk cache, so a reload sees
    its changes."""
    if builtin is None:
        builtin = name.endswith(BUILTIN_SUFFIX)
    name = name.split("@")[0]
    if not (isinstance(version, str) and version):
        version = _bin_stamp() if builtin else None
    return (home(), claude_bin()), name, version


def _details_cached(name, version, builtin=None):
    """(found, value) from the in-process memo or the disk cache."""
    run, name, version = _details_key(name, version, builtin)
    key = run + (name, version)
    with _details_lock:
        if key in _details_memo:
            return True, _details_memo[key]
    if isinstance(version, str) and version:
        cached = _read_text(_cache_file(name, version))
        if cached is not None:
            parsed = parse_plugin_details(name, cached)
            if parsed is not UNKNOWN:
                with _details_lock:
                    _details_memo[key] = parsed
                return True, parsed
    return False, None


def plugin_details(name, version=None, builtin=None):
    """Parsed "claude plugin details NAME", or UNKNOWN. builtin: whether
    the plugin is built in (default: name ends in @builtin)."""
    found, value = _details_cached(name, version, builtin)
    if found:
        return value
    run, bare, cver = _details_key(name, version, builtin)
    key = run + (bare, cver)
    with _details_lock:
        if _details_spent.get(run, 0.0) >= DETAILS_BUDGET:
            return UNKNOWN   # earlier calls kept failing; do not stall the UI
        # Per generation: a call from before a reload is stopped by it, so
        # a later caller must not wait for that one.
        gen = _list_gen
        ikey = key + (gen,)
        busy = _details_inflight.get(ikey)
        if busy is None:
            _details_inflight[ikey] = threading.Event()
    if busy is not None:
        # Another thread is running the same call: wait for its result.
        busy.wait()
        found, value = _details_cached(name, version, builtin)
        return value if found else UNKNOWN
    try:
        return _run_details(run, bare, cver, key, gen)
    finally:
        with _details_lock:
            _details_inflight.pop(ikey).set()


def _run_details(run, name, version, key, gen):
    start = time.monotonic()
    try:
        text = run_claude(["plugin", "details", name],
                          timeout=min(DETAILS_TIMEOUT, DEFAULT_TIMEOUT))
    except ValueError:
        text = UNKNOWN
    parsed = UNKNOWN if text is UNKNOWN else parse_plugin_details(name, text)
    if gen != _list_gen:
        return parsed   # reloaded meanwhile (and probably stopped by it): forget
    if parsed is UNKNOWN:
        with _details_lock:
            _details_spent[run] = _details_spent.get(run, 0.0) + time.monotonic() - start
    elif version is not None:   # None: memo only (see _details_key)
        cache_key = parsed.version if isinstance(parsed.version, str) else version
        if isinstance(cache_key, str) and cache_key:
            _write_cache(_cache_file(name, cache_key), text)
    with _details_lock:
        _details_memo[key] = parsed
    return parsed


def prefetch_plugin_details(requests):
    """Run "plugin details" for [(name, version[, builtin])] concurrently
    and memoize.

    The first uncached call runs alone as a probe: if claude hangs or fails,
    the rest run one at a time so the per-call timeout and the total failure
    budget still bound the wait. Otherwise up to DETAILS_WORKERS run at once.
    """
    todo, seen = [], set()
    for req in requests:
        k = _details_key(*req)
        if k in seen or _details_cached(*req)[0]:
            continue
        seen.add(k)
        todo.append(tuple(req))
    if not todo:
        return
    first = plugin_details(*todo[0])
    rest = todo[1:]
    if first is UNKNOWN or len(rest) < 2:
        for req in rest:
            plugin_details(*req)
        return
    with ThreadPoolExecutor(max_workers=min(DETAILS_WORKERS, len(rest))) as pool:
        list(pool.map(lambda r: plugin_details(*r), rest))


def agents():
    data = _parse_json(run_claude(["agents", "--json"]))
    if not isinstance(data, list):
        return UNKNOWN
    return [a for a in data if isinstance(a, dict)]


# ---------------------------------------------------------------- local state

def session_files():
    out = {}
    d = os.path.join(claude_dir(), "sessions")
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json"):
            continue
        data = read_json(os.path.join(d, n))
        if isinstance(data, dict) and isinstance(data.get("sessionId"), str):
            out[data["sessionId"]] = data
    return out


def _int_or_unknown(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else UNKNOWN


def usage():
    data = read_json(claude_json_path())
    out = {}
    for key, raw_key in (("plugins", "pluginUsage"), ("skills", "skillUsage")):
        raw = data.get(raw_key) if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            out[key] = UNKNOWN
            continue
        out[key] = {k: Usage(count=_int_or_unknown(v.get("usageCount")),
                             last_used_ms=_int_or_unknown(v.get("lastUsedAt")),
                             last=iso_ms(v.get("lastUsedAt")))
                    if isinstance(v, dict) else Usage()
                    for k, v in raw.items()}
    return out


def iso_ms(ms):
    """Epoch milliseconds as an ISO UTC time "YYYY-MM-DDTHH:MM:SSZ", or
    UNKNOWN when ms is not an int or out of range."""
    if not isinstance(ms, int) or isinstance(ms, bool):
        return UNKNOWN
    try:
        t = datetime.datetime.fromtimestamp(ms / 1000.0, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return UNKNOWN
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json_memo(path):
    """read_json, memoized by (path, size, mtime_ns) for large index files."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return UNKNOWN
    key = (path, st.st_size, st.st_mtime_ns)
    if key not in _json_memo:
        _json_memo[key] = read_json(path)
    return _json_memo[key]


def installed_records():
    """{plugin id: first install record} from installed_plugins.json, or UNKNOWN."""
    data = read_json(os.path.join(claude_dir(), "plugins", "installed_plugins.json"))
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        return UNKNOWN
    out = {}
    for pid, recs in data["plugins"].items():
        if isinstance(recs, list) and recs and isinstance(recs[0], dict):
            out[pid] = recs[0]
    return out


def scoped_installs():
    """True when installed_plugins.json has a record at a scope other than
    user (a project or local install, which "plugin list" may show only in
    that directory) or cannot be read; False when it is absent or has only
    user-scope records."""
    data = _read_json_memo(os.path.join(claude_dir(), "plugins", "installed_plugins.json"))
    if data is None:
        return False
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        return True
    return any(not isinstance(r, dict) or r.get("scope", "user") != "user"
               for recs in data["plugins"].values()
               for r in (recs if isinstance(recs, list) else [None]))


_HEX40 = re.compile(r"^[0-9a-f]{40}$")


def _git_commit(location):
    """Commit of a git checkout: .git/HEAD, then refs/..., then packed-refs."""
    git = os.path.join(location, ".git")
    head = (_read_text(os.path.join(git, "HEAD")) or "").strip()
    if _HEX40.match(head):
        return head
    if not head.startswith("ref: "):
        return UNKNOWN
    ref = head[5:].strip()
    if ".." in ref.split("/") or not ref.startswith("refs/"):
        return UNKNOWN
    sha = (_read_text(os.path.join(git, *ref.split("/"))) or "").strip()
    if _HEX40.match(sha):
        return sha
    for line in (_read_text(os.path.join(git, "packed-refs")) or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == ref and _HEX40.match(parts[0]):
            return parts[0]
    return UNKNOWN


def _git_log_time(location):
    """ISO time of the last .git/logs/HEAD entry, or UNKNOWN."""
    text = _read_text(os.path.join(location, ".git", "logs", "HEAD")) or ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return UNKNOWN
    m = re.search(r"> (\d{9,11}) [+-]\d{4}", lines[-1])
    if not m:
        return UNKNOWN
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(m.group(1))))


def marketplaces():
    """{name: MarketplaceInfo} from known_marketplaces.json, or UNKNOWN."""
    data = read_json(os.path.join(claude_dir(), "plugins", "known_marketplaces.json"))
    if not isinstance(data, dict):
        return UNKNOWN
    out = {}
    for name, v in data.items():
        if not isinstance(v, dict):
            continue
        info = MarketplaceInfo(name=name)
        loc = v.get("installLocation")
        if isinstance(loc, str) and loc:
            info.location = loc
            info.present = os.path.isdir(loc) and os.access(loc, os.R_OK | os.X_OK)
        if isinstance(v.get("lastUpdated"), str):
            info.fresh = v["lastUpdated"]
        if info.present:
            sha = (_read_text(os.path.join(loc, ".gcs-sha")) or "").strip()
            info.commit = sha if _HEX40.match(sha) else _git_commit(loc)
            if info.fresh is UNKNOWN:
                info.fresh = _git_log_time(loc)
            idx = _read_json_memo(os.path.join(loc, ".claude-plugin", "marketplace.json"))
            info.index = idx if isinstance(idx, dict) else UNKNOWN
        out[name] = info
    return out


def plugin_json_version(d):
    """version from <d>/.claude-plugin/plugin.json: str, None if absent, UNKNOWN."""
    data = read_json(os.path.join(d, ".claude-plugin", "plugin.json"))
    if data is None:
        return None
    if not isinstance(data, dict):
        return UNKNOWN
    v = data.get("version")
    return v if isinstance(v, str) and v else None


def _skill_dirs(parent):
    """[(entry_name, SKILL.md path, frontmatter)] for parent/*/SKILL.md."""
    out = []
    for entry in sorted(os.listdir(parent)):
        md = os.path.join(parent, entry, "SKILL.md")
        if entry.startswith(".") or not os.path.isfile(md):
            continue
        text = _read_text(md)
        out.append((entry, md, parse_frontmatter(text) if text is not None else {}))
    return out


def plugin_skills(install_path, plugin_name):
    if not install_path or not os.path.isdir(install_path):
        return UNKNOWN
    skills_dir = os.path.join(install_path, "skills")
    commands_dir = os.path.join(install_path, "commands")
    try:
        found = _skill_dirs(skills_dir) if os.path.isdir(skills_dir) else []
        # Plugin commands (commands/*.md) show up in skill_listing as
        # "<plugin>:<file stem>" too.
        if os.path.isdir(commands_dir):
            for n in sorted(os.listdir(commands_dir)):
                md = os.path.join(commands_dir, n)
                if n.endswith(".md") and not n.startswith(".") and os.path.isfile(md):
                    text = _read_text(md)
                    fm = parse_frontmatter(text) if text is not None else {}
                    fm.pop("name", None)
                    found.append((n[:-3], md, fm))
    except OSError:
        return UNKNOWN
    out, seen = [], set()
    for entry, md, fm in found:
        short = fm.get("name") or entry
        if short in seen:
            continue
        seen.add(short)
        out.append(Skill(name="%s:%s" % (plugin_name, short), short=short,
                         description=fm.get("description", ""), source=UNKNOWN,
                         path=md))
    return out


def user_skills():
    d = os.path.join(claude_dir(), "skills")
    try:
        found = _skill_dirs(d)
    except FileNotFoundError:
        return []
    except OSError:
        return UNKNOWN   # exists but cannot be read: not the same as "none"
    return [Skill(name=fm.get("name") or entry, short=fm.get("name") or entry,
                  description=fm.get("description", ""), source=LAYER_SKILLS, path=md)
            for entry, md, fm in found if entry != "synced"]


def project_skills(dir):
    """<dir>/.claude/skills/*/SKILL.md (bare names, as Claude Code lists
    them); [] in the home directory, where that is the user skills
    directory; UNKNOWN if the directory exists but cannot be read."""
    if not dir or _same_path(dir, home()):
        return []
    d = os.path.join(dir, ".claude", "skills")
    try:
        found = _skill_dirs(d)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return UNKNOWN
    return [Skill(name=fm.get("name") or entry, short=fm.get("name") or entry,
                  description=fm.get("description", ""), source=LAYER_PROJECT_SKILLS,
                  path=md)
            for entry, md, fm in found]


def _body_line(text):
    """First non-empty line after a frontmatter block, without leading '#'."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                lines = lines[i + 1:]
                break
    for line in lines:
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return ""


def _command_skills(d, source):
    """Top-level <d>/*.md as skills named by the file name without .md
    (Claude Code lists these commands in skill_listing under that bare
    name). [] if d does not exist, UNKNOWN if it cannot be read."""
    try:
        names = sorted(os.listdir(d))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return UNKNOWN
    out = []
    for n in names:
        md = os.path.join(d, n)
        if not n.endswith(".md") or n.startswith(".") or len(n) <= 3 \
                or not os.path.isfile(md):
            continue
        text = _read_text(md)
        fm = parse_frontmatter(text) if text is not None else {}
        desc = fm.get("description") or (_body_line(text) if text else "")
        out.append(Skill(name=n[:-3], short=n[:-3], description=desc, source=source,
                         path=md))
    return out


def user_commands():
    return _command_skills(os.path.join(claude_dir(), "commands"), LAYER_USER_COMMANDS)


def project_commands(dir):
    """<dir>/.claude/commands/*.md; [] in the home directory (that is
    ~/.claude/commands, the user commands)."""
    if not dir or _same_path(dir, home()):
        return []
    return _command_skills(os.path.join(dir, ".claude", "commands"),
                           LAYER_PROJECT_COMMANDS)


def synced_skills():
    d = os.path.join(claude_dir(), "skills", "synced")
    try:
        ids = sorted(os.listdir(d))
    except FileNotFoundError:
        return []
    except OSError:
        return UNKNOWN   # exists (or parent exists) but cannot be read
    out = []
    try:
        for sync_id in ids:
            sub = os.path.join(d, sync_id)
            if sync_id.startswith(".") or not os.path.isdir(sub):
                continue
            for entry, md, fm in _skill_dirs(sub):
                out.append(Skill(name="%s:%s" % (SYNCED_SKILL_PREFIX, entry), short=entry,
                                 description=fm.get("description", ""),
                                 source=LAYER_ACCOUNT, path=md))
    except OSError:
        return UNKNOWN
    return out


# ---------------------------------------------------------------- projects

def _decode_fs(encoded, base="/", depth=0):
    """Find an existing directory whose encode_path() equals encoded."""
    if depth > 32:
        return None
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return None
    fulls = [(os.path.join(base, e), encode_path(os.path.join(base, e))) for e in entries]
    # An exact match at this level wins over a deeper one reached through a
    # prefix ("/w/my-proj" before "/w/my/proj").
    for full, enc in fulls:
        if enc == encoded and os.path.isdir(full):
            return full
    for full, enc in fulls:
        if encoded.startswith(enc + "-") and os.path.isdir(full):
            found = _decode_fs(encoded, full, depth + 1)
            if found:
                return found
    return None


CWD_SCAN_BYTES = 1024 * 1024   # bytes read from the start of a transcript for its cwd


def _transcript_cwd(transcript_dir, encoded, must_exist=True):
    """The cwd recorded in a transcript of transcript_dir whose
    encode_path() is encoded and which exists (any, with must_exist
    False), or None. Reads at most CWD_SCAN_BYTES of each of the newest
    three transcripts."""
    for t in dir_transcripts(transcript_dir)[:3]:
        try:
            with _open_transcript(t) as f:
                head = f.read(CWD_SCAN_BYTES)
        except (OSError, ValueError):
            continue
        for line in head.split(b"\n")[:-1]:   # the last piece may be cut off
            if b'"cwd"' not in line:
                continue
            try:
                rec = json.loads(line)
            except (ValueError, RecursionError):
                continue
            cwd = rec.get("cwd") if isinstance(rec, dict) else None
            if isinstance(cwd, str) and cwd.startswith("/"):
                if encode_path(cwd) == encoded and (not must_exist or os.path.isdir(cwd)):
                    return cwd
                break   # this transcript's cwd does not fit: try the next one
    return None


def recorded_cwd(transcript_dir):
    """The cwd the transcripts of one ~/.claude/projects/<encoded> dir
    record (it must encode to the folder name), whether or not it still
    exists; None if no transcript says."""
    return _transcript_cwd(transcript_dir, os.path.basename(transcript_dir),
                           must_exist=False)


def _has_transcripts(d):
    try:
        return any(n.endswith(".jsonl") for n in os.listdir(d))
    except OSError:
        return False


def projects():
    h = home()
    cj = read_json(claude_json_path())
    known = []
    if isinstance(cj, dict) and isinstance(cj.get("projects"), dict):
        known = [p for p in cj["projects"] if isinstance(p, str)]
    by_path = {}

    def add(path, **flags):
        p = by_path.get(path)
        if p is None:
            p = by_path[path] = Project(path=path, encoded=encode_path(path),
                                        exists=os.path.isdir(path),
                                        is_home=_same_path(path, h))
        for k, v in flags.items():
            setattr(p, k, getattr(p, k) or v)

    for path in known:
        add(path, in_claude_json=True)
    pdir = os.path.join(claude_dir(), "projects")
    try:
        encoded_dirs = sorted(os.listdir(pdir))
    except OSError:
        encoded_dirs = []
    candidates = {encode_path(p): p for p in known + [h]}
    for enc in encoded_dirs:
        full = os.path.join(pdir, enc)
        if not os.path.isdir(full):
            continue
        # The cwd written in the transcripts is exact; decoding the folder
        # name is ambiguous ("-" may be "/", "-", "_" or ".").
        path = candidates.get(enc) or _transcript_cwd(full, enc) or _decode_fs(enc)
        if path is None:
            continue   # transcript dir of a directory that no longer exists
        add(path, has_transcripts=_has_transcripts(full))
    return sorted(by_path.values(), key=lambda p: (not p.is_home, p.path))


# ---------------------------------------------------------------- transcripts

def dir_transcripts(transcript_dir):
    """Transcripts (*.jsonl) in one ~/.claude/projects/<encoded> dir, newest
    first; [] if it cannot be read."""
    found = []
    try:
        names = os.listdir(transcript_dir)
    except OSError:
        return []
    for n in names:
        if not n.endswith(".jsonl"):
            continue
        p = os.path.join(transcript_dir, n)
        try:
            st = os.stat(p)
        except (OSError, ValueError):
            continue   # dangling symlink, vanished file: skip only this entry
        if stat.S_ISREG(st.st_mode):   # FIFOs and devices would hang or never end
            found.append((st.st_mtime_ns, p))
    found.sort(reverse=True)
    return [p for _, p in found]


def latest_transcript(cwd):
    """Most recently modified transcript of a directory, or None."""
    found = dir_transcripts(os.path.join(claude_dir(), "projects", encode_path(cwd)))
    return found[0] if found else None


def newest_transcripts(limit=30):
    """The newest transcript of each ~/.claude/projects/<encoded> dir, newest
    first (at most limit). Unreadable dirs are skipped."""
    pdir = os.path.join(claude_dir(), "projects")
    found = []
    try:
        dirs = sorted(os.listdir(pdir))
    except OSError:
        return []
    for enc in dirs:
        ts = dir_transcripts(os.path.join(pdir, enc))
        if ts:
            try:
                found.append((os.stat(ts[0]).st_mtime_ns, ts[0]))
            except OSError:
                continue
    found.sort(reverse=True)
    return [p for _, p in found[:limit]]


def transcript_path(cwd, session_id):
    p = os.path.join(claude_dir(), "projects", encode_path(cwd), session_id + ".jsonl")
    return p if os.path.isfile(p) else None


def transcript_started(path, lines=64):
    """Epoch ms of the first timestamped record of a transcript (when the
    session started), or UNKNOWN. Reads only its first lines."""
    try:
        with _open_transcript(path) as f:
            for _ in range(lines):
                line = f.readline(1024 * 1024)
                if not line:
                    break
                if b'"timestamp"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                ts = rec.get("timestamp") if isinstance(rec, dict) else None
                if not isinstance(ts, str):
                    continue
                try:
                    t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if t.tzinfo is None:
                    t = t.replace(tzinfo=datetime.timezone.utc)
                return int(t.timestamp() * 1000)
    except (OSError, TypeError, ValueError):
        pass
    return UNKNOWN


def _open_transcript(path):
    """Binary file object for a regular transcript file (no size cap).

    Opened non-blocking like _open_regular, so a FIFO does not hang; a
    FIFO, device (a symlink to /dev/zero) or directory raises OSError."""
    return _open_checked(path, "rb")


# One pass over a transcript finds the lines every attachment and hook
# reader needs (a 180 MB transcript was read a dozen times for one view):
# the offset and length of each line holding one of these record types,
# kept by path and extended when the file grows. Lines of the private
# "session_context" attachment are never indexed. The readers re-read only
# their lines (a few MB of a large file).
_INDEX_KINDS = ("skill_listing", "agent_listing_delta", "invoked_skills", "hook_success",
                "hook_additional_context", "deferred_tools_delta", "mcp_instructions_delta",
                "prompt_snapshot", "instructions", "compact_boundary", "stop_hook_summary")
_INDEX_NEEDLES = {k: ('"%s"' % k).encode() for k in _INDEX_KINDS}
_index_memo = {}        # path -> (inode, mtime_ns, size, offset indexed up to, {kind: spans})
_path_locks = {}        # path -> lock: one reader of a transcript's memo at a time
_path_locks_guard = threading.Lock()


def _path_lock(path):
    with _path_locks_guard:
        lock = _path_locks.get(path)
        if lock is None:
            lock = _path_locks[path] = threading.RLock()
        return lock


def _line_index(path):
    """(inode, offset indexed up to, {kind: [(start, length)]}) of the
    complete lines of transcript path that hold one of _INDEX_KINDS
    (quoted). Raises OSError."""
    with _path_lock(path):
        st = os.stat(path)
        memo = _index_memo.get(path)
        if memo is not None and memo[0] == st.st_ino and memo[1] == st.st_mtime_ns \
                and memo[2] == st.st_size:
            return memo[0], memo[3], memo[4]
        if memo is not None and memo[0] == st.st_ino and st.st_size >= memo[3]:
            offset = memo[3]     # it grew: index on (the lists are copied, a
            idx = {k: list(v) for k, v in memo[4].items()}   # reader may hold them)
        else:
            offset, idx = 0, {k: [] for k in _INDEX_KINDS}
        with _open_transcript(path) as f:
            f.seek(offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break        # being written: indexed next time
                start = offset
                offset += len(line)
                if (b'"attachment"' not in line and b'"subtype"' not in line) \
                        or _PRIVATE_NEEDLE in line:
                    continue
                for k, needle in _INDEX_NEEDLES.items():
                    if needle in line:
                        idx[k].append((start, len(line)))
        _index_memo[path] = (st.st_ino, st.st_mtime_ns, st.st_size, offset, idx)
        return st.st_ino, offset, idx


def _indexed_lines(path, kinds):
    """The lines of transcript path that hold one of kinds (each one of
    _INDEX_KINDS, quoted), in file order, read through _line_index; the
    lines written after it (the last one may have no newline yet) are
    searched directly. Never a "session_context" line. Raises OSError."""
    ino, end, idx = _line_index(path)
    spans = sorted({sp for k in kinds for sp in idx.get(k, ())})
    needles = [_INDEX_NEEDLES[k] for k in kinds]
    with _open_transcript(path) as f:
        if os.fstat(f.fileno()).st_ino != ino:   # replaced meanwhile: read it all
            spans, end = [], 0
        for start, length in spans:
            f.seek(start)
            yield f.read(length)
        f.seek(end)
        for line in f:
            if _PRIVATE_NEEDLE not in line and any(n in line for n in needles):
                yield line


def _attachments(path, kind, with_record=False):
    """Yield attachment dicts of the given type (or (record, attachment)
    pairs with with_record), from the transcript's line index (kind is one
    of _INDEX_KINDS). Raises OSError."""
    for line in _indexed_lines(path, (kind,)):
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):
            continue
        att = rec.get("attachment") if isinstance(rec, dict) else None
        if isinstance(att, dict) and att.get("type") == kind:
            yield (rec, att) if with_record else att


# "- name: desc", "- name (alias): desc" or "- name". Groups: name, alias, desc.
_LISTING_LINE = re.compile(r"^- (\S+?)(?: \(([^)]*)\))?(?:: (.*))?$")


def _read_listing(transcript_path):
    """(names | UNKNOWN, {name: description} | UNKNOWN, listing time | None,
    {alias: name} | UNKNOWN) from skill_listing records.

    One streaming pass, memoized by (path, size, mtime_ns)."""
    try:
        st = os.stat(transcript_path)
    except OSError:
        return UNKNOWN, UNKNOWN, None, UNKNOWN
    key = (transcript_path, st.st_size, st.st_mtime_ns)
    if key in _listing_memo:
        return _listing_memo[key]
    names, seen, descs, when, aliases = None, set(), {}, None, {}
    try:
        for rec, att in _attachments(transcript_path, "skill_listing", with_record=True):
            content = att.get("content")
            if isinstance(content, str):
                for line in content.splitlines():
                    m = _LISTING_LINE.match(line.strip())
                    if not m:
                        continue
                    if m.group(3):
                        descs[m.group(1)] = m.group(3)
                    alias = (m.group(2) or "").strip()
                    if alias and not re.search(r"\s", alias) and alias != m.group(1):
                        aliases[alias] = m.group(1)
            batch = att.get("names")
            if att.get("isInitial") is True:
                if not isinstance(batch, list):
                    names, seen = None, set()   # full listing we cannot read
                    continue
                names, seen = [], set()
                when = _iso_seconds(rec.get("timestamp"))
            elif names is None or not isinstance(batch, list):
                continue   # delta before any usable full listing, or unreadable
            for n in batch:
                if isinstance(n, str) and n not in seen:
                    seen.add(n)
                    names.append(n)
    except OSError:
        return UNKNOWN, UNKNOWN, None, UNKNOWN
    result = (UNKNOWN if names is None else names, descs,
              None if names is None else when, aliases)
    _listing_memo[key] = result
    return result


def loaded_skills(transcript_path):
    return _read_listing(transcript_path)[0]


_RELOAD_TAG = "<command-name>/reload-plugins</command-name>"


def last_plugin_reload(transcript_path):
    """ISO time of the last /reload-plugins run in this session, or None
    (none found, or the file cannot be read).

    Claude Code writes a local command as a user record whose content is a
    string starting with <command-name>/reload-plugins</command-name>; a
    typed prompt has a list of content blocks, so it never matches. Only
    the command name is compared. One streaming pass, memoized by (path,
    size, mtime_ns)."""
    try:
        st = os.stat(transcript_path)
    except (OSError, TypeError, ValueError):
        return None
    key = (transcript_path, st.st_size, st.st_mtime_ns)
    if key in _reload_memo:
        return _reload_memo[key]
    needle = _RELOAD_TAG.encode()
    when = None
    try:
        with _open_transcript(transcript_path) as f:
            for line in f:
                if needle not in line:
                    continue
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(rec, dict) or rec.get("type") != "user" \
                        or rec.get("isSidechain") is True:
                    continue
                msg = rec.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                ts = rec.get("timestamp")
                if isinstance(content, str) and content.lstrip().startswith(_RELOAD_TAG) \
                        and isinstance(ts, str) and _iso_seconds(ts) is not None:
                    when = ts
    except OSError:
        return None
    _reload_memo[key] = when
    return when


# Title records Claude Code writes at the top level of a transcript (last
# one wins): {"type":"custom-title","customTitle":...} from /rename,
# {"type":"agent-name","agentName":...} and {"type":"ai-title","aiTitle":...}.
_TITLE_KEYS = {"custom-title": ("custom", "customTitle"),
               "agent-name": ("agent", "agentName"),
               "ai-title": ("ai", "aiTitle")}
_TITLE_NEEDLES = (b'"custom-title"', b'"agent-name"', b'"ai-title"')
MAX_TITLE = 200   # characters kept of a title


def transcript_titles(transcript_path):
    """{"custom" | "agent" | "ai": title} from a transcript's title records
    (the last of each kind; {} when there is none or the file cannot be
    read). Streams the file keeping only the titles. Memoized per path with
    the read offset: when the file has only grown, only the new complete
    lines are read."""
    try:
        st = os.stat(transcript_path)
    except (OSError, TypeError, ValueError):
        return {}
    ident = (st.st_dev, st.st_ino)
    memo = _titles_memo.get(transcript_path)
    if memo is not None and memo[0] == ident and memo[1] == st.st_size:
        return dict(memo[2])
    if memo is not None and memo[0] == ident and memo[1] < st.st_size:
        offset, titles = memo[1], dict(memo[2])
    else:
        offset, titles = 0, {}
    try:
        with _open_transcript(transcript_path) as f:
            f.seek(offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break   # being written: read it next time
                offset += len(line)
                if not any(n in line for n in _TITLE_NEEDLES):
                    continue
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                kind = rec.get("type") if isinstance(rec, dict) else None
                if kind not in _TITLE_KEYS:
                    continue
                slot, field_name = _TITLE_KEYS[kind]
                value = rec.get(field_name)
                if isinstance(value, str) and value.strip():
                    titles[slot] = " ".join(value.split())[:MAX_TITLE]
    except OSError:
        return {}
    _titles_memo[transcript_path] = (ident, offset, titles)
    return dict(titles)


# ---------------------------------------------------------------- agents

def _agent_names(d):
    """Frontmatter names of <d>/*.md, sorted: a file without a "name" in
    frontmatter is not an agent (live test, 2.1.339: the type is the
    frontmatter name, not the file name). [] if d does not exist; UNKNOWN
    if it exists but cannot be read."""
    try:
        entries = sorted(os.listdir(d))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return UNKNOWN
    names = set()
    for entry in entries:
        if not entry.endswith(".md"):
            continue
        path = os.path.join(d, entry)
        if not os.path.isfile(path):
            continue
        text = _read_text(path)
        if text is None:
            return UNKNOWN
        name = parse_frontmatter(text).get("name", "").strip()
        if name and not re.search(r"\s", name):
            names.add(name)
    return sorted(names)


def plugin_agents(install_path):
    """Bare agent names of a plugin (<installPath>/agents/*.md frontmatter
    names; Claude Code lists them as "<plugin>:<name>"). [] without an
    agents/ directory or install path; UNKNOWN if unreadable."""
    if not install_path:
        return []
    return _agent_names(os.path.join(install_path, "agents"))


def user_agents():
    """~/.claude/agents/*.md frontmatter names (listed bare)."""
    return _agent_names(os.path.join(claude_dir(), "agents"))


def project_agents(dir):
    """<dir>/.claude/agents/*.md frontmatter names; [] in the home
    directory, where that is the user agents directory. A project agent
    wins over a user agent of the same name (live test, 2.1.339)."""
    if not dir or _same_path(dir, home()):
        return []
    return _agent_names(os.path.join(dir, ".claude", "agents"))


def loaded_agents(transcript_path):
    """(agent types | UNKNOWN, built-in types) from agent_listing_delta
    records: the last isInitial record, plus addedTypes and minus
    removedTypes of later ones (/reload-plugins sends such a delta, so a
    plugin turned off loses its agents without a restart). Built-in types
    are builtInTypes and builtInPluginTypes since that initial record.
    (UNKNOWN, set()) without a usable initial record or when unreadable."""
    types, builtin = None, set()
    try:
        for att in _attachments(transcript_path, "agent_listing_delta"):
            added, removed = att.get("addedTypes"), att.get("removedTypes")
            if att.get("isInitial") is True:
                types, builtin = (set() if isinstance(added, list) else None), set()
            if types is None:
                continue
            for t in removed if isinstance(removed, list) else []:
                types.discard(t)
            for t in added if isinstance(added, list) else []:
                if isinstance(t, str):
                    types.add(t)
            for key in ("builtInTypes", "builtInPluginTypes"):
                v = att.get(key)
                builtin |= {t for t in v if isinstance(t, str)} if isinstance(v, list) \
                    else set()
    except OSError:
        return UNKNOWN, set()
    if types is None:
        return UNKNOWN, set()
    return types, builtin & types


def last_full_listing_time(transcript_path):
    """Epoch seconds of the skill_listing record that loaded_skills() starts
    from (the last readable isInitial one), or None if unknown."""
    return _read_listing(transcript_path)[2]


def _iso_seconds(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def listing_descriptions(transcript_path):
    """{name: description} from skill_listing content lines, or UNKNOWN."""
    return _read_listing(transcript_path)[1]


def listing_aliases(transcript_path):
    """{alias: skill name} from "- name (alias): ..." skill_listing lines,
    or UNKNOWN."""
    return _read_listing(transcript_path)[3]


_VERSION_STR = re.compile(r"^\d+\.\d+\.\d+[0-9A-Za-z.+-]*$")


def _session_record_version(line):
    """Version of a user / assistant record or a skill_listing attachment,
    else None. Other records (system, summaries) may be written by a
    different Claude Code process, so they do not count."""
    if b'"version"' not in line or _PRIVATE_NEEDLE in line:
        return None   # session_context (it holds the user's email) is never parsed
    try:
        rec = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(rec, dict) or not isinstance(rec.get("version"), str):
        return None
    att = rec.get("attachment")
    if rec.get("type") in ("user", "assistant") or (
            isinstance(att, dict) and att.get("type") == "skill_listing"):
        v = rec["version"]
        return v if _VERSION_STR.match(v) else None
    return None


def transcript_version(transcript_path, tail=256 * 1024, max_tail=8 * 1024 * 1024):
    """Claude Code version of the session: the version of the last user or
    assistant record (or skill_listing attachment) in the file tail. Records
    of other types are skipped. The tail grows up to max_tail; UNKNOWN if
    no such record is found."""
    try:
        with _open_transcript(transcript_path) as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            while True:
                start = max(0, size - tail)
                f.seek(start)
                data = f.read(size - start)
                lines = data.split(b"\n")
                if start > 0:
                    lines = lines[1:]   # first line is partial
                for line in reversed(lines):
                    v = _session_record_version(line)
                    if v:
                        return v
                if start == 0 or tail >= max_tail:
                    return UNKNOWN
                tail *= 4
    except OSError:
        return UNKNOWN


def invoked_skills(transcript_path):
    """Names of the skills the session ran: skills[].name of every
    invoked_skills attachment (each record repeats the earlier names).
    Only the names are kept, never the skill content. set() if there is no
    such record; UNKNOWN if the file cannot be read."""
    names = set()
    try:
        for att in _attachments(transcript_path, "invoked_skills"):
            skills = att.get("skills")
            for s in skills if isinstance(skills, list) else []:
                n = s.get("name") if isinstance(s, dict) else None
                if isinstance(n, str) and n:
                    names.add(n)
    except (OSError, TypeError, ValueError):
        return UNKNOWN
    return names


# ---------------------------------------------------------------- hooks

def parse_hooks(hooks):
    """[{"event", "matcher", "if", "type", "command"}] from a "hooks" object
    ({event: [{"matcher", "hooks": [{"type", "command", ...}]}]}), as
    written: "${CLAUDE_PLUGIN_ROOT}" is not expanded. A missing matcher is
    "*", a missing "if" condition ""; a hook that is not a command has
    command "". [] for None;
    UNKNOWN when the shape is not that."""
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        return UNKNOWN
    out = []
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            return UNKNOWN
        for g in groups:
            if not isinstance(g, dict) or not isinstance(g.get("hooks", []), list):
                return UNKNOWN
            matcher = g.get("matcher")
            matcher = matcher if isinstance(matcher, str) and matcher else "*"
            for h in g.get("hooks", []):
                if not isinstance(h, dict):
                    return UNKNOWN
                kind = h.get("type") if isinstance(h.get("type"), str) else "command"
                cmd = h.get("command") if isinstance(h.get("command"), str) else ""
                cond = h.get("if") if isinstance(h.get("if"), str) else ""
                out.append({"event": str(event), "matcher": matcher, "if": cond, "type": kind,
                            "command": cmd if kind == "command" else ""})
    return out


def plugin_hooks(install_path):
    """parse_hooks of <install_path>/hooks/hooks.json: [] when there is no
    such file, UNKNOWN when it cannot be read or parsed."""
    if not install_path:
        return []
    data = _read_json_memo(os.path.join(install_path, "hooks", "hooks.json"))
    if data is None:
        return []
    if not isinstance(data, dict):
        return UNKNOWN
    return parse_hooks(data.get("hooks"))


HOOK_EVENT_KEYS = ("hookName", "hookEvent", "command", "exitCode", "durationMs")


def hook_events(transcript_path):
    """The hook_success records of a transcript, each reduced to
    HOOK_EVENT_KEYS. stdout, stderr and content (the hook's output) are
    never kept. Claude Code writes such a record only for a hook that
    printed something; how a failed hook is recorded has not been seen.
    UNKNOWN if the file cannot be read."""
    out = []
    try:
        for att in _attachments(transcript_path, "hook_success"):
            out.append({k: att[k] for k in HOOK_EVENT_KEYS if k in att})
    except OSError:
        return UNKNOWN
    return out


def mcp_status(transcript_path):
    """McpStatus from deferred_tools_delta records. Most records carry
    neither key, so each key is taken from the last record that has it (as
    a list); a key that no record has is UNKNOWN. UNKNOWN if there is no
    such record at all."""
    keys = {"pendingMcpServers": UNKNOWN, "failedMcpServers": UNKNOWN}
    seen = False
    try:
        for att in _attachments(transcript_path, "deferred_tools_delta"):
            seen = True
            for key in keys:
                v = att.get(key)
                if isinstance(v, list):
                    keys[key] = [x for x in v if isinstance(x, str)]
    except OSError:
        return UNKNOWN
    if not seen:
        return UNKNOWN
    return McpStatus(pending=keys["pendingMcpServers"], failed=keys["failedMcpServers"])


# ---------------------------------------------------------------- MCP overview

MCP_AUTH_CACHE = "mcp-needs-auth-cache.json"


def mcp_auth_cache():
    """{server key: ISO UTC time it was last flagged} from Claude Code's
    ~/.claude/mcp-needs-auth-cache.json (keys like "plugin:design:figma",
    values {"timestamp": ms}; a value that is not such a time is UNKNOWN).
    {} when the file is absent, UNKNOWN when it cannot be read. Only this
    cache is read: never .credentials.json."""
    data = read_json(os.path.join(claude_dir(), MCP_AUTH_CACHE))
    if data is None:
        return {}
    if not isinstance(data, dict):
        return UNKNOWN
    return {k: iso_ms(v.get("timestamp")) if isinstance(v, dict) else UNKNOWN
            for k, v in data.items() if isinstance(k, str)}


def _mcp_lists(data, out):
    """Add the enabledMcpjsonServers / disabledMcpjsonServers names and
    enableAllProjectMcpServers of one settings or project object to out;
    False when data cannot be read."""
    if data is None:
        return True
    if not isinstance(data, dict):
        return False
    for key in ("enabledMcpjsonServers", "disabledMcpjsonServers"):
        v = data.get(key)
        if isinstance(v, list):
            out[key].update(x for x in v if isinstance(x, str))
    if data.get("enableAllProjectMcpServers") is True:
        out["all"] = True
    return True


def project_mcp_entries(dir):
    """MCP servers configured for dir, Claude Code's precedence first:
    local (~/.claude.json projects[dir].mcpServers), project (<dir>/.mcp.json)
    and user (~/.claude.json mcpServers). A list of {"name", "scope",
    "approved"}; a .mcp.json server named in disabledMcpjsonServers (of
    ~/.claude.json or a settings file) is left out, "approved" is True when
    enabledMcpjsonServers names it or enableAllProjectMcpServers is set,
    None when nothing answered yet, UNKNOWN when a file that could answer
    cannot be read (True for local and user servers). A file that cannot be
    read gives one entry with name UNKNOWN. Server configs (commands, URLs,
    headers) are not returned."""
    d = os.path.abspath(dir)
    cj = read_json(claude_json_path())
    out, seen = [], set()

    def add(names, scope, approved=True):
        for name in names:
            if name not in seen:
                seen.add(name)
                out.append({"name": name, "scope": scope, "approved": approved})

    lists = {"enabledMcpjsonServers": set(), "disabledMcpjsonServers": set(), "all": False}
    readable = True
    proj = None
    if cj is not None and not isinstance(cj, dict):
        out.append({"name": UNKNOWN, "scope": "local", "approved": UNKNOWN})
        readable = False
    elif isinstance(cj, dict):
        projs = cj.get("projects") if isinstance(cj.get("projects"), dict) else {}
        proj = projs.get(os.path.realpath(d))   # Claude Code's key (mcpswitch.project_key)
        if isinstance(proj, dict):
            add(_server_names({"mcpServers": proj.get("mcpServers") or {}}), "local")
            readable = _mcp_lists(proj, lists)
    for layer in read_settings_layers(d).values():
        if not layer.same_as_user and not _mcp_lists(layer.data, lists):
            readable = False
    mj = read_json(os.path.join(d, ".mcp.json"))
    if mj is not None and not isinstance(mj, dict):
        out.append({"name": UNKNOWN, "scope": "project", "approved": UNKNOWN})
    elif isinstance(mj, dict):
        for name in _server_names(mj):
            if name in lists["disabledMcpjsonServers"]:
                continue
            if lists["all"] or name in lists["enabledMcpjsonServers"]:
                ok = True
            else:
                ok = None if readable else UNKNOWN
            add([name], "project", ok)
    if isinstance(cj, dict):
        add(_server_names({"mcpServers": cj.get("mcpServers") or {}}), "user")
    return out


def project_mcp(dir):
    """Names of project_mcp_entries(dir) (local, .mcp.json and user
    servers; .mcp.json servers turned down in disabledMcpjsonServers are
    left out)."""
    return [e["name"] for e in project_mcp_entries(dir) if isinstance(e["name"], str)]


def disabled_mcp_servers(dir):
    """The names in ~/.claude.json projects[dir].disabledMcpServers: the
    servers turned off for exactly this folder (/mcp "Disable in this
    project"; subfolders do not inherit it, measured on 2.1.340). A set;
    empty when absent, UNKNOWN when the file or the list cannot be read."""
    cj = _read_json_memo(claude_json_path())
    if cj is None:
        return set()
    if not isinstance(cj, dict):
        return UNKNOWN
    projs = cj.get("projects")
    if not isinstance(projs, dict):
        return set()
    # Claude Code keys a folder by its real path (mcpswitch.project_key).
    entry = projs.get(os.path.realpath(os.path.abspath(dir)))
    if entry is None:
        return set()
    v = entry.get("disabledMcpServers", []) if isinstance(entry, dict) else None
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        return UNKNOWN
    return set(v)


def mcp_instruction_names(transcript_path):
    """Server names of the mcp_instructions_delta records of a transcript
    (addedNames, minus later removedNames): the servers that sent
    instructions, and the only local record of claude.ai connector names.
    The instruction text (addedBlocks) is never read into the result.
    UNKNOWN if the file cannot be read."""
    names = set()
    try:
        for att in _attachments(transcript_path, "mcp_instructions_delta"):
            for key, fn in (("addedNames", names.update),
                            ("removedNames", names.difference_update)):
                v = att.get(key)
                if isinstance(v, list):
                    fn(x for x in v if isinstance(x, str))
    except OSError:
        return UNKNOWN
    return names


def mcp_tool_servers(transcript_path):
    """The server part of the MCP tool names ("mcp__<server>__<tool>") the
    deferred_tools_delta records of a transcript list (added minus later
    removed), as Claude Code writes it (characters other than letters,
    digits, "_" and "-" become "_"). UNKNOWN if the file cannot be read."""
    tools = set()
    try:
        for att in _attachments(transcript_path, "deferred_tools_delta"):
            for key, fn in (("addedNames", tools.update),
                            ("removedNames", tools.difference_update)):
                v = att.get(key)
                if isinstance(v, list):
                    fn(x for x in v if isinstance(x, str) and x.startswith("mcp__"))
    except OSError:
        return UNKNOWN
    return {t.split("__")[1] for t in tools if len(t.split("__")) >= 3}


def mcp_tool_prefix(name):
    """The server part of an MCP tool name for server name (see
    mcp_tool_servers)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def mcp_always_load(dir):
    """Names of the MCP servers configured for dir with "alwaysLoad": true
    (~/.claude.json mcpServers and projects[dir].mcpServers, <dir>/.mcp.json):
    Claude Code loads all their tools at the start instead of deferring
    them. Only that flag is read; nothing else of a server config is kept."""
    d = os.path.abspath(dir)
    cj = _read_json_memo(claude_json_path())
    configs = []
    if isinstance(cj, dict):
        configs.append(cj.get("mcpServers"))
        projs = cj.get("projects") if isinstance(cj.get("projects"), dict) else {}
        p = projs.get(os.path.realpath(d))   # Claude Code's key (mcpswitch.project_key)
        if isinstance(p, dict):
            configs.append(p.get("mcpServers"))
    mj = _read_json_memo(os.path.join(d, ".mcp.json"))
    if isinstance(mj, dict):
        configs.append(mj.get("mcpServers") if isinstance(mj.get("mcpServers"), dict) else mj)
    out = set()
    for c in configs:
        if isinstance(c, dict):
            out |= {k for k, v in c.items() if isinstance(k, str) and isinstance(v, dict)
                    and v.get("alwaysLoad") is True}
    return out


def session_mcp_tools(transcript_path):
    """Which MCP tools a session had at the start and which were deferred
    (loaded when used), from its transcript (measured on 2.1.340):

    - prompt_snapshot attachments list the full tool definitions sent at
      the start (the last one with tools counts: a compaction sends them
      again);
    - deferred_tools_delta attachments list deferred tools (addedNames
      minus later removedNames) and, in surfacedNames, the deferred tools
      whose definitions were sent at the start anyway.

    {"recorded": bool (any such record), "start": {tool name: characters of
    its definition | None}, "deferred": set of tool names, "servers":
    {tool name prefix: server name}}. Only mcp__ names are kept, and of a
    definition only its length (the text is never kept). UNKNOWN if the
    file cannot be read."""
    snap, added, surfaced, servers = None, set(), {}, {}
    recorded = False
    try:
        for att in _attachments(transcript_path, "prompt_snapshot"):
            tools = att.get("tools")
            if not isinstance(tools, list):
                continue
            recorded = True
            mcp = {}
            for t in tools:
                name = t.get("name") if isinstance(t, dict) else None
                if not isinstance(name, str) or not name.startswith("mcp__"):
                    continue
                mcp[name] = len(json.dumps({k: v for k, v in t.items() if k != "name"},
                                           sort_keys=True, default=str))
                if isinstance(t.get("server"), str) and len(name.split("__")) >= 3:
                    servers[name.split("__")[1]] = t["server"]
            if tools:
                snap = mcp
        for att in _attachments(transcript_path, "deferred_tools_delta"):
            recorded = True
            for key, fn in (("addedNames", added.update),
                            ("removedNames", added.difference_update)):
                v = att.get(key)
                if isinstance(v, list):
                    fn(x for x in v if isinstance(x, str) and x.startswith("mcp__"))
            names, defs = att.get("surfacedNames"), att.get("surfacedDefinitions")
            sizes = {}
            for x in defs if isinstance(defs, list) else []:
                if isinstance(x, dict) and isinstance(x.get("name"), str):
                    sizes[x["name"]] = len(json.dumps(x.get("definition"), sort_keys=True,
                                                      default=str))
            for n in names if isinstance(names, list) else []:
                if isinstance(n, str) and n.startswith("mcp__"):
                    surfaced[n] = sizes.get(n)
    except OSError:
        return UNKNOWN
    start = dict(snap or {})
    for n, size in surfaced.items():
        start.setdefault(n, size)
    return {"recorded": recorded, "start": start,
            "deferred": {n for n in added if n not in start}, "servers": servers}


# ---------------------------------------------------------------- session context

CONTEXT_KINDS = ("CLAUDE.md", "skills", "MCP", "agents")
_CONTEXT_TYPES = ("instructions", "skill_listing", "mcp_instructions_delta",
                  "agent_listing_delta")


def _chars(v):
    return len(v) if isinstance(v, str) else UNKNOWN


def _sum_chars(values):
    total = 0
    for v in values:
        if v is UNKNOWN:
            return UNKNOWN
        total += v
    return total


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def context_parts(transcript_path):
    """What the session put into its context at the start, by size only:
    a list of {"kind", "source", "chars"} (kind one of CONTEXT_KINDS).

    CLAUDE.md: one row per file of the last "instructions" record (it is
    sent again after a compaction), source its path. skills: the skill
    listing (the last full one plus later deltas). MCP: the instruction
    blocks of mcp_instructions_delta (added minus removed). agents: the
    agent lines of agent_listing_delta (the last initial one plus later
    deltas). A kind without a record has no row. chars is the length of
    the text (UNKNOWN when it is not a string); the text itself is never
    kept. UNKNOWN if the file cannot be read."""
    needles = [('"%s"' % k).encode() for k in _CONTEXT_TYPES]
    md = None            # [(path, chars)] of the last instructions record
    skills = None        # [chars, entries]
    mcp = {}             # server name -> chars
    agents = None        # agent type -> chars
    try:
        for line in _indexed_lines(transcript_path, _CONTEXT_TYPES):
            if not any(n in line for n in needles):
                continue
            try:
                rec = json.loads(line)
            except (ValueError, RecursionError):
                continue
            att = rec.get("attachment") if isinstance(rec, dict) else None
            kind = att.get("type") if isinstance(att, dict) else None
            if kind == "instructions":
                files = att.get("files")
                md = [(x.get("path") if isinstance(x.get("path"), str) else UNKNOWN,
                       _chars(x.get("content")))
                      for x in (files if isinstance(files, list) else [])
                      if isinstance(x, dict)]
            elif kind == "skill_listing":
                names = att.get("names")
                n = len(names) if isinstance(names, list) else UNKNOWN
                c = _chars(att.get("content"))
                if att.get("isInitial") is True or skills is None:
                    skills = [c, n]
                else:
                    skills = [_sum_chars([skills[0], c]),
                              _sum_chars([skills[1], n])]
            elif kind == "mcp_instructions_delta":
                removed = att.get("removedNames")
                for name in removed if isinstance(removed, list) else []:
                    if isinstance(name, str):
                        mcp.pop(name, None)
                names, blocks = att.get("addedNames"), att.get("addedBlocks")
                if isinstance(names, list) and isinstance(blocks, list):
                    for name, block in zip(names, blocks):
                        if isinstance(name, str):
                            mcp[name] = _chars(block)
            elif kind == "agent_listing_delta":
                if att.get("isInitial") is True or agents is None:
                    agents = {}
                removed = att.get("removedTypes")
                for t in removed if isinstance(removed, list) else []:
                    if isinstance(t, str):
                        agents.pop(t, None)
                types, lines = att.get("addedTypes"), att.get("addedLines")
                if isinstance(types, list) and isinstance(lines, list):
                    for t, text in zip(types, lines):
                        if isinstance(t, str):
                            agents[t] = _chars(text)
    except OSError:
        return UNKNOWN
    out = [{"kind": "CLAUDE.md", "source": p, "chars": c} for p, c in md or []]
    if skills is not None:
        n = skills[1]
        entries = "unknown entries" if n is UNKNOWN else "%d entr%s" % (
            n, "y" if n == 1 else "ies")
        out.append({"kind": "skills", "source": "skill listing (%s)" % entries,
                    "chars": skills[0]})
    if mcp:
        out.append({"kind": "MCP", "source": _plural(len(mcp), "instruction block"),
                    "chars": _sum_chars(mcp.values())})
    if agents:
        out.append({"kind": "agents", "source": _plural(len(agents), "agent type"),
                    "chars": _sum_chars(agents.values())})
    return out


def text_chars(path):
    """The length of a text file as Claude Code records it in an
    "instructions" record (surrounding whitespace trimmed); UNKNOWN when it
    is missing or cannot be read. Only the length is returned."""
    text = _read_text(path) if isinstance(path, str) else None
    return UNKNOWN if text is None else len(text.strip())


# ---------------------------------------------------------------- hook injections

# What hooks put into a session's context (live test, 2.1.34x, 2026-12-09):
# a hook that returns hookSpecificOutput.additionalContext is recorded as a
# "hook_additional_context" attachment {hookName (the event, e.g.
# "SessionStart"), hookEvent, hookKinds (e.g. ["OfficialPluginHookText
# superpowers@claude-plugins-official"], or null), content: [str]}; its
# "hook_success" record then has an empty "content". A SessionStart hook
# that prints plain text has it in the "content" of its "hook_success"
# record ({hookName "SessionStart:startup", command, hookKinds}). Stop and
# PostToolUse hooks that print without additionalContext have an empty
# content. After a compaction ("system" record, subtype "compact_boundary")
# the SessionStart hooks run again ("SessionStart:compact") and inject
# again. Lines of the "session_context" attachment (it holds the user's
# email) are skipped before they are parsed.
_INJECT_KINDS = ("hook_additional_context", "hook_success", "compact_boundary")
_INJECT_NEEDLES = tuple(('"%s"' % k).encode() for k in _INJECT_KINDS)
_PRIVATE_NEEDLE = b'"session_context"'
_inject_memo = {}       # (path, size, mtime_ns) -> hook_injections result


def _hook_owner(kinds):
    """The plugin id in a hookKinds list ("<Kind> <name>@<marketplace>"),
    or None."""
    for k in kinds if isinstance(kinds, list) else []:
        if isinstance(k, str):
            last = k.rsplit(" ", 1)[-1]
            if "@" in last:
                return last
    return None


def _stat_key(path):
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return (path, st.st_size, st.st_mtime_ns)


def hook_injections(transcript_path):
    """What hooks added to a session's context, by size only: {"items":
    [{"event", "hook" (hookName), "owner" (plugin id | None), "command"
    (hook_success only, to match configured hooks; never shown) | None,
    "chars", "segment" (compactions before it)}], "compacts": n}. Only
    records with a non-empty text count. The text itself is never kept.
    UNKNOWN if the file cannot be read."""
    key = _stat_key(transcript_path)
    if key is None:
        return UNKNOWN
    if key in _inject_memo:
        return _inject_memo[key]
    items, segment = [], 0
    try:
        for line in _indexed_lines(transcript_path, _INJECT_KINDS):
            if _PRIVATE_NEEDLE in line or not any(n in line for n in _INJECT_NEEDLES):
                continue
            try:
                rec = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(rec, dict) or rec.get("isSidechain") is True:
                continue   # a subagent's own context (as conversation())
            if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
                segment += 1
                continue
            att = rec.get("attachment")
            kind = att.get("type") if isinstance(att, dict) else None
            if kind == "hook_additional_context":
                content = att.get("content")
                texts = content if isinstance(content, list) else [content]
                chars = sum(len(t) for t in texts if isinstance(t, str))
                command = None
            elif kind == "hook_success":
                chars = _chars(att.get("content"))
                chars = chars if isinstance(chars, int) else 0
                command = att.get("command") if isinstance(att.get("command"), str) \
                    else None
            else:
                continue
            if not chars:
                continue
            event = att.get("hookEvent")
            items.append({"event": event if isinstance(event, str) else None,
                          "hook": _str_or_none(att.get("hookName")),
                          "owner": _hook_owner(att.get("hookKinds")),
                          "command": command, "chars": chars, "segment": segment})
    except OSError:
        return UNKNOWN
    out = {"items": items, "compacts": segment}
    _inject_memo[key] = out
    return out


_RUN_KINDS = ("stop_hook_summary", "hook_success", "hook_additional_context")
_RUN_NEEDLES = tuple(('"%s"' % k).encode() for k in _RUN_KINDS)
_runs_memo = {}         # (path, size, mtime_ns) -> hook_run_counts result


def hook_run_counts(transcript_path):
    """How often hooks ran in a session, by event, for hooks whose own
    records no longer name them (Claude Code 2.1.34x writes "command hook
    N" in place of the command, so runs cannot be matched to a configured
    hook): {"events": {event: times it fired with hooks}, "runs": hook runs
    recorded, "exact": {event: True when every firing is recorded}}. Stop:
    one "stop_hook_summary" system record per firing (written whether a
    hook printed or not; hookCount = hooks run). Other events: distinct
    hook_success / hook_additional_context records (written only when a
    hook printed), so a lower bound. Subagent records are not counted.
    UNKNOWN if the file cannot be read."""
    key = _stat_key(transcript_path)
    if key is None:
        return UNKNOWN
    if key in _runs_memo:
        return _runs_memo[key]
    events, runs, seen = {}, 0, set()
    try:
        for line in _indexed_lines(transcript_path, _RUN_KINDS):
            if _PRIVATE_NEEDLE in line or not any(n in line for n in _RUN_NEEDLES):
                continue
            try:
                rec = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(rec, dict) or rec.get("isSidechain") is True:
                continue
            if rec.get("type") == "system" and rec.get("subtype") == "stop_hook_summary":
                n = rec.get("hookCount")
                events["Stop"] = events.get("Stop", 0) + 1
                runs += n if isinstance(n, int) and not isinstance(n, bool) else 0
                continue
            att = rec.get("attachment")
            if not isinstance(att, dict) or att.get("type") not in (
                    "hook_success", "hook_additional_context"):
                continue
            event = att.get("hookEvent")
            if not isinstance(event, str) or event == "Stop":
                continue
            fired = (event, _str_or_none(att.get("toolUseID")))
            if fired[1] is None or fired not in seen:
                events[event] = events.get(event, 0) + 1
                seen.add(fired)
            if att.get("type") == "hook_success":
                runs += 1
    except OSError:
        return UNKNOWN
    out = {"events": events, "runs": runs, "exact": {"Stop": True} if "Stop" in events
           else {}}
    _runs_memo[key] = out
    return out


def _str_or_none(v):
    return v if isinstance(v, str) else None


def context_now(transcript_path):
    """The session's context size at its last reply: {"tokens" (input +
    cache read + cache creation of the last main-chain reply), "at" (its
    timestamp | None), "compacted" (a compaction came after it: tokens is
    then the compaction's postTokens when recorded)}, or None when no reply
    is recorded; UNKNOWN if the file cannot be read. Taken from
    conversation() (no read of its own)."""
    conv = conversation(transcript_path)
    if conv is UNKNOWN:
        return UNKNOWN
    turns = conv["turns"]
    last = None
    if turns:
        t = turns[-1]
        last = {"tokens": t["tokens"], "at": t["at"], "compacted": False}
    for c in conv["compacts"]:
        if c["after_turn"] < len(turns):
            continue     # a reply came after it
        if last is not None or c["post"] is not None:
            last = {"tokens": c["post"], "at": c["at"], "compacted": True}
    return last


# ---------------------------------------------------------------- conversation

# A session's conversation by size (round 4 Step 3): one turn per assistant
# reply on the main chain (a reply is written as several records that share
# message.id and usage; its context = input + cache read + cache creation
# tokens), the compactions (compact_boundary) and every tool result's length.
# Subagent (sidechain) records are skipped: they have their own context.
# Only names, numbers and a short target label of each tool call (file name,
# first words of a Bash command, MCP tool name...) are kept, never message or
# tool-result text; lines of the "session_context" attachment are skipped
# before they are parsed. Kept in memory only (by path; a transcript that
# grew is read on from where the last read stopped).
_CONV_NEEDLES = (b'"assistant"', b'"user"', b'"compact_boundary"')
_conv_memo = {}         # path -> (inode, offset read up to, mtime_ns, size, _Conv)
# Control characters, and the invisible format and bidi controls (zero-width,
# LRM/RLM, embeddings, overrides, isolates U+2066-2069, ALM, BOM) that could
# reorder or hide what a label shows.
_CTRL_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u00a0\u00ad\u061c\u180e\u2000-\u200f"
                         "\u2028-\u202f\u205f-\u206f\ufeff\ufff9-\ufffb]")
TARGET_MAX = 24         # characters of a tool call's target label
# A Bash label keeps only the command's name and, for tools with
# subcommands, a plain subcommand word, or the name of a script file it
# runs: never options, values, hosts, URLs or anything else that may be a
# password or token (sshpass -p x, mysql -px, user:pw@host, sk-ant-...).
_CMD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.+-]{0,23}$")
_SECRET_PREFIX = re.compile(r"^(sk-|ghp_|gho_|ghs_|github_pat_|glpat-|xox[abprs]-|AKIA|AIza|ya29\.)")
_SUBCOMMAND = re.compile(r"^[a-z][a-z-]{0,19}$")
_SCRIPT = re.compile(r"^[A-Za-z0-9_-]{1,24}\.(py|sh|bash|js|mjs|cjs|ts|rb|pl|php|lua)$")
_SUBCOMMAND_TOOLS = {
    "git", "gh", "npm", "npx", "pnpm", "yarn", "bun", "deno", "cargo", "go", "uv", "pip",
    "pip3", "poetry", "docker", "podman", "kubectl", "helm", "systemctl", "journalctl",
    "tmux", "claude", "cck", "make", "apt", "apt-get", "brew", "dnf", "yum", "snap",
    "terraform", "gcloud", "aws", "az", "conda", "mamba", "rustup", "dotnet", "mvn",
    "gradle", "flutter", "dart", "pytest", "ruff", "node", "jj", "hg", "svn"}
_PREFIX_WORDS = {"sudo", "time", "nohup", "exec", "command", "builtin", "nice"}


def _label(text, limit=TARGET_MAX):
    """text without control characters, at most limit characters."""
    text = _CTRL_CHARS.sub("", text).strip()
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def _command_words(command):
    """What a shell command runs, safe to show: its command name (without
    its folder) and a plain subcommand word (git status) or the script file
    it runs (python3 run.py). Options, values, hosts and other words are
    dropped: they may hold a password or token. "" when the command does
    not start with a plain name (e.g. API_KEY=x make)."""
    parts = [p.strip() for p in re.split(r"&&|\|\||;|\||\n", command)]
    parts = [p for p in parts if p]
    # "cd <dir> && make" is about make
    part = next((p for p in parts if p.split()[0] != "cd"), parts[0] if parts else "")
    words = part.split()
    while words and (words[0] in _PREFIX_WORDS or words[0] == "timeout" or
                     words[0].replace(".", "").replace("s", "").isdigit()
                     and len(words) > 1):
        words = words[1:]
    if not words:
        return ""
    first = words[0]
    if "/" in first.rstrip("/"):
        first = os.path.basename(first.rstrip("/"))
    if not _CMD_NAME.match(first) or len(first) > 20 or \
            sum(c.isdigit() for c in first) > 3 or _SECRET_PREFIX.match(first):
        return ""
    out = [first]
    if len(words) > 1:
        w = words[1]
        script = os.path.basename(w) if "/" in w and "@" not in w and ":" not in w else w
        if first in _SUBCOMMAND_TOOLS and _SUBCOMMAND.match(w):
            out.append(w)
        elif _SCRIPT.match(script):
            out.append(script)
    return " ".join(out)


def tool_target(name, inp):
    """A short label of what a tool call worked on, from its input: the
    file name (Read, Edit, Write...), the first words of a Bash command,
    the host of a URL, the agent type, the skill; "" for anything else
    (search patterns and queries are content and are not shown)."""
    if not isinstance(inp, dict) or not isinstance(name, str):
        return ""
    for key in ("file_path", "notebook_path"):
        v = inp.get(key)
        if isinstance(v, str) and v:
            return _label(os.path.basename(v.rstrip("/")) or v)
    if name == "Bash":
        v = inp.get("command")
        return _label(_command_words(v)) if isinstance(v, str) else ""
    if name in ("Grep", "Glob", "LS"):
        v = inp.get("path")
        return _label(os.path.basename(v.rstrip("/")) or v) if isinstance(v, str) and v \
            else ""
    if name == "WebFetch":
        v = inp.get("url")
        m = re.match(r"^[a-z]+://([^/?#]*)", v) if isinstance(v, str) else None
        host = m.group(1).rsplit("@", 1)[-1].split(":", 1)[0] if m else ""
        return _label(host) if re.match(r"^[A-Za-z0-9.-]+$", host) else ""
    if name in ("Task", "Agent"):
        v = inp.get("subagent_type")
        return _label(v) if isinstance(v, str) else ""
    if name == "Skill":
        v = inp.get("skill") or inp.get("command")
        return _label(v) if isinstance(v, str) else ""
    return ""


def tool_short(name):
    """A tool's name as shown: an MCP tool without its prefix
    ("mcp__claude_ai_Notion__notion-search" -> "notion-search")."""
    if not isinstance(name, str):
        return "?"
    if name.startswith("mcp__") and name.count("__") >= 2:
        return _label(name.split("__", 2)[2])
    return _label(name)


def tool_server(name):
    """The MCP server of an MCP tool's name, as people know it
    ("mcp__claude_ai_Notion__notion-search" -> "Notion",
    "mcp__plugin_playwright_playwright__x" -> "playwright"), else ""."""
    if not isinstance(name, str) or not name.startswith("mcp__") or name.count("__") < 2:
        return ""
    server = name.split("__", 2)[1]
    if server.startswith("claude_ai_"):
        server = server[len("claude_ai_"):].replace("_", " ")
    elif server.startswith("plugin_") and server.count("_") >= 2:
        server = server.rsplit("_", 1)[1]
    return _label(server, 24)


def _result_size(content):
    """(characters, images) of a tool_result's content."""
    if isinstance(content, str):
        return len(content), 0
    chars = images = 0
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and isinstance(b.get("text"), str):
            chars += len(b["text"])
        elif b.get("type") == "image":
            images += 1
    return chars, images


def _user_kind(content):
    """What a user record that is not a tool result is: "user message",
    "command" (a slash command), "notice" (a background task's notice) or
    None (command output and other records that are not a prompt). Only
    the leading tag is looked at."""
    if isinstance(content, list):
        texts = [b.get("text") for b in content if isinstance(b, dict)
                 and b.get("type") == "text"]
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = texts[0] if texts and isinstance(texts[0], str) else (
            "" if texts or any(isinstance(b, dict) and b.get("type") == "image"
                               for b in content) else None)
    if not isinstance(content, str):
        return None
    head = content.lstrip()[:40]
    if head.startswith("<command-name>") or head.startswith("<command-message>"):
        return "command"
    if head.startswith("<local-command-") or head.startswith("<bash-stdout>") \
            or head.startswith("<bash-stderr>"):
        return None
    if head.startswith("<task-notification>"):
        return "notice"
    return "user message"


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


class _Conv:
    """What conversation() collects, fed one record at a time."""

    def __init__(self):
        self.turns, self.compacts, self.results = [], [], []
        self.by_msg = {}      # message id -> turn dict
        self.calls = {}       # tool_use id -> (tool, target, turn number)
        self.asked = []       # what came from the user since the last reply
        self.sidechain = 0

    def feed(self, rec):
        if rec.get("isSidechain") is True:
            self.sidechain += 1
            return
        kind = rec.get("type")
        if kind == "system" and rec.get("subtype") == "compact_boundary":
            meta = rec.get("compactMetadata")
            meta = meta if isinstance(meta, dict) else {}
            kept = meta.get("preservedMessages")
            kept = kept.get("allUuids") or kept.get("uuids") if isinstance(kept, dict) \
                else None
            trig = meta.get("trigger")
            self.compacts.append({
                "at": _str_or_none(rec.get("timestamp")), "pre": _int(meta.get("preTokens")),
                "post": _int(meta.get("postTokens")),
                "trigger": trig if trig in ("auto", "manual") else None,
                "after_turn": len(self.turns),
                "kept": [u for u in kept if isinstance(u, str)] if isinstance(kept, list)
                else []})
            return
        msg = rec.get("message")
        if not isinstance(msg, dict):
            return
        content = msg.get("content")
        if kind == "assistant":
            mid = msg.get("id") if isinstance(msg.get("id"), str) else rec.get("uuid")
            turn = self.by_msg.get(mid)
            if turn is None:
                use = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                parts = [_int(use.get(k)) for k in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
                if not any(parts) or rec.get("isApiErrorMessage") is True:
                    return
                turn = {"n": len(self.turns) + 1, "at": _str_or_none(rec.get("timestamp")),
                        "model": _str_or_none(msg.get("model")),
                        "tokens": sum(x or 0 for x in parts), "input": parts[0],
                        "cache_read": parts[1], "cache_made": parts[2], "tools": [],
                        "asked": sorted(set(self.asked)), "segment": len(self.compacts)}
                self.asked = []
                self.turns.append(turn)
                if mid is not None:
                    self.by_msg[mid] = turn
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    name = b.get("name") if isinstance(b.get("name"), str) else "?"
                    target = tool_target(name, b.get("input"))
                    turn["tools"].append({"tool": tool_short(name), "target": target,
                                          "server": tool_server(name)})
                    if isinstance(b.get("id"), str):
                        self.calls[b["id"]] = (tool_short(name), target, turn["n"],
                                               tool_server(name))
            return
        if kind != "user":
            return
        if rec.get("isMeta") is True or rec.get("isCompactSummary") is True:
            return
        found = False
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                found = True
                chars, images = _result_size(b.get("content"))
                tool, target, n, server = self.calls.get(b.get("tool_use_id"),
                                                         ("?", "", None, ""))
                self.results.append({"tool": tool, "target": target, "server": server,
                                     "chars": chars,
                                     "images": images, "turn": n,
                                     "segment": len(self.compacts),
                                     "uuid": _str_or_none(rec.get("uuid"))})
        if not found:
            what = _user_kind(content)
            if what:
                self.asked.append(what)

    def result(self):
        return {"turns": [dict(t, tools=list(t["tools"])) for t in self.turns],
                "compacts": [dict(c) for c in self.compacts],
                "results": [dict(r) for r in self.results], "sidechain": self.sidechain}


def conversation(transcript_path):
    """A session's conversation by size, from its transcript: {"turns":
    [{"n", "at", "model" (message.model | None), "tokens" (context size
    of that reply), "input",
    "cache_read", "cache_made", "tools": [{"tool", "target"}], "asked"
    (["user message" | "command" | "notice"] since the reply before),
    "segment" (compactions before it)}], "compacts": [{"at", "pre",
    "post", "trigger", "after_turn" (turns before it), "kept" (uuids of the
    messages it kept)}], "results": [{"tool", "target", "chars", "images",
    "turn" (the turn that called it | None), "segment", "uuid"}],
    "sidechain": subagent records skipped}. Names, numbers and short target
    labels only. UNKNOWN if the file cannot be read."""
    if _stat_key(transcript_path) is None:
        return UNKNOWN
    # One reader at a time: the memo's _Conv is read on in place when the
    # file grows, so two threads would feed the same records twice.
    with _path_lock(transcript_path):
        return _conversation(transcript_path)


# Records written by the API layer ("api-request", "api-request-blob": up to
# 1 MB each, 30 MB in a long session) hold the messages again and would
# pass the "user" needle: skipped by their first bytes before parsing.
_CONV_SKIP = (b'{"type":"api-request', b'{"type":"progress"', b'{"type":"file-history')


def _conversation(transcript_path):
    try:
        st = os.stat(transcript_path)
    except OSError:
        return UNKNOWN
    memo = _conv_memo.get(transcript_path)
    if memo is not None and memo[0] == st.st_ino and memo[2] == st.st_mtime_ns \
            and memo[3] == st.st_size:
        return memo[4].result()
    if memo is not None and memo[0] == st.st_ino and st.st_size >= memo[1]:
        state, offset = memo[4], memo[1]    # it grew: read on
    else:
        state, offset = _Conv(), 0
    try:
        with _open_transcript(transcript_path) as f:
            f.seek(offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break        # being written: read it next time
                offset += len(line)
                if line.startswith(_CONV_SKIP) or _PRIVATE_NEEDLE in line \
                        or not any(n in line for n in _CONV_NEEDLES):
                    continue
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(rec, dict):
                    state.feed(rec)
    except OSError:
        return UNKNOWN
    _conv_memo[transcript_path] = (st.st_ino, offset, st.st_mtime_ns, st.st_size, state)
    return state.result()


# ---------------------------------------------------------------- bundled skills

# ---------------------------------------------------------------- disk usage

DIR_SIZE_LIMIT = 10.0   # seconds dir_size may spend on one path


def dir_size(path, limit_s=DIR_SIZE_LIMIT):
    """Bytes under path (the apparent size of every regular file), walked
    with os.scandir without following symlinks; a file gives its own size
    and a missing path 0. UNKNOWN when a directory under it cannot be read
    or the walk takes longer than limit_s seconds (a partial sum is never
    returned: it would look like a real size)."""
    deadline = time.monotonic() + limit_s
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return 0
    except OSError:
        return UNKNOWN
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size if stat.S_ISREG(st.st_mode) else 0
    total, todo = 0, [path]
    while todo:
        if time.monotonic() >= deadline:
            return UNKNOWN
        d = todo.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            todo.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except FileNotFoundError:
                        continue   # removed while walking
        except FileNotFoundError:
            continue
        except OSError:
            return UNKNOWN
    return total


def live_pids_in(in_use_dir):
    """Pids named by the files of a plugin's .in_use/ dir (Claude Code
    names each file after the pid of a process using that version) whose
    process is still alive (os.kill(pid, 0); a process of another user
    counts as alive). set() when the dir is absent; UNKNOWN when it cannot
    be read."""
    try:
        names = os.listdir(in_use_dir)
    except FileNotFoundError:
        return set()
    except OSError:
        return UNKNOWN
    live = set()
    for n in names:
        if not n.isdigit() or not 0 < int(n) < 1 << 31:
            continue
        pid = int(n)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        except OSError:
            continue
        live.add(pid)
    return live


_SAFE_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+-]*$")
_BARE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DESC_PREFIX = 48


def versions_dir():
    return os.path.join(home(), ".local", "share", "claude", "versions")


def _version_key(v):
    """(major, minor, patch) of a version string, or None."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", v) if isinstance(v, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def _installed_versions():
    """Sorted [(key, name, path)] of the Claude Code executables in
    versions_dir()."""
    d = versions_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    have = []
    for n in names:
        k = _version_key(n)
        if k is None or not _SAFE_VERSION.match(n):
            continue
        p = os.path.join(d, n)
        if os.path.isfile(p):
            have.append((k, n, p))
    have.sort()
    return have


def _nearest_installed(version):
    """(path, version) of the installed version closest to version: the
    smallest one >= it, else the largest one below it; None if none."""
    want = _version_key(version)
    if want is None:
        return None
    have = _installed_versions()
    if not have:
        return None
    above = [h for h in have if h[0] >= want]
    k, n, p = above[0] if above else have[-1]
    return p, n


def current_version():
    """The Claude Code version a new session would run: the newest version
    in ~/.local/share/claude/versions/, else the version of the resolved
    "claude" on PATH (when it lives in a versions directory); UNKNOWN."""
    have = _installed_versions()
    if have:
        return have[-1][1]
    exe, ver = claude_executable(None)
    return ver if exe else UNKNOWN


def version_older(version, than):
    """True when version is a lower x.y.z than than; False otherwise (also
    when either cannot be read)."""
    a, b = _version_key(version), _version_key(than)
    return a is not None and b is not None and a < b


def transcript_project_dir(transcript):
    """The directory a transcript belongs to: the cwd recorded in its folder's
    transcripts, else the decoded folder name; None if neither works."""
    folder = os.path.dirname(transcript)
    enc = os.path.basename(folder)
    if enc == encode_path(home()):
        return home()
    return _transcript_cwd(folder, enc) or _decode_fs(enc)


def claude_executable(version=None):
    """(path, version) of the Claude Code executable to search.

    ~/.local/share/claude/versions/<version> when that file exists; else
    the nearest installed version in that directory (the smallest one >=
    version, else the largest below it); else the resolved "claude" on PATH
    (its version is its file name when it lives in a versions directory).
    (None, UNKNOWN) if nothing is found."""
    if isinstance(version, str) and _SAFE_VERSION.match(version):
        p = os.path.join(versions_dir(), version)
        if os.path.isfile(p):
            return p, version
        near = _nearest_installed(version)
        if near:
            return near
    exe = shutil.which(claude_bin())
    if not exe:
        return None, UNKNOWN
    exe = os.path.realpath(exe)
    name = os.path.basename(exe)
    if os.path.basename(os.path.dirname(exe)) == "versions" and _SAFE_VERSION.match(name):
        return exe, name
    return exe, UNKNOWN


def _js_forms(text):
    """Byte forms a string literal may take in the bundle: raw UTF-8, JS
    \\uXXXX escapes for non-ASCII, and with ' escaped. (UTF-16LE forms are
    added by _scan: 2.1.339 and later store strings that contain a
    non-Latin-1 character that way.)"""
    esc = "".join(c if ord(c) < 128 else "\\u%04x" % ord(c) for c in text)
    return {text.encode("utf-8"), esc.encode("ascii"),
            text.replace("'", "\\'").encode("utf-8")}


def _entry_key(name, desc):
    return "%s\t%s" % (name, (desc or "").strip()[:DESC_PREFIX])


DESC_ALONE_MIN = 32   # a description prefix this long proves the skill by itself
# Bump when _scan's rules change, so results cached by an older cck are
# scanned again instead of being trusted.
BUNDLED_SCHEMA = 4


# Printable ASCII bytes, rarest first, as measured in a Claude Code 2.1.337
# executable. Used only to pick a rare anchor byte in each needle; a poor
# order makes _scan slower, never wrong.
_RARE_BYTES = (b"YQZ~+*^'%qVXW7z5>6G\\?OJ#N[F2`BR3S|&KPC<8]Ux{@_yTw:v-jg941}k0Mb"
               b"!;=D$Em,)/(hp.dc\"IflAaLiusrnoet H")
_RARE_RANK = {b: i for i, b in enumerate(_RARE_BYTES)}


def _anchor_rank(b):
    if b in _RARE_RANK:
        return _RARE_RANK[b]
    return 999 if b == 0 else len(_RARE_BYTES)   # NUL is very common


def _anchored(needles):
    """(regex, {anchor byte: [(offset, needle)]}) for a fast _scan.

    One regex alternation of the whole needles runs at about 25 MB/s (every
    byte starts a candidate). Instead each needle is anchored at its rarest
    byte (not among its last three, so the lookahead below is selective):
    the regex matches only that byte followed by the rest of some needle,
    so the engine skips ahead by its first-byte set (about 7 times faster).
    The caller checks the bytes before the anchor. A zero-width lookahead
    keeps overlapping needles from hiding each other."""
    groups = {}
    for k in needles:
        span = range(max(1, len(k) - 3))
        i = min(span, key=lambda j: (_anchor_rank(k[j]), j))
        groups.setdefault(k[i], []).append((i, k))
    alts = []
    for b in sorted(groups):
        tails = sorted({k[i + 1:] for i, k in groups[b]}, key=len, reverse=True)
        alts.append(re.escape(bytes([b])) + b"(?=" + b"|".join(re.escape(t) for t in tails) + b")")
    return re.compile(b"|".join(alts)), groups


def _scan(exe, entries):
    """{name: evidence | None} for {name: description}; see _scan_pairs."""
    got = _scan_pairs(exe, list(entries.items()))
    return {n: got[(n, d)] for n, d in entries.items()}


def _scan_pairs(exe, pairs):
    """{(name, description): evidence | None} by one regex pass over an mmap
    of exe (see _anchored for how the pass stays fast). One name may come
    with several descriptions (sessions of different versions).

    Evidence "desc": the quoted name and the description prefix both occur;
    or the bare name is written directly before the description prefix (the
    unquoted string table of 2.1.339 and later, in UTF-8 or UTF-16LE); or
    the description prefix (UTF-8, escaped or UTF-16LE) alone occurs and
    is at least DESC_ALONE_MIN characters. "name": only the quoted name,
    or a shorter description prefix alone. A bare unquoted
    name alone proves nothing (common words occur everywhere)."""
    pairs = list(dict.fromkeys(pairs))
    needles = {}   # bytes -> [(kind, (name, description))]
    long_desc = set()

    def add(needle, kind, key):
        needles.setdefault(needle, []).append((kind, key))
    for key in pairs:
        name, desc = key
        for q in ('"', "'", "`"):
            add((q + name + q).encode(), "name", key)
        d = (desc or "").strip()
        if len(d) >= 16:
            prefix = d[:DESC_PREFIX]
            if len(prefix) >= DESC_ALONE_MIN:
                long_desc.add(key)
            for form in _js_forms(prefix):
                add(form, "desc", key)
                add(name.encode() + form, "adjacent", key)
            # 2.1.339+: strings with a non-Latin-1 character (an em dash,
            # say) are stored whole as UTF-16LE.
            wide = prefix.encode("utf-16-le")
            add(wide, "desc", key)
            add(name.encode("utf-16-le") + wide, "adjacent", key)
    found = {key: set() for key in pairs}
    if not pairs:
        return {}
    pat, groups = _anchored(needles)
    with open(exe, "rb") as fh:
        if os.fstat(fh.fileno()).st_size == 0:
            return {key: None for key in pairs}
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
            # In SCAN_CHUNK pieces: one regex call holds the GIL, and a whole
            # executable takes seconds, which would freeze the TUI. Each piece
            # may read the longest needle past its end for the lookahead;
            # matches starting there belong to the next piece.
            size, longest = len(m), max(len(k) for k in needles)
            for start in range(0, size, SCAN_CHUNK):
                end = start + SCAN_CHUNK
                for mo in pat.finditer(m, start, min(end + longest, size)):
                    s = mo.start()
                    if s >= end:
                        break
                    for i, k in groups[m[s]]:
                        if s >= i and m[s - i:s - i + len(k)] == k:
                            for kind, key in needles[k]:
                                found[key].add(kind)

    def grade(key, k):
        if "adjacent" in k or {"desc", "name"} <= k or ("desc" in k and key in long_desc):
            return "desc"
        return "name" if k else None
    return {key: grade(key, k) for key, k in found.items()}


def _bundled_stamp(exe, st):
    return "v%d|%s|%d|%d" % (BUNDLED_SCHEMA, exe, st.st_size, st.st_mtime_ns)


def _bundled_cache(exe):
    """(cache path, stamp, stat, results dict) for exe; raises OSError."""
    st = os.stat(exe)
    stamp = _bundled_stamp(exe, st)
    path = os.path.join(cache_dir(), "bundled",
                        hashlib.sha1(stamp.encode()).hexdigest() + ".json")
    known = _bundled_memo.get(path)
    if known is None:
        data = read_json(path)
        ok = isinstance(data, dict) and data.get("stamp") == stamp \
            and isinstance(data.get("results"), dict)
        # Keep only well-formed entries; a damaged cache must not crash cck.
        known = _bundled_memo[path] = {
            k: v for k, v in data["results"].items()
            if isinstance(k, str) and v in ("desc", "name", None)} if ok else {}
    return path, stamp, st, known


def bundled_evidence(exe, entries):
    """For {bare name: description}, return {name: "desc" | "name" | None}.

    "desc": the description is in the executable (see _scan for the exact
    rules); "name": only the quoted name or a short description prefix
    ("probably bundled"); None: not found. Names that are not bare
    ([a-z0-9-]) are skipped. Results are cached in cache_dir()/bundled per
    BUNDLED_SCHEMA + executable path + size + mtime_ns. UNKNOWN if the
    executable cannot be read."""
    entries = {n: d for n, d in entries.items()
               if isinstance(n, str) and _BARE_NAME.match(n)}
    if not entries:
        return {}
    got = bundled_evidence_pairs(exe, entries.items())
    if not isinstance(got, dict):
        return UNKNOWN
    return {n: got.get(_entry_key(n, d)) for n, d in entries.items()}


def bundled_evidence_pairs(exe, pairs):
    """Batch form of bundled_evidence: for (bare name, description) pairs,
    where one name may come with several descriptions, return
    {_entry_key(name, description): evidence}. Every pair not yet cached is
    found in one scan of exe. UNKNOWN if the executable cannot be read."""
    pairs = [(n, d or "") for n, d in pairs
             if isinstance(n, str) and _BARE_NAME.match(n)]
    if not pairs:
        return {}
    # Serialised: a background prefetch (resolve.prefetch_bundled) and a
    # caller that needs the answer must not both scan the same executable;
    # the second one waits and then finds the results cached.
    with _bundled_lock:
        return _bundled_evidence(exe, pairs)


def _bundled_evidence(exe, pairs):
    try:
        path, stamp, st, known = _bundled_cache(exe)
    except (OSError, TypeError, ValueError):
        return UNKNOWN
    keys = {}
    for n, d in pairs:
        keys.setdefault(_entry_key(n, d), (n, d))   # same key: same needles
    missing = [nd for k, nd in keys.items() if k not in known]
    if missing:
        try:
            got = _scan_pairs(exe, missing)
        except (OSError, ValueError, re.error):
            return UNKNOWN
        for nd, ev in got.items():
            known[_entry_key(*nd)] = ev
        _write_cache(path, json.dumps({"stamp": stamp, "exe": exe, "size": st.st_size,
                                       "mtime_ns": st.st_mtime_ns, "results": known},
                                      indent=1, sort_keys=True))
    return {k: known.get(k) for k in keys}


def bundled_elsewhere(names, exe=None):
    """{name: (version, evidence)} for the bare names that the cached
    results of ANOTHER Claude Code executable (cache_dir()/bundled/*.json,
    written by bundled_evidence for every version cck has examined) found
    in that program file. Only reads the cache: no executable is scanned.
    exe: the executable already searched, skipped. A name may have been
    looked up there with another description: any hit for the name counts.
    The newest version wins; "desc" evidence before "name". {} when nothing
    is cached or readable."""
    want = {n for n in names if isinstance(n, str) and _BARE_NAME.match(n)}
    if not want:
        return {}
    folder = os.path.join(cache_dir(), "bundled")
    try:
        files = sorted(os.listdir(folder))
    except (OSError, TypeError):
        return {}
    skip = os.path.realpath(exe) if isinstance(exe, str) and exe else None
    prefix = "v%d|" % BUNDLED_SCHEMA
    best = {}
    for f in files:
        if not f.endswith(".json"):
            continue
        data = read_json(os.path.join(folder, f))
        if not isinstance(data, dict) or not isinstance(data.get("results"), dict):
            continue
        path = data.get("exe")
        stamp = data.get("stamp")
        if not isinstance(path, str) or not isinstance(stamp, str) \
                or not stamp.startswith(prefix):
            continue
        if skip is not None and os.path.realpath(path) == skip:
            continue
        ver = os.path.basename(path)
        ver = ver if _SAFE_VERSION.match(ver) else UNKNOWN
        for key, ev in data["results"].items():
            if ev not in ("desc", "name") or not isinstance(key, str):
                continue
            n = key.split("\t", 1)[0]
            if n not in want:
                continue
            rank = (ev == "desc", (_version_key(ver) or ()) if isinstance(ver, str) else ())
            if n not in best or rank > best[n][0]:
                best[n] = (rank, ver, ev)
    return {n: (v, ev) for n, (_, v, ev) in best.items()}


# ---------------------------------------------------------------- context at start

# Claude Code's own /context, run in a project directory: what a new
# session there would hold at the start, in tokens. Prints without a model
# call (cost 0, ~4 s) and saves no session, but Claude Code creates the
# empty ~/.claude/projects/<encoded dir>/memory (and that dir when new):
# context_start removes the ones it did not find before the run, and only
# when they are still empty. All hooks are off (--settings, one argv
# element, no shell): "claude -p" never asks whether to trust a folder,
# so a project's hooks would otherwise run. The totals leave out what
# hooks would add (SessionStart output). Their output is never read.
CONTEXT_NO_HOOKS = '{"disableAllHooks": true}'
CONTEXT_START_ARGS = ["-p", "--no-session-persistence", "--output-format", "stream-json",
                      "--verbose", "--settings", CONTEXT_NO_HOOKS, "/context"]
CONTEXT_TIMEOUT = 60.0
CONTEXT_CACHE_VERSION = 2   # 2: measured with hooks off
# Project settings: what a folder brings that Claude Code would ask to
# trust (MCP servers to start, settings that run commands); .mcp.json
# counts in the folders above too (context_trust).
CONTEXT_PROJECT_FILES = (".mcp.json", os.path.join(".claude", "settings.json"),
                         os.path.join(".claude", "settings.local.json"))
_context_memo = {}      # (home, bin, dir, fingerprint) -> parsed /context
_context_locks = {}     # dir -> Lock: one /context run per directory at a time
_context_locks_lock = threading.Lock()

_TOKEN_RE = re.compile(r"^(?:~\s*|<\s*)?(\d+(?:\.\d+)?)\s*([kKmM]?)$")
_SOURCE_WORD = {"usersettings": "user", "user": "user", "projectsettings": "project",
                "project": "project", "localsettings": "local", "local": "local",
                "plugin": "plugin", "syncedskills": "synced", "claude.ai sync": "synced",
                "built-in": "built-in", "builtin": "built-in", "bundled": "built-in",
                "policysettings": "policy", "managed": "policy"}


def _context_tokens(text):
    """'151' -> 151, '1.4k' -> 1400, '~120' -> 120, '< 20' -> 20 (an upper
    bound), '1.2M'; UNKNOWN for anything else."""
    m = _TOKEN_RE.match(text.strip()) if isinstance(text, str) else None
    if not m:
        return UNKNOWN
    return int(round(float(m.group(1)) * {"": 1, "k": 1000, "m": 1000000}[
        m.group(2).lower()]))


def _category_kind(name):
    if name.endswith("(deferred)"):
        return "deferred"
    return {"Free space": "free", "Autocompact buffer": "buffer"}.get(name, "used")


def _source_word(text):
    """A /context source as one word: user, project, local, plugin, synced,
    built-in, policy (or the text itself, lower case)."""
    t = text.strip().lower() if isinstance(text, str) else ""
    if t.startswith("plugin"):
        return "plugin"
    return _SOURCE_WORD.get(t, t or UNKNOWN.json)


def _ctx_count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else UNKNOWN


def _md_tables(text):
    """{section title: [row dicts keyed by lower-case header]} of the
    markdown tables in text (the title is the heading above the table)."""
    tables, title, cur = {}, None, None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            title, cur = s.lstrip("#").strip(), None
            continue
        if not (s.startswith("|") and s.endswith("|") and len(s) > 1):
            cur = None
            continue
        cells = [c.strip() for c in s[1:-1].split("|")]
        if cur is None:
            cur = {"head": [c.lower() for c in cells], "rows": []}
            tables.setdefault(title, cur)
            continue
        if all(re.match(r"^:?-+:?$", c) for c in cells):
            continue
        if len(cells) == len(cur["head"]):
            cur["rows"].append(dict(zip(cur["head"], cells)))
    return {t: v["rows"] for t, v in tables.items()}


def parse_context_markdown(text):
    """The markdown /context prints (claude -p "/context") as a dict (see
    parse_context_output), or UNKNOWN. Its numbers are rounded ("18.8k",
    "~120", "< 20"), so "exact" is False."""
    if not isinstance(text, str):
        return UNKNOWN
    m = re.search(r"\*\*Tokens:\*\*\s*([^/\n]+?)\s*/\s*([^\s(]+)", text)
    if not m:
        return UNKNOWN
    total, mx = _context_tokens(m.group(1)), _context_tokens(m.group(2))
    model = re.search(r"\*\*Model:\*\*\s*(\S+)", text)
    tables = _md_tables(text)
    rows = tables.get("Estimated usage by category") or []
    if total is UNKNOWN or mx is UNKNOWN or not rows:
        return UNKNOWN
    cats = []
    for r in rows:
        name, tok = r.get("category"), _context_tokens(r.get("tokens"))
        if not name or tok is UNKNOWN:
            return UNKNOWN
        cats.append({"name": name, "tokens": tok, "kind": _category_kind(name)})
    data = {"exact": False, "model": model.group(1) if model else None, "total": total,
            "max": mx, "categories": cats, "tools": [], "agents": [], "skills": [],
            "memory_files": [], "servers": None, "skipped": 0}
    for r in tables.get("MCP Tools", []):
        tok = _context_tokens(r.get("tokens"))
        if not r.get("tool") or not r.get("server") or tok is UNKNOWN:
            data["skipped"] += 1
            continue
        data["tools"].append({"name": r["tool"], "server": r["server"], "tokens": tok})
    for r in tables.get("Custom Agents", []):
        tok = _context_tokens(r.get("tokens"))
        if not r.get("agent type") or tok is UNKNOWN:
            data["skipped"] += 1
            continue
        data["agents"].append({"name": r["agent type"], "source": _source_word(
            r.get("source")), "tokens": tok})
    for r in tables.get("Skills", []):
        tok = _context_tokens(r.get("tokens"))
        if not r.get("skill") or tok is UNKNOWN:
            data["skipped"] += 1
            continue
        src = r.get("source") or ""
        pm = re.match(r"^Plugin \((.+)\)$", src.strip())
        data["skills"].append({"name": r["skill"], "source": _source_word(src),
                               "plugin": pm.group(1) if pm else None, "tokens": tok})
    for title, trows in tables.items():
        if title and "memory" in title.lower():
            for r in trows:
                tok = _context_tokens(r.get("tokens"))
                first = next(iter(r.values()), "")
                if first and tok is not UNKNOWN:
                    data["memory_files"].append({"name": first, "tokens": tok})
    return data


def _from_usage(u):
    """The context_usage object of the stream-json output (exact numbers)."""
    total, mx = _ctx_count(u.get("total_tokens")), _ctx_count(u.get("raw_max_tokens"))
    cats = u.get("categories")
    if total is UNKNOWN or mx is UNKNOWN or not isinstance(cats, list) or not cats:
        return UNKNOWN
    data = {"exact": True, "model": u.get("model") if isinstance(u.get("model"), str)
            else None, "total": total, "max": mx, "categories": [], "tools": [],
            "agents": [], "skills": [], "memory_files": [], "servers": None, "skipped": 0}
    for c in cats:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) \
                or _ctx_count(c.get("tokens")) is UNKNOWN:
            return UNKNOWN
        kind = c.get("kind") if c.get("kind") in ("used", "deferred", "free", "buffer") \
            else _category_kind(c["name"])
        data["categories"].append({"name": c["name"], "tokens": c["tokens"], "kind": kind})

    def items(key):
        v = u.get(key)
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    for t in items("mcp_tools"):
        if isinstance(t.get("name"), str) and isinstance(t.get("server_name"), str) \
                and _ctx_count(t.get("tokens")) is not UNKNOWN:
            data["tools"].append({"name": t["name"], "server": t["server_name"],
                                  "tokens": t["tokens"]})
        else:
            data["skipped"] += 1
    for a in items("agents"):
        if isinstance(a.get("agent_type"), str) and _ctx_count(a.get("tokens")) is not UNKNOWN:
            data["agents"].append({"name": a["agent_type"], "source": _source_word(
                a.get("source")), "tokens": a["tokens"]})
        else:
            data["skipped"] += 1
    for s in items("skills"):
        if isinstance(s.get("name"), str) and _ctx_count(s.get("tokens")) is not UNKNOWN:
            plugin = s.get("plugin_name")
            data["skills"].append({"name": s["name"], "source": _source_word(s.get("source")),
                                   "plugin": plugin if isinstance(plugin, str) else None,
                                   "tokens": s["tokens"]})
        else:
            data["skipped"] += 1
    for m in items("memory_files"):
        name = m.get("path") if isinstance(m.get("path"), str) else m.get("name")
        if isinstance(name, str) and _ctx_count(m.get("tokens")) is not UNKNOWN:
            data["memory_files"].append(dict({"name": name, "tokens": m["tokens"]}, **(
                {"type": m["type"]} if isinstance(m.get("type"), str) else {})))
    return data


def parse_context_output(text):
    """Parse what "claude -p ... /context" printed: stream-json lines (the
    context_usage object of the assistant record, exact; else the markdown
    of the result record) or plain markdown. UNKNOWN when nothing usable.

    Returns {"exact", "model", "total", "max", "categories": [{"name",
    "tokens", "kind": used|deferred|free|buffer}], "tools": [{"name",
    "server", "tokens"}], "agents": [{"name", "source", "tokens"}],
    "skills": [{"name", "source", "plugin", "tokens"}], "memory_files":
    [{"name", "tokens"}], "servers": [{"name", "status"}] (the init
    record's MCP servers) | None, "skipped": rows that could not be read}.
    Hook records are skipped: their output is never read."""
    if not isinstance(text, str) or not text.strip():
        return UNKNOWN
    servers = usage = result = None
    records = 0
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(rec, dict):
            continue
        records += 1
        kind = rec.get("type")
        if kind == "system" and rec.get("subtype") == "init" \
                and isinstance(rec.get("mcp_servers"), list):
            servers = [{"name": s["name"], "status": s.get("status")
                        if isinstance(s.get("status"), str) else UNKNOWN.json}
                       for s in rec["mcp_servers"]
                       if isinstance(s, dict) and isinstance(s.get("name"), str)]
        elif kind == "assistant" and isinstance(rec.get("context_usage"), dict):
            usage = rec["context_usage"]
        elif kind == "result" and isinstance(rec.get("result"), str):
            result = rec["result"]
    if usage is not None:
        data = _from_usage(usage)
    elif records:
        data = parse_context_markdown(result)
    else:
        data = parse_context_markdown(text)
    if data is not UNKNOWN and servers is not None:
        data["servers"] = servers
    return data


def _file_digest(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read(MAX_FILE_BYTES)).hexdigest()
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"


def _stat_stamp(path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"
    return [st.st_size, st.st_mtime_ns]


_CLAUDE_JSON_PROJECT_KEYS = ("mcpServers", "enabledMcpjsonServers", "disabledMcpjsonServers",
                             "disabledMcpServers", "enableAllProjectMcpServers")


def context_fingerprint(dir):
    """What /context in dir depends on, hashed: the three settings files,
    .mcp.json, the MCP parts of ~/.claude.json (not the rest, which Claude
    Code rewrites all the time), installed_plugins.json, the skill, agent
    and command dirs, the CLAUDE.md files and the claude binary. A change
    to a skill file inside a dir, or to a claude.ai connector, is not seen:
    r runs /context again."""
    h = hashlib.sha256()

    def add(label, value):
        h.update(json.dumps([label, value], sort_keys=True, default=str).encode("utf-8"))
    c = claude_dir()
    for p in (os.path.join(c, "settings.json"), os.path.join(dir, ".claude", "settings.json"),
              os.path.join(dir, ".claude", "settings.local.json"),
              os.path.join(dir, ".mcp.json"),
              os.path.join(c, "plugins", "installed_plugins.json")):
        add(p, _file_digest(p))
    cj = _read_json_memo(claude_json_path())
    if isinstance(cj, dict):
        projects = cj.get("projects") if isinstance(cj.get("projects"), dict) else {}
        proj = [projects.get(k) for k in dict.fromkeys((dir, os.path.realpath(dir)))]
        add("claude.json", {"mcpServers": cj.get("mcpServers"), "projects": [
            {k: p.get(k) for k in _CLAUDE_JSON_PROJECT_KEYS} if isinstance(p, dict) else None
            for p in proj]})
    else:
        add("claude.json", str(cj))
    for p in (os.path.join(c, "skills"), os.path.join(c, "agents"), os.path.join(c, "commands"),
              os.path.join(c, "plugins", "synced"), os.path.join(dir, ".claude", "skills"),
              os.path.join(dir, ".claude", "agents"), os.path.join(dir, ".claude", "commands"),
              os.path.join(c, "CLAUDE.md"), os.path.join(dir, "CLAUDE.md"),
              os.path.join(dir, ".claude", "CLAUDE.md"), os.path.join(dir, "CLAUDE.local.md")):
        add(p, _stat_stamp(p))
    add("bin", [claude_bin(), _bin_stamp()])
    return h.hexdigest()


def _folder_chain(dir):
    """dir and every folder above it, as given and after realpath (each
    once, nearest first)."""
    out = []
    for p in (os.path.abspath(dir), os.path.realpath(dir)):
        while True:
            if p not in out:
                out.append(p)
            up = os.path.dirname(p)
            if up == p:
                break
            p = up
    return out


def context_trust(dir):
    """May cck run /context in dir on its own? "claude -p" skips the trust
    prompt, so only when dir or a folder above it was trusted in Claude Code
    (hasTrustDialogAccepted true in ~/.claude.json projects), or when no
    project settings could start anything (trust is looked up along the
    real path only, as Claude Code does): no .mcp.json in dir or in a
    folder above it (Claude Code reads those too: measured 2026-12-09), and
    no .claude/settings.json or .claude/settings.local.json in dir itself
    (Claude Code reads these only from the folder it starts in; the
    user's own ~/.claude/settings.json is not project settings).

    {"trusted_by": folder | None, "settings": [paths found], "auto": bool}."""
    chain = _folder_chain(dir)
    cj = _read_json_memo(claude_json_path())
    projects = cj.get("projects") if isinstance(cj, dict) else None
    projects = projects if isinstance(projects, dict) else {}
    # Trust counts only along the real path: Claude Code works in the real
    # folder of a symlink and asks again there even when a folder above the
    # link was trusted (measured 2026-12-09 on 2.1.340 in a temp HOME).
    trusted_by = next((p for p in _folder_chain(os.path.realpath(dir))
                       if isinstance(projects.get(p), dict)
                       and projects[p].get("hasTrustDialogAccepted") is True), None)
    seen = {os.path.realpath(os.path.join(claude_dir(), "settings.json"))}
    settings = []
    here = {os.path.abspath(dir), os.path.realpath(dir)}
    for p in chain:
        for name in CONTEXT_PROJECT_FILES if p in here else (".mcp.json",):
            f = os.path.join(p, name)
            if os.path.lexists(f) and os.path.realpath(f) not in seen:
                seen.add(os.path.realpath(f))
                settings.append(f)
    return {"trusted_by": trusted_by, "settings": settings,
            "auto": trusted_by is not None or not settings}


def _context_cache_file(dir):
    return os.path.join(cache_dir(), "context",
                        hashlib.sha256(dir.encode("utf-8", "replace")).hexdigest()[:32]
                        + ".json")


def _context_lock(dir):
    with _context_locks_lock:
        return _context_locks.setdefault(dir, threading.Lock())


def _context_dirs(dir):
    """{path: existed before} for the transcript dir of dir (as given and
    as its realpath) and its memory/ dir."""
    out = {}
    for p in dict.fromkeys((dir, os.path.realpath(dir))):
        pdir = os.path.join(claude_dir(), "projects", encode_path(p))
        for q in (os.path.join(pdir, "memory"), pdir):
            out[q] = os.path.lexists(q)
    return out


def _context_cleanup(before):
    """Remove the dirs of before that did not exist before the run, memory/
    first, and only when empty (os.rmdir). A symlink is never removed, and
    neither is anything behind one: a memory/ whose project dir is a
    symlink stays."""
    for p in sorted(before, key=len, reverse=True):
        parent = os.path.dirname(p)
        if before[p] or os.path.islink(p) or not os.path.isdir(p) \
                or (parent in before and os.path.islink(parent)):
            continue
        try:
            os.rmdir(p)
        except OSError:
            pass   # not empty: a session started there meanwhile


# /context runs not yet cleaned up: id -> _context_dirs() before the run.
# finish_context() cleans them up when the UI quits without waiting for the
# loading threads (whose finally would do it).
_context_pending = {}
_context_pending_lock = threading.Lock()
CONTEXT_STOP_WAIT = 3.0   # finish_context: how long claude may take to exit


def _run_context(dir, args=None):
    """Run /context (CONTEXT_START_ARGS, or args: another allowed /context
    form) in dir, clean up the dirs it made; parsed output or UNKNOWN."""
    before = _context_dirs(dir)
    token = object()
    with _context_pending_lock:
        _context_pending[token] = before
    try:
        out = _run_claude(CONTEXT_START_ARGS if args is None else args, cwd=dir,
                          timeout=CONTEXT_TIMEOUT)[0]
    except ValueError:
        out = UNKNOWN
    finally:
        _context_cleanup(before)
        with _context_pending_lock:
            _context_pending.pop(token, None)
    return UNKNOWN if out is UNKNOWN else parse_context_output(out)


def finish_context(wait=None):
    """Clean up after /context runs still in progress (call after
    stop_running, before exiting without joining the loading threads):
    wait up to CONTEXT_STOP_WAIT seconds for the claude processes to exit,
    then remove the dirs they made, as _run_context would have. Does
    nothing (and does not wait) when no /context run is in progress."""
    with _context_pending_lock:
        pending = list(_context_pending.values())
    if not pending:
        return
    end = time.time() + (CONTEXT_STOP_WAIT if wait is None else wait)
    while time.time() < end:
        with _running_lock:
            procs = list(_running)
        if all(proc.poll() is not None for proc in procs):
            break
        time.sleep(0.05)
    for before in pending:
        _context_cleanup(before)


def context_start(dir, refresh=False, allow_untrusted=False):
    """Claude Code's /context for a new session in dir, parsed (see
    parse_context_output) plus "measured_at" (ISO time of the run) and
    "cached" (True when read from ~/.cache/cck/context). Runs claude only
    when the cache has no entry for this context_fingerprint, or with
    refresh (the TUI's r), and only when context_trust(dir) allows it or
    with allow_untrusted (the TUI's m after a warning, cck context-start
    --allow-untrusted); otherwise the cached result, refresh or not, else
    NOT_TRUSTED. UNKNOWN when dir is not a directory or the run fails,
    times out (CONTEXT_TIMEOUT) or prints nothing usable; that is never
    cached."""
    if not isinstance(dir, str) or not os.path.isdir(dir):
        return UNKNOWN
    with _context_lock(dir):
        may_run = allow_untrusted or context_trust(dir)["auto"]
        fp = context_fingerprint(dir)
        key = (home(), claude_bin(), dir, fp)
        path = _context_cache_file(dir)
        if not refresh or not may_run:
            if key in _context_memo:
                return _context_memo[key]
            cached = read_json(path)
            if isinstance(cached, dict) and cached.get("version") == CONTEXT_CACHE_VERSION \
                    and cached.get("dir") == dir and cached.get("fingerprint") == fp \
                    and isinstance(cached.get("data"), dict):
                data = dict(cached["data"], cached=True)
                _context_memo[key] = data
                return data
        if not may_run:
            return NOT_TRUSTED
        gen = _list_gen
        data = _run_context(dir)
        if data is UNKNOWN:
            return UNKNOWN
        data["measured_at"] = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        data["cached"] = False
        if gen == _list_gen:
            _context_memo[key] = data
            _write_cache(path, json.dumps({"version": CONTEXT_CACHE_VERSION, "dir": dir,
                                           "fingerprint": fp, "data": data}, indent=1))
        return data
