"""Expected skills and their sources: plugin, user, account-synced,
built-in plugin, project skills and commands; skillOverrides rules and
notes; names shadowed by a skill."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, ResolveTestBase, explained, goto, run, select_item  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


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


# the explanation rows use the same key as the decision
class OverrideKeyTest(Base):
    def test_synced_skill_user_layer_row(self):
        for name in ("anthropic-skills:pdf", "pdf"):
            e = resolve.explain(name, self.runner)
            user = [r for r in e.layers if r.layer == "user"][0]
            self.assertEqual(user.value, "name-only", name)
            self.assertTrue(user.decides)
            self.assertIn("skillOverrides[pdf]", user.key)
            self.assertIn("name-only", e.summary)


class OverrideNotesTest(Base):
    def write_user(self, overrides):
        path = self.fx.path(".claude", "settings.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["skillOverrides"] = overrides
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()

    def test_user_layer_inferred_note(self):
        self.write_user({"vercel-react-best-practices": "name-only"})
        ex = resolve.explain("vercel-react-best-practices", self.fx.projects["runner"])
        self.assertIn("name-only", ex.summary)
        self.assertIn("inferred", ex.summary)
        self.assertTrue(ex.effective)

    def test_project_layer_no_caveat(self):
        ex = resolve.explain("simplify", self.server)
        self.assertNotIn("inferred", ex.summary)
        self.assertNotIn("not tested", ex.summary)

    def test_untested_kinds_keep_caveat(self):
        ex = resolve.explain("anthropic-skills:pdf", self.server)
        self.assertIn("account-synced skills was not tested", ex.summary)
        # A synced plugin's skill with no skillOverrides entry gets no
        # caveat; with an entry it does (PluginOverrideNoteTest).
        ex = resolve.explain("learning-kit:hint-ladder", self.server)
        self.assertNotIn("not tested", ex.summary)

    def test_skill_row_shows_ignored(self):
        st = {s.plugin.id: s for s in resolve.plugin_states(self.server)}[F.SUPERPOWERS]
        wp = {s.name: s for s in st.skills}["superpowers:writing-plans"]
        self.assertEqual(wp.override_ignored, "off")
        self.assertIn("(ignored off)", tui.skill_row_text(wp, 77, "user"))


# plugin override note only with an entry; no "turn off" when off
class PluginOverrideNoteTest(Base):
    def test_synced_plugin_without_entry(self):
        ex = resolve.explain("learning-kit:hint-ladder", self.server)
        self.assertNotIn("no effect on plugin skills", ex.summary)
        self.assertNotIn("Turn the plugin off", ex.summary)

    def test_synced_plugin_with_entry(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"hint-ladder": "off"})
        self.changed()
        ex = resolve.explain("learning-kit:hint-ladder", self.server)
        self.assertIn("no effect on plugin skills", ex.summary)
        self.assertIn("not tested", ex.summary)

    def test_plugin_already_off(self):
        ex = resolve.explain("frontend-design:frontend-design", self.server)
        self.assertIn("(off, decided by local settings)", ex.summary)
        self.assertIn("no effect on plugin skills", ex.summary)   # entry is set
        self.assertNotIn("Turn the plugin off instead", ex.summary)
        ex = resolve.explain("superpowers:writing-plans", self.server)   # on, entry set
        self.assertIn("Turn the plugin off instead", ex.summary)


# user, account and bundled skills show their overrides
class GroupOverridesTest(Base):
    def test_groups_carry_overrides_per_directory(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"vercel-react-best-practices": "off"})
        self.changed()
        user, _, _, _, synced, bundled = resolve.extra_skill_groups(None, self.server)
        self.assertEqual(user[0].override, "off")
        self.assertEqual({s.name: s.override for s in synced}["anthropic-skills:pdf"],
                         "name-only")
        self.assertEqual({s.name: s.override for s in bundled}["simplify"], "off")
        user, _, _, _, _, bundled = resolve.extra_skill_groups(None, self.runner)
        self.assertIsNone(user[0].override)
        self.assertIsNone({s.name: s.override for s in bundled}["simplify"])
        loader = tui.Loader()
        a = loader.groups(None, self.server)
        b = loader.groups(None, self.runner)
        self.assertIsNot(a, b)
        self.assertIs(loader.groups(None, self.server), a)
        self.assertIn("off", tui.skill_row_text(a[0][0], 53, M.LAYER_SKILLS))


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


class BuiltinSkillsTest(Base):
    """Built-in plugin skills come from "plugin details"."""

    def add_builtin_details(self):
        self.edit_data(lambda d: d["details"].update(BUILTIN_DETAILS))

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
        self.changed()
        d = self.detail(F.SID_HOME)
        diffs = {x.name: x for x in d.diffs}
        self.assertEqual(diffs["simplify"].kind, M.DIFF_UNEXPLAINED)
        self.assertIn("source not found", diffs["simplify"].reason)
        self.assertIn("Claude Code version", diffs["simplify"].reason)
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
        self.changed()
        diffs = {x.name: x for x in self.detail(F.SID_HOME).diffs}
        self.assertEqual((diffs["ysk-tip"].kind, diffs["ysk-tip"].src),
                         (M.DIFF_REMOVE, M.LAYER_BUILTIN))

    def test_builtin_details_failure_stays_unknown(self):
        exp = resolve.expected_skills(self.home)   # fixture has no builtin details
        self.assertIn(F.AUTHORING, exp.unknown_plugins)
        self.assertNotIn(M.DIFF_UNEXPLAINED,
                         {x.kind for x in self.detail(F.SID_HOME).diffs})


# project skills and commands are expected-skill sources
class ProjectSkillsAndCommandsTest(Base):
    def setUp(self):
        super().setUp()
        F._skill_md(os.path.join(self.server, ".claude", "skills", "proj-deploy"),
                    "proj-deploy", "Deploy the arena server to staging")
        F._write(os.path.join(self.server, ".claude", "commands", "deploy-arena.md"),
                 "---\ndescription: Deploy the arena with one command\n---\n\nRun it.\n")
        F._write(self.fx.path(".claude", "commands", "my-cmd.md"),
                 "# Tidy the working tree before a commit\n\nBody.\n")
        loaded = F.LOADED[F.SID_BG] + ["proj-deploy", "deploy-arena", "my-cmd"]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        self.changed()

    def test_sources(self):
        ps = sources.project_skills(self.server)
        self.assertEqual([(s.name, s.source) for s in ps],
                         [("proj-deploy", M.LAYER_PROJECT_SKILLS)])
        pc = sources.project_commands(self.server)
        self.assertEqual([(s.name, s.description, s.source) for s in pc],
                         [("deploy-arena", "Deploy the arena with one command",
                           M.LAYER_PROJECT_COMMANDS)])
        uc = sources.user_commands()
        self.assertEqual([(s.name, s.description, s.source) for s in uc],
                         [("my-cmd", "Tidy the working tree before a commit",
                           M.LAYER_USER_COMMANDS)])
        # In ~ the project directories are the user ones: not read twice.
        self.assertEqual(sources.project_skills(self.home), [])
        self.assertEqual(sources.project_commands(self.home), [])
        self.assertEqual(sources.project_skills(self.runner), [])

    def test_session_has_no_question_or_not_compared_row(self):
        d = self.detail(F.SID_BG)
        names = ("proj-deploy", "deploy-arena", "my-cmd")
        self.assertFalse([x for x in d.diffs if x.name in names], d.diffs)
        self.assertFalse([x for x in d.not_compared if x.name in names], d.not_compared)
        rows = {r["name"]: r for r in tui.session_rows(d, 120) if r["kind"] == "sskill"}
        self.assertIn("./skills", rows["proj-deploy"]["text"])
        self.assertIn("./cmds", rows["deploy-arena"]["text"])
        self.assertIn("~/cmds", rows["my-cmd"]["text"])
        narrow = {r["name"]: r for r in tui.session_rows(d, 48) if r["kind"] == "sskill"}
        self.assertIn("pskl", narrow["proj-deploy"]["text"])
        self.assertIn("and loaded", rows["proj-deploy"]["reason"])

    def test_expected_but_not_loaded_is_plus(self):
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(F.LOADED[F.SID_BG], True, self.server, F.SID_BG, 1)])
        self.changed()
        got = {x.name: (x.kind, x.src) for x in self.detail(F.SID_BG).diffs}
        self.assertEqual(got["proj-deploy"], (M.DIFF_ADD, M.LAYER_PROJECT_SKILLS))
        self.assertEqual(got["deploy-arena"], (M.DIFF_ADD, M.LAYER_PROJECT_COMMANDS))

    def test_override_hides_project_skill(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"proj-deploy": "off"})
        self.changed()
        got = {x.name: (x.kind, x.src) for x in self.detail(F.SID_BG).diffs}
        self.assertEqual(got["proj-deploy"], (M.DIFF_REMOVE, M.LAYER_LOCAL))
        ex = resolve.explain("proj-deploy", self.server)
        self.assertEqual((ex.effective, ex.decided_by), (False, M.LAYER_LOCAL))

    def test_explain(self):
        ex = resolve.explain("proj-deploy", self.server)
        self.assertEqual((ex.kind, ex.effective, ex.decided_by),
                         ("skill", True, M.LAYER_PROJECT_SKILLS), ex.summary)
        self.assertIn("project skills directory", ex.summary)
        ex = resolve.explain("deploy-arena", self.server)
        self.assertEqual(ex.decided_by, M.LAYER_PROJECT_COMMANDS, ex.summary)
        ex = resolve.explain("my-cmd", self.runner)
        self.assertEqual(ex.decided_by, M.LAYER_USER_COMMANDS, ex.summary)
        # A project skill belongs to its own directory only.
        self.assertEqual(resolve.explain("proj-deploy", self.runner).kind, "unknown")

    def test_search_and_overview(self):
        hits = resolve.search("deploy arena", self.server)
        self.assertEqual(sorted(s.name for h in hits for s in h.skills),
                         ["deploy-arena", "proj-deploy"])
        _, text = run(["search", "deploy", "--dir", self.server])
        self.assertIn("(project skills)", text)
        self.assertIn("(project commands)", text)
        _, text = run(["overview", "--dir", self.server])
        self.assertIn("project skills (1): proj-deploy", text)
        self.assertIn("project commands (1): deploy-arena", text)
        self.assertIn("user commands (1): my-cmd", text)
        self.assertIn("pskl", text)   # LEGEND_SRC
        _, text = run(["overview", "--dir", self.server, "--json"])
        groups = json.loads(text)["skill_groups"]
        self.assertEqual([s["name"] for s in groups["project"]], ["proj-deploy"])
        self.assertEqual([s["name"] for s in groups["project_commands"]], ["deploy-arena"])

    def test_tui_group_rows(self):
        app = tui.App(self.server)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        goto(app, "Skills", width=100)
        app.handle_key("enter")
        names = [r["node"].name for r in app.right_rows(100) if r["kind"] == "node"]
        self.assertIn(".claude/skills", names)       # project skills
        self.assertIn(".claude/commands", names)     # project commands
        self.assertIn("~/.claude/commands", names)   # user commands
        row = goto(app, "Skills", ".claude/commands", "deploy-arena", width=100)
        self.assertIn("on", row["text"])

    def test_help_and_legend_codes(self):
        # The codes stay in the CLI legend; the TUI names the folders.
        help_text = "\n".join(tui.HELP_TEXT)
        self.assertIn("each plugin or skill folder", help_text)
        for code in ("pskl", "ucmd", "pcmd"):
            self.assertIn(code, tui.LEGEND_SRC)
            self.assertIn(code, M.SRC_ABBR.values())


# skills and commands sharing a name
class ShadowedNameTest(Base):
    def setUp(self):
        super().setUp()
        F._skill_md(self.fx.path(".claude", "skills", "dup"), "dup", "Personal dup skill")
        F._write(self.fx.path(".claude", "commands", "dup.md"),
                 "---\ndescription: User dup command\n---\n")
        F._write(os.path.join(self.server, ".claude", "commands", "dup.md"),
                 "---\ndescription: Project dup command\n---\n")
        F._skill_md(os.path.join(self.server, ".claude", "skills", "dup2"), "dup2",
                    "Project dup2 skill")
        F._write(self.fx.path(".claude", "commands", "dup2.md"),
                 "---\ndescription: User dup2 command\n---\n")
        self.changed()

    def test_groups(self):
        groups = resolve.extra_skill_groups(None, self.server)
        by = {(s.name, s.source): s.shadowed_by for g in groups[:4]
              if g is not M.UNKNOWN for s in g}
        self.assertIsNone(by[("dup", M.LAYER_SKILLS)])
        self.assertEqual(by[("dup", M.LAYER_USER_COMMANDS)], M.LAYER_SKILLS)
        self.assertEqual(by[("dup", M.LAYER_PROJECT_COMMANDS)], M.LAYER_SKILLS)
        # Skill over command: a project skill wins over a user command.
        self.assertIsNone(by[("dup2", M.LAYER_PROJECT_SKILLS)])
        self.assertEqual(by[("dup2", M.LAYER_USER_COMMANDS)], M.LAYER_PROJECT_SKILLS)

    def test_cli_and_explain(self):
        _, text = run(["overview", "--dir", self.server])
        text = " ".join(text.split())   # undo line wrapping
        self.assertIn("dup (shadowed by user skill)", text)
        self.assertIn("dup2 (shadowed by project skill)", text)
        ex = resolve.explain("dup", self.server)
        self.assertEqual(ex.decided_by, M.LAYER_SKILLS)
        self.assertIn("Also: user command of the same name, not loaded because the user "
                      "skill takes precedence.", ex.summary)
        self.assertIn("Also: project command of the same name", ex.summary)
        ex = resolve.explain("dup2", self.server)
        self.assertEqual(ex.decided_by, M.LAYER_PROJECT_SKILLS)
        self.assertIn("not loaded because the project skill takes precedence", ex.summary)

    def test_tui_description(self):
        app = tui.App(self.server)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        row = goto(app, "Skills", "~/.claude/commands", "dup", width=100)
        self.assertEqual(row["node"].state, "not loaded: shadowed")
        path = app.right_rows(100)[0]        # the only row: its state said once
        self.assertIn("all not loaded: shadowed", path["text"])
        self.assertIn("! not loaded: a user skill of the same name takes precedence",
                      app.detail_text(400))   # the key point
        self.assertNotIn("Shadowed", app.detail_text(400))
        self.assertIn("Shadowed: a user skill of the same name takes precedence",
                      explained(app))

    def test_shadowed_with_an_override(self):
        # skillOverrides "on" does not make a shadowed command load: the CLI
        # gives both, the TUI row says shadowed rather than "on".
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"dup": "on"})
        self.changed()
        groups = resolve.extra_skill_groups(None, self.server)
        cmd = [s for s in groups[resolve.GROUP_SOURCES.index(M.LAYER_USER_COMMANDS)]
               if s.name == "dup"][0]
        self.assertEqual(resolve.skill_label_parts(cmd),
                         [(resolve.LABEL_OVERRIDE, "on"),
                          (resolve.LABEL_SHADOWED, M.LAYER_SKILLS)])
        self.assertEqual(cli._skill_label(cmd), "dup (on) (shadowed by user skill)")
        self.assertIn("shadowed", tui.skill_row_text(cmd, 100))
        self.assertNotIn(" on ", tui.skill_row_text(cmd, 100))
        # a hiding override still shows (the skill is off either way)
        cmd.override = "off"
        self.assertIn(" off ", tui.skill_row_text(cmd, 100))


if __name__ == "__main__":
    unittest.main()
