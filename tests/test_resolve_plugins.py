"""Plugin states: marks and sources from the settings layers, read-only and
not-installed plugins, the overview summary, project badges, latest
versions, usage, manifests and a failed plugin list."""

import datetime
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, ResolveTestBase, run, run_json, select_item, explained  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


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


class IntegrationTest(Base):
    """Real cck.sources against the fake HOME and fake claude (Base checks
    that HOME is unchanged)."""

    def test_marks_sessions_readonly(self):
        self.assertIs(resolve.sources, sources)
        for key, expected in F.EXPECTED_MARKS.items():
            states = {st.plugin.id: st for st in resolve.plugin_states(self.fx.projects[key])}
            for pid, (mark, src) in expected.items():
                self.assertEqual((states[pid].mark, states[pid].src), (mark, src),
                                 "%s %s" % (key, pid))
        ss = {s.session_id: s for s in resolve.sessions()}
        self.assertEqual(set(ss), {F.SID_HOME, F.SID_BG})
        self.assertEqual(ss[F.SID_HOME].pending, {"+": 2, "-": 1, "?": 0})
        self.assertEqual(ss[F.SID_BG].pending, {"+": 0, "-": 2, "?": 0})
        self.assertTrue(os.listdir(self.fx.path(".cache", "cck", "bundled")))
        allowed = [["plugin", "list", "--json"], ["agents", "--json"]]
        for call in self.fx.argv_calls():
            self.assertTrue(call["argv"] in allowed or call["argv"][:2] == ["plugin", "details"],
                            call)


MISSING = "nothere@" + F.MKT   # named in settings, not installed


def states(d):
    return {st.plugin.id: st for st in resolve.plugin_states(d)}


# settings layers decide built-in and synced plugins too
class ReadOnlyLayersTest(Base):
    def setUp(self):
        super().setUp()
        self.write_settings(os.path.join(self.server, ".claude", "settings.json"),
                            enabledPlugins={F.PYRIGHT: True, F.LEARNING_KIT: False,
                                            F.YSK: True})
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            enabledPlugins={F.FRONTEND: False, F.EASEL: False})
        self.changed()

    def test_marks_and_sources(self):
        st = states(self.server)
        self.assertEqual((st[F.LEARNING_KIT].mark, st[F.LEARNING_KIT].src,
                          st[F.LEARNING_KIT].effective), ("-", "project", False))
        self.assertEqual((st[F.YSK].mark, st[F.YSK].src, st[F.YSK].effective),
                         ("=", "project", True))
        self.assertEqual((st[F.EASEL].mark, st[F.EASEL].src), ("-", "local"))
        # Not named in any layer: plugin list decides, as before.
        self.assertEqual((st[F.AUTHORING].mark, st[F.AUTHORING].src), ("=", "builtin"))
        # The runner has no settings: YSK is off by default there.
        self.assertEqual(states(self.runner)[F.YSK].mark, "-")

    def test_summary_counts_them(self):
        ov = resolve.overview(self.server)
        self.assertIn("2 project on", ov.summary)          # pyright [P], YSK [=]
        self.assertIn("3 off here", ov.summary)            # frontend, learning-kit, easel
        self.assertIn("1 read-only", ov.summary)           # only authoring is left
        rows = {r["state"].plugin.id: r["text"] for r in
                tui.overview_rows(ov, set(), 80) if r["kind"] == "plugin"}
        self.assertIn("off      learning-kit", rows[F.LEARNING_KIT])
        self.assertTrue(rows[F.LEARNING_KIT].rstrip().endswith("project"))

    def test_explain_credits_the_layer(self):
        ex = resolve.explain("learning-kit:learn-topic", self.server)
        self.assertIn("off, decided by project settings", ex.summary)
        deciders = [r.layer for r in ex.layers if r.decides]
        self.assertIn("project", deciders)
        ex = resolve.explain(F.EASEL, self.server)
        self.assertEqual((ex.effective, ex.decided_by), (False, "local"))
        self.assertIn("decided by enabledPlugins in local settings", ex.summary)
        self.assertEqual([r.layer for r in ex.layers if r.decides], ["local"])

    def test_badge_counts_them_and_agrees_with_summary(self):
        self.assertEqual(resolve.project_badge(self.server), "+1P -3x")
        self.assertIn("3 off here", resolve.overview(self.server).summary)

    def test_session_diff_uses_the_layer(self):
        d = self.detail(F.SID_BG)
        gone = {x.name: x for x in d.diffs if x.kind == M.DIFF_REMOVE}
        self.assertEqual(gone["learning-kit:learn-topic"].src, "project")
        self.assertIn("project settings", gone["learning-kit:learn-topic"].reason)

    def test_home_user_layer(self):
        self.write_settings(self.fx.path(".claude", "settings.json"),
                            enabledPlugins={F.SUPERPOWERS: True, F.EASEL: False})
        self.changed()
        st = states(self.home)[F.EASEL]
        self.assertEqual((st.mark, st.src), ("-", "user"))


# not-installed plugins have their own mark and the right on/off word
class NotInstalledTest(Base):
    def test_mark_and_text(self):
        st = states(self.server)[F.GHOST]
        self.assertEqual((st.mark, st.src, st.effective, st.configured),
                         ("!", "user", False, True))
        self.assertEqual(resolve.explain(F.GHOST, self.server).summary,
                         "ghost-plugin: on by user settings, but not installed.")
        rows = [r["text"] for r in tui.overview_rows(resolve.overview(self.server), set(), 80)
                if r["kind"] == "plugin"]
        self.assertTrue(any(t[3:].startswith("missing  ghost-plugin") for t in rows), rows)

    def test_off_here_but_not_installed(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            enabledPlugins={F.FRONTEND: False, F.GHOST: False})
        self.changed()
        self.assertEqual(resolve.explain(F.GHOST, self.server).summary,
                         "ghost-plugin: off by local settings, but not installed.")

    def test_badge_skips_not_installed(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.json"),
                            enabledPlugins={F.PYRIGHT: True, MISSING: True})
        self.changed()
        self.assertEqual(resolve.project_badge(self.server), "+1P -1x")
        ov = resolve.overview(self.server)
        self.assertIn("2 not installed", ov.summary)
        self.assertIn("1 project on", ov.summary)
        self.assertIn("1 off here", ov.summary)


class MalformedEnabledPluginsTest(Base):
    """Non-boolean enabledPlugins values are unknown."""

    def test_non_bool_values(self):
        F._write(os.path.join(self.server, ".claude", "settings.local.json"), json.dumps(
            {"enabledPlugins": {F.FRONTEND: "false", F.SUPERPOWERS: None, F.LUA: ["1.0.0"]}}))
        self.changed()
        states = {st.plugin.id: st for st in resolve.plugin_states(self.server)}
        for pid in (F.FRONTEND, F.SUPERPOWERS, F.LUA):
            self.assertIs(states[pid].mark, M.UNKNOWN, pid)
            self.assertIs(states[pid].effective, M.UNKNOWN, pid)
        ex = resolve.explain("frontend-design", self.server)
        self.assertIn("unknown", ex.summary)


# overview summary buckets and update count
class SummaryTest(Base):
    def test_home_summary(self):
        ov = resolve.overview(self.home)
        # ghost-plugin is named in user settings but not installed
        # Actionable counts first; cc-plugin-you-should-know is a read-only plugin
        # that is off by default.
        self.assertTrue(ov.summary.startswith("1 update available, 1 not installed, "
                                              "2 user on, 3 off, 4 read-only (1 off)"),
                        ov.summary)

    def test_home_local_on_counts_as_local(self):
        self.write_settings(self.fx.path(".claude", "settings.local.json"),
                            enabledPlugins={F.CONTEXT7: False, F.PYRIGHT: True})
        self.changed()
        ov = resolve.overview(self.home)
        st = {s.plugin.id: s for s in ov.states}
        self.assertEqual((st[F.PYRIGHT].mark, st[F.PYRIGHT].src), ("G", "local"))
        self.assertIn("2 user + 1 local on", ov.summary)

    def test_update_count_in_cli(self):
        _, text = run(["overview", "--dir", self.server])
        self.assertIn("1 update available", text.splitlines()[1])
        self.assertEqual(text.rstrip().splitlines()[-2:], [tui.LEGEND_PLUGINS, tui.LEGEND_SRC])
        _, text = run(["overview", "--dir", self.home])
        self.assertEqual(text.rstrip().splitlines()[-2:], [tui.LEGEND_HOME, tui.LEGEND_SRC])


# project rows show where they differ from user settings
class ProjectBadgeTest(Base):
    def test_badges(self):
        self.assertEqual(resolve.project_badge(self.server), "+1P -1x")
        # ~: local settings turn context7 off against user settings.
        self.assertEqual(resolve.project_badge(self.home), "-1x")
        self.assertEqual(resolve.project_badge(self.runner), "")
        app = tui.App(self.home)
        i = [k for k, it in enumerate(app.items) if it["kind"] == "project"
             and it["project"].path == self.server][0]
        self.assertEqual(resolve.project_badge_plugins(self.server),
                         (["pyright-lsp"], ["frontend-design"]))
        texts = [tui.left_text(x, 24, self.home, False).strip() for x in app.items[i + 1:i + 3]]
        self.assertEqual(texts, ["pyright-lsp on here", "1 plugin off here"])
        self.assertFalse(app.items[i + 1]["sel"])
        screen = "\n".join(app.render(24, 80))
        self.assertIn("pyright-lsp on here", screen)


# ~ gets a badge from local settings
class HomeBadgeTest(Base):
    def test_badge(self):
        self.assertEqual(resolve.project_badge(self.home), "-1x")
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.home)
        i = app.left_sel
        self.assertEqual(tui.left_text(app.items[i + 1], 24, self.home, False).strip(),
                         "context7 off here")
        # The panel says it briefly; e says it in full.
        self.assertIn("local settings: context7 off here", app.detail_text(400))
        self.assertIn("Local settings (~/.claude/settings.local.json) differ from user "
                      "settings: 1 plugin turned off here (context7).", explained(app))

    def test_on_here(self):
        self.write_settings(self.fx.path(".claude", "settings.local.json"),
                            enabledPlugins={F.PYRIGHT: True})
        self.changed()
        self.assertEqual(resolve.project_badge(self.home), "+1P")

    def test_no_local(self):
        os.remove(self.fx.path(".claude", "settings.local.json"))
        self.changed()
        self.assertEqual(resolve.project_badge(self.home), "")


class LatestTest(Base):
    def states(self, d=None):
        return {st.plugin.id: st for st in resolve.plugin_states(d or self.server)}

    def test_fixture_latest(self):
        st = self.states()
        for pid, (latest, status) in F.EXPECTED_LATEST.items():
            self.assertEqual((st[pid].plugin.latest, st[pid].plugin.latest_status),
                             (latest, status), pid)
        self.assertIs(st[F.LEARNING_KIT].plugin.latest, M.NA)
        self.assertIs(st[F.EASEL].plugin.latest_status, M.NA)
        self.assertIs(st[F.GHOST].plugin.latest, M.UNKNOWN)

    def test_json_and_row_marker(self):
        ov = {s["plugin"]["id"]: s["plugin"]
              for s in run_json(["overview", "--dir", self.server, "--json"])["states"]}
        self.assertEqual(ov[F.FRONTEND]["latest"], "1.2.0")
        self.assertEqual(ov[F.FRONTEND]["latest_status"], "outdated")
        self.assertEqual(ov[F.LEARNING_KIT]["latest"], "n/a")
        st = self.states()
        row = tui.plugin_row_text(st[F.FRONTEND], 77)
        self.assertIn("1.1.1*", row)
        self.assertIn("1.2.0", row)
        self.assertNotIn("*", tui.plugin_row_text(st[F.SUPERPOWERS], 77))
        self.assertIn("99f40f*", tui.fmt_installed(M.Plugin(
            id="x@m", name="x", marketplace="m", version="99f40fddc9a3",
            latest_status=M.LATEST_OUTDATED)))
        self.assertIn("*=update", tui.LEGEND_PLUGINS)
        self.assertIn("ver 1.0.0*", "\n".join(tui.HELP_TEXT))

    def test_explain_texts_and_staleness(self):
        ex = resolve.explain("frontend-design", self.fx.projects["runner"])
        self.assertIn("Update available: 1.1.1 -> 1.2.0", ex.summary)
        self.assertIn("marketplace index updated 2026-12-07", ex.summary)
        saved = resolve._now
        self.addCleanup(setattr, resolve, "_now", saved)
        resolve._now = lambda: datetime.datetime(2027, 1, 30, tzinfo=datetime.timezone.utc)
        ex = resolve.explain("superpowers", self.server)
        self.assertIn("Latest 7.0.2: up to date", ex.summary)
        self.assertIn("53d ago, stale", ex.summary)

    def test_marketplaces_reader(self):
        m = sources.marketplaces()
        self.assertEqual(m[F.MKT].commit, F.MKT_SHA)                 # .gcs-sha
        self.assertEqual(m[F.MKT].fresh, F.INDEX_UPDATED)
        g = m[F.GIT_MKT]
        self.assertEqual(g.commit, F.GIT_SHA)                         # packed-refs
        self.assertEqual(g.fresh, "2026-10-24T18:14:57Z")             # logs/HEAD
        loose = "1" * 40
        ref = os.path.join(g.location, ".git", "refs", "heads", "main")
        with open(ref, "w") as f:
            f.write(loose + "\n")
        self.changed()
        self.assertEqual(sources.marketplaces()[F.GIT_MKT].commit, loose)

    def test_missing_files_unknown(self):
        os.remove(self.fx.path(".claude", "plugins", "known_marketplaces.json"))
        self.changed()
        st = self.states()
        self.assertIs(st[F.SUPERPOWERS].plugin.latest, M.UNKNOWN)
        self.assertIs(st[F.SUPERPOWERS].plugin.latest_status, M.UNKNOWN)
        self.assertIn("Latest version unknown", resolve._plugin_summary(st[F.SUPERPOWERS], False))


class LatestUnitTest(unittest.TestCase):
    """latest_version() with hand-made marketplace data (no files needed)."""

    SHA = "b" * 40

    def run_case(self, entry, installed="1.0.0", rec_sha="a" * 40, index_extra=None,
                 present=True, commit="c" * 40):
        index = {"plugins": [entry] if entry else []}
        index.update(index_extra or {})
        mk = M.MarketplaceInfo(name="m", location="/nonexistent", present=present,
                               commit=commit, index=index)
        p = M.Plugin(id="p@m", name="p", marketplace="m", version=installed)
        recs = {"p@m": {"version": installed, "gitCommitSha": rec_sha}}
        return resolve.latest_version(p, {"m": mk}, recs)

    def test_object_sources(self):
        url = {"source": "url", "url": "u", "sha": self.SHA}
        self.assertEqual(self.run_case({"name": "p", "source": url}, rec_sha=self.SHA)[:2],
                         ("1.0.0", M.LATEST_CURRENT))
        latest, status, note = self.run_case({"name": "p", "source": url})
        self.assertEqual((latest, status), (M.UNKNOWN, M.LATEST_OUTDATED))
        self.assertIn("bbbbbbb", note)
        self.assertEqual(self.run_case({"name": "p", "source": url},
                                       installed="aaaaaaaaaaaa")[:2],
                         ("bbbbbbbbbbbb", M.LATEST_OUTDATED))
        sub = {"source": "git-subdir", "url": "u", "path": "x", "ref": "main", "sha": self.SHA}
        self.assertEqual(self.run_case({"name": "p", "version": "1.1.0", "source": sub})[:2],
                         ("1.1.0", M.LATEST_OUTDATED))
        gh = {"source": "github", "repo": "o/r", "ref": "main"}
        self.assertEqual(self.run_case({"name": "p", "source": gh})[:2],
                         (M.UNKNOWN, M.UNKNOWN))
        self.assertEqual(self.run_case({"name": "p", "version": "1.0.0", "source": gh})[:2],
                         ("1.0.0", M.LATEST_CURRENT))

    def test_index_lookups(self):
        self.assertEqual(self.run_case(None)[2], "not in marketplace index")
        self.assertEqual(self.run_case(None, index_extra={"renames": {"p": None}})[2],
                         "not in marketplace index")
        self.assertEqual(self.run_case({"name": "q", "version": "2.0.0", "source": {}},
                                       index_extra={"renames": {"p": "q"}})[0], "2.0.0")
        self.assertEqual(self.run_case({"name": "p"}, present=False)[2],
                         "marketplace not present")

    def test_hash_version_relative_source(self):
        self.assertEqual(self.run_case({"name": "p", "source": "./p"},
                                       installed="cccccccccccc", rec_sha="c" * 40)[:2],
                         ("cccccccccccc", M.LATEST_CURRENT))
        self.assertEqual(self.run_case({"name": "p", "source": "./p"},
                                       installed="aaaaaaaaaaaa")[:2],
                         ("cccccccccccc", M.LATEST_OUTDATED))
        self.assertEqual(self.run_case({"name": "p", "source": "./p"},
                                       commit=M.UNKNOWN)[:2], (M.UNKNOWN, M.UNKNOWN))

    def test_compare_versions(self):
        c = resolve.compare_versions
        self.assertEqual(c("1.0.1", "1.0.1"), M.LATEST_CURRENT)
        self.assertEqual(c("1.0.9", "1.0.10"), M.LATEST_OUTDATED)
        self.assertEqual(c("2.0.0", "1.9.9"), M.LATEST_DIFFERENT)
        self.assertEqual(c("1.0.0-beta", "1.0.0"), M.LATEST_DIFFERENT)
        self.assertIs(c(M.UNKNOWN, "1.0.0"), M.UNKNOWN)


class IndexUpdatedTest(Base):
    """Show the marketplace index update time."""

    def test_index_updated(self):
        ov = run_json(["overview", "--dir", self.server, "--json"])
        st = {s["plugin"]["id"]: s["plugin"] for s in ov["states"]}
        self.assertEqual(st[F.SUPERPOWERS]["index_updated"], F.INDEX_UPDATED)
        self.assertEqual(st[F.LEARNING_KIT]["index_updated"], "n/a")
        ex = resolve.explain("superpowers", self.server)
        self.assertIn("marketplace index updated 2026-12-07", ex.summary)

    def test_missing_index_is_unknown(self):
        os.remove(self.fx.path(".claude", "plugins", "known_marketplaces.json"))
        self.changed()
        ov = resolve.overview(self.server)
        sp = [st for st in ov.states if st.plugin.id == F.SUPERPOWERS][0]
        self.assertIs(sp.plugin.index_updated, M.UNKNOWN)
        self.assertIn("index updated unknown", resolve._plugin_summary(sp, False))


class SkillUsageTest(Base):
    """SkillUsage is attached to skills and shown."""

    def test_usage_on_skills(self):
        ov = resolve.overview(self.server)
        sp = [st for st in ov.states if st.plugin.id == F.SUPERPOWERS][0]
        by = {s.name: s for s in sp.skills}
        self.assertEqual(by["superpowers:brainstorming"].usage.count, 1)
        # skillUsage was read but has no entry: none recorded, not unknown
        self.assertIs(by["superpowers:writing-plans"].usage.count, M.NONE_RECORDED)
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


def _ip(fx, *parts):
    return fx.path(".claude", "plugins", "cache", F.MKT, *parts)


# plugin descriptions from plugin.json / marketplace entry
# MCP servers a plugin brings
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
        text = run(["search", "zebrafish", "--dir", self.home])[1]
        self.assertIn("zebrafish toolkit", text)
        self.assertIn("MCP servers: context7", text)

    def test_mcp_servers(self):
        self.assertEqual(self.plugin(F.CONTEXT7).mcp_servers, ["context7"])   # plugin list
        self.assertEqual(self.plugin(F.LUA).mcp_servers, ["lua-docs"])        # .mcp.json
        self.assertEqual(self.plugin(F.FRONTEND).mcp_servers, [])
        ex = resolve.explain("context7", self.home)
        self.assertIn("MCP servers it brings: context7.", ex.summary.splitlines()[0])
        self.assertIn("lua-docs", resolve.explain("lua-lsp", self.home).summary)
        data = run_json(["overview", "--json", "--dir", self.home])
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


class PluginListFailsTest(Base):
    """A failed plugin list is unknown, not "none"."""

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


# a failed plugin list makes pending unknown, not "none"
class PendingUnknownTest(Base):
    def test_pending_unk(self):
        os.environ["FAKE_CLAUDE_MODE"] = "fail:plugin list"
        details = resolve.session_details()
        for d in details:
            self.assertIs(d.session.pending, M.UNKNOWN, d.session.session_id)
            self.assertEqual(tui.fmt_pending(d.session.pending), "pending unk")
        _, text = run(["sessions"])
        self.assertNotIn("pending none", text)
        self.assertIn("pending unk", text)


if __name__ == "__main__":
    unittest.main()
