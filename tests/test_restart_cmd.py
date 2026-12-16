"""cck restart: the TUI's A from the command line (question, --yes, --dry-run, --json)."""
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import Base

from cck import ask, cli, remote, resolve, restartcmd
from cck.model import UNKNOWN, Session, SessionDetail

NONE = {"+": 0, "-": 0, "?": 0}


class Tty(io.StringIO):
    def __init__(self, text, tty=True):
        super().__init__(text)
        self.tty = tty

    def isatty(self):
        return self.tty


def session(n, **kw):
    sid = "%08x-0000-0000-0000-000000000000" % n
    s = Session(session_id=sid, short_id=sid[:8], cwd="/w/s%d" % n, name="s%d" % n,
                kind="interactive", state="idle", version="2.1.347", tmux="0:@0.%%%d" % n,
                pid=900 + n, pending=dict(NONE), pending_agents=None)
    s.label = "s%d" % n
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class RestartCmdTest(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(
            resolve, "version_behind", lambda v: "2.1.347" if v == "2.1.346" else None))
        self.ss = [session(1, version="2.1.346"),
                   session(2, pending=dict(NONE, **{"+": 2})),
                   session(3)]
        self.now = None   # the sessions read again at y (default: self.ss)
        self.bridge = {}   # pid -> remote-control pid
        self.enterContext(mock.patch.object(
            resolve, "session_details",
            side_effect=lambda: [SessionDetail(session=s) for s in self.ss]))
        self.enterContext(mock.patch.object(
            resolve, "session_list", side_effect=lambda: self.ss if self.now is None
            else self.now))
        self.enterContext(mock.patch.object(
            remote, "restart_plan", side_effect=self.plan))
        self.enterContext(mock.patch.object(
            remote, "bridge_of",
            side_effect=lambda pid: {"pid": self.bridge[pid]} if pid in self.bridge else None))
        self.run_ = self.enterContext(mock.patch.object(remote, "restart", return_value=None))

    def plan(self, pid, tmux, sid):
        if pid in self.bridge:
            pid = self.bridge[pid]
        return {"pid": pid, "argv": ["claude", "--resume", sid], "cwd": "/w", "kind": "claude",
                "pane": "%" + tmux.rsplit("%", 1)[1], "shell": 1}

    def cmd(self, *argv, answer="y\n", tty=True):
        out, err = io.StringIO(), io.StringIO()
        args = cli.build_parser().parse_args(["restart", *argv])
        code = restartcmd.main(args, out, err, Tty(answer, tty))
        return code, out.getvalue(), err.getvalue()

    def restarted(self):
        return [c[0][0]["pid"] for c in self.run_.call_args_list]

    def test_question_then_y_restarts_each(self):
        code, out, err = self.cmd()
        self.assertEqual(code, 0, out + err)
        self.assertIn("Restart 2 sessions?\n", out)
        self.assertRegex(out, r"\n  s1  2\.1\.346 → 2\.1\.347\n  s2  adds 2 skills\n")
        self.assertNotIn("s3", out)
        self.assertIn("Restart them? [y/N]", err)
        self.assertTrue(out.endswith("restarted s1\nrestarted s2\n"), out)
        self.assertEqual(self.restarted(), [901, 902])

    def test_no_answer_nothing(self):
        code, out, _ = self.cmd(answer="n\n")
        self.assertEqual(code, 1)
        self.assertEqual(self.restarted(), [])
        self.assertTrue(out.endswith("\nNothing changed.\n"), out)

    def test_not_a_terminal_without_yes(self):
        code, out, err = self.cmd(tty=False)
        self.assertEqual(code, 2)
        self.assertEqual(self.restarted(), [])
        self.assertIn(ask.NOT_A_TERMINAL % "restart", err)
        code, out, err = self.cmd("--json", tty=False)
        self.assertEqual(code, 2)
        self.assertEqual(self.restarted(), [])
        self.assertNotIn("results", json.loads(out))
        code, _, _ = self.cmd("--yes", tty=False)
        self.assertEqual(code, 0)
        self.assertEqual(self.restarted(), [901, 902])

    def test_dry_run(self):
        for argv in (("--dry-run",), ("--dry-run", "--json"), ("--dry-run", "--yes")):
            code, _, err = self.cmd(*argv, tty=False)
            self.assertEqual(code, 0, argv)
            self.assertEqual(err, "")
        self.assertEqual(self.restarted(), [])
        d = json.loads(self.cmd("--dry-run", "--json")[1])
        self.assertEqual([r["names"] for r in d["restart"]], ["s1", "s2"])
        self.assertNotIn("results", d)

    def test_json_yes_has_results(self):
        d = json.loads(self.cmd("--json", "--yes", tty=False)[1])
        self.assertEqual([(r["names"], r["restarted"]) for r in d["results"]],
                         [("s1", True), ("s2", True)])

    def test_busy_skipped_and_busy_by_y(self):
        self.ss[0].state = "busy"
        code, out, _ = self.cmd("--dry-run")
        self.assertIn("Skipped, busy: s1 (busy)", out)
        self.assertIn("Restart 1 session?", out)
        # s2 idle at the question, busy when y is read
        self.ss[0].state = "idle"
        self.now = [session(1), session(2, state="busy")]
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.restarted(), [901])
        self.assertIn("restarted s1\ns2 is busy now: not restarted\n", out)

    def test_sessions_cannot_be_read_again_at_y(self):
        self.now = UNKNOWN
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.restarted(), [])
        self.assertIn("s1: the sessions cannot be read again: not restarted\n"
                      "s2: the sessions cannot be read again: not restarted\n", out)

    def test_same_remote_control_once(self):
        self.bridge = {901: 700, 903: 700}
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 0)
        self.assertIn("  + s3 (same remote-control)", out)
        self.assertEqual(self.restarted(), [700, 902])
        self.assertIn("restarted s1, s3\nrestarted s2\n", out)
        d = json.loads(self.cmd("--dry-run", "--json")[1])
        self.assertEqual(d["rows"], [{"name": "s1", "reasons": "2.1.346 → 2.1.347"},
                                     {"name": "s3", "reasons": "", "with": "s1"},
                                     {"name": "s2", "reasons": "adds 2 skills"}])

    def test_old_plugin_copy_alone_restarts(self):
        # only a plugin is old: no skill diff (even an unknown one), same Claude Code
        self.ss[2].plugin_restart = ["lean-dev-flow 1.20.1 → 1.23.0"]
        self.ss[2].pending = UNKNOWN
        d = json.loads(self.cmd("--dry-run", "--json")[1])
        self.assertIn({"name": "s3", "reasons": "lean-dev-flow 1.20.1 → 1.23.0"}, d["rows"])
        code, out, _ = self.cmd("--dry-run")
        self.assertRegex(out, r"\n  s3  lean-dev-flow 1\.20\.1 → 1\.23\.0\n")
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 0)
        self.assertEqual(self.restarted(), [901, 902, 903])

    def test_busy_sibling_skips_the_whole_remote_control(self):
        # s1 needs a restart; s3 (busy) runs under the same remote-control, whose
        # restart would restart s3 too: neither is restarted
        self.bridge = {901: 700, 903: 700}
        self.ss[2].state = "busy"
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 0)
        self.assertIn("Skipped, busy: s3 (busy)", out)
        self.assertEqual(self.restarted(), [902])
        self.assertNotIn("restarted s1", out)

    def test_gone_at_restart_time(self):
        self.now = [session(2, pending=dict(NONE, **{"+": 2})), session(3)]
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.restarted(), [902])
        self.assertIn("s1: no longer running: not restarted\nrestarted s2\n", out)

    def test_restarted_meanwhile_by_another_run(self):
        self.now = [session(1, pid=1901), self.ss[1], self.ss[2]]   # same id, new process
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.restarted(), [902])
        self.assertIn("s1 was restarted meanwhile: not restarted again\nrestarted s2\n", out)

    def test_busy_between_two_restarts(self):
        def restart(pl):   # while s1 restarts, the user types into s2
            self.now = [session(1), session(2, state="busy"), session(3)]
        self.run_.side_effect = restart
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.restarted(), [901])
        self.assertIn("restarted s1\ns2 is busy now: not restarted\n", out)

    def test_new_session_under_the_same_remote_control(self):
        self.bridge = {901: 700}
        for state in ("busy", "idle"):
            self.bridge[904] = 700   # started by the same remote-control after the question
            self.now = self.ss + [session(4, state=state)]
            code, out, _ = self.cmd("--yes")
            self.assertEqual(code, 1, state)
            self.assertEqual(self.restarted(), [902], state)
            self.assertIn("s1: s4 started under the same remote-control since: "
                          "not restarted\nrestarted s2\n", out)
            self.run_.reset_mock()
            del self.bridge[904]

    def test_untrusted_text_cleaned(self):
        evil = "evil\x1b]0;pwn\x07\x1b[2J\nrestarted forged\u202e"
        self.ss[0].label = self.ss[0].name = evil
        self.ss[2].label = self.ss[2].name = evil + "3"
        self.ss[2].state = "busy\x1b[1m"
        self.ss[2].version = "2.1.346"
        self.run_.side_effect = lambda pl: "bad\x1b[2J\nrestarted forged2" if pl[
            "pid"] == 902 else None
        for answer in ("n\n", "y\n"):
            _, out, err = self.cmd(answer=answer)
            for text in (out, err):
                self.assertNotRegex(text, "[\x1b\x07\u202e]", answer)
                self.assertNotRegex(text, "(?m)^restarted forged", answer)
        self.assertIn("Skipped, busy: evil ]0;pwn  [2J restarted forged 3 (busy [1m)", out)
        self.assertIn("restarted evil ]0;pwn  [2J restarted forged \n", out)
        self.assertIn("s2: bad [2J restarted forged2\n", out)
        d = json.loads(self.cmd("--json", "--yes", tty=False)[1])
        self.assertNotIn("\x1b", json.dumps(d, ensure_ascii=False))

    def test_one_fails_the_others_run(self):
        self.run_.side_effect = lambda pl: "tmux is gone" if pl["pid"] == 901 else None
        code, out, _ = self.cmd("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.restarted(), [901, 902])
        self.assertIn("s1: tmux is gone\nrestarted s2\n", out)
        self.assertNotIn("restarted s1", out)

    def test_cannot_and_nothing_needed(self):
        self.ss[1].tmux = None
        self.enterContext(mock.patch.object(
            remote, "restart_plan", side_effect=lambda pid, tmux, sid:
            remote.NOT_IN_TMUX if tmux is None else self.plan(pid, tmux, sid)))
        code, out, _ = self.cmd("--dry-run")
        self.assertIn("Skipped, cannot restart: s2 (%s)" % remote.NOT_IN_TMUX,
                      " ".join(out.split()))
        # what to run by hand, when cck can read it
        with mock.patch.object(remote, "manual_command",
                               side_effect=lambda pid, sid: "cd /w && claude --resume " + sid):
            code, out, _ = self.cmd("--dry-run")
            self.assertIn("quit it in its terminal, then run there:\n  s2:\n"
                          "    cd /w && claude --resume " + self.ss[1].session_id, out)
            data = json.loads(self.cmd("--dry-run", "--json")[1])
        # two sessions under one remote-control: one command, both names
        self.ss[0].tmux = None
        with mock.patch.object(remote, "manual_command", return_value="cd /w && claude rc"):
            data = json.loads(self.cmd("--dry-run", "--json")[1])
        self.assertEqual(data["manual"], [{"name": "s1, s2", "command": "cd /w && claude rc"}])
        self.ss[0].tmux = self.ss[2].tmux
        with mock.patch.object(remote, "manual_command",
                               side_effect=lambda pid, sid: "cd /w && claude --resume " + sid):
            data = json.loads(self.cmd("--dry-run", "--json")[1])
        self.assertEqual(data["manual"], [{"name": "s2", "command":
                                           "cd /w && claude --resume " + self.ss[1].session_id}])
        self.ss = [session(3)]
        code, out, _ = self.cmd()
        self.assertEqual((code, out), (0, "No session needs a restart.\n"))
        self.ss = [session(3, pending=UNKNOWN)]
        code, out, _ = self.cmd()
        self.assertEqual(code, 0)
        self.assertIn("Not known for: s3", out)
        self.assertEqual(self.restarted(), [])

    def test_query_only_matching(self):
        code, out, _ = self.cmd("s2", "--yes")
        self.assertEqual(code, 0)
        self.assertEqual(self.restarted(), [902])
        self.assertNotIn("s1", out)
        self.ss[2].pending = UNKNOWN   # not checked, but not asked for either
        _, out, _ = self.cmd("s2", "--dry-run")
        self.assertNotIn("s3", out)
        _, out, _ = self.cmd("--dry-run")
        self.assertIn("Still checking: s3 (running cck restart again later", out)

    def test_agents_unknown(self):
        self.ss = UNKNOWN
        self.enterContext(mock.patch.object(resolve, "session_details",
                                            return_value=UNKNOWN))
        code, _, err = self.cmd("--yes")
        self.assertEqual(code, 1)
        self.assertIn("nothing restarted", err)
        self.assertEqual(self.restarted(), [])


class RestartCmdFixtureTest(Base):
    """Through cli.main on the fixture sessions (their pending diffs made as cck sessions
    makes them); the plan is mocked so no real process or tmux is looked at."""

    def test_dry_run_through_main(self):
        with mock.patch.object(remote, "restart") as run, \
                mock.patch.object(remote, "restart_plan", return_value="not in tmux"), \
                mock.patch.object(remote, "bridge_of", return_value=None):
            out = io.StringIO()
            code = cli.main(["restart", "--dry-run"], out=out)
        self.assertEqual(code, 0, out.getvalue())
        run.assert_not_called()
        self.assertTrue(out.getvalue().startswith("Nothing to restart.\n"), out.getvalue())
        self.assertIn("Skipped, cannot restart: ", out.getvalue())


if __name__ == "__main__":
    unittest.main()
