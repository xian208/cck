import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import model, sources as S  # noqa: E402
from cck.model import NA, UNKNOWN  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = F.build()
        self.addCleanup(self.fx.cleanup)
        ctx = self.fx.patched()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)


class PathsTest(Base):
    def test_paths_follow_env(self):
        self.assertEqual(S.home(), self.fx.home)
        self.assertEqual(S.claude_dir(), self.fx.path(".claude"))
        self.assertEqual(S.claude_json_path(), self.fx.path(".claude.json"))
        self.assertEqual(S.cache_dir(), self.fx.path(".cache", "cck"))
        self.assertEqual(S.claude_bin(), self.fx.claude_bin)
        with mock.patch.dict(os.environ):
            os.environ.pop("CCK_CLAUDE_BIN")
            self.assertEqual(S.claude_bin(), "claude")

    def test_encode_path(self):
        self.assertEqual(S.encode_path("/home/u/a-b_c.d"), "-home-u-a-b-c-d")


class FilesTest(Base):
    def test_read_json(self):
        self.assertIsNone(S.read_json(self.fx.path("nope.json")))
        bad = self.fx.path("bad.json")
        self.write(bad, "{not json")
        self.assertIs(S.read_json(bad), UNKNOWN)
        self.assertEqual(S.read_json(self.fx.path(".claude", "settings.json"))["model"], "opus")

    def test_frontmatter(self):
        fm = S.parse_frontmatter('---\nname: x\ndescription: "a: b"\n---\nbody\n')
        self.assertEqual(fm, {"name": "x", "description": "a: b"})
        fm = S.parse_frontmatter("---\nname: y\ndescription: >\n  line one\n  line two\n"
                                 "license: MIT\n---\n")
        self.assertEqual(fm["description"], "line one line two")
        self.assertEqual(fm["license"], "MIT")
        self.assertEqual(S.parse_frontmatter("no frontmatter"), {})

    def test_settings_layers_server(self):
        L = S.read_settings_layers(self.fx.projects["server"])
        self.assertEqual(set(L), set(model.SETTINGS_LAYERS))
        self.assertTrue(L["user"].enabled_plugins[F.SUPERPOWERS])
        self.assertEqual(L["project"].enabled_plugins, {F.PYRIGHT: True})
        self.assertEqual(L["local"].enabled_plugins, {F.FRONTEND: False})
        self.assertEqual(L["local"].skill_overrides, F.SERVER_LOCAL_OVERRIDES)
        self.assertFalse(L["project"].same_as_user)

    def test_settings_layers_home_and_missing(self):
        L = S.read_settings_layers(self.fx.home)
        self.assertTrue(L["project"].same_as_user)
        self.assertEqual(L["local"].enabled_plugins, {F.CONTEXT7: False})
        L = S.read_settings_layers(self.fx.projects["runner"])
        self.assertFalse(L["project"].exists)
        self.assertIsNone(L["project"].data)
        self.assertEqual(L["project"].enabled_plugins, {})

    def test_settings_layers_corrupt(self):
        self.write(self.fx.path(".claude", "settings.json"), "{broken")
        L = S.read_settings_layers(self.fx.projects["runner"])
        self.assertTrue(L["user"].exists)
        self.assertIs(L["user"].data, UNKNOWN)
        self.assertIs(L["user"].enabled_plugins, UNKNOWN)
        self.assertIs(L["user"].skill_overrides, UNKNOWN)

    def test_usage(self):
        u = S.usage()
        self.assertEqual(u["plugins"][F.SUPERPOWERS].count, 48)
        self.assertIn("cc-plugin-tips@builtin", u["plugins"])
        self.assertEqual(u["skills"]["simplify"].last_used_ms, 1794943962901)
        self.write(self.fx.path(".claude.json"), "{")
        self.assertEqual(S.usage(), {"plugins": UNKNOWN, "skills": UNKNOWN})
        os.remove(self.fx.path(".claude.json"))
        self.assertEqual(S.usage(), {"plugins": UNKNOWN, "skills": UNKNOWN})

    def test_session_files(self):
        self.write(self.fx.path(".claude", "sessions", "9999.json"), "{bad")
        sf = S.session_files()
        self.assertEqual(set(sf), {F.SID_HOME, F.SID_STALE})
        self.assertEqual(sf[F.SID_HOME]["tmux"], "0:@0.%0")

    def test_session_files_missing_dir(self):
        shutil.rmtree(self.fx.path(".claude", "sessions"))
        self.assertEqual(S.session_files(), {})


class SkillsTest(Base):
    def test_plugin_skills(self):
        ip = self.fx.path(".claude", "plugins", "cache", F.MKT, "superpowers", "7.0.2")
        sk = S.plugin_skills(ip, "superpowers")
        self.assertEqual([s.name for s in sk], F.PLUGIN_SKILLS[F.SUPERPOWERS])
        self.assertEqual(sk[0].short, "brainstorming")
        self.assertEqual(sk[0].description, F.DESCRIPTIONS["brainstorming"])
        lua = self.fx.path(".claude", "plugins", "cache", F.MKT, "lua-lsp", "1.0.0")
        self.assertEqual(S.plugin_skills(lua, "lua-lsp"), [])
        self.assertIs(S.plugin_skills(None, "x"), UNKNOWN)
        self.assertIs(S.plugin_skills(self.fx.path("missing"), "x"), UNKNOWN)

    def test_plugin_commands_count_as_skills(self):
        ip = self.fx.path("cmdplugin")
        os.makedirs(os.path.join(ip, "commands"))
        with open(os.path.join(ip, "commands", "commit.md"), "w") as f:
            f.write("---\nallowed-tools: Bash(git add:*)\ndescription: Create a git commit\n"
                    "---\nbody\n")
        with open(os.path.join(ip, "commands", "notes.txt"), "w") as f:
            f.write("ignored")
        sk = S.plugin_skills(ip, "commit-commands")
        self.assertEqual([s.name for s in sk], ["commit-commands:commit"])
        self.assertEqual(sk[0].description, "Create a git commit")

    def test_synced_plugin_skills(self):
        ip = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        self.assertEqual([s.name for s in S.plugin_skills(ip, "learning-kit")],
                         F.PLUGIN_SKILLS[F.LEARNING_KIT])

    def test_user_skills(self):
        sk = S.user_skills()
        self.assertEqual([s.name for s in sk], F.USER_SKILLS)
        self.assertEqual(sk[0].source, model.LAYER_SKILLS)
        shutil.rmtree(self.fx.path(".claude", "skills"))
        self.assertEqual(S.user_skills(), [])

    def test_synced_skills(self):
        sk = S.synced_skills()
        self.assertEqual([s.name for s in sk], F.SYNCED_SKILLS)
        self.assertTrue(all(s.source == model.LAYER_ACCOUNT for s in sk))
        self.assertEqual(sk[1].description, F.DESCRIPTIONS["pdf"])


class ClaudeTest(Base):
    def test_allow_list(self):
        for bad in (["plugin", "enable", "x"], ["plugin", "details"],
                    ["plugin", "details", "--scope"], ["plugin", "details", "a", "b"],
                    ["plugin", "list"], ["agents"]):
            self.assertRaises(ValueError, S.run_claude, bad)
        self.assertEqual(self.fx.argv_calls(), [])

    def test_plugin_list(self):
        pl = S.plugin_list()
        by = {p.id: p for p in pl}
        self.assertEqual(sorted(by), sorted(F.INSTALLED_IDS))
        self.assertEqual(by[F.SUPERPOWERS].version, "7.0.2")
        self.assertEqual(by[F.SUPERPOWERS].name, "superpowers")
        self.assertEqual(by[F.SUPERPOWERS].marketplace, F.MKT)
        self.assertIs(by[F.EASEL].version, UNKNOWN)
        self.assertTrue(by[F.EASEL].builtin)
        self.assertIsNone(by[F.EASEL].install_path)
        self.assertTrue(by[F.LEARNING_KIT].synced)
        self.assertFalse(by[F.YSK].enabled)
        self.assertEqual(by[F.CONTEXT7].mcp_servers, ["context7"])
        self.assertEqual(self.fx.argv_calls()[-1]["argv"], ["plugin", "list", "--json"])

    def test_plugin_list_cwd(self):
        S.plugin_list(cwd=self.fx.projects["server"])
        self.assertEqual(self.fx.argv_calls()[-1]["cwd"], self.fx.projects["server"])

    def test_failures_are_unknown(self):
        for mode in ("fail", "garbage"):
            with self.fx.patched(FAKE_CLAUDE_MODE=mode):
                self.assertIs(S.plugin_list(), UNKNOWN, mode)
                self.assertIs(S.agents(), UNKNOWN, mode)
                self.assertIs(S.plugin_details("superpowers"), UNKNOWN, mode)

    def test_timeout_is_unknown(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="timeout"), \
                mock.patch.object(S, "DEFAULT_TIMEOUT", 0.5):
            t = time.monotonic()
            self.assertIs(S.agents(), UNKNOWN)
            self.assertIs(S.run_claude(["plugin", "list", "--json"], timeout=0.3), UNKNOWN)
            self.assertLess(time.monotonic() - t, 10)

    def test_missing_executable(self):
        with self.fx.patched(CCK_CLAUDE_BIN=self.fx.path("no-such-claude")):
            self.assertIs(S.plugin_list(), UNKNOWN)
            self.assertIs(S.agents(), UNKNOWN)

    def test_agents(self):
        a = S.agents()
        self.assertEqual({x["sessionId"] for x in a}, {F.SID_HOME, F.SID_BG})

    def test_plugin_details(self):
        d = S.plugin_details(F.SUPERPOWERS)
        self.assertEqual(d.name, "superpowers")
        self.assertEqual(d.version, "7.0.2")
        self.assertEqual(d.skills, ["brainstorming", "writing-plans"])
        self.assertEqual(d.always_on_tokens, 848)
        self.assertEqual(d.hooks, 1)
        self.assertEqual(d.lsp_servers, 0)
        self.assertEqual(d.per_component["brainstorming"], ("~40", "~2.1k"))
        self.assertEqual(self.fx.argv_calls()[-1]["argv"], ["plugin", "details", "superpowers"])
        self.assertEqual(S.plugin_details("learning-kit").always_on_tokens, 1122)
        self.assertIs(S.plugin_details("pyright-lsp").always_on_tokens, NA)
        c7 = S.plugin_details("context7")
        self.assertEqual((c7.always_on_tokens, c7.mcp_servers, c7.skills), (0, 1, []))
        self.assertIs(S.plugin_details(F.EASEL), UNKNOWN)

    def test_details_cache(self):
        before = self.fx.snapshot()
        d1 = S.plugin_details("superpowers", "7.0.2")
        cache = self.fx.path(".cache", "cck", "details", "superpowers_7.0.2.txt")
        self.assertTrue(os.path.isfile(cache))
        n = len(self.fx.argv_calls())
        d2 = S.plugin_details("superpowers", "7.0.2")
        self.assertEqual(len(self.fx.argv_calls()), n)   # served from cache
        self.assertEqual(model.to_jsonable(d1), model.to_jsonable(d2))
        # Different version -> new call.
        S.plugin_details("superpowers", "7.0.3")
        self.assertEqual(len(self.fx.argv_calls()), n + 1)
        # Corrupt cache -> refetch.
        with open(cache, "w") as f:
            f.write("garbage")
        self.assertEqual(S.plugin_details("superpowers", "7.0.2").always_on_tokens, 848)
        self.assertEqual(before, self.fx.snapshot())   # nothing outside .cache/cck

    def test_details_parse_k_tokens(self):
        d = S.parse_plugin_details("x", "x 1\n  Skills (1)  a\n  Always-on:   ~2.1k tok   added\n")
        self.assertEqual(d.always_on_tokens, 2100)
        self.assertIs(d.hooks, UNKNOWN)

    def test_details_parse_display_name_header(self):
        d = S.parse_plugin_details("design", "Design (design) 1.2.0\n  Skills (1)  a\n"
                                   "  Always-on:   ~619 tok   added\n")
        self.assertEqual(d.version, "1.2.0")
        self.assertEqual(d.always_on_tokens, 619)
        self.assertIs(S.parse_plugin_details("design", "Other (other) 1\n"), UNKNOWN)


class ProjectsTest(Base):
    def test_projects(self):
        ps = {p.path: p for p in S.projects()}
        fx = self.fx
        self.assertEqual(set(ps), set(fx.projects.values()) | {fx.missing_project})
        self.assertTrue(ps[fx.home].is_home)
        self.assertTrue(ps[fx.home].has_transcripts)
        self.assertTrue(ps[fx.projects["server"]].has_transcripts)
        self.assertFalse(ps[fx.projects["runner"]].has_transcripts)   # memory/ only
        self.assertFalse(ps[fx.missing_project].exists)
        self.assertTrue(ps[fx.missing_project].in_claude_json)
        self.assertEqual(S.projects()[0].path, fx.home)

    def test_projects_decoded_from_dirs_only(self):
        # Without ~/.claude.json, names are decoded against the filesystem,
        # including "-" that stands for "-" rather than "/".
        os.remove(self.fx.path(".claude.json"))
        ps = {p.path: p for p in S.projects()}
        self.assertIn(self.fx.projects["server"], ps)
        self.assertIn(self.fx.projects["runner"], ps)
        self.assertIn(self.fx.home, ps)
        self.assertFalse(any(p.in_claude_json for p in ps.values()))
        self.assertNotIn("/tmp/deleted/project", ps)

    def test_projects_corrupt_claude_json(self):
        self.write(self.fx.path(".claude.json"), "{")
        paths = [p.path for p in S.projects()]
        self.assertIn(self.fx.projects["server"], paths)


class TranscriptTest(Base):
    def test_transcript_path(self):
        self.assertEqual(S.transcript_path(self.fx.home, F.SID_HOME),
                         self.fx.transcript(self.fx.home, F.SID_HOME))
        self.assertIsNone(S.transcript_path(self.fx.home, "nope"))

    def test_loaded_skills_fixture(self):
        for cwd, sid in ((self.fx.home, F.SID_HOME), (self.fx.projects["server"], F.SID_BG)):
            self.assertEqual(S.loaded_skills(self.fx.transcript(cwd, sid)), F.LOADED[sid])

    def test_mcp_status_fixture(self):
        for cwd, sid in ((self.fx.home, F.SID_HOME), (self.fx.projects["server"], F.SID_BG)):
            m = S.mcp_status(self.fx.transcript(cwd, sid))
            self.assertEqual(model.to_jsonable(m), F.MCP[sid])

    def _jsonl(self, records, tail=""):
        p = os.path.join(self.fx.root, "t.jsonl")
        F._write_jsonl(p, records, tail)
        return p

    def test_reset_delta_and_duplicates(self):
        h, sid = self.fx.home, "s"
        p = self._jsonl([
            F._skill_listing(["early"], False, h, sid, 1),          # delta before initial
            F._skill_listing(["a", "b"], True, h, sid, 2),
            F._skill_listing(["c"], False, h, sid, 3),
            F._skill_listing(["a", "b", "c"], True, h, sid, 4),     # resumed: full repeat
            F._skill_listing(["c", "d"], False, h, sid, 5),         # duplicate c
            F._skill_listing(["d"], False, h, sid, 6),
        ])
        self.assertEqual(S.loaded_skills(p), ["a", "b", "c", "d"])

    def test_no_initial_or_missing(self):
        p = self._jsonl([F._skill_listing(["x"], False, "/", "s", 1),
                         F._message("user", "hi", "/", "s", 2)])
        self.assertIs(S.loaded_skills(p), UNKNOWN)
        self.assertIs(S.mcp_status(p), UNKNOWN)
        self.assertIs(S.loaded_skills(self.fx.path("missing.jsonl")), UNKNOWN)
        self.assertIs(S.mcp_status(self.fx.path("missing.jsonl")), UNKNOWN)

    def test_empty_initial_is_empty_list(self):
        p = self._jsonl([F._skill_listing([], True, "/", "s", 1)])
        self.assertEqual(S.loaded_skills(p), [])


class PerfTest(unittest.TestCase):
    def test_50mb_transcript_under_3s(self):
        d = tempfile.mkdtemp(prefix="cckperf")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "big.jsonl")
        expected = F.write_big_transcript(p, 50, "/x", "big")
        self.assertGreater(os.path.getsize(p), 50 * 1024 * 1024)
        t = time.monotonic()
        self.assertEqual(S.loaded_skills(p), expected)
        self.assertLess(time.monotonic() - t, 3.0)


class ReadOnlyTest(Base):
    def test_everything_leaves_home_untouched(self):
        before = self.fx.snapshot()
        for d in self.fx.projects.values():
            S.read_settings_layers(d)
            S.plugin_list(cwd=d)
        S.agents()
        S.session_files()
        S.usage()
        S.user_skills()
        S.synced_skills()
        S.projects()
        for p in S.plugin_list():
            S.plugin_details(p.name, p.version if isinstance(p.version, str) else None)
            S.plugin_skills(p.install_path, p.name)
        for cwd, sid in ((self.fx.home, F.SID_HOME), (self.fx.projects["server"], F.SID_BG)):
            S.loaded_skills(self.fx.transcript(cwd, sid))
            S.mcp_status(self.fx.transcript(cwd, sid))
        self.assertEqual(before, self.fx.snapshot())
        allowed = {("plugin", "list", "--json"), ("agents", "--json")}
        for call in self.fx.argv_calls():
            argv = tuple(call["argv"])
            self.assertTrue(argv in allowed or (len(argv) == 3 and argv[:2] ==
                                                ("plugin", "details")), argv)


if __name__ == "__main__":
    unittest.main()
