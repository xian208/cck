"""The session view in the TUI: the tree, its rows and filter, the header
and SESSIONS pane counts, and a description bar that says what a row
does, never its status."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import LISTING_AT, LK_SKILLS, Base, select_item  # noqa: E402
from cck import resolve, tui  # noqa: E402
from cck import model as M  # noqa: E402


# Words that belong to a row's status, not to what it does.
STATUS_WORDS = ("appears after reload", "disappears after reload", "not compared",
                "skillOverrides", "Override:", "Used ", "Shadowed", "seen in",
                "turned off here", "on in user settings")


class RenderTest(Base):
    def app_at(self, sid):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == sid)
        app.focus = "right"
        app.right_sel = app._first_right(0)
        return app

    def select(self, app, name):
        rows = app.right_rows(80)
        app.right_sel = [i for i, r in enumerate(rows) if r.get("name") == name
                         or r.get("key") == name][0]
        return rows[app.right_sel]

    def check(self, app, h, w):
        lines = app.render(h, w)
        self.assertEqual(len(lines), h)
        for ln in lines:
            self.assertEqual(tui.dwidth(ln), w, ln)
        return lines

    def test_80_and_120_columns(self):
        for h, w in ((24, 80), (30, 120)):
            app = self.app_at(F.SID_HOME)
            lines = self.check(app, h, w)
            text = "\n".join(lines)
            self.assertIn("status", lines[3])
            self.assertIn("▾ NEEDS ATTENTION (4)", text)
            self.assertIn("+2-1n/c1", text)   # attention counts fit the column
            # two columns of indent per level
            rows = app.right_rows(app._layout(h, w)[1])
            for r in rows:
                body = r["text"][5:]
                if r["kind"] == "snode":
                    indent = len(body) - len(body.lstrip(" "))
                    want = 0 if r["key"].startswith("group:") else 2
                    self.assertEqual(indent, want, r["text"])
                elif r["kind"] == "sskill":
                    indent = len(body) - len(body.lstrip(" "))
                    self.assertEqual(indent, 2 if r["parent"].startswith("group:") else 4,
                                     r["text"])

    def test_plugins_and_bundled_start_closed(self):
        # The first screen is attention, one Bundled row and the plugin
        # list: a plugin's attention rows are already in NEEDS ATTENTION.
        app = self.app_at(F.SID_HOME)
        rows = {r["key"]: r for r in app.right_rows(120) if r["kind"] == "snode"}
        self.assertFalse(rows["plugin:" + F.LEARNING_KIT]["open"])    # has a "+"
        self.assertIn("+", rows["plugin:" + F.LEARNING_KIT]["text"])  # still counted
        self.assertFalse(rows["plugin:" + F.SUPERPOWERS]["open"])
        self.assertFalse(rows["group:bundled"]["open"])
        self.assertTrue(rows["group:attention"]["open"])
        self.assertTrue(rows["group:plugins"]["open"])
        # a closed node still shows its counts
        self.assertIn("2/2", rows["plugin:" + F.SUPERPOWERS]["text"])

    def test_description_bar_says_what_it_does(self):
        app = self.app_at(F.SID_BG)
        row = self.select(app, "frontend-design:frontend-design")
        bar = app.detail_text(400)
        # the row already shows the plugin; the bar starts with the short name
        self.assertTrue(bar.startswith("frontend-design: Guidance"), bar)
        self.assertNotIn("(no description)", bar)
        for word in STATUS_WORDS:
            self.assertNotIn(word, bar)
        self.assertIn("plug off", row["text"])   # the status is in the columns
        app.handle_key("e")
        self.assertIn("Session: disappears after reload", " ".join(app.overlay[1]))
        app.overlay = None
        self.select(app, "plugin:" + F.SUPERPOWERS)
        self.assertTrue(app.detail_text(400).startswith("superpowers: "))
        self.select(app, "group:attention")
        app.handle_key("e")
        text = " ".join(app.overlay[1])
        self.assertIn("- frontend-design:frontend-design [locl]: disappears", text)

    def test_explain_shows_the_full_description(self):
        # The bar is one line; e shows the whole description, wrapped.
        long = "Guidance for distinctive, intentional visual design."
        app = self.app_at(F.SID_BG)
        self.select(app, "frontend-design:frontend-design")
        app.handle_key("e")
        self.assertEqual(app.overlay[1][0], "What it does: " + long)
        app.overlay = None
        self.select(app, "plugin:" + F.SUPERPOWERS)
        app.handle_key("e")
        self.assertTrue(app.overlay[1][0].startswith("What it does: "))
        app.overlay = None
        self.select(app, "frontend-design:frontend-design")
        app.handle_key("e")
        text = "\n".join(app.render(24, 60))
        self.assertIn("intentional", text)   # wrapped, not cut

    def test_fold_state_per_session(self):
        # Opening Bundled (or z) in one session leaves the others' first page.
        app = self.app_at(F.SID_HOME)
        self.select(app, "group:bundled")
        app.handle_key("enter")
        self.assertTrue(self.select(app, "group:bundled")["open"])
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        bg = {r["key"]: r for r in app.right_rows(80) if r["kind"] == "snode"}
        self.assertFalse(bg["group:bundled"]["open"])
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        self.assertTrue(self.select(app, "group:bundled")["open"])   # kept

    def test_keys(self):
        app = self.app_at(F.SID_HOME)
        sp = "plugin:" + F.SUPERPOWERS
        self.select(app, sp)
        app.handle_key("right")
        self.assertTrue(app.session_open()[sp])
        app.handle_key("down")
        self.assertEqual(app.selected_row()["parent"], sp)
        app.handle_key("left")                  # on a skill: up to its plugin
        self.assertEqual(app.selected_row()["key"], sp)
        app.handle_key("left")
        self.assertFalse(app.session_open()[sp])
        app.handle_key(" ")
        self.assertTrue(app.session_open()[sp])
        app.handle_key("enter")
        self.assertFalse(app.session_open()[sp])
        app.handle_key("z")                     # something closed: open all
        self.assertTrue(all(r["open"] for r in app.right_rows(80) if r["kind"] == "snode"))
        self.assertEqual(app.selected_row()["key"], sp)
        app.handle_key("z")                     # all open: close all
        rows = app.right_rows(80)
        self.assertEqual([r["kind"] for r in rows], ["snode"] * 5)
        self.assertEqual(app.selected_row()["key"], "group:plugins")

    def test_search_opens_matches(self):
        app = self.app_at(F.SID_HOME)
        app.query = "brainstorm"
        rows = app.right_rows(120)
        self.assertEqual([r["kind"] for r in rows], ["snode", "snode", "sskill"])
        self.assertEqual(rows[-1]["name"], "superpowers:brainstorming")
        app.query = "zzz"
        self.assertIn("no skill in this session matches", app.right_rows(120)[-1]["text"])

    def test_ascii_markers(self):
        self.assertEqual("▾▸".translate(tui.BOX_ASCII), "v>")


class AttentionExplainTest(Base):
    """Bugs found driving the real UI in tmux."""

    def test_attention_explain_has_one_blank_line(self):
        leaf = M.TreeNode(key="skill:p:a", kind="skill", title="p:a", src=M.LAYER_USER,
                          diff="+", reason="loaded although off.")
        node = M.TreeNode(key="group:attention", kind="group",
                          title="NEEDS ATTENTION (1)", children=[leaf])
        lines = tui.node_lines(node)
        self.assertNotIn(["", ""], [lines[i:i + 2] for i in range(len(lines) - 1)])
        self.assertEqual(lines[2:4], ["", "Needs attention:"])


class ProjectViewDescriptionTest(Base):
    def test_plugin_and_skill_rows(self):
        app = tui.App(self.server)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        app.focus = "right"
        rows = app.right_rows(100)
        app.right_sel = [i for i, r in enumerate(rows) if r["kind"] == "plugin" and
                         r["state"].plugin.id == F.FRONTEND][0]
        bar = app.detail_text(400)
        self.assertTrue(bar.startswith(F.FRONTEND + ": "), bar)
        for word in STATUS_WORDS:
            self.assertNotIn(word, bar)
        app.handle_key("e")   # the status moved here
        self.assertIn("turned off here", " ".join(app.overlay[1]))
        app.overlay = None
        app.handle_key("right")
        app.handle_key("down")
        self.assertEqual(app.selected_row()["kind"], "skill")
        bar = app.detail_text(400)
        for word in STATUS_WORDS:
            self.assertNotIn(word, bar)
        app.handle_key("left")
        self.assertEqual(app.selected_row()["kind"], "plugin")


# a "-" row is not expected
class DisappearingBundledRowTest(Base):
    def test_exp_no_on_minus_rows(self):
        d = self.detail(F.SID_HOME)
        rows = {r["name"]: r for r in tui.session_rows(d, 80) if r["kind"] == "sskill"}
        self.assertIn("simplify", d.bundled)
        node = rows["simplify"]["node"]
        self.assertEqual(rows["simplify"]["text"][1:4].strip(), "-")
        self.assertEqual((node.act, node.exp), ("yes", "no"))
        self.assertIn(" yes no  ", rows["simplify"]["text"])
        for r in tui.session_rows(d, 80):
            if r["kind"] == "sskill" and r["text"][1:4].strip() == "+":
                self.assertIn(" no  yes ", r["text"])


# session-pane filter uses the same term-AND matching as search
class SessionFilterTest(Base):
    def setUp(self):
        super().setUp()
        path = self.fx.transcript(self.home, F.SID_HOME)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(F._skill_listing(["code-review:code-review"], False,
                                                self.home, F.SID_HOME, 90)) + "\n")
        self.changed()
        self.app = tui.App(self.home)
        select_item(self.app, "session", lambda it: it["session"].session_id == F.SID_HOME)

    def names(self, q):
        self.app.query = q
        # A skill shows under NEEDS ATTENTION and again under its group.
        return list(dict.fromkeys(r["name"] for r in self.app.right_rows(120)
                                  if r["kind"] == "sskill"))

    def test_multi_word(self):
        # Name or description, as in search: simplify's description says
        # "Review the changed code".
        self.assertEqual(sorted(self.names("code review")),
                         ["code-review:code-review", "simplify"])
        self.assertEqual(sorted(self.names("review code")),
                         ["code-review:code-review", "simplify"])
        self.assertEqual(self.names("superpowers brain"), ["superpowers:brainstorming"])
        self.assertEqual(self.names("plans writing"), ["superpowers:writing-plans"])

    def test_no_match(self):
        self.assertEqual(self.names("superpowers zzz"), [])
        rows = self.app.right_rows(120)
        self.assertTrue(any("no skill in this session matches" in r.get("text", "")
                            for r in rows))


# not-compared count in the session header and SESSIONS pane
class NotComparedSummaryTest(Base):
    def setUp(self):
        super().setUp()
        self.drop_learning_kit(installed_at=LISTING_AT - 30 * 86400)
        self.d = self.detail(F.SID_BG)
        self.n = len(self.d.not_compared)
        self.assertGreaterEqual(self.n, len(LK_SKILLS))

    def test_header(self):
        full = tui.session_summary(self.d)
        self.assertIn(", %d not compared, " % self.n, full)
        self.assertLess(full.index("pending"), full.index("not compared"))
        self.assertLess(full.index("not compared"), full.index("mcp"))
        short = tui._session_summary(self.d, True)
        self.assertIn("%d n/c" % self.n, short)
        # Narrowest: MCP dropped first, n/c kept.
        narrow = tui.session_summary(self.d, tui.dwidth(short) - 1)
        self.assertIn("%d n/c" % self.n, narrow)
        self.assertNotIn("mcp", narrow)

    def test_pending_unchanged(self):
        self.assertEqual(self.d.session.pending, resolve._count(self.d.diffs))

    def test_no_not_compared_no_part(self):
        self.d.not_compared = []
        self.assertNotIn("not compared", tui.session_summary(self.d))

    def test_sessions_pane(self):
        details = resolve.session_details()
        nc = {d.session.session_id: len(d.not_compared) for d in details}
        items = tui.left_items([], [d.session for d in details], self.home, {}, nc)
        texts = []
        for i, it in enumerate(items):
            if it["kind"] == "session" and it["session"].session_id == F.SID_BG:
                texts = [x["text"] for x in items[i + 1:i + 2] if x["kind"] == "info"]
        self.assertTrue(texts, items)
        # The long form does not fit the 24-column pane next to pending.
        self.assertIn("%d n/c" % self.n, texts[0])
        self.assertLessEqual(tui.dwidth(texts[0]), tui.LEFT_NARROW)
        # Without the counts (old callers) nothing about it is shown.
        plain = tui.left_items([], [d.session for d in details], self.home)
        self.assertFalse([x for x in plain if "not compared" in x.get("text", "")])

    def test_info_line_for_session_without_pending(self):
        s = M.Session(session_id="abc", short_id="abc", cwd=self.home,
                      pending={"+": 0, "-": 0, "?": 0})
        items = tui.left_items([], [s], self.home, {}, {"abc": 10})
        self.assertEqual([x["text"] for x in items if x["kind"] == "info"],
                         ["    10 not compared"])

    def test_rows_order(self):
        # NEEDS ATTENTION comes first: every diff, then every n/c name.
        rows = tui.session_rows(self.d, 100)
        self.assertEqual(rows[0]["key"], "group:attention")
        end = next(i for i, r in enumerate(rows[1:], 1) if r["kind"] == "snode")
        top = [r["text"][1:4].strip() for r in rows[1:end]]
        skipped = {x.name for x in self.d.not_compared}
        self.assertIn("n/c", top)
        self.assertEqual(top, sorted(top, key=resolve.DIFF_ORDER.index), top)
        self.assertEqual({r["name"] for r in rows[1:end] if r["text"][1:4] == "n/c"},
                         skipped)
        self.assertEqual(len(top), len(self.d.diffs) + len(skipped))


# the session description names the not-compared skills
class SessionDescriptionTest(Base):
    def setUp(self):
        super().setUp()
        self.drop_learning_kit(installed_at=LISTING_AT - 30 * 86400)

    def test_clause_before_mcp(self):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        app.focus = "left"
        text = app.detail_text(120)
        want = ("%d account-synced plugin skills not loaded (session kind or version %s "
                "may not load them); select a row for details." % (len(LK_SKILLS),
                                                                    F.CC_VERSION))
        self.assertIn(want, text)
        self.assertLess(text.index("not loaded"), text.index("MCP"))
        self.assertLess(text.index("not loaded"), 80)

    def test_clause_function(self):
        d = M.SessionDetail(session=M.Session(session_id="x", short_id="x", cwd=""))
        self.assertEqual(tui.not_compared_text(d, "2.1.317"), "")
        d.not_compared = [M.NotCompared("a", "loaded; it may come from ...")]
        self.assertEqual(tui.not_compared_text(d, "2.1.317"),
                         "1 loaded skill not compared (no checkable source); "
                         "select a row for details.")


if __name__ == "__main__":
    unittest.main()
