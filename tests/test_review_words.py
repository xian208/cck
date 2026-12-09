"""Review fixes: a session's pending agents are not counted as skills; the
Unused plugins list leaves built-in plugins out; group rows never cut a
code; a node with nothing expected does not read "1 of 0"; the session
header keeps words before it drops "MCP ok"."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cck import resolve, tui  # noqa: E402
from cck import model as M  # noqa: E402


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

    def test_attention_group_agrees(self):
        kids = [leaf("p:%d" % i, "-") for i in range(29)] + [leaf("cs", "-", "agent")]
        node = M.TreeNode(key="group:attention", kind="group",
                          title="NEEDS ATTENTION (30)", children=kids)
        out = tui.snode_panel(node, 117)
        self.assertEqual(out[1], ("! restart drops 29 skills and 1 agent: the settings "
                                  "changed since the session started", "warn"))
        only = M.TreeNode(key="plugin:cs", kind="group", title="cs",
                          children=[leaf("cs", "-", "agent")])
        self.assertTrue(tui.snode_panel(only, 117)[1][0].startswith(
            "! /reload-plugins or a restart drops 1 agent"))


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

    def test_tool_panel_says_built_in(self):
        out = tui.unused_tool_panel([], 0, 0, 117)
        self.assertIn("built-in", " ".join(t for t, _ in out))


class AggregateNotCutTest(unittest.TestCase):
    def node(self):
        kids = ([leaf("a%d" % i, "-") for i in range(30)] + [leaf("q", "?")]
                + [leaf("n%d" % i, "n/c") for i in range(16)])
        return M.TreeNode(key="group:attention", kind="group", title="A", children=kids)

    def test_narrow_keeps_whole_codes(self):
        self.assertEqual(tui._aggregate(self.node(), 8), "-30 ?1 \u2026")
        self.assertEqual(tui._aggregate(self.node(), 16), "-30 ?1 n/c16")
        kids = [leaf("a", "+"), leaf("b", "+"), leaf("c", "-"), leaf("d", "n/c")]
        node = M.TreeNode(key="g", kind="group", title="g", children=kids)
        self.assertEqual(tui._aggregate(node, 8), "+2-1n/c1")   # all fit unspaced

    def test_cli_width_keeps_all(self):
        self.assertEqual(tui._aggregate(self.node(), None), "-30 ?1 n/c16")


class NothingExpectedTest(unittest.TestCase):
    def test_agents_none_expected(self):
        node = M.TreeNode(key="plugin:cs", kind="plugin", title="cs",
                          children=[leaf("cs", "-", "agent")], loaded=0, expected=0,
                          agents_loaded=1, agents_expected=0)
        self.assertEqual(tui._count_words(node), "1 agent loaded, none expected")

    def test_mixed_over(self):
        kids = [leaf("s", "-"), leaf("cs", "-", "agent")]
        node = M.TreeNode(key="plugin:c", kind="plugin", title="c", children=kids,
                          loaded=2, expected=0, agents_loaded=1, agents_expected=0)
        self.assertEqual(tui._count_words(node),
                         "2 skills loaded, none expected; 1 agent loaded, none expected")
        node = M.TreeNode(key="group:plugins", kind="group", title="P", children=kids,
                          loaded=52, expected=39, agents_loaded=4, agents_expected=3)
        self.assertEqual(tui._count_words(node),
                         "52 skills loaded, 39 expected; 4 agents loaded, 3 expected")

    def test_unchanged(self):
        kids = [leaf("s", ""), leaf("cs", "", "agent")]
        node = M.TreeNode(key="plugin:c", kind="plugin", title="c", children=kids,
                          loaded=2, expected=2, agents_loaded=1, agents_expected=1)
        self.assertEqual(tui._count_words(node), "skills 2 of 2, agents 1 of 1 loaded")
        node = M.TreeNode(key="plugin:c", kind="plugin", title="c", children=[leaf("s", "")],
                          loaded=1, expected=2)
        self.assertEqual(tui._count_words(node), "1 of 2 skills loaded")


class HeaderWordsTest(unittest.TestCase):
    def test_drops_mcp_ok_before_abbreviating(self):
        exp = M.ExpectedSkills(cwd="/x", skills=[M.Skill(name="e%d" % i, short="e%d" % i)
                                                for i in range(49)])
        loaded = (["e%d" % i for i in range(49)] + ["b%d" % i for i in range(15)] + ["o"])
        d = M.SessionDetail(
            session=M.Session(session_id="s", short_id="s", cwd="/x",
                              pending={"+": 6, "-": 0, "?": 1}),
            loaded=loaded, expected=exp, bundled={"b%d" % i: "" for i in range(15)},
            not_compared=[], mcp=M.McpStatus(pending=[], failed=[]))
        full = ("loaded 65 (49 expected + 15 bundled + 1 other), restart adds 6, "
                "1 source not found")
        self.assertEqual(tui.session_summary(d, 200), full + ", MCP ok")
        self.assertEqual(tui.session_summary(d, 84), full)
        # MCP trouble is kept over the long words
        d.mcp = M.McpStatus(pending=[], failed=["srv"])
        self.assertIn("MCP: 1 failed", tui.session_summary(d, 90))


if __name__ == "__main__":
    unittest.main()
