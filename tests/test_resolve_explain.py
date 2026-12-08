"""explain and search: the deciding layer, notes for home, read-only
plugins and aliases, leading "/", multi-word queries and search text."""

import datetime
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, ResolveTestBase, explained, run, run_json, select_item  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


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


# the home note must not contradict "> user"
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


# built-in / synced plugins: say what decides and what could change it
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


# explain follows skill aliases from the listing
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


# explain drops one leading "/"
class SlashExplainTest(Base):
    def test_slash_bundled(self):
        ex = resolve.explain("/simplify", self.home)
        self.assertEqual(ex.kind, "skill", ex.summary)
        self.assertTrue(ex.summary.startswith("/simplify: looked up as simplify. "),
                        ex.summary)

    def test_slash_alias(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        rec = F._skill_listing(["vercel-react-best-practices"], False, self.home,
                               F.SID_HOME, 91)
        rec["attachment"]["content"] = ("- vercel-react-best-practices (ship): "
                                        "React and Next.js performance")
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        self.changed()
        ex = resolve.explain("/ship", self.home)
        self.assertEqual(ex.kind, "skill")
        self.assertTrue(ex.summary.startswith(
            "/ship: alias of vercel-react-best-practices. "), ex.summary)
        self.assertEqual(ex.summary.count("/ship"), 1)

    def test_slash_unknown_keeps_typed_name(self):
        ex = resolve.explain("/no-such-thing", self.home)
        self.assertEqual(ex.kind, "unknown")
        self.assertIn("'/no-such-thing'", ex.summary)
        code, text = run(["explain", "/no-such-thing", "--dir", self.home])
        self.assertEqual(code, 1)

    def test_plugin_skill_with_slash(self):
        ex = resolve.explain("/superpowers:brainstorming", self.server)
        self.assertEqual((ex.kind, ex.name), ("skill", "superpowers:brainstorming"))


# multi-word queries match every term, '-' '_' ':' as spaces
class MultiWordSearchTest(Base):
    # The fixture's user skill vercel-react-best-practices has the
    # description "React and Next.js performance optimization guidelines."
    def names(self, q, d=None):
        return [s.name for h in resolve.search(q, d or self.server) for s in h.skills]

    def test_terms_anywhere(self):
        self.assertIn("vercel-react-best-practices", self.names("react performance"))
        self.assertIn("vercel-react-best-practices", self.names("performance React"))
        self.assertNotIn("vercel-react-best-practices", self.names("react zzz"))

    def test_separators_as_spaces(self):
        self.assertIn("superpowers:writing-plans", self.names("writing plans"))
        self.assertIn("superpowers:writing-plans", self.names("writing-plans"))
        self.assertIn("superpowers:writing-plans", self.names("superpowers writing"))

    def test_code_review(self):
        hits = resolve.filter_hits("code review", [], [[
            M.Skill(name="code-review", short="code-review", description="Review a PR",
                    source=M.LAYER_BUNDLED)]])
        self.assertEqual([s.name for h in hits for s in h.skills], ["code-review"])

    def test_plugin_and_skill_fields_together(self):
        p = M.Plugin(id="tools@m", name="tools", marketplace="m", description="Handy tools")
        st = M.PluginState(plugin=p, mark="G", src=M.LAYER_USER, skills=[
            M.Skill(name="tools:fmt", short="fmt", description="Format code"),
            M.Skill(name="tools:lint", short="lint", description="Lint code")])
        hits = resolve.filter_hits("handy format", [st], [])
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].plugin_matched)
        self.assertEqual([s.name for s in hits[0].skills], ["tools:fmt"])
        self.assertEqual(resolve.filter_hits("handy nothing", [st], []), [])


# unquoted multi-word search
class MultiWordSearchCliTest(Base):
    def test_unquoted_words(self):
        code, text = run(["search", "brainstorming", "ideas", "--dir", self.server])
        self.assertEqual(code, 0)
        code2, quoted = run(["search", "brainstorming ideas", "--dir", self.server])
        self.assertEqual((text, code), (quoted, code2))
        data = json.loads(run(["search", "superpowers", "brainstorming", "--dir",
                               self.server, "--json"])[1])
        self.assertEqual(data["query"], "superpowers brainstorming")
        self.assertTrue(data["hits"])

    def test_parser(self):
        args = cli.build_parser().parse_args(["search", "mcp", "browser"])
        self.assertEqual(args.query, ["mcp", "browser"])


# search text shows overrides, src and a legend
class SearchTextTest(Base):
    def test_override_src_legend(self):
        _, text = run(["search", "simplify", "--dir", self.server])
        self.assertIn("simplify (off) [1x]", text)          # project override
        self.assertIn(tui.LEGEND_PLUGINS, text)
        self.assertIn("unk = unknown", text)
        _, text = run(["search", "brainstorm", "--dir", self.server])
        self.assertIn("[G] %s  src: user" % F.SUPERPOWERS, text)
        self.assertIn("superpowers:brainstorming (ignored off)", text)
        _, text = run(["search", "brainstorm", "--dir", self.home])
        self.assertIn(tui.LEGEND_HOME, text)
        _, text = run(["search", "zzz-nothing"])
        self.assertNotIn(tui.LEGEND_PLUGINS, text)


# anthropic-skills is shown as a plugin-level node: explain knows it
class SyncedGroupExplainTest(Base):
    def test_cli(self):
        code, text = run(["explain", "anthropic-skills", "--dir", self.server])
        self.assertEqual(code, 0, text)
        self.assertNotIn("source is unknown", text)
        self.assertIn("anthropic-skills: account-synced skills from claude.ai "
                      "(~/.claude/skills/synced/%s), 2 skills, read-only in cck." % F.SYNC_ID,
                      text)
        self.assertIn("docs", text)
        ex = resolve.explain("anthropic-skills", self.server)
        self.assertEqual((ex.kind, ex.decided_by), ("group", M.LAYER_ACCOUNT))

    def test_unreadable(self):
        with mock.patch.object(resolve, "_synced_skills", lambda: M.UNKNOWN):
            ex = resolve.explain("anthropic-skills", self.server)
        self.assertIn("unknown", ex.summary)
        self.assertIs(ex.effective, M.UNKNOWN)

    def test_tui_session_node(self):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        app.focus = "right"
        rows = app.right_rows(80)
        key = "plugin:" + M.SYNCED_SKILL_PREFIX
        app.right_sel = [i for i, r in enumerate(rows) if r.get("key") == key][0]
        text = explained(app)
        self.assertIn("account-synced skills from claude.ai", text)
        self.assertNotIn("source is unknown", text)


# skillUsage lists only skills that were used
class SkillUsageNoneTest(Base):
    def test_none_recorded(self):
        ex = resolve.explain("superpowers:writing-plans", self.server)
        self.assertIn("no use recorded in skillUsage", ex.summary)
        self.assertNotIn("unknown times", ex.summary)
        _, text = run(["search", "writing plans", "--dir", self.server])
        self.assertIn("writing-plans (ignored off) [none]: ", text)
        self.assertIn("none = no skillUsage entry", text)
        self.assertIn("none: a skill with", "\n".join(tui.HELP_TEXT))
        # unreadable ~/.claude.json: unknown, not none
        with open(self.fx.path(".claude.json"), "w") as f:
            f.write("{broken")
        self.changed()
        ex = resolve.explain("superpowers:writing-plans", self.server)
        self.assertIn("used unknown times", ex.summary)


# overview text names stale marketplace indexes (it has no description bar)
class StaleIndexOverviewTest(Base):
    def test_stale_line(self):
        late = datetime.datetime(2027, 1, 30, tzinfo=datetime.timezone.utc)
        with mock.patch.object(resolve, "_now", lambda: late):
            _, text = run(["overview", "--dir", self.server])
            data = run_json(["overview", "--dir", self.server, "--json"])
        lines = text.splitlines()
        self.assertTrue(lines[2].startswith("stale marketplace index: %s (" % F.MKT), lines)
        self.assertTrue(lines[3].startswith(" st "), lines)   # columns unchanged
        self.assertEqual([x["marketplace"] for x in data["stale_indexes"]], [F.MKT])
        early = datetime.datetime(2026, 12, 8, tzinfo=datetime.timezone.utc)
        with mock.patch.object(resolve, "_now", lambda: early):
            _, text = run(["overview", "--dir", self.server])
        self.assertNotIn("stale marketplace index", text)


# cck search uses the terminal width
class SearchWidthTest(Base):
    def test_description_fills_the_width(self):
        long = "word " * 40
        F._skill_md(self.fx.path(".claude", "skills", "wide"), "wide", long.strip())
        self.changed()
        for cols in (80, 120):
            with mock.patch.dict(os.environ, {"COLUMNS": str(cols)}):
                _, text = run(["search", "wide", "--dir", self.server])
            line = [ln for ln in text.splitlines() if ln.startswith("      wide")][0]
            self.assertLessEqual(tui.dwidth(line), cols)
            self.assertGreater(tui.dwidth(line), cols - 6)


# built-in plugin skills get descriptions from the transcript
class BuiltinDescriptionTest(Base):
    def test_search_shows_description(self):
        self.edit_data(lambda d: d["details"].update({
            "cc-plugin-plugin-authoring": F._details_text(
                "cc-plugin-plugin-authoring", "unknown", F.AUTHORING, ["plugin-authoring"],
                "120")}))
        rec = F._skill_listing(["plugin-authoring"], True, self.home, F.SID_HOME, 1)
        rec["attachment"]["content"] = "- plugin-authoring: Make a mod for Claude."
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [rec])
        self.changed()
        _, text = run(["search", "make a mod", "--dir", self.server])
        self.assertIn("plugin-authoring [none]: Make a mod for Claude.", text)


if __name__ == "__main__":
    unittest.main()
