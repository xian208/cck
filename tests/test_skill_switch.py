"""o on a skill that is not a plugin's: skillOverrides in
<dir>/.claude/settings.local.json (batch switch spec, part A). The guarded
writer (profiles.write_local_settings / set_skill_overrides), the plan that
says what turning a skill off or on writes (resolve.skill_switch_plan), and
the single-row o in the TUI."""

import json
import os
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto_node, select_item

from cck import mcpswitch, profiles, resolve, sources, tui
from cck.model import UNKNOWN, Skill

USER_SKILL = "vercel-react-best-practices"


class WriteTest(Base):
    def setUp(self):
        super().setUp()
        self.d = os.path.join(self.fx.root, "proj")
        os.makedirs(self.d)
        self.path = os.path.join(self.d, ".claude", "settings.local.json")

    def write(self, data):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            json.dump(data, f, indent=2)

    def read(self):
        with open(self.path) as f:
            return json.load(f)

    def backups(self):
        try:
            return [x for x in os.listdir(mcpswitch.backup_dir())
                    if x.startswith(profiles._backup_prefix(self.d))]
        except FileNotFoundError:
            return []

    def test_new_file(self):
        res = profiles.set_skill_overrides(self.d, {"x": "off"})
        self.assertTrue(res["ok"] and res["changed"], res)
        self.assertIsNone(res["backup"])
        self.assertEqual(self.read(), {"skillOverrides": {"x": "off"}})
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(res["lines"], ['set    skillOverrides.x = "off"'])

    def test_keeps_other_keys(self):
        old = {"enabledPlugins": {"a@m": False}, "permissions": {"deny": ["Read(.env)"]},
               "env": {"K": "1"}, "unknownKey": [1, 2],
               "skillOverrides": {"keep": "name-only"}}
        self.write(old)
        with open(self.path, "rb") as f:
            raw = f.read()
        res = profiles.set_skill_overrides(self.d, {"x": "off"})
        self.assertTrue(res["ok"] and res["changed"], res)
        want = dict(old, skillOverrides={"keep": "name-only", "x": "off"})
        self.assertEqual(self.read(), want)
        # The backup holds the bytes read, under this folder's prefix.
        self.assertTrue(os.path.basename(res["backup"]).startswith(
            profiles._backup_prefix(self.d)))
        with open(res["backup"], "rb") as f:
            self.assertEqual(f.read(), raw)

    def test_delete_and_on(self):
        self.write({"skillOverrides": {"x": "off", "y": "off"}, "a": 1})
        res = profiles.set_skill_overrides(self.d, {"x": None, "y": "on"})
        self.assertTrue(res["ok"] and res["changed"], res)
        self.assertEqual(self.read(), {"skillOverrides": {"y": "on"}, "a": 1})
        self.assertEqual(res["lines"], ["remove skillOverrides.x",
                                        'set    skillOverrides.y = "on"'])

    def test_nothing_to_do_writes_nothing(self):
        self.write({"skillOverrides": {"y": "on"}})
        before = os.stat(self.path).st_mtime_ns
        res = profiles.set_skill_overrides(self.d, {"x": None, "y": "on"})
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)
        self.assertEqual(self.backups(), [])
        # A delete in a folder without the file creates nothing.
        os.remove(self.path)
        res = profiles.set_skill_overrides(self.d, {"x": None})
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        self.assertFalse(os.path.exists(self.path))

    def test_refuses(self):
        # .claude is a link
        real = os.path.join(self.fx.root, "real-claude")
        os.mkdir(real)
        os.symlink(real, os.path.join(self.d, ".claude"))
        res = profiles.set_skill_overrides(self.d, {"x": "off"})
        self.assertFalse(res["ok"])
        self.assertEqual(os.listdir(real), [])
        os.remove(os.path.join(self.d, ".claude"))
        # invalid JSON: untouched
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            f.write("{not json")
        res = profiles.set_skill_overrides(self.d, {"x": "off"})
        self.assertFalse(res["ok"])
        self.assertIn("not valid JSON", res["message"])
        with open(self.path) as f:
            self.assertEqual(f.read(), "{not json")
        # skillOverrides is not an object
        self.write({"skillOverrides": ["x"]})
        res = profiles.set_skill_overrides(self.d, {"x": "off"})
        self.assertFalse(res["ok"])
        self.assertIn("not an object", res["message"])
        self.assertEqual(self.read(), {"skillOverrides": ["x"]})

    def test_changed_once_then_written(self):
        self.write({"a": 1})
        calls = []

        def once():
            if not calls:
                with open(self.path, "w") as f:
                    json.dump({"a": 2, "other": True}, f)
            calls.append(1)
        res = profiles.set_skill_overrides(self.d, {"x": "off"}, _before_replace=once)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.read(), {"a": 2, "other": True, "skillOverrides": {"x": "off"}})

    def test_changed_every_time_gives_up(self):
        self.write({"a": 1})
        n = []

        def every():
            n.append(1)
            with open(self.path, "w") as f:
                json.dump({"a": 1 + len(n), "pad": " " * len(n)}, f)
        res = profiles.set_skill_overrides(self.d, {"x": "off"}, _before_replace=every)
        self.assertFalse(res["ok"])
        self.assertIn("nothing written", res["message"])
        self.assertEqual(self.read(), {"a": 3, "pad": "  "})
        self.assertFalse([x for x in os.listdir(os.path.dirname(self.path))
                          if ".cck-" in x])


class PlanTest(Base):
    def user_skill(self):
        exp = resolve.expected_skills(self.server)
        return next(s for s in exp.skills + exp.excluded if s.name == USER_SKILL)

    def bundled(self, name):
        groups = resolve.extra_skill_groups(None, self.server)
        return next(s for s in groups[-1] if s.name == name)

    def local(self, **keys):
        path = os.path.join(self.server, ".claude", "settings.local.json")
        self.write_settings(path, **keys)
        self.changed()

    def test_keys(self):
        s = self.user_skill()
        self.assertEqual(resolve.skill_switch_key(s), USER_SKILL)
        plug = Skill(name="superpowers:brainstorming", short="brainstorming",
                     plugin_id="superpowers@" + F.MKT)
        self.assertIsNone(resolve.skill_switch_key(plug))
        built = Skill(name="x:y", short="y", plugin_id="x" + resolve.BUILTIN_SUFFIX)
        self.assertIsNone(resolve.skill_switch_key(built))
        self.assertEqual(resolve.skill_switch_key(self.bundled("simplify")), "simplify")

    def test_off(self):
        self.assertEqual(resolve.skill_switch_plan(self.user_skill(), self.server, False),
                         {"key": USER_SKILL, "value": "off", "how": "set", "layer": None})

    def test_on_local_off_is_deleted(self):
        self.local(skillOverrides={USER_SKILL: "off"})
        self.assertEqual(resolve.skill_switch_plan(self.user_skill(), self.server, True),
                         {"key": USER_SKILL, "value": None, "how": "delete", "layer": None})

    def test_on_project_off_is_beaten(self):
        # The fixture's project settings of the server turn "simplify" off.
        self.assertEqual(resolve.skill_switch_plan(self.bundled("simplify"), self.server, True),
                         {"key": "simplify", "value": "on", "how": "override",
                          "layer": "project"})

    def test_on_user_off_is_beaten(self):
        path = self.fx.path(".claude", "settings.json")
        with open(path) as f:
            data = json.load(f)
        data["skillOverrides"][USER_SKILL] = "user-invocable-only"
        with open(path, "w") as f:
            json.dump(data, f)
        self.changed()
        self.assertEqual(resolve.skill_switch_plan(self.user_skill(), self.server, True),
                         {"key": USER_SKILL, "value": "on", "how": "override",
                          "layer": "user"})

    def test_layers_passed_in(self):
        layers = sources.read_settings_layers(self.server)
        self.assertEqual(resolve.skill_switch_plan(self.bundled("simplify"), self.server, True,
                                                   layers)["layer"], "project")

    def test_blocker(self):
        self.assertIsNone(resolve.skill_switch_blocker(self.user_skill()))
        plug = Skill(name="superpowers:brainstorming", short="brainstorming",
                     plugin_id="superpowers@" + F.MKT)
        self.assertIn("plugin", resolve.skill_switch_blocker(plug))
        self.assertIn("identify", resolve.skill_switch_blocker(None))
        s = self.user_skill()
        s.override = UNKNOWN
        self.assertIn("could not be read", resolve.skill_switch_blocker(s))

    def test_unreadable_local_is_none(self):
        s = self.user_skill()
        with open(os.path.join(self.server, ".claude", "settings.local.json"), "w") as f:
            f.write("{bad")
        self.changed()
        self.assertIsNone(resolve.skill_switch_plan(s, self.server, True))

    def test_unreadable_lower_layer_writes_on(self):
        s = self.user_skill()
        with open(os.path.join(self.server, ".claude", "settings.json"), "w") as f:
            f.write("{bad")
        self.changed()
        self.assertEqual(resolve.skill_switch_plan(s, self.server, True),
                         {"key": USER_SKILL, "value": "on", "how": "override",
                          "layer": "project"})


class TuiTest(Base):
    """A single skill row: o shows the batch confirm screen with that one
    skill and asks for y."""

    def app(self):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        app.handle_key("tab")
        return app

    def select_skill(self, app, key):
        return goto_node(app, lambda n: n.key == key, "Skills",
                         "skills/dir:skills" if "dir:skills" in key else "skills/bundled")

    def local_data(self):
        with open(os.path.join(self.server, ".claude", "settings.local.json")) as f:
            return json.load(f)

    def test_node_switch(self):
        app = self.app()
        row = self.select_skill(app, "skills/dir:skills/" + USER_SKILL)
        self.assertIs(tui.node_switch(row["node"]), True)
        row = self.select_skill(app, "skills/bundled/simplify")
        self.assertIs(tui.node_switch(row["node"]), False)

    def test_off_then_on(self):
        app = self.app()
        self.select_skill(app, "skills/dir:skills/" + USER_SKILL)
        app.handle_key("o")
        self.assertEqual(app.overlay[0], "turn off 1")
        text = "\n".join(app.overlay[1])
        self.assertIn(".claude/settings.local.json skillOverrides", text)
        self.assertIn(USER_SKILL, text)
        self.assertEqual([it["plan"]["value"] for it in app.batch_plan["items"]], ["off"])
        app.handle_key("y")
        self.changed()
        self.assertIsNone(app.batch_plan)
        self.assertEqual(self.local_data()["skillOverrides"][USER_SKILL], "off")
        self.assertIn("turned off", app.status)
        # The row is now off; o again removes the local "off".
        row = self.select_skill(app, "skills/dir:skills/" + USER_SKILL)
        self.assertIs(tui.node_switch(row["node"]), False)
        app.handle_key("o")
        self.assertIn('remove "off"', "\n".join(app.overlay[1]))
        app.handle_key("y")
        self.changed()
        self.assertNotIn(USER_SKILL, self.local_data()["skillOverrides"])
        self.assertIn("brainstorming", self.local_data()["skillOverrides"])   # kept

    def test_on_beats_project_off(self):
        app = self.app()
        self.select_skill(app, "skills/bundled/simplify")
        app.handle_key("o")
        text = "\n".join(app.overlay[1])
        self.assertIn('set "on" (beats project settings)', text)
        self.assertIn("the project settings turn it off too", text)
        app.handle_key("y")
        self.changed()
        self.assertEqual(self.local_data()["skillOverrides"]["simplify"], "on")

    def test_cancel_writes_nothing(self):
        app = self.app()
        self.select_skill(app, "skills/dir:skills/" + USER_SKILL)
        app.handle_key("o")
        app.handle_key("n")
        self.assertIsNone(app.batch_plan)
        self.assertIn("nothing changed", app.status)

    def test_plugin_skill_says_why(self):
        app = self.app()
        goto_node(app, lambda n: n.key.endswith("/superpowers:brainstorming"), "Skills",
                  "skills/plugin:superpowers@" + F.MKT)
        app.handle_key("o")
        self.assertIsNone(app.overlay)
        self.assertIn("plugin", app.status)

    def test_failure_shown(self):
        app = self.app()
        self.select_skill(app, "skills/dir:skills/" + USER_SKILL)
        app.handle_key("o")
        with open(os.path.join(self.server, ".claude", "settings.local.json"), "w") as f:
            f.write("{bad")
        self.changed()
        app.handle_key("y")
        self.assertEqual(app.overlay[0], "switched 0 of 1")
        self.assertIn("not valid JSON", " ".join(" ".join(app.overlay[1]).split()))
