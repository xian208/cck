"""The session view in the TUI: the tree, its rows and filter, the header
and SESSIONS pane counts, and the bottom panel of a row (what it is, the
point that matters, a few facts; e for the rest)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import (LISTING_AT, LK_SKILLS, Base, explained, goto, goto_node,  # noqa: E402
                     run, select_item)
from cck import resolve, tui  # noqa: E402
from cck import model as M  # noqa: E402


class RenderTest(Base):
    def app_at(self, sid):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == sid)
        app.focus = "right"
        app.right_sel = app._first_right(0)
        return app

    def select(self, app, *names):
        return goto(app, *names, width=80)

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
            self.assertRegex(lines[4], r"│   name +state +\u25bctokens")
            self.assertIn("▸  Needs attention (4)", text)       # selected: highlight only, fold mark kept
            self.assertIn("▸  Skills (", text)
            self.assertRegex(text, r"! restart(: adds 2 skills, drops 1 skill; 1 to check|"
                                   r" needed: adds 2 skills, drops 1 skill; check: 1 plugin "
                                   r"not installed)")
            # inside a group the path row, then its items with their state
            self.select(app, "Needs attention")
            app.handle_key("enter")
            lines = self.check(app, h, w)
            self.assertIn("‹ Needs attention", lines[5])
            text = "\n".join(lines)
            self.assertIn("simplify", text)
            self.assertIn("restart", text)

    def test_needs_attention_first_and_its_items(self):
        # The first screen: Needs attention on top (it holds the rows that
        # differ), then every group by tokens.
        app = self.app_at(F.SID_HOME)
        rows = [r for r in app.right_rows(120) if r["kind"] == "node"]
        self.assertEqual(rows[0]["node"].name, "Needs attention")
        names = {r["node"].name: r for r in rows}
        self.assertIn("restart needed", names["Needs attention"]["text"])
        row = self.select(app, "Skills", "learning-kit")
        self.assertIn("1 loaded, 1 need restart", row["text"])   # counted
        row = self.select(app, "Skills", "superpowers")
        self.assertIn("2 loaded", row["text"])

    def test_bottom_panel_says_what_it_is_and_the_point(self):
        app = self.app_at(F.SID_BG)
        row = self.select(app, "Skills", "frontend-design", "frontend-design")
        lines = app.detail_lines(117, 3)
        # what it is: the short name, its plugin, its state
        self.assertEqual(lines[0], "frontend-design  \u00b7  frontend-design  \u00b7  loaded")
        # the point: a restart drops it, and why
        self.assertTrue(lines[1].startswith("! restart drops it: plugin "), lines)
        self.assertEqual(app._panel_roles[1], "warn")
        # what it does, dim
        self.assertIn("Guidance for distinctive", lines[2])
        self.assertNotIn("(no description)", " ".join(lines))
        self.assertIn("off here, still loaded: restart", row["text"])   # in the columns
        app.handle_key("e")
        self.assertIn("Session: dropped by a restart", " ".join(app.overlay[1]))
        app.overlay = None
        self.select(app, "Plugins", "superpowers")
        self.assertTrue(app.detail_text(400).startswith("superpowers  \u00b7  "))
        self.select(app, "Needs attention")
        app.handle_key("e")
        text = " ".join(app.overlay[1])
        self.assertIn("skill frontend-design: off here, but this session still has it "
                      "(a restart drops it). dropped by a restart", text)

    def test_explain_shows_the_full_description(self):
        # The bar is one line; e shows the whole description, wrapped.
        long = "Guidance for distinctive, intentional visual design."
        app = self.app_at(F.SID_BG)
        self.select(app, "Skills", "frontend-design", "frontend-design")
        app.handle_key("e")
        self.assertIn("What it does: " + long, app.overlay[1])
        app.overlay = None
        self.select(app, "Plugins", "superpowers")
        app.handle_key("e")
        self.assertTrue(any(x.startswith("State: on, loaded") for x in app.overlay[1]))
        app.overlay = None
        self.select(app, "Skills", "frontend-design", "frontend-design")
        app.handle_key("e")
        text = "\n".join(app.render(24, 60))
        self.assertIn("intentional", text)   # wrapped, not cut

    def test_level_per_session(self):
        # Going into a group in one session leaves the others at the top.
        app = self.app_at(F.SID_HOME)
        self.select(app, "Skills")
        app.handle_key("enter")
        self.assertEqual(app.inv_path(), ["skills"])
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        self.assertEqual(app.inv_path(), [])
        self.assertEqual(app.right_rows(80)[0]["node"].name, "Needs attention")
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        self.assertEqual(app.inv_path(), ["skills"])   # kept
        self.assertEqual(app.right_rows(80)[0]["kind"], "path")

    def test_keys(self):
        app = self.app_at(F.SID_HOME)
        self.select(app, "Skills", "superpowers")
        sp = app.selected_row()["key"]
        app.handle_key("right")                 # into it
        self.assertEqual(app.inv_path(), ["skills", sp])
        app.handle_key("down")
        self.assertEqual(app.selected_row()["node"].kind, "skill")
        app.handle_key("left")                  # back up: its plugin selected
        self.assertEqual(app.selected_row()["key"], sp)
        app.handle_key("enter")
        self.assertEqual(app.inv_path(), ["skills", sp])
        app.handle_key("backspace")
        self.assertEqual(app.selected_row()["key"], sp)
        app.handle_key("left")
        self.assertEqual(app.selected_row()["key"], "skills")
        app.handle_key("z")                     # nothing folds: says so
        self.assertIn("nothing folds here", app.status)
        app.status = ""
        app.handle_key("left")                  # top level: back to the list
        self.assertEqual(app.focus, "left")
        self.assertIn("t tmux", app.keys_text(120))

    def test_search_opens_matches(self):
        app = self.app_at(F.SID_HOME)
        app.query = "brainstorm"
        rows = app.right_rows(120)
        self.assertEqual([r["node"].name for r in rows], ["brainstorming"])
        self.assertEqual(rows[0]["where"], "Skills › superpowers")
        app.right_sel = 0
        app.handle_key("enter")                 # goes there
        self.assertEqual(app.query, "")
        self.assertEqual(app.selected_row()["node"].name, "brainstorming")
        self.assertEqual(app.right_rows(120)[0]["kind"], "path")
        app.query = "zzz"
        self.assertIn("nothing here matches 'zzz'", app.right_rows(120)[-1]["text"])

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
        goto(app, "Plugins", "frontend-design")
        bar = app.detail_text(400)
        self.assertTrue(bar.startswith("frontend-design  \u00b7  "), bar)
        self.assertIn("turned off here", bar)   # the key point of the panel
        app.handle_key("e")   # in full
        self.assertIn("turned off here", " ".join(app.overlay[1]))
        app.overlay = None
        goto(app, "Skills", "superpowers")
        app.handle_key("right")
        self.assertEqual(app.selected_row()["node"].kind, "skill")
        self.assertIsNotNone(app.panel(117))
        app.handle_key("left")
        self.assertEqual(app.selected_row()["node"].kind, "plugin")


# a "-" row is not expected
class DisappearingBundledRowTest(Base):
    def test_exp_no_on_minus_rows(self):
        d = self.detail(F.SID_HOME)
        rows = {r["name"]: r for r in tui.session_rows(d, 48) if r["kind"] == "sskill"}
        self.assertIn("simplify", d.bundled)
        wide = [r["text"] for r in tui.session_rows(d, 80) if r.get("name") == "simplify"]
        self.assertIn("- after restart", wide[0])
        node = rows["simplify"]["node"]
        self.assertEqual(rows["simplify"]["text"][1:4].strip(), "-")
        self.assertEqual((node.act, node.exp), ("yes", "no"))
        self.assertIn(" yes no  ", rows["simplify"]["text"])
        for r in tui.session_rows(d, 48):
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
        # Search finds each node once, at any level (its owner's name and
        # its description count too, as in search).
        return [(r["where"].split(" › ")[-1] + ":" if r["where"].startswith("Skills ›")
                 else "") + r["node"].name for r in self.app.right_rows(120)
                if r["kind"] == "node" and r["node"].kind == "skill"]

    def test_multi_word(self):
        # Name or description, as in search: simplify's description says
        # "Review the changed code".
        self.assertEqual(sorted(self.names("code review")),
                         ["Bundled with Claude Code %s:simplify" % F.CC_VERSION,
                          "Source not found:code-review"])
        self.assertEqual(sorted(self.names("review code")), sorted(self.names("code review")))
        self.assertEqual(self.names("brain"), ["superpowers:brainstorming"])
        self.assertEqual(self.names("plans writing"), ["superpowers:writing-plans"])

    def test_no_match(self):
        self.assertEqual(self.names("superpowers zzz"), [])
        rows = self.app.right_rows(120)
        self.assertTrue(any("nothing here matches" in r.get("text", "") for r in rows))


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
        self.assertLess(full.index("restart drops"), full.index("not compared"))
        self.assertLess(full.index("not compared"), full.index("MCP"))
        # the codes are the narrow fallback
        short = tui._session_summary(self.d, True)
        self.assertIn("%d n/c" % self.n, short)
        words = tui._session_words(self.d, True, mcp=False, loaded=False)
        self.assertEqual(tui.session_summary(self.d, tui.dwidth(words)), words)
        self.assertIn("%d not compared" % self.n, words)
        # Narrowest: MCP dropped first, n/c kept.
        narrow = tui.session_summary(self.d, tui.dwidth(words) - 1)
        self.assertIn("%d n/c" % self.n, narrow)
        self.assertNotIn("mcp", narrow)

    def test_pending_unchanged(self):
        self.assertEqual(self.d.session.pending, resolve._count(self.d.diffs))

    def test_no_not_compared_no_part(self):
        self.d.not_compared = []
        self.assertNotIn("not compared", tui.session_summary(self.d))

    def test_sessions_pane(self):
        # One line per session, no not-compared line: the count is in the
        # bottom panel when the session is selected, and it alone gets no "!".
        details = resolve.session_details()
        items = tui.left_items([], [d.session for d in details], self.home)
        self.assertFalse([x for x in items if "not compared" in x.get("text", "")])
        bg = next(x for x in items if x["kind"] == "session"
                  and x["session"].session_id == F.SID_BG)
        self.assertEqual(bool(bg["attention"]), tui.session_attention(self.d.session))
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        app.focus = "left"
        self.assertIn("%d not compared" % self.n, app.detail_text(120))

    def test_info_line_for_session_without_pending(self):
        s = M.Session(session_id="abc", short_id="abc", cwd=self.home,
                      pending={"+": 0, "-": 0, "?": 0})
        items = tui.left_items([], [s], self.home)
        self.assertEqual([x["kind"] for x in items if x["kind"] in ("session", "info")],
                         ["session"])
        self.assertFalse(items[-1]["attention"])   # not compared alone: no "!"
        self.assertEqual(tui.session_facts(s, self.home, 10),
                         ["10 skills not compared", "folder ~"])

    def test_rows_order(self):
        # NEEDS ATTENTION comes first: every diff, then every n/c name.
        rows = tui.session_rows(self.d, 48)   # narrow: the d column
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
        # e on the session: the long clause, before MCP
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        app.focus = "left"
        self.assertIn("%d not compared" % len(LK_SKILLS), app.detail_text(120))
        text = explained(app)
        want = ("%d account-synced plugin skills not loaded (session kind or version %s "
                "may not load them); select a row for details." % (len(LK_SKILLS),
                                                                    F.CC_VERSION))
        self.assertIn(want, text)
        self.assertLess(text.index("not loaded"), text.index("MCP"))
        self.assertLess(text.index("restart"), text.index("not loaded"))

    def test_clause_function(self):
        d = M.SessionDetail(session=M.Session(session_id="x", short_id="x", cwd=""))
        self.assertEqual(tui.not_compared_text(d, "2.1.317"), "")
        d.not_compared = [M.NotCompared("a", "loaded; it may come from ...")]
        self.assertEqual(tui.not_compared_text(d, "2.1.317"),
                         "1 loaded skill not compared (no checkable source); "
                         "select a row for details.")


class AgentRowsTest(Base):
    """Agents in the session tree: plugin counts, agent leaves, the
    Built-in agents group, and every row exactly the pane width."""

    SP_AGENT = "superpowers:code-reviewer"
    FD_AGENT = "frontend-design:fd-reviewer"

    def setUp(self):
        super().setUp()
        F.append_records(self.fx.transcript(self.server, F.SID_BG), [F.agent_delta(
            F.BUILTIN_AGENTS + [self.SP_AGENT, self.FD_AGENT, "my-helper"], [], True,
            self.server, F.SID_BG, 901)])
        self.changed()

    def test_counts_fit_columns(self):
        d = self.detail(F.SID_BG)
        opened = {"plugin:" + F.SUPERPOWERS: True, "group:builtin-agents": True}
        for w in range(40, 130):
            rows = tui.session_rows(d, w, opened)
            for r in rows:
                self.assertEqual(tui.dwidth(r["text"]), w, (w, r["text"]))
            sp = [r for r in rows if r.get("key") == "plugin:" + F.SUPERPOWERS][0]
            leaf = [r for r in rows if r.get("name") == self.SP_AGENT][0]
            if w >= 60:
                self.assertIn("code-reviewer", leaf["text"], (w, leaf["text"]))
            if tui.is_wide(w):
                self.assertIn("loaded", leaf["text"], (w, leaf["text"]))
            if w >= 100:
                self.assertIn("agents 1/1", sp["text"], (w, sp["text"]))
            if tui.is_wide(w):
                head = tui.session_header(w)
                node = [r for r in rows if r.get("key") == "group:builtin-agents"][0]
                self.assertEqual(node["text"].index("3/3"), head.index("state"),
                                 (w, node["text"]))

    def test_render_80_and_120(self):
        for h, w in ((24, 80), (30, 120)):
            app = tui.App(self.home)
            select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
            app.focus = "right"
            lines = app.render(h, w)
            for ln in lines:
                self.assertEqual(tui.dwidth(ln), w, ln)
            goto(app, "Needs attention", width=app._layout(h, w)[1])
            app.handle_key("enter")
            text = "\n".join(app.render(h, w))
            self.assertIn(self.FD_AGENT, text)   # in Needs attention
            goto_node(app, lambda n: n.name == self.FD_AGENT, "Agents",
                      width=app._layout(h, w)[1])
            bar = app.detail_text(400)
            self.assertIn("agent", bar)
            self.assertIn("! /reload-plugins or a restart drops it", bar)
            app.handle_key("e")
            self.assertIn("dropped by /reload-plugins or a restart", " ".join(app.overlay[1]))

    def test_cli_sessions_counts(self):
        _, text = run(["sessions"])
        self.assertIn("skills 2/2, agents 1/1", text)
        self.assertIn("Built-in agents (Claude Code %s)" % F.CC_VERSION, text)
        self.assertIn("- agent %s" % self.FD_AGENT, text)
        _, js = run(["sessions", "--json"])
        d = {x["session"]["session_id"]: x for x in json.loads(js)["sessions"]}[F.SID_BG]
        self.assertIn(self.SP_AGENT, d["agents"])
        self.assertIn("agent", [x["item"] for x in d["diffs"]])


if __name__ == "__main__":
    unittest.main()
