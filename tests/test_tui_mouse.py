"""Mouse: App.mouse_key maps clicks and the wheel to selections and keys."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, goto, select_item  # noqa: E402
from cck import tui  # noqa: E402

H, W = 30, 100


class MouseTest(Base):
    def setUp(self):
        super().setUp()
        self.app = tui.App(self.home)
        select_item(self.app, "project", lambda it: it["project"].path == self.server)
        self.lines = self.app.render(H, W)
        self.lw, self.rw, self.body = self.app._layout(H, W)

    def in_plugins(self):
        """Into the Plugins group, focus back on the list (as after a
        click elsewhere)."""
        goto(self.app, "Plugins", "superpowers", width=self.rw)
        self.app.focus = "left"
        self.lines = self.app.render(H, W)

    def click(self, y, x, button="click"):
        key = self.app.mouse_key(y, x, button, H, W)
        if key:
            self.app.handle_key(key)
        self.lines = self.app.render(H, W)
        return key

    def row_y(self, pred):
        for y, row in self.app._shown:
            if pred(row):
                return y
        self.fail("row not shown")

    def test_click_left_item_selects_it(self):
        a = self.app
        y = next(i + 1 for i, it in enumerate(a.items) if it["kind"] == "project"
                 and it["project"].path == self.runner)
        self.assertIsNone(self.click(y, 5))
        self.assertEqual(a.current()["project"].path, self.runner)
        self.assertEqual(a.focus, "left")
        self.assertEqual(self.click(y, 5), "enter")     # again: into the right pane
        self.assertEqual(a.focus, "right")

    def test_click_row_then_again_goes_in(self):
        a = self.app
        y = self.row_y(lambda r: r["kind"] == "node" and r["node"].name == "Skills")
        x = self.lw + 2 + 12
        self.assertIsNone(self.click(y, x))
        self.assertEqual(a.focus, "right")
        self.assertEqual(a.selected_row()["node"].name, "Skills")
        self.assertEqual(a.inv_path(), [])
        self.click(y, x)                                  # again: into it
        self.assertEqual(a.inv_path(), ["skills"])
        # the path row (‹) goes back up
        y = self.row_y(lambda r: r["kind"] == "path")
        self.assertEqual(self.click(y, x), "left")
        self.assertEqual(a.inv_path(), [])
        self.assertEqual(a.selected_row()["node"].name, "Skills")

    def test_click_fold_mark_opens_at_once(self):
        a = self.app
        y = self.row_y(lambda r: r["kind"] == "node" and r["node"].name == "Plugins")
        self.assertEqual(self.click(y, self.lw + 2), "enter")
        self.assertEqual(a.inv_path(), ["plugins"])
        self.assertEqual(self.lines[5][self.lw + 2], tui.BACK_MARK)

    def test_wheel_moves_the_list_under_the_pointer(self):
        a = self.app
        self.click(10, self.lw + 10, "down")
        self.assertEqual(a.focus, "right")
        first = a.right_sel
        self.click(10, self.lw + 10, "down")
        self.assertGreater(a.right_sel, first)
        self.click(10, self.lw + 10, "up")
        self.assertEqual(a.right_sel, first)

    def test_header_click_sorts(self):
        # A click on a column name sorts by it; again: the other way.
        a = self.app
        self.assertIsNone(self.click(4, self.lines[4].index("state")))
        self.assertEqual(a.sorts["inventory"], ("state", False))
        self.assertIn("state\u25b2", self.lines[4])
        self.click(4, self.lines[4].index("state"))
        self.assertEqual(a.sorts["inventory"], ("state", True))
        self.assertIn("state\u25bc", self.lines[4])
        self.click(4, self.lines[4].index("tokens"))
        self.assertEqual(a.sorts["inventory"], ("tokens", True))
        self.assertEqual(a.inv_path(), [])
        select_item(a, "tool", lambda it: it["tool"] == "disk")
        self.lines = a.render(H, W)
        self.assertIn("size\u25bc", self.lines[4])
        self.click(4, self.lines[4].index("item"))
        self.assertEqual(a.disk_sort, "item")
        self.assertIn("item\u25b2", self.lines[4])
        self.click(4, self.lines[4].index("size"))
        self.assertEqual(a.disk_sort, "size")
        self.changed()       # the choice is remembered in ~/.cache/cck

    def test_keys_line_click(self):
        a = self.app
        keys = self.lines[H - 2]
        x = keys.index("? help")
        self.assertEqual(self.click(H - 2, x + 1), "?")
        self.assertEqual(a.overlay[0], "help")
        self.click(5, 5)                                 # a click closes it
        self.assertIsNone(a.overlay)
        self.assertIsNone(a.mouse_key(H - 2, keys.index("j/k"), "click", H, W))

    def test_toggle_choice_click(self):
        a = self.app
        self.in_plugins()
        y = self.row_y(lambda r: r["kind"] == "node" and r["node"].name == "superpowers")
        self.click(y, self.lw + 12)
        a.handle_key("O")
        self.lines = a.render(H, W)
        y3 = next(i for i, ln in enumerate(self.lines) if ln.startswith("│ 3  "))
        self.assertEqual(a.mouse_key(y3 + 1, 10, "click", H, W), "3")   # writes line
        self.assertEqual(a.mouse_key(y3, 10, "click", H, W), "3")
        self.assertIsNone(a.mouse_key(1, 10, "click", H, W))
        a.handle_key("esc")
        self.assertEqual(a.status, "nothing changed")

    def test_small_screen_ignores_the_mouse(self):
        self.assertIsNone(self.app.mouse_key(1, 1, "click", 10, 40))


if __name__ == "__main__":
    unittest.main()
