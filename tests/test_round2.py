"""Regression tests for the round 2 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402
from test_round1 import Base, run  # noqa: E402

MISSING = "nothere@" + F.MKT   # named in settings, not installed


def states(d):
    return {st.plugin.id: st for st in resolve.plugin_states(d)}


# 1 (high): settings layers decide built-in and synced plugins too
class ReadOnlyLayersTest(Base):
    def setUp(self):
        super().setUp()
        self.write_settings(os.path.join(self.server, ".claude", "settings.json"),
                            enabledPlugins={F.PYRIGHT: True, F.LEARNING_KIT: False,
                                            F.YSK: True})
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            enabledPlugins={F.FRONTEND: False, F.EASEL: False})
        self.changed()

    def test_marks_and_sources(self):
        st = states(self.server)
        self.assertEqual((st[F.LEARNING_KIT].mark, st[F.LEARNING_KIT].src,
                          st[F.LEARNING_KIT].effective), ("-", "project", False))
        self.assertEqual((st[F.YSK].mark, st[F.YSK].src, st[F.YSK].effective),
                         ("=", "project", True))
        self.assertEqual((st[F.EASEL].mark, st[F.EASEL].src), ("-", "local"))
        # Not named in any layer: plugin list decides, as before.
        self.assertEqual((st[F.AUTHORING].mark, st[F.AUTHORING].src), ("=", "builtin"))
        # The runner has no settings: YSK is off by default there.
        self.assertEqual(states(self.runner)[F.YSK].mark, "-")

    def test_summary_counts_them(self):
        ov = resolve.overview(self.server)
        self.assertIn("2 project on", ov.summary)          # pyright [P], YSK [=]
        self.assertIn("3 off here", ov.summary)            # frontend, learning-kit, easel
        self.assertIn("1 read-only", ov.summary)           # only authoring is left
        rows = {r["state"].plugin.id: r["text"] for r in
                tui.overview_rows(ov, set(), 80) if r["kind"] == "plugin"}
        self.assertIn("[-] learning-kit", rows[F.LEARNING_KIT])
        self.assertTrue(rows[F.LEARNING_KIT].rstrip().endswith("proj"))

    def test_explain_credits_the_layer(self):
        ex = resolve.explain("learning-kit:learn-topic", self.server)
        self.assertIn("off, decided by project settings", ex.summary)
        deciders = [r.layer for r in ex.layers if r.decides]
        self.assertIn("project", deciders)
        ex = resolve.explain(F.EASEL, self.server)
        self.assertEqual((ex.effective, ex.decided_by), (False, "local"))
        self.assertIn("decided by enabledPlugins in local settings", ex.summary)
        self.assertEqual([r.layer for r in ex.layers if r.decides], ["local"])

    def test_badge_counts_them_and_agrees_with_summary(self):
        self.assertEqual(resolve.project_badge(self.server), "+1P -3x")
        self.assertIn("3 off here", resolve.overview(self.server).summary)

    def test_session_diff_uses_the_layer(self):
        d = self.detail(F.SID_BG)
        gone = {x.name: x for x in d.diffs if x.kind == M.DIFF_REMOVE}
        self.assertEqual(gone["learning-kit:learn-topic"].src, "project")
        self.assertIn("project settings", gone["learning-kit:learn-topic"].reason)

    def test_home_user_layer(self):
        self.write_settings(self.fx.path(".claude", "settings.json"),
                            enabledPlugins={F.SUPERPOWERS: True, F.EASEL: False})
        self.changed()
        st = states(self.home)[F.EASEL]
        self.assertEqual((st.mark, st.src), ("-", "user"))


# 1 / 2: not-installed plugins have their own mark and the right on/off word
class NotInstalledTest(Base):
    def test_mark_and_text(self):
        st = states(self.server)[F.GHOST]
        self.assertEqual((st.mark, st.src, st.effective, st.configured),
                         ("!", "user", False, True))
        self.assertEqual(resolve.explain(F.GHOST, self.server).summary,
                         "ghost-plugin: on by user settings, but not installed.")
        rows = [r["text"] for r in tui.overview_rows(resolve.overview(self.server), set(), 80)
                if r["kind"] == "plugin"]
        self.assertTrue(any(t.startswith(" [!] ghost-plugin") for t in rows), rows)

    def test_off_here_but_not_installed(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            enabledPlugins={F.FRONTEND: False, F.GHOST: False})
        self.changed()
        self.assertEqual(resolve.explain(F.GHOST, self.server).summary,
                         "ghost-plugin: off by local settings, but not installed.")

    def test_badge_skips_not_installed(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.json"),
                            enabledPlugins={F.PYRIGHT: True, MISSING: True})
        self.changed()
        self.assertEqual(resolve.project_badge(self.server), "+1P -1x")
        ov = resolve.overview(self.server)
        self.assertIn("2 not installed", ov.summary)
        self.assertIn("1 project on", ov.summary)
        self.assertIn("1 off here", ov.summary)


# 3 (medium): a failed plugin list makes pending unknown, not "none"
class PendingUnknownTest(Base):
    def test_pending_unk(self):
        os.environ["FAKE_CLAUDE_MODE"] = "fail:plugin list"
        details = resolve.session_details()
        for d in details:
            self.assertIs(d.session.pending, M.UNKNOWN, d.session.session_id)
            self.assertEqual(tui.fmt_pending(d.session.pending), "pending unk")
        _, text = run(["sessions"])
        self.assertNotIn("pending none", text)
        self.assertIn("pending unk", text)


# 4 (medium): MCP keys come from the last record that has them
class McpStatusTest(Base):
    def write(self, records):
        path = self.fx.transcript(self.home, F.SID_HOME)
        F._write_jsonl(path, records)
        self.changed()
        return path

    def delta(self, n, **keys):
        rec = F._mcp_delta([], [], self.home, F.SID_HOME, n)
        for k in ("pendingMcpServers", "failedMcpServers"):
            rec["attachment"].pop(k)
        rec["attachment"].update(keys)
        return rec

    def test_key_from_earlier_record(self):
        path = self.write([self.delta(1, pendingMcpServers=["design"]),
                           self.delta(2), self.delta(3)])
        m = sources.mcp_status(path)
        self.assertEqual(m.pending, ["design"])
        self.assertIs(m.failed, M.UNKNOWN)
        d = M.SessionDetail(session=M.Session("s", "s", self.home), mcp=m)
        self.assertEqual(tui.fmt_mcp(m), "mcp: 1 pend unk fail")
        self.assertIn("failed: unknown", tui.mcp_text(d))

    def test_no_key_anywhere_is_unknown_not_ok(self):
        path = self.write([self.delta(1), self.delta(2)])
        m = sources.mcp_status(path)
        self.assertIs(m.pending, M.UNKNOWN)
        self.assertIs(m.failed, M.UNKNOWN)
        self.assertEqual(tui.fmt_mcp(m), "mcp unknown")

    def test_later_empty_list_wins(self):
        path = self.write([self.delta(1, pendingMcpServers=["design"], failedMcpServers=[]),
                           self.delta(2, pendingMcpServers=[])])
        m = sources.mcp_status(path)
        self.assertEqual((m.pending, m.failed), ([], []))
        self.assertEqual(tui.fmt_mcp(m), "mcp ok")


# 5 (medium): one failed plugin list stops the others for this run
class PluginListBreakerTest(Base):
    def test_one_call_then_unknown(self):
        old = sources.DEFAULT_TIMEOUT
        sources.DEFAULT_TIMEOUT = 0.5
        self.addCleanup(setattr, sources, "DEFAULT_TIMEOUT", old)
        os.environ["FAKE_CLAUDE_MODE"] = "timeout:plugin list"
        resolve.session_details()            # two session directories
        resolve.overview(self.runner)

        def lists():
            return [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "list"]]
        self.assertEqual(len(lists()), 1)
        sources.reset_memo()                 # the TUI's reload clears it
        os.environ.pop("FAKE_CLAUDE_MODE")
        self.assertTrue(resolve.overview(self.runner).plugin_list_ok)
        self.assertEqual(len(lists()), 2)


# 6 (medium): user, account and bundled skills show their overrides
class GroupOverridesTest(Base):
    def test_groups_carry_overrides_per_directory(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"vercel-react-best-practices": "off"})
        self.changed()
        user, _, _, _, synced, bundled = resolve.extra_skill_groups(None, self.server)
        self.assertEqual(user[0].override, "off")
        self.assertEqual({s.name: s.override for s in synced}["anthropic-skills:pdf"],
                         "name-only")
        self.assertEqual({s.name: s.override for s in bundled}["simplify"], "off")
        user, _, _, _, _, bundled = resolve.extra_skill_groups(None, self.runner)
        self.assertIsNone(user[0].override)
        self.assertIsNone({s.name: s.override for s in bundled}["simplify"])
        loader = tui.Loader()
        a = loader.groups(None, self.server)
        b = loader.groups(None, self.runner)
        self.assertIsNot(a, b)
        self.assertIs(loader.groups(None, self.server), a)
        self.assertIn("off", tui.skill_row_text(a[0][0], 53, M.LAYER_SKILLS))


# 7 (medium): actionable counts come first and survive an 80-column pane
class SummaryOrderTest(Base):
    def test_visible_at_80(self):
        app = tui.App(self.home)
        line = app.render(24, 80)[2]
        self.assertIn("1 not installed", line)
        self.assertIn("1 update available", line)


# 9 (low): --dir before the subcommand is used
class DirBeforeSubcommandTest(Base):
    def test_dir_before_and_after(self):
        _, text = run(["--dir", self.server, "overview", "--json"])
        self.assertEqual(json.loads(text)["dir"], self.server)
        _, text = run(["--dir", self.home, "overview", "--dir", self.server, "--json"])
        self.assertEqual(json.loads(text)["dir"], self.server)
        _, text = run(["--dir", self.server, "explain", "frontend-design", "--json"])
        self.assertEqual(json.loads(text)["decided_by"], "local")
        _, text = run(["--dir", self.server, "search", "pyright", "--json"])
        self.assertEqual(json.loads(text)["dir"], self.server)


# 10 (low): a "-" row is not expected
class DisappearingBundledRowTest(Base):
    def test_exp_no_on_minus_rows(self):
        d = self.detail(F.SID_HOME)
        rows = {r["name"]: r for r in tui.session_rows(d, 80) if r["kind"] == "sskill"}
        self.assertIn("simplify", d.bundled)
        text = rows["simplify"]["text"]
        self.assertEqual(text[1:3].strip(), "-")
        cols = text.split()
        self.assertEqual(cols[-2], "no")    # exp
        for r in tui.session_rows(d, 80):
            if r["kind"] == "sskill" and r["text"][1:3].strip() == "+":
                self.assertEqual(r["text"].split()[-2], "yes")


# 11 (low): built-in plugin skills get descriptions from the transcript
class BuiltinDescriptionTest(Base):
    def test_search_shows_description(self):
        with open(self.fx.data_path, encoding="utf-8") as f:
            data = json.load(f)
        data["details"]["cc-plugin-plugin-authoring"] = F._details_text(
            "cc-plugin-plugin-authoring", "unknown", F.AUTHORING, ["plugin-authoring"], "120")
        with open(self.fx.data_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        rec = F._skill_listing(["plugin-authoring"], True, self.home, F.SID_HOME, 1)
        rec["attachment"]["content"] = "- plugin-authoring: Make a mod for Claude."
        F._write_jsonl(self.fx.transcript(self.home, F.SID_HOME), [rec])
        self.changed()
        _, text = run(["search", "make a mod", "--dir", self.server])
        self.assertIn("plugin-authoring [unk]: Make a mod for Claude.", text)


# 12 (low): help explains columns and src codes
class HelpColumnsTest(unittest.TestCase):
    def test_columns(self):
        text = "\n".join(tui.HELP_TEXT)
        self.assertIn("Columns", text)
        for word in ("act", "exp", "uses", "tok", "skls", "acct", "bltn", "bndl", "locl",
                     "[-]", "[!]"):
            self.assertIn(word, text)
        for legend in (tui.LEGEND_PLUGINS, tui.LEGEND_HOME, tui.LEGEND_PLUGINS_SHORT,
                       tui.LEGEND_PLUGINS_TINY, tui.LEGEND_HOME_TINY):
            self.assertIn("[-]", legend)
            self.assertIn("[!]", legend)
        self.assertLessEqual(len(tui.LEGEND_HOME_TINY), 57)


# 13 (low): overview text and JSON include the skill groups
class OverviewGroupsTest(Base):
    def test_text_and_json(self):
        _, text = run(["overview", "--dir", self.server])
        self.assertIn("user skills (1): vercel-react-best-practices", text)
        self.assertIn("simplify (off)", text)
        self.assertIn("anthropic-skills:pdf (name-only)", text)
        _, text = run(["overview", "--dir", self.server, "--json"])
        groups = json.loads(text)["skill_groups"]
        self.assertEqual(set(groups), {"user", "project", "user_commands",
                                       "project_commands", "account", "bundled"})
        self.assertEqual({s["name"]: s["override"] for s in groups["bundled"]},
                         {"simplify": "off"})


# 14 (low): skipped names and reasons come from resolve; no overview per session
class NotComparedTest(Base):
    def test_reasons_in_detail_json_and_rows(self):
        d = self.detail(F.SID_HOME)
        skipped = {x.name: x.reason for x in d.not_compared}
        self.assertIn("plugin-authoring", skipped)
        self.assertIn(F.AUTHORING, skipped["plugin-authoring"])
        rows = {r["name"]: r for r in tui.session_rows(d, 80) if r["kind"] == "sskill"}
        self.assertEqual(rows["plugin-authoring"]["reason"], skipped["plugin-authoring"])
        _, text = run(["sessions", "--json"])
        data = {x["session"]["session_id"]: x for x in json.loads(text)["sessions"]}
        self.assertIn("plugin-authoring",
                      [x["name"] for x in data[F.SID_HOME]["not_compared"]])
        _, text = run(["sessions"])
        self.assertIn("not compared: plugin-authoring", text)

    def test_session_view_does_not_load_overview(self):
        app = tui.App(self.home)
        calls = []
        real = app.loader.overview
        app.loader.overview = lambda d: calls.append(d) or real(d)
        i = [k for k, it in enumerate(app.items) if it["kind"] == "session"][0]
        app.left_sel = i
        app.render(24, 80)
        self.assertEqual(calls, [])


# 15 (low): sessions columns line up (cwd last)
class SessionsAlignTest(Base):
    def test_pending_column_aligned(self):
        _, text = run(["sessions"])
        lines = text.splitlines()
        col = lines[0].index("pending")
        self.assertTrue(lines[0].rstrip().endswith("cwd"))
        rows = [ln for ln in lines[1:] if ln and not ln.startswith(" ") and "pending" in ln]
        self.assertEqual(len(rows), 2)
        for ln in rows:
            self.assertEqual(ln.index("pending"), col, ln)


if __name__ == "__main__":
    unittest.main()
