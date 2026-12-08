"""Regression tests for the round 1 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import io
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402

NOT_FOUND = "No installed plugin, skill file, command file or bundled skill named"


def run(argv):
    out = io.StringIO()
    code = cli.main(argv, out=out)
    return code, out.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        sources.reset_memo()
        self.ctx = F.fake_env()
        self.fx = self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)
        self.addCleanup(sources.reset_memo)
        self.home = self.fx.home
        self.server = self.fx.projects["server"]
        self.runner = self.fx.projects["runner"]
        self.exe = self.fx.path(".local", "share", "claude", "versions", F.CC_VERSION)
        self.before = self.fx.snapshot()

    def tearDown(self):
        self.assertEqual(self.before, self.fx.snapshot())   # read-only

    def changed(self):
        """Call after the test itself changed the fake HOME."""
        sources.reset_memo()
        self.before = self.fx.snapshot()

    def add_to_exe(self, data):
        with open(self.exe, "ab") as f:
            f.write(data)

    def write_settings(self, path, **keys):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.update(keys)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def detail(self, sid):
        for d in resolve.session_details():
            if d.session.session_id == sid:
                return d
        self.fail(sid)


# 1 (high): explain must not call a common word a bundled skill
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


# 2 (medium): the session version ignores stray records of other processes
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


# 3 (medium): the session header adds up
class SessionSummaryTest(Base):
    def test_split_adds_up(self):
        sess = M.Session(session_id="s", short_id="s", cwd=self.home, pending={})
        exp = M.ExpectedSkills(cwd=self.home, skills=[
            M.Skill(name="a", short="a"), M.Skill(name="p:b", short="b"),
            M.Skill(name="p:c", short="c")])
        d = M.SessionDetail(session=sess, loaded=["a", "p:b", "loop", "simplify", "odd"],
                            expected=exp, mcp=M.McpStatus(),
                            bundled={"loop": M.Bundled("loop", "desc"),
                                     "simplify": M.Bundled("simplify", "desc")})
        self.assertEqual(tui.session_summary(d),
                         "loaded 5 (2 expected + 2 bundled + 1 other), pending none, mcp ok")
        self.assertEqual(tui.session_summary(d, 50),
                         "loaded 5 (2 exp + 2 bndl + 1 other), pending none")

    def test_real_session(self):
        d = self.detail(F.SID_BG)
        text = tui.session_summary(d)
        self.assertTrue(text.startswith("loaded 9 (7 expected + 1 bundled + 1 other), "
                                        "pending -2"), text)
        self.assertNotIn("diff", text)


# 4 (medium): the explanation rows use the same key as the decision
class OverrideKeyTest(Base):
    def test_synced_skill_user_layer_row(self):
        for name in ("anthropic-skills:pdf", "pdf"):
            e = resolve.explain(name, self.runner)
            user = [r for r in e.layers if r.layer == "user"][0]
            self.assertEqual(user.value, "name-only", name)
            self.assertTrue(user.decides)
            self.assertIn("skillOverrides[pdf]", user.key)
            self.assertIn("name-only", e.summary)


# 5 (medium): explain layer table has headings and marks the decider
class ExplainTableTest(Base):
    def test_cli_headings_and_decider(self):
        _, text = run(["explain", "learning-kit:hint-ladder", "--dir", self.server])
        self.assertIn("enabledPlugins[learning-kit@synced]:", text)
        self.assertIn("skillOverrides[learning-kit:hint-ladder or hint-ladder]:", text)
        self.assertIn("enabledPlugins not set", text)
        self.assertNotIn("not set not set", text)
        _, text = run(["explain", "frontend-design", "--dir", self.server])
        local = [ln for ln in text.splitlines() if ln.strip().startswith("> local")][0]
        self.assertTrue(local.startswith("  > local"), local)
        self.assertEqual(len([ln for ln in text.splitlines()
                              if ln.lstrip().startswith("> ")]), 1)
        self.assertIn(tui.DECIDES_NOTE, text)
        _, text = run(["explain", "simplify", "--dir", self.server])
        self.assertTrue(any(ln.startswith("  > project") for ln in text.splitlines()), text)

    def test_tui_overlay_headings(self):
        app = tui.App(self.server)
        app.focus = "right"
        rows = app.right_rows(80)
        app.right_sel = [i for i, r in enumerate(rows) if r["kind"] == "plugin"
                         and r["state"].plugin.id == F.FRONTEND][0]
        app.handle_key("e")
        lines = app.overlay[1]
        self.assertIn("enabledPlugins[%s]:" % F.FRONTEND, lines)
        self.assertTrue(any(ln.startswith("> local") for ln in lines))


# 6, 7 (medium): overview summary buckets and update count
class SummaryTest(Base):
    def test_home_summary(self):
        ov = resolve.overview(self.home)
        # ghost-plugin is named in user settings but not installed
        # Actionable counts first; cc-plugin-you-should-know is a read-only plugin
        # that is off by default.
        self.assertTrue(ov.summary.startswith("1 update available, 1 not installed, "
                                              "2 user on, 3 off, 4 read-only (1 off)"),
                        ov.summary)

    def test_home_local_on_counts_as_local(self):
        self.write_settings(self.fx.path(".claude", "settings.local.json"),
                            enabledPlugins={F.CONTEXT7: False, F.PYRIGHT: True})
        self.changed()
        ov = resolve.overview(self.home)
        st = {s.plugin.id: s for s in ov.states}
        self.assertEqual((st[F.PYRIGHT].mark, st[F.PYRIGHT].src), ("G", "local"))
        self.assertIn("2 user + 1 local on", ov.summary)

    def test_update_count_in_cli(self):
        _, text = run(["overview", "--dir", self.server])
        self.assertIn("1 update available", text.splitlines()[1])
        self.assertEqual(text.rstrip().splitlines()[-2:], [tui.LEGEND_PLUGINS, tui.LEGEND_SRC])
        _, text = run(["overview", "--dir", self.home])
        self.assertEqual(text.rstrip().splitlines()[-2:], [tui.LEGEND_HOME, tui.LEGEND_SRC])


# 8 (medium): project rows show where they differ from user settings
class ProjectBadgeTest(Base):
    def test_badges(self):
        self.assertEqual(resolve.project_badge(self.server), "+1P -1x")
        # ~: local settings turn context7 off against user settings (round 10).
        self.assertEqual(resolve.project_badge(self.home), "-1x")
        self.assertEqual(resolve.project_badge(self.runner), "")
        app = tui.App(self.home)
        i = [k for k, it in enumerate(app.items) if it["kind"] == "project"
             and it["project"].path == self.server][0]
        self.assertEqual(app.items[i + 1]["text"].strip(), "+1P -1x")
        self.assertFalse(app.items[i + 1]["sel"])
        screen = "\n".join(app.render(24, 80))
        self.assertIn("+1P -1x", screen)


# 9 (low): bundled skills are searchable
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


# 10 (low): expected plugin skills carry the plugin's deciding layer
class ExpectedSourceTest(Base):
    def test_json_sources(self):
        _, text = run(["sessions", "--json"])
        data = json.loads(text)
        srcs = {}
        for d in data["sessions"]:
            for s in d["expected"]["skills"]:
                srcs[s["name"]] = s["source"]
        self.assertEqual(srcs["superpowers:brainstorming"], "user")
        self.assertEqual(srcs["learning-kit:hint-ladder"], "account")
        self.assertNotIn("unknown", srcs.values())


# 11 (low): a damaged bundled cache does not crash cck
class BrokenCacheTest(Base):
    def test_list_value_in_cache(self):
        stamp = sources._bundled_stamp(self.exe, os.stat(self.exe))
        import hashlib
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


# 12, 13 (low): CLI text output and verdict-first reasons
class CliTextTest(Base):
    def test_sessions_header_and_grouped_pending(self):
        _, text = run(["sessions"])
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("id "), lines[0])
        for col in ("name", "kind", "state", "version", "tmux", "cwd", "pending"):
            self.assertIn(col, lines[0])
        self.assertEqual(lines[-2:], [tui.LEGEND_SESSION, tui.LEGEND_SRC])
        reasons = [ln.strip() for i, ln in enumerate(lines) if ln.startswith("        ")
                   and not lines[i - 1].startswith("    not compared:")]
        self.assertTrue(reasons)
        self.assertEqual(len(reasons), len(set(reasons)))   # no repeated reason
        for r in reasons:
            self.assertTrue(r.startswith(("appears after reload:", "disappears after reload:",
                                          "no known source:")), r)
        skipped = [lines[i + 1].strip() for i, ln in enumerate(lines)
                   if ln.startswith("    not compared:")]
        for r in skipped:
            self.assertTrue(r.startswith("loaded; ") and r.endswith("not compared."), r)

    def test_grouping(self):
        diffs = [M.SkillDiff("p:a", "+", "user", "same"), M.SkillDiff("p:b", "+", "user", "same"),
                 M.SkillDiff("q", "-", "local", "other")]
        self.assertEqual(cli.pending_lines(diffs), [
            "    + 2 skills: p:a, p:b  [user]", "        same",
            "    - q  [locl]", "        other"])

    def test_reasons_start_with_verdict(self):
        d = self.detail(F.SID_HOME)
        for x in d.diffs:
            want = {"+": "appears after reload: ", "-": "disappears after reload: ",
                    "?": "no known source: "}[x.kind]
            self.assertTrue(x.reason.startswith(want), x.reason)


# 14 (low): one word for the r key
class KeyWordingTest(unittest.TestCase):
    def test_reload(self):
        for text in (tui.KEYS_LINE, tui.KEYS_LINE_SHORT, "\n".join(tui.HELP_TEXT)):
            self.assertIn("reload", text)
            self.assertNotIn("refresh", text)


if __name__ == "__main__":
    unittest.main()
