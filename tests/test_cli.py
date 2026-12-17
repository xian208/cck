"""cck.cli subcommands: exit codes, JSON shape, text layout and cleaning,
--dir handling and the bin/cck script."""

import io
import json
import os
import re
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import ROOT, Base, goto_plugin, run, run_json

import cck
from cck import cli, resolve, tui
from cck import model as M


class CliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = F.build()
        cls.server = cls.fx.projects["server"]

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def setUp(self):
        self.enterContext(self.fx.patched())

    def test_help_says_what_it_changes_and_version(self):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["--version"])
        self.assertEqual(out.getvalue().strip(), "cck " + cck.__version__)
        text = cli.build_parser().format_help()
        self.assertNotIn("Read-only", text)
        for key in ("(o)", "(u)", "(R)", "(A)", "(x)", "(p)"):
            self.assertIn(key, text)

    def test_overview_json(self):
        code, text = run(["overview", "--dir", self.server, "--json"])
        self.assertEqual(code, 0)
        d = json.loads(text)
        self.assertEqual(set(d), {"dir", "is_home", "states", "summary", "plugin_list_ok",
                                  "skill_groups", "stale_indexes"})
        self.assertIs(d["plugin_list_ok"], True)
        self.assertEqual(d["dir"], self.server)
        self.assertFalse(d["is_home"])
        marks = {s["plugin"]["id"]: (s["mark"], s["src"]) for s in d["states"]}
        for pid, want in F.EXPECTED_MARKS["server"].items():
            self.assertEqual(marks[pid], want, pid)
        st = {s["plugin"]["id"]: s for s in d["states"]}
        self.assertEqual(st[F.SUPERPOWERS]["tokens"], 848)
        self.assertEqual(st[F.PYRIGHT]["tokens"], "n/a")
        self.assertEqual(st[F.EASEL]["tokens"], "unknown")
        self.assertEqual(st[F.SUPERPOWERS]["usage"]["count"], 48)
        for key in ("plugin", "mark", "src", "layers", "usage", "tokens", "skills",
                    "effective"):
            self.assertIn(key, st[F.SUPERPOWERS])

    def test_overview_home_marks(self):
        _code, text = run(["overview", "--dir", self.fx.home, "--json"])
        d = json.loads(text)
        self.assertTrue(d["is_home"])
        self.assertTrue({s["mark"] for s in d["states"]} <= {"G", " ", "=", "-", "!"})

    def test_overview_text(self):
        code, text = run(["overview", "--dir", self.server])
        self.assertEqual(code, 0)
        self.assertIn("[P] pyright-lsp", text)
        self.assertIn("[x] frontend-design", text)

    def test_sessions_json(self):
        code, text = run(["sessions", "--json"])
        self.assertEqual(code, 0)
        d = json.loads(text)
        ss = {x["session"]["session_id"]: x for x in d["sessions"]}
        self.assertEqual(set(ss), {F.SID_HOME, F.SID_BG})
        for x in ss.values():
            self.assertEqual(set(x), {"session", "loaded", "expected", "diffs", "mcp", "bundled",
                                      "not_compared", "leaves", "plugins", "plugin_loads", "reloaded_at",
                                      "invoked",
                                      "agents", "builtin_agents"})
            self.assertIsNone(x["reloaded_at"])        # no /reload-plugins in fixtures
            for diff in x["diffs"]:
                self.assertEqual(set(diff), {"name", "kind", "src", "reason", "status",
                                             "item"})
                self.assertIn(diff["kind"], ("+", "-", "?"))
        self.assertEqual(ss[F.SID_BG]["session"]["kind"], "background")
        self.assertEqual(ss[F.SID_HOME]["loaded"], F.LOADED[F.SID_HOME])
        self.assertEqual(ss[F.SID_BG]["mcp"], {"pending": ["playwright"], "failed": ["context7"]})
        self.assertEqual(ss[F.SID_HOME]["session"]["pending"], {"+": 2, "-": 1, "?": 0})
        self.assertEqual(ss[F.SID_HOME]["session"]["tmux"], "0:@0.%0")

    def test_sessions_text(self):
        code, text = run(["sessions"])
        self.assertEqual(code, 0)
        self.assertIn("hubstore-deploy-systemtest-prep", text)
        self.assertNotIn("dd3e603b", text)   # names, not ids
        self.assertIn("pending +2 -1", text)

    def test_explain_plugin(self):
        code, text = run(["explain", "frontend-design", "--dir", self.server])
        self.assertEqual(code, 0)
        self.assertIn("turned off here by local settings", text)
        code, text = run(["explain", "frontend-design", "--dir", self.server, "--json"])
        d = json.loads(text)
        self.assertEqual(d["kind"], "plugin")
        self.assertEqual(d["decided_by"], "local")
        self.assertFalse(d["effective"])
        self.assertEqual([x["layer"] for x in d["layers"]], ["user", "project", "local"])

    def test_explain_values_json_spelling(self):
        # layer values print as true/false, not Python's True/False
        _code, text = run(["explain", "frontend-design", "--dir", self.server])
        self.assertNotRegex(text, r"\b(True|False)\b")
        self.assertRegex(text, r"\n    user +true ")
        self.assertRegex(text, r"\n  > local +false ")

    def test_explain_skill_and_unknown(self):
        code, text = run(["explain", "superpowers:writing-plans", "--dir", self.server,
                          "--json"])
        d = json.loads(text)
        self.assertEqual(d["kind"], "skill")
        self.assertIn("no effect on plugin skills", d["summary"])
        code, text = run(["explain", "no-such-thing", "--dir", self.server])
        self.assertEqual(code, 1)
        self.assertIn("no-such-thing", text)

    def test_search_json(self):
        code, text = run(["search", "PDF", "--json"])
        self.assertEqual(code, 0)
        d = json.loads(text)
        self.assertEqual(set(d), {"query", "dir", "hits"})
        names = [s["name"] for h in d["hits"] for s in h["skills"]]
        self.assertEqual(names, ["anthropic-skills:pdf"])
        self.assertIsNone(d["hits"][0]["state"])
        code, text = run(["search", "brainstorm", "--json"])
        hit = json.loads(text)["hits"][0]
        self.assertEqual(hit["state"]["plugin"]["id"], F.SUPERPOWERS)
        self.assertEqual(hit["state"]["tokens"], "unknown")

    def test_search_text(self):
        code, text = run(["search", "zzz-nothing"])
        self.assertEqual(code, 0)
        self.assertIn("no plugin or skill matches", text)

    def test_bin_script(self):
        env = dict(os.environ, **self.fx.env())
        r = subprocess.run([os.path.join(ROOT, "bin", "cck"), "overview", "--json",
                            "--dir", self.server], env=env, capture_output=True, check=False,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("states", json.loads(r.stdout))
        r = subprocess.run([sys.executable, "-m", "cck", "explain", "superpowers",
                            "--dir", self.server], env=env, cwd=ROOT,
                           capture_output=True, check=False, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("superpowers", r.stdout)

    def test_no_args_without_tty(self):
        env = dict(os.environ, **self.fx.env())
        r = subprocess.run([os.path.join(ROOT, "bin", "cck")], env=env, capture_output=True,
                           check=False, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs a terminal", r.stderr)

    def test_missing_dir(self):
        missing = os.path.join(self.fx.home, "no-such-dir")
        for argv in (["overview", "--dir", missing], ["--dir", missing, "search", "x"],
                     ["explain", "superpowers", "--dir", missing]):
            err = io.StringIO()
            with mock.patch.object(sys, "stderr", err):
                code, text = run(argv)
            self.assertEqual(code, 2, argv)
            self.assertEqual(text, "")
            self.assertIn("cck: no such directory: " + missing, err.getvalue())

    def test_ctrl_c_stops_claude(self):
        # claude runs in its own session, so SIGINT reaches only cck: cck
        # must stop it, not leave it running under init, and not print a
        # traceback.
        before = len(self.fx.argv_calls())
        env = dict(os.environ, **self.fx.env(), FAKE_CLAUDE_MODE="timeout")
        proc = subprocess.Popen([os.path.join(ROOT, "bin", "cck"), "sessions"], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 20
        while len(self.fx.argv_calls()) == before and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        proc.send_signal(signal.SIGINT)
        _, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 130, err)
        self.assertNotIn("Traceback", err)
        self.assertIn("cck: interrupted", err)
        pids = [c["pid"] for c in self.fx.argv_calls()[before:]]
        self.assertTrue(pids)
        deadline = time.monotonic() + 5
        alive = pids
        while alive and time.monotonic() < deadline:
            alive = [p for p in alive if _alive(p)]
            time.sleep(0.05)
        self.assertEqual(alive, [], (self.fx.argv_calls()[before:], err))


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:   # a zombie is not running
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


# --dir before the subcommand is used
class DirBeforeSubcommandTest(Base):
    def test_dir_before_and_after(self):
        _, text = run(["--dir", self.server, "overview", "--json"])
        self.assertEqual(json.loads(text)["dir"], self.server)
        _, text = run(["--dir", self.home, "overview", "--dir", self.server, "--json"])
        self.assertEqual(json.loads(text)["dir"], self.server)
        _, text = run(["--dir", self.server, "explain", "frontend-design", "--json"])
        self.assertEqual(json.loads(text)["decided_by"], "local")
        _, text = run(["--dir", self.server, "search", "pyright", "--json"])
        self.assertEqual(json.loads(text)["dir"], self.server)


# overview text and JSON include the skill groups
class OverviewGroupsTest(Base):
    def test_text_and_json(self):
        _, text = run(["overview", "--dir", self.server])
        self.assertIn("user skills (1): vercel-react-best-practices", text)
        self.assertIn("simplify (off)", text)
        self.assertIn("anthropic-skills:pdf (name-only)", text)
        _, text = run(["overview", "--dir", self.server, "--json"])
        groups = json.loads(text)["skill_groups"]
        self.assertEqual(set(groups), {"user", "project", "user_commands",
                                       "project_commands", "account", "bundled"})
        self.assertEqual({s["name"]: s["override"] for s in groups["bundled"]},
                         {"simplify": "off"})


# explain layer table has headings and marks the decider
class ExplainTableTest(Base):
    def test_cli_headings_and_decider(self):
        _, text = run(["explain", "learning-kit:hint-ladder", "--dir", self.server])
        self.assertIn("enabledPlugins[learning-kit@synced]:", text)
        self.assertIn("skillOverrides[learning-kit:hint-ladder or hint-ladder]:", text)
        self.assertIn("enabledPlugins not set", text)
        self.assertNotIn("not set not set", text)
        _, text = run(["explain", "frontend-design", "--dir", self.server])
        local = [ln for ln in text.splitlines() if ln.strip().startswith("> local")][0]
        self.assertTrue(local.startswith("  > local"), local)
        self.assertEqual(len([ln for ln in text.splitlines()
                              if ln.lstrip().startswith("> ")]), 1)
        self.assertIn(tui.DECIDES_NOTE, text)
        _, text = run(["explain", "simplify", "--dir", self.server])
        self.assertTrue(any(ln.startswith("  > project") for ln in text.splitlines()), text)

    def test_tui_overlay_headings(self):
        app = tui.App(self.server)
        goto_plugin(app, F.FRONTEND)
        app.handle_key("e")
        lines = app.overlay[1]
        self.assertIn("enabledPlugins[%s]:" % F.FRONTEND, lines)
        self.assertTrue(any(ln.startswith("> local") for ln in lines))


# CLI text output and verdict-first reasons
class CliTextTest(Base):
    def test_sessions_header_and_grouped_pending(self):
        _, text = run(["sessions"])
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("name "), lines[0])
        for col in ("name", "kind", "state", "version", "tmux", "cwd", "pending"):
            self.assertIn(col, lines[0])
        self.assertEqual(lines[-3:], tui.LEGEND_SESSION.split("\n") + [tui.LEGEND_SRC])
        reasons = [ln.strip() for i, ln in enumerate(lines) if ln.startswith("        ")
                   and not lines[i - 1].startswith("    not compared:")]
        self.assertTrue(reasons)
        self.assertEqual(len(reasons), len(set(reasons)))   # no repeated reason
        for r in reasons:
            self.assertTrue(r.startswith((resolve.VERDICT_ADD, resolve.VERDICT_REMOVE,
                                          resolve.VERDICT_AGENT_ADD,
                                          resolve.VERDICT_AGENT_REMOVE,
                                          "source not found:")), r)
            self.assertNotIn("reload:", r)
        skipped = [lines[i + 1].strip() for i, ln in enumerate(lines)
                   if ln.startswith("    not compared:")]
        for r in skipped:
            self.assertTrue(r.startswith("loaded; ") and r.endswith("not compared."), r)

    def test_grouping(self):
        diffs = [M.SkillDiff("p:a", "+", "user", "same"), M.SkillDiff("p:b", "+", "user", "same"),
                 M.SkillDiff("q", "-", "local", "other")]
        self.assertEqual(cli.pending_lines(diffs), [
            "    + 2 skills: p:a, p:b  [user]", "        same",
            "    - q  [locl]", "        other"])

    def test_reasons_start_with_verdict(self):
        d = self.detail(F.SID_HOME)
        for x in d.diffs:
            want = {"+": "added by a restart: ", "-": "dropped by a restart: ",
                    "?": "source not found: "}[x.kind]
            self.assertTrue(x.reason.startswith(want), x.reason)


# sessions columns line up (cwd last)
class SessionsAlignTest(Base):
    def test_pending_column_aligned(self):
        _, text = run(["sessions"])
        lines = text.splitlines()
        col = lines[0].index("pending")
        self.assertTrue(lines[0].rstrip().endswith("cwd"))
        rows = [ln for ln in lines[1:] if ln and not ln.startswith(" ") and "pending" in ln]
        self.assertEqual(len(rows), 2)
        for ln in rows:
            self.assertEqual(ln.index("pending"), col, ln)


class SessionColumnsTest(Base):
    """Version and tmux are visible in the session list."""

    def test_sessions_text_has_tmux(self):
        _, text = run(["sessions"])
        line = [ln for ln in text.splitlines() if ln.startswith("ubuntu-77 ")][0]
        self.assertIn("0:@0.%0", line)
        self.assertIn("tmux", text.splitlines()[0])   # header row names the columns
        self.assertIn(F.CC_VERSION, line)

    def test_tui_session_title_has_version_and_tmux(self):
        app = tui.App(self.home)
        i = [k for k, it in enumerate(app.items) if it["kind"] == "session"
             and it["session"].session_id == F.SID_HOME][0]
        app.left_sel = i
        app.render(30, 100)
        # Round 4: line 1 is the name and folder; the version and the tmux
        # pane are on the session's e page and t.
        app.handle_key("e")
        page = "\n".join(app.overlay[1])
        self.assertIn("Claude Code version: " + F.CC_VERSION, page)
        app.overlay = None
        app.handle_key("t")
        self.assertIn("0:@0.%0", "\n".join(app.overlay[1]))


# expected plugin skills carry the plugin's deciding layer
class ExpectedSourceTest(Base):
    def test_json_sources(self):
        _, text = run(["sessions", "--json"])
        data = json.loads(text)
        srcs = {}
        for d in data["sessions"]:
            for s in d["expected"]["skills"]:
                srcs[s["name"]] = s["source"]
        self.assertEqual(srcs["superpowers:brainstorming"], "user")
        self.assertEqual(srcs["learning-kit:hint-ladder"], "account")
        self.assertNotIn("unknown", srcs.values())


class CliTreeTest(Base):
    def test_indentation(self):
        lines = run(["sessions"])[1].splitlines()
        i = next(k for k, ln in enumerate(lines) if ln.startswith("ubuntu-77 "))
        block = lines[i + 1:]
        # MCP state, worded as in the TUI description bar
        self.assertEqual(block[0], "  MCP: none pending or failed.")
        self.assertEqual(block[1], "  NEEDS ATTENTION (4)")
        j = next(k for k, ln in enumerate(lines) if ln.startswith("hubstore-deploy"))
        self.assertTrue(lines[j + 1].startswith("  MCP"), lines[j + 1])
        self.assertIn("  Plugins  5/7 loaded  +2", block)
        # no .in_use marks in the fixture: the loaded version is unknown
        self.assertIn("    [=] learning-kit unknown (0.2.2 installed)  1/2 loaded  [acct]  +1",
                      block)
        self.assertIn("  Your skills & commands  1/1 loaded", block)
        self.assertIn("    ~/.claude/skills  1/1 loaded  [skls]", block)


# CLI text output passes third-party fields through clean()
EVIL = "evil\x1b]0;PWNED\x07\x1b[2J\x9b31m\u202e"
BAD = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]")


class CliCleanTest(Base):
    def setUp(self):
        super().setUp()
        md = os.path.join(self.fx.path(".claude", "plugins", "cache", F.MKT),
                          "frontend-design", "1.1.1", "skills", "frontend-design", "SKILL.md")
        with open(md, "w", encoding="utf-8") as f:
            f.write("---\nname: %s\ndescription: x\x1b[31mred\x85\n---\n" % EVIL)
        self.changed()

    # Every subcommand, run on the planted name: a new subcommand must be added here
    # (or to NOT_RUN with the reason), so its output is checked too.
    # context-start runs claude /context (its text is the cached numbers); trigger runs
    # systemctl (test_trigger checks its output is cleaned, with a fake systemctl)
    NOT_RUN = ("context-start", "trigger")

    def argvs(self):
        d = ("--dir", self.server)
        return {
            "search": [["search", "evil", *d]],
            "sessions": [["sessions"]],
            "overview": [["overview", *d], ["overview", "--dir", self.home]],
            "explain": [["explain", "frontend-design", *d],
                        ["explain", "frontend-design:" + EVIL, *d]],
            "unused": [["unused", *d]], "hooks": [["hooks", *d]], "mcp": [["mcp", *d]],
            "disk": [["disk"]], "tokens": [["tokens", *d]], "inventory": [["inventory", *d]],
            "context": [["context", F.SID_BG]], "remote": [["remote"]],
            "profile": [["profile", "list"]],
            "restart": [["restart", "--dry-run"]],
            "skill": [["skill", "off", "frontend-design:" + EVIL, "--dry-run", *d],
                      ["skill", "off", EVIL, "--dry-run", *d]],
        }

    def test_no_control_characters(self):
        argvs = self.argvs()
        self.assertEqual(set(cli.COMMANDS), set(argvs) | set(self.NOT_RUN))
        seen = False
        for argv in (a for cmd in argvs.values() for a in cmd):
            err = io.StringIO()
            with mock.patch.object(sys, "stderr", err):
                text = run(argv)[1]
            for name, got in (("stdout", text), ("stderr", err.getvalue())):
                self.assertFalse(BAD.search(got), (argv, name, BAD.findall(got)))
            seen = seen or "evil" in text + err.getvalue()
        self.assertTrue(seen)   # the planted name did reach the output

    def test_writer_keeps_tabs_and_newlines(self):
        out = io.StringIO()
        w = cli.CleanWriter(out)
        w.write("a\tb\nc\x1bd\x9b\n")
        self.assertEqual(out.getvalue(), "a\tb\nc d \n")

    def test_json_not_cleaned(self):
        data = run_json(["search", "evil", "--dir", self.server, "--json"])
        names = [s["name"] for h in data["hits"] for s in h["skills"]]
        self.assertIn("frontend-design:" + EVIL, names)   # data kept exact


if __name__ == "__main__":
    unittest.main()
