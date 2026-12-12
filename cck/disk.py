"""Disk usage of Claude Code's data, and what of it could be deleted.

delete() is the only write; a row is deletable only when nothing keeps it.
"""

import os
import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import resolve, sources
from .model import UNKNOWN

SORTS = ("size", "name")
SIZE_WORKERS = 4   # directories sized at the same time (the TUI's background jobs)
_size_slots = threading.BoundedSemaphore(SIZE_WORKERS)


@dataclass
class DiskItem:
    id: str                 # "<kind>:<what>", stable across reloads
    kind: str               # one of KINDS
    label: str
    path: str               # the file or directory (a project: the project folder)
    size: Any = None        # bytes | UNKNOWN | None (not computed yet)
    deletable: bool = False
    why_not: str = ""       # why it is kept ("" when deletable)
    detail: list = field(default_factory=list)   # lines for the explain overlay
    note: str = ""          # "folder gone" for a project whose folder is gone
    parts: list = field(default_factory=list)    # the paths whose sizes add up to size


# ---------------------------------------------------------------- formatting

def fmt_size(n):
    """'364 MB', '1.1 GB', 'unk', and '…' while not computed (None)."""
    if n is None:
        return "…"
    if not sources._is_int(n):
        return "unk"
    if n < 1024:
        return "%d B" % n
    for unit, scale in (("KB", 1024), ("MB", 1024 ** 2)):
        if n < scale * 1024:
            return "%d %s" % (round(n / scale), unit)
    return "%.1f GB" % (n / 1024 ** 3)


# Why a row is kept (why_not), in a sentence, and shorter forms, longest first.
WHY_TEXT = {
    "current version": "Claude Code runs this version now (~/.local/bin/claude points to "
                       "it); deleting it would break claude.",
    "newest version": "It is the newest version installed; Claude Code moves to it at the "
                      "next start or update.",
    "used by session": "A running session uses it; deleting it could break that session.",
    "sessions unknown": "The running sessions could not be read, so cck cannot tell "
                        "whether one of them uses it.",
    "a session's version is unknown": "A running session's version could not be read; "
                                      "it may be this one.",
    "installed version": "It is the plugin version installed now; Claude Code loads the "
                         "plugin from this folder.",
    "in use": "A running Claude Code process has marked it in use (its .in_use/ folder).",
    "installs unknown": "installed_plugins.json could not be read, so cck cannot tell "
                        "which version is installed.",
    "in use unknown": "Its .in_use/ folder could not be read, so cck cannot tell whether a "
                      "process uses it.",
    "projects under it": "claude purge would also delete the data of every project under "
                         "this path, so cck keeps it.",
    "path unknown": "The project's folder could not be worked out, so cck cannot run "
                    "claude purge for it.",
    "listed only": "Shown for its size only: cck deletes only old Claude Code versions, "
                   "old plugin cache versions and project data.",
}
WHY_SHORT = {"current version": ["current"], "newest version": ["newest"],
             "installed version": ["installed"], "projects under it": ["has subdirs"],
             "sessions unknown": ["not checked"], "installs unknown": ["not checked"],
             "in use unknown": ["not checked"],
             "a session's version is unknown": ["not checked"]}


def why_explained(why):
    """The sentence that says why a row with why_not why is kept."""
    key = "used by session" if why.startswith("used by session") else why
    return WHY_TEXT.get(key, "cck keeps it (%s)." % why)


def why_forms(why):
    """why, then shorter forms of it for a narrow note column."""
    if why.startswith("used by session "):
        return [why, "used by a session", "in use"]
    return [why] + WHY_SHORT.get(why, [])


def note_text(item):
    """The note column: why it is kept, and/or that its folder is gone."""
    return "; ".join(x for x in (item.why_not, item.note) if x)


def _size(it, sizes):
    """it's size in bytes (sizes: item id -> size, overriding it.size), or None."""
    s = (sizes or {}).get(it.id, it.size)
    return sources._int(s)


def total(items, sizes=None):
    """(known bytes, number of items whose size is UNKNOWN or not computed)."""
    known = [_size(it, sizes) for it in items]
    return sum(s for s in known if s is not None), known.count(None)


def sort_items(items, by="size", sizes=None):
    """By "size" (largest first, unknown last) or by "name"."""
    if by == "name":
        return sorted(items, key=lambda it: (it.label.lower(), it.id))
    return sorted(items, key=lambda it: (_size(it, sizes) is None, -(_size(it, sizes) or 0),
                                         it.label.lower(), it.id))


# ---------------------------------------------------------------- sizes

def item_size(item, limit_s=sources.DIR_SIZE_LIMIT):
    """The bytes of item.parts, UNKNOWN if unreadable or over limit_s seconds."""
    with _size_slots:
        deadline = time.monotonic() + limit_s
        n = 0
        for p in item.parts:
            left = deadline - time.monotonic()
            s = sources.dir_size(p, limit_s=max(0.0, left)) if left > 0 else UNKNOWN
            if s is UNKNOWN:
                return UNKNOWN
            n += s
        return n


# ---------------------------------------------------------------- items

def _listdir(path):
    """Sorted names in path; [] when absent; UNKNOWN when unreadable."""
    try:
        return sorted(os.listdir(path))
    except FileNotFoundError:
        return []
    except OSError:
        return UNKNOWN


def _is_dir(path):
    return os.path.isdir(path) and not os.path.islink(path)


def _subdirs(path):
    """The real directories (no symlinks) in path, by name; [] when unreadable."""
    names = _listdir(path)
    return [n for n in names if _is_dir(os.path.join(path, n))] if names is not UNKNOWN \
        else []


def _current_version():
    """The version ~/.local/bin/claude points to, else the newest one."""
    link = os.path.join(sources.home(), ".local", "bin", "claude")
    if os.path.lexists(link):
        try:
            target = os.path.realpath(link)
        except (OSError, ValueError):
            return UNKNOWN
        vdir = os.path.realpath(sources.versions_dir())
        if os.path.dirname(target) == vdir:
            return os.path.basename(target)
    have = _version_names()
    return have[-1] if isinstance(have, list) and have else None


def _version_names():
    names = _listdir(sources.versions_dir())
    if names is UNKNOWN:
        return UNKNOWN
    ok = [n for n in names if sources._SAFE_VERSION.match(n) and sources._version_key(n)]
    return sorted(ok, key=sources._version_key)


def version_items(sessions):
    names = _version_names()
    if names is UNKNOWN or not names:
        return []
    vdir = sources.versions_dir()
    current, newest = _current_version(), names[-1]
    out = []
    for n in names:
        path = os.path.join(vdir, n)
        users = [s for s in sessions if s.version == n] if sessions is not UNKNOWN else []
        if current is UNKNOWN:
            why = "current version unknown"
        elif n == current:
            why = "current version"
        elif n == newest:
            why = "newest version"
        elif sessions is UNKNOWN:
            why = "sessions unknown"
        elif users:
            why = "used by session %s" % resolve.session_display(users[0])
        elif any(not isinstance(s.version, str) for s in sessions):
            why = "a session's version is unknown"
        else:
            why = ""
        detail = ["Claude Code executable %s." % n, "File: %s" % sources.tilde(path)]
        if users:
            detail.append("Running sessions on it: %s."
                          % "; ".join(resolve.session_display(s) for s in users))
        out.append(DiskItem(id="version:" + n, kind="version", label="Claude Code " + n,
                            path=path, deletable=not why, why_not=why, detail=detail,
                            parts=[path]))
    return out


def _installed_paths():
    """realpaths of every installPath in installed_plugins.json, or UNKNOWN."""
    data = sources.read_json(os.path.join(sources.claude_dir(), "plugins",
                                          "installed_plugins.json"))
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        return UNKNOWN
    out = set()
    for recs in data["plugins"].values():
        if not isinstance(recs, list):
            return UNKNOWN
        for r in recs:
            p = r.get("installPath") if isinstance(r, dict) else None
            if isinstance(p, str):
                out.add(os.path.realpath(p))
    return out


def plugin_cache_items():
    root = _cache_root()
    installed = _installed_paths()
    out = []
    for mkt, plugin, ver in ((m, p, v) for m in _subdirs(root)
                             for p in _subdirs(os.path.join(root, m))
                             for v in _subdirs(os.path.join(root, m, p))):
        path = os.path.join(root, mkt, plugin, ver)
        live = sources.live_pids_in(os.path.join(path, ".in_use"))
        if installed is UNKNOWN:
            why = "installs unknown"
        elif os.path.realpath(path) in installed:
            why = "installed version"
        elif live is UNKNOWN:
            why = "in use unknown"
        else:
            why = "in use" if live else ""
        detail = ["Plugin %s@%s, version %s, in the plugin cache." % (plugin, mkt, ver),
                  "Directory: %s" % sources.tilde(path)]
        if isinstance(live, set) and live:
            detail.append("Used by running processes: %s." % ", ".join(
                str(p) for p in sorted(live)))
        out.append(DiskItem(id="plugin-cache:%s/%s/%s" % (mkt, plugin, ver),
                            kind="plugin-cache", label="%s %s" % (plugin, ver),
                            path=path, deletable=not why, why_not=why,
                            detail=detail, parts=[path]))
    return out


def _known_paths():
    data = sources.read_json(sources.claude_json_path())
    if isinstance(data, dict) and isinstance(data.get("projects"), dict):
        return [p for p in data["projects"] if isinstance(p, str) and p.startswith("/")]
    return []


_SID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]*$")


def _session_ids(project_dir):
    """Session ids of a projects/<encoded> dir."""
    names = _listdir(project_dir)
    return {n.removesuffix(".jsonl") for n in (names if names is not UNKNOWN else [])
            if _SID.match(n.removesuffix(".jsonl")) and (
                n.endswith(".jsonl") or _is_dir(os.path.join(project_dir, n)))}


def _at_or_under(p, base):
    """True if path p is base or inside it (by name, symlinks not resolved)."""
    if not isinstance(p, str) or not isinstance(base, str):
        return False
    p, base = os.path.normpath(p), os.path.normpath(base)
    return p == base or p.startswith(base.rstrip("/") + "/")


def project_items(sessions):
    """One item per project dir, and the file-history dirs they claim.

    claude purge <path> also deletes every project under <path>, so a project
    is kept while a session runs there or another project is under it."""
    pdir = _projects_root()
    fh = os.path.join(sources.claude_dir(), "file-history")
    known_paths = _known_paths()
    known = {}
    for p in known_paths + [sources.home()]:
        enc = sources.encode_path(p)
        if enc not in known or os.path.isdir(p) and not os.path.isdir(known[enc]):
            known[enc] = p
    found = []   # (enc, full, path)
    for enc in _subdirs(pdir):
        full = os.path.join(pdir, enc)
        path = known.get(enc)
        if path is None or not os.path.isdir(path):
            path = sources.recorded_cwd(full) or path
        found.append((enc, full, path))
    out, claimed = [], set()
    for enc, full, path in found:
        sids = _session_ids(full)
        history = [d for d in (os.path.join(fh, sid) for sid in sorted(sids)) if _is_dir(d)]
        parts = [full] + history
        claimed.update(history)
        gone = path is not None and not os.path.isdir(path)
        below = []
        if path is None:
            why = "path unknown"
        elif sessions is UNKNOWN:
            why = "sessions unknown"
        else:
            live = [s for s in sessions if isinstance(s.cwd, str) and s.cwd
                    and (sources.encode_path(s.cwd) == enc or _at_or_under(s.cwd, path))]
            below = sorted({sources.tilde(q) if q else e for e, _, q in found if e != enc and (
                _at_or_under(q, path) if q else e.startswith(enc + "-"))}
                | {sources.tilde(q) for q in known_paths if q != path and _at_or_under(q, path)})
            why = "used by session %s" % resolve.session_display(live[0]) if live else \
                "projects under it" if below else ""
        memory = _listdir(os.path.join(full, "memory"))
        detail = ["Claude Code data of %s: transcripts (%d sessions), file history."
                  % (sources.tilde(path) if path else "an unknown folder", len(sids)),
                  "Directory: %s" % sources.tilde(full)]
        if isinstance(memory, list) and memory:
            detail.append("Includes memory/ (%d files)." % len(memory))
        if gone:
            detail.append("The folder %s no longer exists." % sources.tilde(path))
        if below:
            detail.append("Kept because claude purge would also delete the data of the "
                          "projects under it: %s." % ", ".join(below))
        out.append(DiskItem(id="project:" + enc, kind="project",
                            label=sources.tilde(path) if path else enc,
                            path=path if path else full, deletable=not why, why_not=why,
                            detail=detail, note="folder gone" if gone else "",
                            parts=parts))
    return out, claimed


def other_items(claimed):
    """The rest of ~/.claude, one row per top-level entry. Never deletable."""
    cd = sources.claude_dir()
    out = []

    def add(name, label, parts, text):
        out.append(DiskItem(id="other:" + name, kind="other", label=label, path=os.path.join(
            cd, name), why_not="listed only", detail=[text, "Directory: %s" % sources.tilde(cd)],
            parts=parts))
    names = _listdir(cd)
    if names is UNKNOWN:
        return [DiskItem(id="other:claude", kind="other", label="~/.claude", path=cd,
                         size=UNKNOWN, why_not="listed only",
                         detail=["~/.claude could not be read."], parts=[cd])]
    files = []
    for n in names:
        full = os.path.join(cd, n)
        if n == "projects":
            continue
        if n in ("file-history", "plugins") and _is_dir(full):
            rest = _listdir(full)
            skip = claimed if n == "file-history" else {os.path.join(full, "cache")}
            # unreadable: sized as a whole (UNKNOWN)
            parts = [full] if rest is UNKNOWN else [
                os.path.join(full, x) for x in rest if os.path.join(full, x) not in skip]
            if parts and n == "plugins":
                add(n, "plugins (not cache)", parts,
                    "Marketplaces, account-synced plugins and plugin records.")
            elif parts:
                add(n, "file-history (no project)", parts,
                    "File history of sessions whose transcripts are gone.")
        elif _is_dir(full):
            add(n, n, [full], "~/.claude/%s." % n)
        elif os.path.isfile(full) and not os.path.islink(full):
            files.append(full)
    if files:
        add("files", "files in ~/.claude", files,
            "Top-level files of ~/.claude (settings, history.jsonl, ...).")
    return out


def items(sizes=True, sessions=None):
    """Every DiskItem; sizes False leaves size None."""
    sessions = resolve.session_list() if sessions is None else sessions
    sessions = sessions if isinstance(sessions, list) else UNKNOWN
    projects, claimed = project_items(sessions)
    out = version_items(sessions) + plugin_cache_items() + projects + other_items(claimed)
    if sizes:
        for it in out:
            if it.size is None:
                it.size = item_size(it)
    return out


# ---------------------------------------------------------------- deleting
# delete() takes an item id and lists the items again, so a row that became
# kept since the confirmation screen opened is not deleted.

def _cache_root():
    return os.path.join(sources.claude_dir(), "plugins", "cache")


def _projects_root():
    return os.path.join(sources.claude_dir(), "projects")


def _under(path, root, depth):
    """True if path is exactly depth real (not symlink) levels under root."""
    if not isinstance(path, str) or not os.path.isabs(path) or os.path.normpath(path) != path:
        return False
    try:
        real, rroot = os.path.realpath(path), os.path.realpath(root)
    except (OSError, ValueError):
        return False
    rel = os.path.relpath(real, rroot).split(os.sep)
    if len(rel) != depth or any(p in ("", ".", "..") for p in rel):
        return False
    # The path as given must be root plus the same names, none of them a
    # symlink (lstat each step: a symlinked parent is refused too).
    root = os.path.normpath(root)
    if os.path.join(root, *rel) != path:
        return False
    step = root
    for name in rel:
        step = os.path.join(step, name)
        if os.path.islink(step):
            return False
    return True


def unsafe_reason(item):
    """None if item.path may be deleted for its kind, else why not.

    Symlinks are never followed nor deleted."""
    path = item.path
    if item.kind == "version":
        if os.path.islink(path) or not os.path.isfile(path):
            return "not a regular file"
        if not sources._SAFE_VERSION.match(os.path.basename(path)) \
                or not _under(path, sources.versions_dir(), 1):
            return "outside the versions directory"
        return None
    if item.kind == "plugin-cache":
        if os.path.islink(path) or not os.path.isdir(path):
            return "not a directory"
        if not _under(path, _cache_root(), 3):
            return "outside the plugin cache"
        return None
    if item.kind == "project":
        if not isinstance(path, str) or not os.path.isabs(path) \
                or os.path.normpath(path) != path:
            return "project path unknown"
        pdir = os.path.join(_projects_root(), sources.encode_path(path))
        if item.id != "project:" + sources.encode_path(path) or os.path.islink(pdir) \
                or not os.path.isdir(pdir) or not _under(pdir, _projects_root(), 1):
            return "no project data directory"
        return None
    return "listed only"


def memory_files(path):
    """The number of files in a project's memory/ (claude purge deletes them)."""
    mem = os.path.join(_projects_root(), sources.encode_path(path), "memory")
    if not os.path.lexists(mem):
        return 0
    if os.path.islink(mem) or not os.path.isdir(mem):
        return 1
    n, failed = 0, []
    for top, dirs, files in os.walk(mem, onerror=failed.append):
        n += len(files) + sum(1 for d in dirs if os.path.islink(os.path.join(top, d)))
    return UNKNOWN if failed else n


def plan_delete(item, size=None):
    """The lines of the confirmation screen: what x would delete."""
    size = item.size if size is None else size
    if item.kind in ("version", "plugin-cache"):
        return ["delete %s %s (%s)" % ("file" if item.kind == "version" else "directory",
                                       sources.tilde(item.path), fmt_size(size))]
    if item.kind == "project":
        mem = memory_files(item.path)
        if mem == 0:
            what = "file history (no memory/)"
        else:
            what = "file history, memory/ (%s files)" % (
                "unknown" if mem is UNKNOWN else mem)
        return ["claude purge %s: transcripts, tasks, %s" % (item.path, what),
                "  %s, its prompts in ~/.claude/history.jsonl, and the project's entry"
                " in ~/.claude.json" % fmt_size(size)]
    return ["nothing: %s is listed only" % item.label]


def delete(item_id):
    """Delete the item with this id after checking again: (ok, message)."""
    fresh = next((it for it in items(sizes=False) if it.id == item_id), None)
    if fresh is None:
        return False, "not there now, nothing deleted"
    if not fresh.deletable:
        why = fresh.why_not
        if why == "in use" or why.startswith("used by session"):
            return False, "in use now, nothing deleted"
        return False, "kept (%s), nothing deleted" % why
    bad = unsafe_reason(fresh)
    if bad is not None:
        return False, "%s, nothing deleted" % bad
    if fresh.kind == "version":
        try:
            os.remove(fresh.path)
        except OSError as e:
            return False, "could not delete %s: %s" % (sources.tilde(fresh.path), e.strerror or e)
        return True, "deleted %s" % sources.tilde(fresh.path)
    if fresh.kind == "plugin-cache":
        errors = []
        hook = "onexc" if sys.version_info >= (3, 12) else "onerror"   # onerror is deprecated
        shutil.rmtree(fresh.path, **{hook: lambda f, p, e: errors.append(p)})
        if errors or os.path.lexists(fresh.path):
            return False, "deleted %s only in part (%d paths could not be removed)" % (
                sources.tilde(fresh.path), len(errors))
        return True, "deleted %s" % sources.tilde(fresh.path)
    ok, msg = sources.purge_project(fresh.path)
    return ok, msg if ok else "claude purge failed: %s" % msg
