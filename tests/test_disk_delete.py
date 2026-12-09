"""Disk delete (the TUI's x): disk.plan_delete / disk.delete,
sources.purge_project and the confirmation screen. Every deletion here
happens inside the fake HOME."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import select_item  # noqa: E402
from test_disk import DiskBase  # noqa: E402
from cck import disk, sources, tui  # noqa: E402


class DeleteTest(DiskBase):
    def version_path(self, ver):
        return self.fx.path(".local", "share", "claude", "versions", ver)

    def purges(self):
        return [c["argv"] for c in self.fx.argv_calls() if c["argv"][:1] == ["purge"]]

    def test_delete_old_version(self):
        ok, msg = disk.delete("version:2.1.318")
        self.changed()
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.lexists(self.version_path("2.1.318")))
        self.assertTrue(os.path.exists(self.version_path("2.1.330")))
        self.assertTrue(os.path.exists(self.version_path(F.CC_VERSION)))
        self.assertNotIn("version:2.1.318", [it.id for it in disk.items(sizes=False)])

    def test_delete_refuses_current(self):
        ok, msg = disk.delete("version:" + F.CC_VERSION)
        self.assertFalse(ok)
        self.assertIn("nothing deleted", msg)
        self.assertTrue(os.path.exists(self.version_path(F.CC_VERSION)))

    def test_delete_refuses_other_and_unknown_ids(self):
        for item_id in ("other:shell-snapshots", "version:9.9.9", "nope"):
            ok, msg = disk.delete(item_id)
            self.assertFalse(ok, item_id)
            self.assertIn("nothing deleted", msg)

    def test_delete_old_plugin_cache(self):
        path = self.fx.path(".claude", "plugins", "cache", F.MKT, "superpowers", F.SP_OLD)
        ok, msg = disk.delete(self.cache_id("superpowers", F.SP_OLD))
        self.changed()
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(os.path.isdir(os.path.dirname(path)))   # the plugin dir stays

    def test_recheck_at_delete_time(self):
        item_id = self.cache_id("frontend-design", F.FD_OLD)
        self.assertTrue(self.item(item_id).deletable)
        in_use = self.fx.path(".claude", "plugins", "cache", F.MKT, "frontend-design",
                              F.FD_OLD, ".in_use")
        os.makedirs(in_use)
        open(os.path.join(in_use, str(os.getpid())), "w").close()
        self.changed()
        self.assertEqual(disk.delete(item_id), (False, "in use now, nothing deleted"))
        self.assertTrue(os.path.isdir(in_use))

    def test_recheck_session_started_on_version(self):
        self.assertTrue(self.item("version:2.1.330").deletable)
        self.set_session_version("2.1.330")
        self.assertEqual(disk.delete("version:2.1.330"), (False, "in use now, nothing deleted"))
        self.assertTrue(os.path.exists(self.version_path("2.1.330")))

    def test_path_outside_root_refused(self):
        link = self.version_path("2.1.318")
        os.remove(link)
        os.symlink("/etc/hosts", link)
        self.changed()
        ok, msg = disk.delete("version:2.1.318")
        self.assertFalse(ok)
        self.assertIn("nothing deleted", msg)
        self.assertTrue(os.path.islink(link))   # not even the link is removed
        self.assertTrue(os.path.exists("/etc/hosts"))

    def test_symlinked_cache_dir_never_listed_or_deleted(self):
        outside = os.path.join(self.fx.root, "outside-dir")
        os.makedirs(outside)
        open(os.path.join(outside, "keep"), "w").close()
        link = self.fx.path(".claude", "plugins", "cache", F.MKT, "superpowers", "6.0.0")
        os.symlink(outside, link)
        self.changed()
        ok, msg = disk.delete(self.cache_id("superpowers", "6.0.0"))
        self.assertFalse(ok)
        self.assertTrue(os.path.exists(os.path.join(outside, "keep")))
        self.assertTrue(os.path.islink(link))

    def test_safe_target_checks_root_and_depth(self):
        cache = self.fx.path(".claude", "plugins", "cache")
        item = disk.DiskItem(id="plugin-cache:x", kind="plugin-cache", label="x",
                             path=os.path.join(cache, F.MKT, "superpowers"), deletable=True)
        self.assertIsNotNone(disk.unsafe_reason(item))   # depth 2, not 3
        item.path = os.path.join(cache, F.MKT, "superpowers", F.SP_OLD)
        self.assertIsNone(disk.unsafe_reason(item))
        item.path = os.path.join(cache, F.MKT, "superpowers", "..", "frontend-design")
        self.assertIsNotNone(disk.unsafe_reason(item))
        item.path = "/etc"
        self.assertIsNotNone(disk.unsafe_reason(item))
        item.kind, item.path = "version", "/etc/hosts"
        self.assertIsNotNone(disk.unsafe_reason(item))
        item.kind, item.path = "other", self.fx.path(".claude", "shell-snapshots")
        self.assertIsNotNone(disk.unsafe_reason(item))

    def add_memory(self, n=3):
        mem = os.path.join(os.path.dirname(self.fx.transcript(self.fx.gone_project,
                                                              F.GONE_SID)), "memory")
        os.makedirs(mem, exist_ok=True)
        for i in range(n):
            with open(os.path.join(mem, "note%d.md" % i), "w") as f:
                f.write("x")
        self.changed()
        return mem

    def test_purge_calls_claude(self):
        mem = self.add_memory(3)
        item_id = "project:" + F.encode_path(self.fx.gone_project)
        it = self.item(item_id)
        text = "\n".join(disk.plan_delete(it))
        self.assertIn("claude purge %s" % self.fx.gone_project, text)
        self.assertIn("memory/ (3 files)", text)
        ok, msg = disk.delete(item_id)
        self.changed()
        self.assertTrue(ok, msg)
        self.assertEqual(self.purges(), [["purge", self.fx.gone_project, "--yes"]])
        self.assertFalse(os.path.exists(mem))
        self.assertNotIn(item_id, [i.id for i in disk.items(sizes=False)])

    def test_purge_refused_for_live_project(self):
        ok, msg = disk.delete("project:" + F.encode_path(self.server))
        self.assertEqual((ok, msg), (False, "in use now, nothing deleted"))
        self.assertEqual(self.purges(), [])

    def test_purge_failure_reported(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="fail:purge"):
            ok, msg = disk.delete("project:" + F.encode_path(self.fx.gone_project))
        self.assertFalse(ok)
        self.assertIn("simulated failure", msg)

    def test_purge_project_rejects_bad_paths(self):
        for bad in ("relative/path", "-rf", "", None, "/x\x00y"):
            with self.assertRaises(ValueError):
                sources.purge_project(bad)
        self.assertEqual(self.purges(), [])

    SUB_SID = "5b5b5b5b-0000-4000-8000-000000000011"

    def add_project(self, path, sid):
        F._write_jsonl(self.fx.transcript(path, sid), [F._message("user", "hi", path, sid, 1)])
        self.changed()

    def test_parent_project_kept_while_project_under_it(self):
        # claude purge <path> also deletes every project under <path>.
        sub = os.path.join(self.fx.gone_project, "sub")
        self.add_project(sub, self.SUB_SID)
        item_id = "project:" + F.encode_path(self.fx.gone_project)
        it = self.item(item_id)
        self.assertFalse(it.deletable)
        self.assertEqual(it.why_not, "projects under it")
        self.assertIn(sub, "\n".join(it.detail))
        self.assertEqual(disk.delete(item_id),
                         (False, "kept (projects under it), nothing deleted"))
        self.assertEqual(self.purges(), [])
        self.assertTrue(os.path.exists(self.fx.transcript(sub, self.SUB_SID)))
        self.assertTrue(self.item("project:" + F.encode_path(sub)).deletable)

    def test_parent_project_kept_while_session_runs_under_it(self):
        sub = os.path.join(self.fx.gone_project, "sub")   # no transcript there yet

        def move(d):
            for a in d["agents"]:
                if a.get("pid") == 4242:
                    a["cwd"] = sub
        self.edit_data(move)
        sources.reset_memo()
        item_id = "project:" + F.encode_path(self.fx.gone_project)
        it = self.item(item_id)
        self.assertFalse(it.deletable)
        self.assertEqual(it.why_not, "used by session ubuntu-77")
        self.assertEqual(disk.delete(item_id), (False, "in use now, nothing deleted"))
        self.assertEqual(self.purges(), [])

    def test_fake_purge_takes_projects_under_path(self):
        # The fake claude purge behaves like the real one (checked with
        # --dry-run): the projects under <path> go too.
        sub = os.path.join(self.fx.gone_project, "sub")
        self.add_project(sub, self.SUB_SID)
        ok, msg = sources.purge_project(self.fx.gone_project)
        self.changed()
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.exists(self.fx.transcript(sub, self.SUB_SID)))
        self.assertFalse(os.path.exists(self.fx.transcript(self.fx.gone_project, F.GONE_SID)))

    def test_symlinked_parent_in_cache_not_deletable(self):
        cache = self.fx.path(".claude", "plugins", "cache")
        real = os.path.join(cache, "m2", "pB", "1.0")
        os.makedirs(real)
        open(os.path.join(real, "keep"), "w").close()
        os.makedirs(os.path.join(cache, "m1"))
        os.symlink(os.path.join(cache, "m2", "pB"), os.path.join(cache, "m1", "pA"))
        os.symlink(os.path.join(cache, "m2"), os.path.join(cache, "m3"))
        self.changed()
        self.assertTrue(disk._under(real, cache, 3))
        for via in (os.path.join(cache, "m1", "pA", "1.0"), os.path.join(cache, "m3", "pB", "1.0")):
            self.assertFalse(disk._under(via, cache, 3), via)
            item = disk.DiskItem(id="plugin-cache:x", kind="plugin-cache", label="x",
                                 path=via, deletable=True)
            self.assertIsNotNone(disk.unsafe_reason(item))
        ids = [it.id for it in disk.items(sizes=False)]
        self.assertIn("plugin-cache:m2/pB/1.0", ids)
        self.assertNotIn("plugin-cache:m1/pA/1.0", ids)
        self.assertNotIn("plugin-cache:m3/pB/1.0", ids)
        for item_id in ("plugin-cache:m1/pA/1.0", "plugin-cache:m3/pB/1.0"):
            ok, msg = disk.delete(item_id)
            self.assertFalse(ok)
        self.assertTrue(os.path.exists(os.path.join(real, "keep")))

    def test_plan_delete_lines(self):
        it = self.item("version:2.1.318")
        lines = disk.plan_delete(it)
        self.assertEqual(lines, ["delete file ~/.local/share/claude/versions/2.1.318 (3 KB)"])
        it = self.item(self.cache_id("superpowers", F.SP_OLD))
        self.assertRegex(disk.plan_delete(it)[0], r"^delete directory ~/\.claude/plugins/"
                         r"cache/.*/superpowers/7\.0\.1 \(\d+ (B|KB)\)$")
        it = self.item("project:" + F.encode_path(self.fx.gone_project))
        self.assertIn("no memory/", "\n".join(disk.plan_delete(it)))
        self.assertIn("~/.claude/history.jsonl", "\n".join(disk.plan_delete(it)))


class TuiDeleteTest(DiskBase):
    W, H = 110, 34

    def disk_app(self):
        app = tui.App(self.home)
        select_item(app, "tool", lambda it: it["tool"] == "disk")
        app.handle_key("tab")
        return app

    def select(self, app, item_id):
        rows = app.right_rows(80)
        app.right_sel = next(i for i, r in enumerate(rows)
                             if r["kind"] == "disk" and r["item"].id == item_id)
        return rows

    def test_keys_offer_x_delete(self):
        app = self.disk_app()
        self.assertIn("x delete", "\n".join(app.render(self.H, self.W)))

    def test_tui_x_needs_y(self):
        app = self.disk_app()
        path = self.fx.path(".local", "share", "claude", "versions", "2.1.318")
        rows = self.select(app, "version:2.1.318")
        keys = [r.get("key") for r in rows if r["sel"]]
        after = keys[keys.index("version:2.1.318") + 1]
        app.handle_key("x")
        self.assertIsNotNone(app.overlay)
        screen = "\n".join(app.render(self.H, self.W))
        self.assertIn("Delete for good? This cannot be undone.", screen)
        self.assertIn("delete file ~/.local/share/claude/versions/2.1.318", screen)
        self.assertIn("y delete", screen)
        self.assertFalse(app.slow_key("n"))
        app.handle_key("n")
        self.assertIsNone(app.overlay)
        self.assertEqual(app.status, "nothing deleted")
        self.assertTrue(os.path.exists(path))
        app.handle_key("x")
        self.assertTrue(app.slow_key("y"))
        app.handle_key("y")
        self.changed()
        self.assertFalse(os.path.lexists(path))
        self.assertIn("deleted", app.status)
        ids = [r["item"].id for r in app.right_rows(80) if r["kind"] == "disk"]
        self.assertNotIn("version:2.1.318", ids)
        self.assertEqual(app.selected_row()["key"], after)

    def test_tui_other_key_cancels(self):
        app = self.disk_app()
        self.select(app, "version:2.1.318")
        for key in ("Y", "enter", "esc", "x"):
            app.handle_key("x")
            app.handle_key(key)
            self.assertEqual(app.status, "nothing deleted", key)
        self.assertTrue(os.path.exists(self.fx.path(".local", "share", "claude", "versions",
                                                    "2.1.318")))

    def test_tui_x_on_kept_item(self):
        app = self.disk_app()
        self.select(app, "version:" + F.CC_VERSION)
        app.handle_key("x")
        self.assertIsNone(app.overlay)
        self.assertIn("current version", app.status)
        self.assertFalse(app.slow_key("y"))

    def test_tui_recheck_shows_in_use_now(self):
        app = self.disk_app()
        self.select(app, self.cache_id("frontend-design", F.FD_OLD))
        app.handle_key("x")
        in_use = self.fx.path(".claude", "plugins", "cache", F.MKT, "frontend-design",
                              F.FD_OLD, ".in_use")
        os.makedirs(in_use)
        open(os.path.join(in_use, str(os.getpid())), "w").close()
        self.changed()
        app.handle_key("y")
        self.assertIn("in use now, nothing deleted", app.status)
        self.assertTrue(os.path.isdir(in_use))

    def test_tui_purge_shows_memory(self):
        mem = os.path.join(os.path.dirname(self.fx.transcript(self.fx.gone_project,
                                                              F.GONE_SID)), "memory")
        os.makedirs(mem)
        open(os.path.join(mem, "a.md"), "w").close()
        self.changed()
        app = self.disk_app()
        self.select(app, "project:" + F.encode_path(self.fx.gone_project))
        app.handle_key("x")
        self.assertIn("memory/ (1 files)", "\n".join(app.render(self.H, self.W)))
        app.handle_key("n")
        self.assertFalse(any(c["argv"][:1] == ["purge"] for c in self.fx.argv_calls()))

    def test_x_outside_disk_view_does_nothing(self):
        app = tui.App(self.home)
        app.handle_key("x")
        self.assertIsNone(app.overlay)


if __name__ == "__main__":
    unittest.main()
