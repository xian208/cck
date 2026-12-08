"""Pure render functions and constants of cck.tui: formatting, cleaning,
rows, session headers, legends and help."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, run, select_item, st  # noqa: E402
from cck import resolve, tui  # noqa: E402
from cck import model as M  # noqa: E402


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
        names = [(r["text"][1:4].strip(), r["name"]) for r in rows if r["kind"] == "sskill"]
        # NEEDS ATTENTION first, then each skill under its group again
        # (plugins start closed; p:b has no known plugin here: Other).
        self.assertEqual(names, [("+", "p:a"), ("-", "p:b"), ("", "u"), ("-", "p:b")])
        skills = [r for r in rows if r["kind"] == "sskill"]
        self.assertIn("skls", skills[2]["text"])
        self.assertIn("locl", skills[1]["text"])
        for r in rows:
            self.assertEqual(tui.dwidth(r["text"]), 53)
        unknown = tui.session_rows(M.SessionDetail(session=sess), 53)
        self.assertIn("unknown", unknown[0]["text"])
        self.assertIn("unknown", tui.session_summary(M.SessionDetail(session=sess)))


# clean() drops C1 controls and bidi controls
class CleanTest(unittest.TestCase):
    def test_controls(self):
        bad = "a\x1b[31mb\x9b31mc\x85d‮evil‬f⁦g⁩h‎i‏j\x7fk"
        out = tui.clean(bad)
        for ch in "\x1b\x9b\x85‮‬⁦⁩‎‏\x7f":
            self.assertNotIn(ch, out)
        self.assertTrue(out.startswith("a [31mb 31mc d evil f g h i j k"), out)
        # Ordinary non-ASCII text is kept.
        self.assertEqual(tui.clean("café — ok"), "café — ok")


# the skill name keeps most of the row next to an override
class SkillRowNameTest(unittest.TestCase):
    def test_name_kept_at_80(self):
        for kw in ({"override": "user-invocable-only"},
                   {"override_ignored": "user-invocable-only"}):
            s = M.Skill(name="frontend-design:frontend-design", short="frontend-design",
                        **kw)
            row = tui.skill_row_text(s, 53)   # right pane at 80 columns
            self.assertIn("frontend-design", row)
            self.assertIn("user", row)
        s = M.Skill(name="p:brainstorming", short="brainstorming", override="on")
        self.assertRegex(tui.skill_row_text(s, 53), r"brainstorming +on ")


# a narrow plugin node drops its version instead of leaving a stub of it
class ContainerTitleTest(unittest.TestCase):
    def test_version_only_when_it_fits(self):
        n = M.TreeNode(key="plugin:x", kind="plugin", title="frontend-design",
                       mark=M.MARK_GLOBAL, version="1.1.1")
        self.assertEqual(tui._container_title(n, 40, "/h"), "[G] frontend-design 1.1.1")
        self.assertEqual(tui._container_title(n, 20, "/h"), "[G] frontend-design")
        self.assertEqual(tui._container_title(n, 12, "/h"), "[G] frontend-design")


# the session header adds up
class SessionSummaryTest(Base):
    def test_split_adds_up(self):
        sess = M.Session(session_id="s", short_id="s", cwd=self.home, pending={})
        exp = M.ExpectedSkills(cwd=self.home, skills=[
            M.Skill(name="a", short="a"), M.Skill(name="p:b", short="b"),
            M.Skill(name="p:c", short="c")])
        d = M.SessionDetail(session=sess, loaded=["a", "p:b", "loop", "simplify", "odd"],
                            expected=exp, mcp=M.McpStatus(),
                            bundled={"loop": M.Bundled("loop", "desc"),
                                     "simplify": M.Bundled("simplify", "desc")})
        self.assertEqual(tui.session_summary(d),
                         "loaded 5 (2 expected + 2 bundled + 1 other), pending none, mcp ok")
        self.assertEqual(tui.session_summary(d, 50),
                         "loaded 5 (2 exp + 2 bndl + 1 other), pending none")

    def test_real_session(self):
        d = self.detail(F.SID_BG)
        text = tui.session_summary(d)
        self.assertTrue(text.startswith("loaded 9 (7 expected + 1 bundled + 1 other), "
                                        "pending -2"), text)
        self.assertNotIn("diff", text)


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

    def test_header_keeps_nc(self):
        d = self.detail()
        narrow = tui._session_summary(d, True, mcp=False)
        text = tui.session_summary(d, tui.dwidth(narrow) - 1)
        self.assertEqual(text, "loaded 70, pending +3 -12 ?4, 10 n/c")
        self.assertIn("10 n/c", tui.session_summary(d, 53 - 1))

    def test_left_pane_fits(self):
        d = self.detail()
        d.session.pending = {"+": 0, "-": 2, "?": 0}
        items = tui.left_items([], [d.session], "/home/u", {}, {"s": 10})
        info = [x["text"] for x in items if x["kind"] == "info"]
        self.assertEqual(info, ["    pending -2, 10 n/c"])
        self.assertLessEqual(tui.dwidth(info[0]), tui.LEFT_NARROW)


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
        self.assertNotIn("[P]", tui.LEGEND_HOME_TINY)
        self.assertNotIn("[x]", tui.LEGEND_HOME_TINY)
        self.assertLessEqual(len(tui.LEGEND_HOME_TINY), tui.MIN_W - 3)
        app = tui.App(self.home)
        self.assertIn(tui.LEGEND_HOME_TINY, "\n".join(app.render(24, 60)))


# every plugin legend variant keeps every mark
class LegendMarksTest(Base):
    MARKS = ("[G]", "[P]", "[x]", "[ ]", "[=]", "[-]", "[!]", "*")

    def test_each_width(self):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        for width in range(60, 81):
            lines = app.render(24, width)
            legend = lines[-3]
            for mark in self.MARKS:
                self.assertIn(mark, legend, (width, legend))
            self.assertLessEqual(tui.dwidth(legend), width)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_PLUGINS_TINY), 57)


# legends say what "unk" means
class LegendUnkTest(unittest.TestCase):
    def test_unk_explained(self):
        self.assertIn("unk=unknown", tui.LEGEND_SESSION)
        self.assertIn("unk=unkn", tui.LEGEND_SESSION_SHORT)   # not "unk=?"
        self.assertIn("unk=unknown", tui.LEGEND_HOME)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_HOME_TINY), 57)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION_SHORT), 57)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION), 77)


# every plugin legend explains unk and ·; CLI text explains src
class LegendTest(Base):
    def test_constants(self):
        for legend in (tui.LEGEND_PLUGINS, tui.LEGEND_PLUGINS_SHORT, tui.LEGEND_HOME,
                       tui.LEGEND_SESSION, tui.LEGEND_SESSION_SHORT):
            self.assertRegex(legend, r"unk=unk", legend)
            self.assertIn("·=n/a", legend)
        for legend in (tui.LEGEND_HOME, tui.LEGEND_HOME_TINY, tui.LEGEND_SESSION_SHORT,
                       tui.LEGEND_PLUGINS_TINY):
            self.assertNotIn("unk=?", legend)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_PLUGINS_SHORT), 77)
        for tiny in (tui.LEGEND_PLUGINS_TINY, tui.LEGEND_HOME_TINY, tui.LEGEND_SESSION_SHORT):
            self.assertLessEqual(tui.dwidth(tiny), tui.MIN_W - 3)
        for code in ("user", "proj", "locl", "acct", "bltn", "skls", "bndl"):
            self.assertIn(code, tui.LEGEND_SRC)

    def test_every_rendered_plugin_legend_explains_unk(self):
        app = tui.App(self.home)
        for start in (self.home, self.server):
            select_item(app, "project", lambda it: it["project"].path == start)
            for w in (60, 70, 80, 100, 120):
                text = "\n".join(app.render(24, w))
                self.assertIn("unk=unk", text, (start, w))
                self.assertIn("·=n/a", text, (start, w))

    def test_cli_text_legends(self):
        for argv in (["overview", "--dir", self.home], ["overview", "--dir", self.server],
                     ["search", "review", "--dir", self.server], ["sessions"]):
            _, text = run(argv)
            self.assertIn(tui.LEGEND_SRC, text, argv)
            self.assertIn("unk=unknown", text, argv)


# help explains columns and src codes
class HelpColumnsTest(unittest.TestCase):
    def test_columns(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertIn("Columns", text)
        for word in ("act", "exp", "uses", "tok", "skls", "acct", "bltn", "bndl", "locl",
                     "[-]", "[!]"):
            self.assertIn(word, text)
        for legend in (tui.LEGEND_PLUGINS, tui.LEGEND_HOME, tui.LEGEND_PLUGINS_SHORT,
                       tui.LEGEND_PLUGINS_TINY, tui.LEGEND_HOME_TINY):
            self.assertIn("[-]", legend)
            self.assertIn("[!]", legend)
        self.assertLessEqual(len(tui.LEGEND_HOME_TINY), 57)


# help explains n/c, the d column and the state codes
class HelpTest(unittest.TestCase):
    def test_help_mentions_session_codes(self):
        text = "\n".join(tui.HELP_TEXT)
        for word in ("n/c", "not compared", "blkd", "busy", "wait", "  d "):
            self.assertIn(word, text)


# help and legend describe "n/c" correctly
class NotComparedHelpTest(unittest.TestCase):
    def test_help(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertNotIn("N not compared", text)
        self.assertIn("n/c     not compared", text)
        self.assertIn("expected but possibly not loaded", text)
        self.assertNotIn("loaded skills the diff cannot judge", text)
        self.assertIn("n/c=not compared", tui.LEGEND_SESSION)
        self.assertIn("n/c=not compared", tui.LEGEND_SESSION_SHORT)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION), 77)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION_SHORT), tui.MIN_W - 3)
        self.assertNotIn("loaded names", tui.fmt_not_compared.__doc__)


# one word for the r key
class KeyWordingTest(unittest.TestCase):
    def test_reload(self):
        for text in (tui.KEYS_LINE, tui.KEYS_LINE_SHORT, "\n".join(tui.HELP_TEXT)):
            self.assertIn("reload", text)
            self.assertNotIn("refresh", text)


if __name__ == "__main__":
    unittest.main()
