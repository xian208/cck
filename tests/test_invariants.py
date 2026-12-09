"""The spec's "must never happen" table, plus model sentinels and docs.

1. v1 writes nowhere but ~/.cache/cck/      -> HOME snapshot before/after
2. only allow-listed claude subcommands run -> fake claude argv log
3. uncertain values shown as certain        -> broken sources give "unknown"
4. CJK text in the UI                       -> scan cck/*.py
"""

import ast
import copy
import io
import json
import os
import re
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import ROOT, Base, run, run_json  # noqa: E402
from cck import cli, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


ALLOWED = (["plugin", "list", "--json"], ["agents", "--json"])
CJK = re.compile("[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef\u3000-\u303f"
                 "\U00020000-\U0002fa1f]")


def all_commands(fx):
    server = fx.projects["server"]
    cmds = []
    for d in (fx.home, server, fx.projects["runner"], fx.missing_project):
        cmds.append(["overview", "--dir", d, "--json"])
        cmds.append(["overview", "--dir", d])
        cmds.append(["explain", "superpowers", "--dir", d])
        cmds.append(["explain", "brainstorming", "--dir", d, "--json"])
        cmds.append(["mcp", "--dir", d])
        cmds.append(["mcp", "--dir", d, "--json"])
    cmds += [["sessions", "--json"], ["sessions"], ["search", "pdf", "--json"],
             ["search", "superpowers", "--dir", server], ["explain", "nope"],
             ["disk"], ["disk", "--json", "--sort", "name"]]
    return cmds


def drive_tui(fx):
    app = tui.App(fx.home)
    keys = ["tab", "enter", "j", "enter", "e", "x", "/", "p", "esc", "tab"]
    keys += ["down"] * 8 + ["enter", "j", "e", "x", "t", "x", "h", "x", "r", "q"]
    for k in keys:
        app.handle_key(k)
        app.render(24, 80)


class NoWritesAndAllowedCommandsTest(unittest.TestCase):
    def test_every_subcommand_and_tui(self):
        with F.fake_env() as fx:
            before = fx.snapshot()
            for argv in all_commands(fx):
                run(argv)
            drive_tui(fx)
            self.assertEqual(before, fx.snapshot())
            calls = fx.argv_calls()
            self.assertTrue(calls)
            for c in calls:
                argv = c["argv"]
                ok = argv in ALLOWED or (len(argv) == 3 and argv[:2] == ["plugin", "details"]
                                         and not argv[2].startswith("-"))
                self.assertTrue(ok, argv)
            self.assertTrue(os.path.isdir(fx.path(".cache", "cck")))

    def test_with_project_claude_dirs_untouched(self):
        with F.fake_env() as fx:
            server = os.path.join(fx.projects["server"], ".claude")
            stamps = {n: os.stat(os.path.join(server, n)).st_mtime_ns
                      for n in os.listdir(server)}
            for argv in all_commands(fx):
                run(argv)
            self.assertEqual(stamps, {n: os.stat(os.path.join(server, n)).st_mtime_ns
                                      for n in os.listdir(server)})


class BrokenSourcesTest(unittest.TestCase):
    """Each missing or corrupt source yields "unknown", never a crash."""

    def setUp(self):
        self.fx = self.enterContext(F.fake_env())
        self.server = self.fx.projects["server"]

    def write(self, rel, text):
        with open(self.fx.path(*rel.split("/")), "w") as f:
            f.write(text)

    def states(self, d=None):
        ov = run_json(["overview", "--dir", d or self.server, "--json"])
        return {s["plugin"]["id"]: s for s in ov["states"]}

    def smoke_all(self):
        for argv in all_commands(self.fx):
            with mock.patch.object(sys, "stderr", io.StringIO()):
                code, _ = run(argv)
            # a --dir that does not exist is refused (exit 2)
            self.assertIn(code, (2,) if self.fx.missing_project in argv else (0, 1), argv)
        drive_tui(self.fx)

    def test_corrupt_user_settings(self):
        self.write(".claude/settings.json", "{not json")
        st = self.states()
        self.assertEqual(st[F.SUPERPOWERS]["mark"], "unknown")
        self.assertEqual(st[F.SUPERPOWERS]["effective"], "unknown")
        ex = run_json(["explain", "superpowers", "--dir", self.server, "--json"])
        self.assertEqual(ex["effective"], "unknown")
        self.smoke_all()

    def test_corrupt_local_settings(self):
        with open(os.path.join(self.server, ".claude", "settings.local.json"), "w") as f:
            f.write("[1, 2")
        st = self.states()
        self.assertEqual(st[F.FRONTEND]["mark"], "unknown")
        self.smoke_all()

    def test_corrupt_claude_json(self):
        self.write(".claude.json", "garbage")
        st = self.states()
        self.assertEqual(st[F.SUPERPOWERS]["usage"]["count"], "unknown")
        self.smoke_all()

    def test_missing_claude_json_and_claude_dir(self):
        os.remove(self.fx.path(".claude.json"))
        st = self.states()
        self.assertEqual(st[F.SUPERPOWERS]["usage"]["count"], "unknown")
        shutil.rmtree(self.fx.path(".claude"))
        self.smoke_all()
        d = run_json(["sessions", "--json"])
        for x in d["sessions"]:
            self.assertEqual(x["loaded"], "unknown")
            self.assertEqual(x["session"]["pending"], "unknown")

    def test_corrupt_session_file(self):
        self.write(".claude/sessions/4242.json", "{")
        d = run_json(["sessions", "--json"])
        home = [x for x in d["sessions"] if x["session"]["session_id"] == F.SID_HOME][0]
        # version still known from the transcript; tmux only from the file
        self.assertEqual(home["session"]["version"], F.CC_VERSION)
        self.assertEqual(home["session"]["tmux"], "unknown")
        self.smoke_all()

    def test_corrupt_transcript(self):
        path = self.fx.transcript(self.fx.home, F.SID_HOME)
        with open(path, "w") as f:
            f.write("not json at all\n{\"attachment\": \"skill_listing\"\n")
        d = run_json(["sessions", "--json"])
        home = [x for x in d["sessions"] if x["session"]["session_id"] == F.SID_HOME][0]
        self.assertEqual(home["loaded"], "unknown")
        self.assertEqual(home["mcp"], "unknown")
        self.assertEqual(home["diffs"], "unknown")
        self.assertEqual(home["session"]["pending"], "unknown")
        self.smoke_all()

    def test_missing_transcript(self):
        os.remove(self.fx.transcript(self.server, F.SID_BG))
        d = run_json(["sessions", "--json"])
        bg = [x for x in d["sessions"] if x["session"]["session_id"] == F.SID_BG][0]
        self.assertEqual(bg["loaded"], "unknown")
        self.assertEqual(bg["session"]["pending"], "unknown")
        self.smoke_all()

    def test_unreadable_synced_skills(self):
        d = self.fx.path(".claude", "skills", "synced")
        os.chmod(d, 0)
        self.addCleanup(os.chmod, d, 0o755)
        if os.access(d, os.R_OK):
            self.skipTest("running as root")
        d = run_json(["sessions", "--json"])
        for x in d["sessions"]:
            self.assertIn("anthropic-skills", x["expected"]["unknown_plugins"])
        self.smoke_all()

    def claude_mode(self, mode):
        os.environ["FAKE_CLAUDE_MODE"] = mode
        self.addCleanup(os.environ.pop, "FAKE_CLAUDE_MODE", None)

    def test_claude_fails_or_garbage(self):
        for mode in ("fail", "garbage"):
            self.claude_mode(mode)
            st = self.states()
            for s in st.values():
                self.assertEqual(s["tokens"], "unknown")
                self.assertNotEqual(s["plugin"]["installed"], True)
            self.assertEqual(run_json(["sessions", "--json"])["sessions"], "unknown")
            self.smoke_all()

    def test_plugin_details_fails(self):
        self.claude_mode("fail:plugin details")
        st = self.states()
        self.assertEqual(st[F.SUPERPOWERS]["tokens"], "unknown")
        self.assertEqual(st[F.SUPERPOWERS]["mark"], "G")

    def test_agents_timeout(self):
        old = sources.DEFAULT_TIMEOUT
        sources.DEFAULT_TIMEOUT = 0.5
        self.addCleanup(setattr, sources, "DEFAULT_TIMEOUT", old)
        self.claude_mode("timeout:agents")
        self.assertEqual(run_json(["sessions", "--json"])["sessions"], "unknown")
        app = tui.App(self.fx.home)
        self.assertIn("unknown", "\n".join(app.render(24, 80)))

    def test_plugin_list_timeout(self):
        old = sources.DEFAULT_TIMEOUT
        sources.DEFAULT_TIMEOUT = 0.5
        self.addCleanup(setattr, sources, "DEFAULT_TIMEOUT", old)
        self.claude_mode("timeout:plugin list")
        st = self.states()
        self.assertEqual(st[F.GHOST]["plugin"]["installed"], "unknown")
        self.assertEqual(st[F.GHOST]["effective"], "unknown")

    def test_missing_claude_binary(self):
        os.environ["CCK_CLAUDE_BIN"] = os.path.join(self.fx.root, "no-such-claude")
        self.assertEqual(run_json(["sessions", "--json"])["sessions"], "unknown")
        self.smoke_all()


class MalformedAgentsTest(Base):
    """Bad sessionId / cwd types must not crash."""

    def test_bad_types(self):
        bad = [{"sessionId": 12345, "cwd": "/tmp"},
               {"sessionId": "abc", "cwd": ["x"]},
               {"sessionId": ["a"], "cwd": "/tmp"},
               {"sessionId": None, "id": 7, "cwd": {"a": 1}}]
        self.edit_data(lambda d: d["agents"].extend(bad))
        data = run_json(["sessions", "--json"])
        self.assertEqual(len(data["sessions"]), 2 + len(bad))
        code, _ = run(["sessions"])
        self.assertEqual(code, 0)
        app = tui.App(self.home)
        for _ in range(10):
            app.handle_key("down")
            app.render(24, 80)


class NoCjkTest(unittest.TestCase):
    def test_package_has_no_cjk(self):
        pkg = os.path.join(ROOT, "cck")
        files = [n for n in os.listdir(pkg) if n.endswith(".py")]
        self.assertIn("tui.py", files)
        self.assertIn("cli.py", files)
        for name in files:
            with open(os.path.join(pkg, name), encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    self.assertIsNone(CJK.search(line), "%s:%d" % (name, i))
        with open(os.path.join(ROOT, "bin", "cck"), encoding="utf-8") as f:
            self.assertIsNone(CJK.search(f.read()))

    def test_help_lists_every_write(self):
        text = "\n".join(tui.HELP_TEXT)
        for needle in ("What cck changes", "claude plugin", "~/.claude.json",
                       "Disk usage", "~/.config/cck/profiles/", ".claude/settings.local.json",
                       "/context runs", "~/.cache/cck/", "bridge-spawn", "remote-control",
                       "  m  ", "  p  "):
            self.assertIn(needle, text)
        self.assertNotIn("two exceptions", text)

    def test_ui_strings_have_no_cjk(self):
        text = "\n".join(tui.HELP_TEXT + [tui.LEGEND_PLUGINS, tui.LEGEND_SESSION,
                                          tui.SEARCH_KEYS_LINE, tui.SEARCH_KEYS_LINE_SHORT,
                                          *tui.MARK_WORD.values(), *tui.SRC_WORD.values(),
                                          *tui.SECTIONS,
                                          tui.CLOSE_TEXT])
        self.assertIsNone(CJK.search(text))
        self.assertIsNone(CJK.search(cli.build_parser().format_help()))


class ModelTest(unittest.TestCase):
    def test_sentinels(self):
        self.assertEqual(str(M.UNKNOWN), "unknown")
        self.assertFalse(M.UNKNOWN)
        self.assertIs(copy.deepcopy(M.UNKNOWN), M.UNKNOWN)
        self.assertIsNot(M.UNKNOWN, M.NA)
        self.assertIs(copy.copy(M.UNKNOWN), M.UNKNOWN)
        self.assertEqual(repr(M.UNKNOWN), "UNKNOWN")

    def test_to_jsonable(self):
        p = M.Plugin(id="a@m", name="a", marketplace="m")
        st = M.PluginState(plugin=p, mark=M.MARK_GLOBAL, src=M.LAYER_USER,
                           tokens=M.NA)
        d = M.to_jsonable(st)
        json.dumps(d)
        self.assertEqual(d["tokens"], "n/a")
        self.assertEqual(d["plugin"]["version"], "unknown")
        self.assertEqual(d["mark"], "G")


# model.py documents the current interface and every public function
class InterfaceDocTest(unittest.TestCase):
    def test_doc(self):
        with open(M.__file__, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("session_details(sessions: list[Session] | None = None)"
                      " -> list[SessionDetail] | UNKNOWN", text)
        self.assertNotIn("case-insensitive substring", text)
        self.assertIn("every\n    # term appears", text)

    def test_public_functions_documented(self):
        doc = M.__doc__
        for mod in ("sources", "resolve"):
            with open(os.path.join(ROOT, "cck", mod + ".py"), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for n in tree.body:
                if isinstance(n, ast.FunctionDef) and not n.name.startswith("_"):
                    self.assertIn(n.name + "(", doc, "%s.%s" % (mod, n.name))
        self.assertIn("(alias)", doc)
        self.assertIn("name only", doc)


if __name__ == "__main__":
    unittest.main()
