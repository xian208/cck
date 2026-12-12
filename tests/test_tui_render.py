"""Pure render functions and constants of cck.tui: formatting, cleaning,
rows, session headers, legends and help."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import Base, run, st

from cck import model as M
from cck import resolve, tui


class FormatTest(unittest.TestCase):
    def test_fit_and_width(self):
        self.assertEqual(tui.fit("abc", 5), "abc  ")
        self.assertEqual(tui.fit("abcdef", 4), "abc…")
        self.assertEqual(tui.dwidth(tui.fit("\u5b78\u7fd2\u5de5\u5177abc", 5)), 5)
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
        self.assertEqual(tui.short_path("/home/u/service/hub-store-server", "/home/u", 20),
                         "~/s/hub-store-server")
        self.assertLessEqual(len(tui.short_path("/a/b/" + "x" * 50, "/home/u", 20)), 20)

    def test_plugin_rows(self):
        rw = 53
        self.assertEqual(len(tui.plugin_header(rw)), rw)
        row = tui.plugin_row_text(st(), rw)
        self.assertEqual(len(row), rw)
        self.assertTrue(row.startswith(" [G] superpowers"), row)
        self.assertIn("48x", row)
        self.assertIn("2.1k", row)
        self.assertTrue(row.rstrip().endswith("user"))
        unk = tui.plugin_row_text(st(mark=M.UNKNOWN, src=M.UNKNOWN, version=M.UNKNOWN,
                                     count=M.UNKNOWN, tokens=M.UNKNOWN), rw)
        self.assertNotIn(" 0", unk)
        self.assertIn("unk", unk)
        lsp = tui.plugin_row_text(st(name="lua-lsp", mark=" ", tokens=M.NA, count=0), rw)
        self.assertIn("·", lsp)
        self.assertIn("[ ] lua-lsp", lsp)


# clean() drops C1 controls and bidi controls
class CleanTest(unittest.TestCase):
    def test_controls(self):
        bad = "a\x1b[31mb\x9b31mc\x85d\u202eevil\u202cf\u2066g\u2069h\u200ei\u200fj\x7fk"
        out = tui.clean(bad)
        for ch in "\x1b\x9b\x85\u202e\u202c\u2066\u2069\u200e\u200f\x7f":
            self.assertNotIn(ch, out)
        self.assertTrue(out.startswith("a [31mb 31mc d evil f g h i j k"), out)
        # Ordinary non-ASCII text is kept.
        self.assertEqual(tui.clean("café — ok"), "café — ok")


# not-compared count at 80 columns
class NarrowSummaryTest(unittest.TestCase):
    def detail(self):
        exp = M.ExpectedSkills(cwd="/x", skills=[M.Skill(name="a%d" % i, short="a%d" % i)
                                                 for i in range(50)])
        loaded = ["a%d" % i for i in range(50)] + ["b%d" % i for i in range(20)]
        return M.SessionDetail(
            session=M.Session(session_id="s", short_id="s", cwd="/x",
                              pending={"+": 3, "-": 12, "?": 4}),
            loaded=loaded, expected=exp, bundled={"b%d" % i: None for i in range(10)},
            not_compared=[M.NotCompared("c%d" % i) for i in range(10)],
            mcp=M.McpStatus(pending=["x"], failed=[]))

    def test_left_pane_fits(self):
        d = self.detail()
        d.session.pending = {"+": 0, "-": 2, "?": 0}
        d.session.state = "waiting"
        items = tui.left_items([], [d.session], "/home/u", {})
        self.assertFalse([x for x in items if x["kind"] == "info"
                          and x.get("text", "").strip() != ""])
        row = next(x for x in items if x["kind"] == "session")
        for w in (24, 32):
            text = tui.left_text(row, w, "/home/u", False)
            self.assertEqual(tui.dwidth(text), w)
            self.assertTrue(text.endswith(" ! waiting"), text)
        # the words moved to the bottom panel
        self.assertEqual(tui.session_facts(d.session, "/home/u"),
                         ["restart drops 2 skills", "folder /x"])


# the deciding row is marked at its start and survives wrapping
class DecidesMarkerTest(Base):
    def test_overlay_at_80(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"simplify": "user-invocable-only"})
        self.changed()
        app = tui.App(self.server)
        app.overlay = None
        ex = resolve.explain("simplify", self.server)
        lines = tui.layer_lines(ex.layers, lambda p: tui.short_path(p, self.home))
        wrapped = [w for ln in lines for w in tui.wrap(ln, 76)]
        deciding = [w for w in wrapped if w.startswith("> ")]
        self.assertEqual(len(deciding), 1)
        self.assertTrue(deciding[0].startswith("> local    user-invocable-only"), deciding)
        i = wrapped.index(deciding[0])
        if i + 1 < len(wrapped) and not wrapped[i + 1].startswith(("  ", "(")):
            self.fail("continuation not indented: %r" % wrapped[i + 1])
        self.assertIn(tui.DECIDES_NOTE, wrapped)
        self.assertFalse(any("decides" == w.strip() for w in wrapped))
        screen = app.render(24, 80)
        self.assertTrue(screen)


# home legend has no [P]/[x]
class HomeLegendTest(Base):
    def test_home_legend(self):
        self.assertNotIn("[P]", tui.LEGEND_HOME)
        self.assertNotIn("[x]", tui.LEGEND_HOME)
        app = tui.App(self.home)
        app.render(24, 80)
        for r in app.right_rows(53):
            if r["kind"] == "plugin":
                self.assertNotIn(r["text"][2:10].strip(), ("on here", "off here"), r["text"])


# every plugin legend explains unk and ·; CLI text explains src
class LegendTest(Base):
    def test_constants(self):
        for legend in (tui.LEGEND_PLUGINS, tui.LEGEND_HOME, tui.LEGEND_SESSION):
            self.assertRegex(legend, r"unk=unk", legend)
            self.assertIn("·=n/a", legend)
        for code in ("user", "proj", "locl", "acct", "bltn", "skls", "bndl"):
            self.assertIn(code, tui.LEGEND_SRC)

    def test_cli_text_legends(self):
        for argv in (["overview", "--dir", self.home], ["overview", "--dir", self.server],
                     ["search", "review", "--dir", self.server], ["sessions"]):
            _, text = run(argv)
            self.assertIn(tui.LEGEND_SRC, text, argv)
            self.assertIn("unk=unknown", text, argv)


# help explains columns and src codes
class HelpColumnsTest(unittest.TestCase):
    def test_columns(self):
        # Round 4: the right pane's columns are name, state, tokens, note;
        # the plugin table's marks stay for cck's plugin tables.
        text = "\n".join(tui.HELP_TEXT)
        self.assertIn("Line 4  the columns: name, state, tokens", text)
        for word in ("[-]", "[!]", "[G]", "[x]"):
            self.assertIn(word, text)
        for legend in (tui.LEGEND_PLUGINS, tui.LEGEND_HOME):
            self.assertIn("[-]", legend)
            self.assertIn("[!]", legend)
        for word in ("on here", "off here", "account", "built-in", "not loaded: restart",
                     "still loaded: restart", "source not found", "not compared"):
            self.assertIn(word, text)


# help explains n/c, the d column and the state codes
class HelpTest(unittest.TestCase):
    def test_help_mentions_session_codes(self):
        text = "\n".join(tui.HELP_TEXT)
        for word in ("not compared", "blkd", "busy", "wait"):
            self.assertIn(word, text)


# help and legend describe "n/c" correctly
class NotComparedHelpTest(unittest.TestCase):
    def test_help(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertNotIn("N not compared", text)
        self.assertIn("names the diff could not judge (n/c)", text)
        self.assertNotIn("loaded skills the diff cannot judge", text)
        self.assertIn("n/c=not compared", tui.LEGEND_SESSION)
        for line in tui.LEGEND_SESSION.split("\n"):
            self.assertLessEqual(tui.dwidth(line), 77)
        self.assertNotIn("loaded names", tui.fmt_not_compared.__doc__)


# one word for the r key
class KeyWordingTest(unittest.TestCase):
    def test_reload(self):
        app_keys = tui.keys_line([("r", "reload"), ("q", "quit")], 80)
        for text in (app_keys, "\n".join(tui.HELP_TEXT)):
            self.assertIn("reload", text)
            self.assertNotIn("refresh", text)


if __name__ == "__main__":
    unittest.main()


# wide panes spell reasons, attention counts and plugin numbers out
class WordsTest(unittest.TestCase):

    def test_plugin_facts(self):
        text = tui.plugin_facts(st(count=1, tokens=2100))
        self.assertIn("Used 1 time.", text)
        self.assertIn("about 2.1k tokens", text)
        self.assertIn("Adds no tokens", tui.plugin_facts(st(tokens=M.NA)))
        self.assertIn(" ver ", tui.plugin_header(80))

