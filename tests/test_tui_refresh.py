"""Automatic refresh: changed files show up without r, in place."""

import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, goto_plugin, select_item  # noqa: E402
from cck import tui  # noqa: E402


class PollTest(Base):
    def app_at_superpowers(self):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        goto_plugin(app, F.SUPERPOWERS)
        return app

    def write_local(self, value):
        path = os.path.join(self.server, ".claude", "settings.local.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("enabledPlugins", {})[F.SUPERPOWERS] = value
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))   # a new mtime
        self.changed()

    def test_settings_change_shows_without_r(self):
        app = self.app_at_superpowers()
        app.render(24, 80)
        self.assertEqual(app.poll(now=100), [])       # first look: the baseline
        self.assertEqual(app.poll(now=200), [])       # nothing changed
        self.write_local(False)
        self.assertEqual(app.poll(now=201), [])       # within 2 s: not yet
        self.assertEqual(app.poll(now=300), ["settings"])
        app.render(24, 80)
        row = app.selected_row()
        self.assertEqual(row["node"].target.plugin.id, F.SUPERPOWERS)   # still selected
        self.assertIs(row["node"].target.effective, False)
        self.assertEqual(app.focus, "right")
        self.assertIn("off here", row["text"])

    def test_toggle_does_not_reload_everything(self):
        app = self.app_at_superpowers()
        calls = len(self.fx.argv_calls())
        app.handle_key("o")
        self.changed()
        new = [c["argv"][:2] for c in self.fx.argv_calls()[calls:]]
        self.assertEqual(new[0], ["plugin", "disable"])
        self.assertNotIn(["plugin", "list"], new)     # claude plugin list not run again
        self.assertEqual(app.selected_row()["node"].target.plugin.id, F.SUPERPOWERS)
        self.assertEqual(app.poll(now=100), [])       # the change is already shown


class StaleTest(Base):
    def test_old_values_until_new_ones(self):
        loader = tui.Loader(background=True)
        deadline = time.monotonic() + 30
        while loader.overview(self.server) is None and time.monotonic() < deadline:
            time.sleep(0.05)
        old = loader.overview(self.server)
        self.assertIsNotNone(old)
        while loader.pending() and time.monotonic() < deadline:
            time.sleep(0.05)
        loader.refresh()
        self.assertIsNotNone(loader.overview(self.server))   # never None again
        self.assertNotIn("plugins", loader.busy())           # no spinner
        while loader.pending() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNotNone(loader.overview(self.server))

    def test_old_value_kept_over_two_quick_refreshes(self):
        """A busy session changes its transcript every poll: a refresh
        that comes while the job started by the last one still runs must
        keep the value from before, not show nothing until it is quiet."""
        import threading
        loader = tui.Loader(background=True)
        loader._get(("slow",), lambda: "old")
        deadline = time.monotonic() + 10
        while loader.pending() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(loader._get(("slow",), lambda: "x"), "old")
        gate = threading.Event()

        def slow():
            gate.wait(10)
            return "new"
        loader.refresh()
        self.assertEqual(loader._get(("slow",), slow), "old")   # still running
        loader.refresh()                                         # the next poll
        try:
            self.assertEqual(loader._get(("slow",), slow), "old")
            self.assertNotIn("slow", loader.busy())
        finally:
            gate.set()
        while loader.pending() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(loader._get(("slow",), slow), "new")


class BusySessionTest(Base):
    """A refresh while a session works: the new session list arrives
    before its new details, so the shown details hold other Session
    objects for the same sessions. The session view must still show them,
    and take the new details once they arrive."""

    def app_at_bg(self):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        self.assertIsNotNone(app.current_detail())
        return app

    def test_detail_found_by_session_id(self):
        import copy
        app = self.app_at_bg()
        new = [copy.copy(s) for s in app.sessions]           # the refreshed list
        app.loader.sessions = lambda: new
        app._sync()
        self.assertIs(app.current()["session"], [s for s in new
                                                 if s.session_id == F.SID_BG][0])
        d = app.current_detail()
        self.assertIsNotNone(d)                               # old details still shown
        self.assertEqual(d.session.session_id, F.SID_BG)
        self.assertNotIn("unknown", app.right_rows(100)[0]["text"]
                         if app.right_rows(100) else "")

    def test_new_details_replace_old_ones(self):
        import copy
        app = self.app_at_bg()
        old = app.details
        new = [copy.copy(d) for d in old]
        app.loader.session_details = lambda: new
        app._sync()
        self.assertIs(app.details, new)


if __name__ == "__main__":
    unittest.main()
