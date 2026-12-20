"""Raw collectors for cck: read Claude Code's files and run claude.

Read-only except cache_dir(); every failure becomes UNKNOWN, not an exception.
"""

import datetime
import glob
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
    ALLOWED_CLAUDE_COMMANDS,
    BUILTIN_SUFFIX,
    LAYER_ACCOUNT,
    LAYER_LOCAL,
    LAYER_PROJECT,
    LAYER_PROJECT_COMMANDS,
    LAYER_PROJECT_SKILLS,
    LAYER_SKILLS,
    LAYER_USER,
    LAYER_USER_COMMANDS,
    NA,
    NOT_TRUSTED,
    SYNCED_SCOPE,
    SYNCED_SKILL_PREFIX,
    UNKNOWN,
    MarketplaceInfo,
    McpStatus,
    Plugin,
    PluginDetails,
    Project,
    SettingsLayer,
    Skill,
    Usage,
)

DEFAULT_TIMEOUT = 20.0   # seconds; tests may lower it
DETAILS_TIMEOUT = 10.0   # per "plugin details" call
DETAILS_BUDGET = 30.0    # total seconds spent on failed details calls per run
DETAILS_WORKERS = 8      # concurrent "plugin details" calls
SCAN_CHUNK = 1 << 20     # bytes of an executable searched per regex call
MAX_FILE_BYTES = 64 * 1024 * 1024   # larger config/text files are not read
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:+-]*$")
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}$")
_ISO = "%Y-%m-%dT%H:%M:%SZ"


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


def tilde(path, home_dir=None):
    """path with the home folder (default home()) spelled "~"."""
    if not isinstance(path, str):
        return str(path)
    h = (home() if home_dir is None else home_dir).rstrip("/")
    if h and (path == h or path.startswith(h + "/")):
        return "~" + path[len(h):]
    return path


def _dir_cache(sub, dir):
    """cache_dir()/<sub>/<hash of dir>.json: one cache file per folder."""
    return os.path.join(cache_dir(), sub, hashlib.sha256(
        dir.encode("utf-8", "replace")).hexdigest()[:32] + ".json")


def _same_path(a, b):
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except (OSError, ValueError):
        return os.path.normpath(a) == os.path.normpath(b)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _int(v, other=None):
    return v if _is_int(v) else other


def _str_or_none(v):
    return v if isinstance(v, str) else None


# ---------------------------------------------------------------- files

def _open_checked(path, mode, max_bytes=None, exc=OSError, **kw):
    """Open path if it is a regular file of at most max_bytes, else raise exc (a FIFO cannot hang)."""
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


def _open_transcript(path):
    return _open_checked(path, "rb")


def _read(path, errors="strict"):
    """Text of a regular file: None if missing, UNKNOWN if unreadable or too big."""
    try:
        with _open_checked(path, "r", MAX_FILE_BYTES, ValueError, encoding="utf-8",
                           errors=errors) as f:
            text = f.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return UNKNOWN
    return UNKNOWN if len(text) > MAX_FILE_BYTES else text   # grew after fstat


def _parse_json(text):
    if not isinstance(text, str):
        return text
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return UNKNOWN


def read_json(path):
    return _parse_json(_read(path))


def _read_text(path):
    text = _read(path, "replace")
    return text if isinstance(text, str) else None


def _loads(line):
    """A JSON line as a dict, else None."""
    try:
        rec = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return rec if isinstance(rec, dict) else None


def _stat_key(path):
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return (path, st.st_size, st.st_mtime_ns)


_AS_FAIL = object()


def _memo_by_stat(tag, path, fn, fail, missing=_AS_FAIL):
    """fn(path), memoized per (tag, path) while its size and mtime_ns stay the same;
    fail when it cannot be read (fn raises OSError), missing (default fail) when absent."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return fail if missing is _AS_FAIL else missing
    except (OSError, TypeError, ValueError):
        return fail
    stamp = (st.st_size, st.st_mtime_ns)
    hit = _stat_memo.get((tag, path))
    if hit is not None and hit[0] == stamp:
        return hit[1]
    try:
        value = fn(path)
    except OSError:
        return fail
    _stat_memo[(tag, path)] = (stamp, value)
    return value


def _read_json_memo(path):
    """read_json, memoized by stat for large index files (None when missing)."""
    return _memo_by_stat("json", path, read_json, UNKNOWN, None)


MODEL_TAIL = 1 << 20   # bytes at the end of a transcript searched for its model


def _last_model(path):
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - MODEL_TAIL))
        lines = f.read().decode("utf-8", "replace").splitlines()
    for line in reversed(lines):
        if '"assistant"' not in line or '"model"' not in line:
            continue
        rec = _loads(line)
        msg = rec.get("message") if isinstance(rec, dict) else None
        m = msg.get("model") if isinstance(msg, dict) and rec.get("type") == "assistant" \
            and rec.get("isSidechain") is not True else None
        if isinstance(m, str) and not m.startswith("<"):   # "<synthetic>": no API call
            m = m.split("[", 1)[0]
            return m if model_ok(m) else None
    return None


def session_model(transcript_path):
    """The model of a session's last reply (a "[1m]" suffix dropped), or None."""
    return _memo_by_stat("model", transcript_path, _last_model, None)


def _ls(d, missing=(), error=None, gone=(FileNotFoundError, NotADirectoryError)):
    """Sorted names in d; missing if d does not exist, error (default missing) if unreadable."""
    try:
        return sorted(os.listdir(d))
    except gone:
        return missing
    except OSError:
        return missing if error is None else error


def parse_frontmatter(text):
    """Top-level "key: value" pairs of a leading '---' block (block scalars joined)."""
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
        elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            out[key] = value[1:-1]
        else:
            out[key] = value
    if block is not None:
        out[key] = " ".join(block)
    return out


def _dict_or_unknown(data, key):
    if data is None:
        return {}
    value = data.get(key, {}) if isinstance(data, dict) else None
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


def git_root(dir):
    """The main working tree of the git repository dir is in (a linked worktree's
    main checkout), or None outside a repository. Read from .git only."""
    p = os.path.realpath(os.path.abspath(dir))
    while True:
        g = os.path.join(p, ".git")
        if os.path.isdir(g):
            return p
        if os.path.isfile(g):
            try:
                with open(g, encoding="utf-8", errors="replace") as f:
                    line = f.readline().strip()
                gd = os.path.join(p, line[len("gitdir:"):].strip()) \
                    if line.startswith("gitdir:") else None
                with open(os.path.join(gd, "commondir"), encoding="utf-8",
                          errors="replace") as f:
                    common = os.path.realpath(os.path.join(gd, f.readline().strip()))
            except (OSError, TypeError):
                return p   # a submodule (no commondir) or unreadable: its own root
            return os.path.dirname(common) if os.path.basename(common) == ".git" else p
        up = os.path.dirname(p)
        if up == p:
            return None
        p = up


def project_key(dir):
    """dir's key in ~/.claude.json projects: the main working tree of its git
    repository, else its real path, as Claude Code keys it (2.1.339: no entry is
    made for a worktree or a subfolder; the repository's is used)."""
    return git_root(dir) or os.path.realpath(os.path.abspath(dir))


def root_local_settings(dir):
    """The repository's .claude/settings.local.json that Claude Code also reads
    in dir (a subfolder or worktree of it), or None (measured 2.1.339)."""
    root = git_root(dir)
    if root is None or root == os.path.realpath(os.path.abspath(dir)):
        return None
    return os.path.join(root, ".claude", "settings.local.json")


def _merge_root(layer, path):
    """layer (dir's local settings) with path's on top: Claude Code reads both,
    and the repository's wins key by key (measured 2.1.339)."""
    top = _layer(LAYER_LOCAL, path)
    if not top.exists:
        return layer
    layer.root_path = layer.path = path   # its file wins, and cck writes there
    layer.exists = True
    if top.data is UNKNOWN or layer.data is UNKNOWN:
        layer.data = layer.enabled_plugins = layer.skill_overrides = UNKNOWN
        return layer
    for key, attr in (("enabledPlugins", "enabled_plugins"), ("skillOverrides",
                                                                "skill_overrides")):
        a, b = getattr(layer, attr), getattr(top, attr)
        setattr(layer, attr, UNKNOWN if UNKNOWN in (a, b) else dict(a, **b))
    layer.data = dict(layer.data or {}, **(top.data or {}))
    return layer


def read_settings_layers(dir):
    user = os.path.join(claude_dir(), "settings.json")
    project = os.path.join(dir, ".claude", "settings.json")
    local = _layer(LAYER_LOCAL, os.path.join(dir, ".claude", "settings.local.json"))
    root = root_local_settings(dir)
    return {
        LAYER_USER: _layer(LAYER_USER, user),
        LAYER_PROJECT: _layer(LAYER_PROJECT, project, _same_path(project, user)),
        LAYER_LOCAL: _merge_root(local, root) if root else local,
    }


def _cj_project(cj, dir):
    """~/.claude.json projects entry of dir (see project_key), or None."""
    projs = cj.get("projects") if isinstance(cj, dict) else None
    return projs.get(project_key(dir)) if isinstance(projs, dict) else None


# ---------------------------------------------------------------- claude CLI

def _allowed(args):
    args = tuple(args)
    return any(len(shape) == len(args) and all(
        s == a or (s == "<name>" and isinstance(a, str) and _NAME_RE.match(a))
        or (s == "<bridge-file>" and is_bridge_file(a))
        or (s == "<model>" and model_ok(a)) for s, a in zip(shape, args))
        for shape in ALLOWED_CLAUDE_COMMANDS)


def model_ok(model):
    """Is model a model id cck passes to claude --model (letters, digits, . _ : / @ -)?"""
    return isinstance(model, str) and bool(_MODEL_ID_RE.match(model))


def bridge_dir():
    """Where remote-control keeps each spawned session's files (read only)."""
    return os.path.join(claude_dir(), "bridge-spawn")


def is_bridge_file(path):
    """Is path a normalized absolute path below bridge_dir()? Only those go to claude."""
    if not isinstance(path, str) or "\x00" in path or not path.startswith("/"):
        return False
    base = bridge_dir() + os.sep
    return os.path.normpath(path) == path and path.startswith(base) and len(path) > len(base)


# The changes cck makes (each after a confirmation in the TUI), through claude itself.
TOGGLE_SCOPES = ("user", "project", "local")
TOGGLE_TIMEOUT = 60
PURGE_TIMEOUT = 120


def _popen(args, cwd):
    # Own session (process group): a kill reaches anything claude started.
    return subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, errors="replace",
                            start_new_session=True)


def _run_change(args, cwd, timeout, what):
    """(ok, message) of a changing claude command; not in _running, so a reload never stops it."""
    try:
        proc = _popen(args, cwd)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return False, "could not run claude: %s" % e
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        return False, "claude %s timed out after %ds" % (what, timeout)
    except BaseException:
        _term_groups([proc])
        raise
    return proc.returncode == 0, _toggle_message(out, err, proc.returncode)


def plugin_id_ok(plugin_id):
    """Does set_plugin_enabled accept plugin_id (a name claude takes as one argument)?"""
    return isinstance(plugin_id, str) and bool(_NAME_RE.match(plugin_id))


def set_plugin_enabled(plugin_id, on, scope, cwd):
    """Run "claude plugin enable|disable <id> --scope <scope> --json" in cwd: (ok, message)."""
    verb = "enable" if on else "disable"
    if scope not in TOGGLE_SCOPES or not plugin_id_ok(plugin_id):
        raise ValueError("bad plugin toggle: %r %r" % (plugin_id, scope))
    return _run_change([claude_bin(), "plugin", verb, plugin_id, "--scope", scope, "--json"],
                       cwd, TOGGLE_TIMEOUT, "plugin " + verb)


UPDATE_TIMEOUT = 180   # each of the two commands; both may download


def update_plugin(plugin_id, marketplace, scope=None, cwd=None):
    """Write exception 8: refresh marketplace's catalog, then "claude plugin update
    <id> --json" (--scope when given; in cwd for a project or local install):
    (ok, message)."""
    if not plugin_id_ok(plugin_id) or not plugin_id_ok(marketplace) \
            or scope not in (None,) + TOGGLE_SCOPES:
        raise ValueError("bad plugin update: %r %r %r" % (plugin_id, marketplace, scope))
    where = cwd if scope in ("project", "local") and cwd else home()
    ok, msg = _run_change([claude_bin(), "plugin", "marketplace", "update", marketplace],
                          home(), UPDATE_TIMEOUT, "plugin marketplace update")
    if not ok:
        return False, "its marketplace %s could not be refreshed: %s" % (marketplace, msg)
    args = [claude_bin(), "plugin", "update", plugin_id, "--json"]
    if scope:
        args += ["--scope", scope]
    return _run_change(args, where, UPDATE_TIMEOUT, "plugin update")


def purge_project(path):
    """Run "claude purge <path> --yes" (absolute paths only): (ok, message)."""
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        raise ValueError("bad purge path: %r" % (path,))
    return _run_change([claude_bin(), "purge", path, "--yes"], home(), PURGE_TIMEOUT, "purge")


def _toggle_message(out, err, code):
    """The message of claude's --json result line, else its text output."""
    for line in reversed((out or "").splitlines()):
        data = _parse_json(line)
        if data is UNKNOWN:
            continue
        for key in ("message", "error", "result"):
            if isinstance(data, dict) and isinstance(data.get(key), str) and data[key].strip():
                return data[key].strip()
        break
    text = (err or "").strip() or (out or "").strip()
    if not text:
        return "ok" if code == 0 else "exit code %d" % code
    return " ".join(text.splitlines()[-3:])


def run_claude(args, cwd=None, timeout=None):
    """stdout of an allow-listed claude command, or UNKNOWN on any failure."""
    return _run_claude(args, cwd, timeout)[0]


# Why _run_claude failed: RUN_GLOBAL does not depend on the directory (a
# timeout, a claude that cannot run); RUN_LOCAL may (nonzero exit, bad cwd).
RUN_GLOBAL, RUN_LOCAL = "global", "local"

# claude processes still running -> the _list_gen they started under, so a
# quit or a reload can stop them (nobody waits for the loading threads).
_running = {}
_running_lock = threading.Lock()
_stopping = False   # set by stop_running: start no more claude commands
# pids of the claude commands cck started -> None while running, else when
# they ended. A /context run writes its own sessions/<pid>.json, so "claude
# agents" lists it as a busy session; ended ones are kept OWN_PID_KEEP
# seconds, as an agents list read while one ran may arrive later.
OWN_PID_KEEP = 60.0
_own_pids = {}


def own_pids(now=None):
    """pids of claude commands cck started, running or ended within OWN_PID_KEEP seconds."""
    now = time.monotonic() if now is None else now
    with _running_lock:
        for pid, end in list(_own_pids.items()):
            if end is not None and now - end > OWN_PID_KEEP:
                del _own_pids[pid]
        return set(_own_pids)


def stop_running():
    """SIGTERM every claude command still running or started later."""
    global _stopping
    with _running_lock:
        _stopping = True
        procs = list(_running)
    _term_groups(procs)


def _term_groups(procs):
    for proc in procs:
        if proc.returncode is None:   # not yet reaped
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
        proc = _popen([exe] + args, cwd)
    except OSError as e:
        # A failed chdir names the cwd; a failed exec names the executable.
        local = cwd is not None and getattr(e, "filename", None) == cwd
        return UNKNOWN, RUN_LOCAL if local else RUN_GLOBAL
    except (ValueError, subprocess.SubprocessError):
        return UNKNOWN, RUN_GLOBAL
    with _running_lock:
        _running[proc] = gen
        _own_pids[proc.pid] = None
        if _stopping or gen != _list_gen:   # stopped or reloaded while it started
            _term_groups([proc])
    try:
        out, _ = proc.communicate(timeout=DEFAULT_TIMEOUT if timeout is None else timeout)
    except (OSError, ValueError, subprocess.SubprocessError):
        _kill_group(proc)
        return UNKNOWN, RUN_GLOBAL
    except BaseException:
        # KeyboardInterrupt: the finally drops proc from _running, out of stop_running's reach.
        _term_groups([proc])
        raise
    finally:
        with _running_lock:
            _running.pop(proc, None)
            _own_pids[proc.pid] = time.monotonic()
    return (out, None) if proc.returncode == 0 else (UNKNOWN, RUN_LOCAL)


def _kill_group(proc):
    """SIGKILL proc's process group, then reap it."""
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


def plugin_list(cwd=None):
    """Parsed "claude plugin list --json" in cwd, or UNKNOWN; run once per cwd per run.
    A timeout or missing claude fails later calls at once; other failures only that cwd."""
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
        pid, version, scope, mcp = p["id"], p.get("version"), p.get("scope"), p.get("mcpServers")
        name, _, mkt = pid.partition("@")
        ip = _str_or_none(p.get("installPath"))
        desc = p.get("summary") or p.get("description")
        desc = desc if isinstance(desc, str) else ""
        servers = sorted(mcp) if isinstance(mcp, dict) else []
        if ip and (not desc or not servers):
            m_desc, m_servers = plugin_manifest(ip)
            desc, servers = desc or m_desc, servers or m_servers
        out.append(Plugin(
            id=pid, name=name, marketplace=mkt or UNKNOWN,
            version=version if isinstance(version, str) and version != "unknown" else UNKNOWN,
            scope=scope if isinstance(scope, str) else UNKNOWN, install_path=ip,
            enabled=p["enabled"] if isinstance(p.get("enabled"), bool) else UNKNOWN,
            builtin=pid.endswith(BUILTIN_SUFFIX), synced=scope == SYNCED_SCOPE,
            description=desc, mcp_servers=servers, shadowed_by=_shadowed_by(p),
            account_source=account_source(ip) if scope == SYNCED_SCOPE else None))
    return out


def _shadowed_by(p):
    """Id of the plugin that plugin list says is loaded instead of p, or None."""
    notes = p.get("noteDetails")
    for x in notes if isinstance(notes, list) else ():
        if isinstance(x, dict) and x.get("type") == "synced-plugin-shadowed":
            return _str_or_none(x.get("related")) or "another plugin"
    return None


def account_source(install_path):
    """(marketplace name, kind) of a synced plugin, from the .meta.json beside its
    folder; None if there is none."""
    data = _read_json_memo(install_path + ".meta.json") if install_path else None
    data = data if isinstance(data, dict) else {}
    name, kind = data.get("marketplace_name"), data.get("marketplace_kind")
    return (name, kind) if isinstance(name, str) and isinstance(kind, str) else None


CODE_DIRS_ENV = "CCK_CODE_DIRS"


def config_path():
    return os.path.join(home(), ".config", "cck", "config.json")


def code_dirs():
    """Folders that hold source checkouts, from CCK_CODE_DIRS (separated by ":") or
    else "code_dirs" of ~/.config/cck/config.json: absolute or starting with "~/"
    (others are left out, as they would depend on the current folder); [] when
    neither."""
    env = os.environ.get(CODE_DIRS_ENV)
    if env is not None:
        raw = env.split(os.pathsep)
    else:
        data = read_json(config_path())
        raw = data.get("code_dirs") if isinstance(data, dict) else None
        raw = raw if isinstance(raw, list) else []
    h, out = home(), []
    for p in raw:
        p = p.strip() if isinstance(p, str) else ""
        p = h + p[1:] if p == "~" or p.startswith("~/") else p
        if os.path.isabs(p):
            out.append(os.path.normpath(p))
    return out


def _listed_version(folder, name):
    """(version, marketplace.json name) of plugin name in the marketplace folder
    (its plugin.json, else its entry's version); None if not listed or no version."""
    index = _read_json_memo(os.path.join(folder, ".claude-plugin", "marketplace.json"))
    plugins = index.get("plugins") if isinstance(index, dict) else None
    for e in plugins if isinstance(plugins, list) else ():
        if not isinstance(e, dict) or e.get("name") != name:
            continue
        src, base = e.get("source"), os.path.realpath(folder)
        d = os.path.realpath(os.path.join(folder, src)) if isinstance(src, str) else ""
        inside = d == base or d.startswith(base + os.sep)   # "./": the folder itself
        v = plugin_json_version(d) if inside else None
        v = v if isinstance(v, str) else e.get("version")
        return (v, index.get("name")) if isinstance(v, str) else None
    return None


def plugin_source_version(marketplace, name):
    """(version, folder) of plugin name in a copy of its marketplace on this machine:
    the marketplaces Claude Code keeps (~/.claude/plugins/marketplaces/*) first, then
    the folders in code_dirs(); None when none lists it. Matched by plugin name, as
    claude.ai's marketplace name can differ from marketplace.json's; when several
    marketplaces in one place list it, only the one named marketplace counts, and
    none when none is (code_dirs are not looked at then)."""
    for bases in ([os.path.join(claude_dir(), "plugins", "marketplaces")], code_dirs()):
        found = []
        for base in bases:
            try:
                names = sorted(os.listdir(base))
            except OSError:
                continue
            for d in names:
                folder = os.path.join(base, d)
                hit = _listed_version(folder, name) if os.path.isdir(folder) else None
                if hit:
                    found.append((hit[0], folder, hit[1]))
        if not found:
            continue
        exact = [f for f in found if f[2] == marketplace]
        pick = exact[0] if exact else found[0] if len(found) == 1 else None
        return (pick[0], pick[1]) if pick else None
    return None


def _server_names(data):
    """Server names of a "mcpServers" object, or of a bare {name: config} .mcp.json."""
    if not isinstance(data, dict):
        return []
    inner = data.get("mcpServers")
    if isinstance(inner, dict):
        data = inner
    elif inner is not None:
        return []   # e.g. a path string: the names are in another file
    return sorted(k for k, v in data.items() if isinstance(k, str) and isinstance(v, dict))


def plugin_manifest(install_path):
    """(description, [MCP server names]) from a plugin's plugin.json and .mcp.json."""
    pj = _read_json_memo(os.path.join(install_path, ".claude-plugin", "plugin.json"))
    pj = pj if isinstance(pj, dict) else {}
    desc = pj.get("description")
    servers = _server_names(_read_json_memo(os.path.join(install_path, ".mcp.json")))
    if not servers and isinstance(pj.get("mcpServers"), dict):
        servers = _server_names({"mcpServers": pj["mcpServers"]})
    return (desc.strip() if isinstance(desc, str) else ""), servers


def _tokens(s):
    """'~1,122' -> 1122, '~2.1k' -> 2100."""
    m = re.match(r"~?([\d,]+(?:\.\d+)?)(k?)$", s.strip())
    if not m:
        return UNKNOWN
    n = float(m.group(1).replace(",", ""))
    return round(n * 1000) if m.group(2) else int(n)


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
    m = re.search(r"^\s*Skills \((\d+)\)[ \t]*(.*)$", text, re.MULTILINE)
    if m:
        d.skills = [s.strip() for s in m.group(2).split(",") if s.strip()] \
            if int(m.group(1)) else []
    for attr, label in (("hooks", "Hooks"), ("mcp_servers", "MCP servers"),
                        ("lsp_servers", "LSP servers")):
        m = re.search(r"^\s*%s \((\d+)\)" % re.escape(label), text, re.MULTILINE)
        setattr(d, attr, int(m.group(1)) if m else UNKNOWN)
    m = re.search(r"Always-on:\s*(~?[\d,.]+k?)\s*tok", text)
    if m:
        d.always_on_tokens = _tokens(m.group(1))
    if re.search(r"^\s*MCP servers \(\d+\).*not counted", text, re.MULTILINE):
        d.always_on_tokens = UNKNOWN   # MCP tool schemas are not in the estimate
    if (d.always_on_tokens == 0 and d.skills == [] and d.mcp_servers == 0
            and isinstance(d.lsp_servers, int) and d.lsp_servers > 0):
        d.always_on_tokens = NA   # LSP only: no model context
    in_table = False
    for line in lines:
        m = re.match(r"^\s+(\S+)\s+(~\S+)\s+(~\S+)\s*$", line) if in_table else None
        if m:
            d.per_component[m.group(1)] = (m.group(2), m.group(3))
        in_table = in_table or line.startswith("Per-component")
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
    data = read_json(os.path.join(cache_dir(), "tui.json"))
    return data if isinstance(data, dict) else {}


def save_ui_prefs(prefs):
    """Remember the TUI's choices; cck's own cache, never a settings file."""
    _write_cache(os.path.join(cache_dir(), "tui.json"), json.dumps(prefs, sort_keys=True))


_MEMOS = []   # cleared by reset_memo


def _memo(value=None):
    _MEMOS.append({} if value is None else value)
    return _MEMOS[-1]


_details_memo = _memo()     # (home, bin, name, version) -> PluginDetails | UNKNOWN
_details_spent = _memo()    # (home, bin) -> seconds spent on failed details calls
_details_inflight = {}      # (details memo key, gen) -> Event set when that call ends
_details_lock = threading.Lock()
_list_failed = _memo(set())  # (home, bin) or (home, bin, cwd) whose "plugin list" failed
_list_memo = _memo()        # (home, bin, cwd) -> parsed "plugin list" JSON
_list_lock = threading.Lock()   # one "plugin list" call at a time
_list_gen = 0               # bumped by reset_memo()
_stat_memo = _memo()        # (tag, path) -> ((size, mtime_ns), _memo_by_stat result)
_bundled_memo = _memo()     # cache file path -> {key: evidence}
_bundled_lock = threading.Lock()   # one bundled_evidence scan at a time
_index_memo = _memo()       # path -> (inode, mtime_ns, size, offset, {kind: spans})
_titles_memo = _memo()      # path -> (inode, mtime_ns, size, offset, {kind: title})
_conv_memo = _memo()        # path -> (inode, mtime_ns, size, offset, _Conv)
_context_memo = _memo()     # (home, bin, dir, fingerprint) -> parsed /context
_origin_memo = _memo()      # path -> ((size, mtime_ns), transcript_origin result)
_uses_memo = _memo()        # path -> ((size, mtime_ns), _file_uses result)


def reset_memo():
    """Forget in-process results (the TUI calls this on reload)."""
    global _list_gen, _list_lock
    with _details_lock:
        _details_memo.clear()
        _details_spent.clear()
    # A reload must not wait for a running "plugin list" (it holds _list_lock):
    # later calls take a new lock, and the generation keeps its result out.
    with _running_lock:
        _list_gen += 1
        old = [p for p, g in _running.items() if g != _list_gen]
    _list_lock = threading.Lock()
    # Their results are discarded: end them now, not at their timeout.
    _term_groups(old)
    for m in _MEMOS:
        m.clear()


_bin_memo = _memo()         # (claude_bin(), PATH) -> path of the binary


def _bin_stamp():
    """Identity (size, mtime) of the installed claude binary, or None (which is memoized)."""
    key = (claude_bin(), os.environ.get("PATH"))
    if key not in _bin_memo:
        _bin_memo[key] = shutil.which(claude_bin())
    exe = _bin_memo[key]
    try:
        st = os.stat(exe) if exe else None
    except OSError:
        st = None
    return "bin-%d-%d" % (st.st_size, int(st.st_mtime)) if st else None


def _details_key(name, version, builtin=None):
    """(run, bare name, cache version); no version: the binary's stamp if built in, else None (memo only)."""
    if builtin is None:
        builtin = name.endswith(BUILTIN_SUFFIX)
    if not (isinstance(version, str) and version):
        version = _bin_stamp() if builtin else None
    return (home(), claude_bin()), name.split("@")[0], version


def _details_cached(name, version, builtin=None):
    """(found, value) from the in-process memo or the disk cache."""
    run, name, version = _details_key(name, version, builtin)
    key = run + (name, version)
    with _details_lock:
        if key in _details_memo:
            return True, _details_memo[key]
    cached = _read_text(_cache_file(name, version)) if version else None
    parsed = UNKNOWN if cached is None else parse_plugin_details(name, cached)
    if parsed is UNKNOWN:
        return False, None
    with _details_lock:
        _details_memo[key] = parsed
    return True, parsed


def plugin_details(name, version=None, builtin=None):
    """Parsed "claude plugin details NAME", or UNKNOWN (builtin defaults to name@builtin)."""
    found, value = _details_cached(name, version, builtin)
    if found:
        return value
    run, bare, cver = _details_key(name, version, builtin)
    key = run + (bare, cver)
    with _details_lock:
        if _details_spent.get(run, 0.0) >= DETAILS_BUDGET:
            return UNKNOWN   # earlier calls kept failing; do not stall the UI
        # Per generation: a call from before a reload is stopped by it.
        gen = _list_gen
        ikey = key + (gen,)
        busy = _details_inflight.get(ikey)
        if busy is None:
            _details_inflight[ikey] = threading.Event()
    if busy is not None:   # the same call runs in another thread: use its result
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
        return parsed   # reloaded meanwhile: forget
    if parsed is UNKNOWN:
        with _details_lock:
            _details_spent[run] = _details_spent.get(run, 0.0) + time.monotonic() - start
    elif version is not None:   # None: memo only (see _details_key)
        cache_key = parsed.version if isinstance(parsed.version, str) else version
        if cache_key:
            _write_cache(_cache_file(name, cache_key), text)
    with _details_lock:
        _details_memo[key] = parsed
    return parsed


def prefetch_plugin_details(requests):
    """Run "plugin details" for [(name, version[, builtin])] concurrently and memoize.
    The first call probes alone: if it fails, the rest run one at a time."""
    todo, seen = [], set()
    for req in requests:
        k = _details_key(*req)
        if k not in seen and not _details_cached(*req)[0]:
            seen.add(k)
            todo.append(tuple(req))
    if not todo:
        return
    rest = todo[1:]
    if plugin_details(*todo[0]) is UNKNOWN or len(rest) < 2:
        for req in rest:
            plugin_details(*req)
        return
    with ThreadPoolExecutor(max_workers=min(DETAILS_WORKERS, len(rest))) as pool:
        list(pool.map(lambda r: plugin_details(*r), rest))


def agents():
    data = _parse_json(run_claude(["agents", "--json"]))
    return [a for a in data if isinstance(a, dict)] if isinstance(data, list) else UNKNOWN


# ---------------------------------------------------------------- local state

def session_files():
    d = os.path.join(claude_dir(), "sessions")
    out = {}
    for n in _ls(d):
        data = read_json(os.path.join(d, n)) if n.endswith(".json") else None
        if isinstance(data, dict) and isinstance(data.get("sessionId"), str):
            out[data["sessionId"]] = data
    return out


def usage():
    """pluginUsage / skillUsage of ~/.claude.json, memoized by its stat."""
    return _usage_of(_read_json_memo(claude_json_path()))


def _usage_of(data):
    out = {}
    for key, raw_key in (("plugins", "pluginUsage"), ("skills", "skillUsage")):
        raw = data.get(raw_key) if isinstance(data, dict) else None
        out[key] = {k: Usage(count=_int(v.get("usageCount"), UNKNOWN),
                             last_used_ms=_int(v.get("lastUsedAt"), UNKNOWN),
                             last=iso_ms(v.get("lastUsedAt")))
                    if isinstance(v, dict) else Usage()
                    for k, v in raw.items()} if isinstance(raw, dict) else UNKNOWN
    return out


def iso_ms(ms):
    """Epoch milliseconds as ISO UTC "YYYY-MM-DDTHH:MM:SSZ", or UNKNOWN."""
    if not _is_int(ms):
        return UNKNOWN
    try:
        t = datetime.datetime.fromtimestamp(ms / 1000.0, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return UNKNOWN
    return t.strftime(_ISO)


def installed_plugins_path():
    """installed_plugins.json: Claude Code rewrites it when a plugin is installed or
    updated (cck trigger watches it)."""
    return os.path.join(claude_dir(), "plugins", "installed_plugins.json")


def _installed_json(read=read_json):
    return read(installed_plugins_path())


def installed_records():
    """{plugin id: first install record} from installed_plugins.json, or UNKNOWN."""
    data = _installed_json()
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        return UNKNOWN
    return {pid: recs[0] for pid, recs in data["plugins"].items()
            if isinstance(recs, list) and recs and isinstance(recs[0], dict)}


def scoped_installs():
    """Does installed_plugins.json have a non-user-scope record (or is it unreadable)?"""
    data = _installed_json(_read_json_memo)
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
    ref = head[5:].strip()
    if not head.startswith("ref: ") or ".." in ref.split("/") or not ref.startswith("refs/"):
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
    m = re.search(r"> (\d{9,11}) [+-]\d{4}", lines[-1]) if lines else None
    return time.strftime(_ISO, time.gmtime(int(m.group(1)))) if m else UNKNOWN


def marketplaces():
    """{name: MarketplaceInfo} from known_marketplaces.json, or UNKNOWN."""
    data = read_json(os.path.join(claude_dir(), "plugins", "known_marketplaces.json"))
    if not isinstance(data, dict):
        return UNKNOWN
    out = {}
    for name, v in data.items():
        if not isinstance(v, dict):
            continue
        info = out[name] = MarketplaceInfo(name=name)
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
    return out


def plugin_json_version(d):
    """version from <d>/.claude-plugin/plugin.json: str, None if absent, UNKNOWN."""
    data = read_json(os.path.join(d, ".claude-plugin", "plugin.json"))
    if data is None or not isinstance(data, dict):
        return None if data is None else UNKNOWN
    v = data.get("version")
    return v if isinstance(v, str) and v else None


# ---------------------------------------------------------------- skills and commands

def _md_entries(d, skills=False):
    """[(name, path, frontmatter, text)] of d/*/SKILL.md (skills) or d/*.md; raises OSError."""
    out = []
    for n in sorted(os.listdir(d)):
        p = os.path.join(d, n, "SKILL.md") if skills else os.path.join(d, n)
        if not n.startswith(".") and (skills or n.endswith(".md")) and os.path.isfile(p):
            text = _read_text(p)
            out.append((n if skills else n[:-3], p, parse_frontmatter(text or ""), text))
    return out


def _dir_skills(d, source, missing=(FileNotFoundError, NotADirectoryError), synced=False):
    """Skills of d/*/SKILL.md ([] if d is missing, UNKNOWN if unreadable)."""
    try:
        found = _md_entries(d, True)
    except missing:
        return []
    except OSError:
        return UNKNOWN
    return [Skill(name=fm.get("name") or entry, short=fm.get("name") or entry,
                  description=fm.get("description", ""), source=source, path=md)
            for entry, md, fm, _ in found if not synced or entry != "synced"]


def plugin_skills(install_path, plugin_name):
    if not install_path or not os.path.isdir(install_path):
        return UNKNOWN
    found = []
    try:
        for sub, skills in (("skills", True), ("commands", False)):
            d = os.path.join(install_path, sub)
            if os.path.isdir(d):
                found += [(e, md, fm if skills else dict(fm, name=None))
                          for e, md, fm, _ in _md_entries(d, skills)]
    except OSError:
        return UNKNOWN
    out, seen = [], set()
    for entry, md, fm in found:   # commands/*.md are listed as "<plugin>:<file stem>"
        short = fm.get("name") or entry
        if short not in seen:
            seen.add(short)
            out.append(Skill(name="%s:%s" % (plugin_name, short), short=short,
                             description=fm.get("description", ""), source=UNKNOWN, path=md))
    return out


def user_skills():
    return _dir_skills(os.path.join(claude_dir(), "skills"), LAYER_SKILLS, FileNotFoundError,
                       synced=True)


def _project_sub(dir, *parts):
    """<dir>/.claude/<parts>, or None in the home directory (that is the user's own)."""
    return None if not dir or _same_path(dir, home()) else os.path.join(dir, ".claude", *parts)


def project_skills(dir):
    """<dir>/.claude/skills/*/SKILL.md, listed bare; [] in the home directory."""
    d = _project_sub(dir, "skills")
    return _dir_skills(d, LAYER_PROJECT_SKILLS) if d else []


def _body_line(text):
    """First non-empty line after a frontmatter block, without leading '#'."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        ends = [i for i, line in enumerate(lines[1:], 2) if line.strip() == "---"]
        lines = lines[ends[0]:] if ends else lines
    return next((s for s in (ln.strip().lstrip("#").strip() for ln in lines) if s), "")


def _command_skills(d, source):
    """<d>/*.md as skills named by the file stem; [] if d is missing, UNKNOWN if unreadable."""
    try:
        found = _md_entries(d)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        return UNKNOWN
    return [Skill(name=n, short=n, description=fm.get("description")
                  or (_body_line(text) if text else ""), source=source, path=md)
            for n, md, fm, text in found]


def user_commands():
    return _command_skills(os.path.join(claude_dir(), "commands"), LAYER_USER_COMMANDS)


def project_commands(dir):
    """<dir>/.claude/commands/*.md; [] in the home directory."""
    d = _project_sub(dir, "commands")
    return _command_skills(d, LAYER_PROJECT_COMMANDS) if d else []


def synced_skills():
    d = os.path.join(claude_dir(), "skills", "synced")
    ids = _ls(d, [], UNKNOWN, FileNotFoundError)
    if ids is UNKNOWN:
        return UNKNOWN
    out = []
    try:
        for sync_id in ids:
            sub = os.path.join(d, sync_id)
            if not sync_id.startswith(".") and os.path.isdir(sub):
                out += [Skill(name="%s:%s" % (SYNCED_SKILL_PREFIX, entry), short=entry,
                              description=fm.get("description", ""), source=LAYER_ACCOUNT,
                              path=md) for entry, md, fm, _ in _md_entries(sub, True)]
    except OSError:
        return UNKNOWN
    return out


def synced_manifest():
    """{skill name: {"source", "own", "updated", "description", "path"}} from the manifest.json of each
    ~/.claude/skills/synced/<id>/ ("updated": the ISO updatedAt or None, "path": its
    SKILL.md); {} without any, UNKNOWN if the folder is unreadable. A manifest that
    cannot be read adds nothing."""
    d = os.path.join(claude_dir(), "skills", "synced")
    ids = _ls(d, [], UNKNOWN, FileNotFoundError)
    if ids is UNKNOWN:
        return UNKNOWN
    out = {}
    for sync_id in ids:
        data = read_json(os.path.join(d, sync_id, "manifest.json"))
        skills = data.get("skills") if isinstance(data, dict) else None
        for s in skills if isinstance(skills, list) else ():
            name = s.get("name") if isinstance(s, dict) else None
            if not isinstance(name, str) or not name or name in out:
                continue
            src, when, desc = s.get("source"), s.get("updatedAt"), s.get("description")
            out[name] = {"source": src if isinstance(src, str) else "",
                         "description": desc if isinstance(desc, str) else "",
                         "own": s.get("isOwn") is True,
                         "updated": when if iso_time(when) is not None else None,
                         "path": os.path.join(d, sync_id, name, "SKILL.md")}
    return out


_SLUG_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _git_dir(repo):
    """(git dir, common dir) of a checkout: .git, or a linked worktree's; None if none."""
    g = os.path.join(repo, ".git")
    if os.path.isdir(g):
        return g, g
    line = _read_text(g) if os.path.isfile(g) else None
    if not line or not line.startswith("gitdir:"):
        return None
    gd = os.path.join(repo, line[len("gitdir:"):].strip())
    common = _read_text(os.path.join(gd, "commondir"))
    return gd, os.path.normpath(os.path.join(gd, common.strip())) if common else gd


def _remote_urls(repo):
    """The remote urls in a checkout's .git config ([] if none or unreadable)."""
    dirs = _git_dir(repo)
    text = _read_text(os.path.join(dirs[1], "config")) if dirs else None
    return [m.group(1).strip() for m in re.finditer(r"(?m)^\s*url\s*=\s*(.+)$", text or "")]


def _url_names(url, slug):
    """Does a remote url name the repository owner/name (any host, any form)?"""
    u = url.strip().rstrip("/").lower()
    return u.removesuffix(".git").endswith(("/" + slug.lower(), ":" + slug.lower()))


def repo_checkout(text, near=None, only=None):
    """(owner/name, path) of the first "owner/name" in text whose git checkout is
    <name> in one of code_dirs() or a folder <name> next to near, its remote url naming
    owner/name (only: just a repository of that name); None if none. Reads .git config
    only."""
    homes = code_dirs()
    if near:
        homes.append(os.path.dirname(os.path.abspath(near)))
    seen = set()
    for word in re.findall(r"[\w.:/-]+", text or ""):
        parts = [p for p in word.split("/") if p]
        for owner, name in zip(parts, parts[1:]):
            name = name.rstrip(".").removesuffix(".git")
            slug = "%s/%s" % (owner, name)
            if slug in seen or not (_SLUG_PART.match(owner) and _SLUG_PART.match(name)) \
                    or only is not None and name != only:
                continue
            seen.add(slug)
            for base in homes:
                path = os.path.join(base, name)
                if os.path.isdir(path) and any(_url_names(u, slug)
                                               for u in _remote_urls(path)):
                    return slug, path
    return None


_commits_memo = _memo()   # (repo, since) -> (HEAD and ref stats, count)
GIT_TIMEOUT = 5


def _head_stamp(repo):
    """Stats of a checkout's HEAD, the branch file it names and packed-refs: they
    change when a commit is made or fetched into the branch."""
    dirs = _git_dir(repo)
    if dirs is None:
        return None
    head = os.path.join(dirs[0], "HEAD")
    text = (_read_text(head) or "").strip()
    paths = [head, os.path.join(dirs[1], "packed-refs")]
    if text.startswith("ref:"):
        ref = text[len("ref:"):].strip()
        paths += [os.path.join(dirs[0], ref), os.path.join(dirs[1], ref)]
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((p, st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            out.append((p, None))
    return tuple(out)


def commits_since(repo, since):
    """How many commits of repo's HEAD are after the ISO time since ("git rev-list
    --count", run with a timeout); UNKNOWN if git is missing or anything fails.
    Memoized by the stats of HEAD and the branch file."""
    t = iso_time(since)
    stamp = _head_stamp(repo)
    if t is None or stamp is None:
        return UNKNOWN
    key = (os.path.abspath(repo), since)
    hit = _commits_memo.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    when = t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        done = subprocess.run(["git", "-C", repo, "rev-list", "--count", "--since=" + when,
                               "HEAD"], check=False, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                              timeout=GIT_TIMEOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        return UNKNOWN
    out = done.stdout.strip()
    n = int(out) if done.returncode == 0 and out.isdigit() else UNKNOWN
    _commits_memo[key] = (stamp, n)
    return n


def _raise(e):
    raise e


_SAME_FILES = {}


def same_files(a, b, max_bytes=4 << 20, hidden=False):
    """Do folders a and b hold the same files and bytes? UNKNOWN if unreadable or over max_bytes.
    hidden: compare hidden folders too (.claude-plugin), but .git and Claude Code's .in_use."""
    def files(root):
        out = {}
        for d, dirs, names in os.walk(root, onerror=_raise):
            dirs[:] = sorted(x for x in dirs if not x.startswith(".")
                             or hidden and x not in (".git", ".in_use"))
            for n in names:
                full = os.path.join(d, n)
                st = os.stat(full)
                out[os.path.relpath(full, root)] = (full, st.st_size, st.st_mtime_ns)
        return out
    try:
        fa, fb = files(a), files(b)
    except OSError:
        return UNKNOWN
    if set(fa) != set(fb) or any(fa[k][1] != fb[k][1] for k in fa):
        return False
    if sum(v[1] for v in fa.values()) > max_bytes:
        return UNKNOWN
    key = (a, b, tuple(sorted(fa.items())), tuple(sorted(fb.items())))
    if key not in _SAME_FILES:
        def read(path):
            with _open_checked(path, "rb") as f:
                return f.read()
        try:
            same = all(read(fa[k][0]) == read(fb[k][0]) for k in fa)
        except OSError:
            return UNKNOWN
        if len(_SAME_FILES) > 256:
            _SAME_FILES.clear()
        _SAME_FILES[key] = same
    return _SAME_FILES[key]


# ---------------------------------------------------------------- projects

def _decode_fs(encoded, base="/", depth=0):
    """Find an existing directory whose encode_path() equals encoded."""
    if depth > 32:
        return None
    fulls = [(os.path.join(base, e), encode_path(os.path.join(base, e))) for e in _ls(base)]
    # An exact match here wins over a deeper one ("/w/my-proj" before "/w/my/proj").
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
    """The cwd that encodes to encoded (and exists, with must_exist) in the newest 3 transcripts."""
    for t in dir_transcripts(transcript_dir)[:3]:
        try:
            with _open_transcript(t) as f:
                head = f.read(CWD_SCAN_BYTES)
        except (OSError, ValueError):
            continue
        for line in head.split(b"\n")[:-1]:   # the last piece may be cut off
            rec = _loads(line) if b'"cwd"' in line else None
            cwd = rec.get("cwd") if rec else None
            if isinstance(cwd, str) and cwd.startswith("/"):
                if encode_path(cwd) == encoded and (not must_exist or os.path.isdir(cwd)):
                    return cwd
                break   # this transcript's cwd does not fit: try the next one
    return None


def recorded_cwd(transcript_dir):
    """The cwd the transcripts of a ~/.claude/projects/<encoded> dir record, existing or not."""
    return _transcript_cwd(transcript_dir, os.path.basename(transcript_dir), must_exist=False)


def projects():
    h = home()
    cj = read_json(claude_json_path())
    known = [p for p in cj["projects"] if isinstance(p, str)] \
        if isinstance(cj, dict) and isinstance(cj.get("projects"), dict) else []
    by_path = {}

    def add(path, **flags):
        p = by_path.get(path)
        if p is None:
            p = by_path[path] = Project(path=path, encoded=encode_path(path),
                                        exists=os.path.isdir(path), is_home=_same_path(path, h))
        for k, v in flags.items():
            setattr(p, k, getattr(p, k) or v)

    for path in known:
        add(path, in_claude_json=True)
    pdir = os.path.join(claude_dir(), "projects")
    candidates = {encode_path(p): p for p in known + [h]}
    for enc in _ls(pdir):
        full = os.path.join(pdir, enc)
        if not os.path.isdir(full):
            continue
        # The cwd in the transcripts is exact; decoding the name is ambiguous.
        path = candidates.get(enc) or _transcript_cwd(full, enc) or _decode_fs(enc)
        if path is not None:   # None: its directory no longer exists
            add(path, has_transcripts=any(n.endswith(".jsonl") for n in _ls(full)))
    return sorted(by_path.values(), key=lambda p: (not p.is_home, p.path))


# ---------------------------------------------------------------- transcripts

def _newest_first(paths):
    """[(path, size, mtime_ns)] of the regular files of paths, newest first."""
    found = []
    for p in paths:
        try:
            st = os.stat(p)
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(st.st_mode):
            found.append((st.st_mtime_ns, p, st.st_size))
    return [(p, size, mt) for mt, p, size in sorted(found, reverse=True)]


def dir_transcript_stats(transcript_dir):
    """[(path, size, mtime_ns)] of the transcripts of a project dir, newest first."""
    return _newest_first(os.path.join(transcript_dir, n) for n in _ls(transcript_dir)
                         if n.endswith(".jsonl"))


def dir_transcripts(transcript_dir):
    """Transcripts (*.jsonl) of a ~/.claude/projects/<encoded> dir, newest first."""
    return [k[0] for k in dir_transcript_stats(transcript_dir)]


def latest_transcript(cwd):
    """Most recently modified transcript of a directory, or None."""
    found = dir_transcripts(os.path.join(claude_dir(), "projects", encode_path(cwd)))
    return found[0] if found else None


def newest_transcripts(limit=30):
    """The newest transcript of each project dir, newest first (at most limit)."""
    pdir = os.path.join(claude_dir(), "projects")
    return [k[0] for k in _newest_first(t[0] for t in (dir_transcripts(os.path.join(pdir, e))
                                                       for e in _ls(pdir)) if t)[:limit]]


def transcript_path(cwd, session_id):
    p = os.path.join(claude_dir(), "projects", encode_path(cwd), session_id + ".jsonl")
    return p if os.path.isfile(p) else None


def iso_time(iso):
    """Aware datetime of an ISO time (UTC when it has no zone), or None."""
    if not isinstance(iso, str):
        return None
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.replace(tzinfo=datetime.timezone.utc)


def _iso_seconds(value):
    t = iso_time(value)
    return None if t is None else t.timestamp()


def transcript_started(path):
    """Epoch ms of a transcript's first timestamped record (its start), or UNKNOWN."""
    started = transcript_origin(path)[1]
    return UNKNOWN if started is None else started


def transcript_origin(path, key=None):
    """(cwd, started epoch ms) named by a transcript's first records; None when not found."""
    key = key or _stat_key(path)
    if key is None:
        return None, None
    hit = _origin_memo.get(key[0])
    if hit is not None and hit[0] == key[1:]:
        return hit[1]
    cwd = started = None
    try:
        with _open_transcript(path) as f:
            for _ in range(64):
                line = f.readline(1024 * 1024)
                if not line:
                    break
                rec = _loads(line) if b'"timestamp"' in line or b'"cwd"' in line else None
                if rec is None:
                    continue
                if cwd is None and isinstance(rec.get("cwd"), str) \
                        and rec["cwd"].startswith("/"):
                    cwd = rec["cwd"]
                sec = _iso_seconds(rec.get("timestamp")) if started is None else None
                if sec is not None:
                    started = int(sec * 1000)
                if cwd is not None and started is not None:
                    break
    except (OSError, TypeError, ValueError):
        pass
    _origin_memo[key[0]] = (key[1:], (cwd, started))
    return cwd, started


def _path_lock(path):
    with _path_locks_guard:
        return _path_locks.setdefault(path, threading.RLock())


_path_locks = {}        # path -> lock: one reader of a transcript's memo at a time
_path_locks_guard = threading.Lock()


def _read_on(memo, path, new, feed):
    """Feed each new complete line of a transcript to feed(state, start, line); returns state.
    memo[path] = (inode, mtime_ns, size, offset, state): a grown file is read on from offset."""
    with _path_lock(path):
        st = os.stat(path)
        m = memo.get(path)
        if m is not None and m[:3] == (st.st_ino, st.st_mtime_ns, st.st_size):
            return m[4]
        if m is not None and m[0] == st.st_ino and st.st_size >= m[3]:
            offset, state = m[3], m[4]
        else:
            offset, state = 0, new()
        with _open_transcript(path) as f:
            f.seek(offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break        # being written: read next time
                feed(state, offset, line)
                offset += len(line)
        memo[path] = (st.st_ino, st.st_mtime_ns, st.st_size, offset, state)
        return state


# One pass over a transcript indexes the lines of these record types (offset,
# length), extended when the file grows; the readers re-read only their lines
# (a 180 MB transcript was read a dozen times for one view). Lines of the
# private "session_context" attachment (it holds the user's email) are never
# indexed or parsed.
_INDEX_KINDS = ("skill_listing", "agent_listing_delta", "invoked_skills", "hook_success",
                "hook_additional_context", "deferred_tools_delta", "mcp_instructions_delta",
                "prompt_snapshot", "instructions", "compact_boundary", "stop_hook_summary")
_INDEX_NEEDLES = {k: ('"%s"' % k).encode() for k in _INDEX_KINDS}
_PRIVATE_NEEDLE = b'"session_context"'


def _index_line(idx, start, line):
    if (b'"attachment"' in line or b'"subtype"' in line) and _PRIVATE_NEEDLE not in line:
        for k, needle in _INDEX_NEEDLES.items():
            if needle in line:
                idx[k].append((start, len(line)))


def _indexed_lines(path, kinds):
    """The lines of a transcript holding one of kinds, in file order (raises OSError)."""
    with _path_lock(path):
        _read_on(_index_memo, path, lambda: {k: [] for k in _INDEX_KINDS}, _index_line)
        ino, _, _, end, idx = _index_memo[path]
        spans = sorted({sp for k in kinds for sp in idx[k]})
    needles = [_INDEX_NEEDLES[k] for k in kinds]
    with _open_transcript(path) as f:
        if os.fstat(f.fileno()).st_ino != ino:   # replaced meanwhile: read it all
            spans, end = [], 0
        for start, length in spans:
            f.seek(start)
            yield f.read(length)
        f.seek(end)   # lines written since (the last may have no newline yet)
        for line in f:
            if _PRIVATE_NEEDLE not in line and any(n in line for n in needles):
                yield line


def _records(path, *kinds):
    for line in _indexed_lines(path, kinds):
        rec = _loads(line)
        if rec is not None:
            yield rec


# What a running claude loaded: kept by the process across /clear, which starts a
# new transcript that does not list them again (2.1.345).
_STATE_KINDS = {"skill_listing", "agent_listing_delta", "deferred_tools_delta",
                "mcp_instructions_delta", "prompt_snapshot"}
_CLEAR_DEPTH = 20


def _scan_cleared_from(path):
    """The transcript path was started from by /clear (its "derived-from" record
    via "clear", in the same folder), or None."""
    with _open_checked(path, "rb") as f:   # it is among the first records
        head = f.read(1 << 16)
    for n, line in enumerate(head.splitlines()):
        if n > 20:
            return None
        if b'"derived-from"' in line:
            rec = _loads(line.decode("utf-8", "replace"))
            for x in (rec.get("sessions") if isinstance(rec, dict) else None) or []:
                sid = x.get("id") if isinstance(x, dict) else None
                if x.get("via") == "clear" and isinstance(sid, str) \
                        and re.match(r"^[0-9a-f-]{8,64}$", sid):
                    parent = os.path.join(os.path.dirname(path), sid + ".jsonl")
                    return parent if os.path.isfile(parent) else None
            return None
    return None


def cleared_from(transcript_path):
    """The transcript a /clear started transcript_path from, or None."""
    return _memo_by_stat("cleared-from", transcript_path, _scan_cleared_from, None)


def _attachments(path, *kinds):
    """(record, attachment) of the given attachment types (raises OSError). For
    what the process loaded (_STATE_KINDS), a /clear's earlier transcripts come first."""
    if kinds and set(kinds) <= _STATE_KINDS:
        chain, p = [], cleared_from(path)
        while p and p not in chain and p != path and len(chain) < _CLEAR_DEPTH:
            chain.append(p)
            p = cleared_from(p)
        for earlier in reversed(chain):
            try:
                yield from _own_attachments(earlier, kinds)
            except OSError:
                pass
    yield from _own_attachments(path, kinds)


def _own_attachments(path, kinds):
    for rec in _records(path, *kinds):
        att = rec.get("attachment")
        if isinstance(att, dict) and att.get("type") in kinds:
            yield rec, att


def _delta(s, att, add="addedNames", remove="removedNames", prefix=""):
    """Add att[add] to set s, then remove att[remove] (str names with prefix only)."""
    for key, fn in ((add, s.update), (remove, s.difference_update)):
        v = att.get(key)
        if isinstance(v, list):
            fn(x for x in v if isinstance(x, str) and x.startswith(prefix))


# "- name: desc", "- name (alias): desc" or "- name". Groups: name, alias, desc.
_LISTING_LINE = re.compile(r"^- (\S+?)(?: \(([^)]*)\))?(?:: (.*))?$")


def _scan_listing(path):
    names, seen, descs, when, aliases = None, set(), {}, None, {}
    for rec, att in _attachments(path, "skill_listing"):
        content = att.get("content")
        for line in content.splitlines() if isinstance(content, str) else []:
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
            names, seen = ([], set()) if isinstance(batch, list) else (None, set())
            when = _iso_seconds(rec.get("timestamp"))
        if names is None or not isinstance(batch, list):
            continue   # no usable full listing yet, or unreadable
        for n in batch:
            if isinstance(n, str) and n not in seen:
                seen.add(n)
                names.append(n)
    return (UNKNOWN if names is None else names, descs, None if names is None else when,
            aliases)


def _read_listing(transcript_path):
    """(names, {name: description}, time of the last full listing | None, {alias: name})."""
    return _memo_by_stat("listing", transcript_path, _scan_listing,
                         (UNKNOWN, UNKNOWN, None, UNKNOWN))


def loaded_skills(transcript_path):
    return _read_listing(transcript_path)[0]


def last_full_listing_time(transcript_path):
    """Epoch seconds of the full skill_listing loaded_skills() starts from, or None."""
    return _read_listing(transcript_path)[2]


# Records a process writes when it starts, before any message: a remote-control
# session's bridge_status. They do not carry what it loaded, so they must not make
# the old process's skill_listing count as this one's.
_STARTUP_SUBTYPES = ("bridge_status",)


def _startup_record(rec):
    return (isinstance(rec, dict) and rec.get("type") == "system"
            and rec.get("subtype") in _STARTUP_SUBTYPES)


def _scan_last_time(path):
    newest = None
    with _open_checked(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        chunk = 1 << 18
        while True:   # the newest timestamped record is near the end
            f.seek(max(0, size - chunk))
            lines = f.read().splitlines()[1 if size > chunk else 0:]
            for line in reversed(lines):
                rec = _loads(line.decode("utf-8", "replace"))
                if _startup_record(rec):
                    continue
                t = _iso_seconds(rec.get("timestamp")) if isinstance(rec, dict) else None
                if t is not None:
                    return t
            if size <= chunk:
                return newest
            chunk *= 4


def last_record_time(transcript_path):
    """Epoch seconds of the transcript's last timestamped record, or None."""
    return _memo_by_stat("last-time", transcript_path, _scan_last_time, None)


def listing_descriptions(transcript_path):
    """{name: description} from skill_listing content lines, or UNKNOWN."""
    return _read_listing(transcript_path)[1]


def listing_aliases(transcript_path):
    """{alias: skill name} from "- name (alias): ..." skill_listing lines, or UNKNOWN."""
    return _read_listing(transcript_path)[3]


_RELOAD_TAG = "<command-name>/reload-plugins</command-name>"
_RELOAD_TAG_BYTES = _RELOAD_TAG.encode()


_RELOAD_RUN_BYTES = b'"reload-plugins"'
_RELOADED = "Reloaded:"   # the start of its output when it ran


def _reload_refused(rec):
    """Is rec the output record of a /reload-plugins that did not run (over a remote
    connection it says it "isn't available")?"""
    run = rec.get("commandRun")
    if rec.get("type") != "system" or not isinstance(run, dict) \
            or run.get("command") != "reload-plugins":
        return False
    out = rec.get("content")
    return isinstance(out, str) and _RELOADED not in out


def _scan_reload(path):
    # A local command is a user record whose content is a string starting
    # with its tag; a typed prompt has a list of blocks, so it never matches.
    # Its output follows as a system record; one that did not reload drops it
    # (a reload with no output record still counts, as before such records).
    when = before = None
    with _open_transcript(path) as f:
        for line in f:
            rec = _loads(line) if _RELOAD_TAG_BYTES in line or _RELOAD_RUN_BYTES in line \
                else None
            if not rec or rec.get("isSidechain") is True:
                continue
            if _reload_refused(rec):
                when = before
                continue
            if rec.get("type") != "user":
                continue
            msg, ts = rec.get("message"), rec.get("timestamp")
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, str) and content.lstrip().startswith(_RELOAD_TAG) \
                    and _iso_seconds(ts) is not None:
                before, when = when, ts
    return when


_SCHEDULE_TOOLS = ("ScheduleWakeup", "CronCreate", "CronDelete")
_SCHEDULE_BYTES = tuple(('"%s"' % n).encode() for n in _SCHEDULE_TOOLS) + (
    b'"tool_result"', b'"queued_command"', b'"role":"user","content":"')
_JOB_ID = re.compile(r"\bjob ([0-9A-Za-z_-]{4,})")


def _block_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _scan_schedules(path):
    """[(kind, epoch s, data)]: "use" (name, input, id) of a schedule tool, "result"
    (tool_use_id, text), "text" (a later prompt's text, to see a one-shot job fire)."""
    out = []
    with _open_transcript(path) as f:
        for line in f:
            if not any(b in line for b in _SCHEDULE_BYTES):
                continue
            rec = _loads(line)
            if not rec or rec.get("isSidechain") is True:
                continue
            ts = _iso_seconds(rec.get("timestamp"))
            if ts is None:
                continue
            att = rec.get("attachment")
            if isinstance(att, dict) and att.get("type") == "queued_command":
                out.append(("text", ts, str(att.get("prompt") or "")))
            msg = rec.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if rec.get("type") == "user" and isinstance(content, str):
                out.append(("text", ts, content))
            for b in content if isinstance(content, list) else ():
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") in _SCHEDULE_TOOLS:
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    out.append(("use", ts, (b["name"], inp, b.get("id"))))
                elif b.get("type") == "tool_result":
                    out.append(("result", ts, (b.get("tool_use_id"),
                                               _block_text(b.get("content")))))
                elif rec.get("type") == "user" and b.get("type") == "text":
                    out.append(("text", ts, str(b.get("text") or "")))
    return out


def pending_schedules(transcript_path, since_s, now_s=None):
    """What would wake the session after since_s (its process start) and is not done:
    ["a /loop wakeup at 07:38", "session cron job 7633c3ea"], [] when none, UNKNOWN when
    the transcript cannot be read. A /loop wakeup is pending until its time (plus a
    minute) unless a later one stops the loop; a session-only cron job (CronCreate whose
    result says Session-only, or whose result is missing) until CronDelete names it, a
    one-shot one also until its prompt comes back. Jobs written to disk outlive a restart
    and do not count. Claude Code shows none of this in its status (it stays idle)."""
    recs = _memo_by_stat("schedules", transcript_path, _scan_schedules, UNKNOWN)
    if recs is UNKNOWN:
        return UNKNOWN
    now_s = time.time() if now_s is None else now_s
    results = {d[0]: d[1] for k, _, d in recs if k == "result"}
    wake, jobs = None, {}
    for kind, ts, d in recs:
        if ts < since_s:
            continue
        if kind == "text":
            for key, job in list(jobs.items()):
                if not job["recurring"] and job["prompt"] and job["prompt"] in d:
                    del jobs[key]
            continue
        if kind != "use":
            continue
        name, inp, uid = d
        text = results.get(uid, "")
        if name == "ScheduleWakeup":
            delay = inp.get("delaySeconds")
            wake = None if inp.get("stop") is True or not isinstance(
                delay, (int, float)) else ts + min(max(delay, 60), 3600)
        elif name == "CronCreate":
            if text and "session-only" not in text.lower():
                continue   # written to disk: it outlives a restart
            m = _JOB_ID.search(text)
            jobs[m.group(1) if m else "?%s" % uid] = {
                "ts": ts, "recurring": inp.get("recurring") is not False,
                "prompt": inp.get("prompt") if isinstance(inp.get("prompt"), str) else ""}
        elif name == "CronDelete" and "cancel" in text.lower():
            jobs.pop(str(inp.get("id")), None)
    out = []
    if wake is not None and wake + 60 > now_s:
        out.append("a /loop wakeup at %s" % time.strftime("%H:%M", time.localtime(wake)))
    out += ["session cron job %s" % (k if not k.startswith("?") else "(id unknown)")
            for k in jobs]
    return out


def last_plugin_reload(transcript_path):
    """ISO time of the last /reload-plugins run in this session, or None."""
    return _memo_by_stat("reload", transcript_path, _scan_reload, None)


# Top-level title records (last one wins): /rename's custom-title, agent-name, ai-title.
_TITLE_KEYS = {b'"custom-title"': ("custom-title", "custom", "customTitle"),
               b'"agent-name"': ("agent-name", "agent", "agentName"),
               b'"ai-title"': ("ai-title", "ai", "aiTitle")}
MAX_TITLE = 200   # characters kept of a title


def _title_line(titles, start, line):
    if any(n in line for n in _TITLE_KEYS):
        rec = _loads(line)
        for kind, slot, field_name in _TITLE_KEYS.values():
            value = rec.get(field_name) if rec and rec.get("type") == kind else None
            if isinstance(value, str) and value.strip():
                titles[slot] = " ".join(value.split())[:MAX_TITLE]


def transcript_titles(transcript_path):
    """{"custom" | "agent" | "ai": title} of a transcript ({} if none or unreadable)."""
    try:
        return dict(_read_on(_titles_memo, transcript_path, dict, _title_line))
    except (OSError, TypeError, ValueError):
        return {}


# ---------------------------------------------------------------- agents

def _agent_names(d):
    """Frontmatter names (the agent types) of <d>/*.md; [] if d is missing, UNKNOWN if unreadable."""
    entries = _ls(d, [], UNKNOWN)
    if entries is UNKNOWN:
        return UNKNOWN
    names = set()
    for entry in entries:
        path = os.path.join(d, entry)
        if not entry.endswith(".md") or not os.path.isfile(path):
            continue
        text = _read_text(path)
        if text is None:
            return UNKNOWN
        name = parse_frontmatter(text).get("name", "").strip()
        if name and not re.search(r"\s", name):
            names.add(name)
    return sorted(names)


def plugin_agents(install_path):
    """Bare agent names of a plugin's agents/*.md (listed as "<plugin>:<name>")."""
    return _agent_names(os.path.join(install_path, "agents")) if install_path else []


def user_agents():
    return _agent_names(os.path.join(claude_dir(), "agents"))


def project_agents(dir):
    """<dir>/.claude/agents/*.md names ([] in home); they win over user agents (2.1.339)."""
    d = _project_sub(dir, "agents")
    return _agent_names(d) if d else []


def loaded_agents(transcript_path):
    """(agent types | UNKNOWN, built-in types): the last initial agent_listing_delta plus later deltas."""
    types, builtin = None, set()
    try:
        for _, att in _attachments(transcript_path, "agent_listing_delta"):
            if att.get("isInitial") is True:
                types = set() if isinstance(att.get("addedTypes"), list) else None
                builtin = set()
            if types is None:
                continue
            _delta(types, att, None, "removedTypes")
            _delta(types, att, "addedTypes", None)
            for key in ("builtInTypes", "builtInPluginTypes"):
                _delta(builtin, att, key, None)
    except OSError:
        return UNKNOWN, set()
    return (UNKNOWN, set()) if types is None else (types, builtin & types)


_VERSION_STR = re.compile(r"^\d+\.\d+\.\d+[0-9A-Za-z.+-]*$")


def _session_record_version(line):
    """Version of a user / assistant record or skill_listing (others may be another process's)."""
    rec = _loads(line) if b'"version"' in line and _PRIVATE_NEEDLE not in line else None
    if not rec or not isinstance(rec.get("version"), str):
        return None
    att = rec.get("attachment")
    if rec.get("type") in ("user", "assistant") or (
            isinstance(att, dict) and att.get("type") == "skill_listing"):
        return rec["version"] if _VERSION_STR.match(rec["version"]) else None
    return None


def transcript_version(transcript_path):
    """Claude Code version of the last user/assistant record in the file tail (grown up
    to 8 MiB), or UNKNOWN; memoized by stat."""
    return _memo_by_stat("version", transcript_path, _scan_version, UNKNOWN)


def _scan_version(path, tail=256 * 1024, max_tail=8 * 1024 * 1024):
    with _open_transcript(path) as f:
        size = f.seek(0, os.SEEK_END)
        while True:
            start = max(0, size - tail)
            f.seek(start)
            lines = f.read(size - start).split(b"\n")[1 if start else 0:]   # cut first
            v = next(filter(None, map(_session_record_version, reversed(lines))), None)
            if v:
                return v
            if start == 0 or tail >= max_tail:
                return UNKNOWN
            tail *= 4


def invoked_skills(transcript_path):
    """Names (only) of the skills the session ran, from invoked_skills; UNKNOWN if unreadable."""
    names = set()
    try:
        for _, att in _attachments(transcript_path, "invoked_skills"):
            skills = att.get("skills")
            names |= {s["name"] for s in (skills if isinstance(skills, list) else [])
                      if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"]}
    except (OSError, TypeError, ValueError):
        return UNKNOWN
    return names


# ---------------------------------------------------------------- hooks

def parse_hooks(hooks):
    """[{"event", "matcher" ("*" if none), "if", "type", "command"}] of a "hooks" object, as written.
    [] for None, UNKNOWN for another shape."""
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
            for h in g.get("hooks", []):
                if not isinstance(h, dict):
                    return UNKNOWN
                kind = h.get("type") if isinstance(h.get("type"), str) else "command"
                cmd = h.get("command") if isinstance(h.get("command"), str) else ""
                out.append({"event": str(event),
                            "matcher": matcher if isinstance(matcher, str) and matcher else "*",
                            "if": h.get("if") if isinstance(h.get("if"), str) else "",
                            "type": kind, "command": cmd if kind == "command" else ""})
    return out


def plugin_hooks(install_path):
    """parse_hooks of <install_path>/hooks/hooks.json ([] if absent, UNKNOWN if unreadable)."""
    data = _read_json_memo(os.path.join(install_path, "hooks", "hooks.json")) \
        if install_path else None
    if data is None:
        return []
    return parse_hooks(data.get("hooks")) if isinstance(data, dict) else UNKNOWN


HOOK_EVENT_KEYS = ("hookName", "hookEvent", "command", "exitCode", "durationMs")


def hook_events(transcript_path):
    """hook_success records reduced to HOOK_EVENT_KEYS (the output is never kept)."""
    try:
        return [{k: att[k] for k in HOOK_EVENT_KEYS if k in att}
                for _, att in _attachments(transcript_path, "hook_success")]
    except OSError:
        return UNKNOWN


def mcp_status(transcript_path):
    """McpStatus from deferred_tools_delta records: each key from the last record that has it."""
    keys = {"pendingMcpServers": UNKNOWN, "failedMcpServers": UNKNOWN}
    seen = False
    try:
        for _, att in _attachments(transcript_path, "deferred_tools_delta"):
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
    """{server key: ISO time it was flagged} from mcp-needs-auth-cache.json (never credentials)."""
    data = read_json(os.path.join(claude_dir(), MCP_AUTH_CACHE))
    if data is None:
        return {}
    if not isinstance(data, dict):
        return UNKNOWN
    return {k: iso_ms(v.get("timestamp")) if isinstance(v, dict) else UNKNOWN
            for k, v in data.items() if isinstance(k, str)}


def _mcp_lists(data, out):
    """Add data's MCP approval lists to out; False when data is unreadable."""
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
    """[{"name", "scope", "approved"}] of the MCP servers for dir: local, project (.mcp.json), user.
    approved: True, None (not answered), UNKNOWN (unreadable); configs are not returned."""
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
    if cj is not None and not isinstance(cj, dict):
        out.append({"name": UNKNOWN, "scope": "local", "approved": UNKNOWN})
        readable = False
    proj = _cj_project(cj, d)
    if isinstance(proj, dict):
        add(_server_names({"mcpServers": proj.get("mcpServers") or {}}), "local")
        readable = _mcp_lists(proj, lists)
    for layer in read_settings_layers(d).values():
        if not layer.same_as_user and not _mcp_lists(layer.data, lists):
            readable = False
    mj = read_json(os.path.join(d, ".mcp.json"))
    if mj is not None and not isinstance(mj, dict):
        out.append({"name": UNKNOWN, "scope": "project", "approved": UNKNOWN})
    for name in _server_names(mj):
        if name not in lists["disabledMcpjsonServers"]:
            ok = lists["all"] or name in lists["enabledMcpjsonServers"]
            add([name], "project", True if ok else None if readable else UNKNOWN)
    if isinstance(cj, dict):
        add(_server_names({"mcpServers": cj.get("mcpServers") or {}}), "user")
    return out


def disabled_mcp_servers(dir):
    """Set of ~/.claude.json projects[dir].disabledMcpServers (this folder only), or UNKNOWN."""
    cj = _read_json_memo(claude_json_path())
    if cj is not None and not isinstance(cj, dict):
        return UNKNOWN
    entry = _cj_project(cj, dir)
    if entry is None:
        return set()
    v = entry.get("disabledMcpServers", []) if isinstance(entry, dict) else None
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        return UNKNOWN
    return set(v)


def mcp_instruction_names(transcript_path):
    """Servers that sent instructions (mcp_instructions_delta names; never the text)."""
    names = set()
    try:
        for _, att in _attachments(transcript_path, "mcp_instructions_delta"):
            _delta(names, att)
    except OSError:
        return UNKNOWN
    return names


def mcp_tool_servers(transcript_path):
    """Server parts of the "mcp__<server>__<tool>" names in deferred_tools_delta records."""
    tools = set()
    try:
        for _, att in _attachments(transcript_path, "deferred_tools_delta"):
            _delta(tools, att, prefix="mcp__")
    except OSError:
        return UNKNOWN
    return {t.split("__")[1] for t in tools if len(t.split("__")) >= 3}


def mcp_tool_prefix(name):
    """The server part of an MCP tool name for server name (see mcp_tool_servers)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


# A tool call in an assistant record, as the API writes it (a quoted copy
# inside a tool result or prompt is escaped, so it never matches). Groups:
# id, tool name.
_TOOL_USE = re.compile(rb'"type": ?"tool_use", ?"id": ?"([^"\\]{1,200})", ?'
                       rb'"name": ?"(Skill|Agent|Task|mcp__[^"\\]{1,300})"')
# The input key naming what a Skill / Agent call ran, after the name on the same line.
_USE_INPUT = {b"Skill": re.compile(rb'"skill": ?"([^"\\]{1,300})"'),
              b"Agent": re.compile(rb'"subagent_type": ?"([^"\\]{1,300})"')}
_USE_INPUT[b"Task"] = _USE_INPUT[b"Agent"]
_COMMAND_NEEDLE = b"<command-name>/"
_COMMAND_RE = re.compile(r"<command-name>/([^<\s]{1,300})</command-name>")


def _bump(counts, name, n=1):
    counts[name] = counts.get(name, 0) + n


def _file_uses(path, key=None):
    """{"skills", "mcp", "agents"} counts of one transcript file (raises OSError)."""
    key = key or _stat_key(path)
    if key is None:
        raise OSError("cannot stat %s" % path)
    hit = _uses_memo.get(key[0])
    if hit is not None and hit[0] == key[1:]:
        return hit[1]
    out = {"skills": {}, "mcp": {}, "agents": {}}
    ids = set()
    with _open_transcript(path) as f:
        size = os.fstat(f.fileno()).st_size
        data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) if size else b""
        try:
            for m in _TOOL_USE.finditer(data):
                if m.group(1) in ids:
                    continue    # the same call written again (progress records)
                ids.add(m.group(1))
                name = m.group(2)
                if name.startswith(b"mcp__"):
                    parts = name.decode("utf-8", "replace").split("__")
                    if len(parts) >= 3 and parts[1]:
                        _bump(out["mcp"], parts[1])
                    continue
                end = data.find(b"\n", m.end())
                hit = _USE_INPUT[name].search(data, m.end(), end if end >= 0 else len(data))
                if hit is not None:
                    _bump(out["skills" if name == b"Skill" else "agents"],
                          hit.group(1).decode("utf-8", "replace").lstrip("/"))
            # Skills the user ran as /name: a slash command's user record.
            seen, at = set(), data.find(_COMMAND_NEEDLE)
            while at >= 0:
                start = data.rfind(b"\n", 0, at) + 1
                end = data.find(b"\n", at)
                end = len(data) if end < 0 else end
                if start not in seen:
                    seen.add(start)
                    for n in _slash_commands(data[start:end]):
                        _bump(out["skills"], n)
                at = data.find(_COMMAND_NEEDLE, end)
        finally:
            if isinstance(data, mmap.mmap):
                data.close()
    _uses_memo[key[0]] = (key[1:], out)
    return out


def sum_uses(total, more):
    """Add the counts of more (a tool_uses dict) into total, in place."""
    for k in ("skills", "mcp", "agents"):
        t = total.setdefault(k, {})
        for name, n in (more.get(k) or {}).items():
            _bump(t, name, n)
    return total


def _slash_commands(line):
    """Command names of a main-chain user record that is a slash command, else []."""
    rec = _loads(line) if _PRIVATE_NEEDLE not in line else None
    if not rec or rec.get("type") != "user" or rec.get("isSidechain"):
        return []
    msg = rec.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    texts = [content] if isinstance(content, str) else [
        b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"] \
        if isinstance(content, list) else []
    out = []
    for t in texts:
        if isinstance(t, str) and re.match(r"\s*<command-(?:message|name)>", t):
            out += _COMMAND_RE.findall(t[:4096])[:1]
    return out


def tool_uses(transcript_path, key=None):
    """{"skills", "mcp", "agents": {name: uses}} of a session and its subagents, or UNKNOWN.
    Skill calls and /name commands, mcp__ calls, Agent / Task calls; each call id once."""
    try:
        out = _file_uses(transcript_path, key)
    except (OSError, TypeError, ValueError):
        return UNKNOWN
    sub = os.path.join(os.path.splitext(transcript_path)[0], "subagents")
    extra = dir_transcript_stats(sub) if os.path.isdir(sub) else []
    if not extra:
        return out
    total = {k: dict(v) for k, v in out.items()}
    for k in extra:
        try:
            sum_uses(total, _file_uses(k[0], k))
        except (OSError, TypeError, ValueError):
            continue
    return total


def mcp_always_load(dir):
    """Names of the MCP servers configured for dir with "alwaysLoad": true."""
    d = os.path.abspath(dir)
    cj = _read_json_memo(claude_json_path())
    proj = _cj_project(cj, d)
    mj = _read_json_memo(os.path.join(d, ".mcp.json"))
    configs = [cj.get("mcpServers") if isinstance(cj, dict) else None,
               proj.get("mcpServers") if isinstance(proj, dict) else None,
               (mj.get("mcpServers") if isinstance(mj.get("mcpServers"), dict) else mj)
               if isinstance(mj, dict) else None]
    return {k for c in configs if isinstance(c, dict) for k, v in c.items()
            if isinstance(k, str) and isinstance(v, dict) and v.get("alwaysLoad") is True}


def _def_size(value):
    return len(json.dumps(value, sort_keys=True, default=str))


def _retracted(att):
    """mcp tool names a deferred_tools_delta takes away."""
    out = set()
    for x in att.get("retractedTools") or []:
        n = x.get("name") if isinstance(x, dict) else x
        if isinstance(n, str) and n.startswith("mcp__"):
            out.add(n)
    rem = att.get("removedNames")
    out |= {n for n in rem if isinstance(n, str) and n.startswith("mcp__")} \
        if isinstance(rem, list) else set()
    return out


def session_mcp_tools(transcript_path):
    """{"recorded", "start": {mcp tool: definition length | None}, "deferred", "servers"}.
    start: the last prompt_snapshot plus deferred tools surfaced at the start (2.1.340)."""
    snap, added, surfaced, servers = None, set(), {}, {}
    recorded = False
    try:
        for _, att in _attachments(transcript_path, "prompt_snapshot", "deferred_tools_delta"):
            if att.get("type") == "deferred_tools_delta":
                recorded = True
                _delta(added, att, prefix="mcp__")
                names, defs = att.get("surfacedNames"), att.get("surfacedDefinitions")
                sizes = {x["name"]: _def_size(x.get("definition"))
                         for x in (defs if isinstance(defs, list) else [])
                         if isinstance(x, dict) and isinstance(x.get("name"), str)}
                for n in names if isinstance(names, list) else []:
                    if isinstance(n, str) and n.startswith("mcp__"):
                        surfaced[n] = sizes.get(n)
                # Tools taken away later (a server turned off: 2.1.339 lists the
                # loaded ones in retractedTools, the deferred ones in removedNames).
                gone = _retracted(att)
                for d in (snap, surfaced):
                    for n in gone & set(d or ()):
                        del d[n]
                continue
            tools = att.get("tools")
            if not isinstance(tools, list):
                continue
            recorded = True
            mcp = {}
            for t in tools:
                name = t.get("name") if isinstance(t, dict) else None
                if not isinstance(name, str) or not name.startswith("mcp__"):
                    continue
                # "schema" is what is sent; the record repeats its description
                # outside it (2.1.339), so measuring the whole record counts it twice.
                sent = t.get("schema")
                mcp[name] = _def_size(sent if isinstance(sent, dict) else
                                      {k: v for k, v in t.items() if k != "name"})
                if isinstance(t.get("server"), str) and len(name.split("__")) >= 3:
                    servers[name.split("__")[1]] = t["server"]
            if tools:
                snap = mcp
    except OSError:
        return UNKNOWN
    start = dict(snap or {})
    for n, size in surfaced.items():
        start.setdefault(n, size)
    return {"recorded": recorded, "start": start,
            "deferred": {n for n in added if n not in start}, "servers": servers}


# ---------------------------------------------------------------- session context

CONTEXT_KINDS = ("CLAUDE.md", "skills", "MCP", "agents")


def _chars(v):
    return len(v) if isinstance(v, str) else UNKNOWN


def _sum_chars(values):
    values = list(values)
    return UNKNOWN if any(v is UNKNOWN for v in values) else sum(values)


def _plural(n, word, many=None):
    """'1 word', '2 words' (or '2 <many>')."""
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


def _named_chars(d, att, names_key, texts_key, removed_key):
    """Remove att[removed_key] from {name: chars} d, then add zip(att[names], att[texts])."""
    removed = att.get(removed_key)
    for name in removed if isinstance(removed, list) else []:
        if isinstance(name, str):
            d.pop(name, None)
    names, texts = att.get(names_key), att.get(texts_key)
    if isinstance(names, list) and isinstance(texts, list):
        d.update((n, _chars(t)) for n, t in zip(names, texts) if isinstance(n, str))


def context_parts(transcript_path):
    """[{"kind", "source", "chars"}] of what a session put into its context at the start (sizes only)."""
    md, skills, mcp, agents = None, None, {}, None
    try:
        for _, att in _attachments(transcript_path, "instructions", "skill_listing",
                                   "mcp_instructions_delta", "agent_listing_delta"):
            kind = att["type"]
            if kind == "instructions":
                files = att.get("files")
                md = [(x["path"] if isinstance(x.get("path"), str) else UNKNOWN,
                       _chars(x.get("content")))
                      for x in (files if isinstance(files, list) else []) if isinstance(x, dict)]
            elif kind == "skill_listing":
                names = att.get("names")
                part = [_chars(att.get("content")),
                        len(names) if isinstance(names, list) else UNKNOWN]
                skills = part if att.get("isInitial") is True or skills is None else [
                    _sum_chars([a, b]) for a, b in zip(skills, part)]
            elif kind == "mcp_instructions_delta":
                _named_chars(mcp, att, "addedNames", "addedBlocks", "removedNames")
            else:
                if att.get("isInitial") is True or agents is None:
                    agents = {}
                _named_chars(agents, att, "addedTypes", "addedLines", "removedTypes")
    except OSError:
        return UNKNOWN
    out = [{"kind": "CLAUDE.md", "source": p, "chars": c} for p, c in md or []]
    if skills is not None:
        n = skills[1]
        entries = "unknown entries" if n is UNKNOWN else _plural(n, "entry", "entries")
        out.append({"kind": "skills", "source": "skill listing (%s)" % entries,
                    "chars": skills[0]})
    for kind, d, word in (("MCP", mcp, "instruction block"), ("agents", agents, "agent type")):
        if d:
            out.append({"kind": kind, "source": _plural(len(d), word),
                        "chars": _sum_chars(d.values())})
    return out


def text_chars(path):
    """Length of a text file as an "instructions" record has it (trimmed), or UNKNOWN."""
    text = _read_text(path) if isinstance(path, str) else None
    return UNKNOWN if text is None else len(text.strip())


# ---------------------------------------------------------------- hook injections

# What hooks put into the context (2.1.34x): additionalContext is a
# "hook_additional_context" attachment {hookName, hookEvent, hookKinds,
# content: [str]}; plain output of a SessionStart hook is the "content" of
# its "hook_success" record. After a compaction ("compact_boundary") the
# SessionStart hooks run and inject again.

def _hook_owner(kinds):
    """The plugin id in a hookKinds list ("<Kind> <name>@<marketplace>"), or None."""
    for k in kinds if isinstance(kinds, list) else []:
        last = k.rsplit(" ", 1)[-1] if isinstance(k, str) else ""
        if "@" in last:
            return last
    return None


def _main_records(path, *kinds):
    """_records of the main chain (subagents have their own context)."""
    return (r for r in _records(path, *kinds) if r.get("isSidechain") is not True)


def _system(rec, subtype):
    return rec.get("type") == "system" and rec.get("subtype") == subtype


def _scan_hooks(path):
    """(injections, run counts) of a transcript, in one pass."""
    items, segment, events, runs, seen = [], 0, {}, 0, set()
    for rec in _main_records(path, "hook_additional_context", "hook_success",
                             "compact_boundary", "stop_hook_summary"):
        if _system(rec, "compact_boundary"):
            segment += 1
            continue
        if _system(rec, "stop_hook_summary"):
            _bump(events, "Stop")
            runs += _int(rec.get("hookCount"), 0)
            continue
        att = rec.get("attachment")
        kind = att.get("type") if isinstance(att, dict) else None
        if kind not in ("hook_success", "hook_additional_context"):
            continue
        content, command = att.get("content"), None
        if kind == "hook_success":
            chars, command = _int(_chars(content), 0), _str_or_none(att.get("command"))
        else:
            chars = sum(len(t) for t in (content if isinstance(content, list) else [content])
                        if isinstance(t, str))
        if chars:
            items.append({"event": _str_or_none(att.get("hookEvent")),
                          "hook": _str_or_none(att.get("hookName")),
                          "owner": _hook_owner(att.get("hookKinds")),
                          "command": command, "chars": chars, "segment": segment})
        event = att.get("hookEvent")
        if isinstance(event, str) and event != "Stop":
            fired = (event, _str_or_none(att.get("toolUseID")))
            if fired[1] is None or fired not in seen:
                _bump(events, event)
                seen.add(fired)
            runs += kind == "hook_success"
    return ({"items": items, "compacts": segment},
            {"events": events, "runs": runs, "exact": {"Stop": True} if "Stop" in events else {}})


def hook_scan(transcript_path):
    """(injections, run counts) of a transcript, UNKNOWN each if unreadable.
    injections: {"items": [{"event", "hook", "owner", "command", "chars", "segment"}],
    "compacts"}, what hooks added to the context by size; run counts: {"events":
    {event: firings}, "runs", "exact"} (a lower bound but Stop)."""
    return _memo_by_stat("hooks", transcript_path, _scan_hooks, (UNKNOWN, UNKNOWN))


def context_now(transcript_path):
    """{"tokens", "at", "compacted"} of the context at the last reply (or a later compaction)."""
    conv = conversation(transcript_path)
    if conv is UNKNOWN:
        return UNKNOWN
    turns = conv["turns"]
    last = {"tokens": turns[-1]["tokens"], "at": turns[-1]["at"], "compacted": False} \
        if turns else None
    for c in conv["compacts"]:
        if c["after_turn"] >= len(turns) and (last is not None or c["post"] is not None):
            last = {"tokens": c["post"], "at": c["at"], "compacted": True}
    return last


# ---------------------------------------------------------------- conversation

# A session's conversation by size: one turn per main-chain assistant reply
# (its records share message.id; context = input + cache read + cache
# creation tokens), the compactions and each tool result's length. Only
# names, numbers and a short target label of each tool call are kept, never
# message or tool-result text.
_CONV_NEEDLES = (b'"assistant"', b'"user"', b'"compact_boundary"')
# API-layer records hold the messages again (up to 1 MB each): skipped unparsed.
_CONV_SKIP = (b'{"type":"api-request', b'{"type":"progress"', b'{"type":"file-history')
# Control characters and invisible format / bidi controls that could reorder
# or hide what a label shows.
_CTRL_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u00a0\u00ad\u061c\u180e\u2000-\u200f"
                         "\u2028-\u202f\u205f-\u206f\ufeff\ufff9-\ufffb]")
TARGET_MAX = 24         # characters of a tool call's target label
# A Bash label keeps only the command name and a plain subcommand or script
# file name: never options, values, hosts or URLs (they may hold secrets).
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
_PREFIX_WORDS = {"sudo", "time", "nohup", "exec", "command", "builtin", "nice", "timeout"}


def _label(text, limit=TARGET_MAX):
    """text without control characters, at most limit characters."""
    text = _CTRL_CHARS.sub("", text).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _command_words(command):
    """What a shell command runs, safe to show: "git status", "python3 run.py", or ""."""
    parts = [p.strip() for p in re.split(r"&&|\|\||;|\||\n", command) if p.strip()]
    # "cd <dir> && make" is about make
    words = next((p for p in parts if p.split()[0] != "cd"), parts[0] if parts else "").split()
    while words and (words[0] in _PREFIX_WORDS or
                     words[0].replace(".", "").replace("s", "").isdigit() and len(words) > 1):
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


def _base_label(v):
    return _label(os.path.basename(v.rstrip("/")) or v) if isinstance(v, str) and v else ""


def tool_target(name, inp):
    """A short label of what a tool call worked on (file, command, host, agent, skill), else ""."""
    if not isinstance(inp, dict) or not isinstance(name, str):
        return ""
    for key in ("file_path", "notebook_path"):
        if isinstance(inp.get(key), str) and inp[key]:
            return _base_label(inp[key])
    if name == "Bash":
        v = inp.get("command")
        return _label(_command_words(v)) if isinstance(v, str) else ""
    if name in ("Grep", "Glob", "LS"):
        return _base_label(inp.get("path"))
    if name == "WebFetch":
        v = inp.get("url")
        m = re.match(r"^[a-z]+://([^/?#]*)", v) if isinstance(v, str) else None
        host = m.group(1).rsplit("@", 1)[-1].split(":", 1)[0] if m else ""
        return _label(host) if re.match(r"^[A-Za-z0-9.-]+$", host) else ""
    v = {"Task": inp.get("subagent_type"), "Agent": inp.get("subagent_type"),
         "Skill": inp.get("skill") or inp.get("command")}.get(name)
    return _label(v) if isinstance(v, str) else ""


def tool_short(name):
    """A tool's name as shown, an MCP tool without its prefix."""
    if not isinstance(name, str):
        return "?"
    if name.startswith("mcp__") and name.count("__") >= 2:
        return _label(name.split("__", 2)[2])
    return _label(name)


def tool_server(name):
    """The MCP server of an MCP tool's name as people know it ("Notion", "playwright"), else ""."""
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
    blocks = [b for b in (content if isinstance(content, list) else []) if isinstance(b, dict)]
    return (sum(len(b["text"]) for b in blocks
                if b.get("type") == "text" and isinstance(b.get("text"), str)),
            sum(b.get("type") == "image" for b in blocks))


def _user_kind(content):
    """"user message", "command", "notice" (a background task's) or None, by the leading tag."""
    if isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        texts = [b.get("text") for b in blocks if b.get("type") == "text"]
        if any(b.get("type") == "tool_result" for b in blocks):
            return None
        content = texts[0] if texts and isinstance(texts[0], str) else (
            "" if texts or any(b.get("type") == "image" for b in blocks) else None)
    if not isinstance(content, str):
        return None
    head = content.lstrip()[:40]
    if head.startswith(("<command-name>", "<command-message>")):
        return "command"
    if head.startswith(("<local-command-", "<bash-stdout>", "<bash-stderr>")):
        return None
    return "notice" if head.startswith("<task-notification>") else "user message"


class _Conv:
    """What conversation() collects, fed one record at a time."""

    def __init__(self):
        self.turns, self.compacts, self.results = [], [], []
        self.by_msg = {}      # message id -> turn dict
        self.calls = {}       # tool_use id -> (tool, target, turn number, server)
        self.asked = []       # what came from the user since the last reply
        self.sidechain = 0

    def feed(self, rec):
        if rec.get("isSidechain") is True:
            self.sidechain += 1
            return
        kind, msg = rec.get("type"), rec.get("message")
        if _system(rec, "compact_boundary"):
            meta = rec.get("compactMetadata")
            meta = meta if isinstance(meta, dict) else {}
            kept = meta.get("preservedMessages")
            kept = kept.get("allUuids") or kept.get("uuids") if isinstance(kept, dict) \
                else None
            self.compacts.append({
                "at": _str_or_none(rec.get("timestamp")), "pre": _int(meta.get("preTokens")),
                "post": _int(meta.get("postTokens")),
                "trigger": meta.get("trigger") if meta.get("trigger") in ("auto", "manual")
                else None, "after_turn": len(self.turns),
                "kept": [u for u in kept if isinstance(u, str)] if isinstance(kept, list)
                else []})
        elif not isinstance(msg, dict):
            return
        elif kind == "assistant":
            self._reply(rec, msg)
        elif kind == "user" and rec.get("isMeta") is not True \
                and rec.get("isCompactSummary") is not True:
            self._user(rec, msg.get("content"))

    def _reply(self, rec, msg):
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
        content = msg.get("content")
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                name = b.get("name") if isinstance(b.get("name"), str) else "?"
                call = {"tool": tool_short(name), "target": tool_target(name, b.get("input")),
                        "server": tool_server(name)}
                turn["tools"].append(call)
                if isinstance(b.get("id"), str):
                    self.calls[b["id"]] = (call["tool"], call["target"], turn["n"],
                                           call["server"])

    def _user(self, rec, content):
        found = False
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                found = True
                chars, images = _result_size(b.get("content"))
                tool, target, n, server = self.calls.get(b.get("tool_use_id"),
                                                         ("?", "", None, ""))
                self.results.append({"tool": tool, "target": target, "server": server,
                                     "chars": chars, "images": images, "turn": n,
                                     "segment": len(self.compacts),
                                     "uuid": _str_or_none(rec.get("uuid"))})
        what = None if found else _user_kind(content)
        if what:
            self.asked.append(what)

    def result(self):
        return {"turns": [dict(t, tools=list(t["tools"])) for t in self.turns],
                "compacts": [dict(c) for c in self.compacts],
                "results": [dict(r) for r in self.results], "sidechain": self.sidechain}


def _conv_line(state, start, line):
    if not line.startswith(_CONV_SKIP) and _PRIVATE_NEEDLE not in line \
            and any(n in line for n in _CONV_NEEDLES):
        rec = _loads(line)
        if rec is not None:
            state.feed(rec)


def conversation(transcript_path):
    """A session's conversation by size: {"turns", "compacts", "results", "sidechain"}.
    Names, numbers and short labels only (see model.py); UNKNOWN if unreadable."""
    if _stat_key(transcript_path) is None:
        return UNKNOWN
    try:
        with _path_lock(transcript_path):   # the memo's _Conv is fed in place
            return _read_on(_conv_memo, transcript_path, _Conv, _conv_line).result()
    except OSError:
        return UNKNOWN


# ---------------------------------------------------------------- disk usage

DIR_SIZE_LIMIT = 10.0   # seconds dir_size may spend on one path


def dir_size(path, limit_s=DIR_SIZE_LIMIT):
    """Apparent bytes of the regular files under path (no symlinks followed), 0 if missing.
    UNKNOWN if unreadable or slower than limit_s: a partial sum would look real."""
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
        try:
            with os.scandir(todo.pop()) as it:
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
    """Live pids named by the files of a .in_use/ dir; set() if absent, UNKNOWN if unreadable."""
    names = _ls(in_use_dir, (), UNKNOWN, FileNotFoundError)
    if names is UNKNOWN:
        return UNKNOWN
    live = set()
    for n in names:
        if not n.isdigit() or not 0 < int(n) < 1 << 31:
            continue
        try:
            os.kill(int(n), 0)
        except PermissionError:
            pass
        except OSError:
            continue
        live.add(int(n))
    return live


def plugin_marks(pid, proc_start):
    """{plugin copy folder: mtime of its .in_use/<pid> mark} for process pid that
    started at proc_start (field 22 of /proc/<pid>/stat, as text). Claude Code
    writes such a mark in every copy a process loads, each time it loads its plugins
    (at the start, and again after a background update), so a copy's newest mark
    tells which copy the process runs now; a mark of another process with the same
    pid has another procStart. {} when there is none or it cannot be read (an
    internal format: anything unexpected counts as no mark)."""
    if not _is_int(pid) or not isinstance(proc_start, str) or not proc_start:
        return {}
    top = glob.escape(os.path.join(claude_dir(), "plugins"))
    out = {}
    for pat in (("cache", "*", "*", "*"), ("synced", "*", "*")):
        for mark in glob.glob(os.path.join(top, *pat, ".in_use", str(pid))):
            data = read_json(mark)
            if not isinstance(data, dict) or str(data.get("procStart")) != proc_start:
                continue
            try:
                out[os.path.dirname(os.path.dirname(mark))] = os.stat(mark).st_mtime
            except OSError:
                pass
    return out


# ---------------------------------------------------------------- versions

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
    """Sorted [(key, name, path)] of the Claude Code executables in versions_dir()."""
    d = versions_dir()
    return sorted((_version_key(n), n, os.path.join(d, n)) for n in _ls(d)
                  if _version_key(n) and _SAFE_VERSION.match(n)
                  and os.path.isfile(os.path.join(d, n)))


def current_version():
    """The version a new session would run: the newest installed, else the PATH claude's."""
    have = _installed_versions()
    if have:
        return have[-1][1]
    exe, ver = claude_executable(None)
    return ver if exe else UNKNOWN


def version_older(version, than):
    """True when version is a lower x.y.z than than (False when either is unreadable)."""
    a, b = _version_key(version), _version_key(than)
    return a is not None and b is not None and a < b


def transcript_project_dir(transcript):
    """The directory a transcript belongs to (recorded cwd, else decoded name), or None."""
    folder = os.path.dirname(transcript)
    enc = os.path.basename(folder)
    if enc == encode_path(home()):
        return home()
    return _transcript_cwd(folder, enc) or _decode_fs(enc)


def claude_executable(version=None):
    """(path, version) of versions/<version>, else the nearest installed, else PATH's claude."""
    if isinstance(version, str) and _SAFE_VERSION.match(version):
        p = os.path.join(versions_dir(), version)
        if os.path.isfile(p):
            return p, version
        want, have = _version_key(version), _installed_versions()
        if want and have:
            _, n, p = next((h for h in have if h[0] >= want), have[-1])
            return p, n
    exe = shutil.which(claude_bin())
    if not exe:
        return None, UNKNOWN
    exe = os.path.realpath(exe)
    name = os.path.basename(exe)
    in_versions = os.path.basename(os.path.dirname(exe)) == "versions"
    return exe, name if in_versions and _SAFE_VERSION.match(name) else UNKNOWN


# ---------------------------------------------------------------- bundled skills

def _js_forms(text):
    """Byte forms of a string literal in the bundle: UTF-8, \\uXXXX-escaped, ' escaped."""
    esc = "".join(c if ord(c) < 128 else "\\u%04x" % ord(c) for c in text)
    return {text.encode("utf-8"), esc.encode("ascii"),
            text.replace("'", "\\'").encode("utf-8")}


def _entry_key(name, desc):
    return "%s\t%s" % (name, (desc or "").strip()[:DESC_PREFIX])


DESC_ALONE_MIN = 32   # a description prefix this long proves the skill by itself
BUNDLED_SCHEMA = 4    # bump when _scan's rules change: older cached results are rescanned

# Printable ASCII bytes, rarest first in a 2.1.337 executable; picks each
# needle's anchor byte (a poor order is slower, never wrong).
_RARE_BYTES = (b"YQZ~+*^'%qVXW7z5>6G\\?OJ#N[F2`BR3S|&KPC<8]Ux{@_yTw:v-jg941}k0Mb"
               b"!;=D$Em,)/(hp.dc\"IflAaLiusrnoet H")
_RARE_RANK = {b: i for i, b in enumerate(_RARE_BYTES)}
_RARE_RANK[0] = 999   # NUL is very common


def _anchored(needles):
    """(regex, {anchor byte: [(offset, needle)]}) for a fast _scan.
    Each needle is anchored at its rarest byte with the rest in a lookahead (a plain
    alternation is slow); the caller checks the bytes before the anchor."""
    groups = {}
    for k in needles:
        i = min(range(max(1, len(k) - 3)),
                key=lambda j: (_RARE_RANK.get(k[j], len(_RARE_BYTES)), j))
        groups.setdefault(k[i], []).append((i, k))
    alts = []
    for b in sorted(groups):
        tails = sorted({k[i + 1:] for i, k in groups[b]}, key=len, reverse=True)
        alts.append(re.escape(bytes([b])) + b"(?=" + b"|".join(re.escape(t) for t in tails) + b")")
    return re.compile(b"|".join(alts)), groups


def _scan_pairs(exe, pairs):
    """{(name, description): "desc" | "name" | None} by one regex pass over exe.
    desc: quoted name and description prefix, or bare name right before the prefix, or
    a long prefix alone; name: the quoted name or a short prefix alone."""
    pairs = list(dict.fromkeys(pairs))
    if not pairs:
        return {}
    needles = {}   # bytes -> [(kind, (name, description))]
    long_desc = set()
    for key in pairs:
        name, desc = key
        found = [((q + name + q).encode(), "name") for q in ('"', "'", "`")]
        prefix = (desc or "").strip()[:DESC_PREFIX]
        if len(prefix) >= 16:
            if len(prefix) >= DESC_ALONE_MIN:
                long_desc.add(key)
            # 2.1.339+ stores strings with a non-Latin-1 character as UTF-16LE.
            for form, bare in [(f, name.encode()) for f in _js_forms(prefix)] + [
                    (prefix.encode("utf-16-le"), name.encode("utf-16-le"))]:
                found += [(form, "desc"), (bare + form, "adjacent")]
        for needle, kind in found:
            needles.setdefault(needle, []).append((kind, key))
    found = {key: set() for key in pairs}
    pat, groups = _anchored(needles)
    with open(exe, "rb") as fh:
        if os.fstat(fh.fileno()).st_size == 0:
            return {key: None for key in pairs}
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
            # In SCAN_CHUNK pieces (one regex call holds the GIL and would
            # freeze the TUI); the lookahead may read past a piece's end.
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


def bundled_evidence(exe, entries):
    """{bare name: "desc" | "name" | None} for {name: description}, cached; UNKNOWN if unreadable."""
    entries = {n: d for n, d in entries.items() if isinstance(n, str) and _BARE_NAME.match(n)}
    if not entries:
        return {}
    got = bundled_evidence_pairs(exe, entries.items())
    if not isinstance(got, dict):
        return UNKNOWN
    return {n: got.get(_entry_key(n, d)) for n, d in entries.items()}


def bundled_evidence_pairs(exe, pairs):
    """{_entry_key(name, description): evidence} for (bare name, description) pairs."""
    pairs = [(n, d or "") for n, d in pairs if isinstance(n, str) and _BARE_NAME.match(n)]
    if not pairs:
        return {}
    # Serialised: a background prefetch and a caller must not both scan the
    # same executable; the second finds the results cached.
    with _bundled_lock:
        try:
            st = os.stat(exe)
            stamp = _bundled_stamp(exe, st)
            path = os.path.join(cache_dir(), "bundled",
                                hashlib.sha1(stamp.encode()).hexdigest() + ".json")
        except (OSError, TypeError, ValueError):
            return UNKNOWN
        known = _bundled_memo.get(path)
        if known is None:
            data = read_json(path)
            ok = isinstance(data, dict) and data.get("stamp") == stamp \
                and isinstance(data.get("results"), dict)
            # Only well-formed entries: a damaged cache must not crash cck.
            known = _bundled_memo[path] = {
                k: v for k, v in data["results"].items()
                if isinstance(k, str) and v in ("desc", "name", None)} if ok else {}
        keys = {}
        for n, d in pairs:
            keys.setdefault(_entry_key(n, d), (n, d))   # same key: same needles
        missing = [nd for k, nd in keys.items() if k not in known]
        if missing:
            try:
                got = _scan_pairs(exe, missing)
            except (OSError, ValueError, re.error):
                return UNKNOWN
            known.update((_entry_key(*nd), ev) for nd, ev in got.items())
            _write_cache(path, json.dumps({"stamp": stamp, "exe": exe, "size": st.st_size,
                                           "mtime_ns": st.st_mtime_ns, "results": known},
                                          indent=1, sort_keys=True))
        return {k: known.get(k) for k in keys}


def bundled_elsewhere(names, exe=None):
    """{name: (version, evidence)} from the cached results of other executables (no scan).
    The newest version wins, "desc" before "name"."""
    want = {n for n in names if isinstance(n, str) and _BARE_NAME.match(n)}
    folder = os.path.join(cache_dir(), "bundled")
    try:
        files = sorted(os.listdir(folder)) if want else []
    except (OSError, TypeError):
        return {}
    skip = os.path.realpath(exe) if isinstance(exe, str) and exe else None
    best = {}
    for f in files:
        data = read_json(os.path.join(folder, f)) if f.endswith(".json") else None
        if not isinstance(data, dict) or not isinstance(data.get("results"), dict):
            continue
        path, stamp = data.get("exe"), data.get("stamp")
        if not isinstance(path, str) or not isinstance(stamp, str) \
                or not stamp.startswith("v%d|" % BUNDLED_SCHEMA) \
                or (skip is not None and os.path.realpath(path) == skip):
            continue
        ver = os.path.basename(path)
        ver = ver if _SAFE_VERSION.match(ver) else UNKNOWN
        for key, ev in data["results"].items():
            n = key.split("\t", 1)[0] if isinstance(key, str) else None
            if ev not in ("desc", "name") or n not in want:
                continue
            rank = (ev == "desc", _version_key(ver) or ())
            if n not in best or rank > best[n][0]:
                best[n] = (rank, ver, ev)
    return {n: (v, ev) for n, (_, v, ev) in best.items()}


# ---------------------------------------------------------------- context at start

# Claude Code's own /context in a project directory: what a new session
# there would hold at the start, in tokens (no model call, no session saved).
# Claude Code creates an empty ~/.claude/projects/<dir>/memory: context_start
# removes what it made if still empty. All hooks are off: "claude -p" never
# asks whether to trust a folder, so a project's hooks would otherwise run.
CONTEXT_NO_HOOKS = '{"disableAllHooks": true}'
CONTEXT_START_ARGS = ["-p", "--no-session-persistence", "--output-format", "stream-json",
                      "--verbose", "--settings", CONTEXT_NO_HOOKS, "/context"]
CONTEXT_TIMEOUT = 60.0
CONTEXT_CACHE_VERSION = 3   # 2: measured with hooks off; 3: the repository's settings
CONTEXT_STOP_WAIT = 3.0     # finish_context: how long claude may take to exit
# Project settings Claude Code would ask to trust (.mcp.json also counts in
# the folders above: context_trust).
CONTEXT_PROJECT_FILES = (".mcp.json", os.path.join(".claude", "settings.json"),
                         os.path.join(".claude", "settings.local.json"))
_context_locks = {}     # dir -> Lock: one /context run per directory at a time
_context_locks_lock = threading.Lock()
# /context runs not yet cleaned up: id -> _context_dirs() before the run, for
# finish_context when the UI quits without waiting for the loading threads.
_context_pending = {}
_context_pending_lock = threading.Lock()

_TOKEN_RE = re.compile(r"^(?:~\s*|<\s*)?(\d+(?:\.\d+)?)\s*([kKmM]?)$")
_SOURCE_WORD = {"usersettings": "user", "user": "user", "projectsettings": "project",
                "project": "project", "localsettings": "local", "local": "local",
                "plugin": "plugin", "syncedskills": "synced", "claude.ai sync": "synced",
                "built-in": "built-in", "builtin": "built-in", "bundled": "built-in",
                "policysettings": "policy", "managed": "policy"}


def _context_tokens(text):
    """'151', '1.4k', '~120', '< 20' (an upper bound), '1.2M' as an int; else UNKNOWN."""
    m = _TOKEN_RE.match(text.strip()) if isinstance(text, str) else None
    if not m:
        return UNKNOWN
    return round(float(m.group(1)) * {"": 1, "k": 1000, "m": 1000000}[m.group(2).lower()])


def _source_word(text):
    """A /context source as one word: user, project, local, plugin, synced, built-in, policy."""
    t = text.strip().lower() if isinstance(text, str) else ""
    return "plugin" if t.startswith("plugin") else _SOURCE_WORD.get(t, t or UNKNOWN.json)


def _category_kind(name):
    if name.endswith("(deferred)"):
        return "deferred"
    return {"Free space": "free", "Autocompact buffer": "buffer"}.get(name, "used")


def _md_tables(text):
    """{heading above the table: [row dicts keyed by lower-case header]} of markdown tables."""
    tables, title, cur = {}, None, None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            title, cur = s.lstrip("#").strip(), None
        elif not (s.startswith("|") and s.endswith("|") and len(s) > 1):
            cur = None
        else:
            cells = [c.strip() for c in s[1:-1].split("|")]
            if cur is None:
                cur = tables.setdefault(title, {"head": [c.lower() for c in cells], "rows": []})
            elif len(cells) == len(cur["head"]) and \
                    not all(re.match(r"^:?-+:?$", c) for c in cells):
                cur["rows"].append(dict(zip(cur["head"], cells)))
    return {t: v["rows"] for t, v in tables.items()}


def parse_context_markdown(text):
    """The markdown /context prints, as parse_context_output's dict (rounded: not exact)."""
    m = re.search(r"\*\*Tokens:\*\*\s*([^/\n]+?)\s*/\s*([^\s(]+)", text) \
        if isinstance(text, str) else None
    if not m:
        return UNKNOWN
    model = re.search(r"\*\*Model:\*\*\s*(\S+)", text)
    tables = _md_tables(text)

    def rows(title, **cols):
        """Rows of a table in context_usage's shape (an empty cell is missing)."""
        return [dict({k: r.get(c) or None for k, c in cols.items()},
                     tokens=_context_tokens(r.get("tokens"))) for r in tables.get(title, [])]
    skills = rows("Skills", name="skill", source="source")
    for s in skills:
        pm = re.match(r"^Plugin \((.+)\)$", (s["source"] or "").strip())
        s["plugin_name"] = pm.group(1) if pm else None
    return _from_usage({
        "total_tokens": _context_tokens(m.group(1)), "raw_max_tokens": _context_tokens(m.group(2)),
        "model": model.group(1) if model else None, "categories": rows("Estimated usage by category", name="category"),
        "mcp_tools": rows("MCP Tools", name="tool", server_name="server"),
        "agents": rows("Custom Agents", agent_type="agent type", source="source"),
        "skills": skills,
        "memory_files": [{"path": next(iter(r.values()), "") or None,
                          "tokens": _context_tokens(r.get("tokens"))}
                         for t, trows in tables.items() if t and "memory" in t.lower()
                         for r in trows]}, exact=False)


def _from_usage(u, exact=True):
    """The context_usage object of the stream-json output, as parse_context_output's dict."""
    def count(v):
        return v if _is_int(v) and v >= 0 else UNKNOWN

    def items(key):
        v = u.get(key)
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []

    def ok(x, *keys):
        return all(isinstance(x.get(k), str) for k in keys) and count(x.get("tokens")) \
            is not UNKNOWN
    total, mx, cats = count(u.get("total_tokens")), count(u.get("raw_max_tokens")), \
        u.get("categories")
    if total is UNKNOWN or mx is UNKNOWN or not isinstance(cats, list) or not cats \
            or not all(isinstance(c, dict) and ok(c, "name") for c in cats):
        return UNKNOWN
    data = {"exact": exact, "model": _str_or_none(u.get("model")), "total": total, "max": mx,
            "categories": [{"name": c["name"], "tokens": c["tokens"], "kind": c.get("kind")
                            if c.get("kind") in ("used", "deferred", "free", "buffer")
                            else _category_kind(c["name"])} for c in cats],
            "tools": [], "agents": [], "skills": [], "memory_files": [], "servers": None,
            "skipped": 0}
    for key, need, make in (
            ("mcp_tools", ("name", "server_name"), lambda x: {
                "name": x["name"], "server": x["server_name"], "tokens": x["tokens"]}),
            ("agents", ("agent_type",), lambda x: {
                "name": x["agent_type"], "source": _source_word(x.get("source")),
                "tokens": x["tokens"]}),
            ("skills", ("name",), lambda x: {
                "name": x["name"], "source": _source_word(x.get("source")),
                "plugin": _str_or_none(x.get("plugin_name")), "tokens": x["tokens"]})):
        for x in items(key):
            if ok(x, *need):
                data["tools" if key == "mcp_tools" else key].append(make(x))
            else:
                data["skipped"] += 1
    for x in items("memory_files"):   # unreadable ones are not counted as skipped
        name = x.get("path") if isinstance(x.get("path"), str) else x.get("name")
        if isinstance(name, str) and count(x.get("tokens")) is not UNKNOWN:
            data["memory_files"].append(dict({"name": name, "tokens": x["tokens"]}, **(
                {"type": x["type"]} if isinstance(x.get("type"), str) else {})))
    return data


def parse_context_output(text):
    """Parse "claude -p /context" output (stream-json or markdown); UNKNOWN if unusable.
    Keys: exact, model, total, max, categories, tools, agents, skills, memory_files, servers,
    skipped (see model.py). Hook records are never read."""
    if not isinstance(text, str) or not text.strip():
        return UNKNOWN
    servers = usage = result = None
    records = 0
    for line in text.splitlines():
        rec = _loads(line) if line.strip().startswith("{") else None
        if rec is None:
            continue
        records += 1
        kind = rec.get("type")
        if _system(rec, "init") and isinstance(rec.get("mcp_servers"), list):
            servers = [{"name": s["name"], "status": s.get("status")
                        if isinstance(s.get("status"), str) else UNKNOWN.json}
                       for s in rec["mcp_servers"]
                       if isinstance(s, dict) and isinstance(s.get("name"), str)]
        elif kind == "assistant" and isinstance(rec.get("context_usage"), dict):
            usage = rec["context_usage"]
        elif kind == "result" and isinstance(rec.get("result"), str):
            result = rec["result"]
    data = _from_usage(usage) if usage is not None else \
        parse_context_markdown(result if records else text)
    if data is not UNKNOWN and servers is not None:
        data["servers"] = servers
    return data


def _stamp(path, digest=False):
    """sha256 (digest) or [size, mtime_ns] of a file; None if missing."""
    try:
        if not digest:
            st = os.stat(path)
            return [st.st_size, st.st_mtime_ns]
        with open(path, "rb") as f:
            return hashlib.sha256(f.read(MAX_FILE_BYTES)).hexdigest()
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"


_CLAUDE_JSON_PROJECT_KEYS = ("mcpServers", "enabledMcpjsonServers", "disabledMcpjsonServers",
                             "disabledMcpServers", "enableAllProjectMcpServers")


def context_fingerprint(dir):
    """Hash of what /context in dir depends on (settings, MCP config, plugins, skill / agent /
    command dirs, CLAUDE.md files, the claude binary); r runs it again for anything else."""
    h = hashlib.sha256()

    def add(label, value):
        h.update(json.dumps([label, value], sort_keys=True, default=str).encode("utf-8"))
    c, p = claude_dir(), os.path.join(dir, ".claude")
    for f in (os.path.join(c, "settings.json"), os.path.join(p, "settings.json"),
              os.path.join(p, "settings.local.json"), os.path.join(dir, ".mcp.json"),
              os.path.join(c, "plugins", "installed_plugins.json"),
              root_local_settings(dir)):
        if f is not None:
            add(f, _stamp(f, True))
    # Only the MCP parts of ~/.claude.json: Claude Code rewrites the rest all the time.
    cj = _read_json_memo(claude_json_path())
    if isinstance(cj, dict):
        projects = cj.get("projects") if isinstance(cj.get("projects"), dict) else {}
        proj = [projects.get(k) for k in dict.fromkeys((dir, os.path.realpath(dir),
                                                        project_key(dir)))]
        add("claude.json", {"mcpServers": cj.get("mcpServers"), "projects": [
            {k: x.get(k) for k in _CLAUDE_JSON_PROJECT_KEYS} if isinstance(x, dict) else None
            for x in proj]})
    else:
        add("claude.json", str(cj))
    for f in ([os.path.join(c, n) for n in ("skills", "agents", "commands")]
              + [os.path.join(c, "plugins", "synced")]
              + [os.path.join(p, n) for n in ("skills", "agents", "commands")]
              + [os.path.join(c, "CLAUDE.md"), os.path.join(dir, "CLAUDE.md"),
                 os.path.join(p, "CLAUDE.md"), os.path.join(dir, "CLAUDE.local.md")]):
        add(f, _stamp(f))
    add("bin", [claude_bin(), _bin_stamp()])
    return h.hexdigest()


def _folder_chain(dir):
    """dir and every folder above it, as given and after realpath (each once, nearest first)."""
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
    """May cck run /context in dir? {"trusted_by", "settings", "auto"} ("claude -p" skips trust).
    auto when a folder up the real path was trusted, or no .mcp.json in or above dir and
    no .claude/settings*.json in dir (measured 2026-12-09, 2.1.340)."""
    cj = _read_json_memo(claude_json_path())
    projects = cj.get("projects") if isinstance(cj, dict) else None
    projects = projects if isinstance(projects, dict) else {}
    # Only along the real path: Claude Code asks again in a symlink's real folder.
    trusted_by = next((p for p in _folder_chain(os.path.realpath(dir))
                       if isinstance(projects.get(p), dict)
                       and projects[p].get("hasTrustDialogAccepted") is True), None)
    seen = {os.path.realpath(os.path.join(claude_dir(), "settings.json"))}
    settings = []
    here = {os.path.abspath(dir), os.path.realpath(dir)}
    for p in _folder_chain(dir):
        for name in CONTEXT_PROJECT_FILES if p in here else (".mcp.json",):
            f = os.path.join(p, name)
            if os.path.lexists(f) and os.path.realpath(f) not in seen:
                seen.add(os.path.realpath(f))
                settings.append(f)
    return {"trusted_by": trusted_by, "settings": settings,
            "auto": trusted_by is not None or not settings}


def _context_dirs(dir):
    """{path: existed before} of the transcript dir of dir (and its realpath) and its memory/."""
    out = {}
    for p in dict.fromkeys((dir, os.path.realpath(dir))):
        pdir = os.path.join(claude_dir(), "projects", encode_path(p))
        for q in (os.path.join(pdir, "memory"), pdir):
            out[q] = os.path.lexists(q)
    return out


def _context_cleanup(before):
    """Remove the new dirs of before, memory/ first, only when empty; never through a symlink."""
    for p in sorted(before, key=len, reverse=True):
        parent = os.path.dirname(p)
        if before[p] or os.path.islink(p) or not os.path.isdir(p) \
                or (parent in before and os.path.islink(parent)):
            continue
        try:
            os.rmdir(p)
        except OSError:
            pass   # not empty: a session started there meanwhile


def _run_context(dir, args=None):
    """Run /context (or another allowed /context form) in dir and clean up; parsed or UNKNOWN."""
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
    """After stop_running: wait up to CONTEXT_STOP_WAIT for claude to exit, then clean up
    the dirs of /context runs still in progress (no wait when there is none)."""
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


def context_args(model=None):
    """The /context command line, with --model when model is given (model_ok)."""
    if model is None:
        return list(CONTEXT_START_ARGS)
    i = CONTEXT_START_ARGS.index("--settings")
    return CONTEXT_START_ARGS[:i] + ["--model", model] + CONTEXT_START_ARGS[i:]


def context_start(dir, refresh=False, allow_untrusted=False, model=None):
    """/context for a new session in dir plus "measured_at" and "cached", cached per fingerprint
    and model (None: Claude Code's default). Runs claude on a cache miss or refresh, only if
    trusted or allow_untrusted (else NOT_TRUSTED); UNKNOWN (never cached) on failure."""
    if not isinstance(dir, str) or not os.path.isdir(dir) \
            or not (model is None or model_ok(model)):
        return UNKNOWN
    with _context_locks_lock:
        lock = _context_locks.setdefault((dir, model), threading.Lock())
    with lock:
        may_run = allow_untrusted or context_trust(dir)["auto"]
        fp = context_fingerprint(dir)
        key = (home(), claude_bin(), dir, fp, model)
        path = _dir_cache("context", dir if model is None else dir + "\0" + model)
        if not refresh or not may_run:
            if key in _context_memo:
                return _context_memo[key]
            cached = read_json(path)
            if isinstance(cached, dict) and cached.get("version") == CONTEXT_CACHE_VERSION \
                    and cached.get("dir") == dir and cached.get("fingerprint") == fp \
                    and cached.get("model_arg") == model and isinstance(cached.get("data"), dict):
                data = _context_memo[key] = dict(cached["data"], cached=True)
                return data
        if not may_run:
            return NOT_TRUSTED
        gen = _list_gen
        data = _run_context(dir) if model is None else _run_context(dir, context_args(model))
        if data is UNKNOWN:
            return UNKNOWN
        data["measured_at"] = datetime.datetime.now(datetime.timezone.utc).strftime(_ISO)
        data["cached"] = False
        if gen == _list_gen:
            _context_memo[key] = data
            _write_cache(path, json.dumps({"version": CONTEXT_CACHE_VERSION, "dir": dir,
                                           "fingerprint": fp, "model_arg": model,
                                           "data": data}, indent=1))
        return data
