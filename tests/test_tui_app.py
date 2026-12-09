"""The TUI App driven by keys: screens, overlays, sizes, paging, the real
curses UI in a pseudo terminal and the ASCII fallback."""

import os
import select
import signal
import struct
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import ROOT, Base, goto, select_item, st  # noqa: E402
from cck import tui  # noqa: E402
from cck import model as M  # noqa: E402


W, H = 80, 24


class SharedHomeApp:
    """One fake HOME per class (read-only use) and a fresh App per test."""

    @classmethod
    def setUpClass(cls):
        cls.fx = F.build()

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def setUp(self):
        self.enterContext(self.fx.patched())
        self.app = tui.App(self.fx.home)


class AppRenderTest(SharedHomeApp, unittest.TestCase):
    def check(self, lines, h=H, w=W):
        self.assertEqual(len(lines), h)
        for ln in lines:
            self.assertLessEqual(tui.dwidth(ln), w, repr(ln))
        return "\n".join(lines)

    def test_initial_screen(self):
        text = self.check(self.app.render(H, W))
        self.assertIn("PROJECTS", text)
        self.assertIn("SESSIONS", text)
        # the right pane: what it is, the context, the point, the columns
        self.assertIn("Project · home · ~", text)
        self.assertRegex(text, r"│   name +state +\u25bctokens")
        self.assertIn("Plugins (10)", text)
        self.assertIn("tokens at start: not measured", text)   # why, never "unk"
        # home: the panel says what it is, the point, then facts (e: in full)
        self.assertIn("~  \u00b7  home", text)
        self.assertIn("local settings: context7 off here", text)
        self.assertNotIn("no 'on here'", text)
        self.assertIn("enter/→ open", text)          # keys for the list
        self.assertIn("? help", text)
        # one line per session; "!" before the state: it needs a restart
        self.assertRegex(text, r"ubuntu-77 +! busy│")
        self.assertNotIn("restart adds", text)       # that is in the bottom panel
        for line in self.app.render(H, W):
            self.assertEqual(tui.dwidth(line), W)

    def test_keys_and_views(self):
        a = self.app
        a.handle_key("tab")
        self.assertEqual(a.focus, "right")
        row = a.selected_row()
        self.assertEqual(row["kind"], "node")
        goto(a, "Skills", "superpowers")
        a.handle_key("enter")
        text = self.check(a.render(H, W))
        self.assertIn("brainstorming", text)
        self.assertIn("‹ Skills › superpowers", text)
        a.handle_key("e")
        self.assertIsNotNone(a.overlay)
        self.assertIn("explain", self.check(a.render(H, W)))
        a.handle_key("x")
        self.assertIsNone(a.overlay)
        a.handle_key("/")
        for c in "pdf":
            a.handle_key(c)
        text = self.check(a.render(H, W))
        self.assertIn("search: pdf_", text)
        self.assertIn("pdf", text)
        self.assertNotIn("brainstorming", text)
        a.handle_key("esc")
        self.assertEqual(a.query, "")
        a.handle_key("h")
        self.assertIn("Keys", self.check(a.render(H, W)))
        a.handle_key("x")
        a.handle_key("q")
        self.assertTrue(a.done)

    def test_session_detail(self):
        a = self.app
        while a.current() is None or a.current()["kind"] != "session" or \
                a.current()["session"].session_id != F.SID_BG:
            a.handle_key("down")
        text = self.check(a.render(H, W))
        self.assertIn("Session · hpcjudge-deploy-systemtest-prep", text)
        self.assertIn("state", text)
        self.assertIn("t tmux", text)            # keys for a session in the list
        self.assertIn("Needs attention (", text)
        self.assertIn("! ", text.split("\n")[3])   # line 3: the point, in warn
        # the session's skill summary is still made for the CLI and e
        self.assertIn("loaded 9 (7 exp + 1 bndl + 1 other), restart drops 2",
                      tui.session_summary(a.current_detail(), 60))
        # the bottom panel: name, state, folder; the restart; MCP trouble and id
        panel = [x.strip("│ ") for x in text.split("├")[1].splitlines()[1:4]]
        self.assertEqual(panel[0], "hpcjudge-deploy-systemtest-prep  ·  blocked  ·  "
                         "~/service/hpc-arena-server")
        self.assertEqual(panel[1], "! restart to apply the settings: drops 2 skills")
        self.assertTrue(panel[2].startswith("MCP: 1 pending, 1 failed  ·  background"),
                        panel)
        self.assertIn("MCP: 1 pending, 1 failed", tui.session_summary(a.current_detail()))
        self.assertIn("mcp: 1 pend 1 fail", tui._session_summary(a.current_detail(), True))
        a.handle_key("t")
        text = self.check(a.render(H, W))
        self.assertIn("tmux info", text)
        a.handle_key("x")
        a.handle_key("enter")
        self.assertEqual(a.focus, "right")
        self.assertEqual(a.selected_row()["node"].name, "Needs attention")
        a.handle_key("enter")
        self.assertEqual(a.selected_row()["kind"], "node")
        self.assertTrue(a.selected_row()["node"].attention)
        a.handle_key("e")
        self.assertIn("explain", self.check(a.render(H, W)))

    def test_sizes_never_overflow(self):
        a = self.app
        for h, w in [(24, 80), (14, 60), (13, 59), (5, 20), (1, 1), (50, 200), (30, 100)]:
            lines = a.render(h, w)
            self.assertEqual(len(lines), h)
            for ln in lines:
                self.assertLessEqual(tui.dwidth(ln), w)
        self.assertIn("too small", a.render(10, 40)[0])
        a.handle_key("tab")
        for _ in range(40):
            a.handle_key("down")
        self.check(a.render(H, W))
        self.assertIsNotNone(a.highlight(H, W))

    def test_refresh(self):
        self.app.handle_key("r")
        self.assertEqual(self.app.status, "reloaded")
        self.check(self.app.render(H, W))


class LiveTmuxRegressionTest(SharedHomeApp, unittest.TestCase):
    """Render bugs found by driving the real TUI in tmux (80x24, 60x14, 120x40)."""

    def check(self, lines, h=H, w=W):
        self.assertEqual(len(lines), h)
        for ln in lines:
            self.assertEqual(tui.dwidth(ln), w, repr(ln))
        return "\n".join(lines)

    def goto_session(self, sid):
        a = self.app
        a.focus = "left"
        while a.current() is None or a.current()["kind"] != "session" or \
                a.current()["session"].session_id != sid:
            a.handle_key("down")

    def test_session_name_in_header_and_description(self):
        # The left pane labels it ubuntu-77: the header and the description
        # bar name it too, next to the id.
        self.goto_session(F.SID_HOME)
        a = self.app
        self.assertIn("Session · ubuntu-77 · ~", a.right_title(120))
        self.assertTrue(a.detail_text(400).startswith("ubuntu-77  ·  busy  ·  ~ "),
                        a.detail_text(400))
        self.assertNotIn("7a1c0de2", a.detail_text(400))   # no id on screen
        # a background session is named too (claude agents)
        select_item(a, "session", lambda it: it["session"].session_id == F.SID_BG)
        self.assertIn("Session · hpcjudge-deploy-systemtest-prep · ~/service/hpc-arena-server",
                      a.right_title(120))

    def test_search_shows_the_end_of_a_long_query(self):
        a = self.app
        a.handle_key("/")
        for ch in "superpowers writing plans brainstorming":
            a.handle_key(ch)
        title = a.right_title(56)
        self.assertEqual(tui.dwidth(title), 56)
        self.assertTrue(title.rstrip().endswith("brainstorming_"), title)
        self.assertIn("/ search: …", title)
        a.handle_key("enter")   # done typing: half the width, still the end
        self.assertTrue(a.right_title(56).rstrip().endswith("brainstorming"))

    def test_overview_fold_marks_and_group_explain(self):
        a = self.app
        a.focus = "right"
        rows = a.right_rows(W)
        # rows with items below them have the ▸ mark, at the top level all
        self.assertTrue(all(r["text"].startswith(tui.CLOSED_MARK) for r in rows
                            if r["kind"] == "node"), [r["text"] for r in rows])
        row = goto(a, "Skills", "anthropic-skills", width=W)
        self.assertTrue(row["text"].startswith(tui.CLOSED_MARK), row["text"])
        self.assertEqual(row["text"].index("anthropic-skills"), tui.INV_LEAD)
        a.handle_key("e")
        self.assertIsNotNone(a.overlay)
        text = " ".join(a.overlay[1])
        self.assertIn("Below it (enter shows them)", text)
        self.assertIn("docs", text)
        self.assertNotIn("select a plugin or skill", a.status)
        a.overlay = None
        a.handle_key("enter")
        rows = a.right_rows(W)
        self.assertEqual(rows[0]["kind"], "path")
        self.assertIn("docs", [r["node"].name for r in rows if r["kind"] == "node"])

    def test_help_scrolls_to_the_end(self):
        # Help was cut off at 80x24: "q quit" and the marks were unreachable.
        a = self.app
        a.handle_key("h")
        text = self.check(a.render(H, W))
        self.assertIn("j/k scroll", text)
        self.assertNotIn(tui.CLOSE_TEXT, text)
        seen = ""
        for _ in range(len(tui.HELP_TEXT) + 20):
            a.handle_key("j")
            seen += self.check(a.render(H, W))
        text = self.check(a.render(H, W))
        self.assertIn(tui.CLOSE_TEXT, text)
        self.assertIn("q              quit", seen)   # every line is reachable
        self.assertIsNotNone(a.overlay)           # j/k scroll, they do not close
        a.handle_key("k")
        self.assertIsNotNone(a.overlay)
        a.handle_key("x")
        self.assertIsNone(a.overlay)
        a.handle_key("h")
        self.assertEqual(a.overlay_top, 0)        # a new overlay starts at the top

    def test_overlay_borders_and_wrapped_paths(self):
        a = self.app
        self.goto_session(F.SID_HOME)
        a.handle_key("tab")
        a.handle_key("e")
        lines = a.render(H, W)
        text = self.check(lines)
        self.assertTrue(all(ln[0] in "┌│├└" and ln[-1] in "┐│┤┘" for ln in lines))
        self.assertNotIn("┴", text)               # overlay spans both panes
        self.assertNotIn("True", text)
        self.assertNotIn("False", text)
        # continuation lines keep their indent; paths are not split at "-"
        for ln in tui.wrap("         " + "abc/" * 20, 30)[1:]:
            self.assertTrue(ln.startswith("         "), ln)
        self.assertEqual(tui.wrap("x ~/a-b-c-d-e-f", 14), ["x", "~/a-b-c-d-e-f"])

    def test_explain_values_are_json_spelling(self):
        self.assertEqual(tui._value_text(True), "true")
        self.assertEqual(tui._value_text(False), "false")
        self.assertEqual(tui._value_text(None), "not set")
        self.assertEqual(tui._value_text(M.UNKNOWN), "unknown")
        self.assertEqual(tui._value_text("off"), "off")

    def test_session_title_unknown_version(self):
        # was "vunk"; no sessions file and no version in the transcript.
        # Round 4: the version is on the e page of the session, in words.
        with mock.patch.object(tui.sources, "transcript_version",
                               return_value=M.UNKNOWN):
            self.app = tui.App(self.fx.home)
            self.goto_session(F.SID_BG)
            text = self.check(self.app.render(H, W))
            self.app.handle_key("e")
            page = " ".join(self.app.overlay[1])
        self.assertNotIn("vunk", text)
        self.assertNotIn("ver unk", text)
        self.assertIn("Claude Code version: unknown.", page)

    def test_session_title_version_from_transcript(self):
        # no sessions/<pid>.json: the version comes from the transcript
        self.goto_session(F.SID_BG)
        text = self.check(self.app.render(H, W))
        self.assertNotIn("ver unk", text)
        self.app.handle_key("e")
        self.assertIn("Claude Code version: " + F.CC_VERSION, " ".join(self.app.overlay[1]))

    def test_empty_search_row_not_marked(self):
        a = self.app
        a.handle_key("/")
        for c in "zzzz":
            a.handle_key(c)
        lines = a.render(H, W)
        text = self.check(lines)
        self.assertIn("nothing here matches 'zzzz'", text)
        self.assertFalse(any("│> nothing" in ln for ln in lines))
        self.assertIsNone(a.highlight(H, W))
        a.handle_key("esc")
        self.goto_session(F.SID_BG)
        a.handle_key("/")
        for c in "zzzz":
            a.handle_key(c)
        text = self.check(a.render(H, W))
        self.assertIn("nothing here matches 'zzzz'", text)

    def test_narrow_plugin_table_keeps_src(self):
        # The plugin table (Unused plugins) keeps its source column.
        a = self.app
        select_item(a, "tool", lambda it: it["tool"] == "unused")
        text = self.check(a.render(14, 60), 14, 60)     # 38 columns: codes
        self.assertRegex(text, r" src +│")
        text = self.check(a.render(16, 78), 16, 78)     # 51 columns: words
        self.assertRegex(text, r" source *│")
        for rw in range(36, 120):
            self.assertTrue(tui.plugin_header(rw).rstrip().endswith(
                "source" if tui.is_wide(rw) else "src"), rw)
            self.assertEqual(tui.dwidth(tui.plugin_row_text(st(), rw)), rw)
            self.assertTrue(tui.plugin_row_text(st(), rw).rstrip().endswith("user"), rw)

    def test_skill_rows_align_with_plugin_rows(self):
        rw = 53
        sk = M.Skill(name="design:accessibility-review", short="accessibility-review",
                     usage=M.Usage(count=3))
        row = tui.skill_row_text(sk, rw, M.LAYER_USER)
        prow = tui.plugin_row_text(st(count=48), rw)
        self.assertIn("accessibility-review ", row)          # was "accessibility-…"
        self.assertEqual(row.index("3x") + 2, prow.index("48x") + 3)
        self.assertEqual(row.rstrip()[-4:], "user")
        self.assertEqual(len(row), rw)
        ov = M.Skill(name="a:b", short="b", override_ignored="off")
        self.assertIn("(ignored off)", tui.skill_row_text(ov, rw, "user"))
        for w in (20, 38, 53, 77, 117):
            self.assertEqual(tui.dwidth(tui.skill_row_text(ov, w, "user")), w)

    def test_keys_fit_at_minimum_width(self):
        a = self.app
        text = self.check(a.render(14, 60), 14, 60)
        self.assertIn("? help", text)
        self.assertIn("q quit", text)
        self.goto_session(F.SID_BG)
        a.handle_key("tab")
        text = self.check(a.render(14, 60), 14, 60)
        self.assertIn("e explain", text)
        self.assertIn("q quit", text)
        a.handle_key("/")
        self.assertIn(tui.SEARCH_KEYS_LINE_SHORT, self.check(a.render(14, 60), 14, 60))
        self.assertLessEqual(tui.dwidth(tui.SEARCH_KEYS_LINE_SHORT), 60 - 3)

    def test_keys_ignored_while_too_small(self):
        a = self.app
        a.render(10, 40)
        for k in ("tab", "j", "h", "e", "/", "a"):
            a.handle_key(k)
        self.assertEqual(a.focus, "left")
        self.assertIsNone(a.overlay)
        self.assertFalse(a.searching)
        a.handle_key("q")
        self.assertTrue(a.done)

    def test_working_keeps_borders(self):
        a = self.app
        lines = a.render(H, W)
        busy = a.working(lines, W)
        self.check(busy)
        n = tui.detail_rows(H)
        self.assertIn("working...", busy[-n - 3])
        self.assertEqual(busy[-n - 2:], lines[-n - 2:])

    def test_wide_left_pane(self):
        text = self.check(self.app.render(40, 120), 40, 120)
        self.assertIn("~/service/hpc-arena-server", text)


# actionable counts come first and survive an 80-column pane
class SummaryOrderTest(Base):
    def test_visible_at_80(self):
        # Round 4: line 2 is the context size; what needs doing about the
        # project's plugins is in its bottom panel.
        app = tui.App(self.home)
        app.render(24, 80)
        text = app.detail_text(77)
        self.assertIn("not installed", text)
        self.assertIn("1 update", text)


# page and jump keys
class PageKeysTest(Base):
    def test_overlay(self):
        app = tui.App(self.home)
        app.handle_key("h")
        app.render(24, 80)
        app.handle_key("G")
        self.assertGreater(app.overlay_top, 0)
        self.assertEqual(app.overlay_top, app._overlay_max)
        app.handle_key("g")
        self.assertEqual(app.overlay_top, 0)
        app.handle_key(" ")
        page = app.overlay_top
        self.assertGreater(page, 1)
        app.handle_key("pgdn")
        self.assertEqual(app.overlay_top, min(2 * page, app._overlay_max))
        app.handle_key("b")
        app.handle_key("pgup")
        self.assertEqual(app.overlay_top, 0)
        app.handle_key("end")
        self.assertEqual(app.overlay_top, app._overlay_max)
        app.handle_key("home")
        self.assertEqual(app.overlay_top, 0)
        self.assertIsNotNone(app.overlay)

    def test_panes(self):
        app = tui.App(self.home)
        app.render(24, 80)
        sel = [i for i, it in enumerate(app.items) if it["sel"]]
        app.handle_key("G")
        self.assertEqual(app.left_sel, sel[-1])
        app.handle_key("g")
        self.assertEqual(app.left_sel, sel[0])
        app.handle_key("end")
        self.assertEqual(app.left_sel, sel[-1])
        app.handle_key("home")
        self.assertEqual(app.left_sel, sel[0])
        app.handle_key("pgdn")
        self.assertGreater(app.left_sel, sel[1] if len(sel) > 1 else sel[0] - 1)
        # Right pane of a session: end and home reach the last and first rows.
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        app.focus = "right"
        rows = app.right_rows(80)
        rsel = [i for i, r in enumerate(rows) if r["sel"]]
        app.handle_key("end")
        self.assertEqual(app.right_sel, rsel[-1])
        app.handle_key("home")
        self.assertEqual(app.right_sel, rsel[0])
        app.handle_key("pgdn")
        self.assertGreater(app.right_sel, rsel[0])
        app.handle_key("pgup")
        self.assertEqual(app.right_sel, rsel[0])

    def test_help_lists_keys(self):
        text = "\n".join(tui.HELP_TEXT)
        for k in ("pgup/pgdn", "home/end, g/G", "space/b"):
            self.assertIn(k, text)

    def test_help_covers_round2_views(self):
        text = "\n".join(tui.HELP_TEXT)
        for k in ("Tools (left pane", "Unused plugins", "Disk usage", "  x  ",
                  "    Hooks  ", "    MCP servers  ", "    System  ", "    Agents  ",
                  "claude purge", "only y deletes", "Right pane"):
            self.assertIn(k, text)


class CursesPtyTest(unittest.TestCase):
    """Start the real curses UI in a pseudo terminal, resize it, quit."""

    def test_run_resize_quit(self):
        try:
            import fcntl
            import pty
            import termios
        except ImportError:
            self.skipTest("no pty support")
        fx = F.build()
        self.addCleanup(fx.cleanup)
        before = fx.snapshot()
        master, slave = pty.openpty()

        def size(rows, cols):
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        size(24, 80)
        env = dict(os.environ, TERM="xterm", LANG="C.UTF-8", LC_ALL="C.UTF-8", **fx.env())
        proc = subprocess.Popen([os.path.join(ROOT, "bin", "cck")], stdin=slave,
                                stdout=slave, stderr=slave, env=env, cwd=fx.home,
                                start_new_session=True)
        os.close(slave)
        out = b""

        def pump(sec):
            nonlocal out
            end = time.time() + sec
            while time.time() < end:
                r, _, _ = select.select([master], [], [], 0.1)
                if r:
                    try:
                        out += os.read(master, 65536)
                    except OSError:
                        return

        def resize(rows, cols):
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            os.killpg(proc.pid, signal.SIGWINCH)
            pump(0.5)
        try:
            pump(6)
            for key in (b"\t", b"j", b"\r", b"/", b"p", b"\x1b", b"h", b"x", b"e", b"x"):
                os.write(master, key)
                pump(0.3)
            resize(8, 30)
            os.write(master, b"j")
            pump(0.3)
            resize(24, 80)
            resize(40, 120)
            os.write(master, b"q")
            proc.wait(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
            os.close(master)
        text = out.decode("utf-8", "replace")
        self.assertEqual(proc.returncode, 0, text[-2000:])
        self.assertIn("PROJECTS", text)
        self.assertIn("too small", text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(before, fx.snapshot())


class AsciiTerminalTest(unittest.TestCase):
    def test_c_locale_is_ascii(self):
        # In the C locale Python's UTF-8 mode makes getpreferredencoding()
        # say utf-8, but curses can only write ASCII there: box and marker
        # characters came out blank.
        code = ("import locale; locale.setlocale(locale.LC_ALL, ''); "
                "from cck import tui; print(tui.ascii_terminal())")
        env = {k: v for k, v in os.environ.items() if not k.startswith("LC_")}
        for loc, want in (("C", "True"), ("C.UTF-8", "False")):
            env.update(LC_ALL=loc, LANG=loc)
            out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                                 capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, want, loc)


if __name__ == "__main__":
    unittest.main()


class UxTest(SharedHomeApp, unittest.TestCase):
    """Arrow keys between panes, the detail panel, keys for the selection."""

    def test_arrows_move_between_panes(self):
        a = self.app
        a.render(H, W)
        a.handle_key("right")
        self.assertEqual(a.focus, "right")
        self.assertEqual(a.selected_row()["kind"], "node")
        a.handle_key("left")                      # top level: back to the list
        self.assertEqual(a.focus, "left")
        a.handle_key("right")
        top = a.selected_row()["node"]
        a.handle_key("right")                     # goes into it
        self.assertEqual(a.inv_path(), [top.key])
        self.assertEqual(a.right_rows(W)[0]["kind"], "path")
        a.handle_key("left")                      # back up, the same row selected
        self.assertEqual(a.focus, "right")
        self.assertEqual(a.inv_path(), [])
        self.assertIs(a.selected_row()["node"], top)
        a.handle_key("right")
        a.handle_key("backspace")                 # backspace goes up too
        self.assertEqual(a.inv_path(), [])

    def test_detail_panel_says_what_and_why(self):
        a = self.app
        a.handle_key("tab")
        goto(a, "Plugins", "superpowers")
        lines = a.render(H, W)
        n = tui.detail_rows(H)
        panel = [ln[2:-1].rstrip() for ln in lines[-n - 3:-3]]
        self.assertEqual(len(panel), 3)
        # what it is, then the key point: its state
        self.assertTrue(panel[0].startswith("superpowers  \u00b7  "), panel)
        self.assertEqual(panel[1], "on in user settings, on here")
        self.assertEqual(a._panel_roles[:2], ["head", None])
        for ln in a.detail_lines(40, 3):
            self.assertLessEqual(tui.dwidth(ln), 40)
        self.assertEqual(len(a.detail_lines(40, 1)), 1)

    def test_keys_follow_the_selection(self):
        a = self.app
        self.assertIn("enter/→ open", a.keys_text(77))
        self.assertNotIn("e explain", a.keys_text(77))
        a.handle_key("tab")
        self.assertIn("e explain", a.keys_text(77))
        self.assertIn("enter/→ open", a.keys_text(77))
        for w in (40, 57, 77):
            text = a.keys_text(w)
            self.assertLessEqual(tui.dwidth(text), w)
            self.assertTrue(text.endswith("q quit"), text)
        a.handle_key("?")
        self.assertEqual(a.overlay[0], "help")

    def test_sections_and_other_pane_selection(self):
        a = self.app
        select_item(a, "project", lambda it: it["project"].path == self.fx.projects["server"])
        rows = a.right_rows(W)
        # every level is sorted by tokens; Needs attention first when there
        names = [r["node"].name for r in rows if r["kind"] == "node"]
        self.assertEqual(names[0], "Needs attention")
        self.assertIn("Plugins", names)
        a.render(H, W)
        self.assertIsNone(a.dim_highlight(H, W))
        a.handle_key("tab")
        self.assertEqual(a.dim_highlight(H, W)[1:], (1, a._layout(H, W)[0]))
