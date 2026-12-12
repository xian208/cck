"""Disk usage (read-only part): sources.dir_size / live_pids_in, cck/disk.py,
cck disk and the Disk usage view of the TUI."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, run, run_json, select_item

from cck import disk, sources, tui
from cck.model import UNKNOWN


def dead_pid():
    """The pid of a process that has ended."""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class DiskBase(Base):
    def setUp(self):
        super().setUp()
        F.add_disk(self.fx)
        self.changed()

    def item(self, item_id, items=None):
        for it in items if items is not None else disk.items():
            if it.id == item_id:
                return it
        self.fail("no disk item %s" % item_id)

    def set_session_version(self, version):
        path = self.fx.path(".claude", "sessions", "4242.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["version"] = version
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()

    def cache_id(self, plugin, ver):
        return "plugin-cache:%s/%s/%s" % (F.MKT, plugin, ver)

    def lock_dir(self, path):
        """Make path unreadable until the test ends."""
        if os.geteuid() == 0:
            self.skipTest("root reads every directory")
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, 0o755)
        self.changed()


class DirSizeTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cckdu")
        self.addCleanup(self.remove_root)

    def remove_root(self):
        for d, dirs, _ in os.walk(self.root):
            for n in dirs:
                os.chmod(os.path.join(d, n), 0o755)
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, rel, n):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"x" * n)

    def test_sums_files_without_following_symlinks(self):
        self.write("a/one", 100)
        self.write("a/b/two", 50)
        self.write("big/outside", 10000)
        os.symlink(os.path.join(self.root, "big"), os.path.join(self.root, "a", "link"))
        self.assertEqual(sources.dir_size(os.path.join(self.root, "a")), 150)

    def test_missing_is_zero_and_file_is_its_size(self):
        self.write("f", 42)
        self.assertEqual(sources.dir_size(os.path.join(self.root, "nope")), 0)
        self.assertEqual(sources.dir_size(os.path.join(self.root, "f")), 42)

    def test_unreadable_subdir_unknown(self):
        if os.geteuid() == 0:
            self.skipTest("root reads every directory")
        self.write("a/one", 100)
        os.makedirs(os.path.join(self.root, "a", "locked"))
        os.chmod(os.path.join(self.root, "a", "locked"), 0)
        self.assertIs(sources.dir_size(os.path.join(self.root, "a")), UNKNOWN)

    def test_time_limit_unknown(self):
        self.write("a/one", 100)
        self.assertIs(sources.dir_size(os.path.join(self.root, "a"), limit_s=0), UNKNOWN)

    def test_live_pids_in(self):
        d = os.path.join(self.root, ".in_use")
        os.makedirs(d)
        gone = dead_pid()
        for name in (str(os.getpid()), str(gone), "junk"):
            open(os.path.join(d, name), "w").close()
        self.assertEqual(sources.live_pids_in(d), {os.getpid()})
        self.assertEqual(sources.live_pids_in(os.path.join(self.root, "none")), set())


class ItemsTest(DiskBase):
    def test_items_sorted_largest_first(self):
        items = disk.sort_items(disk.items())
        sizes = [it.size for it in items]
        known = [s for s in sizes if isinstance(s, int)]
        self.assertEqual(known, sorted(known, reverse=True))
        self.assertEqual(sizes[:len(known)], known)   # unknown sizes last
        self.assertEqual({it.kind for it in items},
                         {"version", "plugin-cache", "project", "other"})
        by_name = [it.label.lower() for it in disk.sort_items(items, by="name")]
        self.assertEqual(by_name, sorted(by_name))

    def test_unknown_sorts_last(self):
        a = disk.DiskItem(id="a", kind="other", label="a", path="/a", size=UNKNOWN)
        b = disk.DiskItem(id="b", kind="other", label="b", path="/b", size=5)
        c = disk.DiskItem(id="c", kind="other", label="c", path="/c", size=9)
        self.assertEqual([i.id for i in disk.sort_items([a, b, c])], ["c", "b", "a"])

    def test_current_version_not_deletable(self):
        items = disk.items()
        cur = self.item("version:" + F.CC_VERSION, items)
        self.assertFalse(cur.deletable)
        self.assertEqual(cur.why_not, "current version")
        old = self.item("version:2.1.318", items)
        self.assertTrue(old.deletable)
        self.assertEqual(old.size, F.OLD_VERSIONS["2.1.318"])

    def test_running_session_version_not_deletable(self):
        self.set_session_version("2.1.330")
        items = disk.items()
        it = self.item("version:2.1.330", items)
        self.assertFalse(it.deletable)
        self.assertEqual(it.why_not, "used by session ubuntu-77")
        self.assertTrue(self.item("version:2.1.318", items).deletable)

    def test_sessions_unknown_keeps_versions_and_projects(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="fail:agents"):
            items = disk.items()
        old = self.item("version:2.1.318", items)
        self.assertFalse(old.deletable)
        self.assertEqual(old.why_not, "sessions unknown")
        gone = self.item("project:" + F.encode_path(self.fx.gone_project), items)
        self.assertFalse(gone.deletable)

    def test_plugin_cache_installed_version_kept(self):
        items = disk.items()
        kept = self.item(self.cache_id("superpowers", "7.0.2"), items)
        self.assertFalse(kept.deletable)
        self.assertEqual(kept.why_not, "installed version")
        old = self.item(self.cache_id("superpowers", F.SP_OLD), items)
        self.assertTrue(old.deletable)
        self.assertEqual(old.kind, "plugin-cache")

    def test_plugin_cache_live_pid_kept(self):
        in_use = self.fx.path(".claude", "plugins", "cache", F.MKT, "frontend-design",
                              F.FD_OLD, ".in_use")
        os.makedirs(in_use)
        open(os.path.join(in_use, str(os.getpid())), "w").close()
        self.changed()
        it = self.item(self.cache_id("frontend-design", F.FD_OLD))
        self.assertFalse(it.deletable)
        self.assertEqual(it.why_not, "in use")
        os.remove(os.path.join(in_use, str(os.getpid())))
        open(os.path.join(in_use, str(dead_pid())), "w").close()
        self.changed()
        self.assertTrue(self.item(self.cache_id("frontend-design", F.FD_OLD)).deletable)

    def test_project_with_live_session_kept(self):
        items = disk.items()
        it = self.item("project:" + F.encode_path(self.server), items)
        self.assertFalse(it.deletable)
        self.assertEqual(it.why_not, "used by session hubstore-deploy-systemtest-prep")
        self.assertEqual(it.path, self.server)
        # projects/<encoded> plus the file-history of its sessions
        self.assertIn(self.fx.path(".claude", "file-history", F.SID_BG), it.parts)
        self.assertGreaterEqual(it.size, F.FH_BYTES)
        runner = self.item("project:" + F.encode_path(self.runner), items)
        self.assertTrue(runner.deletable)

    def test_project_dir_gone_labeled(self):
        it = self.item("project:" + F.encode_path(self.fx.gone_project))
        self.assertTrue(it.deletable)
        self.assertEqual(it.note, "folder gone")
        self.assertEqual(it.path, self.fx.gone_project)

    def test_project_path_unknown_kept(self):
        it = self.item("project:-tmp-deleted-project")
        self.assertFalse(it.deletable)
        self.assertEqual(it.why_not, "path unknown")

    def test_other_rows_listed_only(self):
        items = disk.items()
        fh = self.item("other:file-history", items)
        self.assertFalse(fh.deletable)
        self.assertEqual(fh.size, 300)   # only the file-history of no project
        snaps = self.item("other:shell-snapshots", items)
        self.assertEqual(snaps.size, 200)

    def test_unreadable_size_unknown(self):
        self.lock_dir(self.fx.path(".claude", "shell-snapshots", "locked"))
        it = self.item("other:shell-snapshots")
        self.assertIs(it.size, UNKNOWN)
        self.assertEqual(disk.fmt_size(it.size), "unk")
        out = run(["disk"])[1]
        self.assertRegex(out, r"unk +other +shell-snapshots")
        self.assertIs(disk.total([it])[0], 0)
        self.assertEqual(disk.total([it])[1], 1)

    def test_fmt_size(self):
        self.assertEqual(disk.fmt_size(0), "0 B")
        self.assertEqual(disk.fmt_size(2048), "2 KB")
        self.assertEqual(disk.fmt_size(364 * 1024 ** 2), "364 MB")
        self.assertEqual(disk.fmt_size(int(1.1 * 1024 ** 3)), "1.1 GB")
        self.assertEqual(disk.fmt_size(UNKNOWN), "unk")


class CliTest(DiskBase):
    def test_cli_lists_largest_first(self):
        code, out = run(["disk"])
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("size"), lines[0])
        self.assertIn("Claude Code 2.1.318", out)
        self.assertIn("current version", out)
        self.assertIn("folder gone", out)
        self.assertLess(out.index("Claude Code 2.1.318"), out.index("Claude Code 2.1.330"))

    def test_cli_sort_name_and_json(self):
        data = run_json(["disk", "--json", "--sort", "name"])
        labels = [it["label"].lower() for it in data["items"]]
        self.assertEqual(labels, sorted(labels))
        old = next(it for it in data["items"] if it["id"] == "version:2.1.318")
        self.assertEqual(old["size"], F.OLD_VERSIONS["2.1.318"])
        self.assertTrue(old["deletable"])
        self.assertEqual(data["total"]["unknown"], 0)
        self.assertGreater(data["total"]["bytes"], 5000)

    def test_cli_never_deletes(self):
        run(["disk"])
        run(["disk", "--json"])
        self.assertFalse(any(c["argv"][:1] == ["purge"] for c in self.fx.argv_calls()))


class TuiTest(DiskBase):
    W, H = 110, 34

    def disk_app(self, loader=None):
        app = tui.App(self.home, loader=loader)
        select_item(app, "tool", lambda it: it["tool"] == "disk")
        return app

    def test_disk_tool_in_left_pane(self):
        app = tui.App(self.home)
        tools = [it["tool"] for it in app.items if it["kind"] == "tool"]
        self.assertEqual(tools, ["switches", "disk"])    # Token usage: in the right pane
        screen = "\n".join(app.render(self.H, self.W))
        self.assertIn("Disk usage", screen)
        self.assertNotIn("Disk usage (", screen)   # not computed until shown

    def test_disk_view_columns_and_label(self):
        app = self.disk_app()
        screen = "\n".join(app.render(self.H, self.W))
        self.assertRegex(screen, r"size▼ +kind +item +note")
        self.assertRegex(screen, r"Disk usage \(\d+(\.\d)? KB\)")
        self.assertIn("Claude Code 2.1.318", screen)
        self.assertIn("current version", screen)
        rows = [r for r in app.right_rows(80) if r["kind"] == "disk"]
        sizes = [r["size"] for r in rows]
        self.assertEqual(sizes, sorted(sizes, reverse=True))

    def test_s_toggles_sort_and_is_remembered(self):
        # s steps through the columns (size, kind, item, note), S reverses.
        app = self.disk_app()
        app.handle_key("tab")
        screen = "\n".join(app.render(self.H, self.W))
        self.assertIn("s/S sort", screen)
        app.handle_key("s")
        self.assertEqual(app.sorts["disk"], ("kind", False))
        app.handle_key("s")
        self.assertEqual(app.sorts["disk"], ("item", False))
        self.assertEqual(sources.ui_prefs().get("sorts", {}).get("disk"), ["item", "asc"])
        labels = [r["item"].label.lower() for r in app.right_rows(80) if r["kind"] == "disk"]
        self.assertEqual(labels, sorted(labels))
        self.assertIn("item\u25b2", "\n".join(app.render(self.H, self.W)))
        self.assertEqual(tui.App(self.home).sorts["disk"], ("item", False))
        app.handle_key("S")
        self.assertEqual(app.sorts["disk"], ("item", True))
        self.assertIn("item\u25bc", "\n".join(app.render(self.H, self.W)))
        app.handle_key("s")
        app.handle_key("s")
        self.assertEqual(app.sorts["disk"], ("size", True))
        self.changed()

    def test_detail_and_explain(self):
        app = self.disk_app()
        app.handle_key("tab")
        rows = app.right_rows(80)
        app.right_sel = next(i for i, r in enumerate(rows)
                             if r["kind"] == "disk" and r["item"].id == "version:" + F.CC_VERSION)
        text = app.detail_text(self.W)
        self.assertIn("current version", text)
        app.handle_key("e")
        self.assertIsNotNone(app.overlay)
        self.assertIn(os.path.join("versions", F.CC_VERSION), " ".join(app.overlay[1]))

    def test_sizes_load_in_background(self):
        gate = threading.Event()
        real = disk.item_size

        def slow(item):
            gate.wait(10)
            return real(item)
        disk.item_size = slow
        self.addCleanup(setattr, disk, "item_size", real)
        self.addCleanup(gate.set)
        loader = tui.Loader(background=True)
        app = self.disk_app(loader)
        deadline = time.monotonic() + 5
        while loader.disk() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        start = time.monotonic()
        screen = "\n".join(app.render(self.H, self.W))
        self.assertLess(time.monotonic() - start, 1.0)   # never waits for sizes
        self.assertIn("Disk usage (…)", screen)
        self.assertRegex(screen, r"\n│[^\n]*│ +… +version +Claude Code")
        gate.set()
        deadline = time.monotonic() + 10
        while loader.pending() and time.monotonic() < deadline:
            time.sleep(0.02)
        screen = "\n".join(app.render(self.H, self.W))
        self.assertRegex(screen, r"Disk usage \(\d+(\.\d)? KB\)")

    def test_unknown_size_shows_unk(self):
        self.lock_dir(self.fx.path(".claude", "shell-snapshots", "locked"))
        app = self.disk_app()
        screen = "\n".join(app.render(self.H, self.W))
        self.assertRegex(screen, r"Disk usage \(>=\d+(\.\d)? KB\)")
        self.assertIn("(+1 not readable)", screen)
        row = next(r for r in app.right_rows(self.W) if r["kind"] == "disk"
                   and "shell-snapshots" in r["text"])
        self.assertRegex(row["text"], r"\? +other +shell-snapshots +not readable")
        for r in app.right_rows(self.W):           # never a bare "unk"
            self.assertNotRegex(r["text"], r"\bunk\b")

    def test_disk_view_widths(self):
        app = self.disk_app()
        app.handle_key("tab")
        for w in (60, 80, 100, 130):
            lines = app.render(24, w)
            self.assertEqual(len(lines), 24)
            for line in lines:
                self.assertEqual(tui.dwidth(line), w, (w, line))


class DiskAlignmentTest(unittest.TestCase):
    def test_disk_columns(self):
        it = disk.DiskItem(id="x", kind="plugin-cache", label="superpowers 7.0.1",
                           path="/x", size=364 * 1024 ** 2, deletable=False,
                           why_not="installed version")
        for w in range(40, 131):
            head = tui.disk_header(w, "size")
            row = tui.disk_row_text(it, it.size, w)
            for line in (head, row):
                self.assertEqual(tui.dwidth(line), w, (w, line))
            self.assertEqual(row.index("364 MB") + len("364 MB"),
                             head.index("size") + len("size▼"), (w, head, row))
            self.assertEqual(row.index("super"), head.index("item"), (w, head, row))


if __name__ == "__main__":
    unittest.main()


class KeptShownTest(unittest.TestCase):
    """Which rows cannot be deleted, and why, is visible in the table, the
    panel and the explain page."""

    def item(self, why, kind="version"):
        return disk.DiskItem(id="x", kind=kind, label="Claude Code 2.1.337", path="/x",
                             size=1024, deletable=not why, why_not=why)

    def test_every_reason_is_explained(self):
        for why in ("current version", "newest version", "used by session ubuntu-77",
                    "sessions unknown", "a session's version is unknown",
                    "installed version", "in use", "installs unknown", "in use unknown",
                    "projects under it", "path unknown", "listed only"):
            text = disk.why_explained(why)
            self.assertTrue(text.endswith("."), (why, text))
            self.assertGreater(len(text), 30, why)

    def test_row_marks_kept_and_keeps_the_reason_whole(self):
        for w in (40, 60, 80, 120):
            kept = tui.disk_row_text(self.item("current version"), 1024, w)
            free = tui.disk_row_text(self.item(""), 1024, w)
            self.assertEqual(kept[0], tui.KEPT_MARK, kept)
            self.assertEqual(free[0], " ", free)
            self.assertEqual(tui.dwidth(kept), w)
            # a short form, not a cut word
            self.assertRegex(kept.rstrip(), r" current( version)?$", (w, kept))
            self.assertTrue(free.rstrip().endswith("can delete"), (w, free))

    def test_panel_and_explain_say_why(self):
        it = self.item("current version")
        text = " ".join(t for t, _ in tui.disk_panel(it, 1024, 200))
        self.assertIn("kept: current version", text)
        self.assertIn(disk.why_explained("current version"), text)
        lines = "\n".join(tui.disk_lines(it, 1024))
        self.assertIn(disk.why_explained("current version"), lines)
        text = " ".join(t for t, _ in tui.disk_panel(self.item(""), 1024, 80))
        self.assertIn("can be deleted", text)

    def test_summary_counts_kept(self):
        items = [self.item("current version"), self.item(""), self.item("listed only")]
        text = " ".join(t for t, _ in tui.disk_tool_panel(
            items, {i.id + str(n): 1 for n, i in enumerate(items)}, 200))
        self.assertIn("2 kept", text)

    def test_ascii(self):
        self.assertNotEqual(tui.KEPT_MARK.translate(tui.BOX_ASCII), tui.KEPT_MARK)
