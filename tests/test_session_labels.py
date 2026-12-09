"""Sessions are shown by name, never by id (user rule 2026-12-09): the
shared label (resolve.label_sessions / session_display), the untitled
fallback, duplicate names told apart, --session by name, and no session id
or uuid on any rendered TUI screen or CLI text output of the fixtures."""

import datetime
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, run, run_json, select_item  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402

SEP = " · "
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SIDS = (F.SID_HOME, F.SID_BG, F.SID_STALE, F.SID_OLD)
NOW = datetime.datetime(2026, 12, 9, 15, 0)


def ms(*args):
    return int(datetime.datetime(*args).timestamp() * 1000)


def sess(sid, cwd, name=None, started=None):
    return M.Session(session_id=sid, short_id=sid[:8], cwd=cwd, name=name,
                     started_at_ms=started if started is not None else M.UNKNOWN)


def assert_no_ids(case, text, where):
    case.assertIsNone(UUID.search(text), (where, text))
    for sid in SIDS:
        case.assertNotIn(sid[:8], text, (where, text))


class LabelTest(unittest.TestCase):
    def label(self, sessions):
        resolve.label_sessions(sessions, home="/h", now=NOW)
        return [(s.label, s.label_short) for s in sessions]

    def test_named_session_is_its_name(self):
        self.assertEqual(self.label([sess("a" * 8, "/h/src/cck", "fix the bug",
                                          ms(2026, 12, 9, 10, 32))]),
                         [("fix the bug", "fix the bug")])

    def test_untitled_gets_folder_and_start(self):
        out = self.label([sess("a" * 8, "/h/src/cck", None, ms(2026, 12, 9, 10, 32)),
                          sess("b" * 8, "/h", None, ms(2026, 12, 8, 9, 5))])
        self.assertEqual(out, [
            ("untitled" + SEP + "cck" + SEP + "started 10:32", "10:32 in cck"),
            ("untitled" + SEP + "~" + SEP + "started Dec 08 09:05", "Dec 08 in ~")])
        for long, short in out:
            self.assertNotEqual(long, "untitled")

    def test_untitled_without_start(self):
        self.assertEqual(self.label([sess("a" * 8, "/h/x")])[0][0], "untitled" + SEP + "x")

    def test_two_untitled_told_apart(self):
        out = self.label([sess("a" * 8, "/h/x", None, ms(2026, 12, 9, 10, 32)),
                          sess("b" * 8, "/h/x", None, ms(2026, 12, 9, 11, 0))])
        self.assertNotEqual(out[0][0], out[1][0])
        self.assertNotEqual(out[0][1], out[1][1])

    def test_duplicate_names_get_folder_then_start(self):
        out = self.label([sess("a" * 8, "/h/one", "work", ms(2026, 12, 9, 10, 0)),
                          sess("b" * 8, "/h/two", "work", ms(2026, 12, 9, 11, 0)),
                          sess("c" * 8, "/h/two", "work", ms(2026, 12, 9, 12, 0)),
                          sess("d" * 8, "/h/two", "other", ms(2026, 12, 9, 12, 0))])
        self.assertEqual([x[0] for x in out], [
            "work" + SEP + "one", "work" + SEP + "two" + SEP + "started 11:00",
            "work" + SEP + "two" + SEP + "started 12:00", "other"])

    def test_still_equal_gets_a_number(self):
        out = self.label([sess("a" * 8, "/h/x", "w", ms(2026, 12, 9, 10, 0)),
                          sess("b" * 8, "/h/x", "w", ms(2026, 12, 9, 10, 0))])
        self.assertEqual(len({x[0] for x in out}), 2)
        self.assertTrue(out[1][0].endswith(" (2)"), out)

    def test_display_never_shows_the_id(self):
        s = sess("dd3e603b-0000-4000-8000-000000000002", "/h/x")
        self.assertNotIn("dd3e603b", resolve.session_display(s))
        self.assertNotIn("dd3e603b", tui.session_label(s, short=True))

    def test_left_pane_uses_the_short_form_when_narrow(self):
        s = sess("a" * 8, "/h/src/a-long-folder-name", None, ms(2026, 12, 9, 10, 32))
        s.state = "idle"
        resolve.label_sessions([s], home="/h", now=NOW)
        it = {"kind": "session", "session": s, "attention": False}
        wide = tui.left_text(it, 60, "/h", False)
        mid = tui.left_text(it, 50, "/h", False)
        narrow = tui.left_text(it, 40, "/h", False)
        self.assertIn("untitled" + SEP + "a-long-folder-name" + SEP + "started 10:32", wide)
        self.assertIn("untitled" + SEP + "a-long-folder-name" + SEP + "10:32", mid)
        self.assertIn("10:32 in a-long-folder-name", narrow)
        for text in (wide, mid, narrow):
            self.assertNotIn("\u2026", text)
        # The left pane at 80 columns (24 wide): a short folder is not cut.
        s.cwd = "/h/cck"
        resolve.label_sessions([s], home="/h", now=NOW)
        self.assertIn("10:32 in cck", tui.left_text(it, 24, "/h", False))

    def test_panel_has_no_id(self):
        s = sess("abcdef12-0000-4000-8000-000000000009", "/h/x", None,
                 ms(2026, 12, 9, 10, 32))
        s.state, s.pending, s.kind = "idle", {"+": 0, "-": 0, "?": 0}, "interactive"
        resolve.label_sessions([s], home="/h", now=NOW)
        for w in (80, 120):
            text = " ".join(t for t, _ in tui.session_panel(s, None, "/h", w))
            self.assertNotIn("abcdef12", text)
            self.assertIn("untitled" + SEP + "x", text)


class DiskNoteTest(unittest.TestCase):
    def test_long_session_name_is_not_cut_in_the_note(self):
        from cck import disk
        it = disk.DiskItem(id="version:1", kind="version", label="Claude Code 1",
                           path="/x", why_not="used by session plugin-toggle-scope-display")
        for w in (80, 120):
            text = tui.disk_row_text(it, 10, w - 27)
            self.assertNotIn("\u2026", text)
            self.assertTrue("used by a session" in text or "in use" in text, text)
        # The panel keeps the name.
        self.assertIn("plugin-toggle-scope-display",
                      " ".join(t for t, _ in tui.disk_panel(it, 10, 80)))


class NoIdOnScreenTest(Base):
    """Every TUI screen and CLI text output of the fixtures, without a
    session id or uuid."""

    def screens(self, app, w):
        out = ["\n".join(app.render(40, w))]
        if app.overlay is not None:
            out.append(app.overlay[0] + "\n" + "\n".join(app.overlay[1]))
        return out

    def test_tui_screens(self):
        for w in (80, 120):
            app = tui.App(self.home)
            sel = [i for i, it in enumerate(app.items) if it["sel"]]
            for i in sel:
                app.overlay, app.focus, app.left_sel = None, "left", i
                for text in self.screens(app, w):
                    assert_no_ids(self, text, (w, i))
                kind = app.items[i]["kind"]
                if kind not in ("session", "project", "remote"):
                    continue
                for key in ("e", "t"):
                    app.overlay = None
                    app.handle_key(key)
                    for text in self.screens(app, w):
                        assert_no_ids(self, text, (w, i, key))
                app.overlay = None
                if kind != "session":
                    continue
                app.focus = "right"
                rows = app.right_rows(w)
                for j, r in enumerate(rows):
                    if r["kind"] != "node":
                        continue
                    app.overlay, app.right_sel = None, j
                    app.handle_key("e")
                    for text in self.screens(app, w):
                        assert_no_ids(self, text, (w, i, "right e", j))

    def test_cli_text(self):
        home_t = F.SID_HOME
        for argv in (["sessions"], ["hooks", "--session", home_t[:8]],
                     ["hooks", "--dir", self.home], ["mcp", "--dir", self.server],
                     ["context", home_t[:8]], ["tokens", "--session", F.SID_BG[:8]],
                     ["tokens", "--session", home_t[:8], "--turns", "--results"],
                     ["inventory", "--session", F.SID_BG[:8]], ["disk"], ["remote"]):
            code, text = run(argv)
            assert_no_ids(self, text, argv)


class SessionByNameTest(Base):
    def titled(self, sid, cwd, title):
        F.append_records(self.fx.transcript(cwd, sid), [
            {"type": "custom-title", "customTitle": title, "sessionId": sid}])

    def test_live_session_by_name(self):
        data = run_json(["tokens", "--session", "hpcjudge-deploy-systemtest-prep", "--json"])
        self.assertEqual(data["session"], F.SID_BG)
        self.assertEqual(data["name"], "hpcjudge-deploy-systemtest-prep")   # next to the id
        code, text = run(["hooks", "--session", "ubuntu-77"])
        self.assertEqual(code, 0)
        self.assertIn("session: ubuntu-77", text)
        code, text = run(["context", "ubuntu-77"])
        self.assertEqual(code, 0)
        data = run_json(["inventory", "--session", "ubuntu-77", "--json"])
        self.assertEqual(data["session"], F.SID_HOME)
        self.assertEqual(data["name"], "ubuntu-77")

    def test_ids_still_work(self):
        self.assertEqual(run_json(["tokens", "--session", F.SID_BG, "--json"])["session"],
                         F.SID_BG)

    def test_ended_session_by_title(self):
        self.titled(F.SID_OLD, self.home, "old work")
        self.changed()
        data = run_json(["tokens", "--session", "old work", "--json"])
        self.assertEqual(data["session"], F.SID_OLD)

    def test_unknown_name(self):
        with unittest.mock.patch.object(sys, "stderr"):
            code, _ = run(["tokens", "--session", "no such session"])
        self.assertEqual(code, 1)

    def test_same_name_is_ambiguous_and_listed(self):
        self.titled(F.SID_HOME, self.home, "same")
        self.titled(F.SID_BG, self.server, "same")
        self.changed()
        _, text = run(["sessions"])
        self.assertIn("same" + SEP + "~", text)
        self.assertIn("same" + SEP + "hpc-arena-server", text)
        err = []
        with unittest.mock.patch.object(sys, "stderr") as stderr:
            stderr.write.side_effect = err.append
            code, _ = run(["hooks", "--session", "same"])
        self.assertEqual(code, 1)
        msg = "".join(err)
        self.assertIn("2 sessions are named 'same'", msg)
        self.assertIn("same" + SEP + "~", msg)
        self.assertIn("same" + SEP + "hpc-arena-server", msg)
        assert_no_ids(self, msg, "ambiguous")
        # The label cck shows picks one.
        data = run_json(["tokens", "--session", "same" + SEP + "hpc-arena-server",
                         "--json"])
        self.assertEqual(data["session"], F.SID_BG)

    def test_tui_left_pane_tells_same_names_apart(self):
        self.titled(F.SID_HOME, self.home, "same")
        self.titled(F.SID_BG, self.server, "same")
        self.changed()
        app = tui.App(self.home)
        lines = [tui.left_text(it, 40, self.home, False).strip() for it in app.items
                 if it["kind"] == "session"]
        self.assertEqual(len(lines), 2)
        self.assertNotEqual(lines[0].split("  ")[0], lines[1].split("  ")[0])


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
