"""Pure render functions of cck.tui, no terminal needed."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import model as M  # noqa: E402
from cck import tui  # noqa: E402

W, H = 80, 24


def st(name="superpowers", mark="G", src="user", version="7.0.2", count=48, tokens=2100):
    p = M.Plugin(id=name + "@m", name=name, marketplace="m", version=version)
    return M.PluginState(plugin=p, mark=mark, src=src, usage=M.Usage(count=count),
                         tokens=tokens, skills=[], effective=True)


class FormatTest(unittest.TestCase):
    def test_fit_and_width(self):
        self.assertEqual(tui.fit("abc", 5), "abc  ")
        self.assertEqual(tui.fit("abcdef", 4), "abc…")
        self.assertEqual(tui.dwidth(tui.fit("學習工具abc", 5)), 5)
        self.assertEqual(tui.fit("a\tb\x1bc", 6), "a b c ")
        self.assertEqual(tui.fit("x", 0), "")

    def test_values(self):
        self.assertEqual(tui.fmt_version("99f40fddc9a3"), "99f40fd")
        self.assertEqual(tui.fmt_version(M.UNKNOWN), "unk")
        self.assertEqual(tui.fmt_version(M.NA), "·")
        self.assertEqual(tui.fmt_tokens(2100), "2.1k")
        self.assertEqual(tui.fmt_tokens(848), "848")
        self.assertEqual(tui.fmt_tokens(M.NA), "·")
        self.assertEqual(tui.fmt_tokens(M.UNKNOWN), "unk")
        self.assertEqual(tui.fmt_count(M.Usage()), "unk")
        self.assertEqual(tui.fmt_count(M.Usage(count=0)), "0x")
        self.assertEqual(tui.fmt_mark(M.UNKNOWN), "unk")
        self.assertEqual(tui.fmt_mark("x"), "[x]")
        for layer, abbr in M.SRC_ABBR.items():
            self.assertEqual(tui.fmt_src(layer), abbr)
            self.assertEqual(len(abbr), 4)
        self.assertEqual(tui.fmt_src(M.UNKNOWN), "unk")
        self.assertEqual(tui.fmt_state("blocked"), "blkd")
        self.assertEqual(tui.fmt_pending(M.UNKNOWN), "pending unk")
        self.assertEqual(tui.fmt_pending({"+": 2, "-": 1, "?": 0}), "pending +2 -1")

    def test_short_path(self):
        self.assertEqual(tui.short_path("/home/u", "/home/u"), "~")
        self.assertEqual(tui.short_path("/home/u/service/hpc-arena-server", "/home/u", 20),
                         "~/s/hpc-arena-server")
        self.assertLessEqual(len(tui.short_path("/a/b/" + "x" * 50, "/home/u", 20)), 20)

    def test_plugin_rows(self):
        rw = 53
        self.assertEqual(len(tui.plugin_header(rw)), rw)
        row = tui.plugin_row_text(st(), rw)
        self.assertEqual(len(row), rw)
        self.assertTrue(row.startswith(" [G] superpowers"))
        self.assertIn("48x", row)
        self.assertIn("2.1k", row)
        self.assertTrue(row.rstrip().endswith("user"))
        unk = tui.plugin_row_text(st(mark=M.UNKNOWN, src=M.UNKNOWN, version=M.UNKNOWN,
                                     count=M.UNKNOWN, tokens=M.UNKNOWN), rw)
        self.assertNotIn(" 0", unk)
        self.assertIn("unk", unk)
        lsp = tui.plugin_row_text(st(name="lua-lsp", mark=" ", tokens=M.NA, count=0), rw)
        self.assertIn("·", lsp)
        self.assertIn("[ ]", lsp)

    def test_overview_rows_expand_and_search(self):
        s = st()
        s.skills = [M.Skill(name="superpowers:brainstorming", short="brainstorming",
                            description="creative work", override="on")]
        ov = M.Overview(dir="/x", is_home=False, states=[s, st(name="lua-lsp")])
        rows = tui.overview_rows(ov, set(), 53)
        self.assertEqual([r["kind"] for r in rows], ["plugin", "plugin"])
        rows = tui.overview_rows(ov, {"superpowers@m"}, 53)
        self.assertEqual(rows[1]["kind"], "skill")
        self.assertIn("brainstorming", rows[1]["text"])
        self.assertIn("on", rows[1]["text"])
        rows = tui.overview_rows(ov, set(), 53, query="CREATIVE")
        self.assertEqual([r["kind"] for r in rows], ["plugin", "skill"])
        rows = tui.overview_rows(ov, set(), 53, query="nothing-here")
        self.assertEqual(rows[0]["kind"], "empty")
        for r in rows:
            self.assertLessEqual(tui.dwidth(r["text"]), 53)

    def test_session_rows(self):
        sess = M.Session(session_id="abc", short_id="abc", cwd="/x")
        exp = M.ExpectedSkills(cwd="/x", skills=[
            M.Skill(name="p:a", short="a", plugin_id="p@m", source=M.LAYER_USER),
            M.Skill(name="u", short="u", source=M.LAYER_SKILLS)])
        det = M.SessionDetail(session=sess, loaded=["u", "p:b"], expected=exp, diffs=[
            M.SkillDiff("p:a", "+", M.LAYER_USER, "would appear"),
            M.SkillDiff("p:b", "-", M.LAYER_LOCAL, "off here")])
        rows = tui.session_rows(det, 53)
        names = [(r["text"][1:3].strip(), r["name"]) for r in rows]
        self.assertEqual(names, [("+", "p:a"), ("-", "p:b"), ("", "u")])
        self.assertIn("skls", rows[2]["text"])
        self.assertIn("locl", rows[1]["text"])
        for r in rows:
            self.assertEqual(tui.dwidth(r["text"]), 53)
        unknown = tui.session_rows(M.SessionDetail(session=sess), 53)
        self.assertIn("unknown", unknown[0]["text"])
        self.assertIn("unknown", tui.session_summary(M.SessionDetail(session=sess)))


class AppRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = F.build()

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def setUp(self):
        self.env = self.fx.patched()
        self.env.__enter__()
        self.addCleanup(self.env.__exit__, None, None, None)
        self.app = tui.App(self.fx.home)

    def check(self, lines, h=H, w=W):
        self.assertEqual(len(lines), h)
        for ln in lines:
            self.assertLessEqual(tui.dwidth(ln), w, repr(ln))
        return "\n".join(lines)

    def test_initial_screen(self):
        text = self.check(self.app.render(H, W))
        self.assertIn("PROJECTS", text)
        self.assertIn("SESSIONS", text)
        self.assertIn("st  plugin", text)
        self.assertIn("[G] superpowers", text)
        self.assertIn("project = user", text)       # home shown explicitly
        self.assertIn(tui.LEGEND_HOME, text)          # home: [G] means "on here"
        self.assertIn(tui.KEYS_LINE, text)
        self.assertIn("pending +2 -1", text)
        for line in self.app.render(H, W):
            self.assertEqual(tui.dwidth(line), W)

    def test_keys_and_views(self):
        a = self.app
        a.handle_key("tab")
        self.assertEqual(a.focus, "right")
        row = a.selected_row()
        self.assertEqual(row["kind"], "plugin")
        while a.selected_row()["state"].plugin.name != "superpowers":
            a.handle_key("j")
        a.handle_key("enter")
        text = self.check(a.render(H, W))
        self.assertIn("brainstorming", text)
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
        self.assertNotIn("[G] superpowers", text)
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
        self.assertIn("session dd3e603b", text)
        self.assertIn("act", text)
        self.assertIn(tui.LEGEND_SESSION, text)
        self.assertIn("frontend-design:frontend-design", text)
        # narrow pane: abbreviated split; MCP stays in the description bar
        self.assertIn("loaded 9 (7 exp + 1 bndl + 1 other), pending -2", text)
        self.assertIn("MCP pending: playwright; failed: context7", text)
        self.assertIn("mcp: 1 pend 1 fail", tui.session_summary(a.current_detail()))
        a.handle_key("t")
        text = self.check(a.render(H, W))
        self.assertIn("tmux info", text)
        a.handle_key("x")
        a.handle_key("enter")
        self.assertEqual(a.focus, "right")
        self.assertEqual(a.selected_row()["kind"], "sskill")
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


class LiveTmuxRegressionTest(unittest.TestCase):
    """Render bugs found by driving the real TUI in tmux (80x24, 60x14, 120x40)."""

    @classmethod
    def setUpClass(cls):
        cls.fx = F.build()

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def setUp(self):
        self.env = self.fx.patched()
        self.env.__enter__()
        self.addCleanup(self.env.__exit__, None, None, None)
        self.app = tui.App(self.fx.home)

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

    def test_help_scrolls_to_the_end(self):
        # Help was cut off at 80x24: "q quit" and the marks were unreachable.
        a = self.app
        a.handle_key("h")
        text = self.check(a.render(H, W))
        self.assertIn("j/k scroll", text)
        self.assertNotIn(tui.CLOSE_TEXT, text)
        seen = ""
        for _ in range(60):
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
        # was "vunk"; no sessions file and no version in the transcript
        from unittest import mock
        with mock.patch.object(tui.sources, "transcript_version",
                               return_value=M.UNKNOWN):
            self.app = tui.App(self.fx.home)
            self.goto_session(F.SID_BG)
            text = self.check(self.app.render(H, W))
        self.assertNotIn("vunk", text)
        self.assertIn("ver unk", text)

    def test_session_title_version_from_transcript(self):
        # no sessions/<pid>.json: the version comes from the transcript
        self.goto_session(F.SID_BG)
        text = self.check(self.app.render(H, W))
        self.assertIn("v" + F.CC_VERSION, text)
        self.assertNotIn("ver unk", text)

    def test_empty_search_row_not_marked(self):
        a = self.app
        a.handle_key("/")
        for c in "zzzz":
            a.handle_key(c)
        lines = a.render(H, W)
        text = self.check(lines)
        self.assertIn("no plugin or skill matches", text)
        self.assertFalse(any("│> no plugin" in ln for ln in lines))
        self.assertIsNone(a.highlight(H, W))
        a.handle_key("esc")
        self.goto_session(F.SID_BG)
        a.handle_key("/")
        for c in "zzzz":
            a.handle_key(c)
        text = self.check(a.render(H, W))
        self.assertIn("no skill in this session matches", text)

    def test_narrow_plugin_table_keeps_src(self):
        a = self.app
        for h, w in [(14, 60), (16, 70)]:
            text = self.check(a.render(h, w), h, w)
            self.assertRegex(text, r" src +│")
            self.assertIn("user│", text)
        for rw in range(36, 120):
            self.assertTrue(tui.plugin_header(rw).rstrip().endswith("src"), rw)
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

    def test_legend_and_keys_fit_at_minimum_width(self):
        a = self.app
        text = self.check(a.render(14, 60), 14, 60)
        self.assertIn(tui.LEGEND_HOME_TINY, text)       # ~: [G] means "on here"
        self.assertIn(tui.LEGEND_TAIL, text)            # unk and · on the border
        self.assertIn(tui.KEYS_LINE_SHORT, text)
        a.left_sel = [i for i, it in enumerate(a.items) if it["kind"] == "project"
                      and it["project"].path == self.fx.projects["server"]][0]
        self.assertIn(tui.LEGEND_PLUGINS_TINY, self.check(a.render(14, 60), 14, 60))
        self.goto_session(F.SID_BG)
        text = self.check(a.render(14, 60), 14, 60)
        self.assertIn(tui.LEGEND_SESSION_SHORT, text)
        a.handle_key("/")
        self.assertIn(tui.SEARCH_KEYS_LINE_SHORT, self.check(a.render(14, 60), 14, 60))
        for short in (tui.LEGEND_PLUGINS_TINY, tui.LEGEND_SESSION_SHORT,
                      tui.KEYS_LINE_SHORT, tui.SEARCH_KEYS_LINE_SHORT):
            self.assertLessEqual(tui.dwidth(short), 60 - 3)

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
        self.assertIn("working...", busy[-5])
        self.assertEqual(busy[-1], lines[-1])

    def test_wide_left_pane(self):
        text = self.check(self.app.render(40, 120), 40, 120)
        self.assertIn("~/service/hpc-arena-server", text)


class CursesPtyTest(unittest.TestCase):
    """Start the real curses UI in a pseudo terminal, resize it, quit."""

    def test_run_resize_quit(self):
        try:
            import fcntl
            import pty
            import select
            import signal
            import struct
            import subprocess
            import termios
            import time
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


if __name__ == "__main__":
    unittest.main()
