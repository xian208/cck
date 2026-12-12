"""Background loading of the TUI: the threaded Loader, placeholders while
data loads and the tok column while "plugin details" runs."""

import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto, select_item

from cck import model as M
from cck import resolve, tui

W, H = 120, 30


def wait_idle(loader, app=None, limit=20.0, but=()):
    """Until nothing loads (but the jobs named in but), rendering
    meanwhile (a render starts the jobs the view needs, e.g. tokens once
    the plugins are in)."""
    end = time.monotonic() + limit
    while True:
        seen = loader.version   # as tui.run: a job that ended meanwhile
        if app is not None:     # may let the view start another one
            app.render(H, W)
        busy = [b for b in loader.busy() if b not in but]
        if not busy and loader.version == seen and (
                app is None or app._restore is None or not loader.pending()):
            return
        if time.monotonic() > end:
            raise AssertionError("still loading: %s" % busy)
        time.sleep(0.01)


def _started():
    th = threading.Thread(target=lambda: None)
    th.start()
    return th


class Gate:
    """Wraps a function so that it blocks until open() is called."""

    def __init__(self, fn):
        self.fn, self.event, self.calls = fn, threading.Event(), 0

    def __call__(self, *a, **k):
        self.calls += 1
        if not self.event.wait(20):
            raise AssertionError("gate never opened")
        return self.fn(*a, **k)

    def open(self):
        self.event.set()


class BackgroundBase(Base):
    """Loader(background=True) without the startup prefetch threads, so no
    thread outlives the test."""

    def setUp(self):
        super().setUp()
        for name in ("prefetch_list", "prefetch_bundled"):
            p = mock.patch.object(resolve, name, lambda *a, **k: _started())
            p.start()
            self.addCleanup(p.stop)

    def loader(self):
        loader = tui.Loader(background=True)
        self.addCleanup(wait_idle, loader)
        return loader


class LoaderThreadTest(BackgroundBase):
    def test_one_call_per_key_from_many_threads(self):
        loader = self.loader()
        calls, gate = [], threading.Event()

        def slow():
            calls.append(1)
            gate.wait(5)
            return "value"
        got = []
        threads = [threading.Thread(target=lambda: got.append(loader._get(("x",), slow)))
                   for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(got, [None] * 16)          # nothing ready yet, nobody waits
        self.assertEqual(loader.busy(), [])        # "x" is not a LOADING kind
        v = loader.version
        gate.set()
        wait_until = time.monotonic() + 5
        while loader._get(("x",), slow) is None and time.monotonic() < wait_until:
            time.sleep(0.01)
        self.assertEqual(loader._get(("x",), slow), "value")
        self.assertEqual(len(calls), 1)
        self.assertGreater(loader.version, v)      # the UI repaints on this

    def test_error_reaches_the_ui_thread(self):
        loader = self.loader()

        def boom():
            raise RuntimeError("broken data")
        try:
            loader._get(("sessions",), boom)   # raises if the thread was quick
        except RuntimeError:
            pass
        wait_idle(loader)
        with self.assertRaisesRegex(RuntimeError, "broken data"):
            loader._get(("sessions",), boom)

    def test_failed_session_job_leaves_keys_working(self):
        # A failing diffs (or list) job is shown, as unknown plus a status
        # message, and q still quits; before, every key re-raised it.
        for target in ("session_details", "session_list"):
            with self.subTest(target), mock.patch.object(
                    resolve, target, side_effect=RuntimeError("broken " + target)):
                app = tui.App(self.home, self.loader())
                wait_idle(app.loader, app)
                text = "\n".join(app.render(H, W))
                self.assertNotIn("render error", text)
                self.assertIn("broken " + target, text)
                app.handle_key("j")
                app.handle_key("q")
                self.assertTrue(app.done)

    def test_reset_drops_old_jobs(self):
        loader = self.loader()
        gate = Gate(lambda: "old")
        loader._get(("plugins", "/x"), gate)
        self.assertEqual(loader.busy(), ["plugins"])
        loader.reset()
        self.assertEqual(loader.busy(), [])
        gate.open()
        loader._get(("plugins", "/x"), lambda: "new")
        wait_idle(loader)
        self.assertEqual(loader._get(("plugins", "/x"), lambda: "newer"), "new")


class PlaceholderTest(BackgroundBase):
    def test_frame_first_then_data(self):
        gates = {name: Gate(getattr(resolve, name))
                 for name in ("session_list", "session_details", "overview")}
        for name, gate in gates.items():
            p = mock.patch.object(resolve, name, gate)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: [g.open() for g in gates.values()])
        loader = self.loader()
        start = time.monotonic()
        app = tui.App(self.home, loader)
        lines = app.render(H, W)
        self.assertLess(time.monotonic() - start, 1.0)
        text = "\n".join(lines)
        self.assertIn("loading sessions", lines[0])      # header with spinner
        self.assertIn(lines[0][6], tui.SPINNER)
        self.assertIn("Project · home · ~", lines[1])     # line 1 at once
        self.assertIn("│  loading…", text)               # right pane
        self.assertIn("  loading…", text)                # left pane SESSIONS
        self.assertNotIn("unknown", text.split("├")[0])  # no false "unknown"
        # Keys work while loading, and q quits at once.
        app.handle_key("j")
        app.handle_key("q")
        self.assertTrue(app.done)

        gates["session_list"].open()
        end = time.monotonic() + 5
        while "sessions" in loader.busy() and time.monotonic() < end:
            time.sleep(0.01)
        text = "\n".join(app.render(H, W))
        self.assertIn("ubuntu-77", text)                 # list shown, diffs pending:
        rows = [x for x in app.items if x["kind"] == "session"]
        self.assertTrue(rows)
        self.assertFalse(any(x["attention"] for x in rows))   # no "!" yet
        select_item(app, "session", lambda it: True)
        self.assertIn("checking what a restart would change", app.detail_text(W))
        self.assertIn("loading diffs", app.render(H, W)[0])

        gates["session_details"].open()
        gates["overview"].open()
        wait_idle(loader, app)
        lines = app.render(H, W)
        text = "\n".join(lines)
        self.assertNotIn("loading", text)
        self.assertNotIn("checking", text)
        # the diffs are in: the session that needs a restart gets its "!"
        self.assertTrue(any(x["attention"] for x in app.items if x["kind"] == "session"))
        self.assertIn("Skills (", text)
        self.assertIn("restart needed", text)
        self.assertEqual(lines[0].count("─") + len("┌ cck ┐"), W)

    def test_session_view_while_diffs_load(self):
        gate = Gate(resolve.session_details)
        p = mock.patch.object(resolve, "session_details", gate)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(gate.open)
        loader = self.loader()
        app = tui.App(self.home, loader)
        end = time.monotonic() + 5
        while not any(it["kind"] == "session" for it in app.items) and \
                time.monotonic() < end:
            app.render(H, W)
            time.sleep(0.01)
        app.left_sel = next(i for i, it in enumerate(app.items) if it["kind"] == "session")
        text = "\n".join(app.render(H, W))
        self.assertIn("loading skills…", text)
        self.assertIn("checking what a restart would change", text)   # bottom panel
        gate.open()
        wait_idle(loader, app)
        self.assertNotIn("loading", "\n".join(app.render(H, W)))


class ReloadTest(BackgroundBase):
    def test_reload_keeps_the_selection(self):
        # r is mostly used to re-check a session: the same session and row
        # are selected again once the reloaded data has them.
        loader = self.loader()
        app = tui.App(self.home, loader)
        wait_idle(loader, app)
        app.left_sel = next(i for i, it in enumerate(app.items) if it["kind"] == "session"
                            and it["session"].session_id == F.SID_BG)
        app.focus = "right"
        wait_idle(loader, app)
        goto(app, "Skills", width=80)
        app.handle_key("enter")
        rows = app.right_rows(80)
        app.right_sel = max(i for i, r in enumerate(rows) if r["sel"])
        want = rows[app.right_sel].get("key")
        gate = Gate(resolve.session_list)
        p = mock.patch.object(resolve, "session_list", gate)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(gate.open)
        app.handle_key("r")
        self.assertEqual(app.status, "reloading…")   # not "reloaded" yet
        app.render(H, W)
        self.assertEqual(app.status, "reloading…")
        gate.open()
        wait_idle(loader, app)
        self.assertEqual(app.status, "reloaded")
        self.assertEqual(app.current()["session"].session_id, F.SID_BG)
        app.right_rows(80)
        self.assertEqual(app.inv_path(), ["skills"])      # the level is kept too
        self.assertEqual(app.selected_row().get("key"), want)


class PendingTokensTest(BackgroundBase):
    def test_tokens_pending_never_zero(self):
        self.assertEqual(tui.fmt_tokens(tui.PENDING), "…")
        gate = Gate(resolve.prefetch_tokens)
        p = mock.patch.object(resolve, "prefetch_tokens", gate)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(gate.open)
        loader = self.loader()
        app = tui.App(self.home, loader)
        end = time.monotonic() + 10
        while time.monotonic() < end and loader.busy() != ["tokens"]:
            app.render(H, W)
            time.sleep(0.01)
        self.assertEqual(loader.busy(), ["tokens"])
        ov = loader.overview(self.home)
        wait_idle(loader, app, but=("tokens",))
        goto(app, "Skills", width=W)            # the plugins' rows are there
        app.handle_key("enter")
        rows = [r for r in app.right_rows(W) if r["kind"] == "node"
                and isinstance(r["node"].target, tui.PluginState)]
        pending = [r for r in rows if r["node"].target.tokens is tui.PENDING]
        self.assertTrue(pending)
        for r in pending:                       # no number yet, never 0
            if r["node"].at_start == 0 and r["node"].when_used:
                continue    # /context measured it: 0 at start, its tools when used
            self.assertNotRegex(r["text"], r"\s0\s")
        # Built-in plugins already have details (their skill lists).
        builtin = [st for st in ov.states if st.plugin.builtin and st.plugin.installed]
        self.assertTrue(builtin)
        self.assertTrue(all(st.tokens is not tui.PENDING for st in builtin))
        gate.open()
        wait_idle(loader, app)
        ov = loader.overview(self.home)
        self.assertFalse([st for st in ov.states if st.tokens is tui.PENDING])
        full = {st.plugin.id: st.tokens for st in resolve.overview(self.home).states}
        self.assertEqual({st.plugin.id: st.tokens for st in ov.states}, full)

    def test_cached_tokens_never_runs_claude(self):
        n = len(self.fx.argv_calls())
        st = resolve.plugin_states(self.home, with_tokens=False)
        calls = len(self.fx.argv_calls())
        for s in st:
            known, tokens = resolve.cached_tokens(s)
            if s.plugin.installed is not True:
                self.assertEqual((known, tokens), (True, M.UNKNOWN))
        self.assertEqual(len(self.fx.argv_calls()), calls)
        self.assertGreater(calls, n)


if __name__ == "__main__":
    unittest.main()
