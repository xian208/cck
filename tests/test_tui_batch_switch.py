"""Batch switch in the right pane (batch switch spec, part B): space marks
rows, o applies every mark at once after one confirmation, o on a group
or skill folder row switches every switchable row below it, O asks the
plugin scope first. Writes go skill (settings.local.json), MCP
(~/.claude.json), then plugins (claude plugin), each failure reported."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto, goto_node, goto_plugin, select_item

from cck import mcpswitch, profiles, resolve, sources, tui
from cck import model as M
from cck.model import Session

W = 120
USER_SKILL = "vercel-react-best-practices"
SKILL_KEY = "skills/dir:skills/" + USER_SKILL
SP_OWNER = "skills/plugin:" + F.SUPERPOWERS
SP_PLUGIN = SP_OWNER   # the Plugins group is gone: a plugin's row is its owner row


class BatchBase(Base):
    def setUp(self):
        super().setUp()
        self.plugin_calls = []
        self.plugin_result = (True, "")
        real = sources.set_plugin_enabled

        def fake(plugin_id, on, scope, cwd):
            self.plugin_calls.append((plugin_id, on, scope))
            if isinstance(self.plugin_result, Exception):
                raise self.plugin_result
            return self.plugin_result
        sources.set_plugin_enabled = fake
        self.addCleanup(setattr, sources, "set_plugin_enabled", real)

    def app(self, path=None):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == (path or self.server))
        app.render(30, W)
        app.handle_key("tab")
        return app

    def mark(self, app, key, *names):
        """Select the node with this key (inside the level names) and press v."""
        goto_node(app, lambda n: n.key == key, *names)
        app.handle_key("v")

    def mark_server(self, app, name="context7"):
        self.mark(app, "mcp/" + name, "MCP servers")

    def mark_skill(self, app):
        self.mark(app, SKILL_KEY, "Skills", "skills/dir:skills")

    def mark_plugin(self, app, pid=F.SUPERPOWERS):
        goto_plugin(app, pid)
        app.handle_key("v")

    def text(self, app):
        return "\n".join(app.overlay[1])

    def local_data(self):
        with open(os.path.join(self.server, ".claude", "settings.local.json")) as f:
            return json.load(f)

    def off_list(self):
        with open(sources.claude_json_path()) as f:
            data = json.load(f)
        return data["projects"][self.server].get("disabledMcpServers", [])

    def set_off_list(self, names):
        path = sources.claude_json_path()
        with open(path) as f:
            data = json.load(f)
        data.setdefault("projects", {}).setdefault(self.server, {})[
            "disabledMcpServers"] = names
        with open(path, "w") as f:
            json.dump(data, f)
        self.changed()

    def switch_name(self, app, name):
        inv = app.inventory()[0]
        n = next(x for x in tui._walk_nodes(inv.nodes) if x.key == "mcp/" + name)
        return resolve.mcp_switch_name(n.target)


class MarkTest(BatchBase):
    def test_v_marks_and_unmarks_each_kind(self):
        app = self.app()
        self.mark_server(app)
        self.mark_plugin(app)
        self.mark_skill(app)
        self.assertEqual(app._marks(), {"mcp/context7", SP_PLUGIN, SKILL_KEY})
        row = app.selected_row(W)
        self.assertEqual(row["text"][2], tui.MARKED, row["text"])
        self.assertEqual(tui.MARKED.translate(tui.BOX_ASCII), "*")
        app.handle_key("v")                          # again: unmarked
        self.assertEqual(app._marks(), {"mcp/context7", SP_PLUGIN})
        self.assertEqual(app.selected_row(W)["text"][2], " ")

    def test_mark_does_not_cut_names_at_80(self):
        app = self.app()
        rw = app._layout(30, 80)[1]
        app.render(30, 80)
        goto(app, "MCP servers", width=rw)
        app.handle_key("enter")
        before = [r["text"] for r in app.right_rows(rw) if r["kind"] == "node"]
        app.inv_path()[:] = []
        goto(app, "MCP servers", width=rw)
        app.handle_key("v")                          # every server below
        app.handle_key("enter")
        after = [r["text"] for r in app.right_rows(rw) if r["kind"] == "node"]
        self.assertEqual(len(before), len(after))
        for b, a in zip(before, after):
            self.assertEqual(a[2], tui.MARKED, a)
            self.assertEqual(b[:2] + b[3:], a[:2] + a[3:])
            self.assertEqual(tui.dwidth(a), rw)
        for ln in app.render(30, 80):
            self.assertEqual(tui.dwidth(ln), 80, ln)

    def test_v_on_a_group_marks_all_below(self):
        app = self.app()
        goto(app, "MCP servers")
        app.handle_key("v")
        self.assertEqual(len(app._marks()), 6)
        self.assertTrue(all(k.startswith("mcp/") for k in app._marks()))
        app.handle_key("v")
        self.assertEqual(app._marks(), set())

    def test_v_on_a_skill_folder(self):
        app = self.app()
        goto(app, "Skills", "skills/dir:skills")
        self.assertEqual(tui.switchable_count(app.selected_row(W)["node"]), 1)
        app.handle_key("v")
        self.assertEqual(app._marks(), {SKILL_KEY})

    def test_v_where_nothing_switches_says_why(self):
        app = self.app()
        goto(app, "Hooks")
        app.handle_key("v")
        self.assertEqual(app._marks(), set())
        self.assertIn("no on/off", app.status)
        goto_node(app, lambda n: n.key.endswith("/superpowers:brainstorming"), "Skills",
                  SP_OWNER)
        app.handle_key("v")
        self.assertEqual(app._marks(), set())
        self.assertIn("plugin", app.status)

    def test_v_in_the_left_pane(self):
        app = self.app()
        app.focus = "left"
        app.handle_key("v")
        self.assertIn("right pane", app.status)

    def test_another_left_item_clears_marks(self):
        app = self.app()
        self.mark_server(app)
        self.assertEqual(len(app._marks()), 1)
        app.focus = "left"
        app.handle_key("down")
        app.render(30, W)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        app.render(30, W)
        self.assertEqual(app._marks(), set())

    def test_esc_clears_marks_then_the_filter(self):
        app = self.app()
        app.query = "context"
        rows = app.right_rows(W)
        app.right_sel = next(i for i, r in enumerate(rows) if r["kind"] == "node"
                             and r["node"].key == "mcp/context7")
        app.handle_key("v")
        self.assertEqual(app._marks(), {"mcp/context7"})
        self.assertEqual(app.selected_row(W)["text"][2], tui.MARKED)
        app.handle_key("esc")
        self.assertEqual(app._marks(), set())
        self.assertEqual(app.query, "context")
        self.assertIn("marks cleared", app.status)
        app.handle_key("esc")
        self.assertEqual(app.query, "")

    def test_space_marks_and_unmarks_a_row_and_a_group(self):
        app = self.app()
        goto(app, "MCP servers", "context7")
        app.handle_key(" ")
        self.assertEqual(app._marks(), {"mcp/context7"})
        app.handle_key(" ")
        self.assertEqual(app._marks(), set())
        app.inv_path()[:] = []
        goto(app, "MCP servers")
        app.handle_key(" ")
        self.assertEqual(len(app._marks()), 6)
        app.handle_key(" ")
        self.assertEqual(app._marks(), set())

    def test_space_in_the_left_pane_still_opens(self):
        app = self.app()
        app.handle_key("tab")
        self.assertEqual(app.focus, "left")
        app.handle_key(" ")
        self.assertEqual(app.focus, "right")
        self.assertEqual(app._marks(), set())

    def test_space_mark_kept_on_a_narrow_keys_line(self):
        app = self.app()
        goto(app, "MCP servers", "context7")
        self.assertIn("space mark", app.keys_text(80))
        app.handle_key(" ")
        self.mark_plugin(app)
        keys = app.keys_text(80)
        self.assertIn("o apply 2 marked", keys)
        self.assertIn("space unmark", keys)

    def test_clicking_space_on_the_keys_line_marks(self):
        app = self.app()
        goto(app, "MCP servers", "context7")
        app.keys_text(W)
        x0 = next(a for a, b, k, _ in app._key_spots if k == "v")
        self.assertEqual(app.mouse_key(28, x0, "click", 30, W), "v")

    def test_v_while_typing_is_a_filter_letter(self):
        app = self.app()
        app.handle_key("/")
        app.handle_key("v")
        self.assertEqual(app.query, "v")
        self.assertEqual(app._marks(), set())

    def test_refresh_drops_marks_that_are_gone(self):
        app = self.app()
        self.mark_server(app)
        self.mark_skill(app)
        os.unlink(self.fx.path(".claude", "skills", USER_SKILL))
        self.changed()
        sources.reset_memo()
        app.refresh()
        app.render(30, W)
        self.assertEqual(app._marks(), {"mcp/context7"})
        self.assertIn("1 mark dropped (changed)", app.status)

    def test_v_after_a_refresh_drops_gone_marks_first(self):
        app = self.app()
        self.mark_server(app)
        self.mark_skill(app)
        os.unlink(self.fx.path(".claude", "skills", USER_SKILL))
        self.changed()
        sources.reset_memo()
        app.refresh()                                # no render before the next v
        self.mark_server(app, "pg")
        self.assertEqual(app._marks(), {"mcp/context7", "mcp/pg"})
        self.assertIn("1 mark dropped (changed)", app.status)
        self.assertIn("2 marked", app.status)

    def test_keys_line_and_title(self):
        app = self.app()
        goto(app, "MCP servers", "context7")
        self.assertIn("space mark", app.keys_text(W))
        app.handle_key("v")
        self.assertIn("space unmark", app.keys_text(W))
        self.mark_plugin(app)
        keys = app.keys_text(W)
        self.assertIn("o apply 2 marked", keys)
        self.assertIn("esc unmark", keys)
        self.assertIn("2 marked", app.right_title(W))
        self.assertIn("2 marked", app.render(30, W)[1])


class MarkShownTest(BatchBase):
    """Marks show: the row in the "marked" color, a group says how many are marked
    below it, and the panel names them."""

    def mark_two(self, app):
        self.mark_server(app)
        self.mark_server(app, "local-db")

    def spans(self, app, width=W):
        lines = app.render(30, width)
        return app.styles(lines, 30, width)

    def test_marked_row_is_colored(self):
        app = self.app()
        self.mark_two(app)
        spans = self.spans(app)
        y, row = next((y, r) for y, r in app._shown if r.get("key") == "mcp/context7")
        self.assertTrue(row["marked"])
        self.assertEqual(row["text"][2:4], tui.MARKED + " ")   # a space before the name
        self.assertEqual(row["text"].index("context7"), tui.INV_LEAD)
        x0 = app._layout(30, W)[0] + 2
        marked = [(x, n) for yy, x, n, role in spans if yy == y and role == "marked"]
        self.assertEqual(marked, [(x0 + 2, 2 + len("context7"))])
        y2 = next(y for y, r in app._shown if r.get("key") == "mcp/pg")
        self.assertFalse([1 for yy, _, _, role in spans if yy == y2 and role == "marked"])
        self.assertIn("marked", tui.PALETTE)

    def test_group_row_says_how_many_are_marked(self):
        for width in (W, 100, 80):
            app = self.app()
            self.mark_two(app)
            app.inv_path()[:] = []
            rw = app._layout(30, width)[1]
            spans = self.spans(app, width)
            y, row = next((y, r) for y, r in app._shown if r.get("key") == "mcp")
            text = row["text"]
            self.assertEqual(text[2], tui.MARKED, text)
            self.assertIn("5 on · 2 marked", text)
            self.assertEqual(row["below"], 2)
            self.assertEqual(tui.dwidth(text), rw)
            x0 = app._layout(30, width)[0] + 2
            k = text.index("2 marked")
            marked = [(x, n) for yy, x, n, role in spans if yy == y and role == "marked"]
            self.assertEqual(marked, [(x0 + 2, 1), (x0 + k, len("2 marked"))])
            skills = next(r for _, r in app._shown if r.get("key") == "skills")
            self.assertNotIn("marked", skills["text"])
            self.assertEqual(skills["text"][2], " ")

    def test_narrow_group_state_keeps_the_marks(self):
        n = M.Node(key="mcp", name="MCP servers", kind="group", group="mcp",
                   state="5 on, 1 off")
        self.assertEqual(tui.state_forms(n, 2),
                         ["5 on, 1 off · 2 marked", "5 on · 2 marked", "2 marked"])

    def test_panel_names_the_marks(self):
        app = self.app()
        self.mark_two(app)
        self.assertEqual(app.status,
                         "2 marked: context7, local-db; o switches them, esc unmarks")
        app.status = ""
        goto(app, "MCP servers", "context7")
        lines = app.render(30, W)
        self.assertIn("MCP server context7  ·  marked", lines[-7])
        self.assertIn("2 marked: context7, local-db; o switches them, esc unmarks",
                      lines[-4])
        self.assertEqual(app._panel_roles[-1], "marked")
        goto(app, "MCP servers", "pg")
        lines = app.render(30, W)
        self.assertNotIn("·  marked", lines[-7])
        self.assertIn("2 marked: context7, local-db", lines[-4])
        app.inv_path()[:] = []
        goto(app, "MCP servers")
        self.assertIn("MCP servers (6)  ·  2 marked below", app.render(30, W)[-7])
        app.handle_key("esc")
        app.status = ""
        self.assertNotIn("marked", "\n".join(app.render(30, W)[-8:]))

    def test_marks_line_stays_on_a_short_panel(self):
        app = self.app()
        self.mark_two(app)
        app.status = ""
        goto(app, "MCP servers", "context7")
        lines = app.render(24, W)
        self.assertIn("2 marked: context7, local-db", lines[-4])
        self.assertIn("MCP server context7", lines[-6])

    def test_marks_text_cuts(self):
        names = ["context7", "local-db", "playwright", "notes", "pg"]
        self.assertEqual(tui.marks_text(names[:2], 80),
                         "2 marked: context7, local-db; o switches them, esc unmarks")
        self.assertEqual(tui.marks_text(names[:2], 50),
                         "2 marked: context7, local-db; o switches them")
        self.assertEqual(tui.marks_text(names, 70),
                         "5 marked: context7, local-db, +3 more; o switches them, esc unmarks")
        self.assertEqual(tui.marks_text(names, 40), "5 marked: context7, local-db, +3 more")
        self.assertEqual(tui.marks_text(names, 30), "5 marked: context7, +4 more")
        self.assertEqual(tui.marks_text(names, 20), "5 marked: context7,…")
        for w in range(10, 90):
            self.assertLessEqual(tui.dwidth(tui.marks_text(names, w)), w)


class ConfirmTest(BatchBase):
    def test_overlay_lists_each_item(self):
        app = self.app()
        self.mark_plugin(app)
        self.mark_server(app)
        self.mark_skill(app)
        app.handle_key("o")
        self.assertIsNotNone(app.batch_plan)
        self.assertEqual(app.overlay[0], "turn off 3")
        lines = app.overlay[1]
        text = "\n".join(lines)
        self.assertIn("Turn off 3 in ~/", text)
        self.assertIn("disabledMcpServers", text)
        self.assertIn("claude plugin disable --scope local", text)
        self.assertIn("skillOverrides", text)
        self.assertIn("y apply", text)
        # the apply order: skill, MCP, plugin
        at = [next(i for i, ln in enumerate(lines) if ln.startswith("  " + k))
              for k in ("skill", "MCP", "plug")]
        self.assertEqual(at, sorted(at), lines)
        self.assertEqual([it["kind"] for it in app.batch_plan["items"]],
                         ["skill", "mcp", "plugin"])
        self.assertFalse(app.slow_key("n"))
        self.assertTrue(app.slow_key("y"))

    def test_on_and_off_in_two_sections(self):
        app = self.app()
        self.mark_server(app)                         # on: turns off
        self.mark_plugin(app, F.FRONTEND)             # off here: turns on
        app.handle_key("o")
        self.assertEqual(app.overlay[0], "switch 2")
        text = self.text(app)
        self.assertIn("Turn off 1 in", text)
        self.assertIn("Turn on 1 in", text)
        self.assertIn("claude plugin enable --scope local", text)

    def test_same_plugin_twice_is_one_item(self):
        # Its owner row under Skills and its node in Inventory.plugins (the
        # one Switches uses) are one switch.
        app = self.app()
        inv = app.inventory()[0]
        owner = next(n for n in tui._walk_nodes(inv.nodes) if n.key == SP_OWNER)
        plug = next(n for n in inv.plugins if n.target.plugin.id == F.SUPERPOWERS)
        self.assertEqual(tui.switch_id(owner), tui.switch_id(plug))
        app._ask_batch([(owner, False), (plug, False)])
        self.assertEqual(len(app.batch_plan["items"]), 1)
        self.assertEqual(app.overlay[0], "turn off 1")

    def test_skill_on_over_project_off(self):
        app = self.app()
        self.mark(app, "skills/bundled/simplify", "Skills", "skills/bundled")
        app.handle_key("o")
        text = self.text(app)
        self.assertIn('set "on"', text)
        self.assertIn("project", text)

    def test_other_keys_cancel_and_j_scrolls(self):
        app = self.app()
        self.mark_server(app)
        self.mark_skill(app)
        app.handle_key("o")
        app.handle_key("j")                          # scrolls, still asking
        self.assertIsNotNone(app.batch_plan)
        self.assertIsNotNone(app.overlay)
        app.handle_key("n")
        self.assertIsNone(app.batch_plan)
        self.assertIsNone(app.overlay)
        self.assertEqual(app.status, "nothing changed")
        self.assertEqual(self.plugin_calls, [])
        self.assertEqual(app._marks(), {"mcp/context7", SKILL_KEY})   # kept

    def test_running_sessions_are_named(self):
        app = self.app()
        app.sessions = []
        self.mark_server(app)
        app.handle_key("o")
        self.assertIn("Running sessions here keep the old setting until restarted.",
                      self.text(app))
        app.overlay = app.batch_plan = None
        fake = Session(session_id="abcdef12-x", short_id="abcdef12", cwd=self.server,
                       name="busy-one")
        app.sessions = [fake]
        app.handle_key("o")
        self.assertIn("until restarted: %s" % resolve.session_display(fake),
                      " ".join(app.overlay[1]))

    def test_80_columns(self):
        app = self.app()
        app.render(30, 80)
        self.mark_server(app, "playwright")
        self.mark_skill(app)
        self.mark_plugin(app)
        app.handle_key("o")
        lines = app.render(30, 80)
        for ln in lines:
            self.assertEqual(tui.dwidth(ln), 80, ln)
        shown = "\n".join(lines)
        for name in (USER_SKILL, "playwright", "superpowers", "disabledMcpServers",
                     "claude plugin disable --scope local"):
            self.assertIn(name, shown)

    def test_60_columns_keeps_the_token_column(self):
        app = self.app()
        app.render(30, 60)
        self.mark_server(app)
        self.mark_skill(app)
        self.mark_plugin(app)
        app.handle_key("o")
        lines = app.render(30, 60)
        for ln in lines:
            self.assertEqual(tui.dwidth(ln), 60, ln)
        for it in app.batch_plan["items"]:
            tok = tui.batch_tokens(it)
            row = next(ln for ln in lines if tui.clean(it["name"])[:10] in ln)
            self.assertIn(tok, row, "\n".join(lines))

    def test_lines_layout(self):
        def item(kind, name, on, tokens, where, estimate=False):
            return {"kind": kind, "name": name, "on": on, "tokens": tokens,
                    "estimate": estimate, "where": where, "note": ""}
        items = [item("skill", "a-very-long-skill-name-that-goes-on-and-on", False, 400,
                      ".claude/settings.local.json skillOverrides"),
                 item("mcp", "claude.ai Notion", False, 6100,
                      "~/.claude.json disabledMcpServers", True),
                 item("plugin", "superpowers", False, None,
                      "claude plugin disable --scope local"),
                 item("mcp", "pg", True, 200, "~/.claude.json disabledMcpServers")]
        for width in (76, 116):
            lines = tui.batch_lines(items, [], "~/x", width)
            for ln in lines:
                self.assertLessEqual(tui.dwidth(ln), width, ln)
            text = "\n".join(lines)
            self.assertIn("a-very-long-skill-name-that-goes-on-and-on", text)
            self.assertIn("~-6.1k", text)
            self.assertIn("~ -6.5k tokens at session start (items without a number not "
                          "counted: 1)", text)
            self.assertIn("~ +200 tokens", text)
        # narrow: the where text goes on its own line below the name
        narrow = tui.batch_lines(items, [], "~/x", 76)
        i = next(i for i, ln in enumerate(narrow) if "a-very-long" in ln)
        self.assertIn("skillOverrides", narrow[i + 1])
        wide = tui.batch_lines(items, [], "~/x", 116)
        self.assertTrue(any("a-very-long" in ln and "skillOverrides" in ln for ln in wide))


class GroupTest(BatchBase):
    def test_group_o_turns_off_only_those_on(self):
        self.set_off_list([self.switch_name(self.app(), "context7")])
        app = self.app()
        goto(app, "MCP servers")
        self.assertIn("o off 5", app.keys_text(W))
        app.handle_key("o")
        items = app.batch_plan["items"]
        self.assertEqual(len(items), 5)
        self.assertTrue(all(not it["on"] for it in items))
        self.assertNotIn("context7", [it["name"] for it in items])

    def test_group_o_all_off_turns_all_on(self):
        app = self.app()
        names = [self.switch_name(app, n) for n in
                 ("context7", "local-db", "newdb", "notes", "pg", "playwright")]
        self.set_off_list(names)
        app = self.app()
        goto(app, "MCP servers")
        self.assertIn("o on 6", app.keys_text(W))
        app.handle_key("o")
        items = app.batch_plan["items"]
        self.assertEqual(len(items), 6)
        self.assertTrue(all(it["on"] for it in items))

    def test_skill_folder_o(self):
        app = self.app()
        goto(app, "Skills", "skills/dir:skills")
        app.handle_key("o")
        self.assertEqual([it["name"] for it in app.batch_plan["items"]], [USER_SKILL])


class ApplyTest(BatchBase):
    def stub(self, mod, name, result):
        calls = self.order
        real = getattr(mod, name)

        def fake(*a, **k):
            calls.append((name, a))
            return result
        setattr(mod, name, fake)
        self.addCleanup(setattr, mod, name, real)

    def test_order_and_one_call_each(self):
        self.order = []
        ok = {"ok": True, "changed": True, "message": "", "backup": None, "path": "x",
              "lines": []}
        self.stub(profiles, "set_skill_overrides", ok)
        self.stub(mcpswitch, "set_disabled_many", ok)
        app = self.app()
        self.mark_server(app)
        self.mark_server(app, "pg")
        self.mark_plugin(app)
        self.mark_skill(app)
        app.handle_key("o")
        app.handle_key("y")
        self.order += [("set_plugin_enabled", c) for c in self.plugin_calls]
        self.assertEqual([c[0] for c in self.order],
                         ["set_skill_overrides", "set_disabled_many", "set_plugin_enabled"])
        self.assertEqual(self.order[0][1][1], {USER_SKILL: "off"})
        self.assertEqual(len(self.order[1][1][1]), 2)
        self.assertEqual(self.plugin_calls, [(F.SUPERPOWERS, False, "local")])
        self.assertEqual(app._marks(), set())
        self.assertIn("4 turned off in ~/", app.status)
        self.assertIn("running sessions keep the old setting until restarted", app.status)

    def test_real_files(self):
        app = self.app()
        switch = self.switch_name(app, "context7")
        self.mark_server(app)
        self.mark_skill(app)
        app.handle_key("o")
        app.handle_key("y")
        self.changed()
        self.assertEqual(self.local_data()["skillOverrides"][USER_SKILL], "off")
        self.assertIn(switch, self.off_list())
        self.assertIn("2 turned off", app.status)
        app.render(30, W)
        self.assertEqual(app._marks(), set())

    def test_partial_failure(self):
        self.plugin_result = (False, "boom from claude")
        app = self.app()
        self.mark_server(app)
        self.mark_skill(app)
        self.mark_plugin(app)
        app.handle_key("o")
        app.handle_key("y")
        self.changed()
        self.assertEqual(app.overlay[0], "switched 2 of 3")
        text = self.text(app)
        self.assertIn("boom from claude", text)
        self.assertIn("failed", text)
        # The plugin, applied last, failed: what worked before it can still be undone.
        self.assertIn("U undoes what worked.", text)
        self.assertEqual(app.overlay[1][-1], tui.CLOSE_TEXT)
        self.assertEqual(self.local_data()["skillOverrides"][USER_SKILL], "off")
        self.assertTrue(self.off_list())
        self.assertEqual(app._marks(), {SP_PLUGIN})

    def test_plugin_id_claude_refuses_is_reported(self):
        """A plugin id claude plugin would refuse is listed under Cannot
        change on the confirm screen; the other items still apply."""
        app = self.app()
        self.mark_server(app)
        self.mark_skill(app)
        self.mark_plugin(app)
        inv = app.inventory()[0]
        plug = next(n for n in tui._walk_nodes(inv.nodes) if n.key == SP_PLUGIN)
        real = plug.target.plugin.id
        plug.target.plugin.id = "x y@m"
        self.addCleanup(setattr, plug.target.plugin, "id", real)
        app.handle_key("o")
        text = self.text(app)
        self.assertIn("Cannot change 1", text)
        self.assertIn("claude plugin would refuse its id", text)
        self.assertEqual([it["kind"] for it in app.batch_plan["items"]], ["skill", "mcp"])
        app.handle_key("y")
        self.changed()
        self.assertEqual(self.plugin_calls, [])
        self.assertEqual(self.local_data()["skillOverrides"][USER_SKILL], "off")
        self.assertTrue(self.off_list())

    def test_group_failure_becomes_marks(self):
        self.plugin_result = (False, "boom")
        fail = {"ok": False, "changed": False, "message": "boom", "backup": None}
        for mod, name in ((profiles, "set_skill_overrides"),
                          (mcpswitch, "set_disabled_many")):
            self.addCleanup(setattr, mod, name, getattr(mod, name))
            setattr(mod, name, lambda *a, **k: fail)
        app = self.app()
        app.last_batch = {"dir": self.home, "scope": None, "items": []}   # an earlier batch
        goto(app, "Skills")
        app.handle_key("o")
        n = len(app.batch_plan["items"])
        app.handle_key("y")
        self.assertEqual(app.overlay[0], "switched 0 of %d" % n)
        self.assertNotIn("U undoes", "\n".join(app.overlay[1]))
        self.assertEqual(len(app._marks()), n)
        self.assertIsNone(app.last_batch)   # U must not undo the earlier batch


class ScopeTest(BatchBase):
    def test_O_asks_the_plugin_scope(self):
        app = self.app()
        self.mark_plugin(app)
        self.mark_server(app)
        app.handle_key("O")
        self.assertIsNotNone(app.batch_scope_plan)
        self.assertIsNone(app.batch_plan)
        text = self.text(app)
        self.assertIn("settings.local.json", text)
        app.handle_key("2")                          # project
        self.assertIsNotNone(app.batch_plan)
        text = self.text(app)
        self.assertIn("claude plugin disable --scope project", text)
        self.assertIn("~/.claude.json disabledMcpServers", text)
        app.handle_key("y")
        self.changed()
        self.assertEqual(self.plugin_calls, [(F.SUPERPOWERS, False, "project")])

    def test_O_without_plugins_is_o(self):
        app = self.app()
        self.mark_server(app)
        app.handle_key("O")
        self.assertIsNone(app.batch_scope_plan)
        self.assertIsNotNone(app.batch_plan)

    def test_O_scope_cancel(self):
        app = self.app()
        self.mark_plugin(app)
        app.handle_key("O")
        app.handle_key("x")
        self.assertIsNone(app.batch_scope_plan)
        self.assertIsNone(app.batch_plan)
        self.assertEqual(app.status, "nothing changed")


class HelpTest(BatchBase):
    def test_help(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertTrue(tui.HELP_TEXT[0].startswith("cck mostly reads. Only o, O, x, m, p, R and u"))
        self.assertIn("\n  space  ", text)
        self.assertIn("skillOverrides", text)
        self.assertIn("mark", text)


if __name__ == "__main__":
    import unittest
    unittest.main()
