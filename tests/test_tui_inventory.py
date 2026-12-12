"""The right pane of round 4: one drill-down view for a project and a
session (a remote-control session: test_remote). The first four lines at
80 and 120 columns, going in and out (enter, right, left, backspace, the
path row, search), and each action key on the new rows."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, each_row, goto, select_item

from cck import inventory, resolve, sources, tui
from cck import model as M

H = 30


def right(app, h, w):
    """The right pane's text of each screen line (without the borders)."""
    lines = app.render(h, w)
    lw, rw, _ = app._layout(h, w)
    return [ln[lw + 2:lw + 2 + rw] for ln in lines]


class FirstLinesTest(Base):
    def project_app(self):
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "project", lambda it: it["project"].path == self.server)
        return app

    def session_app(self, sid=F.SID_HOME):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == sid)
        return app

    def test_project_80_and_120(self):
        for w in (80, 120):
            app = self.project_app()
            r = right(app, H, w)
            rw = app._layout(H, w)[1]
            for line in r[1:5]:
                self.assertEqual(tui.dwidth(line), rw, (w, line))
                self.assertNotIn("…", line, (w, line))
                self.assertNotRegex(line, r"\bunk\b")
            # line 1: kind, name, folder (the folder left out if it would be
            # cut), "/ search" at the right edge
            self.assertRegex(r[1], r"^ Project · hub-store-server( · ~/service/hub-store-"
                                   r"server)? +/ search$")
            if w == 120:
                self.assertIn("~/service/hub-store-server", r[1])
            # line 2: used of max at start, a bar, the percent
            self.assertRegex(r[2], r"^ 7\.6k of 400k at start  [█▏▎▍▌▋▊▉]*░+ +2%")
            # line 3: the point; "! " only when something needs doing
            # what needs doing, in words (not "1 to check")
            self.assertTrue(r[3].startswith(" ! check: 1 plugin not installed"), r[3])
            # line 4: the column names; the note column only when wide
            self.assertRegex(r[4], r"^    name +state +\u25bctokens")
            self.assertEqual("note" in r[4], w == 120, r[4])

    def test_session_80_and_120(self):
        for w in (80, 120):
            app = self.session_app()
            r = right(app, H, w)
            for line in r[1:5]:
                self.assertNotIn("…", line, (w, line))
                self.assertNotRegex(line, r"\bunk\b")
            self.assertRegex(r[1], r"^ Session · ubuntu-77 · ~( · Claude Code [0-9.]+)? +/ search$")
            # no reply in this fixture session: the reason instead of a number
            self.assertTrue(r[2].startswith(" tokens now: not recorded"), r[2])
            self.assertEqual(r[3].rstrip(), {
                80: " ! restart: adds 2 skills, drops 1 skill; 1 to check",
                120: " ! restart needed: adds 2 skills, drops 1 skill; check: 1 plugin not "
                     "installed"}[w])
            self.assertRegex(r[4], r"^    name +state +\u25bctokens")
            # the warn color only on the "!" line
            lines = app.render(H, w)
            spans = app.styles(lines, H, w)
            self.assertTrue([s for s in spans if s[0] == 3 and s[3] == "warn"])
            self.assertTrue([s for s in spans if s[0] == 4 and s[3] == "colhead"])

    def test_session_with_a_reply_says_now(self):
        app = self.session_app()
        inv = app.inventory()[0]
        line = tui.ctx_bar_line(120000, 200000, "now", "", 60)
        self.assertTrue(line.startswith(" 120k of 200k now  "), line)
        self.assertTrue(line.rstrip().endswith("60%"), line)
        self.assertEqual(inv.used_when, "now")

    def test_no_line3_warn_without_action(self):
        # A headline that needs no action has no "! " and no warn color.
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.runner)
        inv = app.inventory()[0]
        inv.warn, inv.headline = False, "most tokens: System"
        line, warn = app.right_line3(80)
        self.assertEqual(line.rstrip(), " most tokens: System")
        self.assertFalse(warn)

    def test_rows_never_cut_names_at_80(self):
        app = self.project_app()
        rw = app._layout(H, 80)[1]
        for path, r in each_row(app, rw):
            n = r["node"]
            label = tui.clean(tui.inv_label(n))
            if tui.dwidth(label) <= rw - 2 - tui.INV_TOK - 8:
                self.assertIn(label, r["text"], (path, r["text"]))
            self.assertNotRegex(r["text"], r"\bunk\b")


class NavigationTest(Base):
    def setUp(self):
        super().setUp()
        self.app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(self.app, "project", lambda it: it["project"].path == self.server)

    def test_in_and_out(self):
        a = self.app
        a.handle_key("right")                      # the list: to the right pane
        self.assertEqual(a.focus, "right")
        goto(a, "MCP servers")
        a.handle_key("enter")                      # enter goes in
        self.assertEqual(a.inv_path(), ["mcp"])
        rows = a.right_rows(120)
        self.assertEqual(rows[0]["kind"], "path")
        self.assertTrue(rows[0]["text"].startswith("‹ MCP servers"))
        self.assertFalse(rows[0]["sel"])
        goto(a, "MCP servers", "context7")
        a.handle_key("right")                      # → goes in too
        self.assertEqual(a.inv_path()[-1], a.right_rows(120)[0]["key"])
        self.assertIn("MCP servers › context7", a.right_rows(120)[0]["text"])
        a.handle_key("backspace")                  # back: context7 selected
        self.assertEqual(a.selected_row()["node"].name, "context7")
        a.handle_key("left")                       # back: MCP servers selected
        self.assertEqual(a.inv_path(), [])
        self.assertEqual(a.selected_row()["node"].name, "MCP servers")
        a.handle_key("left")                       # at the top: back to the list
        self.assertEqual(a.focus, "left")
        self.assertEqual(a.current()["project"].path, self.server)

    def test_enter_on_a_leaf_explains_it(self):
        a = self.app
        goto(a, "Hooks")
        a.handle_key("enter")
        path = list(a.inv_path())
        a.handle_key("enter")                      # a hook has nothing below it
        self.assertEqual(a.inv_path(), path)
        self.assertIsNotNone(a.overlay)
        self.assertTrue(a.overlay[0].startswith("explain"), a.overlay[0])

    def test_search_goes_to_the_match(self):
        a = self.app
        a.handle_key("tab")
        a.handle_key("/")
        for c in "query-docs":
            a.handle_key(c)
        rows = [r for r in a.right_rows(120) if r["kind"] == "node"]
        self.assertEqual([r["node"].name for r in rows], ["query-docs"])
        self.assertEqual(rows[0]["where"], "MCP servers › context7")
        a.handle_key("enter")                      # ends the search on the match
        a.right_sel = next(i for i, r in enumerate(a.right_rows(120))
                           if r["kind"] == "node")
        a.handle_key("enter")
        self.assertEqual(a.query, "")
        self.assertEqual(a.selected_row()["node"].name, "query-docs")
        self.assertEqual(len(a.inv_path()), 2)
        # esc ends a search and leaves the level as it was
        a.handle_key("/")
        a.handle_key("z")
        a.handle_key("esc")
        self.assertEqual(a.query, "")
        self.assertEqual(len(a.inv_path()), 2)

    def test_search_finds_plugin_descriptions(self):
        # Review 4 (lost): / finds a plugin by what its description says.
        import helpers
        st = helpers.st("myplug")
        st.plugin.description = "Draws charts of the weather"
        n = M.Node(key="plugins/x", name="myplug", kind="plugin", group="plugins",
                   target=st, ref=st)
        found = tui.inv_find([n], resolve.query_terms("weather charts"))
        self.assertEqual([x for x, _ in found], [n])
        self.assertEqual(tui.inv_find([n], resolve.query_terms("rain")), [])

    def test_up_down_skip_the_path_row(self):
        a = self.app
        goto(a, "Skills")
        a.handle_key("enter")
        self.assertEqual(a.right_sel, 1)
        a.handle_key("up")
        self.assertEqual(a.right_sel, 1)
        a.handle_key("down")
        self.assertEqual(a.right_sel, 2)
        a.handle_key("home")
        self.assertEqual(a.right_sel, 1)


class ActionKeysTest(Base):
    def session_app(self, sid=F.SID_HOME):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == sid)
        return app

    def test_o_on_a_skills_owner_row(self):
        # o on the superpowers row under Skills (a session): the plugin.
        app = self.session_app()
        goto(app, "Skills", "superpowers")
        self.assertIn("o off", app.keys_text(120))
        st = app.selected_row()["node"].target
        self.assertEqual(st.plugin.id, F.SUPERPOWERS)
        app.handle_key("O")                        # asks where
        self.assertIsNotNone(app.overlay)
        self.assertIn("superpowers", " ".join(app.overlay[1]))
        app.handle_key("esc")
        self.assertEqual(app.status, "nothing changed")

    def test_o_on_a_plugin_row_in_a_session(self):
        app = self.session_app()
        goto(app, "Skills", "superpowers")     # the plugin's row (no Plugins group)
        calls = len(self.fx.argv_calls())
        app.handle_key("o")
        app.handle_key("y")
        self.changed()
        new = [c["argv"][:2] for c in self.fx.argv_calls()[calls:]]
        self.assertEqual(new[0], ["plugin", "disable"])

    def test_o_on_a_tool_row_says_where(self):
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "project", lambda it: it["project"].path == self.server)
        goto(app, "MCP servers", "context7", "query-docs")
        self.assertNotIn("o ", app.keys_text(120).replace("o on", ""))
        app.handle_key("o")
        self.assertIsNone(app.overlay)
        self.assertIn("select the server", app.status)

    def test_o_on_a_group_row_does_nothing(self):
        app = self.session_app()
        goto(app, "Hooks")
        app.handle_key("o")
        self.assertIsNone(app.overlay)
        self.assertTrue(app.status)

    def test_t_in_the_right_pane_of_a_session(self):
        app = self.session_app()
        goto(app, "Skills")
        self.assertIn("t go to pane", app.keys_text(120))
        app.handle_key("t")
        self.assertIsNotNone(app.overlay)
        self.assertIn("0:@0.%0", "\n".join(app.overlay[1]))

    def test_e_on_every_kind_of_row(self):
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "project", lambda it: it["project"].path == self.server)
        kinds = set()
        for _, r in each_row(app, 100):
            app.handle_key("e")
            self.assertIsNotNone(app.overlay, r["text"])
            page = app.overlay[1]
            self.assertTrue(page[-1] == tui.CLOSE_TEXT, page[-3:])
            self.assertNotRegex(" ".join(page), r"\bunk\b")
            app.overlay = None
            kinds.add(r["node"].kind)
        self.assertTrue({"group", "plugin", "skill", "server", "tool", "hook", "agent",
                         "system"} <= kinds, kinds)

    def test_m_where_not_trusted_on_a_row(self):
        # m is offered on the rows of an untrusted folder (test_context_start
        # runs it); the keys line says so.
        from unittest import mock
        with mock.patch.object(tui.Loader, "context_start",
                               lambda self, d, model=None: tui.NOT_TRUSTED):
            app = tui.App(self.home, loader=tui.Loader(context=True))
            select_item(app, "project", lambda it: it["project"].path == self.server)
            goto(app, "Skills")
            self.assertIn("m measure", app.keys_text(120))
            self.assertIn("not measured: folder not trusted", app.right_summary(120))

    def test_keys_line_fits_on_node_rows(self):
        app = self.session_app()
        for _, r in each_row(app, 77):
            for w in (57, 77):
                text = app.keys_text(w)
                self.assertLessEqual(tui.dwidth(text), w, text)
                self.assertTrue(text.endswith("q quit"), text)


class NoiseTest(Base):
    def test_not_split_said_once(self):
        # An MCP server whose tools /context does not split: its tools' rows
        # keep the state column short; "totals only" is said on the server
        # (path row or panel), not on every tool row.
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "project", lambda it: it["project"].path == self.server)
        for path, r in each_row(app, 100):
            if r["node"].kind == "tool":
                self.assertNotIn("not split", r["text"])
                self.assertLessEqual(len(r["node"].state or ""), 24, r["node"].state)


class ConversationSlotTest(unittest.TestCase):
    def test_a_conversation_group_plugs_in(self):
        # Step 3 adds a session's Conversation group: any group node is
        # drawn, sorted and entered like the others.
        from cck import inventory as invmod
        from cck import model as M
        kid = M.Node(key="conversation/messages", name="Messages", kind="part",
                     group="conversation", state="so far", tokens=1200)
        grp = M.Node(key="conversation", name=invmod.GROUP_NAME["conversation"],
                     kind="group", group="conversation", state="so far", tokens=1200,
                     children=[kid])
        other = M.Node(key="hooks", name="Hooks", kind="group", group="hooks",
                       state="3 on")
        inv = M.Inventory(mode="session", dir="/x", name="s", nodes=[grp, other])
        rows, _ = tui.inv_rows(inv, [], 80)
        self.assertTrue(rows[0]["text"].startswith("▸   Conversation (1)"), rows[0]["text"])
        rows, _ = tui.inv_rows(inv, ["conversation"], 80)
        self.assertTrue(rows[0]["text"].startswith("‹ Conversation"), rows[0]["text"])
        self.assertIn("Messages", rows[1]["text"])


if __name__ == "__main__":
    unittest.main()


class RelistingMcpTest(unittest.TestCase):
    """After a restart the session's MCP record is the old process's: an MCP
    server turned off is not "still loaded: restart"."""

    def test_no_restart_claim(self):
        row = ("ctx", "user settings", "ok", "loaded")
        n = inventory.Node(key="mcp/ctx", name="ctx", kind="server", group="mcp")
        inventory._mcp_state(n, row, None, True, True, "session", relisting=False)
        self.assertIn("still loaded: restart", n.state)
        n = inventory.Node(key="mcp/ctx", name="ctx", kind="server", group="mcp")
        inventory._mcp_state(n, row, None, True, True, "session", relisting=True)
        self.assertEqual(n.state, "off here, " + inventory.RELISTING_STATE)
        self.assertFalse(n.attention)


class UpdateKeyTest(Base):
    def session_app(self, sid=F.SID_HOME):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == sid)
        return app

    def test_u_asks_then_updates_in_the_background(self):
        app = self.session_app()
        goto(app, "Skills", "superpowers")
        app.handle_key("u")
        self.assertIsNotNone(app.overlay)
        text = " ".join(app.overlay[1])
        self.assertIn("claude plugin update " + F.SUPERPOWERS, text)
        self.assertIn("claude plugin marketplace update " + F.MKT, text)
        with mock.patch.object(sources, "update_plugin",
                               return_value=(True, "updated to 7.1.0")) as run:
            app.handle_key("y")
            app._update[0].join(5)
            app._update_done()
        self.assertEqual(run.call_args[0][:2], (F.SUPERPOWERS, F.MKT))
        self.assertIn("updated " + F.SUPERPOWERS, app.status)
        self.assertIsNone(app._update)

    def test_any_other_key_cancels(self):
        app = self.session_app()
        goto(app, "Skills", "superpowers")
        app.handle_key("u")
        with mock.patch.object(sources, "update_plugin") as run:
            app.handle_key("n")
        run.assert_not_called()
        self.assertEqual(app.status, "nothing changed")

    def test_u_needs_a_plugin(self):
        app = self.session_app()
        goto(app, "Skills")
        app.handle_key("u")
        self.assertIsNone(app.overlay)
        self.assertIn("select a plugin", app.status)


class UpdatePluginTest(unittest.TestCase):
    def test_refreshes_the_catalog_first_and_never_says_yes(self):
        calls = []

        def fake(args, cwd, timeout, what):
            calls.append(args[1:])
            return True, "ok"
        with mock.patch.object(sources, "_run_change", side_effect=fake):
            self.assertEqual(sources.update_plugin("a@m", "m", "user"), (True, "ok"))
        self.assertEqual(calls, [["plugin", "marketplace", "update", "m"],
                                 ["plugin", "update", "a@m", "--json", "--scope", "user"]])
        self.assertFalse(any("-y" in c or "--yes" in c for c in calls))

    def test_stops_when_the_catalog_fails(self):
        with mock.patch.object(sources, "_run_change", return_value=(False, "offline")) as r:
            ok, msg = sources.update_plugin("a@m", "m")
        self.assertFalse(ok)
        self.assertIn("offline", msg)
        self.assertEqual(r.call_count, 1)

    def test_rejects_odd_arguments(self):
        for bad in (("a b", "m", None), ("a@m", "-x", None), ("a@m", "m", "managed")):
            with self.assertRaises(ValueError):
                sources.update_plugin(*bad)
