"""Settings profiles (round 3, Task 5).

A profile is a small settings fragment kept in
~/.config/cck/profiles/<name>.json with only these keys:
  enabledPlugins   {plugin id: true | false}
  permissions      {"deny": [rule, ...]}
  env              {NAME: string}
The file is itself a valid Claude Code settings file, so it can be passed to
`claude remote-control --settings <file>` as is (command_line).

apply() merges a profile into a project's .claude/settings.local.json, only
after the caller showed plan()'s diff and the user pressed y. The write is
guarded the same way as mcpswitch's edit of ~/.claude.json: a backup of the
bytes read in ~/.cache/cck/backup/, a temp file in the same folder then
os.replace, a size/mtime/inode check just before the replace (read again and
retry once when the file changed, else give up), and a read-back. Keys the
profile does not name are kept as they are; deny rules are added, never
removed.
"""

import copy
import hashlib
import json
import os
import re
import shlex
import stat

from . import mcpswitch, remote, sources

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
KEYS = ("enabledPlugins", "permissions", "env")
SUGGESTED = "remote-control"          # the name of the profile cck suggests
SUGGESTED_ARTIFACTS = "no-artifacts"   # the one that denies claude-artifacts


class ProfileError(Exception):
    pass


def profiles_dir():
    return os.path.join(sources.home(), ".config", "cck", "profiles")


def profile_path(name):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ProfileError("a profile name is letters, digits, '.', '_' or '-'")
    return os.path.join(profiles_dir(), name + ".json")


def validate(data):
    """data checked and cleaned: only KEYS, enabledPlugins booleans,
    permissions with only a list of deny strings, env strings. Raises
    ProfileError saying what is wrong."""
    if not isinstance(data, dict):
        raise ProfileError("a profile is a JSON object")
    extra = sorted(set(data) - set(KEYS))
    if extra:
        raise ProfileError("a profile may hold only enabledPlugins, permissions.deny and "
                           "env; it has %s" % ", ".join(extra))
    out = {}
    if "enabledPlugins" in data:
        ep = data["enabledPlugins"]
        if not isinstance(ep, dict) or not all(isinstance(k, str) and isinstance(v, bool)
                                               for k, v in ep.items()):
            raise ProfileError("enabledPlugins must map plugin ids to true or false")
        out["enabledPlugins"] = dict(ep)
    if "permissions" in data:
        p = data["permissions"]
        if not isinstance(p, dict) or set(p) - {"deny"}:
            raise ProfileError("permissions may hold only deny")
        deny = p.get("deny", [])
        if not isinstance(deny, list) or not all(isinstance(x, str) and x for x in deny):
            raise ProfileError("permissions.deny must be a list of rules")
        out["permissions"] = {"deny": list(dict.fromkeys(deny))}
    if "env" in data:
        env = data["env"]
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                for k, v in env.items()):
            raise ProfileError("env must map names to strings")
        out["env"] = dict(env)
    return out


def list_profiles():
    try:
        names = sorted(n[:-5] for n in os.listdir(profiles_dir())
                       if n.endswith(".json") and NAME_RE.match(n[:-5]))
    except OSError:
        return []
    return names


def load(name):
    data = sources.read_json(profile_path(name))
    if not isinstance(data, dict):
        raise ProfileError("profile %s cannot be read (%s)" % (name, profile_path(name)))
    return validate(data)


def _text(data):
    return json.dumps(validate(data), indent=2) + "\n"


def differs(name, data):
    """Is there a saved profile name whose file is not what save(name,
    data) would write (so saving would replace something)?"""
    try:
        with open(profile_path(name), "rb") as f:
            return f.read() != _text(data).encode("utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        return True


def save(name, data):
    """Write a profile (temp file + rename). Returns (path, backup): when a
    different profile of that name was there, its bytes are copied to
    ~/.cache/cck/backup/ first and backup is that copy, else None. The
    same profile again writes nothing."""
    path = profile_path(name)
    text = _text(data).encode("utf-8")
    backup = None
    try:
        with open(path, "rb") as f:
            old = f.read(sources.MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        old = None
    if old == text:
        return path, None   # already saved as is
    if old is not None:
        backup = mcpswitch._backup(old, prefix="profile.%s.json." % name)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.cck-%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path, backup


def suggest(entry, allowed=None, artifacts=False, tools=True):
    """The profile cck suggests for a remote-control measurement: deny the
    claude-code-remote tools remote-control did not pre-approve (tools),
    and with artifacts the whole claude-artifacts server."""
    deny = []
    if tools and isinstance(entry, dict):
        deny += ["mcp__%s__%s" % (remote.REMOTE_SERVER, t)
                 for t in sorted(remote.unapproved(entry, allowed))]
    if artifacts:
        deny.append("mcp__" + remote.ARTIFACTS_SERVER)
    return {"permissions": {"deny": deny}} if deny else {}


def command_line(name, home=None):
    """The remote-control command that uses a saved profile (with home:
    the path written with ~ when it is under it)."""
    path = profile_path(name)
    if home and path.startswith(home.rstrip("/") + "/"):
        path = "~/" + shlex.quote(path[len(home.rstrip("/")) + 1:])
    else:
        path = shlex.quote(path)
    return "claude remote-control --settings %s" % path


# ---------------------------------------------------------------- merging

def merge(settings, profile):
    """settings (a dict) with the profile merged in (a new dict): plugin and
    env keys set, deny rules added at the end when missing. Raises
    ProfileError when a key the profile touches has an unexpected type."""
    out = copy.deepcopy(settings)
    for key in ("enabledPlugins", "env"):
        if key in profile:
            cur = out.setdefault(key, {})
            if not isinstance(cur, dict):
                raise ProfileError("%s in the settings file is not an object" % key)
            cur.update(profile[key])
    deny = (profile.get("permissions") or {}).get("deny") or []
    if deny:
        perms = out.setdefault("permissions", {})
        if not isinstance(perms, dict):
            raise ProfileError("permissions in the settings file is not an object")
        cur = perms.setdefault("deny", [])
        if not isinstance(cur, list):
            raise ProfileError("permissions.deny in the settings file is not a list")
        cur += [r for r in deny if r not in cur]
    return out


def diff_lines(old, new):
    """What merge changed, one English line each ("add ...", "change ...").
    env values are not repeated (they may be secrets): only their names."""
    lines = []
    for key in ("enabledPlugins", "env"):
        a = old.get(key) if isinstance(old.get(key), dict) else {}
        b = new.get(key) if isinstance(new.get(key), dict) else {}
        for k in sorted(b):
            if k not in a:
                lines.append("add    %s.%s = %s" % (key, k, json.dumps(b[k]) if
                                                    key != "env" else "(set)"))
            elif a[k] != b[k]:
                lines.append("change %s.%s: %s" % (key, k, "%s -> %s" % (
                    json.dumps(a[k]), json.dumps(b[k])) if key != "env" else "new value"))
    pa = old.get("permissions") if isinstance(old.get("permissions"), dict) else {}
    pb = new.get("permissions") if isinstance(new.get("permissions"), dict) else {}
    da = pa.get("deny") if isinstance(pa.get("deny"), list) else []
    for r in pb.get("deny") or []:
        if r not in da:
            lines.append("add    permissions.deny: %s" % r)
    return lines


def settings_path(d):
    return os.path.join(os.path.abspath(d), ".claude", "settings.local.json")


def _read_settings(path):
    """(raw bytes | None, stat | None, data dict). Raises ProfileError."""
    try:
        raw, st = mcpswitch._read(path)
    except FileNotFoundError:
        return None, None, {}
    except (OSError, mcpswitch.EditError) as e:
        raise ProfileError("cannot read %s: %s" % (path, e))
    try:
        data = json.loads(raw.decode("utf-8")) if raw.strip() else {}
    except ValueError as e:
        raise ProfileError("%s is not valid JSON (%s); cck changes nothing" % (path, e))
    if not isinstance(data, dict):
        raise ProfileError("%s is not a JSON object; cck changes nothing" % path)
    return raw, st, data


def plan(d, profile):
    """What apply(d, profile) would change: {"path", "exists", "lines"
    (diff_lines), "error"}. Reads only."""
    path = settings_path(d)
    try:
        profile = validate(profile)
        _check_folder(d)
        _, st, data = _read_settings(path)
        lines = diff_lines(data, merge(data, profile))
    except ProfileError as e:
        return {"path": path, "exists": os.path.lexists(path), "lines": [], "error": str(e)}
    return {"path": path, "exists": st is not None, "lines": lines, "error": None}


def _check_folder(d):
    """Raises ProfileError unless d is an existing folder (cck never creates
    the project folder itself, only its .claude/)."""
    if not os.path.isdir(d):
        raise ProfileError("the folder %s does not exist; cck changes nothing" %
                           os.path.abspath(d))


def _backup_prefix(d):
    return "settings.local.json.%s." % hashlib.sha256(
        os.path.abspath(d).encode("utf-8", "replace")).hexdigest()[:12]


def apply(d, profile, _before_replace=None):
    """Merge profile into d/.claude/settings.local.json. Returns {"ok",
    "changed", "message", "backup", "path", "lines"}. Call only after the
    user confirmed plan()'s lines with y."""
    path = settings_path(d)
    claude = os.path.dirname(path)
    try:
        profile = validate(profile)
        _check_folder(d)
    except ProfileError as e:
        return _fail(path, str(e))
    if os.path.islink(claude) or (os.path.lexists(claude) and not os.path.isdir(claude)):
        return _fail(path, "%s is a link or not a folder; cck changes nothing" % claude)
    for _attempt in (1, 2):
        try:
            raw, st0, data = _read_settings(path)
            new = merge(data, profile)
        except ProfileError as e:
            return _fail(path, str(e))
        lines = diff_lines(data, new)
        if not lines:
            return {"ok": True, "changed": False, "backup": None, "path": path,
                    "lines": [], "message": "already set; nothing written"}
        try:
            body = (json.dumps(new, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        except UnicodeEncodeError:
            return _fail(path, "%s holds text that cannot be written back as UTF-8 (a lone "
                         "\\u escape); cck changes nothing" % path)
        backup = None
        if raw is not None:
            try:
                backup = mcpswitch._backup(raw, prefix=_backup_prefix(d))
            except OSError as e:
                return _fail(path, "could not write the backup (%s); nothing written" % e)
        try:
            if not os.path.isdir(claude):
                os.mkdir(claude)
        except OSError as e:
            return _fail(path, "could not create %s (%s)" % (claude, e))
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
            try:
                now = os.lstat(path)
            except FileNotFoundError:
                now = None
            same = (now is None and st0 is None) or (
                now is not None and st0 is not None and mcpswitch._sig(now) == mcpswitch._sig(st0))
            if not same:
                os.remove(tmp)
                continue   # changed meanwhile: read again
            if st0 is None:
                try:
                    os.link(tmp, path)   # fails if it was created meanwhile
                except FileExistsError:
                    os.remove(tmp)
                    continue
                os.remove(tmp)
            else:
                os.replace(tmp, path)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return _fail(path, "could not write %s (%s); it was not changed" % (path, e),
                         backup)
        try:
            back = json.loads(mcpswitch._read(path)[0].decode("utf-8"))
        except (OSError, ValueError, mcpswitch.EditError) as e:
            return _fail(path, "written, but reading it back failed (%s)" % e, backup, True)
        if back != new:
            return _fail(path, "written, but reading it back shows something else (another "
                         "program may have written it)", backup, True)
        return {"ok": True, "changed": True, "backup": backup, "path": path, "lines": lines,
                "message": "written"}
    return _fail(path, "%s changed while cck was writing (twice); nothing written. Try "
                 "again." % path)


def _fail(path, msg, backup=None, changed=False):
    return {"ok": False, "changed": changed, "backup": backup, "path": path, "lines": [],
            "message": msg}
