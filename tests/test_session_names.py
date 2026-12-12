"""Session names (pid file, transcript titles, untitled) and the plain-word
info lines of the left pane."""

import json
import unittest
from unittest import mock

from helpers import Base, F, M, resolve, run, select_item, sources

from cck import tui


def title(kind, value, sid=F.SID_HOME):
    key = {"custom-title": "customTitle", "agent-name": "agentName",
           "ai-title": "aiTitle"}[kind]
    return {"type": kind, key: value, "sessionId": sid}


class PickNameTest(unittest.TestCase):
    def test_priority(self):
        pick = resolve.pick_session_name
        # a live name the user or Claude Code chose wins over transcript titles
        self.assertEqual(pick("mine", "auto", {"agent": "a", "ai": "b"}), ("mine", "live"))
        # a derived one (folder name) loses to them
        self.assertEqual(pick("ubuntu-d7", "derived", {"agent": "a", "ai": "b"}),
                         ("a", "agent-name"))
        self.assertEqual(pick("ubuntu-d7", "derived", {"ai": "b"}), ("b", "ai-title"))
        self.assertEqual(pick("ubuntu-d7", "derived", {}), ("ubuntu-d7", "live"))
        # /rename beats everything
        self.assertEqual(pick("mine", "user", {"custom": "c", "agent": "a"}),
                         ("c", "custom-title"))
        self.assertEqual(pick(None, None, {}), (None, None))
        self.assertEqual(pick("", None, {"ai": " "}), (None, None))   # blank: no name


class TranscriptTitlesTest(Base):
    def test_last_one_wins_and_memo(self):
        path = self.fx.transcript(self.home, F.SID_HOME)
        self.assertEqual(sources.transcript_titles(path), {})
        F.append_records(path, [title("ai-title", "first"), title("agent-name", "agent-1"),
                                title("ai-title", "cck \u89d2\u8272\u5ba1\u67e5"),
                                title("agent-name", "agent-2")])
        self.changed()
        self.assertEqual(sources.transcript_titles(path),
                         {"ai": "cck \u89d2\u8272\u5ba1\u67e5", "agent": "agent-2"})
        # the file grows: only the new part is read, the result follows it
        F.append_records(path, [title("custom-title", "renamed")])
        self.changed()
        self.assertEqual(sources.transcript_titles(path)["custom"], "renamed")
        self.assertEqual(sources.transcript_titles(path)["agent"], "agent-2")
        self.assertEqual(sources.transcript_titles(self.fx.path("nope.jsonl")), {})

    def test_session_list_names(self):
        ss = {s.session_id: s for s in resolve.session_list()}
        # pid file name (derived) with no transcript title; background: agents name
        self.assertEqual(ss[F.SID_HOME].name, "ubuntu-77")
        self.assertEqual(ss[F.SID_BG].name, "hubstore-deploy-systemtest-prep")
        F.append_records(self.fx.transcript(self.home, F.SID_HOME),
                         [title("ai-title", "fix the left pane")])
        self.changed()
        ss = {s.session_id: s for s in resolve.session_list()}
        self.assertEqual(ss[F.SID_HOME].name, "fix the left pane")
        self.assertEqual(ss[F.SID_HOME].name_source, "ai-title")


class OwnRunsTest(Base):
    """cck's own "claude -p /context" runs register as busy interactive
    sessions in claude agents --json: they are not listed."""

    def test_own_pid_recorded_and_expires(self):
        sources.run_claude(["plugin", "list", "--json"])
        pid = self.fx.argv_calls()[-1]["pid"]
        self.assertIn(pid, sources.own_pids())
        later = __import__("time").monotonic() + sources.OWN_PID_KEEP + 1
        self.assertNotIn(pid, sources.own_pids(now=later))

    def test_session_list_skips_own_pids(self):
        ids = {s.session_id for s in resolve.session_list()}
        self.assertIn(F.SID_HOME, ids)   # pid 4242
        with mock.patch.object(sources, "own_pids", return_value={4242}):
            ids = {s.session_id for s in resolve.session_list()}
        self.assertNotIn(F.SID_HOME, ids)
        self.assertIn(F.SID_BG, ids)


class LeftPaneNameTest(unittest.TestCase):
    def session(self, name, state="blocked", kind="background"):
        return M.Session(session_id="dd3e603b-1", short_id="dd3e603b", cwd="/h/service/x",
                         name=name, kind=kind, state=state,
                         pending={"+": 0, "-": 0, "?": 0})

    def row(self, s, width):
        return tui.left_text({"kind": "session", "session": s}, width, "/h", False)

    def test_name_not_id(self):
        s = self.session("hubstore-deploy-systemtest-prep")
        for w in (16, 24, 32):
            text = self.row(s, w)
            self.assertEqual(tui.dwidth(text), w, (w, text))
            self.assertNotIn("dd3e603b", text)
            self.assertIn("hubstore" if w > 16 else "hubsto", text)
        self.assertTrue(self.row(s, 32).rstrip().endswith("blocked"), self.row(s, 32))
        self.assertTrue(self.row(s, 24).rstrip().endswith("blocked"), self.row(s, 24))
        self.assertTrue(self.row(s, 16).rstrip().endswith("blkd"), self.row(s, 16))

    def test_working_and_untitled(self):
        s = self.session(None, state="working")
        text = self.row(s, 32)
        self.assertIn("untitled", text)
        self.assertTrue(text.rstrip().endswith("working"), text)

    def test_wide_name(self):
        s = self.session("cck \u89d2\u8272\u5ba1\u67e5 and a long tail")
        for w in (16, 24, 32):
            self.assertEqual(tui.dwidth(self.row(s, w)), w)
        self.assertIn("cck \u89d2\u8272\u5ba1\u67e5", self.row(s, 32))

    def test_one_line_per_session(self):
        a, b = self.session("a"), self.session("b")
        b.pending = {"+": 2, "-": 30, "?": 1}
        b.reloaded_at = "2026-12-08T10:35:00Z"
        items = tui.left_items([], [a, b], "/h")
        i = next(k for k, x in enumerate(items) if x["kind"] == "session")
        self.assertEqual([x["kind"] for x in items[i:]], ["session", "session"])
        self.assertFalse(any("~/service/x" in x.get("text", "") for x in items))
        # the folder is in the bottom panel instead, last
        facts = tui.session_facts(a, "/h")
        self.assertEqual(facts, ["folder ~/service/x"])


class AttentionMarkTest(unittest.TestCase):
    """One line per session: " !" before the state when it needs attention."""

    def session(self, pending, version=M.UNKNOWN, name="n", state="blocked"):
        return M.Session(session_id="s", short_id="s", cwd="/h", name=name, state=state,
                         pending=pending, version=version)

    def item(self, s, loading=False):
        return [x for x in tui.left_items([], [s], "/h", loading=loading)
                if x["kind"] == "session"][0]

    def test_restart_diff(self):
        for p in ({"+": 2, "-": 0, "?": 0}, {"+": 0, "-": 30, "?": 0}):
            it = self.item(self.session(p))
            self.assertTrue(it["attention"])
            self.assertTrue(tui.left_text(it, 32, "/h", False).endswith(" ! blocked"))

    def test_old_version(self):
        p = {"+": 0, "-": 0, "?": 0}
        with mock.patch.object(resolve, "version_behind",
                               lambda v: "2.1.339" if v == "2.1.317" else None):
            self.assertTrue(self.item(self.session(p, "2.1.317"))["attention"])
            self.assertFalse(self.item(self.session(p, "2.1.339"))["attention"])

    def test_not_for_not_compared_or_unknown_source(self):
        it = self.item(self.session({"+": 0, "-": 0, "?": 3}))
        self.assertFalse(it["attention"])
        self.assertNotIn("!", tui.left_text(it, 32, "/h", False))
        self.assertFalse(self.item(self.session(M.UNKNOWN))["attention"])
        # while the diffs load, no mark yet
        self.assertFalse(self.item(self.session({"+": 1, "-": 0, "?": 0}),
                                   loading=True)["attention"])

    def test_fits_24_and_32(self):
        long = "hubstore-deploy-systemtest-prep"
        for name in (long, "cck \u89d2\u8272\u5ba1\u67e5 and a long tail", "x"):
            for state, word in (("blocked", "blocked"), ("idle", "idle")):
                it = self.item(self.session({"+": 1, "-": 0, "?": 0}, name=name,
                                            state=state))
                for w in (24, 32):
                    text = tui.left_text(it, w, "/h", False)
                    self.assertEqual(tui.dwidth(text), w, (w, text))
                    self.assertTrue(text.endswith(("! " + word).rjust(9)), (w, text))
                    self.assertIn(name[:6], text)
        # a narrow pane: the 4-letter state, still the mark
        text = tui.left_text(self.item(self.session({"+": 1, "-": 0, "?": 0}, name=long)),
                             16, "/h", False)
        self.assertEqual(tui.dwidth(text), 16)
        self.assertTrue(text.endswith(" ! blkd"), text)


class StaleDiffsTest(unittest.TestCase):
    """A refreshed session list arrives before its diffs: keep the "!"."""

    def test_new_list_keeps_old_diff(self):
        old = M.Session(session_id="s", short_id="s", cwd="/h", name="n",
                        pending={"+": 0, "-": 30, "?": 0}, reloaded_at="2026-12-08T10:35:00Z")
        new = M.Session(session_id="s", short_id="s", cwd="/h", name="n")
        details = [M.SessionDetail(session=old)]
        out = tui._with_stale_diffs([new], details)
        self.assertEqual(out[0].pending, {"+": 0, "-": 30, "?": 0})
        self.assertEqual(out[0].reloaded_at, old.reloaded_at)
        self.assertIs(new.pending, M.UNKNOWN)   # a copy: the job fills the original
        self.assertTrue(tui.left_items([], out, "/h")[-1]["attention"])
        # the details of this list: the objects themselves
        self.assertIs(tui._with_stale_diffs([old], details)[0], old)
        self.assertIsNone(tui._with_stale_diffs(None, details))


class SessionFactsTest(unittest.TestCase):
    """The bottom panel's plain words for what the left pane line leaves out."""

    def facts(self, pending, **kw):
        s = M.Session(session_id="s", short_id="s", cwd="/h/src/app", name="n",
                      pending=pending, **kw)
        return tui.session_facts(s, "/h")

    def test_restart_words(self):
        self.assertEqual(self.facts({"+": 0, "-": 30, "?": 0}),
                         ["restart drops 30 skills", "folder ~/src/app"])
        self.assertEqual(self.facts({"+": 2, "-": 1, "?": 0}),
                         ["restart adds 2 skills", "restart drops 1 skill",
                          "folder ~/src/app"])
        self.assertEqual(self.facts({"+": 1, "-": 0, "?": 0})[0], "restart adds 1 skill")
        self.assertEqual(self.facts(M.UNKNOWN)[0], "restart diff unknown")

    def test_unknown_source_words(self):
        self.assertEqual(self.facts({"+": 0, "-": 0, "?": 1}),
                         ["1 skill: source not found", "folder ~/src/app"])
        self.assertEqual(self.facts({"+": 0, "-": 0, "?": 12})[0],
                         "12 skills: source not found")

    def test_order(self):
        with mock.patch.object(resolve, "version_behind",
                               lambda v: "2.1.339" if v == "2.1.317" else None):
            f = self.facts({"+": 0, "-": 3, "?": 1}, version="2.1.317",
                           reloaded_at="2026-12-08T10:35:00Z")
        self.assertEqual(f[0], "restart drops 3 skills")
        self.assertEqual(f[1], "old version 2.1.317 (current 2.1.339)")
        self.assertTrue(f[2].startswith("reloaded ") and f[2].endswith("need restart"))
        self.assertEqual(f[3:], ["1 skill: source not found", "folder ~/src/app"])

    def test_loading(self):
        s = M.Session(session_id="s", short_id="s", cwd="/h", pending=M.UNKNOWN)
        self.assertEqual(tui.session_facts(s, "/h", loading=True),
                         ["restart diff checking…", "folder ~"])

    def test_no_codes(self):
        for line in self.facts({"+": 22, "-": 130, "?": 14}):
            for code in ("n/c", "?1", "-1", "+2"):
                self.assertNotIn(code, line, line)


class ProjectBadgeWordsTest(Base):
    def test_single_plugin_named(self):
        self.assertEqual(resolve.project_badge_plugins(self.home), ([], ["context7"]))
        self.assertEqual(resolve.project_badge_plugins(self.server),
                         (["pyright-lsp"], ["frontend-design"]))
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.home)
        i = app.left_sel
        info = app.items[i + 1]
        self.assertEqual(tui.left_text(info, 32, self.home, False).strip(),
                         "context7 turned off here")
        self.assertEqual(tui.left_text(info, 24, self.home, False).strip(),
                         "context7 off here")
        self.assertIn("context7", app.detail_text(400))
        select_item(app, "project", lambda it: it["project"].path == self.server)
        i = app.left_sel
        texts = [tui.left_text(x, 32, self.home, False).strip()
                 for x in app.items[i + 1:i + 3]]
        self.assertEqual(texts, ["pyright-lsp turned on here", "frontend-design off here"])
        self.assertEqual(tui.left_text(app.items[i + 2], 24, self.home, False).strip(),
                         "1 plugin off here")

    def test_counts_when_long(self):
        b = tui.badge_lines(([], ["a-very-long-plugin-name-here"]))
        self.assertEqual(tui.left_text(b[0], 24, "/h", False).strip(), "1 plugin off here")
        b = tui.badge_lines((["a", "b"], ["c", "d", "e"]))
        self.assertEqual([tui.left_text(x, 32, "/h", False).strip() for x in b],
                         ["2 plugins turned on here", "3 plugins turned off here"])
        self.assertEqual(tui.left_text(tui.badge_lines("settings unk")[0], 24, "/h",
                                       False).strip(), "settings unreadable")


class CliNamesTest(Base):
    def test_text_and_json(self):
        _code, text = run(["sessions"])
        self.assertIn("hubstore-deploy-systemtest-prep", text)
        self.assertNotIn("dd3e603b", text)   # the id stays in --json only
        d = json.loads(run(["sessions", "--json"])[1])
        s = {x["session"]["short_id"]: x["session"] for x in d["sessions"]}
        self.assertEqual(s["dd3e603b"]["name"], "hubstore-deploy-systemtest-prep")
        self.assertIn("name_source", s["dd3e603b"])

    def test_filter_by_name(self):
        code, text = run(["sessions", "hubstore"])
        self.assertEqual(code, 0)
        self.assertIn("hubstore-deploy-systemtest-prep", text)
        self.assertNotIn("ubuntu-77", text)
        d = json.loads(run(["sessions", "ubuntu-77", "--json"])[1])
        self.assertEqual([x["session"]["session_id"] for x in d["sessions"]], [F.SID_HOME])


class TuiSearchSessionTest(Base):
    def test_query_marks_matching_session(self):
        app = tui.App(self.home)
        app.loader.sessions()
        app.handle_key("/")
        for ch in "hubstore":
            app.handle_key(ch)
        app.handle_key("enter")
        hits = app.session_hits()
        self.assertEqual([s.session_id for s in hits], [F.SID_BG])


if __name__ == "__main__":
    unittest.main()
