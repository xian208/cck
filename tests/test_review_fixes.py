"""Regression tests for review findings (one test class per finding).

All tests run the real cck modules against the fake HOME and fake claude.
"""

import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


def run(argv):
    out = io.StringIO()
    code = cli.main(argv, out=out)
    return code, out.getvalue()


def run_json(argv):
    return json.loads(run(argv)[1])


BUILTIN_DETAILS = {
    "cc-plugin-plugin-authoring": "cc-plugin-plugin-authoring\n\nComponent inventory\n"
                                  "  Skills (1)  plugin-authoring\n  MCP servers (0)\n"
                                  "  Always-on:   ~0 tok   added to every session\n",
    "cc-plugin-easel": "cc-plugin-easel\n\nComponent inventory\n  Skills (0)\n"
                       "  MCP servers (0)\n  Always-on:   ~0 tok   added\n",
    "cc-plugin-you-should-know": "cc-plugin-you-should-know\n\nComponent inventory\n"
                                 "  Skills (1)  ysk-tip\n  MCP servers (0)\n"
                                 "  Always-on:   ~0 tok   added\n",
}


class Base(unittest.TestCase):
    def setUp(self):
        sources.reset_memo()
        self.ctx = F.fake_env()
        self.fx = self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)
        self.addCleanup(sources.reset_memo)
        self.home = self.fx.home
        self.server = self.fx.projects["server"]

    def edit_data(self, fn):
        with open(self.fx.data_path, encoding="utf-8") as f:
            d = json.load(f)
        fn(d)
        with open(self.fx.data_path, "w", encoding="utf-8") as f:
            json.dump(d, f)

    def add_builtin_details(self):
        self.edit_data(lambda d: d["details"].update(BUILTIN_DETAILS))

    def write(self, rel, text):
        with open(self.fx.path(*rel.split("/")), "w", encoding="utf-8") as f:
            f.write(text)

    def detail(self, sid):
        for d in resolve.session_details():
            if d.session.session_id == sid:
                return d
        self.fail("session %s not found" % sid)


class BuiltinSkillsTest(Base):
    """Finding 1: built-in plugin skills come from "plugin details"."""

    def test_builtin_skills_known_and_explained(self):
        self.add_builtin_details()
        exp = resolve.expected_skills(self.home)
        names = {s.name: s for s in exp.skills}
        self.assertIn("plugin-authoring", names)
        self.assertEqual(names["plugin-authoring"].plugin_id, F.AUTHORING)
        self.assertNotIn(F.AUTHORING, exp.unknown_plugins)
        ex = resolve.explain("plugin-authoring", self.home)
        self.assertEqual(ex.kind, "skill")
        self.assertIn(F.AUTHORING, ex.summary)

    def test_unexplained_bundled_skill_is_reported(self):
        # Without a Claude Code executable to search, a bare name stays "?".
        self.add_builtin_details()
        os.remove(self.fx.path(".local", "share", "claude", "versions", F.CC_VERSION))
        d = self.detail(F.SID_HOME)
        diffs = {x.name: x for x in d.diffs}
        self.assertEqual(diffs["simplify"].kind, M.DIFF_UNEXPLAINED)
        self.assertIn("bundled", diffs["simplify"].reason)
        self.assertEqual(d.bundled, {})
        ex = resolve.explain("simplify", self.home)
        self.assertEqual(ex.kind, "unknown")
        self.assertIn("source is unknown", ex.summary)

    def test_bundled_skill_attributed(self):
        self.add_builtin_details()
        d = self.detail(F.SID_HOME)
        self.assertEqual(d.bundled["simplify"].evidence, M.EVIDENCE_DESC)
        self.assertEqual(d.bundled["simplify"].version, F.CC_VERSION)
        self.assertNotIn(M.DIFF_UNEXPLAINED, {x.kind for x in d.diffs})
        ex = resolve.explain("simplify", self.home)
        self.assertEqual(ex.kind, "skill")
        self.assertIn("bundled with Claude Code " + F.CC_VERSION, ex.summary)

    def test_disabled_builtin_skill_would_disappear(self):
        self.add_builtin_details()
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [
            F._skill_listing(["ysk-tip"], True, self.home, F.SID_HOME, 1)])
        diffs = {x.name: x for x in self.detail(F.SID_HOME).diffs}
        self.assertEqual((diffs["ysk-tip"].kind, diffs["ysk-tip"].src),
                         (M.DIFF_REMOVE, M.LAYER_BUILTIN))

    def test_builtin_details_failure_stays_unknown(self):
        exp = resolve.expected_skills(self.home)   # fixture has no builtin details
        self.assertIn(F.AUTHORING, exp.unknown_plugins)
        self.assertNotIn(M.DIFF_UNEXPLAINED,
                         {x.kind for x in self.detail(F.SID_HOME).diffs})


class PluginListFailsTest(Base):
    """Findings 2, 7, 12: a failed plugin list is unknown, not "none"."""

    def setUp(self):
        super().setUp()
        os.environ["FAKE_CLAUDE_MODE"] = "fail:plugin list"

    def test_overview_summary_and_flag(self):
        ov = run_json(["overview", "--dir", self.server, "--json"])
        self.assertFalse(ov["plugin_list_ok"])
        self.assertIn("read-only unknown", ov["summary"])
        self.assertNotIn("0 read-only", ov["summary"])

    def test_explain_synced_plugin_and_skill(self):
        for name in ("learning-kit", "superpowers:brainstorming"):
            ex = resolve.explain(name, self.server)
            self.assertIn("unknown (claude plugin list failed", ex.summary, name)

    def test_no_certain_unexplained_diffs(self):
        for sid in (F.SID_HOME, F.SID_BG):
            d = self.detail(sid)
            self.assertNotIn(M.DIFF_UNEXPLAINED, {x.kind for x in d.diffs}, sid)
            self.assertIn(resolve.PLUGIN_LIST_UNKNOWN, d.expected.unknown_plugins)


class McpTokensTest(unittest.TestCase):
    """Finding 3: MCP schemas are not counted, so tokens are unknown."""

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


class SkillUsageTest(Base):
    """Finding 4: skillUsage is attached to skills and shown."""

    def test_usage_on_skills(self):
        ov = resolve.overview(self.server)
        sp = [st for st in ov.states if st.plugin.id == F.SUPERPOWERS][0]
        by = {s.name: s for s in sp.skills}
        self.assertEqual(by["superpowers:brainstorming"].usage.count, 1)
        self.assertIs(by["superpowers:writing-plans"].usage.count, M.UNKNOWN)
        synced = resolve.extra_skill_groups()[resolve.GROUP_SOURCES.index(M.LAYER_ACCOUNT)]
        self.assertEqual({s.name: s.usage.count for s in synced}["anthropic-skills:docs"], 1)

    def test_usage_in_search_and_explain(self):
        _, text = run(["search", "brainstorming", "--dir", self.server])
        self.assertIn("superpowers:brainstorming (ignored off) [1x]", text)
        self.assertIn("used 1x", resolve.explain("superpowers:brainstorming",
                                                  self.server).summary)
        row = tui.skill_row_text(M.Skill(name="a:b", short="b", usage=M.Usage(count=3)),
                                 60, M.LAYER_USER)
        self.assertIn("3x", row)


class IndexUpdatedTest(Base):
    """Finding 5: show the marketplace index update time."""

    def test_index_updated(self):
        ov = run_json(["overview", "--dir", self.server, "--json"])
        st = {s["plugin"]["id"]: s["plugin"] for s in ov["states"]}
        self.assertEqual(st[F.SUPERPOWERS]["index_updated"], F.INDEX_UPDATED)
        self.assertEqual(st[F.LEARNING_KIT]["index_updated"], "n/a")
        ex = resolve.explain("superpowers", self.server)
        self.assertIn("marketplace index updated 2026-12-07", ex.summary)

    def test_missing_index_is_unknown(self):
        os.remove(self.fx.path(".claude", "plugins", "known_marketplaces.json"))
        ov = resolve.overview(self.server)
        sp = [st for st in ov.states if st.plugin.id == F.SUPERPOWERS][0]
        self.assertIs(sp.plugin.index_updated, M.UNKNOWN)
        self.assertIn("index updated unknown", resolve._plugin_summary(sp, False))


class SessionColumnsTest(Base):
    """Finding 6 (low): version and tmux are visible in the session list."""

    def test_sessions_text_has_tmux(self):
        _, text = run(["sessions"])
        line = [ln for ln in text.splitlines() if ln.startswith(F.SID_HOME[:8])][0]
        self.assertIn("0:@0.%0", line)
        self.assertIn("tmux", text.splitlines()[0])   # header row names the columns
        self.assertIn(F.CC_VERSION, line)

    def test_tui_session_title_has_version_and_tmux(self):
        app = tui.App(self.home)
        i = [k for k, it in enumerate(app.items) if it["kind"] == "session"
             and it["session"].session_id == F.SID_HOME][0]
        app.left_sel = i
        screen = "\n".join(app.render(30, 100))
        self.assertIn("v" + F.CC_VERSION, screen)
        self.assertIn("tmux 0:@0.%0", screen)


class MalformedAgentsTest(Base):
    """Finding 7 (high): bad sessionId / cwd types must not crash."""

    def test_bad_types(self):
        bad = [{"sessionId": 12345, "cwd": "/tmp"},
               {"sessionId": "abc", "cwd": ["x"]},
               {"sessionId": ["a"], "cwd": "/tmp"},
               {"sessionId": None, "id": 7, "cwd": {"a": 1}}]
        self.edit_data(lambda d: d["agents"].extend(bad))
        data = run_json(["sessions", "--json"])
        self.assertEqual(len(data["sessions"]), 2 + len(bad))
        code, _ = run(["sessions"])
        self.assertEqual(code, 0)
        app = tui.App(self.home)
        for _ in range(10):
            app.handle_key("down")
            app.render(24, 80)


class UnreadableSkillsDirTest(Base):
    """Finding 8: an unreadable ~/.claude/skills is unknown, not empty."""

    def setUp(self):
        super().setUp()
        if os.geteuid() == 0:
            self.skipTest("root can read anything")
        d = self.fx.path(".claude", "skills")
        os.chmod(d, 0)
        self.addCleanup(lambda: os.path.isdir(d) and os.chmod(d, 0o755))

    def test_unknown_and_no_certain_diffs(self):
        self.assertIs(sources.user_skills(), M.UNKNOWN)
        self.assertIs(sources.synced_skills(), M.UNKNOWN)
        d = self.detail(F.SID_BG)
        self.assertEqual([x for x in d.diffs if x.name.startswith("anthropic-skills:")], [])
        self.assertIn(resolve.USER_SKILLS_UNKNOWN, d.expected.unknown_plugins)
        run(["search", "pdf"])
        tui.App(self.home).render(24, 80)

    def test_missing_dirs_are_empty(self):
        os.chmod(self.fx.path(".claude", "skills"), 0o755)
        import shutil
        shutil.rmtree(self.fx.path(".claude", "skills"))
        self.assertEqual(sources.user_skills(), [])
        self.assertEqual(sources.synced_skills(), [])


class MalformedEnabledPluginsTest(Base):
    """Finding 9: non-boolean enabledPlugins values are unknown."""

    def test_non_bool_values(self):
        self.write("service/hpc-arena-server/.claude/settings.local.json", json.dumps(
            {"enabledPlugins": {F.FRONTEND: "false", F.SUPERPOWERS: None, F.LUA: ["1.0.0"]}}))
        states = {st.plugin.id: st for st in resolve.plugin_states(self.server)}
        for pid in (F.FRONTEND, F.SUPERPOWERS, F.LUA):
            self.assertIs(states[pid].mark, M.UNKNOWN, pid)
            self.assertIs(states[pid].effective, M.UNKNOWN, pid)
        ex = resolve.explain("frontend-design", self.server)
        self.assertIn("unknown", ex.summary)


class DetailsTimeoutTest(Base):
    """Finding 10: failed details calls are memoized and capped."""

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


class InitialWithoutNamesTest(Base):
    """Finding 13: an unreadable full listing resets to unknown."""

    def path(self, records):
        p = os.path.join(self.fx.root, "t.jsonl")
        F._write_jsonl(p, records)
        return p

    def rec(self, att):
        return {"type": "attachment", "attachment": dict(type="skill_listing", **att)}

    def test_reset_to_unknown(self):
        p = self.path([self.rec({"isInitial": True, "names": ["a", "b"]}),
                       self.rec({"isInitial": True, "content": "- c"}),
                       self.rec({"isInitial": False, "names": ["d"]})])
        self.assertIs(sources.loaded_skills(p), M.UNKNOWN)

    def test_later_valid_initial_recovers(self):
        p = self.path([self.rec({"isInitial": True, "content": "- c"}),
                       self.rec({"isInitial": True, "names": ["x"]}),
                       self.rec({"isInitial": False, "names": ["y"]})])
        self.assertEqual(sources.loaded_skills(p), ["x", "y"])


class DeepJsonTest(Base):
    """Finding 14: deeply nested JSON must not crash (RecursionError)."""

    def test_deep_settings_and_transcript(self):
        self.write(".claude/settings.json", "[" * 100000)
        with open(self.fx.transcript(self.server, F.SID_BG), "a") as f:
            f.write('{"attachment":{"type":"skill_listing","names":' + "[" * 100000 + "\n")
        ov = run_json(["overview", "--dir", self.server, "--json"])
        st = {s["plugin"]["id"]: s for s in ov["states"]}
        self.assertEqual(st[F.SUPERPOWERS]["mark"], "unknown")
        self.assertEqual(sources._parse_json("[" * 100000), M.UNKNOWN)
        run_json(["sessions", "--json"])


if __name__ == "__main__":
    unittest.main()
