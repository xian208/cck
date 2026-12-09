"""o: turning a plugin on or off through claude plugin enable/disable."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, goto_plugin, select_item  # noqa: E402
from cck import sources, tui  # noqa: E402

W, H = 100, 30


class ToggleTest(Base):
    def app_at(self, path):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == path)
        app.handle_key("tab")
        return app

    def select(self, app, pid):
        """The plugin's row in the Plugins group of the right pane."""
        goto_plugin(app, pid)

    def toggles(self):
        return [c["argv"] for c in self.fx.argv_calls() if c["argv"][1] in sources.TOGGLE_VERBS]

    def test_off_here_for_me(self):
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("O")
        self.assertEqual(app.overlay[0], "turn superpowers off")
        text = "\n".join(app.overlay[1])
        self.assertIn("settings.local.json", text)
        self.assertIn("In every directory", text)
        self.assertTrue(app.slow_key("1"))
        app.handle_key("1")                      # local
        self.changed()
        self.assertEqual(self.toggles(), [["plugin", "disable", F.SUPERPOWERS, "--scope",
                                           "local", "--json"]])
        with open(os.path.join(self.server, ".claude", "settings.local.json")) as f:
            self.assertIs(json.load(f)["enabledPlugins"][F.SUPERPOWERS], False)
        self.assertIn("superpowers turned off in ~/service/hpc-arena-server only", app.status)
        self.assertIsNone(app.overlay)
        app.render(H, W)
        ov = app.loader.overview(self.server)
        st = next(x for x in ov.states if x.plugin.id == F.SUPERPOWERS)
        self.assertIs(st.effective, False)       # reloaded

    def test_cancel_changes_nothing(self):
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("O")
        self.assertFalse(app.slow_key("x"))
        app.handle_key("x")
        self.assertIsNone(app.overlay)
        self.assertIsNone(app.toggle_plan)
        self.assertEqual(app.status, "nothing changed")
        self.assertEqual(self.toggles(), [])

    def test_home_offers_user_and_local(self):
        app = self.app_at(self.home)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("O")
        scopes = [c["scope"] for c in app.toggle_plan["choices"]]
        self.assertEqual(scopes, ["user", "local"])
        app.handle_key("esc")
        self.assertEqual(self.toggles(), [])

    def test_note_when_a_later_layer_wins(self):
        # frontend-design is on in user settings and turned off here by local.
        app = self.app_at(self.server)
        self.select(app, F.FRONTEND)
        st = app.selected_plugin_state()
        self.assertIs(st.effective, False)
        app.handle_key("O")
        by = {c["scope"]: c for c in app.toggle_plan["choices"]}
        self.assertEqual(by["local"]["note"], "")
        self.assertIn("local settings still turn it off", by["user"]["note"])
        self.assertIn("local settings still turn it off", by["project"]["note"])
        app.handle_key("esc")

    def test_failure_is_shown(self):
        os.environ["FAKE_CLAUDE_MODE"] = "fail:plugin disable"
        self.addCleanup(os.environ.pop, "FAKE_CLAUDE_MODE", None)
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("O")
        app.handle_key("3")
        self.assertIn("could not turn superpowers off", app.overlay[0])
        self.assertIn("simulated failure", "\n".join(app.overlay[1]))

    def test_not_a_plugin(self):
        app = tui.App(self.home)
        app.handle_key("O")                      # left pane
        self.assertIn("select a plugin", app.status)
        self.assertIsNone(app.overlay)

    def test_missing_plugin_cannot_be_turned_on_but_off(self):
        app = self.app_at(self.server)
        self.select(app, F.GHOST)
        app.handle_key("O")
        self.assertEqual(app.overlay[0], "turn ghost-plugin off")
        app.handle_key("esc")

    def test_bad_arguments_never_run(self):
        for pid, scope in (("x; rm -rf /", "user"), ("x@m", "global"), (None, "user")):
            self.assertRaises(ValueError, sources.set_plugin_enabled, pid, True, scope, "/")
        self.assertEqual(self.toggles(), [])

    def test_o_in_a_project_is_this_project_only(self):
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        self.assertTrue(app.slow_key("o"))
        app.handle_key("o")
        self.changed()
        self.assertIsNone(app.overlay)                   # no question
        self.assertEqual(self.toggles(), [["plugin", "disable", F.SUPERPOWERS, "--scope",
                                           "local", "--json"]])
        self.assertIn("superpowers turned off in ~/service/hpc-arena-server only",
                      app.status)
        self.assertIn("o again undoes it", app.status)
        app.render(H, W)
        self.select(app, F.SUPERPOWERS)
        self.assertEqual(app.selected_row()["node"].state, "off here")
        self.assertIn("off here", app.selected_row()["text"])
        app.handle_key("o")                              # undo
        self.changed()
        self.assertEqual(self.toggles()[-1][1], "enable")
        self.assertEqual(self.toggles()[-1][4], "local")
        app.render(H, W)
        self.select(app, F.SUPERPOWERS)
        self.assertEqual(app.selected_row()["node"].state, "on")

    def test_o_in_home_is_every_directory(self):
        app = self.app_at(self.home)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("o")
        self.changed()
        self.assertEqual(self.toggles(), [["plugin", "disable", F.SUPERPOWERS, "--scope",
                                           "user", "--json"]])
        self.assertIn("for every directory", app.status)
        with open(self.fx.path(".claude", "settings.json")) as f:
            self.assertIs(json.load(f)["enabledPlugins"][F.SUPERPOWERS], False)

    def test_keys_offer_o_on_plugins(self):
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        self.assertIn("o off here only", app.keys_text(120))
        narrow = app.keys_text(60)                   # too narrow: the short form
        self.assertNotIn("here only", narrow)
        self.assertIn("? help", narrow)

    def test_keys_line_names_layer(self):
        app = self.app_at(self.home)
        self.select(app, F.SUPERPOWERS)
        st = app.selected_plugin_state()
        self.assertEqual(app.toggle_hint(st), "off everywhere")
        self.assertIn("o off everywhere", app.keys_text(120))
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        st = app.selected_plugin_state()
        self.assertEqual(app.toggle_hint(st), "off here only")
        self.assertIn("o off here only", app.keys_text(120))
        # frontend-design is turned off here by the local layer.
        self.select(app, F.FRONTEND)
        st = app.selected_plugin_state()
        self.assertEqual(app.toggle_hint(st), "on here only")
        self.assertIn("o on here only", app.keys_text(120))
        self.assertEqual(self.toggles(), [])

    def test_toggle_hint_overridden_here(self):
        # In ~ o writes user settings; a local layer in ~ that says the
        # opposite would still win, so o has no effect there.
        path = os.path.join(self.home, ".claude", "settings.local.json")
        with open(path) as f:
            data = json.load(f)
        data.setdefault("enabledPlugins", {})[F.SUPERPOWERS] = True
        with open(path, "w") as f:
            json.dump(data, f)
        self.changed()
        app = self.app_at(self.home)
        self.select(app, F.SUPERPOWERS)
        st = app.selected_plugin_state()
        self.assertEqual(app.toggle_hint(st), "overridden here")

    def test_toggle_status_mentions_reload_plugins(self):
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("o")
        self.changed()
        self.assertIn("/reload-plugins", app.status)

    def test_help_mentions_reload_plugins(self):
        self.assertIn("/reload-plugins", "\n".join(tui.HELP_TEXT))


if __name__ == "__main__":
    unittest.main()
