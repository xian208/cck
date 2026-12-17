"""Settings profiles (~/.config/cck/profiles/<name>.json: a settings file with
only enabledPlugins, permissions.deny and env), and the guarded writes of a
project's .claude/settings.local.json (apply, set_skill_overrides)."""

import copy
import hashlib
import json
import os
import re
import shlex

from . import mcpswitch, remote, sources

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
KEYS = ("enabledPlugins", "permissions", "env")
SUGGESTED = "remote-control"          # the name of the profile cck suggests
SUGGESTED_ARTIFACTS = "no-artifacts"   # the one that denies claude-artifacts
# The keys holding {name: value}: (value type, error).
MAPS = {"enabledPlugins": (bool, "enabledPlugins must map plugin ids to true or false"),
        "env": (str, "env must map names to strings")}


class ProfileError(Exception):
    pass


def profiles_dir():
    return os.path.join(sources.home(), ".config", "cck", "profiles")


def profile_path(name):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ProfileError("a profile name is letters, digits, '.', '_' or '-'")
    return os.path.join(profiles_dir(), name + ".json")


def validate(data):
    """data checked and cleaned; raises ProfileError saying what is wrong."""
    if not isinstance(data, dict):
        raise ProfileError("a profile is a JSON object")
    extra = sorted(set(data) - set(KEYS))
    if extra:
        raise ProfileError("a profile may hold only enabledPlugins, permissions.deny and "
                           "env; it has %s" % ", ".join(extra))
    out = {}
    for key in (k for k in KEYS if k in data):
        v = data[key]
        if key in MAPS:
            kind, error = MAPS[key]
            if not isinstance(v, dict) or not all(isinstance(k, str) and isinstance(x, kind)
                                                  for k, x in v.items()):
                raise ProfileError(error)
            out[key] = dict(v)
            continue
        if not isinstance(v, dict) or set(v) - {"deny"}:
            raise ProfileError("permissions may hold only deny")
        deny = v.get("deny", [])
        if not isinstance(deny, list) or not all(isinstance(x, str) and x for x in deny):
            raise ProfileError("permissions.deny must be a list of rules")
        out[key] = {"deny": list(dict.fromkeys(deny))}
    return out


def list_profiles():
    try:
        return sorted(n[:-5] for n in os.listdir(profiles_dir())
                      if n.endswith(".json") and NAME_RE.match(n[:-5]))
    except OSError:
        return []


def load(name):
    data = sources.read_json(profile_path(name))
    if not isinstance(data, dict):
        raise ProfileError("profile %s cannot be read (%s)" % (name, profile_path(name)))
    return validate(data)


def _text(data):
    return json.dumps(validate(data), indent=2) + "\n"


def differs(name, data):
    """Would save(name, data) replace a different saved profile?"""
    try:
        with open(profile_path(name), "rb") as f:
            return f.read() != _text(data).encode("utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        return True


def save(name, data):
    """Write a profile. Returns (path, backup of the one it replaced | None)."""
    path = profile_path(name)
    text = _text(data).encode("utf-8")
    try:
        with open(path, "rb") as f:
            old = f.read(sources.MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        old = None
    if old == text:
        return path, None
    backup = mcpswitch._backup(old, prefix="profile.%s.json." % name) if old is not None \
        else None
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.cck-%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        mcpswitch._remove(tmp)
        raise
    return path, backup


def suggest(entry, allowed=None, artifacts=False, tools=True):
    """The profile that denies remote.deniable's tools and/or claude-artifacts."""
    deny = []
    if tools and isinstance(entry, dict):
        deny += ["mcp__%s__%s" % (remote.REMOTE_SERVER, t)
                 for t in sorted(remote.deniable(entry, allowed))]
    if artifacts:
        deny.append("mcp__" + remote.ARTIFACTS_SERVER)
    return {"permissions": {"deny": deny}} if deny else {}


def command_line(name, home=None):
    """The remote-control command using a saved profile (~ for home)."""
    path = profile_path(name)
    if home and path.startswith(home.rstrip("/") + "/"):
        path = "~/" + shlex.quote(path[len(home.rstrip("/")) + 1:])
    else:
        path = shlex.quote(path)
    return "claude remote-control --settings %s" % path


# ---------------------------------------------------------------- merging

def merge(settings, profile):
    """A copy of settings with the profile merged in (deny rules added)."""
    out = copy.deepcopy(settings)
    for key in MAPS:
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


def _get(d, key, kind):
    return d.get(key) if isinstance(d.get(key), kind) else kind()


def _added_deny(old, new):
    """The permissions.deny rules of new that old does not have."""
    da, db = (_get(_get(x, "permissions", dict), "deny", list) for x in (old, new))
    return [r for r in db if r not in da]


def diff_lines(old, new):
    """What merge changed, one line each (env values may be secrets: not shown)."""
    lines = []
    for key in MAPS:
        a, b = _get(old, key, dict), _get(new, key, dict)
        for k in sorted(b):
            if k not in a:
                lines.append("add    %s.%s = %s" % (key, k, json.dumps(b[k]) if
                                                    key != "env" else "(set)"))
            elif a[k] != b[k]:
                lines.append("change %s.%s: %s" % (key, k, "%s -> %s" % (
                    json.dumps(a[k]), json.dumps(b[k])) if key != "env" else "new value"))
    return lines + ["add    permissions.deny: %s" % r for r in _added_deny(old, new)]


def settings_path(d):
    """d's settings.local.json; in a subfolder or worktree of a repository whose
    own one exists, that one (Claude Code reads both, and it wins)."""
    root = sources.root_local_settings(d)
    if root is not None and os.path.lexists(root):
        return root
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


def _check_folder(d):
    """cck never creates the project folder itself, only its .claude/."""
    if not os.path.isdir(d):
        raise ProfileError("the folder %s does not exist; cck changes nothing" %
                           os.path.abspath(d))


def plan(d, profile):
    """What apply(d, profile) would change ("deny": the rules it adds). Reads only."""
    path = settings_path(d)
    try:
        profile = validate(profile)
        _check_folder(d)
        _, st, data = _read_settings(path)
        new = merge(data, profile)
    except ProfileError as e:
        return {"path": path, "exists": os.path.lexists(path), "lines": [], "deny": [],
                "error": str(e)}
    return {"path": path, "exists": st is not None, "lines": diff_lines(data, new),
            "deny": _added_deny(data, new), "error": None}


def apply(d, profile, _before_replace=None):
    """Merge profile into d/.claude/settings.local.json (after the user's y)."""
    try:
        profile = validate(profile)
    except ProfileError as e:
        return _fail(settings_path(d), str(e))

    def edit(data):
        new = merge(data, profile)
        return new, diff_lines(data, new)
    return write_local_settings(d, edit, _before_replace)


def skill_override_line(key, value):
    """What set_skill_overrides changes for one key, in words."""
    if value is None:
        return "remove skillOverrides.%s" % key
    return "set    skillOverrides.%s = %s" % (key, json.dumps(value))


def set_skill_overrides(d, changes, _before_replace=None):
    """Set ("off" | "on") or remove (None) skillOverrides keys (after y)."""
    def edit(data):
        cur = data.get("skillOverrides", {})
        if not isinstance(cur, dict):
            raise ProfileError("skillOverrides in the settings file is not an object")
        new_map, lines = dict(cur), []
        for key, value in changes.items():
            if value is None and key in new_map:
                del new_map[key]
            elif value is None or new_map.get(key) == value:
                continue
            else:
                new_map[key] = value
            lines.append(skill_override_line(key, value))
        return (dict(copy.deepcopy(data), skillOverrides=new_map) if lines else data), lines
    return write_local_settings(d, edit, _before_replace)


def _backup_prefix(d):
    return "settings.local.json.%s." % hashlib.sha256(
        os.path.abspath(d).encode("utf-8", "replace")).hexdigest()[:12]


def write_local_settings(d, edit, _before_replace=None):
    """The guarded write of d/.claude/settings.local.json: edit(data) -> (new
    data, lines) runs on each fresh read; no lines: nothing to write."""
    path = settings_path(d)
    claude = os.path.dirname(path)
    try:
        _check_folder(d)
    except ProfileError as e:
        return _fail(path, str(e))
    if os.path.islink(claude) or (os.path.lexists(claude) and not os.path.isdir(claude)):
        return _fail(path, "%s is a link or not a folder; cck changes nothing" % claude)
    for _attempt in (1, 2):
        try:
            raw, st0, data = _read_settings(path)
            new, lines = edit(data)
        except ProfileError as e:
            return _fail(path, str(e))
        if not lines:
            return {"ok": True, "changed": False, "backup": None, "path": path,
                    "lines": [], "message": "already set; nothing written"}
        backup, err = mcpswitch.write_checked(
            path, path, raw, st0, json.dumps(new, indent=2, ensure_ascii=False) + "\n",
            _backup_prefix(d), "cck changes nothing", _before_replace)
        if err == mcpswitch.CHANGED:
            continue   # changed meanwhile: read again
        if err:
            return _fail(path, err, backup)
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
