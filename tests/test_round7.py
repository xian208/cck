"""Regression tests for the round 7 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402
from test_round1 import Base  # noqa: E402


def _ip(fx, *parts):
    return fx.path(".claude", "plugins", "cache", F.MKT, *parts)


# 1 (medium): plugin descriptions from plugin.json / marketplace entry
# 8 (low): MCP servers a plugin brings
class PluginManifestTest(Base):
    def setUp(self):
        super().setUp()
        c7 = _ip(self.fx, "context7", "99f40fddc9a3")
        F._write_json(os.path.join(c7, ".claude-plugin", "plugin.json"), {
            "name": "context7",
            "description": "Fetches library documentation for the zebrafish toolkit."})
        lua = _ip(self.fx, "lua-lsp", "1.0.0")
        F._write_json(os.path.join(lua, ".mcp.json"),
                      {"mcpServers": {"lua-docs": {"type": "http"}}})
        mkt = self.fx.path(".claude", "plugins", "marketplaces", F.MKT,
                           ".claude-plugin", "marketplace.json")
        with open(mkt, encoding="utf-8") as f:
            data = json.load(f)
        for e in data["plugins"]:
            if e["name"] == "pyright-lsp":
                e["description"] = "Python language server with okapi checks."
        F._write_json(mkt, data)
        self.changed()

    def plugin(self, pid, d=None):
        for st in resolve.plugin_states(d or self.home, with_tokens=False):
            if st.plugin.id == pid:
                return st.plugin
        self.fail(pid)

    def test_description_from_plugin_json(self):
        self.assertIn("zebrafish", self.plugin(F.CONTEXT7).description)
        hits = resolve.search("zebrafish", self.home)
        self.assertEqual([h.state.plugin.id for h in hits if h.state], [F.CONTEXT7])
        self.assertEqual(hits[0].skills, [])   # skill-less: found by its description

    def test_description_from_marketplace_entry(self):
        self.assertIn("okapi", self.plugin(F.PYRIGHT).description)
        hits = resolve.search("okapi", self.server)
        self.assertEqual([h.state.plugin.id for h in hits if h.state], [F.PYRIGHT])

    def test_builtin_summary_kept(self):
        self.assertEqual(self.plugin(F.EASEL).description, "Builtin Easel")

    def test_search_text_shows_description(self):
        out = io.StringIO()
        cli.main(["search", "zebrafish", "--dir", self.home], out=out)
        text = out.getvalue()
        self.assertIn("zebrafish toolkit", text)
        self.assertIn("MCP servers: context7", text)

    def test_mcp_servers(self):
        self.assertEqual(self.plugin(F.CONTEXT7).mcp_servers, ["context7"])   # plugin list
        self.assertEqual(self.plugin(F.LUA).mcp_servers, ["lua-docs"])        # .mcp.json
        self.assertEqual(self.plugin(F.FRONTEND).mcp_servers, [])
        ex = resolve.explain("context7", self.home)
        self.assertIn("MCP servers it brings: context7.", ex.summary.splitlines()[0])
        self.assertIn("lua-docs", resolve.explain("lua-lsp", self.home).summary)
        out = io.StringIO()
        cli.main(["overview", "--json", "--dir", self.home], out=out)
        data = json.loads(out.getvalue())
        got = {s["plugin"]["id"]: s["plugin"]["mcp_servers"] for s in data["states"]}
        self.assertEqual(got[F.LUA], ["lua-docs"])

    def test_server_names(self):
        self.assertEqual(sources._server_names({"a": {}, "b": {}}), ["a", "b"])
        self.assertEqual(sources._server_names({"mcpServers": "./x.json"}), [])
        self.assertEqual(sources._server_names(M.UNKNOWN), [])
        self.assertEqual(sources._server_names(None), [])

    def test_unreadable_manifest(self):
        lua = _ip(self.fx, "lua-lsp", "1.0.0")
        with open(os.path.join(lua, ".mcp.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.changed()
        self.assertEqual(self.plugin(F.LUA).mcp_servers, [])


# 2 (medium): the skill name keeps most of the row next to an override
class SkillRowNameTest(unittest.TestCase):
    def test_name_kept_at_80(self):
        for kw in ({"override": "user-invocable-only"},
                   {"override_ignored": "user-invocable-only"}):
            s = M.Skill(name="frontend-design:frontend-design", short="frontend-design",
                        **kw)
            row = tui.skill_row_text(s, 53)   # right pane at 80 columns
            self.assertIn("frontend-design", row)
            self.assertIn("user", row)
        s = M.Skill(name="p:brainstorming", short="brainstorming", override="on")
        self.assertRegex(tui.skill_row_text(s, 53), r"brainstorming +on ")


# 3 (medium): guards against false or missing results in resolve.py
class GuardTest(Base):
    def test_unknown_plugin_state_not_compared(self):
        st = M.PluginState(plugin=M.Plugin(id="p@m", name="p", marketplace="m"),
                           mark=M.UNKNOWN, src=M.UNKNOWN, effective=M.UNKNOWN, skills=[])
        exp = M.ExpectedSkills(cwd=self.home)
        skipped = []
        out = resolve._diffs(["p:x"], exp, [st], {}, False, skipped=skipped)
        self.assertEqual(out, [])
        self.assertEqual([x.name for x in skipped], ["p:x"])
        self.assertIn("the state of plugin p@m is unknown", skipped[0].reason)

    def test_gone_synced_skill_removed(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(F._skill_listing(["anthropic-skills:gone"], False,
                                                self.home, F.SID_HOME, 90)) + "\n")
        self.changed()
        d = self.detail(F.SID_HOME)
        got = [x for x in d.diffs if x.name == "anthropic-skills:gone"]
        self.assertEqual(len(got), 1, d.diffs)
        self.assertEqual((got[0].kind, got[0].src), (M.DIFF_REMOVE, M.LAYER_ACCOUNT))
        self.assertIn("no longer in synced skills", got[0].reason)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads anything")
    def test_unreadable_skills_dir(self):
        d = self.fx.path(".claude", "skills")
        os.chmod(d, 0)
        self.addCleanup(os.chmod, d, 0o755)
        self.changed()
        ex = resolve.explain("no-such-skill", self.home)
        self.assertEqual(ex.kind, "unknown")
        self.assertIn("unknown (the skills directory could not be read)", ex.summary)

    def test_badge_settings_unknown(self):
        with open(os.path.join(self.server, ".claude", "settings.local.json"), "w",
                  encoding="utf-8") as f:
            f.write("{broken")
        # runner names no plugin anywhere: only the unreadable file can say "unk".
        with open(os.path.join(self.runner, ".claude", "settings.local.json"), "w",
                  encoding="utf-8") as f:
            f.write("{broken")
        self.changed()
        self.assertEqual(resolve.project_badge(self.server), "settings unk")
        self.assertEqual(resolve.project_badge(self.runner), "settings unk")


# 4 (low): explain follows skill aliases from the listing
class AliasExplainTest(Base):
    def test_alias(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        rec = F._skill_listing(["vercel-react-best-practices"], False, self.home,
                               F.SID_HOME, 91)
        rec["attachment"]["content"] = ("- vercel-react-best-practices (vrbp): "
                                        "React and Next.js performance")
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        self.changed()
        self.assertEqual(sources.listing_aliases(t), {"vrbp": "vercel-react-best-practices"})
        ex = resolve.explain("vrbp", self.home)
        self.assertEqual(ex.kind, "skill")
        self.assertTrue(ex.summary.startswith(
            "vrbp: alias of vercel-react-best-practices. vercel-react-best-practices: "),
            ex.summary)
        self.assertEqual(resolve.explain("nope", self.home).kind, "unknown")

    def test_regex_groups(self):
        m = sources._LISTING_LINE.match("- ship-local (ship): On GitHub, commit")
        self.assertEqual(m.groups(), ("ship-local", "ship", "On GitHub, commit"))


# 5 (low): only built-in plugins key the details cache on the claude binary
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
        with open(self.fx.data_path, encoding="utf-8") as f:
            data = json.load(f)
        data["details"]["frontend-design"] = F._details_text(
            "frontend-design", "1.1.1", F.FRONTEND, ["frontend-design"], "999")
        with open(self.fx.data_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        sources.reset_memo()
        self.assertEqual(sources.plugin_details("frontend-design", None,
                                                builtin=False).always_on_tokens, 999)


# 6 (low): not-compared count at 80 columns
class NarrowSummaryTest(unittest.TestCase):
    def detail(self):
        exp = M.ExpectedSkills(cwd="/x", skills=[M.Skill(name="a%d" % i, short="a%d" % i)
                                                 for i in range(50)])
        loaded = ["a%d" % i for i in range(50)] + ["b%d" % i for i in range(20)]
        return M.SessionDetail(
            session=M.Session(session_id="s", short_id="s", cwd="/x",
                              pending={"+": 3, "-": 12, "?": 4}),
            loaded=loaded, expected=exp, bundled={"b%d" % i: None for i in range(10)},
            not_compared=[M.NotCompared("c%d" % i) for i in range(10)],
            mcp=M.McpStatus(pending=["x"], failed=[]))

    def test_header_keeps_nc(self):
        d = self.detail()
        narrow = tui._session_summary(d, True, mcp=False)
        text = tui.session_summary(d, tui.dwidth(narrow) - 1)
        self.assertEqual(text, "loaded 70, pending +3 -12 ?4, 10 n/c")
        self.assertIn("10 n/c", tui.session_summary(d, 53 - 1))

    def test_left_pane_fits(self):
        d = self.detail()
        d.session.pending = {"+": 0, "-": 2, "?": 0}
        items = tui.left_items([], [d.session], "/home/u", {}, {"s": 10})
        info = [x["text"] for x in items if x["kind"] == "info"]
        self.assertEqual(info, ["    pending -2, 10 n/c"])
        self.assertLessEqual(tui.dwidth(info[0]), tui.LEFT_NARROW)


# 7 (low): legends say what "unk" means
class LegendUnkTest(unittest.TestCase):
    def test_unk_explained(self):
        self.assertIn("unk=unknown", tui.LEGEND_SESSION)
        self.assertIn("unk=unkn", tui.LEGEND_SESSION_SHORT)   # round 8: not "unk=?"
        self.assertIn("unk=unknown", tui.LEGEND_HOME)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_HOME_TINY), 57)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION_SHORT), 57)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION), 77)


if __name__ == "__main__":
    unittest.main()
