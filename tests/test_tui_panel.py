"""The bottom panel for a project in the left pane: at most three lines,
what it is, the one point that matters ("! " in the warn color only when
something needs doing), and a dim line of facts; e explains it in full."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_tui_app import SharedHomeApp  # noqa: E402
from cck import tui  # noqa: E402

H = 30


def panel_of(app, width):
    """The panel lines (without the border and the leading space)."""
    lines = app.render(H, width)
    n = tui.detail_rows(H)
    return [ln[2:-1].rstrip() for ln in lines[-n - 3:-3]]


def select_project(app, path):
    app.focus = "left"
    app.left_sel = [i for i, it in enumerate(app.items) if it["kind"] == "project"
                    and os.path.realpath(it["project"].path) == os.path.realpath(path)][0]


class ProjectPanelFunctionTest(unittest.TestCase):
    """tui.project_panel: [(text, role)] from plain data."""

    def test_calm_project_has_no_warning(self):
        out = tui.project_panel("~/src/app", "project", [], ([], []), [], 0, 77)
        self.assertEqual(out[0], ("~/src/app  ·  project", "head"))
        self.assertEqual(out[1], ("plugins here follow user settings", None))
        self.assertEqual(len(out), 2)

    def test_calm_home(self):
        out = tui.project_panel("~", "home", [], ([], []), [], 0, 77)
        self.assertEqual(out[0][0], "~  ·  home")
        self.assertFalse(out[1][0].startswith("!"))
        self.assertIn("user settings", out[1][0])

    def test_differences_are_the_key_point(self):
        out = tui.project_panel("~/s", "project", [], (["pyright-lsp"], ["frontend-design"]),
                                [], 0, 77)
        self.assertEqual(out[1], ("pyright-lsp on here, frontend-design off here", None))
        home = tui.project_panel("~", "home", [], ([], ["context7"]), [], 0, 77)
        self.assertEqual(home[1], ("local settings: context7 off here", None))

    def test_session_needing_restart_warns(self):
        out = tui.project_panel("~/s", "project", [("hpcjudge-deploy", True),
                                                   ("calm", False)], ([], ["superpowers"]),
                                [], 2, 77)
        self.assertEqual(out[0][0], "~/s  ·  project  ·  2 sessions")
        self.assertEqual(out[1], ("! hpcjudge-deploy needs a restart", "warn"))
        # what was the key point moves to the facts line
        self.assertEqual(out[2], ("superpowers off here  ·  2 plugin updates", "dim"))

    def test_missing_plugin_warns_first(self):
        out = tui.project_panel("~/s", "project", [("a", True)], ([], []), ["ghost"], 0, 77)
        self.assertEqual(out[1], ("! ghost is in settings but not installed", "warn"))
        self.assertEqual(out[2], ("a needs a restart", "dim"))

    def test_unreadable_settings_warn(self):
        out = tui.project_panel("~/s", "project", [], "settings unk", None, 0, 77)
        self.assertEqual(out[1][1], "warn")
        self.assertTrue(out[1][0].startswith("! "))

    def test_gone_folder(self):
        out = tui.project_panel("~/old", "folder gone", [], "", None, 0, 77)
        self.assertEqual(out[0][0], "~/old  ·  folder gone")
        self.assertNotEqual(out[1][1], "warn")

    def test_narrow_drops_facts_and_shortens_not_cut(self):
        names = ["plugin-%d" % i for i in range(9)]
        sessions = [("a-very-long-session-name-that-goes-on-and-on-%d" % i, True)
                    for i in range(3)]
        for w in (37, 57, 77):
            out = tui.project_panel("~/service/hpc-arena-server", "project", sessions,
                                    (names, names), ["ghost-a", "ghost-b"], 4, w)
            self.assertLessEqual(len(out), 3)
            for text, _ in out:
                self.assertLessEqual(tui.dwidth(text), w, (w, text))
                self.assertNotIn("…", text, (w, text))
            self.assertEqual(out[1][1], "warn")


class ProjectPanelAppTest(SharedHomeApp, unittest.TestCase):

    def projects(self):
        return [it["project"].path for it in self.app.items if it["kind"] == "project"]

    def test_every_project_panel_is_short(self):
        for path in self.projects():
            for w in (80, 120):
                select_project(self.app, path)
                panel = [ln for ln in panel_of(self.app, w) if ln]
                self.assertLessEqual(len(panel), 3, panel)
                self.assertGreaterEqual(len(panel), 2, panel)
                for ln in panel:
                    self.assertNotIn("…", ln, panel)
                self.assertTrue(panel[0].startswith(tui.short_path(path, self.fx.home)),
                                panel)
                self.assertNotIn("enter opens", " ".join(panel))

    def test_roles_follow_the_lines(self):
        a = self.app
        select_project(a, self.fx.projects["server"])
        lines = a.render(H, 80)
        spans = a.styles(lines, H, 80)
        first = len(lines) - 3 - tui.detail_rows(H)
        panel = panel_of(a, 80)
        warn_rows = {y for y, x, n, role in spans if role == "warn" and first <= y < first + 4}
        dim_rows = {y for y, x, n, role in spans if role == "dim" and first <= y < first + 4}
        why_rows = {y for y, x, n, role in spans if role == "why" and first <= y < first + 4}
        self.assertEqual(warn_rows, {first + 1} if panel[1].startswith("! ") else set())
        self.assertIn(first + 2, dim_rows)
        self.assertEqual(why_rows, set())

    def test_fixture_projects(self):
        a = self.app
        # The fixture names ghost-plugin in user settings without installing
        # it: every directory warns about it first.
        select_project(a, self.fx.projects["server"])
        panel = panel_of(a, 80)
        self.assertEqual(panel[0], "~/service/hpc-arena-server  ·  project  ·  1 session")
        self.assertEqual(panel[1], "! ghost-plugin is in settings but not installed")
        # then, dim, the other thing to do and how its settings differ
        self.assertEqual(panel[2], "hpcjudge-deploy-systemtest-prep needs a restart"
                                   "  \u00b7  1 on here, 1 off here")
        select_project(a, self.fx.projects["runner"])
        panel = panel_of(a, 80)
        self.assertEqual(panel[0], "~/service/hpc-arena-runner  ·  project")
        # not the next project's difference (it used to leak in)
        self.assertNotIn("pyright", " ".join(panel))
        select_project(a, self.fx.home)
        panel = panel_of(a, 80)
        self.assertTrue(panel[0].startswith("~  ·  home"), panel)
        self.assertIn("local settings: context7 off here", panel[2])

    def test_e_explains_the_project(self):
        a = self.app
        select_project(a, self.fx.home)
        a.handle_key("e")
        self.assertIsNotNone(a.overlay)
        text = " ".join(a.overlay[1])
        self.assertIn("project settings file is the user settings file", text)
        self.assertIn("context7", text)
        self.assertIn("ghost-plugin", text)
        a.overlay = None
        select_project(a, self.fx.projects["server"])
        a.handle_key("e")
        text = " ".join(a.overlay[1])
        self.assertIn("in this directory only", text)
        self.assertIn("frontend-design", text)


if __name__ == "__main__":
    unittest.main()
