"""Regression tests for the round 10 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import datetime
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402
from test_round1 import Base, run  # noqa: E402

NEW_VERSION = "2.1.339"
LISTING_AT = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _select(app, kind, match):
    app.left_sel = [i for i, it in enumerate(app.items) if it["kind"] == kind
                    and match(it)][0]


# 1 (medium): a non-boolean disableBundledSkills is unknown, not "on"
class NonBooleanDisableBundledTest(Base):
    def setUp(self):
        super().setUp()
        _write(os.path.join(self.runner, ".claude", "settings.local.json"),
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
        _select(app, "project", lambda it: it["project"].path == self.runner)
        app.focus = "right"
        rows = app.right_rows(100)
        app.expanded.add("group:" + M.LAYER_BUNDLED)
        rows = app.right_rows(100)
        app.right_sel = [i for i, r in enumerate(rows) if r["kind"] == "skill"
                         and r["skill"].source == M.LAYER_BUNDLED][0]
        self.assertIn("Unknown: disableBundledSkills is unknown", app.detail_text(200))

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


# 2 (medium): sessions behind the current version; bundled names seen elsewhere
class VersionBehindTest(Base):
    def setUp(self):
        super().setUp()
        _write(self.fx.path(".local", "share", "claude", "versions", NEW_VERSION), "")
        self.changed()

    def test_current_version(self):
        self.assertEqual(sources.current_version(), NEW_VERSION)
        self.assertEqual(resolve.version_behind(F.CC_VERSION), NEW_VERSION)
        self.assertIsNone(resolve.version_behind(NEW_VERSION))
        self.assertIsNone(resolve.version_behind(M.UNKNOWN))
        self.assertEqual(resolve.version_text(F.CC_VERSION),
                         "%s (current %s)" % (F.CC_VERSION, NEW_VERSION))

    def test_cli_sessions(self):
        _, text = run(["sessions"])
        self.assertIn("%s (current %s)" % (F.CC_VERSION, NEW_VERSION), text)
        self.assertIn(resolve.VERSION_NOTE % NEW_VERSION, text)

    def test_tui_session(self):
        app = tui.App(self.home)
        infos = [x["text"].strip() for x in app.items if x["kind"] == "info"]
        self.assertIn("v%s < %s" % (F.CC_VERSION, NEW_VERSION), infos)
        for x in app.items:
            self.assertLessEqual(tui.dwidth(x.get("text", "")), tui.LEFT_NARROW)
        _select(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        self.assertIn("v%s (current %s)" % (F.CC_VERSION, NEW_VERSION),
                      app.right_title(120))
        text = app.detail_text(400)
        self.assertIn("a restart moves it to %s" % NEW_VERSION, text)

    def test_no_mark_when_current(self):
        os.remove(self.fx.path(".local", "share", "claude", "versions", NEW_VERSION))
        self.changed()
        _, text = run(["sessions"])
        self.assertNotIn("current", text)
        self.assertNotIn("restart moves", text)


class DeferredReasonNamesCurrentTest(Base):
    def setUp(self):
        super().setUp()
        lk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        lk_skills = F.PLUGIN_SKILLS[F.LEARNING_KIT]
        loaded = [n for n in F.LOADED[F.SID_BG] if n not in lk_skills]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        t = LISTING_AT - 30 * 86400
        for p in (lk + ".meta.json", os.path.join(lk, "skills")):
            os.utime(p, (t, t))
        _write(self.fx.path(".local", "share", "claude", "versions", NEW_VERSION), "")
        self.changed()

    def test_reason(self):
        d = self.detail(F.SID_BG)
        self.assertTrue(d.not_compared)
        for x in d.not_compared:
            self.assertIn("a restart on the current version (%s) may" % NEW_VERSION,
                          x.reason)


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
        ex = resolve.explain("simplify", self.runner)
        self.assertIn("did not load it; it was seen in %s, ~" % F.CC_VERSION, ex.summary)
        ex = resolve.explain("simplify", self.server)
        self.assertNotIn("seen in", ex.summary)

    def test_tui_row_and_description(self):
        bundled = resolve.extra_skill_groups(None, self.runner)[-1]
        s = [x for x in bundled if x.name == "simplify"][0]
        self.assertIn("seen in %s" % F.CC_VERSION, tui.skill_row_text(s, 100))
        app = tui.App(self.runner)
        _select(app, "project", lambda it: it["project"].path == self.runner)
        app.focus = "right"
        app.expanded.add("group:" + M.LAYER_BUNDLED)
        rows = app.right_rows(100)
        app.right_sel = [i for i, r in enumerate(rows) if r["kind"] == "skill"
                         and r["skill"].name == "simplify"][0]
        self.assertIn("did not load it; seen in %s" % F.CC_VERSION, app.detail_text(400))


# 3 (low): page and jump keys
class PageKeysTest(Base):
    def test_overlay(self):
        app = tui.App(self.home)
        app.handle_key("h")
        app.render(24, 80)
        app.handle_key("G")
        self.assertGreater(app.overlay_top, 0)
        self.assertEqual(app.overlay_top, app._overlay_max)
        app.handle_key("g")
        self.assertEqual(app.overlay_top, 0)
        app.handle_key(" ")
        page = app.overlay_top
        self.assertGreater(page, 1)
        app.handle_key("pgdn")
        self.assertEqual(app.overlay_top, min(2 * page, app._overlay_max))
        app.handle_key("b")
        app.handle_key("pgup")
        self.assertEqual(app.overlay_top, 0)
        app.handle_key("end")
        self.assertEqual(app.overlay_top, app._overlay_max)
        app.handle_key("home")
        self.assertEqual(app.overlay_top, 0)
        self.assertIsNotNone(app.overlay)

    def test_panes(self):
        app = tui.App(self.home)
        app.render(24, 80)
        sel = [i for i, it in enumerate(app.items) if it["sel"]]
        app.handle_key("G")
        self.assertEqual(app.left_sel, sel[-1])
        app.handle_key("g")
        self.assertEqual(app.left_sel, sel[0])
        app.handle_key("end")
        self.assertEqual(app.left_sel, sel[-1])
        app.handle_key("home")
        self.assertEqual(app.left_sel, sel[0])
        app.handle_key("pgdn")
        self.assertGreater(app.left_sel, sel[1] if len(sel) > 1 else sel[0] - 1)
        # Right pane of a session: end and home reach the last and first rows.
        _select(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        app.focus = "right"
        rows = app.right_rows(80)
        rsel = [i for i, r in enumerate(rows) if r["sel"]]
        app.handle_key("end")
        self.assertEqual(app.right_sel, rsel[-1])
        app.handle_key("home")
        self.assertEqual(app.right_sel, rsel[0])
        app.handle_key("pgdn")
        self.assertGreater(app.right_sel, rsel[0])
        app.handle_key("pgup")
        self.assertEqual(app.right_sel, rsel[0])

    def test_help_lists_keys(self):
        text = "\n".join(tui.HELP_TEXT)
        for k in ("pgup/pgdn", "home/end, g/G", "space/b"):
            self.assertIn(k, text)


# 5 (low): skills and commands sharing a name
class ShadowedNameTest(Base):
    def setUp(self):
        super().setUp()
        F._skill_md(self.fx.path(".claude", "skills", "dup"), "dup", "Personal dup skill")
        _write(self.fx.path(".claude", "commands", "dup.md"),
               "---\ndescription: User dup command\n---\n")
        _write(os.path.join(self.server, ".claude", "commands", "dup.md"),
               "---\ndescription: Project dup command\n---\n")
        F._skill_md(os.path.join(self.server, ".claude", "skills", "dup2"), "dup2",
                    "Project dup2 skill")
        _write(self.fx.path(".claude", "commands", "dup2.md"),
               "---\ndescription: User dup2 command\n---\n")
        self.changed()

    def test_groups(self):
        groups = resolve.extra_skill_groups(None, self.server)
        by = {(s.name, s.source): s.shadowed_by for g in groups[:4]
              if g is not M.UNKNOWN for s in g}
        self.assertIsNone(by[("dup", M.LAYER_SKILLS)])
        self.assertEqual(by[("dup", M.LAYER_USER_COMMANDS)], M.LAYER_SKILLS)
        self.assertEqual(by[("dup", M.LAYER_PROJECT_COMMANDS)], M.LAYER_SKILLS)
        # Skill over command: a project skill wins over a user command.
        self.assertIsNone(by[("dup2", M.LAYER_PROJECT_SKILLS)])
        self.assertEqual(by[("dup2", M.LAYER_USER_COMMANDS)], M.LAYER_PROJECT_SKILLS)

    def test_cli_and_explain(self):
        _, text = run(["overview", "--dir", self.server])
        text = " ".join(text.split())   # undo line wrapping
        self.assertIn("dup (shadowed by user skill)", text)
        self.assertIn("dup2 (shadowed by project skill)", text)
        ex = resolve.explain("dup", self.server)
        self.assertEqual(ex.decided_by, M.LAYER_SKILLS)
        self.assertIn("Also: user command of the same name, not loaded because the user "
                      "skill takes precedence.", ex.summary)
        self.assertIn("Also: project command of the same name", ex.summary)
        ex = resolve.explain("dup2", self.server)
        self.assertEqual(ex.decided_by, M.LAYER_PROJECT_SKILLS)
        self.assertIn("not loaded because the project skill takes precedence", ex.summary)

    def test_tui_description(self):
        app = tui.App(self.server)
        _select(app, "project", lambda it: it["project"].path == self.server)
        app.focus = "right"
        app.expanded.add("group:" + M.LAYER_USER_COMMANDS)
        rows = app.right_rows(100)
        i = [k for k, r in enumerate(rows) if r["kind"] == "skill"
             and r["skill"].name == "dup" and r["skill"].source == M.LAYER_USER_COMMANDS][0]
        self.assertIn("shadowed", rows[i]["text"])
        app.right_sel = i
        self.assertIn("Shadowed: a user skill of the same name takes precedence",
                      app.detail_text(400))


# 6 (low): ~ gets a badge from local settings
class HomeBadgeTest(Base):
    def test_badge(self):
        self.assertEqual(resolve.project_badge(self.home), "-1x")
        app = tui.App(self.home)
        _select(app, "project", lambda it: it["project"].path == self.home)
        i = app.left_sel
        self.assertEqual(app.items[i + 1]["text"].strip(), "-1x")
        text = app.detail_text(400)
        self.assertIn("-1x: plugins that local settings", text)

    def test_on_here(self):
        self.write_settings(self.fx.path(".claude", "settings.local.json"),
                            enabledPlugins={F.PYRIGHT: True})
        self.changed()
        self.assertEqual(resolve.project_badge(self.home), "+1P")

    def test_no_local(self):
        os.remove(self.fx.path(".claude", "settings.local.json"))
        self.changed()
        self.assertEqual(resolve.project_badge(self.home), "")


if __name__ == "__main__":
    unittest.main()
