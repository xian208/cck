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
    LAYER_USER, LAYER_USER_COMMANDS, NA, SYNCED_SCOPE,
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
               for s, a in zip(shape, args)):
            return True
    return False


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


_details_memo = {}     # (home, bin, name, version) -> PluginDetails | UNKNOWN
_details_spent = {}    # (home, bin) -> seconds spent on failed details calls
_details_inflight = {}  # (details memo key, gen) -> Event set when the call in progress ends
_list_failed = set()   # (home, bin) or (home, bin, cwd) whose "plugin list" failed
_list_memo = {}        # (home, bin, cwd) -> parsed "plugin list" JSON
_list_lock = threading.Lock()      # one "plugin list" call at a time
_list_gen = 0          # bumped by reset_memo()
_details_lock = threading.Lock()
_listing_memo = {}     # (path, size, mtime_ns) -> (names | UNKNOWN, descriptions)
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
    _bundled_memo.clear()
    _json_memo.clear()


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
                             last_used_ms=_int_or_unknown(v.get("lastUsedAt")))
                    if isinstance(v, dict) else Usage()
                    for k, v in raw.items()}
    return out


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


def _transcript_cwd(transcript_dir, encoded):
    """The cwd recorded in a transcript of transcript_dir whose
    encode_path() is encoded and which exists, or None. Reads at most
    CWD_SCAN_BYTES of each of the newest three transcripts."""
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
                if encode_path(cwd) == encoded and os.path.isdir(cwd):
                    return cwd
                break   # this transcript's cwd does not fit: try the next one
    return None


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


def _open_transcript(path):
    """Binary file object for a regular transcript file (no size cap).

    Opened non-blocking like _open_regular, so a FIFO does not hang; a
    FIFO, device (a symlink to /dev/zero) or directory raises OSError."""
    return _open_checked(path, "rb")


def _attachments(path, kind, with_record=False):
    """Yield attachment dicts of the given type (or (record, attachment)
    pairs with with_record), streaming the file.

    Lines are substring-filtered as bytes before json.loads. Raises OSError.
    """
    needle = ('"%s"' % kind).encode()
    with _open_transcript(path) as f:
        for line in f:
            if needle not in line:
                continue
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
    if b'"version"' not in line:
        return None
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


# ---------------------------------------------------------------- bundled skills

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
