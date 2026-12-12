"""o: turning a plugin on or off through claude plugin enable/disable (the
same confirmation as a batch: O asks where, then y applies)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto, goto_plugin, select_item

from cck import sources, tui

W, H = 100, 30


class ToggleTest(Base):
    def app_at(self, path):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == path)
        app.handle_key("tab")
        return app

    def select(self, app, pid):
        """The plugin's row in the right pane (its owner row under Skills)."""
        goto_plugin(app, pid)

    @staticmethod
    def state(app):
        """The PluginState of the selected plugin row."""
        return app.selected_row()["node"].target

    def toggles(self):
        return [c["argv"] for c in self.fx.argv_calls() if c["argv"][1] in ("enable", "disable")]

    def test_off_here_for_me(self):
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("O")
        self.assertEqual(app.overlay[0], "turn superpowers off: where")
        text = "\n".join(app.overlay[1])
        self.assertIn("settings.local.json", text)
        self.assertIn("In every directory", text)
        app.handle_key("1")                      # local
        self.assertIn("--scope local", "\n".join(app.overlay[1]))
        self.assertEqual(self.toggles(), [])     # nothing before y
        self.assertTrue(app.slow_key("y"))
        app.handle_key("y")
        self.changed()
        self.assertEqual(self.toggles(), [["plugin", "disable", F.SUPERPOWERS, "--scope",
                                           "local", "--json"]])
        with open(os.path.join(self.server, ".claude", "settings.local.json")) as f:
            self.assertIs(json.load(f)["enabledPlugins"][F.SUPERPOWERS], False)
        self.assertIn("superpowers turned off in ~/service/hub-store-server only", app.status)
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
        self.assertIsNone(app.batch_scope_plan)
        self.assertEqual(app.status, "nothing changed")
        self.assertEqual(self.toggles(), [])

    def test_home_offers_user_and_local(self):
        app = self.app_at(self.home)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("O")
        scopes = [c["scope"] for c in app.batch_scope_plan["choices"]]
        self.assertEqual(scopes, ["user", "local"])
        app.handle_key("esc")
        self.assertEqual(self.toggles(), [])

    def test_note_when_a_later_layer_wins(self):
        # frontend-design is on in user settings and turned off here by local.
        app = self.app_at(self.server)
        self.select(app, F.FRONTEND)
        st = self.state(app)
        self.assertIs(st.effective, False)
        app.handle_key("O")
        by = {c["scope"]: c for c in app.batch_scope_plan["choices"]}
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
        app.handle_key("y")
        self.assertEqual("switched 0 of 1", app.overlay[0])
        self.assertIn("failed", "\n".join(app.overlay[1]))
        self.assertIn("simulated failure", "\n".join(app.overlay[1]))

    def test_not_a_plugin(self):
        app = tui.App(self.home)
        app.handle_key("O")                      # left pane
        self.assertIn("select a row in the right pane", app.status)
        self.assertIsNone(app.overlay)

    def test_missing_plugin_cannot_be_turned_on_but_off(self):
        app = self.app_at(self.server)
        goto(app, "Needs attention", "ghost-plugin")   # no skills: listed there
        app.handle_key("O")
        self.assertEqual(app.overlay[0], "turn ghost-plugin off: where")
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
        self.assertEqual(app.overlay[0], "turn off 1")    # one confirmation, no where
        self.assertEqual(self.toggles(), [])
        app.handle_key("y")
        self.changed()
        self.assertIsNone(app.overlay)
        self.assertEqual(self.toggles(), [["plugin", "disable", F.SUPERPOWERS, "--scope",
                                           "local", "--json"]])
        self.assertIn("superpowers turned off in ~/service/hub-store-server only",
                      app.status)
        self.assertIn("o again or U undoes it", app.status)
        app.render(H, W)
        self.select(app, F.SUPERPOWERS)
        self.assertTrue(app.selected_row()["node"].state.startswith("off here"))
        self.assertIn("off here", app.selected_row()["text"])
        app.handle_key("o")                              # undo
        app.handle_key("y")
        self.changed()
        self.assertEqual(self.toggles()[-1][1], "enable")
        self.assertEqual(self.toggles()[-1][4], "local")
        app.render(H, W)
        self.select(app, F.SUPERPOWERS)
        self.assertTrue(app.selected_row()["node"].state.startswith("on"))

    def test_o_in_home_is_every_directory(self):
        app = self.app_at(self.home)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("o")
        app.handle_key("y")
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
        st = self.state(app)
        self.assertEqual(app.toggle_hint(st), "off everywhere")
        self.assertIn("o off everywhere", app.keys_text(120))
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        st = self.state(app)
        self.assertEqual(app.toggle_hint(st), "off here only")
        self.assertIn("o off here only", app.keys_text(120))
        # frontend-design is turned off here by the local layer.
        self.select(app, F.FRONTEND)
        st = self.state(app)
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
        st = self.state(app)
        self.assertEqual(app.toggle_hint(st), "overridden here")

    def test_toggle_status_mentions_reload_plugins(self):
        app = self.app_at(self.server)
        self.select(app, F.SUPERPOWERS)
        app.handle_key("o")
        app.handle_key("y")
        self.changed()
        self.assertIn("/reload-plugins", app.status)

    def test_help_mentions_reload_plugins(self):
        self.assertIn("/reload-plugins", "\n".join(tui.HELP_TEXT))


if __name__ == "__main__":
    unittest.main()
