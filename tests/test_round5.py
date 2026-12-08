"""Regression tests for the round 5 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import datetime
import hashlib
import json
import os
import stat
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import model as M  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from test_round1 import Base  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LISTING_AT = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp()


def exe_bytes(body):
    return b"\x7fELF\x02\x01" + b"\x00" * 64 + b"var a=1;" + body + b"\x00" * 64


# 2.1.339 layout: an unquoted string table, each name written straight
# before (or after) its description, no quotes anywhere.
NEW_LAYOUT = exe_bytes(
    b"designreviewcode"                                   # common bare words
    b"simplify" + F.BUNDLED["simplify"].encode() +        # name + description
    F.BUNDLED["loop"].encode() + b"Repeat a prompt" +     # description alone
    b"tiny-skillDo a tiny thing fast." +                 # short desc, adjacent
    b"Make a small widget.")                              # short desc alone
# Older layout: quoted names (as in the main fixture).
OLD_LAYOUT = exe_bytes(b"".join(
    b'Xu({name:"%s",description:"%s"});' % (n.encode(), d.encode())
    for n, d in F.BUNDLED.items()))


class BundledBase(Base):
    def vdir(self, *parts):
        return self.fx.path(".local", "share", "claude", "versions", *parts)

    def install(self, versions):
        """Replace the installed versions with {version: bytes}."""
        for n in os.listdir(self.vdir()):
            os.remove(self.vdir(n))
        for v, data in versions.items():
            with open(self.vdir(v), "wb") as f:
                f.write(data)

    def set_session_version(self, version):
        t = self.fx.transcript(self.server, F.SID_BG)
        recs = [F._skill_listing(F.LOADED[F.SID_BG], True, self.server, F.SID_BG, 1),
                F._message("assistant", "working", self.server, F.SID_BG, 2)]
        for r in recs:
            r["version"] = version
        F._write_jsonl(t, recs)


# 1 (high): bundled skills in the 2.1.339 layout, nearest installed version
class NewLayoutScanTest(BundledBase):
    def setUp(self):
        super().setUp()
        self.install({"2.1.339": NEW_LAYOUT})
        self.changed()
        self.exe = self.vdir("2.1.339")

    def test_scan_rules(self):
        got = sources.bundled_evidence(self.exe, {
            "simplify": F.BUNDLED["simplify"],      # adjacent + long description
            "loop": F.BUNDLED["loop"],              # long description alone
            "tiny-skill": "Do a tiny thing fast.",  # short description, adjacent
            "widget": "Make a small widget.",       # short description alone
            "design": "",                           # bare word, no description
            "review": "Review things in general and in particular.",  # word only
        })
        self.assertEqual(got, {"simplify": "desc", "loop": "desc", "tiny-skill": "desc",
                               "widget": "name", "design": None, "review": None})

    def test_session_and_explain_agree(self):
        self.set_session_version("2.1.339")
        self.changed()
        d = self.detail(F.SID_BG)
        self.assertIn("simplify", d.bundled)
        self.assertEqual(d.bundled["simplify"].evidence, M.EVIDENCE_DESC)
        self.assertFalse([x for x in d.diffs if x.kind == M.DIFF_UNEXPLAINED
                          and x.name == "simplify"], d.diffs)
        ex = resolve.explain("simplify", self.server)
        self.assertIn("bundled with Claude Code 2.1.339", ex.summary)


class NearestVersionTest(BundledBase):
    def setUp(self):
        super().setUp()
        self.install({"2.1.318": OLD_LAYOUT, "2.1.330": OLD_LAYOUT,
                      "2.1.337": OLD_LAYOUT, "2.1.339": NEW_LAYOUT})
        self.changed()

    def test_choice(self):
        for want, got in (("2.1.317", "2.1.318"), ("2.1.320", "2.1.330"),
                          ("2.1.339", "2.1.339"), ("2.1.400", "2.1.339"),
                          ("1.0.0", "2.1.318")):
            self.assertEqual(sources.claude_executable(want), (self.vdir(got), got), want)
        # Not a version: the PATH claude, as before.
        exe, ver = sources.claude_executable("garbage")
        self.assertEqual(exe, os.path.realpath(self.fx.claude_bin))
        self.assertIs(ver, M.UNKNOWN)

    def test_session_row_and_explain_agree(self):
        # The session's own 2.1.317 is gone: 2.1.318 is searched, not the PATH one.
        self.set_session_version("2.1.317")
        self.changed()
        d = self.detail(F.SID_BG)
        b = d.bundled["simplify"]
        self.assertEqual((b.version, b.session_version, b.evidence),
                         ("2.1.318", "2.1.317", M.EVIDENCE_DESC))
        self.assertFalse([x for x in d.diffs if x.kind == M.DIFF_UNEXPLAINED
                          and x.name == "simplify"], d.diffs)
        ex = resolve.explain("simplify", self.server)
        self.assertIn(resolve.bundled_text(b), ex.summary)
        self.assertIn("checked against 2.1.318; session ran 2.1.317", ex.summary)


class SchemaStampTest(BundledBase):
    def test_old_cache_is_rescanned(self):
        self.install({"2.1.339": NEW_LAYOUT})
        self.changed()
        exe = self.vdir("2.1.339")
        st = os.stat(exe)
        self.assertTrue(sources._bundled_stamp(exe, st).startswith(
            "v%d|" % sources.BUNDLED_SCHEMA))
        old = "%s|%d|%d" % (exe, st.st_size, st.st_mtime_ns)   # round-4 stamp
        path = self.fx.path(".cache", "cck", "bundled",
                            hashlib.sha1(old.encode()).hexdigest() + ".json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        key = sources._entry_key("simplify", F.BUNDLED["simplify"])
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"stamp": old, "results": {key: None}}, f)
        got = sources.bundled_evidence(exe, {"simplify": F.BUNDLED["simplify"]})
        self.assertEqual(got, {"simplify": "desc"})


# 2 (medium): transcript readers skip FIFOs, devices and dangling links
def safe_snapshot(home):
    """fixtures.snapshot that records a FIFO by lstat instead of reading it."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(home):
        rel_dir = os.path.relpath(dirpath, home)
        if rel_dir == ".cache/cck" or rel_dir.startswith(".cache/cck" + os.sep):
            dirnames[:] = []
            continue
        st = os.lstat(dirpath)
        out[rel_dir] = ("dir", None, None if rel_dir in (".", ".cache") else st.st_mtime_ns)
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            st = os.lstat(full)
            rel = os.path.relpath(full, home)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("link", os.readlink(full), st.st_mtime_ns)
            elif stat.S_ISFIFO(st.st_mode):
                out[rel] = ("fifo", None, st.st_mtime_ns)
            elif name in filenames:
                with open(full, "rb") as f:
                    out[rel] = ("file", hashlib.sha256(f.read()).hexdigest(), st.st_mtime_ns)
    return out


@unittest.skipUnless(hasattr(os, "mkfifo") and os.path.exists("/dev/zero"), "POSIX only")
class TranscriptSpecialFileTest(Base):
    def setUp(self):
        super().setUp()
        self.fx.snapshot = lambda: safe_snapshot(self.fx.home)
        self.tdir = os.path.dirname(self.fx.transcript(self.server, F.SID_BG))
        self.good = self.fx.transcript(self.server, F.SID_BG)
        self.fifo = os.path.join(self.tdir, "fifo.jsonl")
        self.zero = os.path.join(self.tdir, "zero.jsonl")
        self.dangling = os.path.join(self.tdir, "dangling.jsonl")
        os.mkfifo(self.fifo)
        os.symlink("/dev/zero", self.zero)
        os.symlink(os.path.join(self.tdir, "missing-target"), self.dangling)
        # Make the special entries look newer than the real transcript.
        os.utime(self.good, (LISTING_AT, LISTING_AT))
        self.changed()

    def test_dir_transcripts_keeps_regular_files(self):
        self.assertEqual(sources.dir_transcripts(self.tdir), [self.good])
        self.assertEqual(sources.latest_transcript(self.server), self.good)
        self.assertIn(self.good, sources.newest_transcripts())

    def test_readers_refuse_special_files(self):
        for p in (self.fifo, self.zero, self.dangling):
            self.assertIs(sources.loaded_skills(p), M.UNKNOWN, p)
            self.assertIs(sources.transcript_version(p), M.UNKNOWN, p)
            self.assertIs(sources.mcp_status(p), M.UNKNOWN, p)

    def test_cli_commands_finish(self):
        # Run in a child with a timeout: a regression must fail, not hang.
        env = dict(os.environ, **self.fx.env())
        out = {}
        for argv in (["overview", "--dir", self.server],
                     ["explain", "simplify", "--dir", self.server],
                     ["search", "simplify", "--dir", self.server]):
            r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "cck")] + argv,
                               env=env, capture_output=True, text=True, timeout=60,
                               stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
            out[argv[0]] = r.stdout
        self.assertIn("bundled with Claude Code", out["explain"])
        self.assertIn("simplify", out["search"])


# 3 (low): every plugin legend variant keeps every mark
class LegendMarksTest(Base):
    MARKS = ("[G]", "[P]", "[x]", "[ ]", "[=]", "[-]", "[!]", "*")

    def test_each_width(self):
        app = tui.App(self.home)
        app.left_sel = [i for i, it in enumerate(app.items) if it["kind"] == "project"
                        and it["project"].path == self.server][0]
        for width in range(60, 81):
            lines = app.render(24, width)
            legend = lines[-3]
            for mark in self.MARKS:
                self.assertIn(mark, legend, (width, legend))
            self.assertLessEqual(tui.dwidth(legend), width)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_PLUGINS_TINY), 57)


# 4 (low): the "did not load either" branch of _deferred_plugins
STUDY = "study-kit@synced"


class DeferredSiblingTest(Base):
    def setUp(self):
        super().setUp()
        self.lk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        self.sk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "study-kit")
        F._skill_md(os.path.join(self.sk, "skills", "flashcards"), "flashcards",
                    "Make flashcards from notes.")
        F._write_json(self.sk + ".meta.json", {"name": "study-kit", "version": "0.1.0"})
        with open(self.fx.data_path, encoding="utf-8") as f:
            data = json.load(f)
        data["plugin_list"].append({"id": STUDY, "version": "0.1.0", "scope": "synced",
                                    "enabled": True, "installPath": self.sk})
        with open(self.fx.data_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        lk_skills = F.PLUGIN_SKILLS[F.LEARNING_KIT]
        loaded = [n for n in F.LOADED[F.SID_BG] if n not in lk_skills]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        self.installed_at(self.lk, LISTING_AT - 30 * 86400)   # before the listing
        self.installed_at(self.sk, LISTING_AT + 86400)        # after the listing
        self.changed()

    def installed_at(self, d, t):
        for p in (d + ".meta.json", os.path.join(d, "skills")):
            os.utime(p, (t, t))

    def test_sibling_moves_to_not_compared(self):
        d = self.detail(F.SID_BG)
        self.assertFalse([x for x in d.diffs if x.name == "study-kit:flashcards"], d.diffs)
        reasons = {x.name: x.reason for x in d.not_compared}
        self.assertIn("study-kit:flashcards", reasons)
        self.assertIn("did not load either", reasons["study-kit:flashcards"])
        self.assertIn("account-synced", reasons["study-kit:flashcards"])
        self.assertEqual(d.session.pending["+"], 0)

    def test_other_kind_sibling_does_not_count(self):
        def plugin(pid, builtin):
            return SimpleNamespace(id=pid, builtin=builtin, synced=not builtin,
                                   scope="user" if builtin else M.SYNCED_SCOPE)
        late = plugin(STUDY, False)
        early = plugin("old-thing@builtin", True)
        states = [SimpleNamespace(plugin=late, src=M.LAYER_ACCOUNT),
                  SimpleNamespace(plugin=early, src=M.LAYER_BUILTIN)]
        exp = SimpleNamespace(skills=[SimpleNamespace(plugin_id=STUDY, name="study-kit:a"),
                                      SimpleNamespace(plugin_id=early.id, name="b")])
        detail = SimpleNamespace(loaded=[], session=SimpleNamespace(transcript="t"))
        times = {STUDY: LISTING_AT + 86400, early.id: LISTING_AT - 86400}
        with mock.patch.object(resolve, "_install_time", lambda p: times[p.id]), \
                mock.patch.object(sources, "last_full_listing_time", lambda t: LISTING_AT):
            out = resolve._deferred_plugins(detail, (exp, states, None, None))
        self.assertNotIn(STUDY, out)      # built-in sibling: keeps its "+"
        self.assertIn(early.id, out)      # installed before the listing
        # A same-kind sibling does move it.
        early = plugin("old-kit@synced", False)
        states[1] = SimpleNamespace(plugin=early, src=M.LAYER_ACCOUNT)
        exp.skills[1].plugin_id = early.id
        times[early.id] = LISTING_AT - 86400
        with mock.patch.object(resolve, "_install_time", lambda p: times[p.id]), \
                mock.patch.object(sources, "last_full_listing_time", lambda t: LISTING_AT):
            out = resolve._deferred_plugins(detail, (exp, states, None, None))
        self.assertIn("did not load either", out[STUDY])


# 5 (low): dead code is gone
class DeadCodeTest(unittest.TestCase):
    def test_removed(self):
        self.assertFalse(hasattr(sources, "cached_bundled_evidence"))
        for name in ("is_na", "DIFF_KINDS", "SKILL_OVERRIDE_VALUES", "MARKS"):
            self.assertFalse(hasattr(M, name), name)


if __name__ == "__main__":
    unittest.main()
