"""R restarts cck; the keys line says R once cck's own files changed."""
import dataclasses
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpers import Base, select_item

from cck import remote, resolve, tui
from cck.model import UNKNOWN

NONE = {"+": 0, "-": 0, "?": 0}

W = 120


class RestartTest(Base):
    def test_R_quits_for_a_restart(self):
        app = tui.App(self.server)
        self.assertIn("R restart", app.keys_text(W))
        self.assertNotIn("cck updated", app.keys_text(W))
        app.handle_key("R")
        self.assertTrue(app.done)
        self.assertTrue(app.restart)

    def test_changed_code_is_said(self):
        app = tui.App(self.server)
        app.poll(now=0)
        self.assertFalse(app.code_changed)
        newer = dict(app._code, **{"tui.py": -1})
        with mock.patch.object(tui, "code_stamp", return_value=newer):
            app.poll(now=1e6)
        self.assertTrue(app.code_changed)
        self.assertIn("R restarts it", app.status)
        self.assertTrue(app.keys_text(W).lstrip("│ ").startswith("R restart: cck updated"))

    def test_restart_argv(self):
        argv = tui.restart_argv("/x/y")
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(argv[1].endswith(os.path.join("cck", "__main__.py")))
        # it runs from a folder that has another cck in it
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "cck"))
            with open(os.path.join(d, "cck", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("raise SystemExit('the wrong cck')")
            r = subprocess.run(argv[:2] + ["--help"], cwd=d, check=False,
                               capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("usage: cck", r.stdout)
        self.assertEqual(argv[2:], ["--dir", "/x/y"])
        self.assertEqual(tui.restart_argv(None)[2:], [])


if __name__ == "__main__":
    unittest.main()


PLAN = {"pid": 900, "argv": ["claude", "remote-control", "--name", "a b"], "cwd": "/w/a",
        "pane": "%3", "shell": 800}


class SessionRestartTest(Base):
    def app_on_session(self, state="idle"):
        app = tui.App(self.server)
        app.poll(now=0)
        select_item(app, "session", lambda it: True)
        s = app.current()["session"]
        s.state, s.pid = state, 901
        return app

    def test_keys_line_and_cannot(self):
        app = self.app_on_session()
        self.assertIn("R restart session", app.keys_text(W))
        with mock.patch.object(remote, "restart_plan", return_value="not remote-control"):
            app.handle_key("R")
        self.assertFalse(app.done)
        self.assertIn("cannot restart", app.status)
        long = "cd '/w/my dir' && claude --permission-mode auto --model opus --resume " + "a" * 36
        with mock.patch.object(remote, "restart_plan", return_value=remote.NOT_IN_TMUX), \
                mock.patch.object(remote, "manual_command", return_value=long):
            app.handle_key("R")
        self.assertIn("does not run in tmux", " ".join(app.overlay[1]))
        self.assertIsNone(app.session_restart_plan)   # nothing to say y to
        # the command is never wrapped: whole on one line when it fits, else where to get it
        app.overlay_top = 0
        wide = [ln.strip("│ ").rstrip() for ln in app.render(30, 200)]
        self.assertIn(long, wide)
        narrow = " ".join(ln.strip("│ ") for ln in app.render(30, tui.MIN_W))
        self.assertNotIn("cd '/w/my", narrow)
        self.assertIn("cck restart --dry-run prints it", " ".join(narrow.split()))
        # under a supervisor (not one of the by-hand reasons): no command
        app.overlay = None
        with mock.patch.object(remote, "restart_plan", return_value="not started from a shell"), \
                mock.patch.object(remote, "manual_command", return_value=long):
            app.handle_key("R")
        self.assertIsNone(app.overlay)

    def test_busy_waits(self):
        app = self.app_on_session("busy")
        with mock.patch.object(remote, "restart_plan", return_value=PLAN), \
                mock.patch.object(remote, "bridge_of", return_value={"pid": 900}):
            app.handle_key("R")
        self.assertIsNone(app.overlay)
        self.assertIn("once it is idle", app.status)

    def test_unsent_text_is_not_lost(self):
        app = self.app_on_session()
        self.box.return_value = remote.BOX_TEXT
        plan = dict(PLAN, pid=901, kind="claude")
        with mock.patch.object(remote, "restart_plan", return_value=plan), \
                mock.patch.object(remote, "bridge_of", return_value=None):
            app.handle_key("R")
        self.assertIsNone(app.overlay)
        self.assertIn("unsent text in its input box; not restarted", app.status)
        # typed between the question and y
        self.box.return_value = remote.BOX_EMPTY
        with mock.patch.object(remote, "restart_plan", return_value=plan), \
                mock.patch.object(remote, "bridge_of", return_value=None):
            app.handle_key("R")
            self.box.return_value = remote.BOX_TEXT
            with mock.patch.object(remote, "restart", return_value=None) as run:
                app.handle_key("y")
        run.assert_not_called()
        self.assertIn("unsent text in its input box now: not restarted", app.status)

    def test_y_restarts(self):
        app = self.app_on_session()
        with mock.patch.object(remote, "restart_plan", return_value=PLAN), \
                mock.patch.object(remote, "bridge_of",
                                  side_effect=lambda pid: {"pid": 900} if pid == 901 else None):
            app.handle_key("R")
        self.assertIn("tmux pane %3", " ".join(app.overlay[1]))
        with mock.patch.object(remote, "restart", return_value=None) as run:
            app.handle_key("y")
        self.assertEqual(run.call_args[0][0]["pid"], 900)
        self.assertIn("restarted", app.status)
        self.assertFalse(app.done)


class UpdateShownTest(Base):
    """Where a restart switches Claude Code, the downloaded version it switches to is shown."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(
            resolve, "version_behind", lambda v: "2.1.346" if v == "2.1.345" else None))

    def test_confirmation(self):
        for version, shown in (("2.1.345", True), ("2.1.346", False)):
            app = SessionRestartTest.app_on_session(self)
            app.current()["session"].version = version
            with mock.patch.object(remote, "restart_plan", return_value=PLAN), \
                    mock.patch.object(remote, "bridge_of", return_value=None):
                app.handle_key("R")
            self.assertEqual("Claude Code 2.1.345 → 2.1.346" in app.overlay[1], shown)

    def test_title(self):
        def title(version, width):
            return tui.inv_title("session", "n", "~/some/long/folder", width, "/ search", version)
        self.assertIn("~/some/long/folder · Claude Code 2.1.345 → 2.1.346", title("2.1.345", 90))
        narrow = title("2.1.345", 60)      # the folder goes first
        self.assertIn("n · Claude Code 2.1.345 → 2.1.346", narrow)
        self.assertNotIn("folder", narrow)
        self.assertIn("folder · Claude Code 2.1.346 ", title("2.1.346", 90))
        self.assertNotIn("→", title("2.1.346", 90))


class RestartAllTest(Base):
    """A restarts every idle session a restart would change (the ! ones), after y."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(
            resolve, "version_behind", lambda v: "2.1.347" if v == "2.1.346" else None))
        self.app = tui.App(self.server)
        self.app.poll(now=0)
        self.ss = self.app.sessions
        self.assertGreaterEqual(len(self.ss), 2)
        self.assertIsNotNone(self.app.details)
        for i, s in enumerate(self.ss):
            s.state, s.pid, s.version = "idle", 901 + i, "2.1.347"
            s.pending, s.pending_agents, s.mcp_restart = dict(NONE), None, None

    def plans(self, s):
        return dict(PLAN, pid=1000 + s.pid)

    def press_A(self, bridge=None):
        by_pid = {s.pid: s for s in self.ss}
        with mock.patch.object(remote, "restart_plan",
                               side_effect=lambda pid, *a: self.plans(by_pid[pid])), \
                mock.patch.object(remote, "bridge_of", side_effect=bridge or (lambda p: None)):
            self.app.handle_key("A")

    def test_no_session_needs_it(self):
        self.assertNotIn("A restart all", self.app.keys_text(W))
        self.press_A()
        self.assertIsNone(self.app.overlay)
        self.assertEqual("no session needs a restart", self.app.status)
        self.ss[0].pending = UNKNOWN
        self.press_A()
        self.assertEqual("no session needs a restart (still checking 1)", self.app.status)

    def test_every_reason_listed_and_checking_named(self):
        a, b = self.ss[0], self.ss[1]
        a.pending = dict(NONE, **{"+": 2})
        a.mcp_restart, a.version = ["github"], "2.1.346"
        b.pending = UNKNOWN
        self.assertIn("A restart all !", self.app.keys_text(W))
        self.press_A()
        text = "\n".join(self.app.overlay[1])
        self.assertIn("Restart 1 session?", text)
        self.assertRegex(text, re.escape(resolve.session_display(a))
                         + r" +adds 2 skills · drops 1 MCP server · 2\.1\.346 → 2\.1\.347\n")
        self.assertIn("Still checking: " + resolve.session_display(b), text)
        with mock.patch.object(remote, "restart", return_value=None) as run:
            self.app.handle_key("y")
        self.assertEqual([x[0][0]["pid"] for x in run.call_args_list], [1000 + a.pid])

    def test_old_plugin_copy_alone(self):
        a = self.ss[0]
        for s in self.ss:
            s.plugin_restart = []
        self.assertFalse(tui.session_attention(a))
        a.plugin_restart = ["lean-dev-flow 1.20.1 → 1.23.0"]
        self.assertTrue(tui.session_attention(a))
        panel = " ".join(t for t, _ in tui.session_panel(a, None, self.home, 200))
        self.assertIn("restart loads the installed plugin: lean-dev-flow 1.20.1 → 1.23.0",
                      panel)
        self.press_A()
        text = "\n".join(self.app.overlay[1])
        self.assertRegex(text, re.escape(resolve.session_display(a))
                         + r" +lean-dev-flow 1\.20\.1 → 1\.23\.0\n")
        self.app.overlay = None
        self.app.details = None   # loading: an old value is not a reason yet
        self.press_A()
        self.assertIn("still checking", self.app.status)

    def test_held_sessions_named(self):
        a = self.ss[0]
        a.version = "2.1.346"
        self.box.return_value = remote.BOX_TEXT
        self.press_A()
        self.assertIsNone(self.app.overlay)
        self.assertIn("would lose work: %s (unsent text in its input box)"
                      % resolve.session_display(a), self.app.status)

    def test_refreshed_list_keeps_A_with_the_last_diffs(self):
        """A new session list arrives before its diffs: the ! stays, and so does A."""
        a = self.ss[0]
        a.pending = dict(NONE, **{"+": 1})
        a.mcp_restart = ["github"]
        self.app.sessions = [dataclasses.replace(x, pending=UNKNOWN, pending_agents=None,
                                                 mcp_restart=None, plugin_restart=None)
                             for x in self.ss]
        self.assertTrue(tui.left_items([], tui._with_stale_diffs(
            self.app.sessions, self.app.details), "/h")[-len(self.ss)]["attention"])
        self.assertIn("A restart all !", self.app.keys_text(W))
        self.press_A()
        text = "\n".join(self.app.overlay[1])
        self.assertIn("Restart 1 session?", text)
        self.assertRegex(text, re.escape(resolve.session_display(a))
                         + r" +adds 1 skill · drops 1 MCP server\n")
        with mock.patch.object(remote, "restart", return_value=None) as run:
            self.app.handle_key("y")
        self.assertEqual([c[0][0]["pid"] for c in run.call_args_list], [1000 + a.pid])

    def test_while_loading_only_the_version_counts(self):
        self.ss[0].pending = dict(NONE, **{"+": 2})
        self.app.details = None
        self.press_A()
        self.assertIn("still checking", self.app.status)

    def test_lists_old_skips_busy_and_y_restarts(self):
        a, b = self.ss[0], self.ss[1]
        a.version = b.version = "2.1.346"
        b.state = "busy"
        self.assertIn("A restart all !", self.app.keys_text(W))
        self.press_A()
        text = "\n".join(self.app.overlay[1])
        self.assertIn("Restart 1 session?", text)
        self.assertIn("2.1.346 → 2.1.347", text)
        self.assertIn("Skipped, busy: " + resolve.session_display(b), text)
        with mock.patch.object(remote, "restart", return_value=None) as run:
            self.app.handle_key("y")
        self.assertEqual([c[0][0]["pid"] for c in run.call_args_list], [1000 + a.pid])
        self.assertIn("restarted", self.app.status)

    def test_cancel(self):
        self.ss[0].version = "2.1.346"
        self.press_A()
        with mock.patch.object(remote, "restart") as run:
            self.app.handle_key("n")
        run.assert_not_called()
        self.assertEqual(self.app.status, "nothing changed")

    def test_same_remote_control_once_and_busy_skips_the_group(self):
        a, b = self.ss[0], self.ss[1]
        a.version = "2.1.346"
        self.plans = lambda s: PLAN   # both under remote-control 900
        bridge = lambda p: {"pid": 900} if p in (a.pid, b.pid) else None
        self.press_A(bridge)
        text = "\n".join(self.app.overlay[1])
        self.assertIn("+ %s (same remote-control)" % resolve.session_display(b), text)
        self.app.handle_key("n")
        b.version = "2.1.346"   # both old: still one restart
        self.press_A(bridge)
        self.assertIn("Restart 2 sessions?", self.app.overlay[1])
        with mock.patch.object(remote, "restart", return_value=None) as run:
            self.app.handle_key("y")
        self.assertEqual(run.call_count, 1)
        b.state = "busy"
        self.press_A(bridge)
        self.assertIsNone(self.app.overlay)
        self.assertIn("busy: %s (busy)" % resolve.session_display(b), self.app.status)

    def test_busy_by_the_time_of_y_is_not_restarted(self):
        a, b = self.ss[0], self.ss[1]
        a.version = b.version = "2.1.346"
        self.press_A()
        b.state = "busy"
        with mock.patch.object(remote, "restart", return_value=None) as run:
            self.app.handle_key("y")
        self.assertEqual([c[0][0]["pid"] for c in run.call_args_list], [1000 + a.pid])
        self.assertIn("%s is busy now: not restarted" % resolve.session_display(b),
                      self.app.status)

    def test_only_in_the_left_pane(self):
        self.ss[0].version = "2.1.346"
        self.app.focus = "right"
        self.press_A()
        self.assertIsNone(self.app.overlay)

    def test_failure_is_said(self):
        a, b = self.ss[0], self.ss[1]
        a.version = b.version = "2.1.346"
        self.press_A()
        with mock.patch.object(remote, "restart",
                               side_effect=lambda pl: "tmux is gone"
                               if pl["pid"] == 1000 + b.pid else None):
            self.app.handle_key("y")
        done, _, failed = self.app.status.partition("; ")
        self.assertEqual(done, "restarted %s: back in a few seconds" % resolve.session_display(a))
        self.assertEqual(failed, "%s: tmux is gone" % resolve.session_display(b))


class RemoteRestartTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.proc = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(remote, "PROC_DIR", self.proc))
        os.makedirs(os.path.join(self.proc, "800"))
        self.sent = []
        self.enterContext(mock.patch.object(
            remote, "_tmux", side_effect=lambda *a: self.sent.append(a) or ""))

    def test_restart_runs_the_command_again(self):
        os.symlink("/elsewhere", os.path.join(self.proc, "800", "cwd"))
        self.assertIsNone(remote.restart(PLAN, wait=1))
        self.assertEqual(self.sent[0], ("send-keys", "-t", "%3", "C-c"))
        self.assertEqual(self.sent[1][-1],
                         "cd /w/a && claude remote-control --name 'a b'")
        self.assertEqual(self.sent[2][-1], "Enter")

    def test_no_start_while_it_still_runs(self):
        os.makedirs(os.path.join(self.proc, "900"))
        self.assertIn("did not stop", remote.restart(PLAN, wait=0.3))
        self.assertEqual(len(self.sent), 1)

    def test_plan_needs_tmux(self):
        with mock.patch.object(remote, "bridge_of", return_value={"pid": 900}):
            self.assertIn("tmux", remote.restart_plan(1, None))
        with mock.patch.object(remote, "bridge_of", return_value=None):
            self.assertIn("tmux", remote.restart_plan(1, None, SID))
            self.assertIn("conversation id", remote.restart_plan(1, "0:@0.%0", None))

    def write_proc(self, pid, ppid, argv, cwd="/w/a"):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "stat"), "w") as f:
            f.write("%d (claude) S %d 1 1 0" % (pid, ppid))
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(b"\0".join(a.encode() for a in argv) + b"\0")
        os.symlink(cwd, os.path.join(d, "cwd"))

    def test_claude_typed_in_a_pane_resumes(self):
        self.write_proc(950, 800, ["claude", "--model", "opus", "-c", "fix the bug"])
        with mock.patch.object(remote, "bridge_of", return_value=None), \
                mock.patch.object(remote, "_tmux", return_value="800"), \
                mock.patch.object(remote, "claude_options", return_value=OPTS), \
                mock.patch.object(remote.sources, "transcript_path", return_value="/t.jsonl"):
            plan = remote.restart_plan(950, "0:@3.%4", SID)
        self.assertEqual(plan["kind"], "claude")
        self.assertEqual(plan["argv"], ["claude", "--model", "opus", "--resume", SID])
        # not a claude typed into the pane's shell
        with mock.patch.object(remote, "bridge_of", return_value=None), \
                mock.patch.object(remote, "_tmux", return_value="801"), \
                mock.patch.object(remote, "claude_options", return_value=OPTS):
            self.assertIn("not the command", remote.restart_plan(950, "0:@3.%4", SID))

    def test_claude_exits_on_two_ctrl_c(self):
        plan = dict(PLAN, pid=960, kind="claude", argv=["claude", "--resume", SID])
        self.assertIsNone(remote.restart(plan, wait=1))
        self.assertEqual(self.sent[:2], [("send-keys", "-t", "%3", "C-c")] * 2)
        self.assertEqual(self.sent[2][-1], "cd /w/a && claude --resume " + SID)


SID = "a13b440b-e066-476c-996a-336b22a380bd"
OPTS = remote.parse_help_options("""Options:
  -c, --continue                        Continue the most recent conversation
  -r, --resume [value]                  Resume a conversation by session ID
  --add-dir <directories...>            More directories
  --model <model>                       Model for the current session. U
  --verbose                             Override verbose mode
                                        --resume <session-id>, continues that
""")


class ResumeArgvTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(OPTS, {"-c": "flag", "--continue": "flag", "-r": "optional",
                                "--resume": "optional", "--add-dir": "many",
                                "--model": "one", "--verbose": "flag"})

    def test_keeps_options_drops_prompt_and_picking(self):
        argv = ["claude", "--model", "opus", "-r", "old", "--add-dir", "a", "b",
                "--verbose", "hello there", "--model=x"]
        self.assertEqual(remote.resume_argv(argv, SID, OPTS),
                         ["claude", "--model", "opus", "--add-dir", "a", "b", "--verbose",
                          "--model=x", "--resume", SID])

    def test_unknown_option(self):
        self.assertIn("--weird", remote.resume_argv(["claude", "--weird"], SID, OPTS))


class GoToPaneTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.reply = "$1 @4"
        self.enterContext(mock.patch.object(
            remote, "_tmux",
            side_effect=lambda *a: self.sent.append(a) or (
                self.reply if a[0] == "display-message" else "")))

    def test_goes_to_session_window_and_pane(self):
        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-1/default,1,0"}):
            self.assertIsNone(remote.go_to_pane("work:@4.%7"))
        self.assertEqual(self.sent[1:], [("switch-client", "-t", "$1"),
                                         ("select-window", "-t", "@4"),
                                         ("select-pane", "-t", "%7")])

    def test_cannot(self):
        with mock.patch.dict(os.environ, {"TMUX": "x"}):
            self.assertIn("does not run in tmux", remote.go_to_pane(None))
            self.reply = None
            self.assertIn("no longer exists", remote.go_to_pane("0:@0.%0"))
        self.assertFalse([a for a in self.sent if a[0] != "display-message"])

    def test_outside_tmux_attaches(self):
        self.reply = "$1 @4"
        with mock.patch.dict(os.environ, {}, clear=True):
            argv = remote.go_to_pane("work:@4.%7")
        self.assertEqual(argv[:4], ["tmux", "attach-session", "-t", "$1"])
        self.assertIn("goes back to cck", argv[-1])
        sent = [a for a in self.sent if a[0] not in ("display-message", "show-options")]
        self.assertEqual(sent, [("select-window", "-t", "@4"), ("select-pane", "-t", "%7")])


class TKeyTest(Base):
    def test_t_goes_or_explains(self):
        app = tui.App(self.server)
        app.poll(now=0)
        select_item(app, "session", lambda it: True)
        with mock.patch.object(remote, "go_to_pane", return_value=None):
            app.handle_key("t")
        self.assertIsNone(app.overlay)
        self.assertIn("went to tmux pane", app.status)
        with mock.patch.object(remote, "go_to_pane", return_value=["tmux", "attach-session"]):
            app.handle_key("t")
        self.assertEqual(app.foreground, ["tmux", "attach-session"])   # run() runs it
        self.assertIsNone(app.overlay)
        app.foreground = None
        with mock.patch.object(remote, "go_to_pane", return_value="it does not run in tmux"):
            app.handle_key("t")
        self.assertIn("it does not run in tmux", " ".join(app.overlay[1]))
