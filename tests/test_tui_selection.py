"""The right pane keeps its selection by row, not index, across background
rebuilds; o / O never act on a row the user did not choose, nor on a row
whose node does not offer them."""

import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, goto_plugin, node_rows, select_item  # noqa: E402
from cck import sources, tui  # noqa: E402
from cck.tui import node_at  # noqa: E402


class SelectionTest(Base):
    def app_at(self, path):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == path)
        app.handle_key("tab")
        return app

    def toggles(self):
        return [c["argv"] for c in self.fx.argv_calls()
                if c["argv"][0] == "plugin" and c["argv"][1] in sources.TOGGLE_VERBS]

    def rebuilt(self, app, change):
        """Make app show a copy of its inventory with the shown level's
        children changed by change(list) (as a background rebuild would)."""
        inv = app.inventory()[0]
        inv2 = copy.copy(inv)
        inv2.nodes = copy.deepcopy(inv.nodes)
        node = node_at(inv2.nodes, app.inv_path())[0]
        node.children[:] = change(list(node.children))
        app.inventory = lambda: (inv2, "", False)

    def test_reorder_keeps_the_selected_plugin(self):
        app = self.app_at(self.server)
        goto_plugin(app, F.SUPERPOWERS)
        app.render(30, 120)
        before = [r["node"].name for r in node_rows(app)]
        self.rebuilt(app, lambda ks: ks[::-1])
        self.assertNotEqual(before, [r["node"].name for r in node_rows(app)])
        self.assertEqual(app.selected_row(120)["node"].target.plugin.id, F.SUPERPOWERS)
        app.handle_key("o")
        self.assertEqual([a[2] for a in self.toggles()], [F.SUPERPOWERS])
        self.changed()

    def test_row_gone_refuses_once(self):
        app = self.app_at(self.server)
        goto_plugin(app, F.SUPERPOWERS)
        app.render(30, 120)
        self.rebuilt(app, lambda ks: [k for k in ks if getattr(
            k.target, "plugin", None) is None or k.target.plugin.id != F.SUPERPOWERS])
        app.handle_key("o")
        self.assertEqual(self.toggles(), [])
        self.assertIn("the list changed", app.status)
        app.status = ""
        app.handle_key("O")   # the second key acts on what is shown now
        self.assertNotIn("the list changed", app.status)
        self.assertIsNotNone(app.overlay)

    def test_read_only_plugin_has_no_o(self):
        app = self.app_at(self.server)
        goto_plugin(app, F.LEARNING_KIT)   # account-synced: cck cannot toggle it
        self.assertNotIn("o", app.selected_row(120)["node"].actions)
        self.assertNotIn(" o ", " " + app.keys_text(120))
        app.handle_key("o")
        app.handle_key("O")
        self.assertEqual(self.toggles(), [])
        self.assertIsNone(app.overlay)
        self.assertIn("cannot be turned on or off", app.status)
