"""Regression tests for the round 4 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402
from test_round1 import Base, run  # noqa: E402

LISTING_AT = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
LK_SKILLS = F.PLUGIN_SKILLS[F.LEARNING_KIT]


# 1 (high): account-synced plugin skills that the session never loads
class SyncedNotLoadedTest(Base):
    def setUp(self):
        super().setUp()
        self.lk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        loaded = [n for n in F.LOADED[F.SID_BG] if n not in LK_SKILLS]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        self.changed()

    def installed_at(self, t):
        for p in (self.lk + ".meta.json", os.path.join(self.lk, "skills")):
            os.utime(p, (t, t))
        self.changed()

    def detail(self):
        return {d.session.session_id: d for d in resolve.session_details()}[F.SID_BG]

    def test_installed_before_listing_not_compared(self):
        self.installed_at(LISTING_AT - 30 * 86400)
        d = self.detail()
        self.assertFalse([x for x in d.diffs if x.name in LK_SKILLS], d.diffs)
        skipped = {x.name: x.reason for x in d.not_compared}
        for n in LK_SKILLS:
            self.assertIn(n, skipped)
            self.assertIn("account-synced", skipped[n])
            self.assertIn("installed before that listing", skipped[n])
            self.assertIn("not counted as pending", skipped[n])
        self.assertEqual(d.session.pending["+"], 0)

    def test_installed_after_listing_still_pending(self):
        self.installed_at(LISTING_AT + 86400)
        d = self.detail()
        got = {x.name: x.kind for x in d.diffs}
        for n in LK_SKILLS:
            self.assertEqual(got.get(n), M.DIFF_ADD)
        self.assertEqual(d.session.pending["+"], len(LK_SKILLS))

    def test_install_time_unknown(self):
        with mock.patch.object(resolve, "_install_time", lambda p: None):
            d = self.detail()
        self.assertFalse([x for x in d.diffs if x.name in LK_SKILLS])
        reasons = {x.name: x.reason for x in d.not_compared}
        self.assertIn("install time is unknown", reasons[LK_SKILLS[0]])

    def test_partly_loaded_plugin_keeps_plus(self):
        # One skill of the plugin is loaded: the session loads the plugin, so
        # the other one is a real "+".
        self.installed_at(LISTING_AT - 30 * 86400)
        loaded = [n for n in F.LOADED[F.SID_BG] if n != LK_SKILLS[1]]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        self.changed()
        got = {x.name: x.kind for x in self.detail().diffs}
        self.assertEqual(got.get(LK_SKILLS[1]), M.DIFF_ADD)

    def test_cli_and_tui(self):
        self.installed_at(LISTING_AT - 30 * 86400)
        _, text = run(["sessions"])
        self.assertIn("not compared: " + ", ".join(LK_SKILLS), text)
        self.assertNotIn("+ 2 skills: " + ", ".join(LK_SKILLS), text)
        rows = tui.session_rows(self.detail(), 120)
        row = [r for r in rows if r.get("name") == LK_SKILLS[0]][0]
        self.assertEqual(row["kind"], "sskill")
        self.assertIn("not counted as pending", row["text"] + str(row.get("reason", "")))
        self.assertNotIn("and loaded", str(row.get("reason", "")))


# 2 (medium): session-pane filter uses the same term-AND matching as search
class SessionFilterTest(Base):
    def setUp(self):
        super().setUp()
        path = self.fx.transcript(self.home, F.SID_HOME)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(F._skill_listing(["code-review:code-review"], False,
                                                self.home, F.SID_HOME, 90)) + "\n")
        self.changed()
        self.app = tui.App(self.home)
        self.app.left_sel = [k for k, it in enumerate(self.app.items)
                             if it["kind"] == "session"
                             and it["session"].session_id == F.SID_HOME][0]

    def names(self, q):
        self.app.query = q
        return [r["name"] for r in self.app.right_rows(120) if r["kind"] == "sskill"]

    def test_multi_word(self):
        self.assertEqual(self.names("code review"), ["code-review:code-review"])
        self.assertEqual(self.names("review code"), ["code-review:code-review"])
        self.assertEqual(self.names("superpowers brain"), ["superpowers:brainstorming"])
        self.assertEqual(self.names("plans writing"), ["superpowers:writing-plans"])

    def test_no_match(self):
        self.assertEqual(self.names("superpowers zzz"), [])
        rows = self.app.right_rows(120)
        self.assertTrue(any("no skill in this session matches" in r.get("text", "")
                            for r in rows))


# 3 (medium): JSON / text readers refuse devices, FIFOs and huge files
@unittest.skipUnless(hasattr(os, "mkfifo") and os.path.exists("/dev/zero"), "POSIX only")
class SpecialFileTest(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(self.fifo)

    def test_readers(self):
        for path in ("/dev/zero", self.fifo):
            self.assertIs(sources.read_json(path), M.UNKNOWN, path)
            self.assertIsNone(sources._read_text(path), path)
        self.assertIsNone(sources.read_json(os.path.join(self.tmp, "missing.json")))

    def test_oversized(self):
        big = os.path.join(self.tmp, "big.json")
        with open(big, "wb") as f:
            f.truncate(sources.MAX_FILE_BYTES + 1)
        self.assertIs(sources.read_json(big), M.UNKNOWN)
        self.assertIsNone(sources._read_text(big))

    def test_project_layers(self):
        cdir = os.path.join(self.server, ".claude")
        for name, target in (("settings.json", "/dev/zero"),
                             ("settings.local.json", self.fifo)):
            os.remove(os.path.join(cdir, name))
            os.symlink(target, os.path.join(cdir, name))
        self.changed()
        layers = sources.read_settings_layers(self.server)
        self.assertIs(layers[M.LAYER_PROJECT].data, M.UNKNOWN)
        self.assertIs(layers[M.LAYER_LOCAL].data, M.UNKNOWN)
        self.assertIs(layers[M.LAYER_LOCAL].enabled_plugins, M.UNKNOWN)
        code, _ = run(["overview", "--dir", self.server])
        self.assertEqual(code, 0)


# 4 (low): clean() drops C1 controls and bidi controls
class CleanTest(unittest.TestCase):
    def test_controls(self):
        bad = "a\x1b[31mb\x9b31mc\x85d‮evil‬f⁦g⁩h‎i‏j\x7fk"
        out = tui.clean(bad)
        for ch in "\x1b\x9b\x85‮‬⁦⁩‎‏\x7f":
            self.assertNotIn(ch, out)
        self.assertTrue(out.startswith("a [31mb 31mc d evil f g h i j k"), out)
        # Ordinary non-ASCII text is kept.
        self.assertEqual(tui.clean("café — ok"), "café — ok")


# 5 (low): model.py documents the current interface
class InterfaceDocTest(unittest.TestCase):
    def test_doc(self):
        with open(M.__file__, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("session_details() -> list[SessionDetail] | UNKNOWN", text)
        self.assertNotIn("case-insensitive substring", text)
        self.assertIn("every\n    # term appears", text)


if __name__ == "__main__":
    unittest.main()
