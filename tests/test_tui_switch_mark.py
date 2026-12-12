"""The switch mark: every right-pane row shows whether o turns it on or off
(◉ on, ○ off, blank: o cannot switch it), from the same source as
the o handler."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import unittest

import fixtures as F
from helpers import Base, each_row, goto, select_item

from cck import model as M
from cck import resolve, sources, tui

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
        app.overlay, app.batch_plan, app.batch_scope_plan = None, None, None
        app._sel_lost = False
        app.handle_key("o")
        did = None
        if self.calls:
            did = self.calls[0][1]
        elif app.batch_plan is not None:
            items = app.batch_plan["items"]
            # a switch row: its own batch of one; a group or skill folder:
            # every switchable row below it
            did = items[0]["on"] if tui.node_switch(app.selected_row()["node"]) \
                is not None else ("batch", len(items))
        app.overlay, app.batch_plan, app.batch_scope_plan = None, None, None
        return did

    def check_app(self, app, width):
        seen = {ON: 0, OFF: 0, " ": 0, tui.SWITCH_MIXED: 0}
        for path, row in each_row(app, width):
            if row["kind"] != "node":
                continue
            text = row["text"]
            mark = text[1]
            self.assertIn(mark, (ON, OFF, " ", tui.SWITCH_MIXED), text)
            seen[mark] += 1
            self.kinds.add((row["node"].kind, mark))
            keys = dict(app._inv_keys())
            below = tui.switchable_below(row["node"])
            # a group's mark is the state of the rows below it
            self.assertEqual(mark, tui.switch_mark(tui.group_switch(row["node"]))
                             if below else mark, text)
            self.assertEqual("o" in keys, mark != " ", (row["node"].key, keys))
            did = self.press_o(app)
            want = {ON: False, OFF: True, " ": None}.get(mark)
            if below:
                want = ("batch", len(tui.group_targets(row["node"])))
                self.seen_groups += 1
            self.assertEqual(did, want, (path, row["node"].key, text, app.status))
            if mark == " " and not below:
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
        total = {ON: 0, OFF: 0, " ": 0, tui.SWITCH_MIXED: 0}
        self.kinds = set()
        self.seen_groups = 0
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
        self.assertTrue(self.seen_groups)
        # the MCP group has Notion off and the others on
        self.assertIn(("group", tui.SWITCH_MIXED), self.kinds)
        # plugins (and their Skills owners) all three ways; servers on and
        # off here (no mark: test_unreadable_off_list_means_no_mark)
        for want in [("plugin", m) for m in (ON, OFF, " ")] + [
                ("server", ON), ("server", OFF), ("skill", ON), ("skill", OFF),
                ("skill", " ")]:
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

    def test_switches_rows_80_and_120(self):
        # The Plugins group is gone: every plugin o can switch is a row of
        # TOOLS -> Switches, with the same switch mark.
        for width in (80, 120):
            app = tui.App(self.home)
            select_item(app, "tool", lambda it: it["tool"] == "switches")
            app.sw_dir = self.home
            app.expanded.add(tui.SW_FREE)
            rw = app._layout(30, width)[1]
            app.render(30, width)
            rows = [r for r in app.right_rows(rw) if r["kind"] == "switch"]
            texts = {r["sw"].key: r["text"] for r in rows}
            # the switch mark: after the v mark (and the indent of a free row)
            mark = {r["sw"].key: r["text"][3 if r.get("free") else 1] for r in rows}
            self.assertEqual(mark["plugin:" + F.SUPERPOWERS], ON,
                             texts["plugin:" + F.SUPERPOWERS])
            self.assertEqual(mark["plugin:" + F.LUA], OFF, texts["plugin:" + F.LUA])
            # built in, account-synced: o cannot switch them, no row
            for pid in (F.EASEL, F.LEARNING_KIT):
                self.assertNotIn("plugin:" + pid, texts)
            for t in texts.values():
                self.assertEqual(tui.dwidth(t), rw)
            for ln in app.render(30, width):
                self.assertEqual(tui.dwidth(ln), width, ln)

    def test_header_clicks_line_up(self):
        app = tui.App(self.home)
        select_item(app, "tool", lambda it: it["tool"] == "switches")
        for width in (60, 80, 120):
            rw = app._layout(30, width)[1]
            app.render(30, width)
            header = app.right_head(rw)
            for a, b, col in app.header_spans(rw):
                word = {"name": "name", "start": "start", "when": "use",
                        "here": "in ", "all": "all", "sugg": "sugg"}[col]
                self.assertIn(word, header[a:b], (col, header[a:b]))

    def test_skills_owners(self):
        app = self.app_at(self.home)
        goto(app, "Skills")
        app.handle_key("enter")
        rows = {r["node"].name: r["text"] for r in app.right_rows(120)
                if r["kind"] == "node"}
        self.assertEqual(rows["superpowers"][:2], tui.CLOSED_MARK + ON, rows["superpowers"])
        self.assertEqual(rows["learning-kit"][1], " ", rows["learning-kit"])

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
            # a skill folder (no on/off itself) counts the skills below it
            skills = next(g for g in inv.nodes if g.key == "skills")
            folder = next(c for c in skills.children if c.kind == "source"
                          and tui.switchable_count(c))
            self.assertIsNone(tui.node_switch(folder))
            self.assertIn("switchable", tui.state_forms(folder)[0])


class GroupMarkTest(unittest.TestCase):
    """A row o switches as a whole (a group, a skill folder) shows a
    three-state mark: all on, all off, or some of each."""

    def node(self, kind, on):
        return M.Node(key="mcp/" + kind + str(on), name=kind, kind="skill", group="skills",
                      actions=("o",), target=M.Skill(name=kind, short=kind),
                      switch_on=on)

    def group(self, *ons):
        kids = [self.node("s%d" % i, on) for i, on in enumerate(ons)]
        return M.Node(key="g", name="g", kind="source", group="skills", children=kids)

    def test_states(self):
        self.assertIs(tui.group_switch(self.group(True, True)), True)
        self.assertIs(tui.group_switch(self.group(False, False)), False)
        self.assertEqual(tui.group_switch(self.group(True, False)), tui.MIXED)
        self.assertIsNone(tui.group_switch(M.Node(key="x", name="x", kind="source",
                                                  group="skills")))

    def test_row_shows_it(self):
        lay = {"name": 20, "state": 8, "bar": 0, "note": 0}
        for ons, mark in (((True, True), ON), ((False,), OFF),
                          ((True, False), tui.SWITCH_MIXED)):
            text = tui.inv_row_text(self.group(*ons), lay, 10, 60)
            self.assertEqual(text[1], mark, text)

    def test_ascii(self):
        self.assertEqual(tui.SWITCH_MIXED.translate(tui.BOX_ASCII), "~")

    def test_help(self):
        self.assertIn(tui.SWITCH_MIXED + " some on", "\n".join(tui.HELP_TEXT))
