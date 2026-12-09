"""Skills bundled with Claude Code: finding names and descriptions in the
executable (layouts, UTF-16, chunks, speed, cache), the version searched,
and agreement of sessions, overview, search and explain;
disableBundledSkills."""

import hashlib
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import NOT_FOUND, Base, explained, goto, run, select_item  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


class BundledEvidenceTest(Base):
    def test_evidence_kinds(self):
        got = sources.bundled_evidence(self.exe, {
            "simplify": F.BUNDLED["simplify"], "init": "Initialize a new CLAUDE.md file",
            "nope-skill": "Something that is not in the executable at all",
            "plugin:skill": "not bare, skipped"})
        self.assertEqual(got, {"simplify": "desc", "init": "name", "nope-skill": None})

    def test_unicode_description_matches_js_escape(self):
        with open(self.exe, "ab") as f:
            f.write(b'Xu({name:"dash",description:"Long dash \\u2014 inside a description"});')
        self.changed()
        got = sources.bundled_evidence(self.exe, {
            "dash": "Long dash — inside a description"})
        self.assertEqual(got["dash"], "desc")

    def test_cached_on_disk_by_stamp(self):
        calls = self.count_scans()
        entries = {"simplify": F.BUNDLED["simplify"]}
        sources.bundled_evidence(self.exe, entries)
        sources.reset_memo()
        self.assertEqual(sources.bundled_evidence(self.exe, entries), {"simplify": "desc"})
        self.assertEqual(len(calls), 1)
        st = os.stat(self.exe)
        os.utime(self.exe, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
        self.changed()
        sources.bundled_evidence(self.exe, entries)
        self.assertEqual(len(calls), 2)   # new mtime: scanned again
        cache = self.fx.path(".cache", "cck", "bundled")
        self.assertEqual(len(os.listdir(cache)), 2)

    def test_unreadable_exe_is_unknown(self):
        self.assertIs(sources.bundled_evidence("/nonexistent/claude", {"a": "b"}), M.UNKNOWN)

    def test_claude_executable(self):
        self.assertEqual(sources.claude_executable(F.CC_VERSION), (self.exe, F.CC_VERSION))
        # Not installed: the nearest installed version (here the only one).
        self.assertEqual(sources.claude_executable("9.9.9"), (self.exe, F.CC_VERSION))
        exe, ver = sources.claude_executable("not-a-version")   # PATH claude
        self.assertEqual(exe, os.path.realpath(self.fx.claude_bin))
        self.assertIs(ver, M.UNKNOWN)
        exe, _ = sources.claude_executable("../../../etc/passwd")
        self.assertEqual(exe, os.path.realpath(self.fx.claude_bin))

    def test_listing_descriptions_and_version(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        d = sources.listing_descriptions(t)
        self.assertEqual(d["simplify"], F.BUNDLED["simplify"])
        self.assertEqual(d["superpowers:brainstorming"], F.DESCRIPTIONS["brainstorming"])
        self.assertEqual(sources.transcript_version(t), F.CC_VERSION)
        p = os.path.join(self.fx.root, "t.jsonl")
        F._write_jsonl(p, [{"type": "attachment", "version": "2.1.330", "attachment": {
            "type": "skill_listing", "isInitial": True, "names": ["a", "b:c"],
            "content": "- a\n- b:c: Plugin: colon in text"}}])
        self.assertEqual(sources.listing_descriptions(p), {"b:c": "Plugin: colon in text"})
        self.assertEqual(sources.transcript_version(p), "2.1.330")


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


# bundled skills in the 2.1.339 layout, nearest installed version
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
        old = "%s|%d|%d" % (exe, st.st_size, st.st_mtime_ns)   # pre-schema stamp
        path = self.fx.path(".cache", "cck", "bundled",
                            hashlib.sha1(old.encode()).hexdigest() + ".json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        key = sources._entry_key("simplify", F.BUNDLED["simplify"])
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"stamp": old, "results": {key: None}}, f)
        got = sources.bundled_evidence(exe, {"simplify": F.BUNDLED["simplify"]})
        self.assertEqual(got, {"simplify": "desc"})


# a damaged bundled cache does not crash cck
class BrokenCacheTest(Base):
    def test_list_value_in_cache(self):
        stamp = sources._bundled_stamp(self.exe, os.stat(self.exe))
        path = self.fx.path(".cache", "cck", "bundled",
                            hashlib.sha1(stamp.encode()).hexdigest() + ".json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        key = sources._entry_key("simplify", F.BUNDLED["simplify"])
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"stamp": stamp, "results": {key: ["bad"], "simplify\t": {"a": 1},
                                                   "loop\tx": "desc"}}, f)
        # The bad value is dropped and the name scanned again; the
        # well-formed entry is trusted as cached.
        self.assertEqual(sources.bundled_evidence(self.exe, {"simplify": F.BUNDLED["simplify"],
                                                             "loop": "x"}),
                         {"simplify": "desc", "loop": "desc"})
        e = resolve.explain("simplify", self.server)
        self.assertEqual(e.kind, "skill")
        self.assertIn("bundled with Claude Code", e.summary)


DATAVIZ = ("Use this skill whenever you are about to create ANY chart, graph "
           "— in ANY output medium.")


SIMPLIFY = "Review the changed code for reuse — quality only."


# 2.1.339 stores strings with a non-Latin-1 character as UTF-16LE
class Utf16DescriptionTest(BundledBase):
    def setUp(self):
        super().setUp()
        self.install({"2.1.339": exe_bytes(
            b"other" + DATAVIZ.encode("utf-16-le") + b"\x00\x00" +           # alone
            "simplify".encode("utf-16-le") + SIMPLIFY.encode("utf-16-le") +  # adjacent
            "tiny".encode("utf-16-le") + "Do a tiny — thing.".encode("utf-16-le"))})
        self.changed()
        self.exe = self.vdir("2.1.339")

    def test_utf16_forms_found(self):
        got = sources.bundled_evidence(self.exe, {
            "dataviz": DATAVIZ, "simplify": SIMPLIFY,
            "tiny": "Do a tiny — thing.",       # short prefix, adjacent
            "absent": "Nothing like this is in the executable at all."})
        self.assertEqual(got, {"dataviz": "desc", "simplify": "desc", "tiny": "desc",
                               "absent": None})
        # Not stored as UTF-8 at all: only the UTF-16LE forms can match.
        with open(self.exe, "rb") as f:
            self.assertNotIn(DATAVIZ[:48].encode("utf-8"), f.read())

    def test_schema_bumped(self):
        self.assertGreaterEqual(sources.BUNDLED_SCHEMA, 3)


def _needles(entries):
    """The needle -> kind table _scan builds (kept in step with it)."""
    needles = {}
    for name, desc in entries.items():
        for q in ('"', "'", "`"):
            needles[(q + name + q).encode()] = ("name", name)
        d = (desc or "").strip()
        if len(d) >= 16:
            prefix = d[:sources.DESC_PREFIX]
            for form in sources._js_forms(prefix):
                needles[form] = ("desc", name)
                needles[name.encode() + form] = ("adjacent", name)
            wide = prefix.encode("utf-16-le")
            needles[wide] = ("desc", name)
            needles[name.encode("utf-16-le") + wide] = ("adjacent", name)
    return needles


def _reference(data, entries):
    """What _scan must report: every needle that occurs anywhere, graded."""
    found = {n: set() for n in entries}
    for k, (kind, name) in _needles(entries).items():
        if k in data:
            found[name].add(kind)
    out = {}
    for n, k in found.items():
        long_desc = len((entries[n] or "").strip()[:sources.DESC_PREFIX]) >= sources.DESC_ALONE_MIN
        if "adjacent" in k or {"desc", "name"} <= k or ("desc" in k and long_desc):
            out[n] = "desc"
        else:
            out[n] = "name" if k else None
    return out


def _filler(rng, size):
    """Bytes that look like a minified JS bundle mixed with binary noise."""
    words = [b"function", b"return", b"const", b"this", b"null", b"\"use strict\"",
             b"e.length", b"(t,n)=>", b"{a:1}", b"\x00\x00\x00", b"\xff\xfe", b"skill",
             b"review", b"code", b"the ", b"name", b"-", b"'", b"`"]
    out, n = [], 0
    while n < size:
        w = rng.choice(words)
        out.append(w)
        n += len(w)
    return b"".join(out)[:size]


# the executable search must be fast and give the same answers
class FastScanTest(unittest.TestCase):
    ENTRIES = {
        "simplify": "Review the changed code for reuse, simplification, efficiency.",
        "code-review": "Review a pull request for bugs and regressions.",
        "loop": "Run a prompt or slash command on a recurring interval",
        "init": "Initialize a new CLAUDE.md file with codebase documentation",
        "dash": "Uses an em dash — so it is stored as UTF-16LE in new builds",
        "quote": "It's a description with a 'quote' in it for escapes",
        "short": "too short",
        "absent": "This description is nowhere in the executable at all.",
        "x": "",
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def exe(self, data):
        p = os.path.join(self.tmp, "claude-%d" % len(os.listdir(self.tmp)))
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_matches_reference_on_random_layouts(self):
        rng = random.Random(8)
        needles = sorted(_needles(self.ENTRIES))
        for _ in range(25):
            parts = [_filler(rng, rng.randrange(0, 400))]
            for k in rng.sample(needles, rng.randrange(0, 8)):
                # Cut some needles short, glue others together (overlaps).
                parts.append(k[:rng.randrange(1, len(k) + 1)] if rng.random() < 0.3 else k)
                parts.append(_filler(rng, rng.randrange(0, 40)))
            data = b"".join(parts)
            self.assertEqual(sources._scan(self.exe(data), self.ENTRIES),
                             _reference(data, self.ENTRIES), data[:200])

    def test_needle_at_file_start_and_end(self):
        k = b'simplifyReview the changed code for reuse, simplification, efficiency.'
        for data in (k, b"zz" + k, k + b"zz", b'"loop"', b"x'init'"):
            self.assertEqual(sources._scan(self.exe(data), self.ENTRIES),
                             _reference(data, self.ENTRIES), data)
        # A needle whose anchor byte sits before offset 0 must not wrap around.
        self.assertIsNone(sources._scan(self.exe(b"oop\""), {"loop": ""})["loop"])

    def test_overlapping_needles_are_all_seen(self):
        # The quoted name ends inside the description: a non-overlapping
        # scan could consume one and miss the other.
        d = "loop\" runs a prompt on a recurring interval forever"
        data = b'xx"loop" runs a prompt on a recurring interval forever'
        self.assertEqual(sources._scan(self.exe(data), {"loop": d}), {"loop": "desc"})

    def test_utf16_needles_are_not_anchored_on_nul(self):
        _, groups = sources._anchored(_needles(self.ENTRIES))
        self.assertNotIn(0, groups)
        # Common letters and spaces make poor anchors; none is used here.
        for b in b"et oa":
            self.assertNotIn(b, groups)

    def test_much_faster_than_one_alternation(self):
        rng = random.Random(1)
        data = _filler(rng, 6 * 1024 * 1024)
        exe = self.exe(data)
        needles = _needles(self.ENTRIES)
        slow = re.compile(b"|".join(re.escape(k) for k in sorted(needles, key=len,
                                                                   reverse=True)))
        t0 = time.perf_counter()
        with open(exe, "rb") as fh:
            for _ in slow.finditer(fh.read()):
                pass
        t_old = time.perf_counter() - t0
        t0 = time.perf_counter()
        sources._scan(exe, self.ENTRIES)
        t_new = time.perf_counter() - t0
        self.assertLess(t_new * 2, t_old, (t_new, t_old))   # about 5x here


class ChunkedScanTest(Base):
    def test_same_result_across_chunk_boundaries(self):
        exe = os.path.join(self.fx.root, "exe-chunks")
        body = (b"x" * 37 + b'"alpha"' + b"y" * 11 + b"Does the alpha thing well." +
                b"z" * 5 + b"beta" + b"Beta does something else." + b"q" * 23 +
                "wide one: café for all".encode("utf-16-le") + b"w" * 3)
        with open(exe, "wb") as f:
            f.write(body * 7)
        pairs = [("alpha", "Does the alpha thing well."),
                 ("beta", "Beta does something else."),
                 ("gamma", "Gamma is not in the file at all."),
                 ("wide", "wide one: café for all")]
        whole = sources._scan_pairs(exe, pairs)
        self.assertEqual(whole[pairs[0]], "desc")
        self.assertIsNone(whole[pairs[2]])
        for chunk in (1, 2, 3, 5, 8, 13, 64):
            with mock.patch.object(sources, "SCAN_CHUNK", chunk):
                self.assertEqual(sources._scan_pairs(exe, pairs), whole, chunk)


class PrefetchBundledTest(Base):
    def test_prefetch_scans_once_and_gives_the_same_groups(self):
        calls = []
        real = sources._scan_pairs

        def counting(exe, pairs):
            calls.append(exe)
            time.sleep(0.2)   # let the real call arrive while this one runs
            return real(exe, pairs)
        sources._scan_pairs = counting
        self.addCleanup(setattr, sources, "_scan_pairs", real)
        warm = resolve.prefetch_bundled()
        self.assertIsInstance(warm, threading.Thread)
        states = resolve.plugin_states(self.home, with_tokens=False)
        groups = resolve.extra_skill_groups(states, self.home)   # may race the thread
        warm.join()
        self.assertEqual(len(calls), len(set(calls)))   # each executable scanned once
        sources.reset_memo()
        sources._scan_pairs = real
        self.assertEqual(resolve.to_json(groups),
                         resolve.to_json(resolve.extra_skill_groups(states, self.home)))
        self.assertTrue(groups[-1])   # the fixture has bundled skills

    def test_cli_overview_text_unchanged_by_prefetch(self):
        _, text = run(["overview", "--dir", self.home])
        self.assertIn("bundled skills", text)


# one executable scan for every (name, description) pair
class OneScanPerExecutableTest(Base):
    def count(self):
        calls = []
        real = sources._scan_pairs

        def wrapped(exe, pairs):
            calls.append((exe, sorted(pairs)))
            return real(exe, pairs)
        sources._scan_pairs = wrapped
        self.addCleanup(setattr, sources, "_scan_pairs", real)
        return calls

    def setUp(self):
        super().setUp()
        # A second directory whose newest transcript gives "simplify" another
        # description (same executable version).
        self.other = os.path.join(self.home, "other")
        os.makedirs(self.other)
        sid = "e" * 8 + "-0000-4000-8000-000000000051"
        rec = F._skill_listing(["simplify"], True, self.other, sid, 1)
        rec["attachment"]["content"] = "- simplify: A different simplify description text"
        F._write_jsonl(self.fx.transcript(self.other, sid), [rec])
        self.changed()

    def test_bundled_skills_scan_once(self):
        calls = self.count()
        resolve._bundled_skills(set())
        exes = [c[0] for c in calls]
        self.assertEqual(len(exes), len(set(exes)), calls)
        descs = {d for _, pairs in calls for n, d in pairs if n == "simplify"}
        self.assertEqual(len(descs), 2, calls)   # both pairs in the one scan

    def test_explain_scan_once(self):
        calls = self.count()
        resolve._bundled_for_explain("simplify", self.other)
        exes = [c[0] for c in calls]
        self.assertEqual(len(exes), len(set(exes)), calls)

    def test_session_details_scan_once(self):
        self.edit_data(lambda d: d["agents"].append({
            "id": "eeeeeeee", "cwd": self.other, "kind": "background",
            "sessionId": "e" * 8 + "-0000-4000-8000-000000000051", "name": "other",
            "state": "idle"}))
        calls = self.count()
        resolve.session_details()
        exes = [c[0] for c in calls]
        self.assertEqual(len(exes), len(set(exes)), calls)

    def test_batch_api(self):
        exe = self.exe
        got = sources.bundled_evidence_pairs(exe, [
            ("simplify", F.BUNDLED["simplify"]), ("simplify", "Unrelated text here, not in it")])
        self.assertEqual(sorted(got.values(), key=str), ["desc", "name"])


class BundledSessionTest(Base):
    def test_one_scan_per_executable(self):
        calls = self.count_scans()
        details = resolve.session_details()
        self.assertEqual(len(calls), 1)   # union of both sessions' names
        self.assertIn("simplify", calls[0])
        self.assertNotIn("vercel-react-best-practices", calls[0])  # user skill: known
        for d in details:
            self.assertIn("simplify", d.bundled)

    def test_name_only_evidence_is_probably(self):
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [
            F._skill_listing(["init", "loop"], True, self.home, F.SID_HOME, 1)])
        self.changed()
        d = self.detail(F.SID_HOME)
        self.assertEqual(d.bundled["init"].evidence, M.EVIDENCE_NAME)
        self.assertEqual(d.bundled["loop"].evidence, M.EVIDENCE_DESC)
        rows = {r["name"]: r for r in tui.session_rows(d, 80, {"group:bundled": True})
                if r["kind"] == "sskill"}
        self.assertIn("probably bundled with Claude Code " + F.CC_VERSION,
                      rows["init"]["reason"])
        self.assertIn("bundled", rows["loop"]["text"])
        self.assertIn("bundled with Claude Code " + F.CC_VERSION, rows["loop"]["reason"])

    def test_unknown_name_stays_question_mark(self):
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [
            F._skill_listing(["mystery-skill"], True, self.home, F.SID_HOME, 1)])
        self.changed()
        os.environ["FAKE_CLAUDE_MODE"] = ""   # builtin details known -> "?" possible
        d = self.detail(F.SID_HOME)
        self.assertNotIn("mystery-skill", d.bundled)

    def test_bundled_override_on_and_off(self):
        d = self.detail(F.SID_BG)   # project "off" for simplify on the server
        diffs = {x.name: x for x in d.diffs}
        self.assertEqual((diffs["simplify"].kind, diffs["simplify"].src), ("-", "project"))
        local = os.path.join(self.server, ".claude", "settings.local.json")
        with open(local, encoding="utf-8") as f:
            data = json.load(f)
        data["skillOverrides"]["simplify"] = "on"   # local "on" beats project "off"
        with open(local, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        self.assertNotIn("simplify", {x.name for x in self.detail(F.SID_BG).diffs})


# the session version ignores stray records of other processes
class SessionVersionTest(Base):
    def test_trailing_system_record_is_skipped(self):
        t = self.fx.transcript(self.server, F.SID_BG)
        with open(t, "a", encoding="utf-8") as f:
            f.write("\n" + json.dumps({"type": "system", "subtype": "informational",
                                       "content": "Remote Control not started here",
                                       "version": "2.1.330"}) + "\n")
        self.changed()
        self.assertEqual(sources.transcript_version(t), F.CC_VERSION)
        d = self.detail(F.SID_BG)
        self.assertEqual(d.session.version, F.CC_VERSION)
        self.assertEqual(d.bundled["simplify"].version, F.CC_VERSION)
        self.assertIsNone(d.bundled["simplify"].session_version)

    def test_only_system_records_is_unknown(self):
        p = os.path.join(self.fx.root, "s.jsonl")
        F._write_jsonl(p, [{"type": "system", "version": "2.1.330"}])
        self.assertIs(sources.transcript_version(p), M.UNKNOWN)

    def test_fallback_executable_is_named(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        recs = [F._skill_listing(F.LOADED[F.SID_HOME], True, self.home, F.SID_HOME, 1)]
        recs[0]["version"] = "2.1.317"   # not on disk
        F._write_jsonl(t, recs)
        os.remove(self.fx.path(".claude", "sessions", "4242.json"))
        self.changed()
        real = sources.claude_executable

        def fallback(version=None):
            exe, ver = real(version)
            return (self.exe, "2.1.337") if version == "2.1.317" else (exe, ver)
        with mock.patch.object(sources, "claude_executable", fallback):
            d = self.detail(F.SID_HOME)
        b = d.bundled["simplify"]
        self.assertEqual((b.version, b.session_version), ("2.1.337", "2.1.317"))
        text = resolve.bundled_text(b)
        self.assertIn("checked against 2.1.337; session ran 2.1.317", text)
        self.assertIn("checked against 2.1.330; session ran 2.1.317; only its name",
                      resolve.bundled_text(M.Bundled("x", M.EVIDENCE_NAME, "2.1.330",
                                                     session_version="2.1.317")))
        self.assertEqual(resolve.bundled_text(M.Bundled("x", M.EVIDENCE_DESC, "2.1.337")),
                         "bundled with Claude Code 2.1.337")


# explain must not call a common word a bundled skill
class ExplainBundledTest(Base):
    def test_word_in_executable_but_never_listed_is_not_bundled(self):
        self.add_to_exe(b'x("foo");y="foo";')
        self.changed()
        for d in (self.home, self.server, self.runner):
            e = resolve.explain("foo", d)
            self.assertEqual(e.kind, "unknown", d)
            self.assertIn(NOT_FOUND, e.summary)
        e = resolve.explain("init", self.home)   # '"init"' is in the fake exe
        self.assertEqual(e.kind, "unknown")
        self.assertIn(NOT_FOUND, e.summary)

    def test_listed_name_is_bundled(self):
        self.add_to_exe(b'x("foo");')
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [
            F._skill_listing(["foo", "simplify"], True, self.home, F.SID_HOME, 1)])
        self.changed()
        e = resolve.explain("foo", self.home)
        self.assertEqual((e.kind, e.decided_by), ("skill", "bundled"))
        self.assertIn("probably bundled with Claude Code " + F.CC_VERSION, e.summary)

    def test_listed_in_another_directory_with_same_version(self):
        # runner's newest transcript does not list simplify; the server
        # session (same Claude Code version) does.
        F._write_jsonl(self.fx.transcript(self.runner, "r" * 8 + "-0000-4000-8000-000000000009"),
                       [F._skill_listing(["superpowers:brainstorming"], True, self.runner,
                                         "r", 1)])
        self.changed()
        e = resolve.explain("simplify", self.runner)
        self.assertEqual(e.kind, "skill")
        self.assertIn("bundled with Claude Code " + F.CC_VERSION, e.summary)
        self.assertNotIn("probably", e.summary)   # description from that listing

    def test_plugin_name_also_bundled(self):
        self.add_to_exe(b'x({name:"superpowers"});')
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [
            F._skill_listing(["superpowers", "superpowers:brainstorming"], True,
                             self.home, F.SID_HOME, 1)])
        self.changed()
        e = resolve.explain("superpowers", self.home)
        self.assertEqual(e.kind, "plugin")
        self.assertIn("Also: bundled skill superpowers (probably bundled", e.summary)
        e = resolve.explain(F.SUPERPOWERS, self.home)   # full id: no extra check
        self.assertNotIn("Also:", e.summary)


# bundled skills are searchable
class SearchBundledTest(Base):
    def test_search_finds_bundled(self):
        hits = resolve.search("simpl", self.server)
        groups = [h for h in hits if h.state is None]
        self.assertEqual([s.name for h in groups for s in h.skills], ["simplify"])
        self.assertEqual(groups[0].skills[0].source, M.LAYER_BUNDLED)
        _, text = run(["search", "simpl", "--dir", self.server])
        self.assertIn("(bundled skills)", text)
        self.assertIn("simplify", text)

    def test_unlisted_word_not_bundled_and_empty_text(self):
        _, text = run(["search", "loop", "--dir", self.server])
        self.assertIn("no plugin or skill matches 'loop'", text)
        self.assertIn("bundled skills are searched only if a recent session loaded them",
                      text)


OTHER_VERSION = "2.1.400"


def _versioned(records, version):
    for r in records:
        r["version"] = version
    return records


# overview, search and explain agree on bundled skills
class BundledAgreementTest(Base):
    def setUp(self):
        super().setUp()
        # A second Claude Code version whose executable has artifact-design,
        # loaded only by a session in another directory on that version.
        exe = self.fx.path(".local", "share", "claude", "versions", OTHER_VERSION)
        with open(exe, "wb") as f:
            f.write(b"\x7fELF" + b'Xu({name:"artifact-design",description:"Design '
                    b'artifacts well."});')
        self.other = os.path.join(self.home, "other-project")
        os.makedirs(self.other)
        sid = "a" * 8 + "-0000-4000-8000-000000000031"
        F._write_jsonl(self.fx.transcript(self.other, sid), _versioned(
            [F._skill_listing(["artifact-design"], True, self.other, sid, 1)],
            OTHER_VERSION))
        self.changed()

    def test_all_three_agree(self):
        for d in (self.server, self.runner, self.home):
            names = [s.name for s in resolve.extra_skill_groups(None, d)[-1]]
            self.assertIn("artifact-design", names, d)
            hits = resolve.search("artifact-design", d)
            self.assertEqual([s.name for h in hits for s in h.skills], ["artifact-design"])
            ex = resolve.explain("artifact-design", d)
            self.assertEqual((ex.kind, ex.decided_by), ("skill", "bundled"), ex.summary)
            self.assertNotIn(NOT_FOUND, ex.summary)
            self.assertIn("bundled with Claude Code " + OTHER_VERSION, ex.summary)

    def test_session_ran_caveat_kept(self):
        # The other session's own executable is gone: the PATH / newest one
        # is searched and the caveat names both versions.
        os.remove(self.fx.path(".local", "share", "claude", "versions", OTHER_VERSION))
        F._write_jsonl(self.fx.transcript(self.other, "b" * 8 + "-0000-4000-8000-000000000032"),
                       _versioned([F._skill_listing(["simplify"], True, self.other, "b", 1)],
                                  OTHER_VERSION))
        self.changed()
        ex = resolve.explain("simplify", self.runner)
        self.assertEqual(ex.kind, "skill")
        # simplify is also in the server's own 2.1.337 session: no caveat there.
        self.assertNotIn("session ran", resolve.explain("simplify", self.server).summary)

    def test_never_listed_name_still_unknown(self):
        ex = resolve.explain("design", self.server)   # a word, never listed
        self.assertEqual(ex.kind, "unknown")


class BundledSeenElsewhereTest(Base):
    def test_groups_mark_names_not_loaded_here(self):
        # runner has no transcript: every bundled name was seen elsewhere.
        bundled = resolve.extra_skill_groups(None, self.runner)[-1]
        simplify = [s for s in bundled if s.name == "simplify"][0]
        self.assertEqual(simplify.seen_in["version"], F.CC_VERSION)
        self.assertIn(simplify.seen_in["dir"], (self.home, self.server))
        # server's newest transcript loaded simplify: no mark there.
        bundled = resolve.extra_skill_groups(None, self.server)[-1]
        self.assertIsNone([s for s in bundled if s.name == "simplify"][0].seen_in)
        # Without a directory nothing is marked.
        bundled = resolve.extra_skill_groups()[-1]
        self.assertEqual({s.seen_in for s in bundled}, {None})

    def test_cli_and_explain(self):
        _, text = run(["overview", "--dir", self.runner])
        self.assertIn("simplify (seen in %s, ~" % F.CC_VERSION, text)
        _, text = run(["search", "simplify", "--dir", self.runner])
        self.assertIn("(seen in %s, ~" % F.CC_VERSION, text)
        # runner has no transcript: no session ran there, so none "did not load" it
        ex = resolve.explain("simplify", self.runner)
        self.assertIn("No session has run in this directory yet; it was seen in %s, ~"
                      % F.CC_VERSION, ex.summary)
        self.assertNotIn("did not load", ex.summary)
        ex = resolve.explain("simplify", self.server)
        self.assertNotIn("seen in", ex.summary)

    def test_wording_follows_the_reason(self):
        t = self.fx.transcript(self.runner, "r1")
        os.makedirs(os.path.dirname(t), exist_ok=True)
        # a readable listing without simplify
        F._write_jsonl(t, [F._skill_listing(["other-skill"], True, self.runner, "r1", 1)])
        self.changed()
        bundled = resolve.extra_skill_groups(None, self.runner)[-1]
        s = [x for x in bundled if x.name == "simplify"][0]
        self.assertEqual(s.seen_in["why"], resolve.SEEN_NOT_LOADED)
        ex = resolve.explain("simplify", self.runner)
        self.assertIn("The newest session in this directory did not load it; it was seen "
                      "in %s, ~" % F.CC_VERSION, ex.summary)
        # a transcript whose skill listing cannot be read
        F._write_jsonl(t, [{"type": "user", "cwd": self.runner}])
        self.changed()
        self.assertIs(sources.loaded_skills(t), M.UNKNOWN)
        s = [x for x in resolve.extra_skill_groups(None, self.runner)[-1]
             if x.name == "simplify"][0]
        self.assertEqual(s.seen_in["why"], resolve.SEEN_UNREADABLE)
        self.assertIn("Whether the newest session here loaded it is unknown; it was seen in",
                      resolve.explain("simplify", self.runner).summary)
        # the TUI explain overlay uses the same sentence
        self.assertIn(resolve.seen_sentence(s.seen_in), tui.skill_status_text(s))

    def test_tui_row_and_description(self):
        bundled = resolve.extra_skill_groups(None, self.runner)[-1]
        s = [x for x in bundled if x.name == "simplify"][0]
        self.assertIn("seen in %s" % F.CC_VERSION, tui.skill_row_text(s, 100))
        app = tui.App(self.runner)
        select_item(app, "project", lambda it: it["project"].path == self.runner)
        goto(app, "Skills", "Bundled with Claude Code", "simplify", width=100)
        # the bottom panel's key point; e says it in full
        self.assertIn("seen in %s" % F.CC_VERSION, app.detail_text(400))
        text = explained(app)
        sentence = "No session has run in this directory yet; it was seen in %s" % (
            F.CC_VERSION)
        # once: the status line leaves out what the explain summary says
        self.assertEqual(text.count(sentence), 1, text)
        self.assertEqual(text.count("used 1x"), 1, text)
        self.assertNotIn("Used 1x", text)


# disableBundledSkills
class DisableBundledTest(Base):
    def setUp(self):
        super().setUp()
        F._write(os.path.join(self.runner, ".claude", "settings.local.json"),
                 json.dumps({"disableBundledSkills": True}))
        self.changed()

    def test_groups_and_overview(self):
        bundled = resolve.extra_skill_groups(None, self.runner)[-1]
        self.assertTrue(bundled)
        self.assertEqual({s.off_by for s in bundled}, {M.LAYER_LOCAL})
        _, text = run(["overview", "--dir", self.runner])
        self.assertIn("simplify (off: disableBundledSkills in local)", text)
        # Another directory without the setting is not affected.
        self.assertEqual({s.off_by for s in resolve.extra_skill_groups(None, self.server)[-1]},
                         {None})
        row = tui._skill_row(bundled[0], 100, None)
        self.assertIn("disableBundledSkills", row["text"])
        self.assertIn("local", row["text"])
        self.assertIn("locl", tui._skill_row(bundled[0], 40, None)["text"])   # narrow

    def test_explain(self):
        ex = resolve.explain("simplify", self.runner)
        self.assertEqual((ex.effective, ex.decided_by), (False, M.LAYER_LOCAL), ex.summary)
        self.assertIn("disableBundledSkills", ex.summary)
        self.assertIn(resolve.BUNDLED_OFF_NOTE, ex.summary)
        self.assertIn("CLAUDE_CODE_DISABLE_BUNDLED_SKILLS", ex.summary)
        rows = [r for r in ex.layers if r.key == "disableBundledSkills"]
        self.assertEqual([r.layer for r in rows if r.decides], [M.LAYER_LOCAL])
        # Not set (local file removed): bundled skill on, env-var caveat
        # still given.
        os.remove(os.path.join(self.runner, ".claude", "settings.local.json"))
        self.changed()
        ex = resolve.explain("simplify", self.runner)
        self.assertEqual((ex.kind, ex.effective, ex.decided_by),
                         ("skill", True, M.LAYER_BUNDLED), ex.summary)
        self.assertIn("CLAUDE_CODE_DISABLE_BUNDLED_SKILLS", ex.summary)
        self.assertNotIn(resolve.BUNDLED_OFF_NOTE, ex.summary)

    def test_later_layer_wins(self):
        self.write_settings(self.fx.path(".claude", "settings.json"),
                            disableBundledSkills=True)
        self.write_settings(os.path.join(self.runner, ".claude", "settings.local.json"),
                            disableBundledSkills=False)
        self.changed()
        ex = resolve.explain("simplify", self.runner)
        self.assertTrue(ex.effective, ex.summary)
        # User true applies where no later layer sets it and no skillOverrides
        # entry hides the skill: runner without its local file.
        os.remove(os.path.join(self.runner, ".claude", "settings.local.json"))
        self.changed()
        ex = resolve.explain("simplify", self.runner)
        self.assertEqual((ex.effective, ex.decided_by), (False, M.LAYER_USER), ex.summary)
        self.assertIn("disableBundledSkills: true in user settings", ex.summary)

    def test_session_diff(self):
        layers = sources.read_settings_layers(self.runner)
        exp = M.ExpectedSkills(cwd=self.runner)
        b = M.Bundled(name="loop", evidence=M.EVIDENCE_DESC, version=F.CC_VERSION)
        out = resolve._diffs(["loop"], exp, [], layers, False, {"loop": b})
        self.assertEqual([(d.name, d.kind, d.src) for d in out],
                         [("loop", M.DIFF_REMOVE, M.LAYER_LOCAL)])
        self.assertIn("disableBundledSkills", out[0].reason)


# a non-boolean disableBundledSkills is unknown, not "on"
class NonBooleanDisableBundledTest(Base):
    def setUp(self):
        super().setUp()
        F._write(os.path.join(self.runner, ".claude", "settings.local.json"),
                 json.dumps({"disableBundledSkills": "yes"}))
        self.changed()

    def test_explain_is_unknown(self):
        ex = resolve.explain("simplify", self.runner)
        self.assertEqual(ex.kind, "skill", ex.summary)
        self.assertIs(ex.effective, M.UNKNOWN, ex.summary)
        self.assertIs(ex.decided_by, M.UNKNOWN, ex.summary)
        self.assertIn(resolve.BUNDLED_OFF_UNKNOWN, ex.summary)
        rows = {r.layer: r for r in ex.layers if r.key == "disableBundledSkills"}
        self.assertIs(rows[M.LAYER_LOCAL].value, M.UNKNOWN)

    def test_groups_cli_and_tui(self):
        bundled = resolve.extra_skill_groups(None, self.runner)[-1]
        self.assertTrue(bundled)
        self.assertEqual({s.off_by for s in bundled}, {M.UNKNOWN})
        _, text = run(["overview", "--dir", self.runner])
        self.assertIn("simplify (disableBundledSkills unknown)", text)
        row = tui._skill_row(bundled[0], 100, None)
        self.assertIn("unk (disableBundledSkills)", row["text"])
        app = tui.App(self.runner)
        select_item(app, "project", lambda it: it["project"].path == self.runner)
        row = goto(app, "Skills", "Bundled with Claude Code", "simplify", width=100)
        self.assertIn("load state unknown", row["text"])
        self.assertNotIn("unk ", row["text"])
        # The status is in the row and in e (explain); the bar says what it does.
        self.assertNotIn("Unknown:", app.detail_text(200))
        text = explained(app)
        self.assertIn("disableBundledSkills is unknown (a settings file could not be read",
                      text)
        self.assertIn("so whether it loads here is unknown", text)

    def test_session_diff_not_compared(self):
        layers = sources.read_settings_layers(self.runner)
        exp = M.ExpectedSkills(cwd=self.runner)
        b = M.Bundled(name="loop", evidence=M.EVIDENCE_DESC, version=F.CC_VERSION)
        skipped = []
        out = resolve._diffs(["loop"], exp, [], layers, False, {"loop": b}, skipped)
        self.assertEqual(out, [])
        self.assertEqual([x.name for x in skipped], ["loop"])
        self.assertIn(resolve.BUNDLED_OFF_UNKNOWN, skipped[0].reason)
        d = M.SessionDetail(session=M.Session(session_id="x", short_id="x", cwd=""),
                            not_compared=skipped)
        self.assertIn("1 bundled skill not compared (disableBundledSkills unknown)",
                      tui.not_compared_text(d, F.CC_VERSION))

    def test_one_layer_reader(self):
        layers = sources.read_settings_layers(self.runner)
        self.assertIs(resolve._bundled_off_value(layers[M.LAYER_LOCAL]), M.UNKNOWN)
        self.assertEqual(resolve._bundled_off(layers, False), (M.UNKNOWN, M.UNKNOWN))


if __name__ == "__main__":
    unittest.main()
