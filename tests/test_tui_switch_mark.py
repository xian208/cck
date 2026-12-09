"""The switch mark: every right-pane row shows whether o turns it on or off
(◉ on, ○ off, blank: o cannot switch it), from the same source as
the o handler."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, each_row, goto, goto_plugin, select_item  # noqa: E402
from cck import model as M, resolve, sources, tui  # noqa: E402
import unittest  # noqa: E402

ON, OFF = "◉", "○"


class MarkMatchesOTest(Base):
    def setUp(self):
        super().setUp()
        self.calls = []
        real = sources.set_plugin_enabled

        def fake(plugin_id, on, scope, cwd):
            self.calls.append((plugin_id, on))
            return False, "not run in this test"
        sources.set_plugin_enabled = fake
        self.addCleanup(setattr, sources, "set_plugin_enabled", real)

    def press_o(self, app):
        """What o did on the selected row: True (turns it on), False
        (turns it off) or None (refused)."""
        self.calls[:] = []
        app.overlay, app.mcp_plan, app.toggle_plan = None, None, None
        app._sel_lost = False
        app.handle_key("o")
        did = None
        if self.calls:
            did = self.calls[0][1]
        elif app.mcp_plan is not None:
            did = not app.mcp_plan["off"]
        app.overlay, app.mcp_plan, app.toggle_plan = None, None, None
        return did

    def check_app(self, app, width):
        seen = {ON: 0, OFF: 0, " ": 0}
        for path, row in each_row(app, width):
            if row["kind"] != "node":
                continue
            text = row["text"]
            mark = text[1]
            self.assertIn(mark, (ON, OFF, " "), text)
            seen[mark] += 1
            self.kinds.add((row["node"].kind, mark))
            keys = dict(app._inv_keys())
            self.assertEqual("o" in keys, mark != " ", (row["node"].key, keys))
            did = self.press_o(app)
            want = {ON: False, OFF: True, " ": None}[mark]
            self.assertEqual(did, want, (path, row["node"].key, text, app.status))
            if mark == " ":
                # a row without a switch says why for that row, not a
                # general hint about which rows o works on
                self.assertNotIn("select one of those rows", app.status)
                self.assertTrue(app.status, row["node"].key)
            # the name starts after the fold mark, the switch mark and a space
            self.assertEqual(text[2], " ", text)
        return seen

    def test_every_fixture_row(self):
        # off here, so that some MCP server row shows the off mark
        path = sources.claude_json_path()
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("projects", {}).setdefault(self.server, {})[
            "disabledMcpServers"] = ["claude.ai Notion"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        total = {ON: 0, OFF: 0, " ": 0}
        self.kinds = set()
        for width in (80, 120):
            app = tui.App(self.home)
            app.render(30, width)
            for i, it in enumerate(app.items):
                if it["kind"] not in ("project", "session"):
                    continue
                app.left_sel = i
                app.render(30, width)
                if app.inventory()[0] is None:
                    continue
                rw = app._layout(30, width)[1]
                for k, v in self.check_app(app, rw).items():
                    total[k] += v
        self.assertTrue(total[ON] and total[OFF] and total[" "], total)
        # plugins (and their Skills owners) all three ways; servers on and
        # off here (no mark: test_unreadable_off_list_means_no_mark)
        for want in [("plugin", m) for m in (ON, OFF, " ")] + [("server", ON),
                                                                ("server", OFF)]:
            self.assertIn(want, self.kinds)

    def test_unreadable_off_list_means_no_mark(self):
        path = sources.claude_json_path()
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("projects", {}).setdefault(self.server, {})[
            "disabledMcpServers"] = "not a list"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        app.render(30, 120)
        goto(app, "MCP servers")
        app.handle_key("enter")
        rows = [r for r in app.right_rows(120) if r["kind"] == "node"
                and r["node"].kind == "server"]
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r["text"][1], " ", r["text"])
        app.right_sel = app.right_rows(120).index(rows[0])
        self.assertIsNone(self.press_o(app))
        self.assertIn("could not be read", app.status)


class MarkTextTest(Base):
    def app_at(self, path):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == path)
        app.render(30, 120)
        return app

    def test_plugins_group_80_and_120(self):
        for width in (80, 120):
            app = self.app_at(self.home)
            rw = app._layout(30, width)[1]
            lines = app.render(30, width)
            head = goto(app, "Plugins", width=rw)
            app.handle_key("enter")
            texts = {r["node"].target.plugin.id: r["text"] for r in app.right_rows(rw)
                     if r["kind"] == "node"}
            self.assertTrue(texts[F.SUPERPOWERS].startswith(" " + ON + " superpowers"),
                            texts[F.SUPERPOWERS])
            self.assertTrue(texts[F.LUA].startswith(" " + OFF + " lua-lsp"), texts[F.LUA])
            # built in, account-synced: no mark
            for pid in (F.EASEL, F.LEARNING_KIT):
                self.assertEqual(texts[pid][:3], "   ", texts[pid])
            # names are not cut and the columns line up with the header
            lay = app._inv_lays[rw]
            header = app.right_head(rw)
            state_x = tui.INV_LEAD + lay["name"] + 1
            self.assertEqual(header.index("state"), state_x, header)
            for t in texts.values():
                self.assertNotIn("…", t[:state_x], t)
                self.assertEqual(t[state_x - 1], " ", t)
                self.assertEqual(tui.dwidth(t), rw)
            self.assertTrue(head)
            for ln in app.render(30, width):
                self.assertEqual(tui.dwidth(ln), width, ln)

    def test_header_clicks_line_up(self):
        app = self.app_at(self.home)
        rw = app._layout(30, 80)[1]
        app.render(30, 80)
        goto(app, "Plugins", width=rw)
        app.handle_key("enter")
        app.right_rows(rw)
        header = app.right_head(rw)
        for a, b, col in app.header_spans(rw):
            word = {"name": "name", "state": "state", "tokens": "tokens",
                    "note": "note"}[col]
            self.assertIn(word, header[a:b], (col, header[a:b]))

    def test_skills_owners(self):
        app = self.app_at(self.home)
        goto(app, "Skills")
        app.handle_key("enter")
        rows = {r["node"].name: r["text"] for r in app.right_rows(120)
                if r["kind"] == "node"}
        self.assertEqual(rows["superpowers"][:2], tui.CLOSED_MARK + ON, rows["superpowers"])
        self.assertEqual(rows["learning-kit"][1], " ", rows["learning-kit"])

    def test_unused_plugins_row(self):
        st = M.PluginState(plugin=M.Plugin(id="x@m", name="x", marketplace="m",
                                           version="1"),
                           mark=M.MARK_GLOBAL, src=M.LAYER_USER, usage=M.Usage(count=0),
                           tokens=5, skills=[], effective=True)
        for width in (53, 85):
            row = tui._plugin_row(st, width, False)
            self.assertEqual(row["text"][:2], tui.CLOSED_MARK + ON, row["text"])
            header = tui.plugin_header(width)
            self.assertEqual(header.index("state" if tui.is_wide(width) else "st"),
                             tui.lead(width), header)
            self.assertEqual(row["text"].index("on"), tui.lead(width), row["text"])
        ro = M.PluginState(plugin=st.plugin, mark=M.MARK_READONLY, src=M.LAYER_BUILTIN,
                           usage=M.Usage(count=0), tokens=5, skills=[], effective=True)
        self.assertEqual(tui._plugin_row(ro, 85, False)["text"][1], " ")
        # the CLI table has no switch mark
        self.assertTrue(tui.plugin_row_text(st, 85, words=False).startswith(" [G] "))

    def test_ascii_fallback(self):
        self.assertEqual((ON + OFF).translate(tui.BOX_ASCII), "+-")

    def test_help_has_the_legend(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertIn(ON + " on, " + OFF + " off: o switches it", text)


class SwitchableCountTest(unittest.TestCase):
    def test_group_count_matches_marks_below(self):
        def walk(ns):
            for n in ns:
                yield n
                yield from walk(n.children or [])
        with F.fake_env():
            import os
            d = os.environ["HOME"]
            inv = resolve.inventory(d, resolve.context_start(d))
            self.assertTrue(any(tui.switchable_count(g) for g in inv.nodes))
            for g in inv.nodes:
                marked = {id(c) for c in walk(g.children or [])
                          if tui.node_switch(c) is not None}
                self.assertEqual(tui.switchable_count(g), len(marked), g.name)
                shown = tui.state_forms(g)[0]
                self.assertEqual("switchable" in shown, bool(marked), shown)
