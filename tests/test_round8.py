"""Regression tests for the round 8 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import ast
import os
import random
import re
import shutil
import signal
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import model as M  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from test_round1 import Base, run  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _needles(entries):
    """The needle -> kind table _scan builds (kept in step with it)."""
    needles = {}
    for name, desc in entries.items():
        for q in ('"', "'", "`"):
            needles[(q + name + q).encode()] = ("name", name)
        d = (desc or "").strip()
        if len(d) >= 16:
            prefix = d[:sources.DESC_PREFIX]
            for form in sources._js_forms(prefix):
                needles[form] = ("desc", name)
                needles[name.encode() + form] = ("adjacent", name)
            wide = prefix.encode("utf-16-le")
            needles[wide] = ("desc", name)
            needles[name.encode("utf-16-le") + wide] = ("adjacent", name)
    return needles


def _reference(data, entries):
    """What _scan must report: every needle that occurs anywhere, graded."""
    found = {n: set() for n in entries}
    for k, (kind, name) in _needles(entries).items():
        if k in data:
            found[name].add(kind)
    out = {}
    for n, k in found.items():
        long_desc = len((entries[n] or "").strip()[:sources.DESC_PREFIX]) >= sources.DESC_ALONE_MIN
        if "adjacent" in k or {"desc", "name"} <= k or ("desc" in k and long_desc):
            out[n] = "desc"
        else:
            out[n] = "name" if k else None
    return out


def _filler(rng, size):
    """Bytes that look like a minified JS bundle mixed with binary noise."""
    words = [b"function", b"return", b"const", b"this", b"null", b"\"use strict\"",
             b"e.length", b"(t,n)=>", b"{a:1}", b"\x00\x00\x00", b"\xff\xfe", b"skill",
             b"review", b"code", b"the ", b"name", b"-", b"'", b"`"]
    out, n = [], 0
    while n < size:
        w = rng.choice(words)
        out.append(w)
        n += len(w)
    return b"".join(out)[:size]


# 1 (medium): the executable search must be fast and give the same answers
class FastScanTest(unittest.TestCase):
    ENTRIES = {
        "simplify": "Review the changed code for reuse, simplification, efficiency.",
        "code-review": "Review a pull request for bugs and regressions.",
        "loop": "Run a prompt or slash command on a recurring interval",
        "init": "Initialize a new CLAUDE.md file with codebase documentation",
        "dash": "Uses an em dash — so it is stored as UTF-16LE in new builds",
        "quote": "It's a description with a 'quote' in it for escapes",
        "short": "too short",
        "absent": "This description is nowhere in the executable at all.",
        "x": "",
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def exe(self, data):
        p = os.path.join(self.tmp, "claude-%d" % len(os.listdir(self.tmp)))
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_matches_reference_on_random_layouts(self):
        rng = random.Random(8)
        needles = sorted(_needles(self.ENTRIES))
        for _ in range(25):
            parts = [_filler(rng, rng.randrange(0, 400))]
            for k in rng.sample(needles, rng.randrange(0, 8)):
                # Cut some needles short, glue others together (overlaps).
                parts.append(k[:rng.randrange(1, len(k) + 1)] if rng.random() < 0.3 else k)
                parts.append(_filler(rng, rng.randrange(0, 40)))
            data = b"".join(parts)
            self.assertEqual(sources._scan(self.exe(data), self.ENTRIES),
                             _reference(data, self.ENTRIES), data[:200])

    def test_needle_at_file_start_and_end(self):
        k = b'simplifyReview the changed code for reuse, simplification, efficiency.'
        for data in (k, b"zz" + k, k + b"zz", b'"loop"', b"x'init'"):
            self.assertEqual(sources._scan(self.exe(data), self.ENTRIES),
                             _reference(data, self.ENTRIES), data)
        # A needle whose anchor byte sits before offset 0 must not wrap around.
        self.assertIsNone(sources._scan(self.exe(b"oop\""), {"loop": ""})["loop"])

    def test_overlapping_needles_are_all_seen(self):
        # The quoted name ends inside the description: a non-overlapping
        # scan could consume one and miss the other.
        d = "loop\" runs a prompt on a recurring interval forever"
        data = b'xx"loop" runs a prompt on a recurring interval forever'
        self.assertEqual(sources._scan(self.exe(data), {"loop": d}), {"loop": "desc"})

    def test_utf16_needles_are_not_anchored_on_nul(self):
        _, groups = sources._anchored(_needles(self.ENTRIES))
        self.assertNotIn(0, groups)
        # Common letters and spaces make poor anchors; none is used here.
        for b in b"et oa":
            self.assertNotIn(b, groups)

    def test_much_faster_than_one_alternation(self):
        rng = random.Random(1)
        data = _filler(rng, 6 * 1024 * 1024)
        exe = self.exe(data)
        needles = _needles(self.ENTRIES)
        slow = re.compile(b"|".join(re.escape(k) for k in sorted(needles, key=len,
                                                                   reverse=True)))
        t0 = time.perf_counter()
        with open(exe, "rb") as fh:
            for _ in slow.finditer(fh.read()):
                pass
        t_old = time.perf_counter() - t0
        t0 = time.perf_counter()
        sources._scan(exe, self.ENTRIES)
        t_new = time.perf_counter() - t0
        self.assertLess(t_new * 2, t_old, (t_new, t_old))   # about 5x here


class PrefetchBundledTest(Base):
    def test_prefetch_scans_once_and_gives_the_same_groups(self):
        calls = []
        real = sources._scan_pairs

        def counting(exe, pairs):
            calls.append(exe)
            time.sleep(0.2)   # let the real call arrive while this one runs
            return real(exe, pairs)
        sources._scan_pairs = counting
        self.addCleanup(setattr, sources, "_scan_pairs", real)
        warm = resolve.prefetch_bundled()
        self.assertIsInstance(warm, threading.Thread)
        states = resolve.plugin_states(self.home, with_tokens=False)
        groups = resolve.extra_skill_groups(states, self.home)   # may race the thread
        warm.join()
        self.assertEqual(len(calls), len(set(calls)))   # each executable scanned once
        sources.reset_memo()
        sources._scan_pairs = real
        self.assertEqual(resolve.to_json(groups),
                         resolve.to_json(resolve.extra_skill_groups(states, self.home)))
        self.assertTrue(groups[-1])   # the fixture has bundled skills

    def test_cli_overview_text_unchanged_by_prefetch(self):
        _, text = run(["overview", "--dir", self.home])
        self.assertIn("bundled skills", text)


# 2 (medium): the home note must not contradict "> user"
class HomeNoteTest(Base):
    def test_note_does_not_say_only_local(self):
        ex = resolve.explain(F.GHOST, self.home)
        self.assertEqual(ex.decided_by, M.LAYER_USER)
        self.assertIn(resolve.HOME_NOTE, ex.summary)
        self.assertNotIn("only the local layer can change", ex.summary)
        self.assertIn("project layer adds nothing", resolve.HOME_NOTE)
        self.assertIn("settings.local.json", resolve.HOME_NOTE)
        for name in (F.SUPERPOWERS, "superpowers:brainstorming"):
            ex = resolve.explain(name, self.home)
            if ex.decided_by == M.LAYER_USER:
                self.assertNotIn("only the local", ex.summary)


# 3 (low): built-in / synced plugins: say what decides and what could change it
class ReadonlyExplainTest(Base):
    def test_builtin_off_names_its_source_and_the_way_to_turn_it_on(self):
        ex = resolve.explain(F.YSK, self.runner)
        s = ex.summary
        self.assertIn("claude plugin list reports it disabled", s)
        self.assertIn("no settings layer names it", s)
        self.assertIn("read-only in cck", s)
        self.assertIn('enabledPlugins["%s"]: true' % F.YSK, s)
        self.assertIn("would turn it on", s)
        self.assertNotIn("; read-only.", s)

    def test_builtin_on_in_home(self):
        ex = resolve.explain(F.EASEL, self.home)
        self.assertTrue(ex.summary.startswith(
            "cc-plugin-easel: built-in plugin, on (claude plugin list reports it enabled"),
            ex.summary)
        self.assertIn('enabledPlugins["%s"]: false in user or local settings' % F.EASEL,
                      ex.summary)
        self.assertIn("would turn it off", ex.summary)


# 4 (low): every plugin legend explains unk and ·; CLI text explains src
class LegendTest(Base):
    def test_constants(self):
        for legend in (tui.LEGEND_PLUGINS, tui.LEGEND_PLUGINS_SHORT, tui.LEGEND_HOME,
                       tui.LEGEND_SESSION, tui.LEGEND_SESSION_SHORT):
            self.assertRegex(legend, r"unk=unk", legend)
            self.assertIn("·=n/a", legend)
        for legend in (tui.LEGEND_HOME, tui.LEGEND_HOME_TINY, tui.LEGEND_SESSION_SHORT,
                       tui.LEGEND_PLUGINS_TINY):
            self.assertNotIn("unk=?", legend)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_PLUGINS_SHORT), 77)
        for tiny in (tui.LEGEND_PLUGINS_TINY, tui.LEGEND_HOME_TINY, tui.LEGEND_SESSION_SHORT):
            self.assertLessEqual(tui.dwidth(tiny), tui.MIN_W - 3)
        for code in ("user", "proj", "locl", "acct", "bltn", "skls", "bndl"):
            self.assertIn(code, tui.LEGEND_SRC)

    def test_every_rendered_plugin_legend_explains_unk(self):
        app = tui.App(self.home)
        for start in (self.home, self.server):
            app.left_sel = [i for i, it in enumerate(app.items) if it["kind"] == "project"
                            and it["project"].path == start][0]
            for w in (60, 70, 80, 100, 120):
                text = "\n".join(app.render(24, w))
                self.assertIn("unk=unk", text, (start, w))
                self.assertIn("·=n/a", text, (start, w))

    def test_cli_text_legends(self):
        for argv in (["overview", "--dir", self.home], ["overview", "--dir", self.server],
                     ["search", "review", "--dir", self.server], ["sessions"]):
            _, text = run(argv)
            self.assertIn(tui.LEGEND_SRC, text, argv)
            self.assertIn("unk=unknown", text, argv)


# 5 (low): help explains n/c, the d column and the state codes
class HelpTest(unittest.TestCase):
    def test_help_mentions_session_codes(self):
        text = "\n".join(tui.HELP_TEXT)
        for word in ("n/c", "not compared", "blkd", "busy", "wait", "  d "):
            self.assertIn(word, text)


# 6 (low): a timed-out claude must not leave its children running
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


# 7 (low): the model.py interface lists every public function
class InterfaceDocTest(unittest.TestCase):
    def test_public_functions_documented(self):
        doc = M.__doc__
        for mod in ("sources", "resolve"):
            with open(os.path.join(ROOT, "cck", mod + ".py"), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for n in tree.body:
                if isinstance(n, ast.FunctionDef) and not n.name.startswith("_"):
                    self.assertIn(n.name + "(", doc, "%s.%s" % (mod, n.name))
        self.assertIn("(alias)", doc)
        self.assertIn("name only", doc)


if __name__ == "__main__":
    unittest.main()
