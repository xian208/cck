"""Review fixes: a session's pending agents are not counted as skills; the
Unused plugins list leaves built-in plugins out; group lines keep every
diff code; a node with nothing expected does not read "1 of 0"; the session
header keeps words before it drops "MCP ok"."""

import os
import sys
import unittest

# the repository (for cck) and this folder (for helpers), so the module
# also runs on its own
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cck import cli, resolve, tui
from cck import model as M


def leaf(name, diff, kind="skill"):
    return M.TreeNode(key="%s:%s" % (kind, name), kind=kind, title=name, diff=diff,
                      act="yes", exp="no")


class PendingAgentsTest(unittest.TestCase):
    def test_restart_words_nouns(self):
        self.assertEqual(tui.restart_words(0, 30), "restart drops 30 skills")
        self.assertEqual(tui.restart_words(0, 30, agents={"-": 1}),
                         "restart drops 29 skills and 1 agent")
        self.assertEqual(tui.restart_words(0, 2, agents={"-": 2}),
                         "restart drops 2 agents")
        self.assertEqual(tui.restart_words(2, 3, agents={"+": 1}),
                         "restart adds 1 skill and 1 agent, drops 3 skills")
        self.assertEqual(tui.restart_words(2, 1), "restart adds 2 skills and drops 1")
        # short: numbers only, no noun to get wrong
        self.assertEqual(tui.restart_words(0, 30, short=True, agents={"-": 1}),
                         "restart drops 30")

    def test_finish_counts_agents(self):
        s = M.Session(session_id="s", short_id="s", cwd="/x")
        d = M.SessionDetail(session=s, loaded=M.UNKNOWN)
        d.diffs = [M.SkillDiff("a", "-", "user", "r", "st"),
                   M.SkillDiff("cs", "-", "user", "r", "st", item="agent")]
        d.not_compared = []
        self.assertEqual(resolve._count(d.diffs), {"+": 0, "-": 2, "?": 0})
        self.assertEqual(resolve._count_agents(d.diffs), {"+": 0, "-": 1})

    def session(self):
        return M.Session(session_id="dd3e603b-x", short_id="dd3e603b", cwd="/h/src",
                         name="n", state="blocked", pending={"+": 0, "-": 30, "?": 1},
                         pending_agents={"+": 0, "-": 1}, version="2.1.339")

    def test_session_panel(self):
        s = self.session()
        d = M.SessionDetail(session=s, not_compared=[],
                            mcp=M.McpStatus(pending=[], failed=[]))
        from unittest import mock
        with mock.patch.object(resolve, "version_behind", lambda v: None):
            out = tui.session_panel(s, d, "/h", 117)
        self.assertEqual(out[1][0], "! restart to apply the settings: drops 29 skills "
                                    "and 1 agent")

    def test_session_facts(self):
        from unittest import mock
        with mock.patch.object(resolve, "version_behind", lambda v: None):
            facts = tui.session_facts(self.session(), "/h")
        self.assertEqual(facts[0], "restart drops 29 skills and 1 agent")

    def test_stale_copy_keeps_agents(self):
        old = self.session()
        new = M.Session(session_id=old.session_id, short_id="dd3e603b", cwd="/h/src")
        out = tui._with_stale_diffs([new], [M.SessionDetail(session=old)])
        self.assertEqual(out[0].pending_agents, {"+": 0, "-": 1})


class UnusedBuiltinTest(unittest.TestCase):
    def state(self, pid, **kw):
        p = M.Plugin(id=pid, name=pid.split("@")[0], marketplace=pid.split("@")[1], **kw)
        return M.PluginState(plugin=p, mark=None, src=None, effective=True, tokens=5,
                             usage=M.Usage(count=0), skills=["x"])

    def test_builtin_left_out(self):
        user = self.state("code-review@mkt")
        builtin = self.state("cc-plugin-x@builtin", builtin=True)
        synced = self.state("lk@acct", synced=True)
        self.assertEqual(resolve.unused_from_states([user, builtin, synced]), [user])


class DiffCountsTest(unittest.TestCase):
    def test_cli_keeps_all(self):
        kids = ([leaf("a%d" % i, "-") for i in range(30)] + [leaf("q", "?")]
                + [leaf("n%d" % i, "n/c") for i in range(16)])
        self.assertTrue(cli._count_line("A", kids).endswith("  -30 ?1 n/c16"))
        kids = [leaf("a", "+"), leaf("b", "+"), leaf("c", "-"), leaf("d", "n/c")]
        self.assertTrue(cli._count_line("g", kids).endswith("  +2 -1 n/c1"))


if __name__ == "__main__":
    unittest.main()
