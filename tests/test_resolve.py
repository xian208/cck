"""Tests for cck.resolve.

Unit tests replace cck.resolve.sources with FakeSources, which serves
fixture-shaped data, so they do not depend on cck/sources.py. Integration
tests run the real sources module against the fake HOME and are skipped if
cck.sources cannot be imported.
"""

import glob
import json
import os
import re
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import model as M  # noqa: E402

try:
    from cck import sources as REAL_SOURCES  # noqa: F401
    SOURCES_ERROR = None
except Exception as e:  # sources.py may not exist yet
    REAL_SOURCES = None
    SOURCES_ERROR = repr(e)
    sys.modules["cck.sources"] = types.ModuleType("cck.sources")

from cck import resolve  # noqa: E402


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


class FakeSources:
    """Minimal stand-in for cck.sources, driven by the fixture tree."""

    def __init__(self, fx):
        self.fx = fx
        with open(fx.data_path, encoding="utf-8") as f:
            self.data = json.load(f)
        self.plugin_list_result = None      # set to M.UNKNOWN to simulate failure
        self.agents_result = None
        self.loaded_override = {}           # sid -> list | UNKNOWN
        self.broken_layers = set()          # layer names to report as UNKNOWN

    def home(self):
        return self.fx.home

    def read_settings_layers(self, d):
        home = os.path.realpath(d) == os.path.realpath(self.fx.home)
        paths = {M.LAYER_USER: self.fx.path(".claude", "settings.json"),
                 M.LAYER_PROJECT: os.path.join(d, ".claude", "settings.json"),
                 M.LAYER_LOCAL: os.path.join(d, ".claude", "settings.local.json")}
        out = {}
        for name, path in paths.items():
            data = M.UNKNOWN if name in self.broken_layers else _read(path)
            ok = isinstance(data, dict)
            out[name] = M.SettingsLayer(
                layer=name, path=path, exists=os.path.exists(path), data=data,
                enabled_plugins=dict(data.get("enabledPlugins", {})) if ok else
                (M.UNKNOWN if data is M.UNKNOWN else {}),
                skill_overrides=dict(data.get("skillOverrides", {})) if ok else
                (M.UNKNOWN if data is M.UNKNOWN else {}),
                same_as_user=(name == M.LAYER_PROJECT and home))
        return out

    def plugin_list(self, cwd=None):
        if self.plugin_list_result is not None:
            return self.plugin_list_result
        out = []
        for d in self.data["plugin_list"]:
            name, _, mkt = d["id"].partition("@")
            out.append(M.Plugin(
                id=d["id"], name=name, marketplace=mkt,
                version=M.UNKNOWN if d["version"] == "unknown" else d["version"],
                scope=d["scope"], install_path=d.get("installPath"),
                enabled=d["enabled"], builtin=mkt == "builtin",
                synced=d["scope"] == "synced", description=d.get("summary", ""),
                mcp_servers=list(d.get("mcpServers", {}))))
        return out

    def plugin_details(self, name, version=None, builtin=None):
        text = self.data["details"].get(name)
        if text is None:
            return M.UNKNOWN
        m = re.search(r"Always-on:\s+~([\d,]+) tok", text)
        return M.PluginDetails(name=name, version=version,
                               always_on_tokens=int(m.group(1).replace(",", "")))

    def agents(self):
        return self.agents_result if self.agents_result is not None else self.data["agents"]

    def session_files(self):
        out = {}
        for p in glob.glob(self.fx.path(".claude", "sessions", "*.json")):
            d = _read(p)
            out[d["sessionId"]] = d
        return out

    def usage(self):
        cj = _read(self.fx.path(".claude.json"))
        return {"plugins": {k: M.Usage(v["usageCount"], v["lastUsedAt"])
                            for k, v in cj["pluginUsage"].items()},
                "skills": {k: M.Usage(v["usageCount"], v["lastUsedAt"])
                           for k, v in cj["skillUsage"].items()}}

    # Pure file readers: use the real implementations against the fake HOME.
    def __getattr__(self, name):
        if name in ("marketplaces", "installed_records", "plugin_json_version",
                    "listing_descriptions", "listing_aliases", "last_full_listing_time",
                    "transcript_version", "claude_executable",
                    "bundled_evidence", "bundled_evidence_pairs", "latest_transcript",
                    "project_skills", "user_commands", "project_commands",
                    "dir_transcripts", "newest_transcripts", "current_version",
                    "version_older", "transcript_project_dir", "versions_dir"):
            return getattr(REAL_SOURCES, name)
        raise AttributeError(name)

    def prefetch_plugin_details(self, requests):
        pass

    def plugin_skills(self, install_path, plugin_name):
        if not install_path or not os.path.isdir(install_path):
            return M.UNKNOWN
        sk = os.path.join(install_path, "skills")
        names = sorted(os.listdir(sk)) if os.path.isdir(sk) else []
        return [M.Skill(name="%s:%s" % (plugin_name, n), short=n,
                        description=F.DESCRIPTIONS.get(n, ""), source="plugin",
                        plugin_id=None, path=os.path.join(sk, n, "SKILL.md"))
                for n in names]

    def user_skills(self):
        return [M.Skill(name=n, short=n, description=F.DESCRIPTIONS[n],
                        source=M.LAYER_SKILLS) for n in F.USER_SKILLS]

    def synced_skills(self):
        return [M.Skill(name=n, short=n.split(":")[1],
                        description=F.DESCRIPTIONS[n.split(":")[1]],
                        source=M.LAYER_ACCOUNT) for n in F.SYNCED_SKILLS]

    def transcript_path(self, cwd, sid):
        p = self.fx.transcript(cwd, sid)
        return p if os.path.exists(p) else None

    def loaded_skills(self, path):
        sid = os.path.basename(path)[:-len(".jsonl")]
        if sid in self.loaded_override:
            return self.loaded_override[sid]
        return list(F.LOADED[sid]) if sid in F.LOADED else M.UNKNOWN

    def mcp_status(self, path):
        sid = os.path.basename(path)[:-len(".jsonl")]
        m = F.MCP.get(sid)
        return M.McpStatus(m["pending"], m["failed"]) if m else M.UNKNOWN


class ResolveTestBase(unittest.TestCase):
    def setUp(self):
        self.fx = F.build()
        self.addCleanup(self.fx.cleanup)
        self.before = self.fx.snapshot()
        self.fake = FakeSources(self.fx)
        saved = resolve.sources
        resolve.sources = self.fake
        self.addCleanup(setattr, resolve, "sources", saved)
        ctx = self.fx.patched()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def tearDown(self):
        self.assertEqual(self.before, self.fx.snapshot())

    def proj(self, key):
        return self.fx.projects[key]

    def states(self, key):
        return {st.plugin.id: st for st in resolve.plugin_states(self.proj(key))}


class MarksTest(ResolveTestBase):
    def test_marks_match_hand_computed(self):
        for key, expected in F.EXPECTED_MARKS.items():
            states = self.states(key)
            for pid, (mark, src) in expected.items():
                self.assertEqual((states[pid].mark, states[pid].src), (mark, src),
                                 "%s %s" % (key, pid))

    def test_home_only_g_space_readonly(self):
        marks = {st.mark for st in self.states("home").values()}
        self.assertTrue(marks <= {M.MARK_GLOBAL, M.MARK_OFF, M.MARK_READONLY,
                                  M.MARK_READONLY_OFF, M.MARK_MISSING}, marks)
        self.assertNotIn(M.MARK_PROJECT, marks)
        self.assertNotIn(M.MARK_OFF_HERE, marks)

    def test_home_local_on_still_g(self):
        with open(self.fx.path(".claude", "settings.local.json"), "w") as f:
            json.dump({"enabledPlugins": {F.LUA: True}}, f)
        self.before = self.fx.snapshot()
        st = self.states("home")[F.LUA]
        self.assertEqual((st.mark, st.src, st.effective), ("G", "local", True))

    def test_ghost_not_installed(self):
        st = self.states("server")[F.GHOST]
        self.assertFalse(st.plugin.installed)
        self.assertFalse(st.effective)
        self.assertIs(st.skills, M.UNKNOWN)

    def test_effective_tokens_usage(self):
        s = self.states("server")
        self.assertTrue(s[F.PYRIGHT].effective)
        self.assertFalse(s[F.FRONTEND].effective)
        self.assertEqual(s[F.SUPERPOWERS].tokens, 848)
        self.assertEqual(s[F.LEARNING_KIT].tokens, 1122)
        self.assertIs(s[F.EASEL].tokens, M.UNKNOWN)
        self.assertEqual(s[F.SUPERPOWERS].usage.count, 48)
        self.assertIs(s[F.EASEL].usage.count, M.UNKNOWN)
        self.assertIs(s[F.EASEL].skills, M.UNKNOWN)
        self.assertFalse(s[F.YSK].effective)

    def test_projectenabled_ignored(self):
        # Fake claude reports projectEnabled false outside home; marks must
        # still come from settings (superpowers is G on the server).
        self.assertEqual(self.states("server")[F.SUPERPOWERS].mark, "G")

    def test_broken_local_layer_gives_unknown(self):
        self.fake.broken_layers = {M.LAYER_LOCAL}
        s = self.states("server")
        self.assertIs(s[F.SUPERPOWERS].mark, M.UNKNOWN)
        self.assertIs(s[F.SUPERPOWERS].effective, M.UNKNOWN)
        self.assertEqual(s[F.EASEL].mark, "=")

    def test_plugin_list_unknown(self):
        self.fake.plugin_list_result = M.UNKNOWN
        s = self.states("server")
        self.assertEqual(s[F.PYRIGHT].mark, "P")
        self.assertIs(s[F.PYRIGHT].plugin.installed, M.UNKNOWN)
        self.assertIs(s[F.PYRIGHT].effective, M.UNKNOWN)
        self.assertNotIn(F.EASEL, s)

    def test_overview(self):
        ov = resolve.overview(self.proj("server"))
        self.assertFalse(ov.is_home)
        self.assertIn("1 project", ov.summary)
        self.assertIn("1 off here", ov.summary)
        ov = resolve.overview(self.proj("home"))
        self.assertTrue(ov.is_home)
        self.assertIn("home", ov.summary)
        json.dumps(resolve.to_json(ov))


class ExpectedTest(ResolveTestBase):
    def names(self, key):
        exp = resolve.expected_skills(self.proj(key))
        return exp, {s.name for s in exp.skills}, {s.name for s in exp.excluded}

    def test_home(self):
        exp, on, off = self.names("home")
        self.assertEqual(on, {"vercel-react-best-practices", "superpowers:brainstorming",
                              "superpowers:writing-plans",
                              "frontend-design:frontend-design", "learning-kit:hint-ladder",
                              "learning-kit:learn-topic", "anthropic-skills:docs",
                              "anthropic-skills:pdf"})
        self.assertEqual(off, set())   # plugin skills ignore skillOverrides
        self.assertEqual(set(exp.unknown_plugins), {F.EASEL, F.AUTHORING})

    def test_server_local_bare_name_does_not_hit_plugin_skill(self):
        _, on, off = self.names("server")
        self.assertIn("superpowers:brainstorming", on)
        self.assertNotIn("frontend-design:frontend-design", on)  # plugin off here
        self.assertIn("superpowers:writing-plans", on)   # user "off" ignored
        self.assertEqual(off, set())

    def test_plugin_skill_override_ignored_everywhere(self):
        path = os.path.join(self.proj("server"), ".claude", "settings.json")
        with open(path, "w") as f:
            json.dump({"skillOverrides": {"superpowers:brainstorming": "off",
                                          "writing-plans": "user-invocable-only"}}, f)
        self.before = self.fx.snapshot()
        exp, on, off = self.names("server")
        self.assertTrue({"superpowers:brainstorming", "superpowers:writing-plans"} <= on)
        s = {x.name: x for x in exp.skills}["superpowers:brainstorming"]
        self.assertIsNone(s.override)
        self.assertEqual(s.override_ignored, "off")

    def test_user_invocable_only_and_name_only(self):
        path = os.path.join(self.proj("server"), ".claude", "settings.json")
        with open(path, "w") as f:
            json.dump({"skillOverrides": {"vercel-react-best-practices": "user-invocable-only",
                                          "docs": "name-only"}}, f)
        self.before = self.fx.snapshot()
        _, on, off = self.names("server")
        self.assertIn("vercel-react-best-practices", off)   # not listed, like "off"
        self.assertIn("anthropic-skills:docs", on)          # listed without description

    def test_local_bare_name_hits_user_skill(self):
        path = os.path.join(self.proj("server"), ".claude", "settings.local.json")
        with open(path, "w") as f:
            json.dump({"skillOverrides": {"vercel-react-best-practices": "off"}}, f)
        self.before = self.fx.snapshot()
        _, on, off = self.names("server")
        self.assertIn("vercel-react-best-practices", off)

    def test_synced_skill_keyed_by_bare_name(self):
        # Spec: account-synced skills follow the user-skill rule (bare name).
        path = os.path.join(self.proj("server"), ".claude", "settings.local.json")
        with open(path, "w") as f:
            json.dump({"skillOverrides": {"docs": "off",
                                          "anthropic-skills:pdf": "off"}}, f)
        self.before = self.fx.snapshot()
        exp, on, off = self.names("server")
        self.assertIn("anthropic-skills:docs", off)   # bare name hits
        self.assertIn("anthropic-skills:pdf", on)     # prefixed key does not
        ex = resolve.explain("anthropic-skills:docs", self.proj("server"))
        self.assertFalse(ex.effective)
        self.assertIn("account-synced skills was not tested", ex.summary)

    def test_local_on_beats_project_off(self):
        # Observed (case i): local "on" wins over project "off" for a user skill.
        d = os.path.join(self.proj("server"), ".claude")
        with open(os.path.join(d, "settings.json"), "w") as f:
            json.dump({"skillOverrides": {"vercel-react-best-practices": "off"}}, f)
        with open(os.path.join(d, "settings.local.json"), "w") as f:
            json.dump({"skillOverrides": {"vercel-react-best-practices": "on"}}, f)
        self.before = self.fx.snapshot()
        _, on, off = self.names("server")
        self.assertIn("vercel-react-best-practices", on)
        with open(os.path.join(d, "settings.local.json"), "w") as f:
            json.dump({}, f)
        self.before = self.fx.snapshot()
        _, on, off = self.names("server")
        self.assertIn("vercel-react-best-practices", off)


class SessionTest(ResolveTestBase):
    def by_id(self):
        return {s.session_id: s for s in resolve.sessions()}

    def test_sessions_list(self):
        ss = self.by_id()
        self.assertEqual(set(ss), {F.SID_HOME, F.SID_BG})  # stale file not listed
        h, b = ss[F.SID_HOME], ss[F.SID_BG]
        self.assertEqual((h.kind, h.state, h.pid, h.tmux, h.version),
                         ("interactive", "busy", 4242, "0:@0.%0", F.CC_VERSION))
        self.assertEqual((b.kind, b.state, b.short_id), ("background", "blocked", "dd3e603b"))
        self.assertIs(b.pid, M.NA)
        # no sessions/<pid>.json: version falls back to the transcript
        self.assertEqual(b.version, F.CC_VERSION)
        self.assertEqual(h.pending, {"+": 2, "-": 1, "?": 0})
        self.assertEqual(b.pending, {"+": 0, "-": 2, "?": 0})

    def test_home_diff(self):
        d = resolve.session_diff(self.by_id()[F.SID_HOME])
        got = {x.name: (x.kind, x.src) for x in d.diffs}
        # simplify is bundled (found in the fake executable) and hidden by
        # "user-invocable-only" in the home local layer; the user-layer "off"
        # for superpowers:writing-plans is ignored (plugin skill).
        self.assertEqual(got, {"learning-kit:learn-topic": ("+", "account"),
                               "anthropic-skills:pdf": ("+", "account"),
                               "simplify": ("-", "local")})
        reason = {x.name: x.reason for x in d.diffs}["simplify"]
        self.assertIn("bundled with Claude Code 2.1.337", reason)
        self.assertNotIn("not verified", reason)
        self.assertEqual(d.bundled["simplify"].evidence, "desc")

    def test_bg_diff_and_mcp(self):
        d = resolve.session_diff(self.by_id()[F.SID_BG])
        got = {x.name: (x.kind, x.src) for x in d.diffs}
        self.assertEqual(got, {"simplify": ("-", "project"),
                               "frontend-design:frontend-design": ("-", "local")})
        self.assertEqual(d.mcp.failed, ["context7"])

    def test_unexplained(self):
        self.fake.loaded_override[F.SID_BG] = list(F.LOADED[F.SID_BG]) + ["mystery:thing"]
        d = resolve.session_diff(self.by_id()[F.SID_BG])
        self.assertIn(("mystery:thing", "?"), [(x.name, x.kind) for x in d.diffs])

    def test_unlisted_name_of_enabled_plugin_not_a_diff(self):
        # Names that neither skills/ nor commands/*.md lists (e.g. agents,
        # nested commands) are "not compared" for an enabled plugin.
        self.fake.loaded_override[F.SID_BG] = list(F.LOADED[F.SID_BG]) + [
            "superpowers:some-command", "frontend-design:other-command"]
        d = resolve.session_diff(self.by_id()[F.SID_BG])
        got = {x.name: x.kind for x in d.diffs}
        self.assertNotIn("superpowers:some-command", got)
        self.assertEqual(got.get("frontend-design:other-command"), "-")

    def test_unknown_transcript(self):
        self.fake.loaded_override[F.SID_BG] = M.UNKNOWN
        b = self.by_id()[F.SID_BG]
        self.assertIs(b.pending, M.UNKNOWN)
        self.assertIs(resolve.session_diff(b).diffs, M.UNKNOWN)

    def test_agents_unknown(self):
        self.fake.agents_result = M.UNKNOWN
        self.assertIs(resolve.sessions(), M.UNKNOWN)


class ExplainSearchTest(ResolveTestBase):
    def test_explain_plugin_local(self):
        e = resolve.explain("frontend-design", self.proj("server"))
        self.assertEqual((e.kind, e.decided_by, e.effective), ("plugin", "local", False))
        self.assertIn("turned off here by local settings", e.summary)
        self.assertEqual([r.layer for r in e.layers], ["user", "project", "local"])

    def test_explain_home_says_so(self):
        e = resolve.explain(F.CONTEXT7, self.proj("home"))
        self.assertEqual(e.decided_by, "local")
        self.assertIn("home directory", e.summary)
        self.assertIn("same file as user", e.layers[1].note)

    def test_explain_readonly(self):
        self.assertEqual(resolve.explain("learning-kit", self.proj("home")).decided_by, "account")
        self.assertEqual(resolve.explain(F.EASEL, self.proj("home")).decided_by, "builtin")

    def test_explain_skill_override(self):
        e = resolve.explain("writing-plans", self.proj("server"))
        self.assertEqual((e.kind, e.name, e.effective, e.decided_by),
                         ("skill", "superpowers:writing-plans", True, "user"))
        self.assertIn("no effect on plugin skills", e.summary)
        user = [r for r in e.layers if r.layer == "user" and r.value == "off"]
        self.assertIn("ignored", user[0].note)

    def test_explain_skill_local_ignored(self):
        e = resolve.explain("superpowers:brainstorming", self.proj("server"))
        self.assertEqual((e.effective, e.decided_by), (True, "user"))
        local = [r for r in e.layers if r.layer == "local" and r.value == "off"]
        self.assertIn("ignored", local[0].note)

    def test_explain_bundled_skill(self):
        e = resolve.explain("simplify", self.proj("server"))
        self.assertEqual((e.kind, e.effective, e.decided_by), ("skill", False, "project"))
        self.assertIn("bundled with Claude Code 2.1.337", e.summary)
        e = resolve.explain("loop", self.proj("runner"))   # no transcript: claude on PATH
        self.assertEqual(e.kind, "unknown")
        # "loop" is in the executable but no session listed it: not bundled.
        e = resolve.explain("loop", self.proj("home"))
        self.assertEqual(e.kind, "unknown")
        e = resolve.explain("simplify", self.proj("home"))  # listed in ~: 2.1.337
        self.assertEqual((e.kind, e.effective, e.decided_by), ("skill", False, "local"))
        self.assertIn("bundled with Claude Code 2.1.337", e.summary)

    def test_explain_skill_of_disabled_plugin(self):
        e = resolve.explain("frontend-design:frontend-design", self.proj("server"))
        self.assertEqual((e.effective, e.decided_by), (False, "local"))

    def test_explain_user_and_unknown(self):
        e = resolve.explain("vercel-react-best-practices", self.proj("runner"))
        self.assertEqual((e.effective, e.decided_by), (True, "skills"))
        self.assertEqual(resolve.explain("nope", self.proj("runner")).kind, "unknown")

    def test_search(self):
        hits = resolve.search("homework", self.proj("home"))
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].state.plugin.id, F.LEARNING_KIT)
        self.assertFalse(hits[0].plugin_matched)
        self.assertEqual([s.name for s in hits[0].skills], ["learning-kit:hint-ladder"])
        hits = resolve.search("PDF", self.proj("home"))
        self.assertIsNone(hits[0].state)
        hits = resolve.search("pyright", self.proj("home"))
        self.assertTrue(hits[0].plugin_matched)
        json.dumps(resolve.to_json(hits))


@unittest.skipIf(REAL_SOURCES is None, "cck.sources not importable: %s" % SOURCES_ERROR)
class IntegrationTest(unittest.TestCase):
    """Real cck.sources against the fake HOME and fake claude."""

    def setUp(self):
        self.fx = F.build()
        self.addCleanup(self.fx.cleanup)
        ctx = self.fx.patched()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.assertIs(resolve.sources, REAL_SOURCES)

    def test_marks_sessions_readonly(self):
        before = self.fx.snapshot()
        for key, expected in F.EXPECTED_MARKS.items():
            states = {st.plugin.id: st for st in resolve.plugin_states(self.fx.projects[key])}
            for pid, (mark, src) in expected.items():
                self.assertEqual((states[pid].mark, states[pid].src), (mark, src),
                                 "%s %s" % (key, pid))
        ss = {s.session_id: s for s in resolve.sessions()}
        self.assertEqual(set(ss), {F.SID_HOME, F.SID_BG})
        self.assertEqual(ss[F.SID_HOME].pending, {"+": 2, "-": 1, "?": 0})
        self.assertEqual(ss[F.SID_BG].pending, {"+": 0, "-": 2, "?": 0})
        self.assertEqual(before, self.fx.snapshot())
        self.assertTrue(os.listdir(self.fx.path(".cache", "cck", "bundled")))
        allowed = [["plugin", "list", "--json"], ["agents", "--json"]]
        for call in self.fx.argv_calls():
            self.assertTrue(call["argv"] in allowed or call["argv"][:2] == ["plugin", "details"],
                            call)


if __name__ == "__main__":
    unittest.main()
