"""cck.cli subcommands on the fixture tree: exit codes and JSON shape."""

import io
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli  # noqa: E402


def run(argv):
    out = io.StringIO()
    code = cli.main(argv, out=out)
    return code, out.getvalue()


class CliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = F.build()
        cls.server = cls.fx.projects["server"]

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def setUp(self):
        self.env = self.fx.patched()
        self.env.__enter__()
        self.addCleanup(self.env.__exit__, None, None, None)

    def test_overview_json(self):
        code, text = run(["overview", "--dir", self.server, "--json"])
        self.assertEqual(code, 0)
        d = json.loads(text)
        self.assertEqual(set(d), {"dir", "is_home", "states", "summary", "plugin_list_ok",
                                  "skill_groups"})
        self.assertIs(d["plugin_list_ok"], True)
        self.assertEqual(d["dir"], self.server)
        self.assertFalse(d["is_home"])
        marks = {s["plugin"]["id"]: (s["mark"], s["src"]) for s in d["states"]}
        for pid, want in F.EXPECTED_MARKS["server"].items():
            self.assertEqual(marks[pid], want, pid)
        st = {s["plugin"]["id"]: s for s in d["states"]}
        self.assertEqual(st[F.SUPERPOWERS]["tokens"], 848)
        self.assertEqual(st[F.PYRIGHT]["tokens"], "n/a")
        self.assertEqual(st[F.EASEL]["tokens"], "unknown")
        self.assertEqual(st[F.SUPERPOWERS]["usage"]["count"], 48)
        for key in ("plugin", "mark", "src", "layers", "usage", "tokens", "skills",
                    "effective"):
            self.assertIn(key, st[F.SUPERPOWERS])

    def test_overview_home_marks(self):
        code, text = run(["overview", "--dir", self.fx.home, "--json"])
        d = json.loads(text)
        self.assertTrue(d["is_home"])
        self.assertTrue({s["mark"] for s in d["states"]} <= {"G", " ", "=", "-", "!"})

    def test_overview_text(self):
        code, text = run(["overview", "--dir", self.server])
        self.assertEqual(code, 0)
        self.assertIn("[P] pyright-lsp", text)
        self.assertIn("[x] frontend-design", text)

    def test_sessions_json(self):
        code, text = run(["sessions", "--json"])
        self.assertEqual(code, 0)
        d = json.loads(text)
        ss = {x["session"]["session_id"]: x for x in d["sessions"]}
        self.assertEqual(set(ss), {F.SID_HOME, F.SID_BG})
        for x in ss.values():
            self.assertEqual(set(x), {"session", "loaded", "expected", "diffs", "mcp", "bundled",
                                      "not_compared"})
            for diff in x["diffs"]:
                self.assertEqual(set(diff), {"name", "kind", "src", "reason"})
                self.assertIn(diff["kind"], ("+", "-", "?"))
        self.assertEqual(ss[F.SID_BG]["session"]["kind"], "background")
        self.assertEqual(ss[F.SID_HOME]["loaded"], F.LOADED[F.SID_HOME])
        self.assertEqual(ss[F.SID_BG]["mcp"], {"pending": ["playwright"], "failed": ["context7"]})
        self.assertEqual(ss[F.SID_HOME]["session"]["pending"], {"+": 2, "-": 1, "?": 0})
        self.assertEqual(ss[F.SID_HOME]["session"]["tmux"], "0:@0.%0")

    def test_sessions_text(self):
        code, text = run(["sessions"])
        self.assertEqual(code, 0)
        self.assertIn("dd3e603b", text)
        self.assertIn("pending +2 -1", text)

    def test_explain_plugin(self):
        code, text = run(["explain", "frontend-design", "--dir", self.server])
        self.assertEqual(code, 0)
        self.assertIn("turned off here by local settings", text)
        code, text = run(["explain", "frontend-design", "--dir", self.server, "--json"])
        d = json.loads(text)
        self.assertEqual(d["kind"], "plugin")
        self.assertEqual(d["decided_by"], "local")
        self.assertFalse(d["effective"])
        self.assertEqual([x["layer"] for x in d["layers"]], ["user", "project", "local"])

    def test_explain_values_json_spelling(self):
        # layer values print as true/false, not Python's True/False
        code, text = run(["explain", "frontend-design", "--dir", self.server])
        self.assertNotRegex(text, r"\b(True|False)\b")
        self.assertRegex(text, r"\n    user +true ")
        self.assertRegex(text, r"\n  > local +false ")

    def test_explain_skill_and_unknown(self):
        code, text = run(["explain", "superpowers:writing-plans", "--dir", self.server,
                          "--json"])
        d = json.loads(text)
        self.assertEqual(d["kind"], "skill")
        self.assertIn("no effect on plugin skills", d["summary"])
        code, text = run(["explain", "no-such-thing", "--dir", self.server])
        self.assertEqual(code, 1)
        self.assertIn("no-such-thing", text)

    def test_search_json(self):
        code, text = run(["search", "PDF", "--json"])
        self.assertEqual(code, 0)
        d = json.loads(text)
        self.assertEqual(set(d), {"query", "dir", "hits"})
        names = [s["name"] for h in d["hits"] for s in h["skills"]]
        self.assertEqual(names, ["anthropic-skills:pdf"])
        self.assertIsNone(d["hits"][0]["state"])
        code, text = run(["search", "brainstorm", "--json"])
        hit = json.loads(text)["hits"][0]
        self.assertEqual(hit["state"]["plugin"]["id"], F.SUPERPOWERS)
        self.assertEqual(hit["state"]["tokens"], "unknown")

    def test_search_text(self):
        code, text = run(["search", "zzz-nothing"])
        self.assertEqual(code, 0)
        self.assertIn("no plugin or skill matches", text)

    def test_bin_script(self):
        env = dict(os.environ, **self.fx.env())
        r = subprocess.run([os.path.join(ROOT, "bin", "cck"), "overview", "--json",
                            "--dir", self.server], env=env, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("states", json.loads(r.stdout))
        r = subprocess.run([sys.executable, "-m", "cck", "explain", "superpowers",
                            "--dir", self.server], env=env, cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("superpowers", r.stdout)

    def test_no_args_without_tty(self):
        env = dict(os.environ, **self.fx.env())
        r = subprocess.run([os.path.join(ROOT, "bin", "cck")], env=env, capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs a terminal", r.stderr)


if __name__ == "__main__":
    unittest.main()
