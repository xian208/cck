"""Remote-control sessions (round 3, Task 5): finding them in a fake /proc,
measuring claude-code-remote and the appended prompt (3 runs each way),
the Token usage rows, profiles and their guarded write to
.claude/settings.local.json, the TUI (p, y, c, e) and cck remote/profile."""

import datetime
import io
import json
import os
import re
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto_name, run, select_item

from cck import mcpswitch, profiles, remote, resolve, sources, tui
from cck import model as M

UUID = "0a1b2c3d-1111-4222-8333-444455556666"
SECRET_URL = "https://bridge.invalid/SECRET-url-77"
SECRET_HDR = "SECRET-header-value-99"
# Not 4242, the pid of the listed session SID_HOME: that one is merged (MergedTest).
PID, WRAPPER = 4343, 4341
ALLOWED = ["list_sessions", "get_session", "list_triggers"]   # list_triggers: not offered
TOOLS = {"list_sessions": 300, "get_session": 200, "create_trigger": 5000,
         "update_environment": 4000}
UNK = re.compile(r"(?<![A-Za-z])unk(?![A-Za-z])")


def flat(lines):
    """Overlay lines as one string (wrapping and "! " prefixes removed)."""
    return re.sub(r"\s*\n(?:! )?\s*", " ", "\n".join(lines))


def fake_context(with_prompt, jitter=0, tools=None, status="connected"):
    tools = TOOLS if tools is None else tools
    return {"exact": True, "total": 20000 + (2000 if with_prompt else 0) + jitter,
            "max": 200000, "categories": [{"name": "MCP server instructions",
                                            "tokens": 120, "kind": "used"}],
            "tools": [{"name": "mcp__claude-code-remote__" + t, "server": "claude-code-remote",
                       "tokens": n} for t, n in tools.items()],
            "agents": [], "skills": [], "memory_files": [], "skipped": 0,
            "servers": [{"name": "claude-code-remote", "status": status}]}


class RemoteBase(Base):
    def setUp(self):
        super().setUp()
        self.proc = os.path.join(self.fx.root, "proc")
        self.addCleanup(setattr, remote, "PROC_DIR", remote.PROC_DIR)
        remote.PROC_DIR = self.proc
        self.cwd = self.server
        self.bdir = self.fx.path(".claude", "bridge-spawn", UUID + "-ab12")
        os.makedirs(self.bdir)
        self.mcp = os.path.join(self.bdir, "mcp.json")
        self.prompt = os.path.join(self.bdir, "append-system-prompt.txt")
        with open(self.mcp, "w") as f:
            json.dump({"mcpServers": {"claude-code-remote": {
                "type": "http", "url": SECRET_URL, "alwaysLoad": True,
                "headers": {"X-MCP-Server-ID": SECRET_HDR, "X-Session-UUID": UUID,
                            "anthropic-version": "2023-06-01"}}}}, f)
        with open(self.prompt, "w") as f:
            f.write("x" * 8000)
        self.add_proc(PID, [self.fx.claude_bin, "--session-id", UUID, "--mcp-config",
                            self.mcp, "--append-system-prompt-file", self.prompt,
                            "--allowedTools=" + ",".join(
                                "mcp__claude-code-remote__" + t for t in ALLOWED),
                            "--sdk-url", "wss://bridge.invalid/x"])
        self.add_proc(WRAPPER, ["claude", "bg-pty-host", "--bg-pty-host", "/tmp/s", "--",
                                self.fx.claude_bin, "--mcp-config", self.mcp])
        self.add_proc(99, ["/usr/bin/python3", "-c", "pass"])
        self.calls = []
        self.jitter = [0, 0, 0, 0, 0, 0]
        real = self.real_run = sources._run_context

        def fake_run(d, args=None):
            if args is None:
                return real(d)
            self.assertTrue(sources._allowed(args), args)
            self.calls.append((d, list(args)))
            return fake_context("--append-system-prompt-file" in args,
                                self.jitter[(len(self.calls) - 1) % 6])
        self.addCleanup(setattr, sources, "_run_context", real)
        sources._run_context = fake_run
        self.changed()

    def add_proc(self, pid, argv, cwd=None, ppid=None):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d, exist_ok=True)
        if ppid is not None:   # comm with a space and a ")", as the kernel may write
            with open(os.path.join(d, "stat"), "w") as f:
                f.write("%d (a b) c) S %d %d 0 0\n" % (pid, ppid, ppid))
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(b"\0".join(a.encode() for a in argv) + b"\0")
        link = os.path.join(d, "cwd")
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(cwd or self.cwd, link)

    def argv(self, pid):
        """The command line of a fake process."""
        with open(os.path.join(self.proc, str(pid), "cmdline"), "rb") as f:
            return f.read().decode().rstrip("\0").split("\0")

    def end_session(self):
        for pid in (PID, WRAPPER):
            os.remove(os.path.join(self.proc, str(pid), "cmdline"))

    def sess(self):
        found = remote.find_sessions()
        self.assertEqual(len(found), 1)
        return found[0]

    def no_secrets(self, text):
        for s in (SECRET_URL, SECRET_HDR, UUID, "bridge.invalid"):
            self.assertNotIn(s, text)


class FindTest(RemoteBase):
    def test_parse_forms(self):
        p = remote.parse_cmdline(["claude", "--mcp-config", self.mcp, "other.json",
                                  "--allowedTools", "mcp__claude-code-remote__a,b", "Edit",
                                  "--append-system-prompt-file=" + self.prompt])
        self.assertEqual(p["mcp_config"], self.mcp)
        self.assertEqual(p["append_file"], self.prompt)
        self.assertEqual(p["allowed"], ["mcp__claude-code-remote__a", "b", "Edit"])
        self.assertEqual(p["session_id"], UUID)   # from the folder name, memory only
        self.assertIsNone(remote.parse_cmdline(["claude", "--mcp-config", "/tmp/m.json"]))
        self.assertIsNone(remote.parse_cmdline(["claude", "--mcp-config",
                                                self.bdir + "/../../x/mcp.json"]))

    def test_only_claude_processes(self):
        # Review round 3: another program whose command line names a
        # bridge-spawn file is not a remote-control session.
        args = ["--mcp-config", self.mcp]
        self.assertIsNone(remote.parse_cmdline(["/usr/bin/python3", "x.py"] + args))
        self.assertIsNone(remote.parse_cmdline(["sh", "-c", "cat"] + args))
        for argv0 in ("claude", "/home/u/.local/bin/claude",
                      "/home/u/.local/share/claude/versions/2.1.340"):
            self.assertIsNotNone(remote.parse_cmdline([argv0] + args), argv0)
        self.assertIsNotNone(remote.parse_cmdline(
            ["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"] + args))
        self.add_proc(77, ["/usr/bin/python3", "-c", "pass", "--mcp-config", self.mcp])
        os.remove(os.path.join(self.proc, str(PID), "cmdline"))
        os.remove(os.path.join(self.proc, str(WRAPPER), "cmdline"))
        self.assertEqual(remote.find_sessions(), [])

    def test_find_one_session(self):
        s = self.sess()
        self.assertEqual(s["pid"], PID)           # the wrapper counts once
        self.assertEqual(s["cwd"], self.cwd)
        self.assertEqual(s["allowed"], ALLOWED)
        self.assertEqual(s["append_bytes"], 8000)
        srv = s["mcp"]["servers"][0]
        self.assertEqual(srv["name"], "claude-code-remote")
        self.assertTrue(srv["always_load"])
        self.assertEqual(srv["headers"], ["X-MCP-Server-ID", "X-Session-UUID",
                                          "anthropic-version"])
        self.no_secrets(json.dumps(remote.public(s)))
        self.assertEqual(remote.ended_count(), 0)

    def test_ended(self):
        self.end_session()
        self.assertEqual(remote.find_sessions(), [])
        self.assertEqual(remote.ended_count(), 1)

    def test_allowed_args_only_bridge_files(self):
        s = self.sess()
        self.assertTrue(sources._allowed(remote._args(s, True)))
        self.assertTrue(sources._allowed(remote._args(s, False)))
        bad = dict(s, mcp_config="/tmp/mcp.json")
        self.assertFalse(sources._allowed(remote._args(bad, False)))
        bad = dict(s, mcp_config=self.bdir + "/../x")
        self.assertFalse(sources._allowed(remote._args(bad, False)))
        with self.assertRaises(ValueError):
            sources._run_claude(remote._args(bad, False))


class MeasureTest(RemoteBase):
    def test_three_runs_each_and_cache(self):
        self.jitter = [0, 10, 30, 0, 20, 10]
        e = remote.measure(self.sess())
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(sum("--append-system-prompt-file" in a for _, a in self.calls), 3)
        self.assertTrue(all("--strict-mcp-config" in a and d == self.cwd
                            for d, a in self.calls))
        self.assertEqual(e["tools"], TOOLS)
        # medians: with 22010, without 20020
        self.assertEqual(e["append_tokens"], 1990)
        self.assertEqual(e["spread"], {"with_prompt": 10, "without": 30})
        self.assertFalse(e["cached"])
        cache = remote.cache_path(self.cwd)
        with open(cache) as f:
            self.no_secrets(f.read())
        again = remote.measure(self.sess())
        self.assertTrue(again["cached"])
        self.assertEqual(len(self.calls), 6)      # not run again
        # bridge-spawn untouched (tearDown compares the whole fake HOME)

    def test_prompt_smaller_than_the_noise(self):
        # Review round 3: when the runs with the prompt come out smaller
        # than those without, the prompt is "too small to measure", not a
        # negative number.
        e = remote.summarize([fake_context(False, j) for j in (5, 6, 7)],
                             [fake_context(False, j) for j in (40, 50, 60)])
        self.assertEqual(e["append_tokens"], 0)
        u = resolve.remote_token_usage(self.cwd, M.UNKNOWN, remote.public(self.sess()), e,
                                       None)
        row = next(r for r in u.rows if r.item == resolve.REMOTE_PROMPT)
        self.assertEqual(row.at_start, 0)
        self.assertIn("Too small to measure", row.detail)

    def test_ended_session_not_measured(self):
        s = self.sess()
        self.end_session()
        e = remote.measure(s)
        self.assertIn("session has ended", e["why"])
        self.assertEqual(self.calls, [])

    def test_untrusted_folder(self):
        d = os.path.join(self.fx.root, "untrusted")
        os.makedirs(d)
        with open(os.path.join(d, ".mcp.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(self.proc, str(PID), "cmdline"), "rb") as f:
            argv = f.read().decode().split("\0")[:-1]
        self.add_proc(PID, argv, cwd=d)
        os.remove(os.path.join(self.proc, str(WRAPPER), "cmdline"))
        e = remote.measure(self.sess())
        self.assertIn("folder not trusted", e["why"])
        self.assertEqual(self.calls, [])
        e = remote.measure(self.sess(), allow_untrusted=True)
        self.assertEqual(len(self.calls), 6)

    def test_failure_says_why(self):
        n = []

        def fail(d, args=None):
            n.append(1)
            return M.UNKNOWN
        sources._run_context = fail
        self.addCleanup(remote.forget_failures)
        e = remote.measure(self.sess())
        self.assertIn("failed or timed out in all 6 runs", e["why"])
        remote.measure(self.sess())               # a refresh: not run again
        self.assertEqual(len(n), 6)
        remote.forget_failures()                  # r
        remote.measure(self.sess())
        self.assertEqual(len(n), 12)

    def test_real_runner_with_fake_claude(self):
        # The fake claude does not know these arguments (exit 2): a reason,
        # never an exception or "unk".
        sources._run_context = self.real_run
        self.addCleanup(remote.forget_failures)
        e = remote.measure(self.sess())
        self.assertIn("failed", e["why"])

    def test_not_connected(self):
        sources._run_context = lambda d, args=None: fake_context(False, tools={},
                                                                 status="failed")
        e = remote.measure(self.sess())
        self.assertEqual(e["status"], "not connected: failed")
        u = resolve.remote_token_usage(self.cwd, M.UNKNOWN, remote.public(self.sess()), e)
        srv = next(r for r in u.rows if r.item == "claude-code-remote")
        self.assertEqual(srv.state, "not measured")
        self.assertIn("not connected: failed", srv.detail)


class LeftOutTest(RemoteBase):
    """Claude Code drops a server named claude-code-remote from a -p run
    (measured on 2.1.340): the tools come from the session's transcript."""

    def setUp(self):
        super().setUp()
        sources._run_context = lambda d, args=None: self.real_run(d) if args is None \
            else dict(fake_context("--append-system-prompt-file" in args, tools={}),
                      servers=[])

    def write_transcript(self):
        path = self.fx.transcript(self.cwd, UUID)
        tools = [{"name": "mcp__claude-code-remote__" + t, "description": "d" * (n * 3 - 60),
                  "schema": {"description": "d" * (n * 3 - 60), "type": "object"}}
                 for t, n in TOOLS.items()]
        rec = {"type": "attachment", "uuid": "u1", "parentUuid": None, "sessionId": UUID,
               "cwd": self.cwd, "timestamp": "2026-12-09T07:00:00.000Z",
               "attachment": {"type": "prompt_snapshot", "tools": tools}}
        with open(path, "w") as f:
            f.write(json.dumps(rec) + "\n")
        self.changed()

    def test_left_out_without_transcript(self):
        e = remote.measure(self.sess())
        self.assertEqual(e["status"], "left out")
        self.assertEqual(e["tools"], {})
        self.assertEqual(e["append_tokens"], 2000)    # the prompt is still measured
        u = resolve.remote_token_usage(self.cwd, M.UNKNOWN, remote.public(self.sess()), e)
        srv = next(r for r in u.rows if r.item == "claude-code-remote")
        self.assertEqual(srv.state, "not measured")
        self.assertIn("leaves a server named claude-code-remote out", srv.detail)
        _code, out = run(["remote"])
        self.assertIn("leaves a server named", out)
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "remote", lambda it: it["remote"]["pid"] == PID)
        for w in (80, 120):
            screen = "\n".join(app.render(34, w))
            self.assertIsNone(UNK.search(screen), screen)
            self.assertIn("claude-code-remote not measured", screen)

    def test_estimated_from_transcript(self):
        self.write_transcript()
        e = remote.measure(self.sess())
        self.assertTrue(e["estimated"])
        self.assertEqual(set(e["tools"]), set(TOOLS))
        for t, n in TOOLS.items():
            self.assertLess(abs(e["tools"][t] - n), n * 0.2 + 20, (t, e["tools"][t]))
        u = resolve.remote_token_usage(self.cwd, M.UNKNOWN, remote.public(self.sess()), e)
        srv = next(r for r in u.rows if r.item == "claude-code-remote")
        self.assertTrue(srv.estimate and all(k.estimate for k in srv.children))
        self.assertIn("~: estimated", srv.detail)
        self.assertEqual(profiles.suggest(e)["permissions"]["deny"], [
            "mcp__claude-code-remote__create_trigger",
            "mcp__claude-code-remote__update_environment"])


class RowsTest(RemoteBase):
    def usage(self, entry=None, prev=None):
        s = self.sess()
        entry = remote.measure(s) if entry is None else entry
        return resolve.remote_token_usage(self.cwd, resolve.context_start(self.cwd),
                                          remote.public(s), entry, prev)

    def test_rows(self):
        u = self.usage()
        self.assertEqual(u.mode, "remote")
        srv = next(r for r in u.rows if r.item == "claude-code-remote")
        states = {k.item: k.state for k in srv.children}
        self.assertEqual(states, {"list_sessions": "pre-approved",
                                  "get_session": "pre-approved",
                                  "create_trigger": "not pre-approved",
                                  "update_environment": "not pre-approved"})
        self.assertEqual(srv.at_start, 9500)
        self.assertIn("would save 9k tokens", srv.detail)
        self.assertIn("not offered by the server: list_triggers", srv.detail)
        prompt = next(r for r in u.rows if r.item == resolve.REMOTE_PROMPT)
        self.assertEqual(prompt.at_start, 2000)
        art = next(r for r in u.rows if r.item == "claude-artifacts")
        self.assertEqual(art.state, "not measurable")
        self.assertIsNone(art.at_start)
        self.assertIn("deny", art.detail)
        nums = [resolve.token_total(r) is not None for r in u.rows]
        self.assertGreater(u.rows.index(art), nums.index(False) - 1)   # no number: last
        notes = " ".join(u.notes)
        self.assertIn("X-MCP-Server-ID", notes)
        self.no_secrets(notes + json.dumps(resolve.token_usage_json(u)))

    def test_before_after_and_denied(self):
        first = remote.measure(self.sess())
        os.makedirs(os.path.join(self.cwd, ".claude"), exist_ok=True)
        res = profiles.apply(self.cwd, profiles.suggest(first))
        self.assertTrue(res["ok"])
        self.changed()
        less = {k: v for k, v in TOOLS.items() if k in ALLOWED}
        sources._run_context = lambda d, args=None: self.real_run(d) if args is None \
            else fake_context("--append-system-prompt-file" in args, tools=less)
        second = remote.measure(self.sess())
        self.assertFalse(second["cached"])        # the folder's settings changed
        prev = remote.previous(self.cwd, second)
        self.assertEqual(prev["key"], first["key"])
        u = self.usage(second, prev)
        srv = next(r for r in u.rows if r.item == "claude-code-remote")
        denied = {k.item for k in srv.children if k.state == "denied"}
        self.assertEqual(denied, {"create_trigger", "update_environment"})
        self.assertIn("Before / after: claude-code-remote and its prompt took 11.5k tokens",
                      " ".join(u.notes))
        self.assertIn("now 2.5k", " ".join(u.notes))

    def test_session_numbers_stay_until_measured(self):
        """A session remote-control started: its transcript's numbers for
        claude-code-remote and claude-artifacts are not dropped (they were: the
        MCP group fell to the folder's at-start tools)."""
        from cck import inventory

        def row(server, tool, n):
            return M.TokenRow(key="MCP:" + server, item=server, kind="MCP", at_start=n,
                              state="loaded", loaded=True, children=[M.TokenRow(
                                  key="t", item=tool, kind="MCP tool", at_start=n,
                                  state="loaded", loaded=True)])
        own = [row("claude-code-remote", "list_sessions", 1100),
               row("claude-artifacts", "guide", 900),
               M.TokenRow(key="MCP:docs", item="docs", kind="MCP", at_start=70)]
        base = M.TokenUsage(mode="session", dir=self.cwd, rows=own)
        s = remote.public(self.sess())
        for entry in (None, {"why": "not measured yet: x"}):
            u = resolve.remote_token_usage(self.cwd, M.UNKNOWN, s, entry, base=base)
            rows = {r.item: r for r in u.rows}
            self.assertEqual(rows["claude-code-remote"].at_start, 1100)
            self.assertEqual(rows["claude-code-remote"].state, "loaded")
            self.assertIn("transcript", rows["claude-code-remote"].detail)
            self.assertTrue(rows["claude-code-remote"].children[0].by_remote)
            self.assertEqual(rows["claude-artifacts"].at_start, 900)
            self.assertTrue(rows["claude-artifacts"].by_remote)
            mcp = inventory.build(self.cwd, M.UNKNOWN, usage=u, mcp=[], hooks=[],
                                  states=resolve.overview(self.cwd, with_tokens=False).states)
            group = next(n for n in mcp.nodes if n.group == "mcp")
            self.assertEqual(group.tokens, 2070)
        self.assertFalse([r for r in own + own[0].children if r.by_remote])  # not changed
        # Measured: /context's numbers for claude-code-remote; artifacts still the session's.
        u = resolve.remote_token_usage(self.cwd, M.UNKNOWN, s, remote.measure(self.sess()),
                                       base=base)
        rows = {r.item: r for r in u.rows}
        self.assertEqual(rows["claude-code-remote"].at_start, 9500)
        self.assertEqual(rows["claude-artifacts"].at_start, 900)

    def test_measuring_and_why(self):
        u = self.usage(entry={"why": "not measured: the session has ended (x)"})
        srv = next(r for r in u.rows if r.item == "claude-code-remote")
        self.assertEqual(srv.state, "not measured")
        self.assertIn("session has ended", srv.detail)
        s = self.sess()
        u = resolve.remote_token_usage(self.cwd, M.UNKNOWN, remote.public(s), None)
        self.assertEqual(next(r for r in u.rows if r.item == "claude-code-remote").state,
                         "measuring")


class ProfileTest(Base):
    def setUp(self):
        super().setUp()
        self.d = os.path.join(self.fx.root, "proj")
        os.makedirs(os.path.join(self.d, ".claude"))
        self.path = os.path.join(self.d, ".claude", "settings.local.json")

    def write(self, data):
        with open(self.path, "w") as f:
            json.dump(data, f, indent=2)

    def read(self):
        with open(self.path) as f:
            return json.load(f)

    def test_validate(self):
        with self.assertRaises(profiles.ProfileError):
            profiles.validate({"hooks": {}})
        with self.assertRaises(profiles.ProfileError):
            profiles.validate({"permissions": {"allow": ["Bash"]}})
        with self.assertRaises(profiles.ProfileError):
            profiles.validate({"env": {"A": 1}})
        ok = profiles.validate({"enabledPlugins": {"a@m": False}, "env": {"A": "1"},
                                "permissions": {"deny": ["x", "x"]}})
        self.assertEqual(ok["permissions"]["deny"], ["x"])
        with self.assertRaises(profiles.ProfileError):
            profiles.profile_path("../etc")

    def test_suggest(self):
        entry = {"tools": TOOLS, "allowed": ALLOWED}
        self.assertEqual(profiles.suggest(entry)["permissions"]["deny"], [
            "mcp__claude-code-remote__create_trigger",
            "mcp__claude-code-remote__update_environment"])
        self.assertEqual(profiles.suggest(None, artifacts=True, tools=False),
                         {"permissions": {"deny": ["mcp__claude-artifacts"]}})
        self.assertEqual(profiles.suggest({"tools": {"a": 1}, "allowed": ["a"]}), {})

    def test_save_load_and_command(self):
        p, _ = profiles.save("lean", {"permissions": {"deny": ["mcp__x"]}})
        self.changed()
        self.assertEqual(p, self.fx.path(".config", "cck", "profiles", "lean.json"))
        self.assertEqual(profiles.load("lean"), {"permissions": {"deny": ["mcp__x"]}})
        self.assertEqual(profiles.list_profiles(), ["lean"])
        self.assertEqual(profiles.command_line("lean"),
                         "claude remote-control --settings " + p)
        self.assertEqual(profiles.command_line("lean", self.home),
                         "claude remote-control --settings ~/.config/cck/profiles/lean.json")

    def test_save_over_a_different_profile_backs_it_up(self):
        # Review round 3: saving over an existing, different profile keeps
        # a copy of the old one and says so.
        p, backup = profiles.save("lean", {"permissions": {"deny": ["mcp__x"]}})
        self.assertIsNone(backup)
        self.assertFalse(profiles.differs("lean", {"permissions": {"deny": ["mcp__x"]}}))
        self.assertTrue(profiles.differs("lean", {"permissions": {"deny": ["mcp__y"]}}))
        self.assertFalse(profiles.differs("other", {"permissions": {"deny": ["mcp__y"]}}))
        with open(p, "rb") as f:
            old = f.read()
        p2, backup = profiles.save("lean", {"permissions": {"deny": ["mcp__y"]}})
        self.changed()
        self.assertEqual(p2, p)
        self.assertTrue(backup.startswith(mcpswitch.backup_dir()))
        with open(backup, "rb") as f:
            self.assertEqual(f.read(), old)
        self.assertEqual(profiles.load("lean"), {"permissions": {"deny": ["mcp__y"]}})
        # The same content again: nothing to back up.
        self.assertIsNone(profiles.save("lean", {"permissions": {"deny": ["mcp__y"]}})[1])

    def test_missing_folder_is_not_created(self):
        # Review round 3: a mistyped --dir must not create the folder.
        d = os.path.join(self.fx.root, "typo", "proj")
        pl = profiles.plan(d, {"permissions": {"deny": ["mcp__x"]}})
        self.assertIn("does not exist", pl["error"])
        res = profiles.apply(d, {"permissions": {"deny": ["mcp__x"]}})
        self.assertFalse(res["ok"])
        self.assertIn("does not exist", res["message"])
        self.assertFalse(os.path.lexists(os.path.join(self.fx.root, "typo")))
        # An existing folder without .claude still gets .claude made.
        d = os.path.join(self.fx.root, "fresh")
        os.mkdir(d)
        self.assertTrue(profiles.apply(d, {"permissions": {"deny": ["mcp__x"]}})["ok"])
        self.changed()

    def test_text_that_cannot_be_utf8_leaves_no_temp_file(self):
        # Review round 3: a lone surrogate (written as an escape) cannot be
        # encoded; cck writes nothing and leaves no temp file behind.
        with open(self.path, "w") as f:
            f.write('{"note": "\\ud800"}')
        with open(self.path, "rb") as f:
            before = f.read()
        res = profiles.apply(self.d, {"permissions": {"deny": ["mcp__x"]}})
        self.assertFalse(res["ok"])
        self.assertFalse(res["changed"])
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual([x for x in os.listdir(os.path.dirname(self.path))
                          if ".cck-" in x], [])

    def test_merge_keeps_other_keys(self):
        self.write({"permissions": {"allow": ["Bash(ls)"], "deny": ["Read(.env)"]},
                    "enabledMcpjsonServers": ["a"], "env": {"KEEP": "1"}})
        prof = {"permissions": {"deny": ["mcp__x", "Read(.env)"]},
                "enabledPlugins": {"p@m": False}, "env": {"NEW": "secret-value"}}
        pl = profiles.plan(self.d, prof)
        self.assertEqual(pl["lines"], ["add    enabledPlugins.p@m = false",
                                       "add    env.NEW = (set)",
                                       "add    permissions.deny: mcp__x"])
        self.assertNotIn("secret-value", " ".join(pl["lines"]))
        res = profiles.apply(self.d, prof)
        self.assertTrue(res["ok"] and res["changed"])
        self.assertEqual(self.read(), {
            "permissions": {"allow": ["Bash(ls)"], "deny": ["Read(.env)", "mcp__x"]},
            "enabledMcpjsonServers": ["a"], "env": {"KEEP": "1", "NEW": "secret-value"},
            "enabledPlugins": {"p@m": False}})
        with open(res["backup"]) as f:
            self.assertEqual(json.load(f)["env"], {"KEEP": "1"})
        self.assertTrue(res["backup"].startswith(mcpswitch.backup_dir()))
        again = profiles.apply(self.d, prof)
        self.assertFalse(again["changed"])

    def test_new_file(self):
        res = profiles.apply(self.d, {"permissions": {"deny": ["mcp__x"]}})
        self.assertTrue(res["ok"])
        self.assertIsNone(res["backup"])
        self.assertEqual(self.read(), {"permissions": {"deny": ["mcp__x"]}})

    def test_changed_while_writing_is_not_overwritten(self):
        self.write({"a": 1})
        calls = []

        def twice():
            # another program writes each time: the second write has the
            # same size, and on a coarse clock often the same mtime too
            calls.append(1)
            with open(self.path, "w") as f:
                json.dump({"a": 1 + len(calls), "other": True}, f)
        res = profiles.apply(self.d, {"permissions": {"deny": ["mcp__x"]}},
                             _before_replace=twice)
        self.assertFalse(res["ok"])
        self.assertEqual(len(calls), 2)            # read again and retried once
        self.assertEqual(self.read(), {"a": 3, "other": True})
        self.assertFalse([n for n in os.listdir(os.path.dirname(self.path))
                          if n.endswith(".tmp")])

    def test_changed_once_then_merged(self):
        self.write({"a": 1})
        calls = []

        def once():
            if not calls:
                with open(self.path, "w") as f:
                    json.dump({"a": 2}, f)
            calls.append(1)
        res = profiles.apply(self.d, {"permissions": {"deny": ["mcp__x"]}},
                             _before_replace=once)
        self.assertTrue(res["ok"])
        self.assertEqual(self.read(), {"a": 2, "permissions": {"deny": ["mcp__x"]}})

    def test_refuses_bad_files(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        res = profiles.apply(self.d, {"permissions": {"deny": ["mcp__x"]}})
        self.assertFalse(res["ok"])
        self.assertIn("not valid JSON", res["message"])
        os.remove(self.path)
        real = os.path.join(self.fx.root, "elsewhere.json")
        with open(real, "w") as f:
            f.write("{}")
        os.symlink(real, self.path)
        res = profiles.apply(self.d, {"permissions": {"deny": ["mcp__x"]}})
        self.assertFalse(res["ok"])
        with open(real) as f:
            self.assertEqual(f.read(), "{}")
        self.write_type_error()

    def write_type_error(self):
        os.remove(self.path)
        self.write({"permissions": {"deny": "mcp__x"}})
        res = profiles.apply(self.d, {"permissions": {"deny": ["mcp__y"]}})
        self.assertFalse(res["ok"])
        self.assertIn("not a list", res["message"])


class TuiTest(RemoteBase):
    H = 34

    def app(self):
        """The remote-control session selected in SESSIONS, the right pane
        focused."""
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "remote", lambda it: it["remote"]["pid"] == PID)
        app.focus = "right"
        return app

    def select(self, app, item, w=110):
        goto_name(app, item, w)

    def test_choice_and_rows(self):
        # Round 4: a running remote-control session is listed in SESSIONS
        # (state "remote"); selecting it shows its own drill-down.
        app = self.app()
        it = app.current()
        self.assertEqual(it["kind"], "remote")
        left = tui.left_text(it, 24, self.home, True)
        self.assertTrue(left.rstrip().endswith("remote"), left)
        self.assertIn("started", left)
        self.assertNotIn("tokens", [t for t, _ in app.tools()])
        inv = app.inventory()[0]
        self.assertEqual(inv.mode, "remote")
        self.assertIn("Remote session", app.right_title(110))
        names = [n.name for _, n in tui.invmod.walk(inv.nodes)]
        self.assertIn("claude-code-remote", names)
        self.assertIn("Remote-control prompt", names)
        self.assertIn("claude-artifacts", names)

    def test_rebuild_with_new_inputs(self):
        # A second build of the same remote session (new inputs after a
        # refresh) once got the key of the first build as the previous
        # measurement: "'tuple' object has no attribute 'get'".
        app = self.app()
        it = app.current()
        loader = app.loader
        self.assertEqual(loader.inventory(self.cwd, remote_sess=it["remote"])[0].mode, "remote")
        loader.refresh()   # what the poll does when a watched file changes
        inv = loader.inventory(self.cwd, remote_sess=it["remote"])[0]
        self.assertEqual(inv.mode, "remote")

    def test_screens_80_120(self):
        app = self.app()
        out = os.environ.get("CCK_CAPTURE_DIR")
        self.select(app, "claude-code-remote")
        app.handle_key("enter")
        for w in (80, 120):
            rows = app.right_rows(app._layout(self.H, w)[1])
            self.assertNotIn("…", rows[0]["text"])   # the path row
            for i, r in enumerate(rows):
                if not r["sel"]:
                    continue
                app.right_sel = i
                lines = app.render(self.H, w)
                screen = "\n".join(lines)
                self.assertIsNone(UNK.search(screen), screen)
                self.no_secrets(screen)
                for line in lines:
                    self.assertEqual(tui.dwidth(line), w)
                panel = app.panel(app._layout(self.H, w)[1])
                self.assertLessEqual(len(panel), 3)
                if r["kind"] == "node":
                    # the remote rows are not cut at 80 columns
                    self.assertNotIn("…", r["text"], r["text"])
                    self.assertNotIn("…", " ".join(t for t, _ in panel), panel)
            if out:
                rw = app._layout(self.H, w)[1]
                with open(os.path.join(out, "remote-%d.txt" % w), "w") as f:
                    self.select(app, "claude-code-remote", rw)
                    f.write("\n".join(app.render(self.H, w)) + "\n")
                    for item in ("create_trigger", "list_sessions", "Remote-control prompt",
                                 "claude-artifacts"):
                        self.select(app, item, rw)
                        app.render(self.H, w)
                        f.write("\n--- panel of %s\n" % item + "\n".join(
                            t for t, _ in app.panel(rw)) + "\n")
                    app.focus = "left"
                    f.write("\n--- panel of the session\n" + "\n".join(
                        t for t, _ in app.panel(rw)) + "\n")
                    app.focus = "right"
                    self.select(app, "claude-code-remote", rw)
                    app.handle_key("e")
                    f.write("\n--- e page\n" + "\n".join(app.render(self.H, w)) + "\n")
                    app.overlay = None
                    app.handle_key("p")
                    f.write("\n--- p\n" + "\n".join(app.render(self.H, w)) + "\n")
                    app.handle_key("n")
                    app.status = ""

    def test_line_3_suggests(self):
        # Review 4 (lost): line 3 says what p could save, when nothing else
        # needs attention.
        app = self.app()
        inv = app.inventory()[0]
        self.assertIn("2 tools not pre-approved could save 9k (p)", inv.headline)
        self.assertTrue(inv.warn)

    def test_server_panel_suggests(self):
        app = self.app()
        self.select(app, "claude-code-remote")
        text = app.detail_text(110)
        self.assertIn("! 2 tools not pre-approved: deny them to save 9k tokens (p)", text)
        self.assertIn("p profile", app.keys_text(150))

    def test_p_then_y_writes_settings(self):
        app = self.app()
        self.select(app, "claude-code-remote")
        app.handle_key("p")
        title, lines = app.overlay
        text = flat(lines)
        self.assertEqual(title, "profile remote-control")
        self.assertIn("add    permissions.deny: mcp__claude-code-remote__create_trigger", text)
        self.assertIn("auto-compact", text)
        self.assertIn("claude remote-control --settings", text)
        with open(os.path.join(self.cwd, ".claude", "settings.local.json")) as f:
            before = f.read()
        app.handle_key("y")
        self.changed()
        with open(os.path.join(self.cwd, ".claude", "settings.local.json")) as f:
            data = json.load(f)
        self.assertEqual(data["permissions"]["deny"][-2:], [
            "mcp__claude-code-remote__create_trigger",
            "mcp__claude-code-remote__update_environment"])
        for k, v in json.loads(before).items():
            if k != "permissions":
                self.assertEqual(data[k], v)
        self.assertIn("written", app.status)
        self.assertTrue(os.path.exists(profiles.profile_path("remote-control")))
        self.assertTrue(os.listdir(mcpswitch.backup_dir()))

    def test_p_over_a_different_profile_warns_and_backs_up(self):
        # Review round 3: a saved profile of the same name is replaced only
        # after the overlay said so, and a copy of it is kept.
        profiles.save("remote-control", {"permissions": {"deny": ["mcp__mine"]}})
        app = self.app()
        self.select(app, "claude-code-remote")
        app.handle_key("p")
        text = flat(app.overlay[1])
        self.assertIn("A different profile remote-control is saved already", text)
        self.assertTrue(app.slow_key("c"))
        self.assertTrue(app.slow_key("y"))
        self.assertFalse(app.slow_key("n"))
        app.handle_key("c")
        self.changed()
        text = flat(app.overlay[1])
        self.assertIn("It replaced a different profile remote-control", text)
        backups = os.listdir(mcpswitch.backup_dir())
        self.assertEqual(len(backups), 1)
        with open(os.path.join(mcpswitch.backup_dir(), backups[0])) as f:
            self.assertEqual(json.load(f), {"permissions": {"deny": ["mcp__mine"]}})

    def test_p_then_other_key_changes_nothing(self):
        app = self.app()
        self.select(app, "claude-code-remote")
        app.handle_key("p")
        app.handle_key("n")
        self.assertEqual(app.status, "nothing changed")
        self.assertFalse(os.path.exists(profiles.profile_path("remote-control")))

    def test_p_then_c_shows_command(self):
        app = self.app()
        self.select(app, "claude-code-remote")
        app.handle_key("p")
        app.handle_key("c")
        self.changed()
        text = flat(app.overlay[1])
        self.assertIn("claude remote-control --settings "
                      "~/.config/cck/profiles/remote-control.json", text)
        self.assertIn("lose the auto-compact and auto mode", text)

    def test_artifacts_deny_only_with_warning(self):
        app = self.app()
        self.select(app, "claude-artifacts")
        self.assertIn("cannot be measured", app.detail_text(110))
        app.handle_key("p")
        title, lines = app.overlay
        self.assertEqual(title, "profile no-artifacts")
        text = flat(lines)
        self.assertIn("mcp__claude-artifacts", text)
        self.assertIn("can no longer publish artifacts", text)
        app.handle_key("x")

    def test_e_page_lists_report(self):
        app = self.app()
        self.select(app, "claude-code-remote")
        app.handle_key("e")
        text = flat(app.overlay[1])
        for item in remote.REPORT_TO_CLAUDE_CODE:
            self.assertIn(item, text)
        self.assertIn("never changes the files under ~/.claude/bridge-spawn", text)
        self.no_secrets(text)
        app.overlay = None
        app.focus = "left"
        app.handle_key("e")
        self.assertIn(remote.REPORT_TO_CLAUDE_CODE[0], flat(app.overlay[1]))

    def test_ended_session_falls_back(self):
        app = self.app()
        self.end_session()
        app.loader.reset()
        app.load()
        self.assertFalse([it for it in app.items if it["kind"] == "remote"])
        self.assertIsNot(app.current(), None)


BRIDGE = 4000
BRIDGE_ARGV = ["claude", "remote-control", "--name", "cck", "--spawn", "worktree"]


class BridgeTest(RemoteBase):
    """Which claude remote-control started each session (/proc parents)."""

    def second(self, pid, ppid):
        bdir = self.fx.path(".claude", "bridge-spawn", "1b2c3d4e-1111-4222-8333-444455556677-cd")
        os.makedirs(bdir, exist_ok=True)
        mcp = os.path.join(bdir, "mcp.json")
        with open(self.mcp) as a, open(mcp, "w") as b:
            b.write(a.read())
        self.add_proc(pid, [self.fx.claude_bin, "--mcp-config", mcp], ppid=ppid)
        self.changed()

    def test_parent_and_siblings(self):
        self.add_proc(BRIDGE, BRIDGE_ARGV)
        self.add_proc(PID, self.argv(PID), ppid=BRIDGE)
        # the second one through a bg-pty-host wrapper
        self.add_proc(4601, ["claude", "bg-pty-host", "--"], ppid=BRIDGE)
        self.second(4600, 4601)
        found = {x["pid"]: x for x in remote.find_sessions()}
        self.assertEqual(set(found), {PID, 4600})
        for x in found.values():
            self.assertEqual(x["bridge"], {"pid": BRIDGE, "name": "cck"})
            self.assertEqual(x["siblings"], 2)
        self.assertEqual(remote.bridge_words(found[PID]),
                         "started by remote-control cck (2 sessions)")
        self.assertEqual(remote.bridge_words(found[PID], short=True), "remote-control cck")
        self.assertEqual(remote.public(found[PID])["bridge"]["name"], "cck")

    def test_unknown_parent(self):
        sess = self.sess()   # no stat file: the parent is not known
        self.assertIsNone(sess["bridge"])
        self.assertEqual(sess["siblings"], 0)
        self.assertIsNone(remote.bridge_words(sess))
        self.add_proc(4700, ["claude", "remote-control"])   # no --name: its pid
        self.add_proc(PID, self.argv(PID), ppid=4700)
        self.assertEqual(remote.bridge_words(self.sess()), "started by remote-control pid 4700")

    def test_other_parent_is_not_a_bridge(self):
        self.add_proc(4800, ["/bin/bash"], ppid=1)
        self.add_proc(PID, self.argv(PID), ppid=4800)
        self.assertIsNone(self.sess()["bridge"])


class GoneFolderTest(RemoteBase):
    """remote-control removed the session's bridge-spawn folder while the
    session still runs: its start time comes from /proc, and cck says why
    it cannot read or measure it."""

    def setUp(self):
        super().setUp()
        hz = os.sysconf("SC_CLK_TCK")
        boot = 1790000000
        with open(os.path.join(self.proc, "stat"), "w") as f:
            f.write("cpu  1 2 3\nbtime %d\nprocesses 9\n" % boot)
        fields = ["S"] + ["0"] * 18 + [str(3600 * hz)]   # fields 3..22: starttime 1 h
        with open(os.path.join(self.proc, str(PID), "stat"), "w") as f:
            f.write("%d (claude) %s\n" % (PID, " ".join(fields)))
        self.want = datetime.datetime.fromtimestamp(boot + 3600).strftime(
            "%Y-%m-%dT%H:%M:%S")
        __import__("shutil").rmtree(self.bdir)
        self.changed()

    def test_started_from_proc_and_why(self):
        sess = self.sess()
        self.assertEqual(sess["started"], self.want)
        self.assertIn("is gone", sess["mcp"]["error"])
        why = remote.measure(sess)["why"]
        self.assertIn("bridge-spawn folder", why)
        self.assertEqual(self.calls, [])          # no /context run without the files

    def test_start_time_unknown_without_proc_stat(self):
        os.remove(os.path.join(self.proc, "stat"))
        self.assertIsNone(self.sess()["started"])


class MergedTest(RemoteBase):
    """remote-control started a session the session list has (the same
    pid): one line in SESSIONS, "r" before its state, and the session's
    own view with the rows remote-control adds."""
    H = 34

    def setUp(self):
        super().setUp()
        self.end_session()
        self.cwd = self.home
        self.add_proc(BRIDGE, BRIDGE_ARGV)
        self.add_proc(4242, [self.fx.claude_bin, "--mcp-config", self.mcp,
                             "--append-system-prompt-file", self.prompt,
                             "--allowedTools=" + ",".join(
                                 "mcp__claude-code-remote__" + t for t in ALLOWED)],
                      cwd=self.home, ppid=BRIDGE)
        self.changed()

    def app(self):
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        return app

    def test_one_line_with_r(self):
        app = self.app()
        self.assertFalse([it for it in app.items if it["kind"] == "remote"])
        it = app.current()
        self.assertEqual(it["remote"]["pid"], 4242)
        line = tui.left_text(it, 32, self.home, True)
        self.assertRegex(line, r" r (! )?busy$")
        panel = " ".join(t for t, _ in app.panel(110))
        self.assertIn("started by remote-control cck", panel)
        other = [x for x in app.items if x["kind"] == "session" and x is not it]
        self.assertTrue(other)
        self.assertFalse([x for x in other if x.get("remote")])

    def test_session_view_with_remote_rows(self):
        app = self.app()
        self.assertIn("Remote-control session", app.right_title(110))
        inv = app.inventory()[0]
        self.assertEqual(inv.mode, "session")
        groups = {n.group: n for n in inv.nodes}
        self.assertIn("conversation", groups)        # still the session's own view
        mcp = [n.name for n in groups["mcp"].children]
        self.assertIn("claude-code-remote", mcp)
        self.assertIn("claude-artifacts", mcp)
        self.assertIn("Remote-control prompt", [n.name for n in groups["system"].children])
        self.assertIn("the session's own numbers", " ".join(inv.notes))
        srv = next(n for n in groups["mcp"].children if n.name == "claude-code-remote")
        self.assertEqual({k.name for k in srv.children}, set(TOOLS))

    def test_p_on_claude_code_remote(self):
        app = self.app()
        app.focus = "right"
        goto_name(app, "claude-code-remote", 110)
        app.handle_key("p")
        self.assertIsNotNone(app.overlay)
        self.assertTrue(app.overlay[0].startswith("profile "), app.overlay[0])
        self.assertIn("mcp__claude-code-remote__create_trigger", flat(app.overlay[1]))
        app.handle_key("x")


class CliTest(RemoteBase):
    def test_remote_text_and_json(self):
        code, out = run(["remote"])
        self.assertEqual(code, 0)
        self.assertIn("not measured yet", out)
        self.assertEqual(self.calls, [])          # no --measure: nothing run
        code, out = run(["remote", "--measure"])
        self.assertIn("create_trigger", out)
        self.assertIn("not pre-approved", out)
        self.assertIn("cck profile suggest", out)
        self.assertIn("To report to Claude Code", out)
        self.no_secrets(out)
        code, out = run(["remote", "--json"])
        data = json.loads(out)
        self.assertEqual(data["sessions"][0]["measurement"]["append_tokens"], 2000)
        self.no_secrets(out)
        self.assertIsNone(UNK.search(out))

    def test_profile_suggest_and_apply(self):
        remote.measure(self.sess())
        code, out = run(["profile", "suggest", "--dir", self.cwd, "--save", "lean"])
        self.assertEqual(code, 0)
        self.assertIn("create_trigger", out)
        self.changed()
        real = sys.stdin
        self.addCleanup(setattr, sys, "stdin", real)
        sys.stdin = io.StringIO("n\n")
        code, out = run(["profile", "apply", "lean", "--dir", self.cwd])
        self.assertEqual(code, 1)
        self.assertIn("nothing changed", out)
        sys.stdin = io.StringIO("y\n")
        code, out = run(["profile", "apply", "lean", "--dir", self.cwd])
        self.assertEqual(code, 0, out)
        self.assertIn("written", out)
        self.changed()
        code, out = run(["profile", "command", "lean"])
        self.assertIn("claude remote-control --settings", out)
        self.assertIn("auto-compact", out)

    def test_remote_prints_odd_folder_safely(self):
        # Review round 3: the folder comes from /proc; it is printed without
        # control characters and quoted inside the suggested command.
        d = os.path.join(self.fx.root, "my dir;$(x)\x1b[31m")
        os.mkdir(d)
        with open(os.path.join(self.proc, str(PID), "cmdline"), "rb") as f:
            argv = f.read().decode().split("\0")[:-1]
        self.add_proc(PID, argv, cwd=d)
        os.remove(os.path.join(self.proc, str(WRAPPER), "cmdline"))
        remote.measure(self.sess())
        code, out = run(["remote"])
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", out)
        self.assertIn("--dir " + tui.clean(shlex.quote(d)) + " --save", out)

    def test_profile_command_quotes_the_path(self):
        real = profiles.profiles_dir
        self.addCleanup(setattr, profiles, "profiles_dir", real)
        profiles.profiles_dir = lambda: "/home/a b/.config/cck/profiles"
        self.assertEqual(profiles.command_line("lean"), "claude remote-control --settings "
                         "'/home/a b/.config/cck/profiles/lean.json'")
        self.assertEqual(profiles.command_line("lean", "/home/a b"), "claude remote-control "
                         "--settings ~/.config/cck/profiles/lean.json")
        self.assertEqual(profiles.command_line("lean", "/home/x"), "claude remote-control "
                         "--settings '/home/a b/.config/cck/profiles/lean.json'")

    def test_profile_suggest_save_over_other_says_so(self):
        remote.measure(self.sess())
        profiles.save("lean", {"permissions": {"deny": ["mcp__other"]}})
        code, out = run(["profile", "suggest", "--dir", self.cwd, "--save", "lean"])
        self.assertEqual(code, 0)
        self.assertIn("replaced the old profile lean (backup: ", out)
        self.changed()

    def test_profile_errors(self):
        code, _ = run(["profile", "show", "missing"])
        self.assertEqual(code, 1)
        code, _ = run(["profile", "suggest", "--dir", self.fx.projects["runner"]])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
