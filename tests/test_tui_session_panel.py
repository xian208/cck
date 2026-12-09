"""The bottom panel of the session side and the TOOLS: the selected
session in the left pane, every row of the session tree, the Unused
plugins and Disk usage items and their rows. Each is at most three lines
in the head / key point / facts form of the project panel ("! " in the
warn color only when something needs doing, nothing cut with "…" at 80
columns). Also: words instead of the +N / -N / ?N / n/c codes where the
pane is wide enough, and no "reload" wording for a restart."""

import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, each_row, goto, goto_node, run, select_item  # noqa: E402
from cck import resolve, tui  # noqa: E402
from cck import model as M  # noqa: E402

H = 40   # four panel lines on screen: a panel still uses at most three
# Wording that calls a restart a reload (users read it as /reload-plugins).
RELOAD_WORDS = re.compile(r"on reload|after (a )?reload|appear(s)? after|"
                          r"disappear(s)? after|until you run /reload-plugins",
                          re.IGNORECASE)


def panel(app, width, h=H):
    """(texts, roles by line) of the bottom panel as drawn."""
    lines = app.render(h, width)
    n = tui.detail_rows(h)
    first = len(lines) - 3 - n
    texts = [ln[2:-1].rstrip() for ln in lines[first:first + n]]
    roles = {}
    for y, x, w, role in app.styles(lines, h, width):
        if first <= y < first + n:
            roles.setdefault(y - first, set()).add(role)
    return texts, roles


class PanelChecks:
    def check_panel(self, app, width, where):
        texts, roles = panel(app, width)
        shown = [t for t in texts if t]
        where = (where, texts)
        self.assertIsNotNone(app._panel_roles, where)
        self.assertGreaterEqual(len(shown), 1, where)
        self.assertLessEqual(len(shown), 3, where)
        self.assertEqual(texts[3:], [""] * (len(texts) - 3), where)
        self.assertFalse(any("why" in v for v in roles.values()), where)
        for y, t in enumerate(texts):
            self.assertLessEqual(tui.dwidth(t), width - 3, where)
            if t.startswith("! "):
                self.assertIn("warn", roles.get(y, set()), where)
        for t, role in zip(texts, app._panel_roles):
            if role in ("dim", "warn"):   # the facts and a "!" line are never cut
                self.assertNotIn("…", t, where)
            self.assertIsNone(RELOAD_WORDS.search(t), where)
        return texts, roles


class SessionPanelTest(PanelChecks, Base):
    def session_app(self, sid):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == sid)
        app.focus = "left"
        return app

    def test_every_session_short(self):
        for sid in (F.SID_HOME, F.SID_BG):
            for w in (80, 120):
                app = self.session_app(sid)
                texts, _ = self.check_panel(app, w, (sid, w))
                s = app.current()["session"]
                head = texts[0]
                self.assertTrue(head.startswith(tui.session_label(s)), texts)
                self.assertIn(tui.PANEL_SEP + tui.word_state(s.state), head)
                self.assertIn(tui.short_path(s.cwd, self.home), head)
                self.assertNotIn("…", texts[0], texts)

    def test_restart_warns(self):
        # SID_HOME: a restart adds 2 skills and drops 1
        app = self.session_app(F.SID_HOME)
        texts, roles = panel(app, 80)
        self.assertTrue(texts[1].startswith("! restart"), texts)
        self.assertIn("adds 2", texts[1])
        self.assertIn("drops 1", texts[1])
        self.assertIn("warn", roles[1])
        self.assertEqual(app._panel_roles[:2], ["head", "warn"])

    def test_bg_session_example(self):
        app = self.session_app(F.SID_BG)
        texts, roles = panel(app, 80)
        self.assertEqual(texts[0], "hpcjudge-deploy-systemtest-prep  \u00b7  blocked  \u00b7  "
                         "~/service/hpc-arena-server")
        self.assertEqual(texts[1], "! restart to apply the settings: drops 2 skills")
        # dim facts: the id is there, the MCP trouble too
        self.assertNotIn("dd3e603b", " ".join(texts))   # no id on screen
        self.assertIn("dim", roles[2])

    def test_no_warn_without_action(self):
        s = M.Session(session_id="abcdef12-x", short_id="abcdef12", cwd="/h/src", name="n",
                      state="idle", pending={"+": 0, "-": 0, "?": 1}, version="2.1.339")
        d = M.SessionDetail(session=s, not_compared=[M.NotCompared("x")] * 10,
                            mcp=M.McpStatus(pending=[], failed=[]))
        with mock.patch.object(resolve, "version_behind", lambda v: None):
            out = tui.session_panel(s, d, "/h", 77)
        self.assertEqual([r for _, r in out], ["head", None, "dim"])
        self.assertEqual(out[0][0], "n  \u00b7  idle  \u00b7  ~/src")
        self.assertFalse(out[1][0].startswith("!"))
        self.assertIn("no restart needed", out[1][0])
        self.assertEqual(out[2][0], "1 skill: source not found  \u00b7  10 not compared")

    def test_old_version_warns(self):
        s = M.Session(session_id="dd3e603b-x", short_id="dd3e603b",
                      cwd="/h/service/hpc-arena-server",
                      name="hpcjudge-deploy-systemtest-prep", state="blocked",
                      kind="background", pending={"+": 0, "-": 30, "?": 1},
                      version="2.1.317")
        d = M.SessionDetail(session=s, not_compared=[M.NotCompared("x")] * 10,
                            mcp=M.McpStatus(pending=[], failed=[]))
        with mock.patch.object(resolve, "version_behind",
                               lambda v: "2.1.339" if v == "2.1.317" else None):
            for w in (77, 117):
                out = tui.session_panel(s, d, "/h", w)
                self.assertEqual(len(out), 3, out)
                self.assertEqual(out[0][0], "hpcjudge-deploy-systemtest-prep  \u00b7  "
                                 "blocked  \u00b7  ~/service/hpc-arena-server")
                self.assertTrue(out[1][0].startswith("! restart"), out)
                self.assertIn("drops 30 skills", out[1][0])
                self.assertIn("old version 2.1.317 (2.1.339 installed)", out[1][0])
                self.assertEqual(out[1][1], "warn")
                self.assertTrue(out[2][0].startswith(
                    "1 skill: source not found  \u00b7  10 not compared  \u00b7  background"), out)
                for t, _ in out:
                    self.assertLessEqual(tui.dwidth(t), w)
                    self.assertNotIn("\u2026", t)
            # only the version: still a warning, it says a restart updates it
            s.pending = {"+": 0, "-": 0, "?": 0}
            out = tui.session_panel(s, d, "/h", 77)
            self.assertTrue(out[1][0].startswith("! "), out)
            self.assertIn("2.1.317", out[1][0])

    def test_reload_note_kept(self):
        s = M.Session(session_id="s", short_id="s", cwd="/h", name="n", state="idle",
                      pending={"+": 0, "-": 3, "?": 0}, reloaded_at="2026-12-08T10:35:00Z")
        out = tui.session_panel(s, None, "/h", 77)
        self.assertRegex(out[2][0], r"^reloaded \d\d:\d\d, skills need restart")

    def test_loading(self):
        s = M.Session(session_id="s", short_id="s", cwd="/h", name="n", state="idle",
                      pending=M.UNKNOWN)
        out = tui.session_panel(s, None, "/h", 77, loading=True)
        self.assertEqual(out[1][1], None)
        self.assertIn("checking", out[1][0])

    def test_explain_has_the_rest(self):
        app = self.session_app(F.SID_BG)
        app.handle_key("e")
        self.assertIsNotNone(app.overlay)
        text = " ".join(app.overlay[1])
        for want in ("hpcjudge-deploy-systemtest-prep", "background",
                     "MCP pending: playwright", "restart", "~/service/hpc-arena-server"):
            self.assertIn(want, text)
        self.assertNotIn("dd3e603b", text + app.overlay[0])   # no id on screen
        self.assertIsNone(RELOAD_WORDS.search(text), text)


class SessionTreePanelTest(PanelChecks, Base):
    def setUp(self):
        super().setUp()
        F.append_records(self.fx.transcript(self.server, F.SID_BG), [F.agent_delta(
            F.BUILTIN_AGENTS + ["superpowers:code-reviewer", "frontend-design:fd-reviewer"],
            [], True, self.server, F.SID_BG, 901)])
        self.changed()

    def tree_app(self, sid):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == sid)
        app.focus = "right"
        return app

    def test_every_row(self):
        for sid in (F.SID_HOME, F.SID_BG):
            for w in (80, 120):
                app = self.tree_app(sid)
                rw = app._layout(H, w)[1]
                kinds = set()
                for path, r in each_row(app, rw):
                    n = r["node"]
                    texts, roles = self.check_panel(app, w, (sid, w, path, n.name))
                    kinds.add(n.kind)
                    warn = texts[1].startswith("! ") if len(texts) > 1 else False
                    ref = n.ref
                    if isinstance(ref, M.TreeNode) and ref.kind in ("skill", "agent"):
                        self.assertEqual(warn, ref.diff in ("+", "-"), texts)
                    elif n.kind == "group" and n.group == "attention":
                        self.assertTrue(warn, texts)
                    elif not n.attention:
                        self.assertFalse(warn, texts)
                self.assertTrue({"skill", "group", "plugin", "hook", "server"} <= kinds,
                                kinds)

    def test_diff_row_says_restart(self):
        app = self.tree_app(F.SID_BG)
        goto(app, "Needs attention", "frontend-design", width=85)
        texts, roles = panel(app, 120)
        self.assertTrue(texts[0].startswith("frontend-design"), texts)
        self.assertTrue(texts[1].startswith("! restart drops it: "), texts)
        self.assertIn("warn", roles[1])
        # the description moved to the facts line
        self.assertIn("Guidance", texts[2])

    def test_agent_row_names_reload_plugins(self):
        app = self.tree_app(F.SID_BG)
        goto_node(app, lambda n: n.name == "frontend-design:fd-reviewer", "Agents",
                  width=85)
        texts, _ = panel(app, 120)
        self.assertTrue(texts[1].startswith("! /reload-plugins or a restart drops it"), texts)

    def test_attention_group(self):
        app = self.tree_app(F.SID_HOME)
        rows = app.right_rows(85)
        app.right_sel = 0
        self.assertEqual(rows[0]["node"].name, "Needs attention")
        texts, roles = panel(app, 80)
        self.assertTrue(texts[0].startswith("Needs attention (4)"), texts)
        # what needs doing, in words (the longest form that fits 80)
        self.assertEqual(texts[1], "! restart needed: adds 2 skills, drops 1 skill; check: 1 "
                                   "plugin not installed", texts)
        self.assertIn("warn", roles[1])


class ToolPanelTest(PanelChecks, Base):
    def tool_app(self, tool):
        app = tui.App(self.home)
        app.loader.overview(self.home)
        select_item(app, "tool", lambda it: it["tool"] == tool)
        app.focus = "left"
        return app

    def test_items_and_rows(self):
        for tool in ("unused", "disk"):
            for w in (80, 120):
                app = self.tool_app(tool)
                texts, _ = self.check_panel(app, w, (tool, w))
                self.assertTrue(texts[0].startswith(
                    "Unused plugins" if tool == "unused" else "Disk usage"), texts)
                app.focus = "right"
                rw = app._layout(H, w)[1]
                for i, r in enumerate(app.right_rows(rw)):
                    if r["sel"]:
                        app.right_sel = i
                        texts, _ = self.check_panel(app, w, (tool, w, r["text"][:40]))
                        self.assertFalse(texts[1].startswith("! "), texts)

    def test_disk_row(self):
        app = self.tool_app("disk")
        app.focus = "right"
        rows = app.right_rows(85)
        i = next(i for i, r in enumerate(rows) if r["kind"] == "disk"
                 and r["item"].why_not)
        app.right_sel = i
        texts, _ = panel(app, 120)
        self.assertIn("kept: " + rows[i]["item"].why_not, texts[1])
        i = next(i for i, r in enumerate(rows) if r["kind"] == "disk"
                 and r["item"].deletable)
        app.right_sel = i
        texts, _ = panel(app, 120)
        self.assertIn("x deletes it", texts[1])


class PanelLinesTest(unittest.TestCase):
    def test_fact_too_long_is_left_out_not_cut(self):
        out = tui.panel_lines(["a"], ["b"], [["x" * 90], ["short fact"]], 40)
        self.assertEqual(out[2], ("short fact", "dim"))

    def test_node_counts_skills(self):
        leaves = [M.TreeNode(key="skill:p:%d" % i, kind="skill", title="p:%d" % i,
                             diff="-", act="yes", exp="no") for i in range(30)]
        node = M.TreeNode(key="group:attention", kind="group", title="NEEDS ATTENTION (30)",
                          children=leaves)
        out = tui.snode_panel(node, 77)
        self.assertEqual(out[1], ("! restart drops 30 skills: the settings changed since "
                                  "the session started", "warn"))


class NoReloadWordingTest(Base):
    """A restart is never called a reload: /reload-plugins does not add or
    remove skills in a running session."""

    def test_help(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertIsNone(RELOAD_WORDS.search(text), RELOAD_WORDS.search(text))
        self.assertIn("not loaded: restart", text)
        self.assertIn("/reload-plugins does not add or remove skills", " ".join(
            text.split()))

    def test_constants(self):
        for text in (resolve.VERDICT_ADD, resolve.VERDICT_REMOVE, tui.LEGEND_SESSION,
                     tui.RELOAD_WHY):
            self.assertIsNone(RELOAD_WORDS.search(text), text)
        self.assertIn("restart", resolve.VERDICT_ADD)
        self.assertIn("restart", resolve.VERDICT_REMOVE)

    def test_screens_and_cli(self):
        texts = []
        for sid in (F.SID_HOME, F.SID_BG):
            for w in (80, 120):
                app = tui.App(self.home)
                select_item(app, "session", lambda it: it["session"].session_id == sid)
                app.focus = "right"
                rw = app._layout(H, w)[1]
                for _, r in each_row(app, rw):
                    texts.append("\n".join(app.render(H, w)))
                    app.handle_key("e")
                    if app.overlay is not None:
                        texts.append(" ".join(app.overlay[1]))
                        app.overlay = None
        texts.append(run(["sessions"])[1])
        for t in texts:
            self.assertIsNone(RELOAD_WORDS.search(t), RELOAD_WORDS.search(t))


class WordsNotSymbolsTest(Base):
    """Wide panes say "restart adds 2", "1 unknown source", "not compared";
    the +2 / ?1 / n/c codes only when the pane is too narrow."""

    def test_summary(self):
        d = self.detail(F.SID_HOME)
        wide = tui.session_summary(d, 85)
        self.assertIn("restart adds 2", wide)
        self.assertIn("drops 1", wide)
        self.assertNotIn("pending", wide)
        self.assertNotRegex(wide, r"[+\-?]\d")
        self.assertNotIn("n/c", wide)
        narrow = tui.session_summary(d, 30)
        self.assertRegex(narrow, r"\+2")

    def test_summary_words(self):
        d = M.SessionDetail(
            session=M.Session(session_id="s", short_id="s", cwd="/x",
                              pending={"+": 0, "-": 0, "?": 1}),
            loaded=["a"], expected=M.ExpectedSkills(cwd="/x", skills=[]),
            not_compared=[M.NotCompared("c")], mcp=M.McpStatus(pending=[], failed=[]))
        text = tui.session_summary(d, 85)
        self.assertIn("1 source not found", text)
        self.assertIn("1 not compared", text)
        self.assertNotIn("?1", text)

    def test_state_column(self):
        for w in range(40, 130):
            head = tui.session_header(w)
            add = tui._session_line(w, "+", "  a", {"act": "no", "exp": "yes",
                                                    "src": "user", "status": "not yet"})
            drop = tui._session_line(w, "-", "  b", {"act": "yes", "exp": "no",
                                                     "src": "user", "status": "plug off"})
            unk = tui._session_line(w, "?", "  c", {"act": "yes", "exp": "unk",
                                                    "src": "", "status": "no src"})
            for line in (head, add, drop, unk):
                self.assertEqual(tui.dwidth(line), w, (w, line))
            if tui.is_wide(w):
                at = head.index("state")
                self.assertEqual(add.index("+ after restart"), at, (w, add))
                self.assertEqual(drop.index("- after restart"), at, (w, drop))
                self.assertEqual(unk.index("no source found"), at, (w, unk))
            else:
                self.assertEqual(add[1:4].strip(), "+")
                self.assertNotIn("restart", add)

    def test_reason_aggregate_words(self):
        self.assertEqual(tui.reason_text("-30", 80), "restart drops 30")
        self.assertEqual(tui.reason_text("+2", 80), "restart adds 2")
        self.assertEqual(tui.reason_text("?1", 80), "1 not found")
        self.assertEqual(tui.reason_text("n/c16", 80), "16 not compared")
        self.assertEqual(tui.reason_text("-30 ?1 n/c16", 80), "-30 ?1 n/c16")   # too long
        self.assertEqual(tui.reason_text("-30", 60), "-30")   # narrow column: codes

    def test_rendered_session_view(self):
        for w in (80, 120):
            app = tui.App(self.home)
            select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
            lines = app.render(H, w)
            text = "\n".join(lines[:4])
            self.assertIn("adds 2 skills", text)
            self.assertNotIn("pending +", text)


if __name__ == "__main__":
    unittest.main()
