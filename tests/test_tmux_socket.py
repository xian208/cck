"""tmux calls on a session's pane go to the session's own tmux server (the socket in its
TMUX variable, if this user owns that socket); a tmux server cck starts gets the
remote-control's environment, under systemd in a scope of its own."""
import os
import shutil
import socket
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_restart_no_tmux import FakeProc

from cck import remote


class SockBase(FakeProc):
    def setUp(self):
        super().setUp()
        self.d = self.enterContext(tempfile.TemporaryDirectory())
        self.sock = os.path.join(self.d, "default")
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.bind(self.sock)

    def env(self, tmux):
        self.gone(950)
        self.write_proc(950, 1, ["claude"], env={"TMUX": tmux} if tmux is not None else {})


class SocketOfTest(SockBase):

    def test_reads_the_socket_from_its_environment(self):
        self.env(self.sock + ",1234,0")
        self.assertEqual(remote.socket_of(950), self.sock)

    def test_none_when_absent_or_unusable(self):
        for tmux in (None, "", "relative/default,1,0", self.sock + ".gone,1,0"):
            self.env(tmux)
            self.assertIsNone(remote.socket_of(950), tmux)
        self.assertIsNone(remote.socket_of(951))   # no such process
        self.assertIsNone(remote.socket_of(None))
        self.assertIsNone(remote.socket_of("950"))

    def test_only_a_socket_of_this_user(self):
        f = os.path.join(self.d, "file")
        open(f, "w").close()
        self.env(f + ",1,0")
        self.assertIsNone(remote.socket_of(950))   # a plain file
        self.env(self.d + ",1,0")
        self.assertIsNone(remote.socket_of(950))   # a folder
        self.env(self.sock + ",1,0")
        with mock.patch.object(remote.os, "getuid", return_value=os.getuid() + 1):
            self.assertIsNone(remote.socket_of(950))   # someone else's


class SessionSocketTest(SockBase):
    def tmux(self, out="0"):
        calls = []

        def fake(*a, **k):
            calls.append((a, k))
            return out(a) if callable(out) else out
        self.enterContext(mock.patch.object(remote, "_tmux", side_effect=fake))
        return calls

    def box_tmux(self, pane_pid="1", in_mode="0"):
        """A fake tmux: display-message fills in #{pane_in_mode} and #{pane_pid} of the
        format asked for, capture-pane shows a screen with an empty input box."""
        screen = "\u2500" * 20 + "\n\u276f \n" + "\u2500" * 20 + "\n"

        def out(a):
            if a[0] == "display-message":
                return a[-1].replace("#{pane_in_mode}", in_mode).replace(
                    "#{pane_pid}", pane_pid).strip()
            return screen
        return self.tmux(out)

    def test_input_box_asks_the_session_server(self):
        self.env(self.sock + ",1,0")
        calls = self.box_tmux()
        self.assertEqual(remote.input_box("0:@0.%4", 950), remote.BOX_EMPTY)
        self.assertEqual([k for _, k in calls], [{"sock": self.sock}] * 2)
        self.assertEqual([a[0] for a, _ in calls], ["display-message", "capture-pane"])

    def test_without_a_socket_no_sock_given(self):
        self.env(None)
        calls = self.box_tmux()
        self.assertEqual(remote.input_box("0:@0.%4", 950), remote.BOX_EMPTY)
        self.assertEqual(remote.input_box("0:@0.%4"), remote.BOX_EMPTY)
        self.assertEqual([k for _, k in calls], [{}] * 4)

    def test_input_box_of_a_pane_that_is_not_the_sessions(self):
        # no socket known: cck's own default server has a %4 too, run by another shell
        # (77, not 950's parent 1), with an empty box: not read as 950's box
        for env in (None, self.sock + ",1,0"):
            self.env(env)
            calls = self.box_tmux(pane_pid="77")
            self.assertIsNone(remote.input_box("0:@0.%4", 950), env)
            self.assertNotIn("capture-pane", [a[0] for a, _ in calls])
            for bad in ("", "x", None):   # pane_pid unreadable: cannot be read
                self.box_tmux(pane_pid=bad) if bad is not None else self.tmux(None)
                self.assertIsNone(remote.input_box("0:@0.%4", 950), bad)
        self.env(None)
        self.gone(950)   # the process is gone: its parent is unknown
        self.box_tmux(pane_pid="1")
        self.assertIsNone(remote.input_box("0:@0.%4", 950))

    def test_input_box_of_a_claude_under_cck_claude_in_the_pane(self):
        # pane shell 1 -> cck claude 700 -> claude 950
        self.write_proc(700, 1, ["python3"])
        self.gone(950)
        self.write_proc(950, 700, ["claude"], env={"CCK_WRAPPER": "700"})
        self.box_tmux(pane_pid="1")
        self.assertEqual(remote.input_box("0:@0.%4", 950), remote.BOX_EMPTY)
        self.box_tmux(pane_pid="700")
        self.assertEqual(remote.input_box("0:@0.%4", 950), remote.BOX_EMPTY)

    def test_pane_shell_asks_the_session_server(self):
        self.env(self.sock + ",1,0")
        self.write_proc(1, 0, ["sh"])
        calls = self.tmux("1")
        self.assertEqual(remote._pane_shell("0:@0.%4", 950), ("%4", 1))
        self.assertEqual(calls, [(("display-message", "-p", "-t", "%4", "#{pane_pid}"),
                                  {"sock": self.sock})])

    def test_restart_in_pane_sends_keys_to_the_plan_server(self):
        calls = self.tmux("")
        plan = {"pid": 950, "pane": "%4", "shell": 1, "kind": "remote-control",
                "argv": ["claude", "remote-control"], "cwd": "/w/a", "socket": self.sock}
        with mock.patch.object(remote.os, "kill"), \
                mock.patch.object(remote, "_stop", return_value=None) as stop:
            self.assertIsNone(remote.restart(plan, wait=0.1))
            stop.call_args[0][1]()   # the Ctrl-C it sends
        keys = [(a, k) for a, k in calls if a[0] == "send-keys"]
        self.assertEqual([a[-1] for a, _ in keys], ["cd /w/a && claude remote-control",
                                                    "Enter", "C-c"])
        self.assertEqual([k for _, k in keys], [{"sock": self.sock}] * 3)


class PlanSocketTest(SockBase):
    """A plan keeps the socket of its process's tmux server, for the keys it sends."""

    def plan(self, bridge):
        opts = remote.parse_help_options("Options:\n  -r, --resume [value]  Resume\n")
        with mock.patch.object(remote, "bridge_of", return_value=bridge), \
                mock.patch.object(remote, "_tmux", return_value="800"), \
                mock.patch.object(remote, "claude_options", return_value=opts), \
                mock.patch.object(remote.sources, "transcript_path", return_value="/t.jsonl"):
            return remote.restart_plan(950, "0:@3.%4", "a13b440b-e066-476c-996a-336b22a380bd")

    def test_claude_plan(self):
        self.write_proc(950, 800, ["claude"], env={"TMUX": self.sock + ",1,0"})
        self.assertEqual(self.plan(None)["socket"], self.sock)

    def test_remote_control_plan(self):
        self.write_proc(950, 900, ["claude"])
        self.write_proc(900, 800, ["claude", "remote-control"],
                        env={"TMUX": self.sock + ",1,0"})
        p = self.plan({"pid": 900})
        self.assertEqual((p["kind"], p["socket"]), ("bridge", self.sock))


class TmuxCallTest(unittest.TestCase):
    def call(self, *args, environ=None, which="/usr/bin/systemd-run", **kw):
        with mock.patch.dict(os.environ, environ or {}, clear=True), \
                mock.patch.object(remote.shutil, "which", return_value=which), \
                mock.patch.object(remote.subprocess, "run") as run:
            run.return_value.stdout = "out\n"
            self.assertEqual(remote._tmux(*args, **kw), "out")
        return run.call_args[0][0], run.call_args[1]["env"]

    def test_plain(self):
        cmd, env = self.call("has-session", "-t", "=x")
        self.assertEqual((cmd, env), (("tmux", "has-session", "-t", "=x"), None))
        cmd, _ = self.call("send-keys", sock="/s/default")
        self.assertEqual(cmd, ("tmux", "-S", "/s/default", "send-keys"))

    def test_new_server_under_systemd_gets_a_scope(self):
        sd = {"INVOCATION_ID": "abc", "XDG_RUNTIME_DIR": "/run/user/1", "OTHER": "x"}
        cmd, env = self.call("new-session", "-d", environ=sd, env={"PATH": "/bin"})
        self.assertEqual(cmd, ("systemd-run", "--user", "--scope", "--quiet", "--collect",
                               "tmux", "new-session", "-d"))
        self.assertEqual(env, {"PATH": "/bin", "XDG_RUNTIME_DIR": "/run/user/1"})

    def test_no_scope_otherwise(self):
        sd = {"INVOCATION_ID": "abc"}
        for args, kw, environ, which in (
                (("new-session",), {"env": {"A": "1"}}, {}, "/usr/bin/systemd-run"),
                (("new-session",), {}, sd, "/usr/bin/systemd-run"),
                (("new-session",), {"env": {"A": "1"}}, sd, None),
                (("has-session",), {"env": {"A": "1"}}, sd, "/usr/bin/systemd-run"),
                (("send-keys",), {"env": {"A": "1"}}, sd, "/usr/bin/systemd-run")):
            cmd, env = self.call(*args, environ=environ, which=which, **kw)
            self.assertEqual(cmd[0], "tmux", (args, kw, environ, which))
            self.assertEqual(env, kw.get("env"))

    def test_tmux_on(self):
        with mock.patch.object(remote, "_tmux", return_value="x") as t:
            remote._tmux_on(None, "a")
            remote._tmux_on("/s", "a")
            remote._tmux_on(None, "a", env={"B": "2"})
        self.assertEqual([c[1] for c in t.call_args_list],
                         [{}, {"sock": "/s"}, {"env": {"B": "2"}}])


@unittest.skipUnless(shutil.which("tmux"), "no tmux")
class RealTmuxTest(unittest.TestCase):
    """The real tmux, on a server of its own (a folder of the test's): the move path's
    calls with an environment such as a remote-control's, without a UTF-8 locale."""

    def test_new_session_output_parses_without_a_locale(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TMUX_TMPDIR": d}
        self.addCleanup(remote._tmux, "kill-server", env=env)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("INVOCATION_ID", None)
            out = remote._tmux("new-session", "-d", "-P", "-F", remote.NEW_SESSION_FORMAT,
                               "-s", "cck a", "sleep", "20", env=env)
            pane, pid, name = out.split(" ", 2)
            self.assertRegex(pane, r"^%\d+$")
            self.assertTrue(pid.isdigit())
            self.assertEqual(name, "cck a")
            self.assertEqual(remote._tmux("has-session", "-t", "=cck a", env=env), "")
            sock = os.path.join(d, "tmux-%d" % os.getuid(), "default")
            # the socket tmux made is one socket_of accepts
            st = os.stat(sock)
            self.assertTrue(stat.S_ISSOCK(st.st_mode))
            self.assertEqual(remote._tmux("display-message", "-p", "-t", pane,
                                          "#{pane_pid}", sock=sock), pid)


if __name__ == "__main__":
    unittest.main()
