"""Turning an MCP server off or on for one folder: a text edit of only
projects["<folder>"].disabledMcpServers in ~/.claude.json, written with
write_checked's guards (Claude Code rewrites that file all the time)."""

import copy
import datetime
import json
import os
import stat

from . import sources

KEY = "disabledMcpServers"
CONNECTORS_URL = "https://claude.ai/customize/connectors"   # seen in the 2.1.340 binary
BACKUP_KEEP = 20          # newest cck backups kept per prefix
BACKUP_PREFIX = "claude.json."
CHANGED = "changed"       # write_checked: the file changed meanwhile
_decoder = json.JSONDecoder()


class EditError(Exception):
    """The text could not be edited safely (unexpected shape)."""


# ---------------------------------------------------------------- text spans

def _ws(t, i):
    while i < len(t) and t[i] in " \t\r\n":
        i += 1
    return i


def _members(t, i):
    """[(key, key_start, value_start, value_end)] of the object at t[i], and
    the index of its closing "}"."""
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
        try:
            v_end = _decoder.raw_decode(t, v)[1]
        except ValueError as e:
            raise EditError("not valid JSON at %d" % v) from e
        out.append((key, j, v, v_end))
        j = _ws(t, v_end)
        if t[j] == "}":
            return out, j
        if t[j] != ",":
            raise EditError("expected ',' at %d" % j)
        j = _ws(t, j + 1)


def _line_indent(t, i):
    """The whitespace before i on its line, or None when text stands there."""
    pre = t[t.rfind("\n", 0, i) + 1:i]
    return pre if pre.strip() == "" else None


def _array(values, indent, unit):
    if not values:
        return "[]"
    if unit is None:
        return json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    inner = indent + unit
    return "[\n" + ",\n".join(inner + json.dumps(v, ensure_ascii=False) for v in values) \
        + "\n" + indent + "]"


def set_project_list(text, project, values):
    """text with projects[project][KEY] set to values, nothing else changed
    (the project entry is added when missing). Raises EditError."""
    root = _ws(text, 0)
    if root >= len(text) or text[root] != "{":
        raise EditError("the file is not a JSON object")
    ms, _ = _members(text, root)
    unit = (_line_indent(text, ms[0][1]) or None) if ms else None   # None: one line
    sep = ": " if unit is not None else ":"

    def nl(ind):
        return "\n" + ind if unit is not None else ""

    def indent_of(i, what):
        ind = _line_indent(text, i) if unit is not None else ""
        if ind is None:
            raise EditError("unexpected layout around %s" % what)
        return ind

    def insert(members, open_i, close_i, member, ind, outer):
        if members:
            at = members[-1][3]
            return text[:at] + "," + nl(ind) + member + text[at:]
        return text[:open_i] + "{" + nl(ind) + member + nl(outer) + "}" + text[close_i + 1:]

    projs = [m for m in ms if m[0] == "projects"]
    if len(projs) != 1 or text[projs[0][2]] != "{":
        raise EditError("no single \"projects\" object")
    _, p_key, p_val, _ = projs[0]
    p_ind = indent_of(p_key, "\"projects\"")
    entries, p_close = _members(text, p_val)
    hits = [e for e in entries if e[0] == project]
    if len(hits) > 1:
        raise EditError("the folder is listed twice")
    e_ind = p_ind + (unit or "")
    if not hits:
        # A project entry holding only disabledMcpServers was measured to work.
        m_ind = e_ind + (unit or "")
        body = "{" + nl(m_ind) + json.dumps(KEY) + sep + _array(values, m_ind, unit) \
            + nl(e_ind) + "}"
        member = json.dumps(project, ensure_ascii=False) + sep + body
        return insert(entries, p_val, p_close, member, e_ind, p_ind)
    _, e_key, e_val, _ = hits[0]
    if text[e_val] != "{":
        raise EditError("the folder's entry is not an object")
    e_ind = indent_of(e_key, "the folder's entry") if unit is not None else e_ind
    fields, f_close = _members(text, e_val)
    have = [f for f in fields if f[0] == KEY]
    if len(have) > 1:
        raise EditError("%s is listed twice" % KEY)
    if have:
        _, f_key, f_val, f_end = have[0]
        return text[:f_val] + _array(values, indent_of(f_key, KEY), unit) + text[f_end:]
    m_ind = e_ind + (unit or "")
    member = json.dumps(KEY) + sep + _array(values, m_ind, unit)
    return insert(fields, e_val, f_close, member, m_ind, e_ind)


# ---------------------------------------------------------------- reading

def project_key(d):
    """Folder d's key in projects, as Claude Code uses it (sources.project_key)."""
    return sources.project_key(d)


def disabled_in(data, d):
    """Folder d's disabledMcpServers in parsed ~/.claude.json ([] when
    absent); None when it is not a list of names."""
    projs = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projs, dict):
        return []
    entry = projs.get(project_key(d))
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
    """Copy raw to a new backup file (the newest BACKUP_KEEP kept); its path."""
    d = backup_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = os.path.join(d, prefix + stamp)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    for x in sorted(x for x in os.listdir(d) if x.startswith(prefix))[:-BACKUP_KEEP]:
        try:
            os.remove(os.path.join(d, x))
        except OSError:
            pass
    return path


def _read(path):
    """(bytes, stat) of a regular file (EditError for a link)."""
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


def _unchanged(path, st0, raw):
    """Is path still what was read? Bytes too: file times are coarse."""
    try:
        now = os.lstat(path)
    except FileNotFoundError:
        return st0 is None
    if st0 is None or _sig(now) != _sig(st0):
        return False
    try:
        with open(path, "rb") as f:
            return f.read(len(raw) + 1) == raw
    except OSError:
        return False


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def write_checked(path, name, raw, st0, text, prefix, nothing, _before_replace=None):
    """Put text in place of path (name in messages), read earlier as raw with
    stat st0 (both None: it did not exist), after a backup of raw; the temp
    file replaces path only if path is unchanged. Returns (backup, error):
    error None when written, CHANGED when path changed meanwhile, else why."""
    try:
        body = text.encode("utf-8")
    except UnicodeEncodeError:
        return None, ("%s holds text that cannot be written back as UTF-8 (a lone \\u "
                      "escape); %s" % (name, nothing))
    backup = None
    if raw is not None:
        try:
            backup = _backup(raw, prefix)
        except OSError as e:
            return None, "could not write the backup (%s); nothing written" % e
    parent = os.path.dirname(path)
    try:
        if not os.path.isdir(parent):
            os.mkdir(parent)
    except OSError as e:
        return None, "could not create %s (%s)" % (parent, e)
    tmp = "%s.cck-%d.tmp" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, stat.S_IMODE(st0.st_mode) if st0 is not None else 0o600)
        if _before_replace is not None:
            _before_replace()
        if not _unchanged(path, st0, raw):
            os.remove(tmp)
            return backup, CHANGED
        if st0 is None:
            try:
                os.link(tmp, path)   # fails if it was created meanwhile
            except FileExistsError:
                os.remove(tmp)
                return backup, CHANGED
            os.remove(tmp)
        else:
            os.replace(tmp, path)
    except OSError as e:
        _remove(tmp)
        return backup, "could not write %s (%s); it was not changed" % (name, e)
    return backup, None


def set_disabled_many(d, changes, _before_replace=None):
    """Turn each server {switch name: off} off or on for folder d only, in one guarded
    write (_before_replace: tests)."""
    path = sources.claude_json_path()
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
        key = project_key(d)
        cur = disabled_in(data, d)
        if cur is None:
            return _fail("the folder's %s in ~/.claude.json is not a list of names" % KEY)
        names = [n for n, off in changes.items() if (n in cur) != bool(off)]
        if not names:
            return {"ok": True, "changed": False, "backup": None, "list": cur,
                    "message": "already set here; nothing written"}
        new = [x for x in cur if changes.get(x, True)] + [n for n in names if changes[n]]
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
        backup, err = write_checked(path, "~/.claude.json", raw, st0, new_text,
                                    BACKUP_PREFIX, "nothing written", _before_replace)
        if err == CHANGED:
            continue   # Claude Code wrote it meanwhile: read again
        if err:
            return _fail(err, backup)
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
    return _fail("~/.claude.json changed while cck was writing (twice); nothing written. "
                 "Try again.")


def _fail(msg, backup=None, changed=False):
    return {"ok": False, "changed": changed, "backup": backup, "list": None, "message": msg}
