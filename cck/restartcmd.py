"""cck restart: restart every idle session a restart would change (the TUI's A)."""

import json
import sys

from . import ask, resolve, restarts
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
                                       "argv", "cwd")}
    return {"restart": [one(pl) for pl in p["plans"]],
            "rows": [dict({"name": a, "reasons": why}, **({"with": w} if w else {}))
                     for a, why, w in p["rows"]],
            "busy": p["busy"], "cannot": p["cannot"],
            "manual": [{"name": n, "command": c} for n, c in p["manual"]],
            "checking": p["checking"]}


def main(args, out, err=None, inp=None):
    """cck restart [query...] [--yes] [--dry-run] [--json]: exit 0, 1 (a restart failed,
    or the sessions cannot be read, or the answer was not y) or 2 (not a terminal and
    no --yes). Every text line is cleaned (titles are untrusted); --json is escaped."""
    from .cli import CleanWriter  # cli imports this module
    err = CleanWriter(err or sys.stderr)
    raw, out = out, CleanWriter(out)
    query = " ".join(getattr(args, "query", None) or [])
    sessions, wanted = _sessions(query)
    if sessions is UNKNOWN:
        msg = "sessions unknown (claude agents --json failed): nothing restarted"
        if args.json:
            _show(raw, True, {"error": msg}, [])
        else:
            err.write("cck: " + msg + "\n")
        return 1
    p = restarts.plan_all(sessions, wanted=wanted)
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
    done = restarts.run(p["plans"], resolve.session_list)
    if args.json:
        data["results"] = [dict({"names": pl["names"], "restarted": e is None, "error": e},
                                **({"session": pl["session"]} if pl.get("via") == "move"
                                   else {})) for pl, e in done]
        _show(raw, True, data, text)
    else:
        for pl, e in done:
            out.write(("restarted %s\n" % restarts.done_words(pl)) if e is None else e + "\n")
    return 1 if any(e is not None for _, e in done) else 0


def _show(out, as_json, data, text):
    if as_json:
        out.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    else:
        out.write("\n".join(text).rstrip("\n") + "\n")
