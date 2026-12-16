"""Which plugin copy a running session loaded (Claude Code's .in_use/<pid> marks), and
a restart reason when it is not the installed one."""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, run
from test_resolve_sessions import RELOAD_AT, _reload_records

from cck import inventory, resolve, restarts, sources
from cck.model import UNKNOWN

PID, START = 4242, "279901795"   # the fixture's SID_HOME session file
SP = "superpowers@" + F.MKT
RELOAD_T = datetime.datetime.fromisoformat(RELOAD_AT.replace("Z", "+00:00")).timestamp()


class PluginLoadsTest(Base):
    def setUp(self):
        super().setUp()
        self.cache = self.fx.path(".claude", "plugins", "cache", F.MKT, "superpowers")
        self.new = os.path.join(self.cache, "7.0.2")   # installed

    def mark(self, copy, t, start=START, pid=PID):
        path = os.path.join(copy, ".in_use", str(pid))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "procStart": start}, f)
        os.utime(path, (t, t))
        self.changed()

    def old_copy(self, t):
        old = os.path.join(self.cache, "7.0.1")
        os.makedirs(os.path.join(old, ".claude-plugin"), exist_ok=True)
        self.mark(old, t)
        return old

    def written_at(self, t):
        """When the installed copy was put on disk."""
        for p in (os.path.join(self.new, "skills"),
                  os.path.join(self.new, ".claude-plugin", "plugin.json")):
            if os.path.exists(p):
                os.utime(p, (t, t))
        self.changed()

    def home_detail(self):
        return self.detail(F.SID_HOME)

    def test_old_copy_is_a_restart_reason(self):
        self.mark(self.new, 1000)            # the start loaded 7.0.2 ...
        self.old_copy(2000)                  # ... newest mark: it runs 7.0.1 now
        d = self.home_detail()
        self.assertEqual(d.plugin_loads[SP],
                         {"loaded": "7.0.1", "installed": "7.0.2", "stale": True})
        self.assertEqual(d.session.plugin_restart, ["superpowers 7.0.1 → 7.0.2"])
        self.assertIn("superpowers 7.0.1 → 7.0.2", restarts.reasons(d.session))
        # still a reason while the skill diff is unknown, never while loading
        d.session.pending = UNKNOWN
        self.assertEqual(restarts.reasons(d.session), ["superpowers 7.0.1 → 7.0.2"])
        self.assertIsNone(restarts.reasons(d.session, loading=True))
        _, text = run(["sessions"])
        self.assertIn("superpowers 7.0.1 (7.0.2 installed)", text)
        # TUI: the plugin row and the header line
        inv = inventory.build(self.fx.home, UNKNOWN, d, mcp=[], hooks=[])
        n = next(x for x in inv.plugins if x.key == "plugins/" + SP)
        self.assertEqual(n.state_short, "restart")
        self.assertIn("old copy", n.state)
        self.assertIn("version 7.0.1 (7.0.2 installed)", n.note)
        self.assertIn("1 plugin on an old copy", inv.headline)
        self.assertIn(resolve.PLUGIN_OLD_TEXT % "superpowers 7.0.1 → 7.0.2", text)

    def test_untrusted_version_cleaned_in_cck_sessions(self):
        evil = os.path.join(self.cache, "7\x1b[2J.0")
        os.makedirs(evil)
        self.mark(evil, 2000)
        _, text = run(["sessions"])
        self.assertNotIn("\x1b", text)
        self.assertIn("superpowers 7", text)

    def test_installed_copy_newest_is_not_a_reason(self):
        self.old_copy(1000)
        self.mark(self.new, 2000)            # a later load (background update) took 7.0.2
        d = self.home_detail()
        self.assertEqual(d.plugin_loads[SP]["loaded"], "7.0.2")
        self.assertEqual(d.session.plugin_restart, [])
        _, text = run(["sessions"])
        self.assertIn("superpowers 7.0.2  ", text)

    def test_no_mark_or_another_process_is_unknown(self):
        for start in (None, "999"):          # none, then pid reused by another process
            if start:
                self.old_copy(1000)
                self.mark(os.path.join(self.cache, "7.0.1"), 1000, start=start)
            d = self.home_detail()
            self.assertEqual(d.plugin_loads[SP], {"loaded": UNKNOWN, "installed": "7.0.2",
                                                  "stale": False}, start)
            self.assertEqual(d.session.plugin_restart, [])
            _, text = run(["sessions"])
            self.assertIn("superpowers unknown (7.0.2 installed)", text)
            self.assertNotIn("unknown for ", text)   # said on the e page only
            self.assertRegex("\n".join(resolve.plugin_loads_lines(d)), r"unknown for .*superpowers")
            self.assertNotIn("superpowers 7.0.2  ", text)   # never the installed one

    def append_reload(self, records):
        with open(self.fx.transcript(self.home_dir(), F.SID_HOME), "a",
                  encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in records)
        self.changed()

    def home_dir(self):
        return self.fx.home

    def test_reload_after_the_mark_loaded_the_installed_copy(self):
        self.old_copy(RELOAD_T - 600)
        self.written_at(RELOAD_T - 300)      # 7.0.2 was on disk at the reload
        self.append_reload(_reload_records(self.home_dir(), F.SID_HOME, RELOAD_AT))
        d = self.home_detail()
        self.assertEqual(d.session.reloaded_at, RELOAD_AT)
        self.assertEqual(d.plugin_loads[SP]["loaded"], "7.0.2")
        self.assertEqual(d.session.plugin_restart, [])

    def test_reload_before_the_install_still_old(self):
        self.old_copy(RELOAD_T - 600)
        self.written_at(RELOAD_T + 300)      # 7.0.2 came after the reload
        self.append_reload(_reload_records(self.home_dir(), F.SID_HOME, RELOAD_AT))
        d = self.home_detail()
        self.assertEqual(d.plugin_loads[SP], {"loaded": UNKNOWN, "installed": "7.0.2",
                                              "stale": True})
        self.assertEqual(d.session.plugin_restart, ["superpowers unknown → 7.0.2"])

    def test_refused_reload_does_not_count(self):
        self.old_copy(RELOAD_T - 600)
        self.written_at(RELOAD_T - 300)
        recs = _reload_records(self.home_dir(), F.SID_HOME, RELOAD_AT)
        recs[-1]["content"] = ("<local-command-stdout>/reload-plugins isn't available over "
                               "a remote connection in this session.</local-command-stdout>")
        self.append_reload(recs)
        d = self.home_detail()
        self.assertIsNone(d.session.reloaded_at)
        self.assertEqual(d.session.plugin_restart, ["superpowers 7.0.1 → 7.0.2"])

    def test_refused_reload_keeps_an_earlier_one(self):
        earlier = "2026-12-01T10:20:00.000Z"
        self.append_reload(_reload_records(self.home_dir(), F.SID_HOME, earlier))
        recs = _reload_records(self.home_dir(), F.SID_HOME, RELOAD_AT, n=950)
        recs[-1]["content"] = "<local-command-stdout>no</local-command-stdout>"
        self.append_reload(recs)
        t = self.fx.transcript(self.home_dir(), F.SID_HOME)
        self.assertEqual(sources.last_plugin_reload(t), earlier)


class CopiesTest(Base):
    def test_same_plugin(self):
        same = resolve._same_plugin
        self.assertTrue(same("/c/m/sp/7.0.1", "/c/m/sp/7.0.2", False))
        self.assertFalse(same("/c/m/other/7.0.1", "/c/m/sp/7.0.2", False))
        self.assertTrue(same("/s/a/kit", "/s/a/kit~g2", True))
        self.assertTrue(same("/s/a/kit~g3", "/s/a/kit~g2", True))
        self.assertFalse(same("/s/a/kit-x", "/s/a/kit~g2", True))

    def test_update_text(self):
        t = resolve.plugin_update_text
        self.assertEqual(t("p", {"loaded": "13c93bde72a6", "installed": "03ee161f621d",
                                 "stale": True}), "p 13c93bd → 03ee161")
        self.assertEqual(t("p", {"loaded": "1.0", "installed": "1.0", "stale": True}),
                         "p 1.0 → 1.0 (new copy)")
        v = resolve.loaded_version_text
        self.assertEqual(v({"loaded": "1.0", "installed": "1.0", "stale": False}), "1.0")
        self.assertEqual(v({"loaded": UNKNOWN, "installed": "1.0", "stale": False}),
                         "unknown (1.0 installed)")
