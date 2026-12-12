"""TOOLS -> Switches (switches spec, part B): one row per thing o can
switch, its tokens at start and when used, times used here and in all
projects, a suggestion; the first row chooses the project; rows that
cost nothing fold into one row; u marks the suggested rows, o applies the
marks through the batch confirm, U undoes the last batch; 60, 80 and 120
columns never break. resolve.switches is stubbed with rows built on the
fixture's real inventory nodes, so the batch path is the real one."""

import os
import sys
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import select_item
from test_tui_batch_switch import SKILL_KEY, SP_OWNER, BatchBase

from cck import resolve, tui
from cck.model import UNKNOWN

MCP_KEY = "mcp/context7"


def sw(key, kind, name, node, at=None, used=None, here=0, all_=0, sug="", why=""):
    return SimpleNamespace(key=key, kind=kind, name=name, at_start=at, when_used=used,
                           used_here=here, used_all=all_, suggestion=sug,
                           on=tui.node_switch(node) if node is not None else None,
                           why_none=why, node=node)


class SwitchesBase(BatchBase):
    sessions_here = 12

    def setUp(self):
        super().setUp()
        self.calls = []
        patcher = mock.patch.object(resolve, "switches", self.fake, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake(self, d, inv):
        self.calls.append(d)
        by = {n.key: n for n in tui._walk_nodes(inv.nodes)}
        rows = [
            sw("mcp:context7", "mcp", "context7", by.get(MCP_KEY), at=2400, used=900,
               here=0, all_=0, sug="everywhere"),
            sw("plugin:" + F.SUPERPOWERS, "plugin", "superpowers", by.get(SP_OWNER),
               at=5100, here=0, all_=7, sug="here"),
            sw("skill:x", "skill", tui.os.path.basename(SKILL_KEY), by.get(SKILL_KEY),
               at=300, used=1200, here=3, all_=UNKNOWN),
        ]
        free = [sw("plugin:lsp", "plugin", "pyright-lsp", None, at=0,
                   why="its MCP server is not in /context here")]
        return SimpleNamespace(dir=d, project_name=os.path.basename(d),
                               sessions_here=self.sessions_here, sessions_all=41, since=0,
                               rows=rows, free=free)

    def sw_app(self, d=None):
        app = tui.App(self.home)
        select_item(app, "tool", lambda it: it["tool"] == "switches")
        app.sw_dir = d or self.server
        app.render(30, 120)
        app.handle_key("tab")
        return app

    def rows(self, app, w=85):
        return app.right_rows(w)

    def select(self, app, key, w=85):
        rows = self.rows(app, w)
        app.right_sel = next(i for i, r in enumerate(rows) if r.get("key") == key)


class TableTest(SwitchesBase):
    def test_tool_replaces_unused_plugins(self):
        app = tui.App(self.home)
        tools = [t for t, _ in app.tools()]
        self.assertEqual(tools, ["switches", "disk"])
        text = "\n".join(tui.HELP_TEXT)
        self.assertNotIn("Unused plugins", text)
        self.assertIn("Switches", text)
        for k in ("  u  ", "  U  "):
            self.assertIn(k, text)

    def test_rows_columns_and_titles(self):
        app = self.sw_app()
        rows = self.rows(app, 85)
        self.assertEqual(rows[0]["kind"], "swpick")
        self.assertIn("for ~/", rows[0]["text"])
        kinds = [r["kind"] for r in rows]
        self.assertEqual(kinds[1:4], ["switch"] * 3)
        self.assertEqual([r["sw"].name for r in rows[1:4]],
                         ["context7", "superpowers", os.path.basename(SKILL_KEY)])
        self.assertIn("superpowers (plugin)", self.rows(app, 86)[2]["text"])
        self.assertIn("off everywhere", rows[1]["text"])
        name = os.path.basename(self.server)
        self.assertIn("off in " + name[:5], rows[2]["text"])
        self.assertEqual(rows[-1]["kind"], "swfree")
        self.assertIn("1 more cost nothing at start", rows[-1]["text"])
        head = app.right_head(85)
        for word in ("at start", "when used", "all projects", "suggestion"):
            self.assertIn(word, head)
        self.assertIn("─ times used ─", app.right_line3(85)[0])
        summary = app.right_summary(85)
        self.assertIn("12 sessions in %s, 41 in all projects (30 days)" % name, summary)
        self.assertNotIn("little evidence", summary)
        self.assertEqual(app.right_title(85).split()[0], "Switches")

    def test_little_evidence(self):
        self.sessions_here = 2
        app = self.sw_app()
        self.assertIn("little evidence", app.right_summary(85))

    def test_free_rows_expand(self):
        app = self.sw_app()
        self.select(app, tui.SW_FREE)
        app.handle_key("enter")
        rows = self.rows(app)
        self.assertEqual(rows[-1]["kind"], "switch")
        self.assertIn("pyright-lsp (plugin)", rows[-1]["text"])
        self.assertIn("its MCP server is not in /context here", rows[-1]["text"])

    def test_first_row_chooses_the_project(self):
        app = self.sw_app(self.home)
        self.select(app, tui.SW_PICK)
        app.handle_key("enter")
        rows = self.rows(app)
        choice = next(r for r in rows if r["kind"] == "swchoice"
                      and r["dir"] == self.server)
        app.right_sel = rows.index(choice)
        app.handle_key("enter")
        self.assertEqual(app.sw_dir, self.server)
        self.assertEqual(app.current_dir(), self.server)
        self.assertEqual(self.calls[-1], self.server)
        self.assertNotIn(tui.SW_PICK, app.expanded)

    def test_sort_and_search(self):
        app = self.sw_app()
        app.set_table_sort("switches", ("start", True))
        names = [r["sw"].name for r in self.rows(app) if r["kind"] == "switch"]
        self.assertEqual(names[:2], ["superpowers", "context7"])
        self.assertIn("at start" + tui.SORT_DOWN, app.right_head(85))
        app.set_table_sort("switches", ("order", False))
        names = [r["sw"].name for r in self.rows(app) if r["kind"] == "switch"]
        self.assertEqual(names[0], "context7")
        app.query = "superp"
        names = [r["sw"].name for r in self.rows(app) if r["kind"] == "switch"]
        self.assertEqual(names, ["superpowers"])
        self.changed()   # the sort is remembered in ui prefs

    def test_widths_never_break(self):
        long = "a-really-long-project-name-here"
        for w in (60, 80, 120):
            app = self.sw_app()
            app.focus = "right"
            lines = app.render(30, w)
            self.assertEqual(len(lines), 30)
            for ln in lines:
                self.assertEqual(tui.dwidth(ln), w, (w, ln))
            rw = app._layout(30, w)[1]
            for rw2 in (rw, 38, 53, 85):
                for project in ("cck", long):
                    head = tui.sw_header(rw2, project)
                    self.assertEqual(tui.dwidth(head), rw2, (rw2, head))
                    self.assertEqual(tui.dwidth(tui.sw_super_header(rw2, project, " x")),
                                     rw2)
                    for r in self.rows(app, rw2):
                        if r["kind"] == "switch":
                            t = tui.sw_row_text(r["sw"], rw2, project)
                            self.assertEqual(tui.dwidth(t), rw2, (rw2, t))
        # narrowest: the column says "this proj"
        self.assertIn("this proj", tui.sw_header(53, long))
        self.assertIn("in cck", tui.sw_header(85, "cck"))

    def test_panels(self):
        app = self.sw_app()
        for w in (80, 120):
            for i, r in enumerate(self.rows(app)):
                if r["sel"]:
                    app.right_sel = i
                    app.status = ""
                    texts = [t for t, _ in app.panel(w - 3)]
                    self.assertLessEqual(len(texts), 3)
                    for t in texts:
                        self.assertLessEqual(tui.dwidth(t), w - 3)
        self.select(app, "sw:plugin:" + F.SUPERPOWERS)
        texts = [t for t, _ in app.panel(117)]
        self.assertIn("off here suggested", texts[1])
        app.handle_key("e")
        self.assertIn("superpowers", app.overlay[0])


class MarkApplyUndoTest(SwitchesBase):
    def test_u_marks_suggested_and_title_sums(self):
        app = self.sw_app()
        app.handle_key("u")
        self.assertEqual(app.marks[app._current_id()], {MCP_KEY, SP_OWNER})
        self.assertIn("marked 2: -7.5k at start", app.right_title(85))
        self.assertEqual(app.status,
                         "2 marked: context7, superpowers; o switches them, esc unmarks")
        rows = self.rows(app)
        self.assertEqual(rows[1]["text"][:4], " ◉" + tui.MARKED + " ")
        app.handle_key("u")   # again: unmarked
        self.assertEqual(app.marks[app._current_id()], set())

    def test_marked_switch_rows_show(self):
        app = self.sw_app()
        app.handle_key("u")
        app.status = ""
        app.right_sel = 1
        lines = app.render(30, 100)
        spans = app.styles(lines, 30, 100)
        x0 = app._layout(30, 100)[0] + 2
        y, row = next((y, r) for y, r in app._shown if r.get("key") == "sw:mcp:context7")
        self.assertTrue(row["text"].startswith(" ◉%s context7" % tui.MARKED), row["text"])
        marked = [(x, n) for yy, x, n, role in spans if yy == y and role == "marked"]
        self.assertEqual(marked, [(x0 + 2, 2 + len("context7"))])
        skill = next(r for _, r in app._shown if r.get("key") == "sw:skill:x")
        self.assertFalse(skill["marked"])
        self.assertEqual(skill["text"][2], " ")
        self.assertIn("context7  ·  marked  ·  MCP server", lines[-7])
        self.assertIn("2 marked: context7, superpowers; o switches them, esc unmarks",
                      lines[-4])
        self.assertIn("marked 2: -7.5k at start", lines[1])   # the title as before
        app.right_sel = 3
        self.assertNotIn("·  marked", app.render(30, 100)[-7])

    def test_v_marks_and_o_opens_the_batch(self):
        app = self.sw_app()
        self.select(app, "sw:skill:x")
        app.handle_key("v")
        self.assertIn("marked 1: -300 at start", app.right_title(85))
        app.handle_key("o")
        self.assertIsNotNone(app.batch_plan)
        self.assertEqual(app.batch_plan["dir"], self.server)
        self.assertEqual([it["kind"] for it in app.batch_plan["items"]], ["skill"])
        app.handle_key("n")
        self.assertEqual(app.status, "nothing changed")

    def test_space_marks_and_unmarks_a_switch_row(self):
        app = self.sw_app()
        self.select(app, "sw:skill:x")
        app.handle_key(" ")
        self.assertEqual(app.marks[app._current_id()], {SKILL_KEY})
        self.assertIn("marked 1", app.right_title(85))
        app.handle_key(" ")
        self.assertEqual(app.marks[app._current_id()], set())

    def test_o_on_everywhere_plugin_asks_where(self):
        app = self.sw_app()
        self.select(app, "sw:plugin:" + F.SUPERPOWERS)
        app.handle_key("O")
        self.assertIsNotNone(app.batch_scope_plan)

    def test_apply_names_running_sessions_and_undo(self):
        app = self.sw_app()
        self.select(app, "sw:mcp:context7")
        app.handle_key("v")
        app.handle_key("o")
        self.assertIn("off", app.overlay[0])
        self.assertIn("in this folder only", " ".join(app.overlay[1]))
        app.handle_key("y")
        self.changed()
        self.assertIn("U undoes", app.status)
        running = app._running_here(self.server)
        self.assertTrue(running)
        for x in running:
            self.assertIn(resolve.session_display(x), app.status)
        self.assertEqual(app.last_batch["items"][0]["prev"], True)
        app.handle_key("U")
        self.assertTrue(app.overlay[0].startswith("undo: turn on 1"), app.overlay)
        self.assertIn("Undo the last batch", app.overlay[1][0])
        app.handle_key("y")
        self.changed()
        self.assertEqual(self.off_list(), [])

    def test_undo_lists_gone_rows(self):
        app = self.sw_app()
        app.last_batch = {"dir": self.server, "scope": "local", "items": [
            {"sid": ("mcp", "nope"), "prev": True, "kind": "mcp", "name": "gone-one"}]}
        app.handle_key("U")
        text = "\n".join(app.overlay[1])
        self.assertIn("gone-one: no longer here", text)
        self.assertIsNone(app.batch_plan)

    def test_undo_finds_a_plugin_without_skills(self):
        app = self.sw_app()
        app.last_batch = {"dir": self.server, "scope": "local", "items": [
            {"sid": ("plugin", F.LUA), "prev": True, "kind": "plugin", "name": "lua-lsp"}]}
        app.handle_key("U")
        self.assertIsNotNone(app.batch_plan, app.overlay)
        self.assertEqual(app.batch_plan["items"][0]["id"], F.LUA)
        app.handle_key("n")

    def test_undo_elsewhere_says_where(self):
        app = self.sw_app()
        app.last_batch = {"dir": self.home, "scope": "user", "items": []}
        app.handle_key("U")
        self.assertIn("show that folder first", app.status)

    def test_o_puts_each_plugin_where_its_suggestion_says(self):
        app = self.sw_app()
        inv = app.loader.inventory(self.server)[0]
        lua = next(n for n in inv.plugins if n.target.plugin.id == F.LUA)
        sl = app.switch_list()[0]
        sl.rows[1].suggestion = "everywhere"          # superpowers: user settings
        sl.rows.append(sw("plugin:" + F.LUA, "plugin", "lua-lsp", lua, at=100,
                          all_=3, sug="here"))        # lua-lsp: this folder only
        app.handle_key("u")
        app.handle_key("o")
        self.assertIsNone(app.batch_scope_plan)       # o does not ask: per plugin
        scopes = {it["id"]: it["choice"]["scope"] for it in app.batch_plan["items"]
                  if it["kind"] == "plugin"}
        self.assertEqual(scopes, {F.SUPERPOWERS: "user", F.LUA: "local"})
        text = "\n".join(app.overlay[1])
        self.assertIn("--scope user", text)
        self.assertIn("--scope local", text)
        app.handle_key("y")
        self.changed()
        # lua-lsp is off in the fixture: o turns it on, in this folder too.
        self.assertEqual(sorted(self.plugin_calls), sorted(
            [(F.SUPERPOWERS, False, "user"), (F.LUA, True, "local")]))
        self.assertEqual({e["name"]: e["scope"] for e in app.last_batch["items"]
                          if e["kind"] == "plugin"},
                         {"superpowers": "user", "lua-lsp": "local"})

    def test_undo_reads_the_files_not_the_old_rows(self):
        app = self.sw_app()
        node = app.loader.inventory(self.server)[0]
        node = next(n for n in tui._walk_nodes(node.nodes) if n.key == MCP_KEY)
        self.assertTrue(tui.node_switch(node))        # the rows still say on
        sid = tui.switch_id(node)
        self.set_off_list([sid[1]])                   # but the file says off now
        app.last_batch = {"dir": self.server, "scope": "local", "items": [
            {"sid": sid, "prev": True, "kind": "mcp", "name": "context7"}]}
        app.handle_key("U")
        self.assertIsNotNone(app.batch_plan, app.overlay)
        self.assertEqual([it["on"] for it in app.batch_plan["items"]], [True])
        app.handle_key("n")

    def test_undo_from_another_tool(self):
        app = tui.App(self.home)
        select_item(app, "tool", lambda it: it["tool"] == "disk")
        app.render(30, 120)
        app.last_batch = {"dir": self.home, "scope": "user", "items": [
            {"sid": ("mcp", "nope"), "prev": True, "kind": "mcp", "name": "gone-one"}]}
        app.handle_key("U")
        self.assertNotIn("still reading", app.status or "")
        self.assertIn("gone-one: no longer here", "\n".join(app.overlay[1]))

    def test_keys_line(self):
        app = self.sw_app()
        self.select(app, "sw:mcp:context7")
        text = app.keys_text(80)
        self.assertIn("u mark suggested", text)
        self.assertIn("space mark", text)



class RealDataTest(BatchBase):
    """Against the real resolve.switches (no stub)."""

    def test_real_rows_render_and_switch(self):
        app = tui.App(self.home)
        select_item(app, "tool", lambda it: it["tool"] == "switches")
        app.sw_dir = self.server
        app.expanded.add(tui.SW_FREE)
        for w in (60, 80, 120):
            for ln in app.render(30, w):
                self.assertEqual(tui.dwidth(ln), w, (w, ln))
        app.handle_key("tab")
        rows = app.right_rows(85)
        keys = [r["sw"].key for r in rows if r["kind"] == "switch"]
        self.assertIn("plugin:" + F.SUPERPOWERS, keys)
        self.assertEqual(len(keys), len(set(keys)))         # each switch once
        app.right_sel = next(i for i, r in enumerate(rows) if r.get("sw") is not None
                             and r["sw"].key == "plugin:" + F.SUPERPOWERS)
        app.handle_key("o")
        self.assertEqual([it["kind"] for it in app.batch_plan["items"]], ["plugin"])
        self.assertEqual(app.batch_plan["dir"], self.server)
        app.handle_key("n")


if __name__ == "__main__":
    import unittest
    unittest.main()
