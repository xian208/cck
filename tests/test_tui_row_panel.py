"""The bottom panel of every row of the right pane's drill-down (round 4:
groups, plugins, skills and their owners, hooks, MCP servers and tools,
System parts, files): at most three lines in the head / key point /
facts form of the project panel, "! " in the warn color only when
something needs doing, never the old wrapped prose."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, each_row, goto, goto_plugin, select_item  # noqa: E402
from cck import tui  # noqa: E402

H = 40   # four panel lines on screen: the panel still uses at most three


class RowPanelTest(Base):
    def project_app(self, d, context=True):
        app = tui.App(d, loader=tui.Loader(context=context))
        select_item(app, "project", lambda it: os.path.realpath(it["project"].path)
                    == os.path.realpath(d))
        app.focus = "right"
        return app

    def panel(self, app, width, h=H):
        """[(text, role)] of the panel as drawn, and the style spans' roles."""
        lines = app.render(h, width)
        n = tui.detail_rows(h)
        first = len(lines) - 3 - n
        texts = [ln[2:-1].rstrip() for ln in lines[first:first + n]]
        spans = app.styles(lines, h, width)
        roles = {}
        for y, x, w, role in spans:
            if first <= y < first + n:
                roles.setdefault(y - first, set()).add(role)
        return texts, roles

    def check_all_rows(self, app, width):
        kinds = set()
        rw = app._layout(H, width)[1]
        for _, r in each_row(app, rw):
            texts, roles = self.panel(app, width)
            shown = [t for t in texts if t]
            where = (r["kind"], r.get("text", "")[:30], texts)
            self.assertIsNotNone(app._panel_roles, where)
            self.assertLessEqual(len(shown), 3, where)
            self.assertGreaterEqual(len(shown), 1, where)
            self.assertEqual(texts[3:], [""] * (len(texts) - 3), where)
            for t in texts:
                self.assertLessEqual(tui.dwidth(t), width - 3, where)
            # never the old prose's "why" color, and a "!" line is warn
            self.assertFalse(any("why" in v for v in roles.values()), where)
            for y, t in enumerate(texts):
                if t.startswith("! "):
                    self.assertIn("warn", roles.get(y, set()), where)
            # the facts line (dim) and the key line are never cut
            for t, role in zip(texts, app._panel_roles):
                if role in ("dim", "warn"):
                    self.assertNotIn("…", t, where)
            kinds.add(r["node"].kind)
        return kinds

    def test_every_row_has_a_short_panel(self):
        for d in (self.server, self.home):
            for w in (60, 80, 120):
                app = self.project_app(d)
                kinds = self.check_all_rows(app, w)
                self.assertTrue({"group", "plugin", "skill", "hook", "server", "system",
                                 "agent"} <= kinds, kinds)

    def test_every_row_when_context_fails(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="garbage:-p"):
            app = self.project_app(self.server)
            kinds = self.check_all_rows(app, 80)
        self.assertIn("server", kinds)

    def test_project_panel_in_the_left_pane(self):
        app = self.project_app(self.server)
        app.focus = "left"
        got, roles = self.panel(app, 80)
        self.assertTrue(got[0].startswith("~/service/hpc-arena-server  ·  project"), got)
        self.assertEqual(got[1], "! ghost-plugin is in settings but not installed")
        self.assertIn("warn", roles[1])

    def test_path_row_is_not_selected(self):
        app = self.project_app(self.server)
        goto(app, "Plugins")
        app.handle_key("enter")
        rows = app.right_rows(80)
        self.assertEqual(rows[0]["kind"], "path")
        self.assertFalse(rows[0]["sel"])
        self.assertEqual(app.right_sel, 1)
        app.handle_key("up")
        self.assertEqual(app.right_sel, 1)

    def test_missing_plugin_warns(self):
        app = self.project_app(self.server)
        goto_plugin(app, F.GHOST)
        texts, roles = self.panel(app, 80)
        self.assertTrue(texts[0].startswith("ghost-plugin"), texts)
        self.assertEqual(texts[1], "! on in user settings, but not installed")
        self.assertIn("warn", roles[1])
        # the Needs attention group lists it too, with the same panel
        goto(app, "Needs attention", "ghost-plugin")
        self.assertEqual(self.panel(app, 80)[0][1], texts[1])

    def test_plugin_panel(self):
        app = self.project_app(self.server)
        goto_plugin(app, F.FRONTEND)
        texts, roles = self.panel(app, 80)
        self.assertTrue(texts[0].startswith("frontend-design"), texts)
        self.assertEqual(texts[1], "on in user settings, turned off here by local settings")
        self.assertNotIn("warn", roles.get(1, set()))
        self.assertIn("1.2.0 available", texts[2])
        self.assertIn("dim", roles[2])

    def test_builtin_plugin_is_short(self):
        app = self.project_app(self.server)
        goto(app, "Plugins", "cc-plugin-plugin-authoring")
        texts, _ = self.panel(app, 80)
        self.assertEqual(texts[1], "built-in plugin, on: no settings file names it")
        self.assertNotIn("enabledPlugins", " ".join(texts))   # that is in e
        self.assertEqual(texts[3], "")

    def test_hook_and_mcp_groups(self):
        app = self.project_app(self.server)
        goto(app, "Hooks")
        texts, _ = self.panel(app, 80)
        self.assertTrue(texts[0].startswith("Hooks (3)"), texts)
        self.assertEqual(texts[1], "3 on")
        self.assertEqual(texts[3], "")
        goto(app, "MCP servers")
        texts, roles = self.panel(app, 80)
        self.assertTrue(texts[0].startswith("MCP servers ("), texts)
        self.assertIn("enter:", texts[2])

    def test_mcp_server_needing_a_login_warns(self):
        app = self.project_app(self.server)
        goto(app, "MCP servers", "context7")
        texts, roles = self.panel(app, 80)
        self.assertTrue(texts[1].startswith("! "), texts)
        self.assertIn("login", texts[1])
        self.assertIn("warn", roles[1])
        self.assertIn("1.2k", texts[2])   # the tokens move to the facts
        # A calm server: the tokens are the key point.
        goto(app, "MCP servers", "claude.ai Notion")
        texts, roles = self.panel(app, 80)
        self.assertIn("301", texts[1])
        self.assertNotIn("warn", roles.get(1, set()))

    def test_mcp_server_while_measuring_and_failed(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="garbage:-p"):
            app = self.project_app(self.server)
            goto(app, "MCP servers", "local-db")
            texts, _ = self.panel(app, 80)
        self.assertTrue(texts[0].startswith("local-db"), texts)
        self.assertEqual(texts[1], "loaded in its newest session here")
        self.assertIn("tokens unknown", texts[2])
        self.assertEqual(texts[3], "")

    def test_skill_panel(self):
        app = self.project_app(self.server)
        goto(app, "Skills", "superpowers", "brainstorming")
        texts, _ = self.panel(app, 80)
        self.assertTrue(texts[0].startswith("brainstorming  ·  superpowers"), texts)
        self.assertEqual(texts[3], "")

    def test_skill_group_panel(self):
        app = self.project_app(self.server)
        goto(app, "Skills", "superpowers")
        texts, _ = self.panel(app, 80)
        self.assertEqual(texts[0], "plugin superpowers")
        self.assertRegex(texts[1], r"on, \d+ skills?")
        self.assertIn("enter:", texts[2])
        self.assertEqual(texts[3], "")


if __name__ == "__main__":
    unittest.main()
