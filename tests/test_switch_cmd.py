"""cck skill on|off and cck mcp on|off: the TUI's o from the command line."""

import io
import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import Base, run

from cck import mcpswitch, profiles, resolve, sources, switchcmd

SKILL = "vercel-react-best-practices"   # a skill folder skill: o switches it
SKILL2 = "pdf"                          # a synced plugin's skill: o switches it too
PLUGIN_SKILL = "brainstorming"          # superpowers' skill: only the plugin switches


class Terminal(io.StringIO):
    """A stdin that is a terminal, with these answers typed."""

    def isatty(self):
        return True


class Pipe(io.StringIO):
    def isatty(self):
        return False


class SwitchCmdTest(Base):

    def setUp(self):
        super().setUp()
        self.d = self.server
        self.start = self.overrides()   # the fixture's own (simplify is off)
        self.err = io.StringIO()
        for name, value in (("stdin", Pipe("")), ("stderr", self.err)):
            self.addCleanup(setattr, sys, name, getattr(sys, name))
            setattr(sys, name, value)

    def cck(self, *argv, typed=None):
        if typed is not None:
            sys.stdin = Terminal(typed)
        sources.reset_memo()
        return run(list(argv) + ["--dir", self.d])

    def overrides(self):
        path = profiles.settings_path(self.d)
        if not os.path.exists(path):
            return {}
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("skillOverrides", {})

    def disabled(self):
        with open(sources.claude_json_path(), encoding="utf-8") as f:
            return json.load(f)["projects"][self.d].get("disabledMcpServers", [])

    # 1. not a terminal and no --yes

    def test_not_a_terminal_changes_nothing_exit_2(self):
        for argv in (("skill", "off", SKILL), ("mcp", "off", "pg"),
                     ("skill", "off", SKILL, "--json")):
            code, _ = self.cck(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("not a terminal: add --yes", self.err.getvalue())
        # tearDown: the fake HOME is unchanged

    # 2. --dry-run

    def test_dry_run_lists_and_writes_nothing(self):
        code, out = self.cck("skill", "off", SKILL, SKILL2, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("Turn off in ~/", out)
        self.assertIn("skill  " + SKILL, out)
        self.assertIn(".claude/settings.local.json skillOverrides", out)
        self.assertIn("Backup first: ~/.cache/cck/backup/", out)
        self.assertNotIn("turned off", out)
        code, out = self.cck("mcp", "off", "pg", "--dry-run", "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("run cck restart after this", out)   # a session runs here

    def test_dry_run_json(self):
        code, out = self.cck("mcp", "off", "claude.ai Notion", "--dry-run", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual([it["switch"] for it in doc["items"]], ["claude.ai Notion"])
        self.assertTrue(doc["items"][0]["connector"])
        self.assertNotIn("result", doc)

    def test_one_skill_named_twice_is_one_item(self):
        code, out = self.cck("skill", "off", SKILL2, "anthropic-skills:" + SKILL2, SKILL2,
                             "--dry-run", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual([it["name"] for it in json.loads(out)["items"]], [SKILL2])

    # writes

    def test_skill_off_then_on_one_write_for_the_batch(self):
        calls = []
        real = profiles.set_skill_overrides
        with mock.patch.object(profiles, "set_skill_overrides",
                               side_effect=lambda *a: calls.append(a) or real(*a)):
            code, out = self.cck("skill", "off", SKILL, SKILL2, "--yes")
        self.changed()
        self.assertEqual(code, 0, out + self.err.getvalue())
        self.assertEqual(len(calls), 1)
        new = {k: v for k, v in self.overrides().items() if k not in self.start}
        self.assertEqual(list(new.values()), ["off", "off"])
        self.assertIn("%s, %s turned off in ~/" % (SKILL, SKILL2), out)
        self.assertIn("cck skill on %s %s undoes it" % (SKILL, SKILL2), out)
        code, out = self.cck("skill", "on", SKILL, SKILL2, "--yes")
        self.changed()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.overrides(), self.start)

    def test_typed_y_applies_and_other_answer_does_not(self):
        code, out = self.cck("mcp", "off", "pg", typed="n\n")
        self.assertEqual(code, 1)
        self.assertIn("Nothing changed.", out)
        self.assertIn("Apply? [y/N]", self.err.getvalue())
        code, out = self.cck("mcp", "off", "pg", "notes", typed="y\n")
        self.changed()
        self.assertEqual(code, 0, out + self.err.getvalue())
        self.assertEqual(sorted(self.disabled()), ["notes", "pg"])
        self.assertIn("cck mcp on pg notes undoes it", out)
        self.assertTrue(os.listdir(self.fx.path(".cache", "cck", "backup")))

    # 6. one name cannot be changed: nothing at all

    def test_batch_with_an_unknown_name_writes_nothing(self):
        code, out = self.cck("skill", "off", SKILL, "brainstormin", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("cannot: brainstormin: no skill of that name here; close: "
                      "brainstorming", out)
        self.assertIn("Nothing changed.", out)
        self.assertNotIn("turned off", out)
        code, out = self.cck("mcp", "off", "pg", "nope", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("cannot: nope: no MCP server of that name here", out)
        # tearDown: the fake HOME is unchanged (pg not written either)

    def test_mcp_on_off_without_names_exit_2(self):
        code, _ = self.cck("mcp", "off", "--yes")
        self.assertEqual(code, 2)
        self.assertIn("needs the names", self.err.getvalue())

    # 7. a plugin's skill

    def test_plugin_skill_refused_with_the_plugin_hint(self):
        code, out = self.cck("skill", "off", PLUGIN_SKILL, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("cannot: brainstorming belongs to the plugin superpowers; to turn the "
                      "whole plugin off: claude plugin disable "
                      "superpowers@claude-plugins-official", out)
        code, out = self.cck("skill", "on", PLUGIN_SKILL, SKILL, "--yes", "--json")
        self.assertEqual(code, 1)
        doc = json.loads(out)
        self.assertIn("claude plugin enable", doc["cannot"][0]["why"])
        self.assertNotIn("result", doc)

    # 8. the file changed while cck wrote it

    def test_file_changed_meanwhile_is_reported(self):
        path = profiles.settings_path(self.d)
        real = profiles.set_skill_overrides
        n = []

        def meanwhile():
            n.append(1)
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"other": %d}\n' % len(n))

        with mock.patch.object(profiles, "set_skill_overrides",
                               side_effect=lambda d, c: real(d, c, meanwhile)):
            code, out = self.cck("skill", "off", SKILL, "--yes")
        self.changed()
        self.assertEqual(code, 1)
        self.assertIn("changed while cck was writing (twice); nothing written",
                      self.err.getvalue())
        self.assertNotIn("turned off", out)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"other": 2})   # the other write stays

    def test_failed_write_names_the_backup(self):
        res = {"ok": False, "changed": True, "message": "written, but reading it back "
               "shows a different list", "list": None,
               "backup": self.fx.path(".cache", "cck", "backup", "claude.json.x")}
        with mock.patch.object(mcpswitch, "set_disabled_many", return_value=res):
            code, out = self.cck("mcp", "off", "pg", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("could not turn off pg: written, but reading it back shows a "
                      "different list (the file may have changed; backup: "
                      "~/.cache/cck/backup/claude.json.x)", self.err.getvalue())
        self.assertNotIn("turned off", out)

    # 9. already in that state

    def test_already_in_that_state_writes_nothing(self):
        code, out = self.cck("skill", "off", "simplify", "--yes")   # off in this folder
        self.assertEqual(code, 0)
        self.assertIn("simplify is already off in ~/", out)
        self.assertNotIn("Turn off", out)
        self.cck("mcp", "off", "pg", "--yes")
        self.changed()
        with mock.patch.object(mcpswitch, "set_disabled_many") as w:
            code, out = self.cck("mcp", "off", "pg", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("pg is already off", out)
        w.assert_not_called()

    def test_already_and_one_to_change(self):
        code, out = self.cck("skill", "off", "simplify", SKILL, "--yes")
        self.changed()
        self.assertEqual(code, 0)
        self.assertIn("simplify is already off", out)
        self.assertEqual(len(self.overrides()), len(self.start) + 1)

    # names from files reach the terminal without their control characters

    def test_escape_sequences_in_a_name_are_blanked(self):
        evil = "ev\x1b]0;owned\x07il\x1b[31m"
        with open(sources.claude_json_path(), encoding="utf-8") as f:
            data = json.load(f)
        data["projects"][self.d].setdefault("mcpServers", {})[evil] = {"command": "x"}
        with open(sources.claude_json_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        code, out = self.cck("mcp", "off", evil, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("ev ]0;owned il [31m", out)     # listed, blanked
        code, out = self.cck("mcp", "off", evil + "x", "--yes")   # evil is a close match
        self.assertEqual(code, 1)
        self.assertIn("close: ev ]0;owned", out)
        res = {"ok": False, "changed": False, "list": None, "backup": None,
               "message": "cannot read \x1b[2J" + evil}
        with mock.patch.object(mcpswitch, "set_disabled_many", return_value=res):
            code, out = self.cck("mcp", "off", evil, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("could not turn off ev ]0;owned", self.err.getvalue())
        for text in (out, self.err.getvalue()):
            self.assertNotIn("\x1b", text)
            self.assertNotIn("\x07", text)


    def test_a_newline_in_a_value_cannot_forge_a_line(self):
        forged = "\nsimplify turned off in ~/x only\x1b[31m"
        item = {"name": "pg" + forged, "on": False, "tokens": None, "estimate": False,
                "note": "a note" + forged, "keys": ["k"], "kind": "mcp",
                "where": "~/.claude.json" + forged, "switch": "pg", "connector": False}
        for found in (([item], [], []), ([], ["simplify" + forged], []),
                      ([], [], [("x" + forged, "why" + forged)])):
            with mock.patch.object(switchcmd, "find", return_value=found):
                code, out = self.cck("mcp", "off", "pg", "--dry-run")
            self.assertIn("simplify turned off in ~/x only", out)   # shown, on its line
            for line in out.splitlines():
                self.assertFalse(line.startswith("simplify turned"), out)
            self.assertNotIn("\x1b", out)
        res = {"ok": False, "changed": False, "list": None, "backup": None,
               "message": "cannot read" + forged}
        with mock.patch.object(mcpswitch, "set_disabled_many", return_value=res):
            code, out = self.cck("mcp", "off", "pg", "--yes")
        self.assertEqual(code, 1)
        err = self.err.getvalue()
        self.assertIn("cannot read simplify turned off", err)
        for line in err.splitlines():
            self.assertFalse(line.startswith("simplify turned"), err)
        self.assertNotIn("\x1b", err)

    def test_a_name_already_in_state_given_twice_is_listed_once(self):
        code, out = self.cck("skill", "off", "simplify", "simplify", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("simplify is already off"), 1, out)

    def test_several_rows_of_one_name_are_refused(self):
        rows = [(types.SimpleNamespace(name="dup", target=None, kind="server", key=k,
                                       children=[]), None) for k in ("a", "b")]
        with mock.patch.object(switchcmd, "_rows", return_value=rows):
            code, out = self.cck("mcp", "off", "dup", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("cannot: dup: several match: a, b; give the full name", out)
        self.assertIn("Nothing changed.", out)

    def test_running_sessions_unknown_is_said(self):
        with mock.patch.object(resolve, "session_list", return_value=None):
            code, out = self.cck("mcp", "off", "pg", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("Running sessions here (not known: claude agents failed) keep the "
                      "old setting until restarted.", out)
        self.assertNotIn("run cck restart after this", out)


if __name__ == "__main__":
    unittest.main()
