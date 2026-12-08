"""The fake HOME and the fake claude executable themselves."""

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.fx = F.build()
        self.addCleanup(self.fx.cleanup)

    def run_claude(self, *args, cwd=None, mode=None):
        env = dict(os.environ, **self.fx.env())
        env.pop("FAKE_CLAUDE_MODE", None)
        if mode:
            env["FAKE_CLAUDE_MODE"] = mode
        return subprocess.run([self.fx.claude_bin] + list(args), cwd=cwd or self.fx.home,
                              env=env, capture_output=True, text=True, timeout=10)

    def test_layout(self):
        fx = self.fx
        for p in fx.projects.values():
            self.assertTrue(os.path.isdir(p))
        self.assertTrue(os.path.islink(fx.path(".claude", "skills", "vercel-react-best-practices")))
        self.assertTrue(os.path.isfile(fx.transcript(fx.home, F.SID_HOME)))
        self.assertTrue(os.path.isfile(fx.transcript(fx.projects["server"], F.SID_BG)))
        with open(fx.path(".claude.json")) as f:
            cj = json.load(f)
        self.assertIn(fx.home, cj["projects"])
        self.assertIn(F.SUPERPOWERS, cj["pluginUsage"])

    def test_fake_claude_allowed_commands(self):
        r = self.run_claude("plugin", "list", "--json")
        self.assertEqual(r.returncode, 0)
        ids = [p["id"] for p in json.loads(r.stdout)]
        self.assertEqual(sorted(ids), sorted(F.INSTALLED_IDS))
        r = self.run_claude("plugin", "details", "superpowers")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Always-on:   ~848 tok", r.stdout)
        self.assertEqual(self.run_claude("plugin", "details", "cc-plugin-easel").returncode, 1)
        r = self.run_claude("agents", "--json")
        self.assertEqual(len(json.loads(r.stdout)), 2)
        calls = self.fx.argv_calls()
        self.assertEqual(calls[0]["argv"], ["plugin", "list", "--json"])
        self.assertEqual(len(calls), 4)

    def test_fake_claude_rejects_other_commands(self):
        r = self.run_claude("plugin", "enable", "x")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.fx.argv_calls()[-1]["argv"], ["plugin", "enable", "x"])

    def test_fake_claude_modes(self):
        self.assertEqual(self.run_claude("agents", "--json", mode="fail:agents").returncode, 1)
        r = self.run_claude("agents", "--json", mode="garbage")
        self.assertRaises(ValueError, json.loads, r.stdout)
        self.assertEqual(self.run_claude("plugin", "list", "--json",
                                         mode="fail:agents").returncode, 0)

    def test_snapshot_stable_and_detects_writes(self):
        before = self.fx.snapshot()
        os.makedirs(self.fx.path(".cache", "cck"), exist_ok=True)
        with open(self.fx.path(".cache", "cck", "x"), "w") as f:
            f.write("ok")
        self.assertEqual(before, self.fx.snapshot())
        with open(self.fx.path(".claude", "settings.json"), "a") as f:
            f.write(" ")
        self.assertNotEqual(before, self.fx.snapshot())

    def test_patched_environ(self):
        old = os.environ.get("HOME")
        with self.fx.patched():
            self.assertEqual(os.environ["HOME"], self.fx.home)
            self.assertEqual(os.environ["CCK_CLAUDE_BIN"], self.fx.claude_bin)
        self.assertEqual(os.environ.get("HOME"), old)


if __name__ == "__main__":
    unittest.main()
