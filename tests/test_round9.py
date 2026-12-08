"""Regression tests for the round 9 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import datetime
import json
import os
import sys
import tempfile
import shutil
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402
from test_round1 import Base, run  # noqa: E402

LISTING_AT = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
LK_SKILLS = F.PLUGIN_SKILLS[F.LEARNING_KIT]


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# 1 (high): project skills and commands are expected-skill sources
class ProjectSkillsAndCommandsTest(Base):
    def setUp(self):
        super().setUp()
        F._skill_md(os.path.join(self.server, ".claude", "skills", "proj-deploy"),
                    "proj-deploy", "Deploy the arena server to staging")
        _write(os.path.join(self.server, ".claude", "commands", "deploy-arena.md"),
               "---\ndescription: Deploy the arena with one command\n---\n\nRun it.\n")
        _write(self.fx.path(".claude", "commands", "my-cmd.md"),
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
        self.assertIn("pskl", rows["proj-deploy"]["text"])
        self.assertIn("pcmd", rows["deploy-arena"]["text"])
        self.assertIn("ucmd", rows["my-cmd"]["text"])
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
        app.left_sel = [i for i, it in enumerate(app.items) if it["kind"] == "project"
                        and it["project"].path == self.server][0]
        rows = app.right_rows(100)
        texts = [r["text"] for r in rows if r["kind"] == "group"]
        self.assertTrue(any("project skills (1)" in t for t in texts), texts)
        self.assertTrue(any("project commands (1)" in t for t in texts), texts)

    def test_help_and_legend_codes(self):
        help_text = "\n".join(tui.HELP_TEXT)
        for code in ("pskl", "ucmd", "pcmd"):
            self.assertIn(code, help_text)
            self.assertIn(code, tui.LEGEND_SRC)
            self.assertIn(code, M.SRC_ABBR.values())


# 2 (medium): help and legend describe "n/c" correctly
class NotComparedHelpTest(unittest.TestCase):
    def test_help(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertNotIn("N not compared", text)
        self.assertIn("n/c     not compared", text)
        self.assertIn("expected but possibly not loaded", text)
        self.assertNotIn("loaded skills the diff cannot judge", text)
        self.assertIn("n/c=not compared", tui.LEGEND_SESSION)
        self.assertIn("n/c=not compared", tui.LEGEND_SESSION_SHORT)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION), 77)
        self.assertLessEqual(tui.dwidth(tui.LEGEND_SESSION_SHORT), tui.MIN_W - 3)
        self.assertNotIn("loaded names", tui.fmt_not_compared.__doc__)


# 3 (medium): explain drops one leading "/"
class SlashExplainTest(Base):
    def test_slash_bundled(self):
        ex = resolve.explain("/simplify", self.home)
        self.assertEqual(ex.kind, "skill", ex.summary)
        self.assertTrue(ex.summary.startswith("/simplify: looked up as simplify. "),
                        ex.summary)

    def test_slash_alias(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        rec = F._skill_listing(["vercel-react-best-practices"], False, self.home,
                               F.SID_HOME, 91)
        rec["attachment"]["content"] = ("- vercel-react-best-practices (ship): "
                                        "React and Next.js performance")
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        self.changed()
        ex = resolve.explain("/ship", self.home)
        self.assertEqual(ex.kind, "skill")
        self.assertTrue(ex.summary.startswith(
            "/ship: alias of vercel-react-best-practices. "), ex.summary)
        self.assertEqual(ex.summary.count("/ship"), 1)

    def test_slash_unknown_keeps_typed_name(self):
        ex = resolve.explain("/no-such-thing", self.home)
        self.assertEqual(ex.kind, "unknown")
        self.assertIn("'/no-such-thing'", ex.summary)
        code, text = run(["explain", "/no-such-thing", "--dir", self.home])
        self.assertEqual(code, 1)

    def test_plugin_skill_with_slash(self):
        ex = resolve.explain("/superpowers:brainstorming", self.server)
        self.assertEqual((ex.kind, ex.name), ("skill", "superpowers:brainstorming"))


# 4 (low): unquoted multi-word search
class MultiWordSearchCliTest(Base):
    def test_unquoted_words(self):
        code, text = run(["search", "brainstorming", "ideas", "--dir", self.server])
        self.assertEqual(code, 0)
        code2, quoted = run(["search", "brainstorming ideas", "--dir", self.server])
        self.assertEqual((text, code), (quoted, code2))
        data = json.loads(run(["search", "superpowers", "brainstorming", "--dir",
                               self.server, "--json"])[1])
        self.assertEqual(data["query"], "superpowers brainstorming")
        self.assertTrue(data["hits"])

    def test_parser(self):
        args = cli.build_parser().parse_args(["search", "mcp", "browser"])
        self.assertEqual(args.query, ["mcp", "browser"])


# 5 (low): disableBundledSkills
class DisableBundledTest(Base):
    def setUp(self):
        super().setUp()
        _write(os.path.join(self.runner, ".claude", "settings.local.json"),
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
        self.assertIn("locl", row["text"])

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


# 6 (low): the session description names the not-compared skills
class SessionDescriptionTest(Base):
    def setUp(self):
        super().setUp()
        lk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        loaded = [n for n in F.LOADED[F.SID_BG] if n not in LK_SKILLS]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        t = LISTING_AT - 30 * 86400
        for p in (lk + ".meta.json", os.path.join(lk, "skills")):
            os.utime(p, (t, t))
        self.changed()

    def test_clause_before_mcp(self):
        app = tui.App(self.home)
        app.left_sel = [i for i, it in enumerate(app.items) if it["kind"] == "session"
                        and it["session"].session_id == F.SID_BG][0]
        app.focus = "left"
        text = app.detail_text(120)
        want = ("%d account-synced plugin skills not loaded (session kind or version %s "
                "may not load them); select a row for details." % (len(LK_SKILLS),
                                                                    F.CC_VERSION))
        self.assertIn(want, text)
        self.assertLess(text.index("not loaded"), text.index("MCP"))
        self.assertLess(text.index("not loaded"), 80)

    def test_clause_function(self):
        d = M.SessionDetail(session=M.Session(session_id="x", short_id="x", cwd=""))
        self.assertEqual(tui.not_compared_text(d, "2.1.317"), "")
        d.not_compared = [M.NotCompared("a", "loaded; it may come from ...")]
        self.assertEqual(tui.not_compared_text(d, "2.1.317"),
                         "1 loaded skill not compared (no checkable source); "
                         "select a row for details.")


# 7 (low): an ambiguous transcript folder name maps to the real directory
class DecodeAmbiguousTest(Base):
    def setUp(self):
        super().setUp()
        self.w = os.path.join(self.home, "w")
        self.real = os.path.join(self.w, "my-proj")
        self.decoy = os.path.join(self.w, "my", "proj")
        os.makedirs(self.real)
        os.makedirs(self.decoy)
        sid = "c" * 8 + "-0000-4000-8000-000000000041"
        F._write_jsonl(self.fx.transcript(self.real, sid), [
            F._message("user", "hi", self.real, sid, 1)])
        self.changed()

    def test_decode_prefers_exact_match_at_a_level(self):
        enc = sources.encode_path(self.real)
        self.assertEqual(enc, sources.encode_path(self.decoy))
        self.assertEqual(sources._decode_fs(enc), self.real)

    def test_projects_uses_transcript_cwd(self):
        paths = [p.path for p in sources.projects()]
        self.assertIn(self.real, paths)
        self.assertNotIn(self.decoy, paths)

    def test_transcript_cwd_wins_over_decoding(self):
        # Only the deeper path is in the transcript: it is the right one.
        shutil.rmtree(os.path.dirname(self.fx.transcript(self.real, "x")))
        sid = "d" * 8 + "-0000-4000-8000-000000000042"
        F._write_jsonl(self.fx.transcript(self.decoy, sid), [
            F._message("user", "hi", self.decoy, sid, 1)])
        self.changed()
        paths = [p.path for p in sources.projects()]
        self.assertIn(self.decoy, paths)
        self.assertNotIn(self.real, paths)


# 8 (low): one executable scan for every (name, description) pair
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
        agents_path = self.fx.data_path
        with open(agents_path, encoding="utf-8") as f:
            data = json.load(f)
        data["agents"].append({"id": "eeeeeeee", "cwd": self.other, "kind": "background",
                               "sessionId": "e" * 8 + "-0000-4000-8000-000000000051",
                               "name": "other", "state": "idle"})
        with open(agents_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        calls = self.count()
        resolve.session_details()
        exes = [c[0] for c in calls]
        self.assertEqual(len(exes), len(set(exes)), calls)

    def test_batch_api(self):
        exe = self.exe
        got = sources.bundled_evidence_pairs(exe, [
            ("simplify", F.BUNDLED["simplify"]), ("simplify", "Unrelated text here, not in it")])
        self.assertEqual(sorted(got.values(), key=str), ["desc", "name"])


if __name__ == "__main__":
    unittest.main()
