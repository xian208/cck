"""Restarting sessions outside tmux: a claude run by cck claude (the wrapper restarts it
in its own terminal on SIGUSR1) and a remote-control started from a shell (moved to a
new tmux session, which is made before anything is stopped)."""
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cck import remote, restarts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SID = "a13b440b-e066-476c-996a-336b22a380bd"
OPTS = remote.parse_help_options("""Options:
  -r, --resume [value]                  Resume a conversation by session ID
  --model <model>                       Model for the current session
""")


class FakeProc(unittest.TestCase):
    def setUp(self):
        self.proc = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(remote, "PROC_DIR", self.proc))
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"HOME": self.home}))

    def write_proc(self, pid, ppid, argv, cwd="/w/a", env=None, pgrp=None, tty=34816,
                   tpgid=None):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d, exist_ok=True)
        pgrp = pid if pgrp is None else pgrp
        with open(os.path.join(d, "stat"), "w") as f:
            f.write("%d (claude) S %d %d %d %d %d" % (
                pid, ppid, pgrp, pgrp, tty, pgrp if tpgid is None else tpgid))
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(b"\0".join(a.encode() for a in argv) + b"\0")
        with open(os.path.join(d, "environ"), "wb") as f:
            f.write(b"\0".join(("%s=%s" % kv).encode() for kv in (env or {}).items()) + b"\0")
        os.symlink(cwd, os.path.join(d, "cwd"))
        os.makedirs(os.path.join(d, "fd"))
        os.symlink("/dev/pts/7", os.path.join(d, "fd", "0"))

    def gone(self, pid):
        import shutil
        shutil.rmtree(os.path.join(self.proc, str(pid)), ignore_errors=True)


class WrapperPlanTest(FakeProc):
    def test_claude_under_cck_claude_restarts_through_it(self):
        self.write_proc(700, 1, ["python3"])
        self.write_proc(950, 700, ["claude", "--model", "opus", "fix it"],
                        env={"CCK_WRAPPER": "700"})
        with mock.patch.object(remote, "claude_options", return_value=OPTS), \
                mock.patch.object(remote.sources, "transcript_path", return_value="/t.jsonl"):
            plan = remote.restart_plan(950, None, SID)
        self.assertEqual(plan["via"], "wrapper")
        self.assertEqual(plan["wrapper"], 700)
        self.assertEqual(plan["argv"], ["claude", "--model", "opus", "--resume", SID])

    def test_conversation_without_transcript_starts_again_without_resume(self):
        self.write_proc(700, 1, ["python3"])
        self.write_proc(950, 700, ["claude", "--model", "opus"], env={"CCK_WRAPPER": "700"})
        with mock.patch.object(remote, "claude_options", return_value=OPTS), \
                mock.patch.object(remote.sources, "transcript_path", return_value=None):
            plan = remote.restart_plan(950, None, SID)
        self.assertEqual(plan["argv"], ["claude", "--model", "opus"])

    def test_manual_command_for_a_claude_outside_tmux(self):
        self.write_proc(950, 800, ["claude", "--model", "opus", "fix it"], cwd="/w/my dir")
        with mock.patch.object(remote, "claude_options", return_value=OPTS), \
                mock.patch.object(remote.sources, "transcript_path", return_value="/t.jsonl"):
            self.assertEqual(remote.manual_command(950, SID),
                             "cd '/w/my dir' && claude --model opus --resume " + SID)
        self.assertIsNone(remote.manual_command(951, SID))   # gone

    def test_manual_command_for_a_remote_control(self):
        self.write_proc(900, 1, ["claude", "remote-control", "--name", "a b"])
        self.write_proc(950, 900, ["claude", "--print"])
        self.assertEqual(remote.manual_command(950, SID),
                         "cd /w/a && claude remote-control --name 'a b'")

    def test_wrapper_must_be_the_parent(self):
        # a claude started from a shell inside a wrapped claude inherits CCK_WRAPPER
        self.write_proc(950, 800, ["claude"], env={"CCK_WRAPPER": "700"})
        self.assertIsNone(remote.wrapper_of(950))
        self.assertEqual(remote.restart_plan(950, None, SID),
                         "it does not run in tmux or under cck claude")

    def test_restart_asks_the_wrapper_and_waits_for_the_new_claude(self):
        self.write_proc(700, 1, ["python3"])
        self.write_proc(950, 700, ["claude"], env={"CCK_WRAPPER": "700"})
        os.makedirs(os.path.join(self.proc, "700", "task", "700"))
        children = os.path.join(self.proc, "700", "task", "700", "children")
        sent = []

        def kill(pid, sig):
            sent.append((pid, sig))
            self.gone(950)
            with open(children, "w") as f:
                f.write("951 ")
        plan = {"pid": 950, "wrapper": 700, "via": "wrapper", "kind": "claude",
                "argv": ["claude", "--resume", SID], "cwd": "/w/a"}
        with mock.patch.object(remote.os, "kill", side_effect=kill):
            self.assertIsNone(remote.restart(plan, wait=2))
        self.assertEqual(sent, [(700, signal.SIGUSR1)])

    def test_wrapper_gone_after_claude_stopped_is_an_error(self):
        self.write_proc(700, 1, ["python3"])
        self.write_proc(950, 700, ["claude"], env={"CCK_WRAPPER": "700"})
        plan = {"pid": 950, "wrapper": 700, "via": "wrapper", "kind": "claude",
                "argv": ["claude"], "cwd": "/w/a"}
        with mock.patch.object(remote.os, "kill",
                               side_effect=lambda *a: (self.gone(950), self.gone(700))):
            self.assertIn("exited without starting it again", remote.restart(plan, wait=2))

    def test_claude_that_does_not_stop_is_reported(self):
        self.write_proc(700, 1, ["python3"])
        self.write_proc(950, 700, ["claude"], env={"CCK_WRAPPER": "700"})
        plan = {"pid": 950, "wrapper": 700, "via": "wrapper", "kind": "claude",
                "argv": ["claude"], "cwd": "/w/a"}
        with mock.patch.object(remote.os, "kill"):
            self.assertIn("did not stop", remote.restart(plan, wait=0.3))


class MovePlanTest(FakeProc):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(remote.shutil, "which", return_value="/bin/tmux"))
        self.write_proc(900, 500, ["claude", "remote-control", "--name", "a b"],
                        env={"PATH": "/bin", "SECRET": "s3cr3t-Value", "TERM": "xterm-kitty",
                             "WINDOWID": "1"})
        self.write_proc(950, 900, ["claude", "--print"])

    def plan(self):
        return remote.restart_plan(950, None, SID)

    def test_remote_control_from_a_shell_moves(self):
        p = self.plan()
        self.assertEqual((p["via"], p["session"], p["tty"]), ("move", "cck-a-b", "/dev/pts/7"))
        self.assertNotIn("env", p)   # read only at y, never shown or kept

    def test_not_the_foreground_job_of_a_terminal(self):
        self.gone(900)
        self.write_proc(900, 1, ["claude", "remote-control"], pgrp=880)   # a script's
        self.assertIn("not started from a terminal's shell", self.plan())
        self.gone(900)
        self.write_proc(900, 1, ["claude", "remote-control"], tty=0)   # systemd
        self.assertIn("not started from a terminal's shell", self.plan())

    def test_no_tmux(self):
        with mock.patch.object(remote.shutil, "which", return_value=None):
            self.assertEqual(self.plan(), remote.NO_TMUX_TO_MOVE)
            # under a supervisor it is not one to restart by hand, tmux or not
            self.gone(900)
            self.write_proc(900, 1, ["claude", "remote-control"], tty=0)
            self.assertNotIn(self.plan(), remote.BY_HAND)

    def run_move(self, new_session_out="%9 1234 cck-a-b", stops=True):
        calls, self.tmux_kw = [], []

        def tmux(*a, **k):
            calls.append(a)
            self.tmux_kw.append(k)
            if a[0] == "has-session":
                return None
            if a[0] == "new-session":
                self.launch = a[-1]
                return new_session_out
            return ""

        def killpg(pid, sig):
            calls.append(("killpg", pid, sig))
            if stops:
                self.gone(900)
        p = self.plan()
        with mock.patch.object(remote, "_tmux", side_effect=tmux), \
                mock.patch.object(remote.os, "killpg", side_effect=killpg), \
                mock.patch("builtins.open", side_effect=self._no_tty(open)):
            err = remote.restart(p, wait=0.5)
        return err, calls, p

    def _no_tty(self, real):
        def fake(path, *a, **k):
            if path == "/dev/pts/7":
                self.told = True
                return real(os.devnull, *a, **k)
            return real(path, *a, **k)
        return fake

    def test_tmux_session_made_before_the_remote_control_is_stopped(self):
        err, calls, p = self.run_move()
        self.assertIsNone(err)
        kinds = [c[0] for c in calls]
        self.assertLess(kinds.index("new-session"), kinds.index("killpg"))
        self.assertEqual(calls[kinds.index("killpg")][1:], (900, signal.SIGINT))
        typed = [c for c in calls if c[:2] == ("send-keys", "-t")]
        self.assertEqual(typed[0], ("send-keys", "-t", "%9", "-l",
                                    "cd /w/a && claude remote-control --name 'a b'"))
        self.assertEqual(p["session"], "cck-a-b")
        self.assertTrue(self.told)
        self.assertEqual(restarts.done_words(dict(p, names="a b")),
                         "a b (now in tmux session cck-a-b)")
        # the environment went through a private file, never a command line
        self.assertFalse(any("s3cr3t-Value" in " ".join(c[1:]) for c in calls if c[0] != "killpg"))
        mode = stat.S_IMODE(os.stat(self.launch).st_mode)
        self.assertEqual(mode, 0o600)
        with open(self.launch) as f:
            saved = json.load(f)
        self.assertEqual(saved["env"], {"PATH": "/bin", "SECRET": "s3cr3t-Value"})   # no TERM, WINDOWID
        self.assertEqual(saved["cwd"], "/w/a")

    def test_tmux_fails_nothing_is_stopped(self):
        err, calls, _ = self.run_move(new_session_out=None)
        self.assertIn("nothing done", err)
        self.assertNotIn("killpg", [c[0] for c in calls])
        self.assertFalse(os.path.exists(self.launch))

    def test_remote_control_does_not_stop_the_new_session_goes(self):
        err, calls, _ = self.run_move(stops=False)
        self.assertIn("did not stop", err)
        self.assertIn(("kill-session", "-t", "=cck-a-b"), calls)
        self.assertFalse(os.path.exists(self.launch))
        self.assertNotIn("send-keys", [c[0] for c in calls])

    def test_every_tmux_call_has_the_remote_control_environment(self):
        # tmux finds the server the remote-control's shell would (its TMUX_TMPDIR), and
        # resolves the socket itself: no -S path built by cck
        self.gone(900)
        self.write_proc(900, 500, ["claude", "remote-control", "--name", "a b"],
                        env={"PATH": "/bin", "TMUX_TMPDIR": "/run/t", "TMUX": "/x,1,0"})
        err, calls, _ = self.run_move()
        self.assertIsNone(err)
        want = {"env": {"PATH": "/bin", "TMUX_TMPDIR": "/run/t"}}
        tmux = [(c[0], k) for c, k in zip([c for c in calls if c[0] != "killpg"],
                                          self.tmux_kw)]
        self.assertEqual([c for c, _ in tmux],
                         ["has-session", "new-session", "send-keys", "send-keys"])
        self.assertEqual([k for _, k in tmux], [want] * 4)

    def test_kill_session_has_the_remote_control_environment(self):
        _, calls, _ = self.run_move(stops=False)
        i = [c[0] for c in calls if c[0] != "killpg"].index("kill-session")
        self.assertEqual(self.tmux_kw[i], {"env": {"PATH": "/bin", "SECRET": "s3cr3t-Value"}})

    def test_launcher_runs_isolated(self):
        _, calls, _ = self.run_move()
        new = next(c for c in calls if c[0] == "new-session")
        self.assertEqual(new[-5:-2], (sys.executable, "-I", "-c"))

    def test_launcher_runs_the_shell_with_the_saved_environment(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        f = os.path.join(d, "l.json")
        with open(f, "w") as fh:
            json.dump({"env": {"SHELL": "/usr/bin/env", "KEEP": "1", "PATH": os.environ.get(
                "PATH", "/usr/bin:/bin")}, "cwd": d}, fh)
        with open(os.path.join(d, "json.py"), "w") as fh:   # the project's, not the stdlib
            fh.write("raise SystemExit('imported from the folder')\n")
        out = subprocess.run([sys.executable, "-I", "-c", remote.LAUNCH, f], capture_output=True,
                             text=True, timeout=10, check=True,
                             cwd=d, env={"TMUX": "/tmp/t,1,0", "TMUX_PANE": "%9", "TERM": "tmux",
                                  "OTHER": "no"})
        env = dict(ln.split("=", 1) for ln in out.stdout.splitlines() if "=" in ln)
        self.assertEqual((env.get("KEEP"), env.get("TMUX_PANE"), env.get("TERM")),
                         ("1", "%9", "tmux"))
        self.assertNotIn("OTHER", env)
        self.assertFalse(os.path.exists(f))


class WrapperGiveUpTest(unittest.TestCase):
    def test_claude_that_does_not_stop_drops_the_restart(self):
        from cck import wrap
        child = subprocess.Popen([sys.executable, "-c", "import signal,time\n"
                                  "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                                  "time.sleep(3)"])
        self.addCleanup(lambda: child.poll() is None and child.kill())
        time.sleep(0.5)   # its SIGINT handler is set
        err = io.StringIO()
        with mock.patch.object(wrap, "GIVE_UP", 0.6), mock.patch.object(wrap, "PRESS_EVERY", 0.2), \
                mock.patch.object(remote, "take_wrap_request",
                                  return_value=(["claude", "--resume", SID], "/",
                                                time.time())):
            nxt = wrap._wait(child, [True], err)
        self.assertIsNone(nxt)   # it exited later on its own: no restart
        self.assertEqual(child.returncode, 0)
        self.assertIn("restart cancelled", err.getvalue())


FAKE_CLAUDE = textwrap.dedent("""\
    import json, os, signal, sys, time
    log, home = os.environ["FAKE_LOG"], os.environ["HOME"]
    if "--help" in sys.argv:
        print("Options:")
        print("  -r, --resume [value]                  Resume a conversation")
        print("  --model <model>                       Model")
        print("Commands:")
        print("  mcp                                   MCP servers")
        print("  remote-control [options]              Remote control")
        print("  plugin|plugins                        Plugins")
        sys.exit(0)
    d = os.path.join(home, ".claude", "sessions")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "%d.json" % os.getpid()), "w") as f:
        json.dump({"pid": os.getpid(), "sessionId": "SID"}, f)
    ignore = [int(os.environ.get("FAKE_IGNORE", "0"))]   # SIGINTs before it exits
    def on_int(*a):
        if ignore[0] > 0:
            ignore[0] -= 1
            with open(log + ".int", "a") as f:
                f.write("ignored\\n")
            return
        sys.exit(0)
    signal.signal(signal.SIGINT, on_int)
    with open(log, "a") as f:
        f.write(json.dumps([os.getpid(), os.getppid(), sys.argv[1:],
                            os.environ.get("CCK_WRAPPER"), os.getcwd()]) + "\\n")
    while True:
        time.sleep(0.1)
""").replace("SID", SID)


class WrapperRunTest(unittest.TestCase):
    """cck claude itself, with a stand-in claude (argv[0] "claude", as the real one)."""

    def setUp(self):
        self.d = self.enterContext(tempfile.TemporaryDirectory())
        self.bin = os.path.join(self.d, "bin")
        os.makedirs(self.bin)
        with open(os.path.join(self.d, "fake.py"), "w") as f:
            f.write(FAKE_CLAUDE)
        claude = os.path.join(self.bin, "claude")
        with open(claude, "w") as f:
            f.write("#!/bin/bash\nexec -a claude %s %s \"$@\"\n" % (
                sys.executable, os.path.join(self.d, "fake.py")))
        os.chmod(claude, 0o755)
        self.log = os.path.join(self.d, "log")
        self.work = os.path.join(self.d, "work")
        os.makedirs(self.work)
        self.env = dict(os.environ, HOME=self.d, FAKE_LOG=self.log,
                        PATH=self.bin + os.pathsep + os.environ.get("PATH", ""))
        self.env.pop("CCK_CLAUDE_BIN", None)
        self.env.pop("CCK_WRAPPER", None)
        self.wrapper = None
        self.addCleanup(self._stop)

    def start(self, *argv, **env):
        self.wrapper = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "bin", "cck"), "claude", *argv],
            cwd=self.work, env=dict(self.env, **env), stderr=subprocess.PIPE, text=True)
        return self.wrapper

    def ask(self, claude_pid, argv, wrapper=None):
        """What cck does at y: the request file, then SIGUSR1."""
        wrapper = wrapper or self.wrapper.pid
        with mock.patch.dict(os.environ, {"HOME": self.d}):
            remote._write_private({"pid": claude_pid, "argv": argv, "cwd": self.work,
                                   "time": time.time()}, "wrap-%d.json" % wrapper)
        os.kill(wrapper, signal.SIGUSR1)

    def _stop(self):
        if self.wrapper is None:
            return
        if self.wrapper.poll() is None:
            self.wrapper.kill()
            self.wrapper.wait()
        self.wrapper.stderr.close()
        for run in self.runs():
            try:
                os.kill(run[0], signal.SIGKILL)
            except OSError:
                pass

    def runs(self, n=0, timeout=10):
        end = time.monotonic() + timeout
        while True:
            try:
                with open(self.log) as f:
                    out = [json.loads(ln) for ln in f if ln.strip()]
            except OSError:
                out = []
            if len(out) >= n or time.monotonic() > end:
                return out
            time.sleep(0.05)

    def test_sigusr1_runs_the_asked_command_in_place_and_a_normal_exit_ends_it(self):
        self.start("--model", "opus", "hello", FAKE_IGNORE="1")
        first = self.runs(1)[0]
        self.assertEqual(first[1:4], [self.wrapper.pid, ["--model", "opus", "hello"],
                                      str(self.wrapper.pid)])
        self.ask(first[0], ["claude", "--model", "opus", "--resume", SID])
        second = self.runs(2)[1]
        self.assertEqual(second[2], ["--model", "opus", "--resume", SID])
        with open(self.log + ".int") as f:   # pressed again after the first was ignored
            self.assertEqual(f.read().count("ignored"), 1)
        self.assertEqual(second[1], self.wrapper.pid)
        self.assertEqual(os.path.realpath(second[4]), os.path.realpath(self.work))
        # the user quits: no restart, the wrapper exits with claude's code (this
        # stand-in ignores its first SIGINT too)
        os.kill(second[0], signal.SIGINT)
        time.sleep(0.3)
        os.kill(second[0], signal.SIGINT)
        self.assertEqual(self.wrapper.wait(timeout=10), 0)
        self.assertIn("cck: restarting claude:", self.wrapper.stderr.read())
        self.assertEqual(len(self.runs()), 2)

    def test_request_for_another_claude_is_ignored(self):
        self.start()
        first = self.runs(1)[0]
        self.ask(first[0] + 99999, ["claude", "--resume", SID])
        time.sleep(1)
        self.assertEqual(len(self.runs()), 1)
        os.kill(first[0], signal.SIGINT)   # the user quits: nothing pending
        self.assertEqual(self.wrapper.wait(timeout=10), 0)
        self.assertEqual(len(self.runs()), 1)
        self.assertIn("not restarted", self.wrapper.stderr.read())

    def test_sigusr1_without_a_request_does_nothing(self):
        self.start()
        first = self.runs(1)[0]
        os.kill(self.wrapper.pid, signal.SIGUSR1)
        time.sleep(1)
        self.assertIsNone(self.wrapper.poll())
        self.assertEqual(len(self.runs()), 1)
        os.kill(first[0], signal.SIGKILL)

    def test_remote_control_and_print_run_claude_directly(self):
        for argv in (["remote-control", "--name", "x"], ["-p", "hi"]):
            w = self.start(*argv)
            run = self.runs(len(self.runs()) + 1)[-1]
            self.assertEqual(run[0], w.pid)    # exec: claude is the wrapper's process
            self.assertIsNone(run[3])          # and not restartable as wrapped
            os.kill(run[0], signal.SIGKILL)
            w.wait(timeout=10)
            w.stderr.close()
        self.wrapper = None

    def test_cck_claude_run_by_its_own_claude_refuses(self):
        w = self.start(CCK_WRAPPER=str(os.getpid()))
        self.assertEqual(w.wait(timeout=10), 127)
        self.assertEqual(self.runs(timeout=0), [])

    def test_claude_script_without_exec_refuses_too(self):
        # wrapper (this test, as CCK_WRAPPER) -> a shell -> cck claude
        w = subprocess.Popen(["/bin/sh", "-c", '"$0" "$1" claude; exit $?', sys.executable,
                              os.path.join(ROOT, "bin", "cck")], cwd=self.work,
                             env=dict(self.env, CCK_WRAPPER=str(os.getpid())))
        self.assertEqual(w.wait(timeout=10), 127)

    def test_claude_ended_by_a_signal_ends_the_wrapper_the_same_way(self):
        self.start()
        first = self.runs(1)[0]
        os.kill(first[0], signal.SIGTERM)
        self.assertEqual(self.wrapper.wait(timeout=10), -signal.SIGTERM)

    def test_ctrl_c_to_the_group_does_not_end_the_wrapper(self):
        self.start()
        self.runs(1)
        os.kill(self.wrapper.pid, signal.SIGINT)   # as the terminal sends it to both
        time.sleep(0.5)
        self.assertIsNone(self.wrapper.poll())


if __name__ == "__main__":
    unittest.main()
