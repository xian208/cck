"""cck restart: restart every idle session a restart would change (the TUI's A)."""

import fcntl
import json
import os
import re
import sys
import time

from . import ask, resolve, restarts, sources
from .model import UNKNOWN


def _sessions(query):
    """The sessions as cck sessions lists them (pending diffs made), and wanted(s) for
    query; UNKNOWN if the agents list cannot be read."""
    details = resolve.session_details()
    if details is UNKNOWN:
        return UNKNOWN, None
    sessions = [d.session for d in details]
    if not query:
        return sessions, None
    terms = resolve.query_terms(query)
    return sessions, lambda s: resolve.matches(
        terms, resolve.session_display(s), s.session_id, s.cwd or "")


def _json_plan(p):
    def one(pl):
        return {k: pl.get(k) for k in ("names", "sids", "kind", "via", "pane", "session",
                                       "argv", "cwd", "later")}
    return {"restart": [one(pl) for pl in p["plans"]],
            "rows": [dict({"name": a, "reasons": why}, **({"with": w} if w else {}))
                     for a, why, w in p["rows"]],
            "busy": p["busy"], "held": p["held"], "cannot": p["cannot"],
            "manual": [{"name": n, "command": c} for n, c in p["manual"]],
            "checking": p["checking"]}


def rules(args):
    """restarts.Rules of --plugins-from, --unattended and --idle-minutes."""
    only = [m.strip() for v in getattr(args, "plugins_from", None) or [] for m in v.split(",")
            if m.strip()]
    return restarts.Rules(only=only or None, unattended=bool(getattr(args, "unattended", False)),
                          idle_minutes=getattr(args, "idle_minutes", restarts.IDLE_MINUTES))


def main(args, out, err=None, inp=None):
    """cck restart [query...] [--yes] [--dry-run] [--json] [--plugins-from M]
    [--unattended [--idle-minutes N]]: exit 0 (done, nothing to do, or skipped: busy,
    held back, or changed by the last check), 1 (a restart failed, the sessions cannot
    be read, or the answer was not y) or 2 (not a terminal and no --yes, or a bad
    option). Every text line is cleaned (titles are untrusted); --json is escaped."""
    from .cli import CleanWriter  # cli imports this module
    err = CleanWriter(err or sys.stderr)
    raw, out = out, CleanWriter(out)
    query = " ".join(getattr(args, "query", None) or [])
    r = rules(args)
    if r.idle_minutes < 0:
        err.write("cck: --idle-minutes must be 0 or more\n")
        return 2
    if getattr(args, "wait", False) and (args.dry_run or args.json or not args.yes):
        err.write("cck: --wait needs --yes, and works without --dry-run and --json\n")
        return 2
    watch = getattr(args, "watch", None)
    if watch is not None and not getattr(args, "wait", False):
        err.write("cck: --watch works only with --wait\n")
        return 2
    known = sources.installed_records()
    for m in r.only or ():
        if known is not UNKNOWN and not any(k.rpartition("@")[2] == m for k in known):
            err.write("cck: no installed plugin is from marketplace %s\n" % m)
    if getattr(args, "wait", False):
        return wait(query, r, out, watch=os.path.abspath(watch) if watch else None)
    sessions, wanted = _sessions(query)
    if sessions is UNKNOWN:
        msg = "sessions unknown (claude agents --json failed): nothing restarted"
        if args.json:
            _show(raw, True, {"error": msg}, [])
        else:
            err.write("cck: " + msg + "\n")
        return 1
    p = restarts.plan_all(sessions, wanted=wanted, rules=r)
    data = _json_plan(p)
    if not p["plans"]:
        text = ["No session needs a restart." if not p["need"] else "Nothing to restart."]
        skipped = restarts.skipped_lines(p)
        if p["checking"]:
            skipped.append("Not known for: " + ", ".join(p["checking"]))
        text += ([""] + skipped) if skipped else []
    else:
        text = restarts.lines(p, again="running cck restart again later")
    if not p["plans"] or args.dry_run:
        _show(raw if args.json else out, args.json, data, text)
        return 0
    if not args.json:
        out.write("\n".join(text).rstrip("\n") + "\n\n")
        out.flush()
    if not ask.confirm("Restart them?", args.yes, "restart", err, inp):
        if args.json:
            _show(raw, True, data, text)
        if not ask.is_terminal(inp):
            return 2
        if not args.json:
            out.write("Nothing changed.\n")
        return 1
    # read again just before each restart: one may have become busy, gone, or joined
    # the same remote-control since the question or the restart before it
    done = restarts.run(p["plans"], resolve.session_list, r)
    failed = any(e is not None and not isinstance(e, restarts.Skip) for _, e in done)
    if args.json:
        data["results"] = [dict({"names": pl["names"], "restarted": e is None,
                                 "skipped": isinstance(e, restarts.Skip),
                                 "error": e if not isinstance(e, restarts.Skip) else None,
                                 "why": e if isinstance(e, restarts.Skip) else None,
                                 "later": pl.get("later") or []},
                                **({"session": pl["session"]} if pl.get("via") == "move"
                                   else {})) for pl, e in done]
        _show(raw, True, data, text)
    else:
        for pl, e in done:
            out.write(("restarted %s\n" % restarts.done_words(pl)) if e is None else
                      ("skipped: " if isinstance(e, restarts.Skip) else "") + e + "\n")
    return 1 if failed else 0


def _show(out, as_json, data, text):
    if as_json:
        out.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    else:
        out.write("\n".join(text).rstrip("\n") + "\n")


WAIT_EVERY = 60     # s between two looks while a session that needs it is busy or held
WAIT_TRIES = 3      # restarts of a session that fail before --wait gives up on it
WAIT_UNKNOWN = 5    # looks in a row with the sessions unreadable before --wait gives up


def _plugins_stamp(path=None):
    """What changes when Claude Code rewrites installed_plugins.json (an update), or
    the file path (cck trigger install --watch)."""
    try:
        st = os.stat(path or sources.installed_plugins_path())
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _take_lock():
    """(the open lock file, None) for the one waiting run, or (None, the other's pid)."""
    d = sources.cache_dir()
    os.makedirs(d, exist_ok=True)
    f = open(os.path.join(d, "restart-wait.lock"), "a+")   # noqa: SIM115 (held while it waits)
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        other = f.read().strip() or "?"
        f.close()
        return None, other
    f.seek(0)
    f.truncate()
    f.write("%d\n" % os.getpid())
    f.flush()
    return f, None


class _Log:
    """Timestamped lines, flushed (a journal reads them as they come); state() writes
    only when what it says changed, numbers aside (idle 3 min, idle 4 min)."""

    def __init__(self, out):
        self.out, self.last = out, None

    def __call__(self, text):
        self.out.write("%s %s\n" % (time.strftime("%H:%M:%S"), text))
        self.out.flush()

    def state(self, text):
        key = re.sub(r"\d+", "#", text)
        if key != self.last:
            self.last = key
            if text:
                self(text)


def _waiting_text(p):
    parts = [("busy", p["busy"]), ("held back", p["held"])]
    return "; ".join("%s: %s" % (k, ", ".join(v)) for k, v in parts if v)


def wait(query, r, out, sleep=time.sleep, watch=None):
    """cck restart --wait --yes: restart what needs it as it becomes idle (and not held
    back), looking again every WAIT_EVERY s and from scratch after each plugin update
    (a change to watch, default installed_plugins.json), until no busy or held back
    session that needs a restart is left to wait for; one not known yet (e.g. never
    sent a message) is said once and not waited for. A session is restarted once
    per update; one whose restart fails is tried WAIT_TRIES times. Exit 0, or 1 when a
    restart failed for good since the last update or the sessions stayed unreadable."""
    lock, other = _take_lock()
    log = _Log(out)
    if lock is None:
        log("another cck restart --wait runs (pid %s): it looks again after each "
            "update, so this one ends" % other)
        return 0
    with lock:
        stamp, done, tries, given_up = _plugins_stamp(watch), set(), {}, set()
        failed, unknown, told, unsure = False, 0, set(), set()
        while True:
            now = _plugins_stamp(watch)
            if now != stamp:
                stamp, done, tries, given_up, failed = now, set(), {}, set(), False
                unsure = set()
                log("plugins changed: looking again")
            sessions, wanted = _sessions(query)
            if sessions is UNKNOWN:
                unknown += 1
                log.state("sessions unknown (claude agents --json failed)")
                if unknown >= WAIT_UNKNOWN:
                    log("sessions unknown %d times in a row: giving up" % unknown)
                    return 1
                sleep(WAIT_EVERY)
                continue
            unknown = 0
            skip = done | given_up

            def want(s, skip=skip, wanted=wanted):
                return s.session_id not in skip and (wanted is None or wanted(s))
            p = restarts.plan_all(sessions, wanted=want, rules=r)
            for c in p["cannot"]:
                if c not in told:
                    told.add(c)
                    log("cannot restart %s" % c)
            new = [c for c in p["checking"] if c not in unsure]
            if new:
                unsure.update(new)
                log("not known yet: %s (not waited for)" % ", ".join(new))
            log.state(_waiting_text(p) and "waiting for " + _waiting_text(p))
            if p["plans"]:
                again = 2
                for pl, e in restarts.run(p["plans"], resolve.session_list, r):
                    sids = tuple(sorted(pl.get("sids") or ()))
                    if e is None:
                        done.update(sids)
                        log("restarted %s" % restarts.done_words(pl))
                        continue
                    again = WAIT_EVERY
                    if isinstance(e, restarts.Skip):
                        log("skipped: %s" % e)
                        continue
                    tries[sids] = tries.get(sids, 0) + 1
                    if tries[sids] < WAIT_TRIES:
                        log("%s (try %d of %d)" % (e, tries[sids], WAIT_TRIES))
                        continue
                    given_up.update(sids)
                    failed = True
                    log("%s (try %d of %d: not tried again until the next update)"
                        % (e, tries[sids], WAIT_TRIES))
                log.last = None   # say again what it still waits for
                sleep(again)   # a restarted session writes its new session file
                continue
            if p["busy"] or p["held"]:
                sleep(WAIT_EVERY)
                continue
            if _plugins_stamp(watch) != stamp:
                continue   # an update came while this looked
            log("nothing left to restart" + (" (a restart failed)" if failed else ""))
            return 1 if failed else 0
