"""cck restart --wait: restart what needs it as it becomes idle, once per plugin update,
one run at a time (restartcmd.wait)."""
import io
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import Base
from test_restart_cmd import session

from cck import cli, remote, resolve, restartcmd, restarts, sources
from cck.model import UNKNOWN, SessionDetail

W = restartcmd.WAIT_EVERY


class WaitTest(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(
            resolve, "version_behind", lambda v: "2.1.347" if v == "2.1.346" else None))
        self.ss = [session(1, version="2.1.346"), session(3)]
        self.now = None   # the sessions read again just before a restart (default: self.ss)
        self.looks = 0
        self.on_look = None   # called with the look's number before the sessions are read
        self.enterContext(mock.patch.object(resolve, "session_details",
                                            side_effect=self.details))
        self.enterContext(mock.patch.object(
            resolve, "session_list", side_effect=lambda: self.ss if self.now is None
            else self.now))
        self.enterContext(mock.patch.object(remote, "restart_plan", side_effect=self.plan))
        self.enterContext(mock.patch.object(remote, "bridge_of", return_value=None))
        self.run_ = self.enterContext(mock.patch.object(remote, "restart", return_value=None))
        # the lock and installed_plugins.json in a folder of the test's own (the fake
        # HOME stays as it was)
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(sources, "cache_dir",
                                            return_value=os.path.join(self.tmp, "cache")))
        self.plugins = os.path.join(self.tmp, "installed_plugins.json")
        self.enterContext(mock.patch.object(sources, "installed_plugins_path",
                                            return_value=self.plugins))
        self.update()
        self.sleeps = []
        self.on_sleep = None

    def details(self):
        self.looks += 1
        if self.on_look:
            self.on_look(self.looks)
        if self.ss is UNKNOWN:
            return UNKNOWN
        return [SessionDetail(session=s) for s in self.ss]

    def plan(self, pid, tmux, sid):
        return {"pid": pid, "argv": ["claude", "--resume", sid], "cwd": "/w",
                "kind": "claude", "pane": "%" + tmux.rsplit("%", 1)[1], "shell": 1}

    def update(self):
        """A plugin update: Claude Code writes a new installed_plugins.json."""
        tmp = self.plugins + ".tmp"
        with open(tmp, "w") as f:
            f.write('{"version": 2, "plugins": {}}')
        os.replace(tmp, self.plugins)   # a new inode, as Claude Code's rename

    def sleep(self, s):
        self.sleeps.append(s)
        if len(self.sleeps) > 40:
            raise AssertionError("still waiting after 40 sleeps: %r" % self.sleeps)
        if self.on_sleep:
            self.on_sleep(len(self.sleeps))

    def wait(self, query=""):
        out = io.StringIO()
        code = restartcmd.wait(query, restarts.Rules(), out, sleep=self.sleep)
        return code, out.getvalue()

    def restarted(self):
        return [c[0][0]["pid"] for c in self.run_.call_args_list]

    def test_restarts_what_becomes_idle(self):
        self.ss[0].state = "busy"

        def idle(n):
            if n == 2:
                self.ss[0].state = "idle"
        self.on_sleep = idle
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.restarted(), [901])
        self.assertEqual(self.sleeps, [W, W, 2])
        self.assertEqual(out.count("waiting for busy: s1 (busy)"), 1)
        self.assertIn("restarted s1", out)
        self.assertTrue(out.endswith("nothing left to restart\n"), out)

    def test_once_per_update(self):
        # the session still reads as behind after its restart (its new session file not
        # written yet): not restarted again for the same update
        code, out = self.wait()
        self.assertEqual((code, self.restarted()), (0, [901]), out)
        self.assertEqual(self.sleeps, [2])

    def test_again_after_an_update(self):
        self.on_sleep = lambda n: self.update() if n == 1 else None
        code, out = self.wait()
        self.assertEqual((code, self.restarted()), (0, [901, 901]), out)
        self.assertEqual(out.count("plugins changed: looking again"), 1)

    def test_failed_restart_tried_then_given_up(self):
        self.run_.return_value = "boom"
        code, out = self.wait()
        self.assertEqual(code, 1, out)
        self.assertEqual(self.restarted(), [901] * restartcmd.WAIT_TRIES)
        self.assertIn("(try 1 of 3)", out)
        self.assertIn("(try 3 of 3: not tried again until the next update)", out)
        self.assertTrue(out.endswith("nothing left to restart (a restart failed)\n"), out)
        self.assertEqual(self.sleeps, [W] * restartcmd.WAIT_TRIES)

    def test_given_up_tried_again_after_an_update(self):
        self.run_.return_value = "boom"
        self.on_sleep = lambda n: self.update() if n == restartcmd.WAIT_TRIES else None
        code, out = self.wait()
        self.assertEqual(code, 1, out)
        self.assertEqual(self.restarted(), [901] * (2 * restartcmd.WAIT_TRIES))

    def test_failure_before_an_update_forgotten_after_it(self):
        # given up before the update, restarted fine after it: exit 0
        self.run_.return_value = "boom"

        def step(n):
            if n == restartcmd.WAIT_TRIES:
                self.run_.return_value = None
                self.update()
        self.on_sleep = step
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.restarted(), [901] * (restartcmd.WAIT_TRIES + 1))
        self.assertTrue(out.endswith("nothing left to restart\n"), out)

    def test_watches_the_file_given(self):
        # cck trigger install --watch FILE: a change to FILE is the update
        other = os.path.join(self.tmp, "other.json")
        with open(other, "w") as f:
            f.write("1")

        def step(n):
            if n == 1:
                with open(other, "a") as f:
                    f.write("22")
        self.on_sleep = step
        out = io.StringIO()
        code = restartcmd.wait("", restarts.Rules(), out, sleep=self.sleep, watch=other)
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(self.restarted(), [901, 901])
        self.assertEqual(out.getvalue().count("plugins changed: looking again"), 1)

    def test_watched_file_missing_then_made(self):
        other = os.path.join(self.tmp, "later.json")
        self.on_sleep = lambda n: open(other, "w").close() if n == 1 else None
        out = io.StringIO()
        code = restartcmd.wait("", restarts.Rules(), out, sleep=self.sleep, watch=other)
        self.assertEqual((code, self.restarted()), (0, [901, 901]), out.getvalue())

    def test_skip_is_not_a_failure(self):
        # busy again when read just before the restart, idle a minute later
        self.now = [session(1, version="2.1.346", state="busy"), session(3)]

        def idle(n):
            self.now = None
        self.on_sleep = idle
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.restarted(), [901])
        self.assertIn("skipped: s1 is busy now: not restarted", out)
        self.assertEqual(self.sleeps, [W, 2])

    def test_sessions_unknown_gives_up(self):
        self.ss = UNKNOWN
        code, out = self.wait()
        self.assertEqual(code, 1)
        self.assertEqual(self.looks, restartcmd.WAIT_UNKNOWN)
        self.assertEqual(self.sleeps, [W] * (restartcmd.WAIT_UNKNOWN - 1))
        self.assertEqual(out.count("sessions unknown (claude agents"), 1)   # said once
        self.assertIn("sessions unknown 5 times in a row: giving up", out)

    def test_unknown_count_starts_again_after_a_good_look(self):
        real, bad = self.ss, {1, 2, 3, 4, 6, 7, 8, 9}

        def look(n):
            self.ss = UNKNOWN if n in bad else real
            if n == 5:
                self.ss[0].state = "busy"
            if n == 10:
                self.ss[0].state = "idle"
        self.on_look = look
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.restarted(), [901])

    def test_update_during_the_last_look_looks_again(self):
        self.ss[0].version = "2.1.347"   # nothing to do at first

        def look(n):
            if n == 1:   # an update lands while this look reads the sessions
                self.update()
                self.ss[0].version = "2.1.346"
        self.on_look = look
        orig = restarts.plan_all

        def plan_all(sessions, **kw):   # the first look still saw the old sessions
            return orig([session(1), session(3)] if self.looks == 1 else sessions, **kw)
        with mock.patch.object(restarts, "plan_all", side_effect=plan_all):
            code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.restarted(), [901])
        self.assertIn("plugins changed: looking again", out)

    def test_second_run_while_one_waits(self):
        lock, other = restartcmd._take_lock()
        self.assertIsNone(other)
        self.addCleanup(lock.close)
        code, out = self.wait()
        self.assertEqual(code, 0)
        self.assertEqual(self.restarted(), [])
        self.assertEqual(self.looks, 0)
        self.assertIn("another cck restart --wait runs (pid %d)" % os.getpid(), out)
        lock.close()
        code, out = self.wait()   # the lock is free again once the first ends
        self.assertEqual((code, self.restarted()), (0, [901]))

    def test_lock_freed_when_it_ends(self):
        self.assertEqual(self.wait()[0], 0)
        lock, other = restartcmd._take_lock()
        self.assertIsNone(other)
        lock.close()

    def test_waiting_state_logged_when_it_changes(self):
        self.ss[0].state = "busy"

        def step(n):
            if n == 3:
                self.ss[1].state, self.ss[1].version = "busy", "2.1.346"
            if n == 5:
                self.ss[0].state = self.ss[1].state = "idle"
        self.on_sleep = step
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("waiting for busy: s1 (busy)\n"), 1)
        self.assertEqual(out.count("waiting for busy: s1 (busy), s3 (busy)\n"), 1)

    def test_waiting_state_said_again_after_a_restart(self):
        # between restart lines, what it still waits for is said again
        self.ss[0].state = "busy"
        self.ss[1].version = "2.1.346"

        def step(n):
            if n == 2:
                self.ss[0].state = "idle"
        self.on_sleep = step
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.restarted(), [903, 901])
        self.assertEqual(out.count("waiting for busy: s1 (busy)\n"), 2)

    def test_not_known_yet_alone_does_not_keep_it_waiting(self):
        # s3's skill diff is never made (a new session that never got a message): said
        # once, and the run ends (a service that never ends otherwise)
        self.ss = [session(1), session(3, pending=None)]
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("not known yet: s3"), 1)
        self.assertEqual((self.restarted(), self.sleeps), ([], []))
        self.assertTrue(out.endswith("nothing left to restart\n"), out)

    def test_not_known_yet_restarted_if_known_while_it_waits(self):
        # s1 busy keeps it waiting; s3 becomes known meanwhile and is restarted
        self.ss = [session(1, version="2.1.346", state="busy"), session(3, pending=None)]

        def step(n):
            if n == 1:
                self.ss[1].pending = {"+": 1, "-": 0, "?": 0}
            if n == 3:
                self.ss[0].state = "idle"
        self.on_sleep = step
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("not known yet: s3"), 1)
        self.assertNotIn("waiting for not known yet", out)
        self.assertEqual(self.restarted(), [903, 901])

    def test_not_known_yet_said_once_while_busy_waits(self):
        self.ss = [session(1, version="2.1.346", state="busy"), session(3, pending=None)]
        self.on_sleep = lambda n: setattr(self.ss[0], "state", "idle") if n == 4 else None
        code, out = self.wait()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("not known yet: s3"), 1)
        self.assertEqual(self.restarted(), [901])

    def test_waits_while_held_back(self):
        since = int((time.time() - 3 * 60) * 1000)
        for x in self.ss:
            x.state_since_ms, x.transcript, x.started_at_ms = since, "/t.jsonl", 0
        self.enterContext(mock.patch.object(sources, "pending_schedules", return_value=[]))

        def longer(n):
            self.ss[0].state_since_ms = int((time.time() - 30 * 60) * 1000)
        self.on_sleep = longer
        out = io.StringIO()
        code = restartcmd.wait("", restarts.Rules(unattended=True), out, sleep=self.sleep)
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("waiting for held back: s1 (idle 3 min", out.getvalue())
        self.assertEqual((self.restarted(), self.sleeps), ([901], [W, 2]))

    def test_log_state_ignores_numbers(self):
        out = io.StringIO()
        log = restartcmd._Log(out)
        for text in ("held back: s1 (idle 3 min)", "held back: s1 (idle 4 min)",
                     "held back: s1 (idle 4 min)", "busy: s1", "", "", "busy: s1"):
            log.state(text)
        lines = [ln.split(" ", 1)[1] for ln in out.getvalue().splitlines()]
        self.assertEqual(lines, ["held back: s1 (idle 3 min)", "busy: s1", "busy: s1"])
        self.assertRegex(out.getvalue(), r"^\d\d:\d\d:\d\d held back")


class WaitOptionsTest(Base):
    def cmd(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        args = cli.build_parser().parse_args(["restart", *argv])
        with mock.patch.object(restartcmd, "wait", return_value=0) as w:
            code = restartcmd.main(args, out, err)
        return code, err.getvalue(), w.called

    def test_wait_needs_yes_and_no_dry_run_or_json(self):
        for argv in (("--wait",), ("--wait", "--yes", "--dry-run"),
                     ("--wait", "--yes", "--json"), ("--wait", "--dry-run")):
            code, err, called = self.cmd(*argv)
            self.assertEqual((code, called), (2, False), argv)
            self.assertIn("--wait needs --yes", err)
        self.assertEqual(self.cmd("--wait", "--yes")[::2], (0, True))

    def test_watch_needs_wait(self):
        for argv in (("--watch", "/f"), ("--watch", "/f", "--yes"),
                     ("--watch", "/f", "--dry-run")):
            code, err, called = self.cmd(*argv)
            self.assertEqual((code, called), (2, False), argv)
            self.assertIn("--watch works only with --wait", err)

    def test_watch_given_to_wait(self):
        args = cli.build_parser().parse_args(["restart", "--wait", "--yes", "--watch",
                                              "rel/f.json"])
        with mock.patch.object(restartcmd, "wait", return_value=0) as w:
            self.assertEqual(restartcmd.main(args, io.StringIO(), io.StringIO()), 0)
        self.assertEqual(w.call_args[1]["watch"], os.path.abspath("rel/f.json"))
        args = cli.build_parser().parse_args(["restart", "--wait", "--yes"])
        with mock.patch.object(restartcmd, "wait", return_value=0) as w:
            restartcmd.main(args, io.StringIO(), io.StringIO())
        self.assertIsNone(w.call_args[1]["watch"])


if __name__ == "__main__":
    unittest.main()
