"""o on an MCP server row: turning it off or on for one folder through
~/.claude.json projects[dir].disabledMcpServers (round 3, Task 3)."""

import json
import os
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto, select_item

from cck import mcpswitch, resolve, sources, tui
from cck.model import UNKNOWN

W, H = 100, 30
URL = "https://claude.ai/customize/connectors"


def stringify(data):
    """Claude Code's own format: JSON.stringify(data, null, 2), no newline."""
    return json.dumps(data, indent=2, ensure_ascii=False)


class TextEditTest(unittest.TestCase):
    """set_project_list changes only the one list, in Claude Code's format."""

    def check(self, data, project, values):
        text = stringify(data)
        out = mcpswitch.set_project_list(text, project, values)
        want = json.loads(text)
        want["projects"].setdefault(project, {})[mcpswitch.KEY] = values
        self.assertEqual(json.loads(out), want)
        self.assertEqual(out, stringify(want))   # same bytes as Claude Code would write
        return out

    def test_replace_existing_list(self):
        self.check({"a": 1, "projects": {"/p": {"x": [], "disabledMcpServers": ["a"],
                                                "y": True}}, "z": "·"},
                   "/p", ["a", "claude.ai Google Drive"])

    def test_empty_list(self):
        self.check({"projects": {"/p": {"disabledMcpServers": ["a"]}}}, "/p", [])

    def test_add_key_to_entry(self):
        self.check({"projects": {"/p": {"x": 1}, "/q": {}}}, "/p", ["easel"])

    def test_add_key_to_empty_entry(self):
        self.check({"projects": {"/p": {}}}, "/p", ["easel"])

    def test_add_entry(self):
        self.check({"projects": {"/q": {"x": 1}}, "after": 2}, "/p", ["plugin:a:b"])
        self.check({"projects": {}}, "/p", ["plugin:a:b"])

    def test_other_bytes_untouched(self):
        # Escapes Claude Code's file really holds (— written as an
        # escape) and the missing final newline stay as they are.
        text = ('{\n  "s": "a \\u2014 b",\n  "projects": {\n    "/p": {\n'
                '      "k": 1\n    }\n  },\n  "t": "é"\n}')
        out = mcpswitch.set_project_list(text, "/p", ["x"])
        self.assertEqual(out, text.replace('"k": 1\n', '"k": 1,\n      '
                                           '"disabledMcpServers": [\n        "x"\n      ]\n'))

    def test_compact_file(self):
        text = '{"projects":{"/p":{"k":1}}}'
        out = mcpswitch.set_project_list(text, "/p", ["x"])
        self.assertEqual(out, '{"projects":{"/p":{"k":1,"disabledMcpServers":["x"]}}}')

    def test_bad_shape(self):
        for text in ("[]", '{"projects": []}', '{"a": 1}',
                     '{"projects": {"/p": 3}}'):
            with self.assertRaises(mcpswitch.EditError):
                mcpswitch.set_project_list(text, "/p", ["x"])


class WriteTest(Base):
    """set_disabled_many: backup first, mode kept, read back, no overwrite of a
    file changed after it was read."""

    def cj(self):
        return sources.claude_json_path()

    def load(self):
        with open(self.cj(), encoding="utf-8") as f:
            return json.load(f)

    def test_off_then_on(self):
        with open(self.cj(), "rb") as f:
            before = f.read()
        os.chmod(self.cj(), 0o640)
        res = mcpswitch.set_disabled_many(self.server, {"claude.ai Notion": True})
        self.changed()
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["changed"])
        # The backup holds the bytes read, in ~/.cache/cck/backup/.
        self.assertEqual(os.path.dirname(res["backup"]),
                         os.path.join(self.home, ".cache", "cck", "backup"))
        with open(res["backup"], "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(stat.S_IMODE(os.stat(res["backup"]).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cj()).st_mode), 0o640)
        data = self.load()
        self.assertEqual(data["projects"][self.server]["disabledMcpServers"],
                         ["claude.ai Notion"])
        # Everything else is as before.
        old = json.loads(before)
        old["projects"][self.server]["disabledMcpServers"] = ["claude.ai Notion"]
        self.assertEqual(data, old)
        self.assertEqual(sources.disabled_mcp_servers(self.server), {"claude.ai Notion"})
        # Exact folder only.
        self.assertEqual(sources.disabled_mcp_servers(self.home), set())
        res = mcpswitch.set_disabled_many(self.server, {"claude.ai Notion": False})
        self.changed()
        self.assertTrue(res["ok"] and res["changed"])
        self.assertEqual(self.load()["projects"][self.server]["disabledMcpServers"], [])
        self.assertFalse([x for x in os.listdir(self.home) if ".cck-" in x])   # no temp

    def test_nothing_to_do(self):
        res = mcpswitch.set_disabled_many(self.server, {"pg": False})
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        self.assertIsNone(res["backup"])

    def test_changed_after_read_is_read_again(self):
        """Claude Code writes the file between cck's read and its replace:
        cck does not overwrite that write; it reads again and keeps both."""
        calls = []

        def meanwhile():
            if not calls:
                data = self.load()
                data["numStartups"] = 99
                with open(self.cj(), "w", encoding="utf-8") as f:
                    f.write(stringify(data) + "\n  ")   # also a different size
            calls.append(1)

        res = mcpswitch.set_disabled_many(self.server, {"pg": True}, _before_replace=meanwhile)
        self.changed()
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(calls), 2)
        data = self.load()
        self.assertEqual(data["numStartups"], 99)   # Claude Code's write kept
        self.assertEqual(data["projects"][self.server]["disabledMcpServers"], ["pg"])

    def test_same_size_change_is_seen(self):
        """Claude Code rewrites the file with the same size (a counter of
        the same width): on a coarse clock the mtime often stays too, so
        cck compares the bytes; it reads again and keeps that write."""
        calls = []

        def meanwhile():
            if not calls:
                data = self.load()
                data["numStartups"] = 98 if data.get("numStartups") != 98 else 97
                with open(self.cj(), "w", encoding="utf-8") as f:
                    f.write(stringify(data) + "\n")
            calls.append(1)
        data = self.load()
        data["numStartups"] = 10
        with open(self.cj(), "w", encoding="utf-8") as f:
            f.write(stringify(data) + "\n")
        self.changed()
        res = mcpswitch.set_disabled_many(self.server, {"pg": True}, _before_replace=meanwhile)
        self.changed()
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(calls), 2)                     # read again
        data = self.load()
        self.assertEqual(data["numStartups"], 98)           # Claude Code's write kept
        self.assertEqual(data["projects"][self.server]["disabledMcpServers"], ["pg"])

    def test_changed_every_time_gives_up(self):
        n = []

        def meanwhile():
            n.append(1)
            data = self.load()
            data["numStartups"] = 100 + len(n)
            with open(self.cj(), "w", encoding="utf-8") as f:
                f.write(stringify(data) + " " * len(n))

        res = mcpswitch.set_disabled_many(self.server, {"pg": True}, _before_replace=meanwhile)
        self.changed()
        self.assertFalse(res["ok"])
        self.assertFalse(res["changed"])
        self.assertIn("nothing written", res["message"])
        data = self.load()
        self.assertEqual(data["numStartups"], 102)              # the other write stays
        self.assertNotIn("pg", data["projects"][self.server].get("disabledMcpServers", []))
        self.assertFalse([x for x in os.listdir(self.home) if ".cck-" in x])

    def test_read_back_checked(self):
        """A write that does not read back as intended is reported, with
        the backup, instead of claimed as done."""
        real = mcpswitch.disabled_in
        seen = []

        def wrong(data, d):
            seen.append(1)
            out = real(data, d)
            return out + ["?"] if len(seen) > 1 and out is not None else out

        mcpswitch.disabled_in = wrong
        try:
            res = mcpswitch.set_disabled_many(self.server, {"pg": True})
        finally:
            mcpswitch.disabled_in = real
        self.changed()
        self.assertFalse(res["ok"])
        self.assertTrue(res["changed"])
        self.assertIn("reading it back", res["message"])
        self.assertTrue(os.path.exists(res["backup"]))

    def test_symlink_refused(self):
        real = os.path.join(self.home, "real.json")
        os.rename(self.cj(), real)
        os.symlink(real, self.cj())
        self.changed()
        res = mcpswitch.set_disabled_many(self.server, {"pg": True})
        self.assertFalse(res["ok"])
        self.assertTrue(os.path.islink(self.cj()))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".cache", "cck", "backup")))

    def test_new_entry_for_folder(self):
        d = os.path.join(self.home, "elsewhere")
        res = mcpswitch.set_disabled_many(d, {"easel": True})
        self.changed()
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.load()["projects"][d], {"disabledMcpServers": ["easel"]})

    def test_symlinked_folder_uses_the_real_path(self):
        # Review round 3, measured 2026-12-09 on 2.1.340 in a temp HOME:
        # from inside a symlinked folder, claude mcp list honours only
        # disabledMcpServers under the real path, and claude mcp add -s
        # local writes there too. cck reads and writes that key.
        real = os.path.join(self.home, "real-proj")
        os.mkdir(real)
        link = os.path.join(self.home, "link-proj")
        os.symlink(real, link)
        rp = os.path.realpath(real)
        data = self.load()
        data["projects"][link] = {"disabledMcpServers": ["a"]}
        data["projects"][rp] = {"disabledMcpServers": ["b"]}
        with open(self.cj(), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        self.changed()
        self.assertEqual(mcpswitch.project_key(link), rp)
        self.assertEqual(sources.disabled_mcp_servers(link), {"b"})
        self.assertEqual(mcpswitch.disabled_in(data, link), ["b"])
        res = mcpswitch.set_disabled_many(link, {"easel": True})
        self.changed()
        self.assertTrue(res["ok"], res)
        after = self.load()["projects"]
        self.assertEqual(after[rp]["disabledMcpServers"], ["b", "easel"])
        self.assertEqual(after[link]["disabledMcpServers"], ["a"])

    def test_text_that_cannot_be_utf8_leaves_no_temp_file(self):
        # Review round 3: a lone surrogate (an escape in the file) cannot be
        # written back as UTF-8: nothing is written and no temp file stays.
        with open(self.cj(), encoding="utf-8") as f:
            text = f.read()
        data = json.loads(text)
        data["projects"][self.server]["disabledMcpServers"] = ["x"]
        text = json.dumps(data, indent=2).replace('"x"', '"\\udc80"')
        with open(self.cj(), "w", encoding="utf-8") as f:
            f.write(text)
        self.changed()
        res = mcpswitch.set_disabled_many(self.server, {"pg": True})
        self.assertFalse(res["ok"])
        self.assertFalse(res["changed"])
        with open(self.cj(), encoding="utf-8") as f:
            self.assertEqual(f.read(), text)
        self.assertFalse([x for x in os.listdir(self.home) if ".cck-" in x])

    def test_backups_pruned(self):
        for i in range(mcpswitch.BACKUP_KEEP + 3):
            self.assertTrue(mcpswitch.set_disabled_many(self.server, {"pg": i % 2 == 0})["ok"])
        self.changed()
        self.assertEqual(len(os.listdir(mcpswitch.backup_dir())), mcpswitch.BACKUP_KEEP)


class ManyTest(Base):
    """set_disabled_many: several names in one read and one guarded write."""

    def cj(self):
        return sources.claude_json_path()

    def load(self):
        with open(self.cj(), encoding="utf-8") as f:
            return json.load(f)

    def backups(self):
        try:
            return [x for x in os.listdir(mcpswitch.backup_dir())
                    if x.startswith(mcpswitch.BACKUP_PREFIX)]
        except FileNotFoundError:
            return []

    def test_two_off_one_on(self):
        data = self.load()
        data["projects"][self.server]["disabledMcpServers"] = ["easel"]
        with open(self.cj(), "w", encoding="utf-8") as f:
            f.write(stringify(data))
        before = stringify(data)
        res = mcpswitch.set_disabled_many(self.server, {"claude.ai Notion": True, "pg": True,
                                                        "easel": False})
        self.changed()
        self.assertTrue(res["ok"] and res["changed"], res)
        self.assertEqual(res["list"], ["claude.ai Notion", "pg"])
        self.assertEqual(len(self.backups()), 1)
        want = json.loads(before)
        want["projects"][self.server]["disabledMcpServers"] = ["claude.ai Notion", "pg"]
        with open(self.cj(), encoding="utf-8") as f:
            self.assertEqual(f.read(), stringify(want))   # other bytes as they were

    def test_nothing_to_do(self):
        res = mcpswitch.set_disabled_many(self.server, {"pg": False, "easel": False})
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        self.assertEqual(self.backups(), [])

    def test_changed_once_is_read_again(self):
        calls = []

        def meanwhile():
            if not calls:
                data = self.load()
                data["numStartups"] = 99
                with open(self.cj(), "w", encoding="utf-8") as f:
                    f.write(stringify(data) + "\n  ")
            calls.append(1)
        res = mcpswitch.set_disabled_many(self.server, {"pg": True, "claude.ai Notion": True},
                                          _before_replace=meanwhile)
        self.changed()
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(calls), 2)
        data = self.load()
        self.assertEqual(data["numStartups"], 99)
        self.assertEqual(data["projects"][self.server]["disabledMcpServers"],
                         ["pg", "claude.ai Notion"])


class NamesTest(Base):
    def test_switch_names(self):
        rows = {r[0]: r for r in resolve.mcp_table(self.server)}
        self.assertEqual(resolve.mcp_switch_name(rows["context7"]), "plugin:context7:context7")
        self.assertEqual(resolve.mcp_switch_name(rows["pg"]), "pg")
        self.assertEqual(resolve.mcp_switch_name(("design:figma", "plugin design", "", "")),
                         "plugin:design:figma")
        self.assertEqual(resolve.mcp_switch_name(("claude.ai Notion", resolve.MCP_CONNECTOR,
                                                  "", "")), "claude.ai Notion")
        self.assertIsNone(resolve.mcp_switch_name((UNKNOWN, "x", "", "")))

    def test_turned_off_names_stay_listed(self):
        """A connector no session records any more and a plugin server
        turned off here still get a row, so o can turn them back on."""
        for name in ("claude.ai Gmail", "plugin:design:figma", "gone"):
            mcpswitch.set_disabled_many(self.server, {name: True})
        self.changed()
        rows = {r[0]: r for r in resolve.mcp_table(self.server)}
        self.assertEqual(rows["claude.ai Gmail"][1], resolve.MCP_CONNECTOR)
        self.assertEqual(rows["plugin:design:figma"][1], "plugin design")
        self.assertEqual(rows["gone"][1], resolve.MCP_OFF_ONLY)
        self.assertEqual(resolve.mcp_switch_name(rows["plugin:design:figma"]),
                         "plugin:design:figma")


class ContextRowsTest(unittest.TestCase):
    def test_disabled_plugin_server_not_doubled(self):
        """/context names a plugin server turned off here by its full name
        ("plugin:<plugin>:<server>", no tools): that is the plugin row, not
        another server."""
        from cck.model import ContextStart
        c = ContextStart(dir="/x", total=1, max=2,
                         not_listed=[("plugin:context7:context7", "disabled"),
                                     ("claude.ai Gmail", "pending")])
        rows = [("context7", "plugin context7", "", "unk")]
        out = resolve.mcp_with_context(rows, c)
        self.assertEqual([r[0] for r in out], ["context7", "claude.ai Gmail"])


class TuiTest(Base):
    def app_at(self, path):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == path)
        app.handle_key("tab")
        return app

    def select(self, app, name):
        """The server's row in the MCP servers group of the right pane."""
        goto(app, "MCP servers", name, width=W)

    def claude_calls(self):
        return [c["argv"] for c in self.fx.argv_calls()
                if c["argv"][:2] not in (["plugin", "list"], ["agents", "--json"])
                and c["argv"][:2] != ["plugin", "details"]]

    def test_connector_off_and_on(self):
        app = self.app_at(self.home)
        self.select(app, "claude.ai Notion")
        self.assertIn("o off here", app.keys_text(W))
        app.handle_key("o")
        title, lines = app.overlay
        text = "\n".join(lines)
        self.assertEqual(title, "turn off 1")
        self.assertIn("claude.ai Notion", text)
        self.assertIn("disabledMcpServers", text)
        self.assertIn("~/.cache/cck/backup/", text)
        # Account-wide: only the page and the steps.
        self.assertIn(URL, text)
        self.assertIn("Notion", text.split(URL)[1])
        self.assertIn("y apply", text)
        self.assertTrue(app.slow_key("y"))
        app.handle_key("y")
        self.changed()
        self.assertIsNone(app.overlay)
        self.assertEqual(sources.disabled_mcp_servers(self.home), {"claude.ai Notion"})
        self.assertIn("claude.ai Notion turned off in ~ only", app.status)
        self.assertIn("o again or U undoes it", app.status)
        self.assertNotIn("…", app.status)
        app.status = ""
        self.select(app, "claude.ai Notion")
        row = app.selected_row(W)
        self.assertIs(app._node_off(row["node"]), True)
        self.assertIn("off here", row["text"])
        self.assertIn("o on here", app.keys_text(W))
        panel = " ".join(t for t, _ in app.panel(W))
        self.assertIn("off for this folder only", panel)
        app.handle_key("o")
        self.assertNotIn(URL, "\n".join(app.overlay[1]))   # turning on: no account steps
        app.handle_key("y")
        self.changed()
        self.assertEqual(sources.disabled_mcp_servers(self.home), set())
        self.assertEqual(self.claude_calls(), [])            # no claude command for this

    def test_cancel_writes_nothing(self):
        app = self.app_at(self.home)
        self.select(app, "claude.ai Notion")
        app.handle_key("o")
        self.assertFalse(app.slow_key("n"))
        app.handle_key("n")
        self.assertEqual(app.status, "nothing changed")
        self.assertIsNone(app.overlay)
        # tearDown: HOME unchanged, so the URL screen wrote nothing.

    def test_plugin_server_this_folder(self):
        """A plugin's server: o turns off only that server here (the name
        /mcp uses, "plugin:<plugin>:<server>"); the screen points to the
        plugin toggle for the whole plugin; no claude plugin command runs."""
        app = self.app_at(self.server)
        self.select(app, "context7")
        app.handle_key("O")
        text = " ".join(app.overlay[1])
        self.assertIn("plugin:context7:context7", text)
        self.assertIn("whole plugin", text)
        self.assertIn("press o on the plugin row", text)
        self.assertNotIn(URL, text)
        app.handle_key("y")
        self.changed()
        self.assertEqual(sources.disabled_mcp_servers(self.server),
                         {"plugin:context7:context7"})
        self.assertEqual(self.claude_calls(), [])
        ov = app.loader.overview(self.server)
        st = next(x for x in ov.states if x.plugin.id == F.CONTEXT7)
        self.assertIs(st.effective, True)   # the plugin itself stays on

    def test_running_sessions_named(self):
        app = self.app_at(self.server)
        self.select(app, "pg")
        app.handle_key("o")
        text = " ".join(app.overlay[1])
        self.assertIn("Running sessions here keep the old setting until restarted: ", text)
        self.assertIn("not tested", text)
        # Review round 3: say to restart them, and that a running session
        # might undo the change (a guess: not tested).
        self.assertIn("Restart them", text)
        self.assertIn("undo the change", text)
        app.handle_key("y")
        self.changed()
        self.assertIn("running sessions", app.status)
        self.assertIn("until restarted", app.status)
        self.assertIn("restart them", app.status)
        self.assertIn("might undo it (untested)", app.status)
        app.handle_key("e")
        page = " ".join(app.overlay[1])
        self.assertIn(tui.MCP_RUNNING_TEXT, page)
        self.assertIn("one might undo it: not tested", "\n".join(tui.HELP_TEXT)
                      .replace("\n                      ", " "))

    def test_failure_shown(self):
        os.chmod(self.home, 0o555)   # no temp file can be made next to ~/.claude.json
        try:
            app = self.app_at(self.server)
            self.select(app, "pg")
            app.handle_key("o")
            app.handle_key("y")
        finally:
            os.chmod(self.home, 0o755)
        self.changed()
        self.assertEqual(app.overlay[0], "switched 0 of 1")
        text = " ".join(app.overlay[1])
        self.assertIn("failed", text)
        self.assertIn("nothing written", text)
        self.assertEqual(sources.disabled_mcp_servers(self.server), set())

    def test_render_80_and_120(self):
        mcpswitch.set_disabled_many(self.home, {"claude.ai Notion": True})
        self.changed()
        for w in (80, 120):
            app = self.app_at(self.home)
            self.select(app, "claude.ai Notion")
            screen = "\n".join(app.render(30, w))
            self.assertIn("off here", screen)
            self.assertRegex(screen, "o on( here|/off)")
            app.handle_key("o")
            screen = "\n".join(app.render(40, w))
            self.assertNotIn("…", screen)


if __name__ == "__main__":
    unittest.main()
