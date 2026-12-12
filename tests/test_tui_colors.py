"""Colors: App.styles spans over rendered lines, the palette and _paint."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import select_item
from test_tui_app import H, SharedHomeApp, W

from cck import tui


def text_of(lines, span):
    """The text under a (row, column, length, role) span."""
    y, x, n, _ = span
    out, col = [], 0
    for ch in lines[y]:
        if x <= col < x + n:
            out.append(ch)
        col += tui.cwidth(ch)
    return "".join(out)


class StylesTest(SharedHomeApp, unittest.TestCase):
    def screen(self, h=H, w=W):
        lines = self.app.render(h, w)
        return lines, self.app.styles(lines, h, w)

    def roles(self, lines, spans, role):
        return [text_of(lines, s) for s in spans if s[3] == role]

    def check_bounds(self, lines, spans, w):
        for y, x, n, role in spans:
            self.assertIn(role, tui.PALETTE)
            self.assertTrue(0 <= y < len(lines))
            self.assertGreater(n, 0)
            self.assertLessEqual(x + n, w, (y, x, n, role))

    def test_every_view_and_size_stays_in_bounds(self):
        for h, w in ((H, W), (14, 60), (40, 120), (10, 40)):
            self.app = tui.App(self.fx.home)
            for keys in ([], ["tab", "down", "enter"], ["h"]):
                for k in keys:
                    self.app.handle_key(k)
                lines, spans = self.screen(h, w)
                self.check_bounds(lines, spans, w)
            select_item(self.app, "session", lambda it: True)
            self.app.overlay = None
            self.app.focus = "left"
            lines, spans = self.screen(h, w)
            self.check_bounds(lines, spans, w)

    def test_every_listed_key_is_colored(self):
        lines, spans = self.screen()
        keys = self.roles(lines, spans, "key")
        for k in ("tab", "r", "R", "?", "q"):
            self.assertIn(k, keys)
        self.app.handle_key("/")
        lines, spans = self.screen()
        self.assertIn("esc", self.roles(lines, spans, "key"))

    def test_project_view_roles(self):
        lines, spans = self.screen()
        self.assertIn("cck", self.roles(lines, spans, "title"))
        self.assertIn("PROJECTS", self.roles(lines, spans, "heading"))
        self.assertIn("SESSIONS", self.roles(lines, spans, "heading"))
        self.assertIn("Skills (9)", self.roles(lines, spans, "node"))   # skills, not sources
        self.assertIn("Needs attention (1)", self.roles(lines, spans, "attention"))
        self.assertIn("▸", self.roles(lines, spans, "fold"))
        self.assertTrue(any(t.startswith(" ! ") for t in self.roles(lines, spans, "warn")))
        self.assertTrue(any(t.strip() == "tab" for t in self.roles(lines, spans, "key")))
        self.assertIn("!", [t.strip() for t in self.roles(lines, spans, "warn")])
        self.assertIn("busy", self.roles(lines, spans, "ok"))      # the state alone
        border = self.roles(lines, spans, "border")
        self.assertTrue(border and all(set(t) <= set(tui.BOX_CHARS) for t in border))
        head = self.roles(lines, spans, "colhead")
        self.assertTrue(any(t.strip().startswith("name") for t in head))

    def test_session_view_roles(self):
        select_item(self.app, "session", lambda it: True)
        self.app.focus = "right"
        lines, spans = self.screen(40, 120)
        diffs = [t.strip() for r in ("ok", "err", "warn") for t in self.roles(lines, spans, r)]
        text = "\n".join(lines)
        for d in ("+", "-", "?"):
            if "\n " + d + " " in text.replace("│ " + d, "\n " + d):
                self.assertIn(d, diffs)
        if "Needs attention" in text:
            self.assertTrue(any("Needs attention" in t
                                for t in self.roles(lines, spans, "attention")))

    def test_help_keys_but_not_marks(self):
        self.app.handle_key("h")
        lines, spans = self.screen(60, 100)
        keys = self.roles(lines, spans, "key")
        self.assertIn("up/down, k/j", keys)
        self.assertIn("Keys", self.roles(lines, spans, "heading"))
        self.assertFalse([k for k in keys if "settings" in k])
        self.app.render(60, 100)
        self.app.overlay_top = next(i for i, x in enumerate(tui.HELP_TEXT)
                                    if x.startswith("Marks"))   # scroll to the marks
        lines, spans = self.screen(60, 100)
        self.assertIn("[G]", self.roles(lines, spans, "on"))
        self.assertFalse([k for k in self.roles(lines, spans, "key") if "settings" in k])

    def test_too_small(self):
        lines, spans = self.screen(10, 40)
        self.assertEqual(self.roles(lines, spans, "err"), ["cck: terminal too small"])


class FakeCurses:
    A_REVERSE, A_BOLD, A_DIM, A_UNDERLINE = 1 << 18, 1 << 21, 1 << 20, 1 << 17
    COLOR_BLACK, COLOR_RED, COLOR_GREEN, COLOR_YELLOW = 0, 1, 2, 3
    COLOR_BLUE, COLOR_MAGENTA, COLOR_CYAN, COLOR_WHITE = 4, 5, 6, 7
    COLORS, COLOR_PAIRS = 256, 32767
    error = Exception

    def __init__(self, colors=True):
        self.colors = colors
        self.pairs = {}

    def has_colors(self):
        return self.colors

    def start_color(self):
        pass

    def use_default_colors(self):
        pass

    def init_pair(self, n, fg, bg):
        self.pairs[n] = (fg, bg)

    def color_pair(self, n):
        return n << 8


class FakeScreen:
    def __init__(self):
        self.calls = []

    def erase(self):
        pass

    def refresh(self):
        pass

    def addstr(self, y, x, s):
        self.calls.append(("addstr", y, x, s))

    def chgat(self, y, x, n, attr):
        self.calls.append(("chgat", y, x, n, attr))


class ColorsTest(unittest.TestCase):
    def test_no_color_env(self):
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertFalse(tui.use_color())
            self.assertFalse(tui.Colors(FakeCurses()).ok)
        with mock.patch.dict(os.environ, {"NO_COLOR": ""}):
            self.assertTrue(tui.use_color())

    def test_pairs_keep_terminal_background(self):
        c = FakeCurses()
        with mock.patch.dict(os.environ, {"NO_COLOR": ""}):
            colors = tui.Colors(c)
        self.assertTrue(colors.ok)
        self.assertEqual(set(colors.attr), set(tui.PALETTE))
        plain = [bg for n, (fg, bg) in c.pairs.items() if n >= 3 and (n - 3) % 3 == 0]
        self.assertEqual(set(plain), {-1})   # the terminal's own background
        self.assertFalse(tui.Colors(FakeCurses(colors=False)).ok)

    def test_eight_colors(self):
        c = FakeCurses()
        c.COLORS = 8
        with mock.patch.dict(os.environ, {"NO_COLOR": ""}):
            colors = tui.Colors(c)
        self.assertTrue(colors.ok)
        self.assertTrue(all(-1 <= fg < 8 for fg, _ in c.pairs.values()))

    def test_paint_selected_row_uses_selected_pairs(self):
        c = FakeCurses()
        with mock.patch.dict(os.environ, {"NO_COLOR": ""}):
            colors = tui.Colors(c)
        scr = FakeScreen()
        tui._paint(scr, ["abc", "def"], 3, (1, 0, 3), False, c, colors,
                   [(0, 0, 1, "on"), (1, 0, 1, "on"), (0, 5, 2, "on")])
        chg = [x for x in scr.calls if x[0] == "chgat"]
        self.assertEqual(chg[0], ("chgat", 1, 0, 3, colors.select))
        self.assertIn(("chgat", 0, 0, 1, colors.attr["on"]), chg)
        self.assertIn(("chgat", 1, 0, 1, colors.sel["on"]), chg)
        self.assertEqual(len(chg), 3)   # the span past the width is skipped

    def test_paint_without_colors_reverses_selection(self):
        c = FakeCurses(colors=False)
        scr = FakeScreen()
        tui._paint(scr, ["abc"], 3, (0, 0, 3), False, c, tui.Colors(c), [(0, 0, 1, "on")])
        self.assertEqual([x for x in scr.calls if x[0] == "chgat"],
                         [("chgat", 0, 0, 3, c.A_REVERSE)])


if __name__ == "__main__":
    unittest.main()
