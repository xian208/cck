"""Tests for bundled-skill attribution, latest versions from local
marketplace copies, observed skillOverrides rules and concurrent
"plugin details" calls. Real cck modules against the fake HOME."""

import datetime
import io
import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        sources.reset_memo()
        self.ctx = F.fake_env()
        self.fx = self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)
        self.addCleanup(sources.reset_memo)
        self.home = self.fx.home
        self.server = self.fx.projects["server"]
        self.exe = self.fx.path(".local", "share", "claude", "versions", F.CC_VERSION)
        self.before = self.fx.snapshot()

    def tearDown(self):
        self.assertEqual(self.before, self.fx.snapshot())   # read-only

    def detail(self, sid):
        for d in resolve.session_details():
            if d.session.session_id == sid:
                return d
        self.fail(sid)

    def count_scans(self):
        calls = []
        real = sources._scan_pairs

        def wrapped(exe, pairs):
            calls.append(sorted(n for n, _ in pairs))
            return real(exe, pairs)
        sources._scan_pairs = wrapped
        self.addCleanup(setattr, sources, "_scan_pairs", real)
        return calls


# ---------------------------------------------------------------- bundled skills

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
        self.before = self.fx.snapshot()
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
        self.before = self.fx.snapshot()
        sources.reset_memo()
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
        self.before = self.fx.snapshot()
        d = self.detail(F.SID_HOME)
        self.assertEqual(d.bundled["init"].evidence, M.EVIDENCE_NAME)
        self.assertEqual(d.bundled["loop"].evidence, M.EVIDENCE_DESC)
        rows = {r["name"]: r for r in tui.session_rows(d, 80) if r["kind"] == "sskill"}
        self.assertIn("probably bundled with Claude Code " + F.CC_VERSION,
                      rows["init"]["reason"])
        self.assertIn("bndl", rows["loop"]["text"])
        self.assertIn("bundled with Claude Code " + F.CC_VERSION, rows["loop"]["reason"])

    def test_unknown_name_stays_question_mark(self):
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [
            F._skill_listing(["mystery-skill"], True, self.home, F.SID_HOME, 1)])
        self.before = self.fx.snapshot()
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
        self.before = self.fx.snapshot()
        self.assertNotIn("simplify", {x.name for x in self.detail(F.SID_BG).diffs})


# ---------------------------------------------------------------- latest versions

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
        out = io.StringIO()
        cli.main(["overview", "--dir", self.server, "--json"], out=out)
        ov = {s["plugin"]["id"]: s["plugin"] for s in json.loads(out.getvalue())["states"]}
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
        self.assertIn("*=upd", tui.LEGEND_PLUGINS_SHORT)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_PLUGINS_SHORT), 77)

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
        self.before = self.fx.snapshot()
        sources.reset_memo()
        self.assertEqual(sources.marketplaces()[F.GIT_MKT].commit, loose)

    def test_missing_files_unknown(self):
        os.remove(self.fx.path(".claude", "plugins", "known_marketplaces.json"))
        self.before = self.fx.snapshot()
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


# ---------------------------------------------------------------- overrides

class OverrideNotesTest(Base):
    def write_user(self, overrides):
        path = self.fx.path(".claude", "settings.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["skillOverrides"] = overrides
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.before = self.fx.snapshot()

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
        # caveat (round 3); with an entry it does (test_round3).
        ex = resolve.explain("learning-kit:hint-ladder", self.server)
        self.assertNotIn("not tested", ex.summary)

    def test_skill_row_shows_ignored(self):
        st = {s.plugin.id: s for s in resolve.plugin_states(self.server)}[F.SUPERPOWERS]
        wp = {s.name: s for s in st.skills}["superpowers:writing-plans"]
        self.assertEqual(wp.override_ignored, "off")
        self.assertIn("(ignored off)", tui.skill_row_text(wp, 77, "user"))


# ---------------------------------------------------------------- concurrency

class ConcurrentDetailsTest(Base):
    def test_details_run_in_parallel(self):
        os.environ["FAKE_CLAUDE_DETAILS_DELAY"] = "0.6"
        t = time.monotonic()
        ov = resolve.overview(self.server)
        elapsed = time.monotonic() - t
        calls = [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "details"]]
        self.assertGreaterEqual(len(calls), 8)      # 5 marketplace + synced + 3 builtin
        # Serial would take >= 8 * 0.6 s; probe + one parallel wave ~ 1.2 s.
        self.assertLess(elapsed, 3.5)
        tokens = {st.plugin.id: st.tokens for st in ov.states}
        self.assertEqual(tokens[F.SUPERPOWERS], 848)
        self.assertEqual(tokens[F.LEARNING_KIT], 1122)

    def test_prefetch_skips_cached(self):
        resolve.overview(self.server)
        n = len(self.fx.argv_calls())
        sources.reset_memo()          # disk cache still there
        resolve.overview(self.server)
        details = [c for c in self.fx.argv_calls()[n:]
                   if c["argv"][:2] == ["plugin", "details"]]
        # Only the builtin plugins (no cached details text, fake claude fails) retry.
        self.assertTrue(all(c["argv"][2].startswith("cc-plugin-") for c in details), details)


if __name__ == "__main__":
    unittest.main()
