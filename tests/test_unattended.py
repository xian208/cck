"""cck restart for a timer: what holds a session back (unsent text in its input box,
a short idle, a /loop wakeup or session cron job to come), read from a claude's screen
and its transcript."""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import Base

from cck import remote, restarts, sources
from cck.model import UNKNOWN, Session

RULE = "\x1b[38;5;244m" + "─" * 60 + "\x1b[39m"
NBSP = " "


def screen(*box, above=("● done",), below=("  ⏸ manual mode on",)):
    """A claude screen as tmux capture-pane -e shows it (as seen on 2.1.350)."""
    return "\n".join(list(above) + [RULE] + list(box) + [RULE] + list(below))


class InputBoxTest(unittest.TestCase):
    def test_empty_placeholder_or_suggestion(self):
        for box in ("\x1b[39m❯" + NBSP + " \x1b[2mTry \"edit <filepath> to…\"\x1b[0m",
                    "\x1b[39m❯" + NBSP + " \x1b[2mstop the tock loop\x1b[0m",
                    "\x1b[39m❯" + NBSP, "❯ ", "❯ \x1b[2mdim\x1b[m",
                    "❯ \x1b[38;5;2;2mdim green\x1b[0m"):
            self.assertEqual(remote.parse_input_box(screen(box)), remote.BOX_EMPTY, box)

    def test_typed_text(self):
        for box in (("\x1b[39m❯" + NBSP + "hello draft",),
                    # typed text that reads like the placeholder is still typed
                    ("\x1b[39m❯" + NBSP + "Try \"edit <filepath> to",),
                    ("❯ first line", "  second line"),
                    ("❯ ", "  only the second line"),
                    ("❯ [Pasted text #1 +12 lines]",),
                    # a bare ESC[m ends the dim part too
                    ("❯ \x1b[2mTry\x1b[m typed",),
                    # a 2 inside a colour code is not dim
                    ("❯ \x1b[38;5;2mhello draft\x1b[0m",),
                    ("❯ \x1b[38;2;100;100;100mhello draft",),
                    ("❯ \x1b[48;5;2;1mhello draft",),
                    ("❯ \x1b[38:5:2mhello draft",)):
            self.assertEqual(remote.parse_input_box(screen(*box)), remote.BOX_TEXT, box)

    def test_no_box_cannot_be_read(self):
        dialog = "\n".join([RULE, " Create file", " note.txt", "╌" * 60, "  1 hi",
                            " Do you want to create note.txt?", " ❯ 1. Yes", "   3. No"])
        for text in (dialog, "", "plain shell $ ", screen("  no prompt sign")):
            self.assertIsNone(remote.parse_input_box(text), text)

    def test_the_last_box_counts(self):
        # an earlier message echoed in the conversation is not the box
        text = screen("❯ ", above=("\x1b[48;5;236m❯\x1b[39m /loop 30m tick", RULE,
                                   "❯ old text", RULE, "● tick"))
        self.assertEqual(remote.parse_input_box(text), remote.BOX_EMPTY)


def _use(ts, name, inp, uid):
    return {"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": uid, "name": name, "input": inp}]}}


def _result(ts, uid, text):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": uid, "content": text}]}}


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


class SchedulesTest(Base):
    NOW = 1_800_000_000

    def write(self, recs):
        path = self.fx.path("sched.jsonl")
        with open(path, "w", encoding="utf-8") as f:   # compact, as Claude Code writes
            f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in recs)
        self.changed()
        return path

    def pending(self, recs, since=0):
        return sources.pending_schedules(self.write(recs), since, self.NOW)

    def test_loop_wakeup(self):
        t = self.NOW - 300
        wake = [_use(_iso(t), "ScheduleWakeup", {"delaySeconds": 1200, "prompt": "/loop x"},
                     "w1"), _result(_iso(t), "w1", "Next wakeup scheduled for 07:38:00")]
        self.assertEqual(len(self.pending(wake)), 1)
        self.assertIn("a /loop wakeup at ", self.pending(wake)[0])
        # it was due long ago and nothing came after it: the loop ended
        self.assertEqual(sources.pending_schedules(self.write(wake), 0, self.NOW + 3600), [])
        for inp in ({"stop": True}, {"stop": True, "delaySeconds": 3600}):
            stop = wake + [_use(_iso(t + 10), "ScheduleWakeup", inp, "w2")]
            self.assertEqual(self.pending(stop), [], inp)
        # made by an earlier process of the same conversation: gone with it
        self.assertEqual(self.pending(wake, since=t + 1), [])

    def test_session_cron_job(self):
        t = self.NOW - 600
        made = [_use(_iso(t), "CronCreate", {"cron": "*/30 * * * *", "prompt": "tick",
                                              "recurring": True}, "c1"),
                _result(_iso(t), "c1", "Scheduled recurring job 7633c3ea (Every 30 minutes). "
                        "Session-only (not written to disk, dies when Claude exits).")]
        self.assertEqual(self.pending(made), ["session cron job 7633c3ea"])
        gone = made + [_use(_iso(t + 5), "CronDelete", {"id": "7633c3ea"}, "c2"),
                       _result(_iso(t + 5), "c2", "Cancelled job 7633c3ea.")]
        self.assertEqual(self.pending(gone), [])
        other = made + [_use(_iso(t + 5), "CronDelete", {"id": "ffff0000"}, "c3"),
                        _result(_iso(t + 5), "c3", "No job ffff0000.")]
        self.assertEqual(self.pending(other), ["session cron job 7633c3ea"])
        failed = made + [_use(_iso(t + 5), "CronDelete", {"id": "7633c3ea"}, "c4"),
                         _result(_iso(t + 5), "c4", "No job with id 7633c3ea.")]
        self.assertEqual(self.pending(failed), ["session cron job 7633c3ea"])

    def test_durable_or_fired_one_shot_job_does_not_count(self):
        t = self.NOW - 600
        durable = [_use(_iso(t), "CronCreate", {"cron": "0 9 * * *", "prompt": "a",
                                                 "durable": True}, "d1"),
                   _result(_iso(t), "d1", "Scheduled recurring job 11112222. Saved to "
                           ".claude/scheduled_tasks.json.")]
        self.assertEqual(self.pending(durable), [])
        once = [_use(_iso(t), "CronCreate", {"cron": "5 7 17 12 *", "prompt": "check CI",
                                              "recurring": False}, "o1"),
                _result(_iso(t), "o1", "Scheduled one-shot job 33334444. Session-only.")]
        self.assertEqual(self.pending(once), ["session cron job 33334444"])
        fired = once + [{"type": "user", "timestamp": _iso(t + 60),
                         "message": {"role": "user", "content": "check CI"}}]
        self.assertEqual(self.pending(fired), [])
        queued = once + [{"type": "attachment", "timestamp": _iso(t + 60), "attachment": {
            "type": "queued_command", "prompt": "check CI"}}]
        self.assertEqual(self.pending(queued), [])

    def test_missing_result_counts_and_unreadable_is_unknown(self):
        t = self.NOW - 60
        self.assertEqual(self.pending([_use(_iso(t), "CronCreate", {"prompt": "x"}, "z")]),
                         ["session cron job (id unknown)"])
        self.assertIs(sources.pending_schedules(self.fx.path("nope.jsonl"), 0), UNKNOWN)


class HoldTest(Base):
    NOW = 1_800_000_000

    def setUp(self):
        super().setUp()
        self.enterContext(unittest.mock.patch.object(remote, "bridge_of", return_value=None))
        self.todo = []
        self.enterContext(unittest.mock.patch.object(
            sources, "pending_schedules", side_effect=lambda *a: self.todo))

    def s(self, idle_min=30, **kw):
        x = Session(session_id="a", short_id="a", cwd="/w", state="idle", pid=901,
                    tmux="0:@0.%1", transcript="/t.jsonl", started_at_ms=0,
                    state_since_ms=int((self.NOW - idle_min * 60) * 1000))
        for k, v in kw.items():
            setattr(x, k, v)
        return x

    def hold(self, x, **kw):
        return restarts.hold(x, restarts.Rules(**kw), now=self.NOW)

    def test_unsent_text_always(self):
        self.box.return_value = remote.BOX_TEXT
        self.assertEqual(self.hold(self.s()), "unsent text in its input box")
        self.assertEqual(self.hold(self.s(), unattended=True), "unsent text in its input box")

    def test_unreadable_box_only_unattended(self):
        self.box.return_value = None
        self.assertIsNone(self.hold(self.s()))
        self.assertEqual(self.hold(self.s(), unattended=True), "its input box cannot be read")

    def test_remote_control_session_has_no_box_here(self):
        self.box.return_value = None
        with unittest.mock.patch.object(remote, "bridge_of", return_value={"pid": 700}):
            self.assertIsNone(self.hold(self.s(), unattended=True))

    def test_idle_long_enough(self):
        u = dict(unattended=True)
        self.assertIsNone(self.hold(self.s(idle_min=11), **u))
        self.assertIsNone(self.hold(self.s(idle_min=10), **u))   # exactly the limit
        self.assertEqual(self.hold(self.s(idle_min=5), **u), "idle 5 min, less than 10")
        self.assertIsNone(self.hold(self.s(idle_min=5), idle_minutes=2, **u))
        self.assertIsNone(self.hold(self.s(idle_min=5)))   # not unattended: no wait
        self.assertEqual(self.hold(self.s(state_since_ms=UNKNOWN), **u),
                         "how long it has been idle is unknown")

    def test_scheduled_work(self):
        self.todo = ["a /loop wakeup at 07:38"]
        self.assertEqual(self.hold(self.s(), unattended=True), "has a /loop wakeup at 07:38")
        self.todo = UNKNOWN
        self.assertEqual(self.hold(self.s(), unattended=True), "its transcript cannot be read")
        self.assertEqual(self.hold(self.s(transcript=None), unattended=True),
                         "its transcript cannot be read")
