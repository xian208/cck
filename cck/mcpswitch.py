"""Turning an MCP server off or on for one folder (round 3, Task 3).

Claude Code keeps the servers turned off with /mcp "Disable in this
project" in ~/.claude.json, projects["<absolute folder>"].disabledMcpServers
(display names such as "claude.ai Google Drive", "plugin:playwright:playwright"
or "easel"; measured on 2.1.340, see the spec's live-test notes). `claude mcp`
has no enable/disable command, so cck edits that one list itself.

~/.claude.json is rewritten by running Claude Code sessions all the time,
so the write is guarded:
  - a copy of the bytes read goes to ~/.cache/cck/backup/ first;
  - the file is changed as text, only inside that one list (or by adding it),
    so every other key and Claude Code's own formatting stay byte for byte;
    the result is parsed and compared with the expected data before writing;
  - written to a temp file in the same folder with the same mode, then
    os.replace; just before the replace the file's size, mtime and inode
    must still be what was read (else read again and retry once, then give up);
  - read back and checked afterwards.
Nothing here touches authentication ("Clear authentication") or any other key.
"""

import copy
import datetime
import json
import os
import stat

from . import sources

KEY = "disabledMcpServers"
CONNECTORS_URL = "https://claude.ai/customize/connectors"   # seen in the 2.1.340 binary
BACKUP_KEEP = 20          # newest cck backups of ~/.claude.json kept
BACKUP_PREFIX = "claude.json."
_decoder = json.JSONDecoder()


class EditError(Exception):
    """The text could not be edited safely (unexpected shape)."""


# ---------------------------------------------------------------- text spans

def _ws(t, i):
    while i < len(t) and t[i] in " \t\r\n":
        i += 1
    return i


def _value_end(t, i):
    """End index of the JSON value starting at t[i]."""
    try:
        return _decoder.raw_decode(t, i)[1]
    except ValueError as e:
        raise EditError("not valid JSON at %d" % i) from e


def _members(t, i):
    """[(key, key_start, value_start, value_end)] of the object at t[i]
    ("{"), and the index of its closing "}"."""
    if t[i] != "{":
        raise EditError("not an object at %d" % i)
    out = []
    j = _ws(t, i + 1)
    if t[j] == "}":
        return out, j
    while True:
        if t[j] != '"':
            raise EditError("expected a key at %d" % j)
        key, k_end = json.decoder.scanstring(t, j + 1)
        c = _ws(t, k_end)
        if t[c] != ":":
            raise EditError("expected ':' at %d" % c)
        v = _ws(t, c + 1)
        v_end = _value_end(t, v)
        out.append((key, j, v, v_end))
        j = _ws(t, v_end)
        if t[j] == "}":
            return out, j
        if t[j] != ",":
            raise EditError("expected ',' at %d" % j)
        j = _ws(t, j + 1)


def _line_indent(t, i):
    """The whitespace from the start of i's line up to i, or None when
    something else stands before i on that line."""
    start = t.rfind("\n", 0, i) + 1
    pre = t[start:i]
    return pre if pre.strip() == "" else None


def _unit(t, root):
    """The indent step of the file ("  " for Claude Code), or None when the
    root object is written on one line."""
    ms, _ = _members(t, root)
    if not ms:
        return None
    ind = _line_indent(t, ms[0][1])
    return ind or None


def _array(values, indent, unit):
    if not values:
        return "[]"
    if unit is None:
        return json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    inner = indent + unit
    return "[\n" + ",\n".join(inner + json.dumps(v, ensure_ascii=False) for v in values) \
        + "\n" + indent + "]"


def set_project_list(text, project, values):
    """text with projects[project][KEY] set to the list values, changing
    nothing else (the project entry is added when missing). Raises
    EditError when the file does not have the expected shape."""
    root = _ws(text, 0)
    if root >= len(text) or text[root] != "{":
        raise EditError("the file is not a JSON object")
    unit = _unit(text, root)
    sep = ": " if unit is not None else ":"
    nl = (lambda ind: "\n" + ind) if unit is not None else (lambda ind: "")
    ms, _ = _members(text, root)
    projs = [m for m in ms if m[0] == "projects"]
    if len(projs) != 1 or text[projs[-1][2]] != "{":
        raise EditError("no single \"projects\" object")
    _, p_key, p_val, _ = projs[0]
    p_ind = _line_indent(text, p_key) if unit is not None else ""
    if p_ind is None:
        raise EditError("unexpected layout around \"projects\"")
    entries, p_close = _members(text, p_val)
    hits = [e for e in entries if e[0] == project]
    if len(hits) > 1:
        raise EditError("the folder is listed twice")
    e_ind = p_ind + (unit or "")
    if not hits:
        # A new entry with only the list (Claude Code fills in the rest; a
        # project entry holding only disabledMcpServers was measured to work).
        m_ind = e_ind + (unit or "")
        body = "{" + nl(m_ind) + json.dumps(KEY) + sep + _array(values, m_ind, unit) \
            + nl(e_ind) + "}"
        member = json.dumps(project, ensure_ascii=False) + sep + body
        if entries:
            at = entries[-1][3]
            return text[:at] + "," + nl(e_ind) + member + text[at:]
        return text[:p_val] + "{" + nl(e_ind) + member + nl(p_ind) + "}" + text[p_close + 1:]
    _, e_key, e_val, e_end = hits[0]
    if text[e_val] != "{":
        raise EditError("the folder's entry is not an object")
    if unit is not None:
        e_ind = _line_indent(text, e_key)
        if e_ind is None:
            raise EditError("unexpected layout around the folder's entry")
    fields, f_close = _members(text, e_val)
    have = [f for f in fields if f[0] == KEY]
    if len(have) > 1:
        raise EditError("%s is listed twice" % KEY)
    if have:
        _, f_key, f_val, f_end = have[0]
        m_ind = _line_indent(text, f_key) if unit is not None else ""
        if m_ind is None:
            raise EditError("unexpected layout around %s" % KEY)
        return text[:f_val] + _array(values, m_ind, unit) + text[f_end:]
    m_ind = e_ind + (unit or "")
    member = json.dumps(KEY) + sep + _array(values, m_ind, unit)
    if fields:
        at = fields[-1][3]
        return text[:at] + "," + nl(m_ind) + member + text[at:]
    return text[:e_val] + "{" + nl(m_ind) + member + nl(e_ind) + "}" + text[f_close + 1:]


# ---------------------------------------------------------------- reading

def project_key(projects, d):
    """The key of folder d in ~/.claude.json projects: its real path.
    Claude Code works in the real folder of a symlink and reads and writes
    only that key (measured 2026-12-09 on 2.1.340 in a temp HOME: from
    inside a symlinked folder, claude mcp list honoured disabledMcpServers
    only under the real path, and claude mcp add -s local wrote there).
    projects is kept for the callers; it does not change the answer."""
    return os.path.realpath(os.path.abspath(d))


def disabled_in(data, d):
    """The disabledMcpServers list of folder d in parsed ~/.claude.json data
    ([] when absent); None when it is not a list of names."""
    projs = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projs, dict):
        return []
    entry = projs.get(project_key(projs, d))
    if entry is None:
        return []
    if not isinstance(entry, dict):
        return None
    v = entry.get(KEY, [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        return None
    return list(v)


# ---------------------------------------------------------------- writing

def backup_dir():
    return os.path.join(sources.cache_dir(), "backup")


def _backup(raw, prefix=BACKUP_PREFIX):
    """Write raw (the bytes read) to a new file in backup_dir() named
    prefix + time; keep the newest BACKUP_KEEP of that prefix. Returns its
    path."""
    d = backup_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = os.path.join(d, prefix + stamp)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    old = sorted(x for x in os.listdir(d) if x.startswith(prefix))
    for x in old[:-BACKUP_KEEP]:
        try:
            os.remove(os.path.join(d, x))
        except OSError:
            pass
    return path


def _read(path):
    """(bytes, stat) of path, the stat taken from the open file; raises
    OSError (EditError for a symlink or non-regular file)."""
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise EditError("%s is not a regular file (a link?)" % path)
    with open(path, "rb") as f:
        raw = f.read(sources.MAX_FILE_BYTES + 1)
        fst = os.fstat(f.fileno())
    if len(raw) > sources.MAX_FILE_BYTES or len(raw) != fst.st_size:
        raise EditError("%s changed while it was read" % path)
    return raw, fst


def _sig(st):
    return (st.st_size, st.st_mtime_ns, st.st_ino)


def set_disabled(d, name, off, _before_replace=None):
    """Turn server name off (off=True: add it to disabledMcpServers) or back
    on (remove it) for folder d only. Returns a dict:
    {"ok": bool, "changed": bool, "message": str, "backup": path | None,
     "list": the list now | None}. _before_replace: tests only (called
    between the temp file write and the final check)."""
    path = sources.claude_json_path()
    last = "~/.claude.json changed while cck was writing"
    for _attempt in (1, 2):
        try:
            raw, st0 = _read(path)
            text = raw.decode("utf-8")
            data = json.loads(text)
        except FileNotFoundError:
            return _fail("~/.claude.json does not exist (start Claude Code once first)")
        except (OSError, ValueError, EditError) as e:
            return _fail("cannot read ~/.claude.json: %s" % e)
        if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
            return _fail("~/.claude.json has no \"projects\" object")
        key = project_key(data["projects"], d)
        cur = disabled_in(data, d)
        if cur is None:
            return _fail("the folder's %s in ~/.claude.json is not a list of names" % KEY)
        if (name in cur) == off:
            return {"ok": True, "changed": False, "backup": None, "list": cur,
                    "message": "already %s here; nothing written" % ("off" if off else "on")}
        new = cur + [name] if off else [x for x in cur if x != name]
        expected = copy.deepcopy(data)
        entry = expected["projects"].setdefault(key, {})
        if not isinstance(entry, dict):
            return _fail("the folder's entry in ~/.claude.json is not an object")
        entry[KEY] = new
        try:
            new_text = set_project_list(text, key, new)
            if json.loads(new_text) != expected:
                raise EditError("the edited text does not match the expected data")
        except (EditError, ValueError) as e:
            return _fail("cck could not edit ~/.claude.json safely (%s); nothing written" % e)
        try:
            body = new_text.encode("utf-8")
        except UnicodeEncodeError:
            return _fail("~/.claude.json holds text that cannot be written back as UTF-8 "
                         "(a lone \\u escape); nothing written")
        try:
            backup = _backup(raw)
        except OSError as e:
            return _fail("could not write the backup (%s); nothing written" % e)
        tmp = "%s.cck-%d.tmp" % (path, os.getpid())
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, stat.S_IMODE(st0.st_mode))
            if _before_replace is not None:
                _before_replace()
            try:
                now = os.lstat(path)
            except FileNotFoundError:
                now = None
            if now is None or _sig(now) != _sig(st0):
                os.remove(tmp)
                continue   # Claude Code wrote it meanwhile: read again
            os.replace(tmp, path)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return _fail("could not write ~/.claude.json (%s); it was not changed" % e,
                         backup)
        # Read back.
        try:
            back = json.loads(_read(path)[0].decode("utf-8"))
        except (OSError, ValueError, EditError) as e:
            return _fail("written, but reading it back failed (%s); backup: %s" % (
                e, backup), backup, changed=True)
        if disabled_in(back, d) != new:
            return _fail("written, but reading it back shows a different list (another "
                         "program may have written it); backup: %s" % backup, backup,
                         changed=True)
        return {"ok": True, "changed": True, "backup": backup, "list": new,
                "message": "written"}
    return _fail(last + " (twice); nothing written. Try again.")


def _fail(msg, backup=None, changed=False):
    return {"ok": False, "changed": changed, "backup": backup, "list": None, "message": msg}
