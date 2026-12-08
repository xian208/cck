"""Running claude: the allow-list, timeouts and failures, "plugin list"
once per run and per directory, "plugin details" parsing, caching and
concurrency. Real cck modules against the fake HOME and fake claude."""

import json
import os
import shutil
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


class ClaudeTest(Base):
    def test_allow_list(self):
        for bad in (["plugin", "enable", "x"], ["plugin", "details"],
                    ["plugin", "details", "--scope"], ["plugin", "details", "a", "b"],
                    ["plugin", "list"], ["agents"]):
            self.assertRaises(ValueError, sources.run_claude, bad)
        self.assertEqual(self.fx.argv_calls(), [])

    def test_plugin_list(self):
        pl = sources.plugin_list()
        by = {p.id: p for p in pl}
        self.assertEqual(sorted(by), sorted(F.INSTALLED_IDS))
        self.assertEqual(by[F.SUPERPOWERS].version, "7.0.2")
        self.assertEqual(by[F.SUPERPOWERS].name, "superpowers")
        self.assertEqual(by[F.SUPERPOWERS].marketplace, F.MKT)
        self.assertIs(by[F.EASEL].version, M.UNKNOWN)
        self.assertTrue(by[F.EASEL].builtin)
        self.assertIsNone(by[F.EASEL].install_path)
        self.assertTrue(by[F.LEARNING_KIT].synced)
        self.assertFalse(by[F.YSK].enabled)
        self.assertEqual(by[F.CONTEXT7].mcp_servers, ["context7"])
        self.assertEqual(self.fx.argv_calls()[-1]["argv"], ["plugin", "list", "--json"])

    def test_plugin_list_cwd(self):
        sources.plugin_list(cwd=self.fx.projects["server"])
        self.assertEqual(self.fx.argv_calls()[-1]["cwd"], self.fx.projects["server"])

    def test_failures_are_unknown(self):
        for mode in ("fail", "garbage"):
            with self.fx.patched(FAKE_CLAUDE_MODE=mode):
                self.assertIs(sources.plugin_list(), M.UNKNOWN, mode)
                self.assertIs(sources.agents(), M.UNKNOWN, mode)
                self.assertIs(sources.plugin_details("superpowers"), M.UNKNOWN, mode)

    def test_timeout_is_unknown(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="timeout"), \
                mock.patch.object(sources, "DEFAULT_TIMEOUT", 0.5):
            t = time.monotonic()
            self.assertIs(sources.agents(), M.UNKNOWN)
            self.assertIs(sources.run_claude(["plugin", "list", "--json"], timeout=0.3), M.UNKNOWN)
            self.assertLess(time.monotonic() - t, 10)

    def test_missing_executable(self):
        with self.fx.patched(CCK_CLAUDE_BIN=self.fx.path("no-such-claude")):
            self.assertIs(sources.plugin_list(), M.UNKNOWN)
            self.assertIs(sources.agents(), M.UNKNOWN)

    def test_agents(self):
        a = sources.agents()
        self.assertEqual({x["sessionId"] for x in a}, {F.SID_HOME, F.SID_BG})

    def test_plugin_details(self):
        d = sources.plugin_details(F.SUPERPOWERS)
        self.assertEqual(d.name, "superpowers")
        self.assertEqual(d.version, "7.0.2")
        self.assertEqual(d.skills, ["brainstorming", "writing-plans"])
        self.assertEqual(d.always_on_tokens, 848)
        self.assertEqual(d.hooks, 1)
        self.assertEqual(d.lsp_servers, 0)
        self.assertEqual(d.per_component["brainstorming"], ("~40", "~2.1k"))
        self.assertEqual(self.fx.argv_calls()[-1]["argv"], ["plugin", "details", "superpowers"])
        self.assertEqual(sources.plugin_details("learning-kit").always_on_tokens, 1122)
        self.assertIs(sources.plugin_details("pyright-lsp").always_on_tokens, M.NA)
        c7 = sources.plugin_details("context7")
        self.assertEqual((c7.always_on_tokens, c7.mcp_servers, c7.skills), (0, 1, []))
        self.assertIs(sources.plugin_details(F.EASEL), M.UNKNOWN)

    def test_details_cache(self):
        before = self.fx.snapshot()
        d1 = sources.plugin_details("superpowers", "7.0.2")
        cache = self.fx.path(".cache", "cck", "details", "superpowers_7.0.2.txt")
        self.assertTrue(os.path.isfile(cache))
        n = len(self.fx.argv_calls())
        d2 = sources.plugin_details("superpowers", "7.0.2")
        self.assertEqual(len(self.fx.argv_calls()), n)   # served from cache
        self.assertEqual(M.to_jsonable(d1), M.to_jsonable(d2))
        # Different version -> new call.
        sources.plugin_details("superpowers", "7.0.3")
        self.assertEqual(len(self.fx.argv_calls()), n + 1)
        # Corrupt cache -> refetch.
        with open(cache, "w") as f:
            f.write("garbage")
        self.assertEqual(sources.plugin_details("superpowers", "7.0.2").always_on_tokens, 848)
        self.assertEqual(before, self.fx.snapshot())   # nothing outside .cache/cck

    def test_details_parse_k_tokens(self):
        d = sources.parse_plugin_details(
            "x", "x 1\n  Skills (1)  a\n  Always-on:   ~2.1k tok   added\n")
        self.assertEqual(d.always_on_tokens, 2100)
        self.assertIs(d.hooks, M.UNKNOWN)

    def test_details_parse_display_name_header(self):
        d = sources.parse_plugin_details("design", "Design (design) 1.2.0\n  Skills (1)  a\n"
                                         "  Always-on:   ~619 tok   added\n")
        self.assertEqual(d.version, "1.2.0")
        self.assertEqual(d.always_on_tokens, 619)
        self.assertIs(sources.parse_plugin_details("design", "Other (other) 1\n"), M.UNKNOWN)


# a timed-out claude must not leave its children running
class TimeoutKillsGroupTest(unittest.TestCase):
    def test_background_child_is_killed(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        pidfile = os.path.join(tmp, "child.pid")
        script = os.path.join(tmp, "claude")
        with open(script, "w") as f:
            f.write("#!/bin/sh\nsleep 1000 &\necho $! > '%s'\nwait\n" % pidfile)
        os.chmod(script, 0o755)
        old = os.environ.get("CCK_CLAUDE_BIN")
        os.environ["CCK_CLAUDE_BIN"] = script
        self.addCleanup(lambda: os.environ.__setitem__("CCK_CLAUDE_BIN", old) if old
                        else os.environ.pop("CCK_CLAUDE_BIN", None))
        out, why = sources._run_claude(["agents", "--json"], timeout=1)
        self.assertIs(out, M.UNKNOWN)
        self.assertEqual(why, sources.RUN_GLOBAL)
        with open(pidfile) as f:
            pid = int(f.read())
        self.addCleanup(self._kill, pid)
        deadline = time.time() + 5
        while time.time() < deadline and self._alive(pid):
            time.sleep(0.05)
        self.assertFalse(self._alive(pid), "background child %d still running" % pid)

    @staticmethod
    def _alive(pid):
        try:
            with open("/proc/%d/stat" % pid) as f:
                return f.read().split(") ")[1][0] != "Z"
        except OSError:
            return False

    @staticmethod
    def _kill(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


class StopRunningTest(Base):
    """Bugs found driving the real UI in tmux."""

    def test_reload_does_not_wait_for_a_running_list(self):
        # A "plugin list" running when r is pressed (or hung) must not hold
        # up the new run's own call.
        real = sources._run_claude
        started, release = threading.Event(), threading.Event()

        def slow_first(args, cwd=None, timeout=None):
            if not started.is_set():
                started.set()
                release.wait(10)
            return real(args, cwd, timeout)
        out = []
        with mock.patch.object(sources, "_run_claude", slow_first):
            old = threading.Thread(target=sources.plugin_list, args=(resolve.LIST_CWD,))
            old.start()
            started.wait(5)
            sources.reset_memo()
            new = threading.Thread(target=lambda: out.append(
                sources.plugin_list(resolve.LIST_CWD)))
            new.start()
            new.join(5)
            alive = new.is_alive()
            release.set()
            old.join()
            new.join()
        self.assertFalse(alive, "the new call waited for the old one")
        self.assertTrue(isinstance(out[0], list) and out[0])

    def test_stop_running_ends_a_hung_claude(self):
        # q quits without waiting for loading threads; the claude they
        # started must not outlive cck (nothing enforces its timeout then).
        tmp = tempfile.TemporaryDirectory()   # outside the read-only fake HOME
        self.addCleanup(tmp.cleanup)
        hung = os.path.join(tmp.name, "hung-claude")
        with open(hung, "w") as f:
            f.write("#!/bin/sh\nsleep 30\n")
        os.chmod(hung, 0o755)
        out = []
        self.addCleanup(setattr, sources, "_stopping", False)
        with mock.patch.dict(os.environ, {"CCK_CLAUDE_BIN": hung}):
            t = threading.Thread(target=lambda: out.append(
                sources.run_claude(["plugin", "list", "--json"])))
            start = time.monotonic()
            t.start()
            while not sources._running and time.monotonic() - start < 5:
                time.sleep(0.01)
            self.assertTrue(sources._running)
            sources.stop_running()
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(out, [M.UNKNOWN])
        self.assertFalse(sources._running)

    def test_reload_stops_the_old_generation(self):
        # r while claude is slow: the old call's result is discarded, so
        # it is stopped now instead of running until its timeout.
        out = []
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_DETAILS_DELAY": "30"}):
            t = threading.Thread(target=lambda: out.append(
                sources.plugin_details("superpowers", "7.0.2")))
            start = time.monotonic()
            t.start()
            while not sources._running and time.monotonic() - start < 5:
                time.sleep(0.01)
            self.assertTrue(sources._running)
            pid = next(iter(sources._running)).pid
            sources.reset_memo()
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(out, [M.UNKNOWN])
        self.assertFalse(sources._running)
        self.assertFalse(sources._stopping)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        # the stopped call's failure is not remembered by the new generation
        self.assertIsNot(sources.plugin_details("superpowers", "7.0.2"), M.UNKNOWN)

    def test_no_claude_starts_after_stop_running(self):
        # A loading thread whose call was stopped goes on to its next one
        # (the details prefetch): that one must not start, or be stopped.
        self.addCleanup(setattr, sources, "_stopping", False)
        sources.stop_running()
        before = len(self.fx.argv_calls())
        self.assertIs(sources.run_claude(["plugin", "list", "--json"]), M.UNKNOWN)
        self.assertEqual(len(self.fx.argv_calls()), before)
        # started in the window between the check and Popen: stopped at once
        real_popen = sources.subprocess.Popen
        sources._stopping = False

        def popen_then_stop(*a, **k):
            proc = real_popen(*a, **k)
            sources._stopping = True
            return proc
        with mock.patch.object(sources.subprocess, "Popen", popen_then_stop), \
                mock.patch.dict(os.environ, {"CCK_CLAUDE_BIN": "/bin/sleep"}), \
                mock.patch.object(sources, "_allowed", lambda a: True):
            start = time.monotonic()
            out, how = sources._run_claude(["30"])
        self.assertLess(time.monotonic() - start, 5)
        self.assertIs(out, M.UNKNOWN)
        self.assertFalse(sources._running)


# one failed plugin list stops the others for this run
class PluginListBreakerTest(Base):
    def test_one_call_then_unknown(self):
        old = sources.DEFAULT_TIMEOUT
        sources.DEFAULT_TIMEOUT = 0.5
        self.addCleanup(setattr, sources, "DEFAULT_TIMEOUT", old)
        os.environ["FAKE_CLAUDE_MODE"] = "timeout:plugin list"
        resolve.session_details()            # two session directories
        resolve.overview(self.runner)

        def lists():
            return [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "list"]]
        self.assertEqual(len(lists()), 1)
        sources.reset_memo()                 # the TUI's reload clears it
        os.environ.pop("FAKE_CLAUDE_MODE")
        self.assertTrue(resolve.overview(self.runner).plugin_list_ok)
        self.assertEqual(len(lists()), 2)


# a plugin list failure in one directory does not spread
class PluginListPerDirTest(Base):
    def lists(self, cwd):
        return [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "list"]
                and os.path.realpath(c["cwd"]) == os.path.realpath(cwd)]

    def test_failure_in_one_cwd_only(self):
        os.environ["FAKE_CLAUDE_FAIL_CWD"] = self.runner
        # Readable settings everywhere: one run in LIST_CWD serves all.
        for d in (self.runner, self.server, self.home):
            self.assertTrue(resolve.overview(d).plugin_list_ok)
        self.assertEqual(len(self.lists(resolve.LIST_CWD)), 1)
        self.assertEqual(self.lists(self.runner), [])
        # An unreadable local settings file: plugin list runs in that
        # directory (its enabled flag still knows the state) and fails there.
        path = os.path.join(self.runner, ".claude", "settings.local.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("{not json")
        self.changed()
        self.assertFalse(resolve.overview(self.runner).plugin_list_ok)
        self.assertTrue(resolve.overview(self.server).plugin_list_ok)
        # The failing directory is remembered: no second call there.
        resolve.overview(self.runner)
        self.assertEqual(len(self.lists(self.runner)), 1)

    def test_one_list_call_per_run(self):
        tui.App(self.home).render(24, 80)   # its Loader starts with reset_memo
        resolve.session_details()   # two session directories
        resolve.overview(self.server)
        self.assertEqual(len([c for c in self.fx.argv_calls()
                              if c["argv"][:2] == ["plugin", "list"]]), 1)

    def test_scoped_install_runs_per_directory(self):
        path = self.fx.path(".claude", "plugins", "installed_plugins.json")
        with open(path) as f:
            data = json.load(f)
        recs = next(iter(data["plugins"].values()))
        recs.append(dict(recs[0], scope="project", projectPath=self.server))
        with open(path, "w") as f:
            json.dump(data, f)
        self.changed()
        self.assertTrue(sources.scoped_installs())
        resolve.overview(self.server)
        self.assertEqual(len(self.lists(self.server)), 1)

    def test_bad_cwd_is_local(self):
        gone = os.path.join(self.fx.root, "no-such-dir")
        self.assertIs(sources.plugin_list(cwd=gone), M.UNKNOWN)
        self.assertIsInstance(sources.plugin_list(cwd=self.server), list)

    def test_missing_executable_is_global(self):
        os.environ["CCK_CLAUDE_BIN"] = os.path.join(self.fx.root, "no-claude")
        self.assertIs(sources.plugin_list(cwd=self.server), M.UNKNOWN)
        self.assertIn((sources.home(), sources.claude_bin()), sources._list_failed)
        os.environ["CCK_CLAUDE_BIN"] = self.fx.claude_bin


class PluginListOnceTest(Base):
    def lists(self):
        return [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "list"]]

    def test_concurrent_callers_share_one_call(self):
        out = []
        threads = [threading.Thread(target=lambda: out.append(
            sources.plugin_list(resolve.LIST_CWD))) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.lists()), 1)
        self.assertTrue(all(isinstance(x, list) and x for x in out))
        # Fresh Plugin objects per caller: _states may fill them in.
        self.assertIsNot(out[0][0], out[1][0])

    def test_reload_during_a_call_does_not_keep_its_result(self):
        real = sources._run_claude
        started, release = threading.Event(), threading.Event()

        def slow(args, cwd=None, timeout=None):
            started.set()
            release.wait(5)
            return real(args, cwd, timeout)
        with mock.patch.object(sources, "_run_claude", slow):
            t = threading.Thread(target=sources.plugin_list, args=(resolve.LIST_CWD,))
            t.start()
            started.wait(5)
            sources.reset_memo()   # must not wait for the running call
            release.set()
            t.join()
        self.assertEqual(sources._list_memo, {})

    def test_list_cwd_rules(self):
        layers = sources.read_settings_layers(self.server)
        self.assertEqual(resolve._list_cwd(self.server, layers), resolve.LIST_CWD)
        self.assertEqual(resolve._list_cwd(os.path.join(self.server, "gone"), layers),
                         resolve.LIST_CWD)
        layers[M.LAYER_LOCAL].enabled_plugins = {"x@m": "false"}   # not a boolean
        self.assertEqual(resolve._list_cwd(self.server, layers), self.server)
        layers[M.LAYER_LOCAL].enabled_plugins = M.UNKNOWN          # unreadable
        self.assertEqual(resolve._list_cwd(self.server, layers), self.server)
        layers = sources.read_settings_layers(self.server)
        layers[M.LAYER_USER].enabled_plugins = M.UNKNOWN   # user: same in LIST_CWD
        self.assertEqual(resolve._list_cwd(self.server, layers), resolve.LIST_CWD)

    def test_plugin_enabled_is_the_list_cwd_value(self):
        # A real claude reports enabled per cwd (false for frontend-design in
        # the server, whose local settings turn it off). The list runs in
        # LIST_CWD, so JSON plugin.enabled is the value there (documented);
        # effective and the mark still follow the server's settings.
        real = sources._run_claude

        def per_cwd(args, cwd=None, timeout=None):
            out, how = real(args, cwd, timeout)
            if args[:2] == ["plugin", "list"] and isinstance(out, str):
                rows = json.loads(out)
                for r in rows:
                    if r["id"] == F.FRONTEND:
                        r["enabled"] = os.path.realpath(cwd or "/") != \
                            os.path.realpath(self.server)
                out = json.dumps(rows)
            return out, how
        with mock.patch.object(sources, "_run_claude", per_cwd):
            data = resolve.to_json(resolve.overview(self.server, with_tokens=False))
        self.assertEqual([c["cwd"] for c in self.lists()], [resolve.LIST_CWD])
        st = [x for x in data["states"] if x["plugin"]["id"] == F.FRONTEND][0]
        self.assertIs(st["plugin"]["enabled"], True)   # as listed in /
        self.assertIs(st["effective"], False)
        self.assertEqual(st["mark"], M.MARK_OFF_HERE)

    def test_details_call_shared_between_threads(self):
        real = sources._run_claude
        gate = threading.Event()

        def slow(args, cwd=None, timeout=None):
            gate.wait(5)
            return real(args, cwd, timeout)
        out = []
        with mock.patch.object(sources, "_run_claude", slow):
            threads = [threading.Thread(target=lambda: out.append(
                sources.plugin_details("superpowers", "9.9.9"))) for _ in range(4)]
            for t in threads:
                t.start()
            time.sleep(0.2)
            gate.set()
            for t in threads:
                t.join()
        calls = [c for c in self.fx.argv_calls() if c["argv"] == ["plugin", "details",
                                                                  "superpowers"]]
        self.assertEqual(len(calls), 1)
        self.assertEqual(len({id(x) for x in out}), 1)


class McpTokensTest(unittest.TestCase):
    """MCP schemas are not counted, so tokens are unknown."""

    def test_not_counted_is_unknown(self):
        text = ("context7\n\nComponent inventory\n  Skills (0)\n  MCP servers (1)  "
                "context7  (tool schemas resolved at runtime; not counted)\n"
                "  LSP servers (0)\n\nProjected token cost\n"
                "  Always-on:   ~0 tok   added to every session\n")
        d = sources.parse_plugin_details("context7", text)
        self.assertIs(d.always_on_tokens, M.UNKNOWN)

    def test_plain_zero_stays_zero(self):
        text = "x 1.0\n  Skills (0)\n  MCP servers (0)\n  Always-on:   ~0 tok\n"
        self.assertEqual(sources.parse_plugin_details("x", text).always_on_tokens, 0)


# only built-in plugins key the details cache on the claude binary
class DetailsKeyTest(Base):
    def test_keys(self):
        _, name, v = sources._details_key("local-dev", None, False)
        self.assertEqual((name, v), ("local-dev", None))
        _, _, v = sources._details_key(F.EASEL, None)
        self.assertTrue(isinstance(v, str) and v.startswith("bin-"), v)
        _, _, v = sources._details_key("cc-plugin-easel", None, True)
        self.assertTrue(isinstance(v, str) and v.startswith("bin-"), v)
        self.assertEqual(sources._details_key("x", "1.0", False)[2], "1.0")

    def test_unversioned_plugin_not_disk_cached(self):
        d1 = sources.plugin_details("frontend-design", None, builtin=False)
        self.assertEqual(d1.always_on_tokens, 400)
        cache = os.path.join(sources.cache_dir(), "details")
        self.assertFalse(os.path.exists(cache) and any(
            n.startswith("frontend-design@") for n in os.listdir(cache)))
        self.edit_data(lambda d: d["details"].update({"frontend-design": F._details_text(
            "frontend-design", "1.1.1", F.FRONTEND, ["frontend-design"], "999")}))
        sources.reset_memo()
        self.assertEqual(sources.plugin_details("frontend-design", None,
                                                builtin=False).always_on_tokens, 999)


class DetailsTimeoutTest(Base):
    """Failed details calls are memoized and capped."""

    def setUp(self):
        super().setUp()
        self.saved = (sources.DETAILS_TIMEOUT, sources.DETAILS_BUDGET)
        self.addCleanup(self.restore)
        sources.DETAILS_TIMEOUT = 0.3
        os.environ["FAKE_CLAUDE_MODE"] = "timeout:plugin details"

    def restore(self):
        sources.DETAILS_TIMEOUT, sources.DETAILS_BUDGET = self.saved

    def details_calls(self):
        return [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "details"]]

    def test_failures_not_retried(self):
        sources.DETAILS_BUDGET = 100
        resolve.overview(self.server)
        first = len(self.details_calls())
        self.assertGreater(first, 0)
        resolve.overview(self.fx.projects["runner"])
        self.assertEqual(len(self.details_calls()), first)

    def test_budget_caps_total_wait(self):
        sources.DETAILS_BUDGET = 0.5
        ov = resolve.overview(self.server)
        self.assertLessEqual(len(self.details_calls()), 2)
        self.assertTrue(all(st.tokens is M.UNKNOWN for st in ov.states))


class ConcurrentDetailsTest(Base):
    def test_details_run_in_parallel(self):
        os.environ["FAKE_CLAUDE_DETAILS_DELAY"] = "0.6"
        t = time.monotonic()
        ov = resolve.overview(self.server)
        elapsed = time.monotonic() - t
        calls = [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "details"]]
        self.assertGreaterEqual(len(calls), 8)      # 5 marketplace + synced + 3 builtin
        # Serial would take >= 8 * 0.6 s; probe + one parallel wave ~ 1.2 s.
        self.assertLess(elapsed, 3.5)
        tokens = {st.plugin.id: st.tokens for st in ov.states}
        self.assertEqual(tokens[F.SUPERPOWERS], 848)
        self.assertEqual(tokens[F.LEARNING_KIT], 1122)

    def test_prefetch_skips_cached(self):
        resolve.overview(self.server)
        n = len(self.fx.argv_calls())
        sources.reset_memo()          # disk cache still there
        resolve.overview(self.server)
        details = [c for c in self.fx.argv_calls()[n:]
                   if c["argv"][:2] == ["plugin", "details"]]
        # Only the builtin plugins (no cached details text, fake claude fails) retry.
        self.assertTrue(all(c["argv"][2].startswith("cc-plugin-") for c in details), details)


if __name__ == "__main__":
    unittest.main()
