"""Plugins synced from the claude.ai account: whether a newer version is known,
how to update one (cck cannot), and a copy that a local plugin replaces."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto, select_item

from cck import model as M
from cck import resolve, sources, tui

KIT = "learning-kit"


class SyncedPluginBase(Base):
    def setUp(self):
        super().setUp()
        self.dir = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, KIT)

    def source(self, marketplace, kind):
        F._write_json(self.dir + ".meta.json",
                      {"marketplace_name": marketplace, "marketplace_kind": kind})
        self.changed()

    def checkout(self, version, marketplace="my-skills", name=KIT, where=None,
                 index_name="other"):
        """A copy of a marketplace listing plugin name at version: in Claude Code's
        marketplaces folder (where=None; not a git checkout) or in folder where."""
        base = where or self.fx.path(".claude", "plugins", "marketplaces")
        repo = os.path.join(base, marketplace)
        F._write_json(os.path.join(repo, ".claude-plugin", "marketplace.json"),
                      {"name": index_name,
                       "plugins": [{"name": name, "source": "./plugins/" + name}]})
        F._write_json(os.path.join(repo, "plugins", name, ".claude-plugin", "plugin.json"),
                      {"name": name, "version": version})
        self.changed()
        return repo

    def shadow(self):
        def edit(d):
            p = next(x for x in d["plugin_list"] if x["id"] == F.LEARNING_KIT)
            p["noteDetails"] = [{"type": "synced-plugin-shadowed", "related": KIT + "@local"}]
        self.edit_data(edit)
        self.changed()

    def summary(self):
        return resolve.explain(F.LEARNING_KIT, self.server).summary

    def plugin(self):
        return next(s for s in resolve.plugin_states(self.server, with_tokens=False)
                    if s.plugin.id == F.LEARNING_KIT)


class HowToUpdateTest(SyncedPluginBase):
    def test_marketplace_plugin(self):
        self.source("my-skills", M.ACCOUNT_MARKETPLACE)
        s = self.summary()
        self.assertIn('find the marketplace "my-skills" and choose "Check for updates"', s)
        self.assertIn("start a new Claude Code session", s)
        self.assertIn("cannot tell whether claude.ai has a newer version", s)
        self.assertNotIn("Upload", s)

    def test_uploaded_plugin(self):
        self.source("My Uploads", M.ACCOUNT_UPLOADS)
        self.assertIn("Upload the new version", self.summary())
        self.assertNotIn("Check for updates", self.summary())

    def test_unknown_source(self):
        self.assertIn("Look for a newer version on claude.ai", self.summary())

    def test_not_for_other_plugins(self):
        for name in (F.SUPERPOWERS, F.EASEL):
            self.assertNotIn("claude.ai/customize", resolve.explain(name, self.server).summary)


class NewerVersionTest(SyncedPluginBase):
    def setUp(self):
        super().setUp()
        self.source("my-skills", M.ACCOUNT_MARKETPLACE)
        self.installed = self.plugin().plugin.version
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(sources.CODE_DIRS_ENV, None)

    def latest(self):
        p = self.plugin().plugin
        return p.latest, p.latest_status

    def config(self, dirs):
        F._write_json(self.fx.path(".config", "cck", "config.json"), {"code_dirs": dirs})
        self.changed()

    def test_newer_in_a_marketplace_claude_code_keeps(self):
        # found by plugin name: its marketplace.json is named "other", not "my-skills"
        self.checkout("99.0.0", marketplace="some-folder")
        self.assertEqual(self.latest(), ("99.0.0", M.LATEST_OUTDATED))
        self.assertIn("Update available: %s -> 99.0.0 (in "
                      "~/.claude/plugins/marketplaces/some-folder)" % self.installed,
                      self.summary())

    def test_same_version_needs_no_steps(self):
        self.checkout(self.installed)
        self.assertEqual(self.plugin().plugin.latest_status, M.LATEST_CURRENT)
        self.assertNotIn("To update", self.summary())

    def test_older_or_unrelated_copy_says_nothing(self):
        for version, name in (("0.0.1", KIT), ("99.0.0", "another")):
            with self.subTest(version=version, name=name):
                shutil.rmtree(self.fx.path(".claude", "plugins", "marketplaces"),
                              ignore_errors=True)
                self.checkout(version, name=name)
                self.assertIs(self.plugin().plugin.latest_status, M.NA)

    def test_no_code_folder_by_default(self):
        self.checkout("99.0.0", where=self.fx.path("code"))
        self.assertIs(self.plugin().plugin.latest_status, M.NA)

    def test_code_dirs_from_the_config_file_then_the_environment(self):
        self.checkout("98.0.0", where=self.fx.path("src"))
        self.checkout("97.0.0", where=self.fx.path("work"))
        self.config(["~/src"])
        self.assertEqual(self.latest(), ("98.0.0", M.LATEST_OUTDATED))
        os.environ[sources.CODE_DIRS_ENV] = self.fx.path("work")
        self.changed()
        self.assertEqual(self.latest(), ("97.0.0", M.LATEST_OUTDATED))
        os.environ[sources.CODE_DIRS_ENV] = ""   # set but empty: no folders
        self.changed()
        self.assertIs(self.plugin().plugin.latest_status, M.NA)

    def test_claude_code_marketplaces_come_before_code_dirs(self):
        self.checkout("98.0.0", where=self.fx.path("src"))
        self.config(["~/src"])
        self.checkout("97.0.0")
        self.assertEqual(self.latest()[0], "97.0.0")

    def test_several_marketplaces_list_it_only_the_named_one_counts(self):
        self.checkout("98.0.0", marketplace="a")
        self.checkout("97.0.0", marketplace="b")
        self.assertIs(self.plugin().plugin.latest_status, M.NA)   # which one: unknown
        self.checkout("96.0.0", marketplace="c", index_name="my-skills")
        self.assertEqual(self.latest()[0], "96.0.0")

    def test_ambiguous_in_claude_code_marketplaces_stops_there(self):
        self.checkout("98.0.0", marketplace="a")
        self.checkout("97.0.0", marketplace="b")
        self.checkout("96.0.0", where=self.fx.path("src"))
        self.config(["~/src"])
        self.assertIs(self.plugin().plugin.latest_status, M.NA)

    def test_plugin_at_the_root_of_its_marketplace(self):
        repo = self.fx.path(".claude", "plugins", "marketplaces", "root")
        F._write_json(os.path.join(repo, ".claude-plugin", "marketplace.json"),
                      {"name": "root", "plugins": [{"name": KIT, "source": "./",
                                                    "version": "0.1.0"}]})
        F._write_json(os.path.join(repo, ".claude-plugin", "plugin.json"),
                      {"name": KIT, "version": "99.0.0"})
        self.changed()
        self.assertEqual(self.latest()[0], "99.0.0")   # plugin.json, not the entry

    def test_code_dirs_trimmed_and_absolute_only(self):
        os.environ[sources.CODE_DIRS_ENV] = " ~/src :rel/dir:/abs "
        self.assertEqual(sources.code_dirs(), [self.fx.path("src"), "/abs"])

    def test_broken_config_means_no_folders(self):
        path = self.fx.path(".config", "cck", "config.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("{not json")
        self.changed()
        self.assertEqual(sources.code_dirs(), [])


class ShadowedTest(SyncedPluginBase):
    def test_not_loaded_and_by_which(self):
        self.source("my-skills", M.ACCOUNT_MARKETPLACE)
        self.checkout("99.0.0")
        self.assertEqual(self.plugin().mark, M.MARK_READONLY)
        self.shadow()
        st = self.plugin()
        self.assertEqual((st.mark, st.effective), (M.MARK_READONLY_OFF, False))
        self.assertIs(st.plugin.latest_status, M.NA)
        s = self.summary()
        self.assertIn("not loaded: learning-kit@local on this machine has the same name", s)
        self.assertNotIn("To update", s)


class UpdateKeyTest(SyncedPluginBase):
    def press_u(self):
        app = tui.App(self.server)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        goto(app, "Skills", KIT)
        app.handle_key("u")
        return app

    def test_u_shows_the_steps_and_changes_nothing(self):
        self.source("my-skills", M.ACCOUNT_MARKETPLACE)
        app = self.press_u()
        text = " ".join(app.overlay[1])
        self.assertIn('"Check for updates"', text)
        self.assertIn("1. On claude.ai/customize/plugins", text)
        self.assertIn("2. Then start a new", text)
        self.assertIsNone(app.update_plan)
        app.handle_key("y")
        self.assertIsNone(app._update)

    def test_e_gives_the_steps_once(self):
        self.source("my-skills", M.ACCOUNT_MARKETPLACE)
        app = self.press_u()
        app.handle_key("esc")
        app.handle_key("e")
        self.assertEqual(" ".join(app.overlay[1]).count("Check for updates"), 1)

    def test_u_on_a_shadowed_copy(self):
        self.shadow()
        app = self.press_u()
        self.assertIsNone(app.overlay)
        self.assertIn("is not loaded (learning-kit@local is)", app.status)


class SameFilesTest(unittest.TestCase):
    """A commit-hash version is an update only when the plugin's files changed."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cck-test-")
        self.addCleanup(shutil.rmtree, self.root)
        self.old, self.new = os.path.join(self.root, "old"), os.path.join(self.root, "m", "p")
        for d in (self.old, self.new):
            F._write_json(os.path.join(d, ".claude-plugin", "plugin.json"), {"name": "p"})
        F._write(os.path.join(self.old, ".in_use", "1"), "")

    def status(self):
        mk = M.MarketplaceInfo(name="m", location=os.path.join(self.root, "m"), present=True,
                               commit="c" * 40, index={"plugins": [{"name": "p", "source": "./p"}]})
        p = M.Plugin(id="p@m", name="p", marketplace="m", version="a" * 12, install_path=self.old)
        return resolve.latest_version(p, {"m": mk}, {"p@m": {"gitCommitSha": "a" * 40}})[:2]

    def test_same_files(self):
        self.assertEqual(self.status(), ("a" * 12, M.LATEST_CURRENT))

    def test_changed_file_in_a_hidden_folder(self):
        F._write_json(os.path.join(self.new, ".claude-plugin", "plugin.json"), {"name": "q"})
        self.assertEqual(self.status(), ("c" * 12, M.LATEST_OUTDATED))


if __name__ == "__main__":
    unittest.main()
