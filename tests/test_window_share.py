"""Measuring a session as it runs: /context with the session's model (its
window), the settings Claude Code reads in a subfolder or worktree of a git
repository (the repository's settings.local.json and ~/.claude.json entry),
the window guessed wrong after an early compaction, and each row's share of
the context window (TUI, cck inventory text and --json)."""

import json
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, run, run_json, select_item

from cck import inventory, mcpswitch, profiles, resolve, sources, tui
from cck import model as M

SONNET = "claude-sonnet-5-5"
H = 30


def right(app, h, w):
    lines = app.render(h, w)
    lw, rw, _ = app._layout(h, w)
    return [ln[lw + 2:lw + 2 + rw] for ln in lines]


class ModelTest(Base):
    def calls(self):
        return [c["argv"] for c in self.fx.argv_calls() if c["argv"][-1:] == ["/context"]]

    def test_context_start_with_a_model_is_cached_apart(self):
        default = sources.context_start(self.server)
        self.assertEqual(default["max"], F.CTX_MAX)
        d = sources.context_start(self.server, model=SONNET)
        self.assertEqual((d["model"], d["max"]), (SONNET, 300000))
        self.assertEqual(self.calls()[-1], sources.context_args(SONNET))
        self.assertIn("--model", self.calls()[-1])
        sources.reset_memo()
        self.assertEqual(sources.context_start(self.server, model=SONNET)["max"], 300000)
        self.assertEqual(sources.context_start(self.server)["max"], F.CTX_MAX)
        self.assertEqual(len(self.calls()), 2)   # each from its own cache file
        self.changed()

    def test_bad_model_never_runs(self):
        for bad in ("-x", "a b", "", "x;y", "--model"):
            self.assertIs(sources.context_start(self.server, model=bad), M.UNKNOWN)
            self.assertFalse(sources._allowed(sources.context_args("ok")[:5] + [
                "--model", bad] + sources.context_args()[5:]))
        self.assertTrue(sources._allowed(sources.context_args(SONNET)))
        self.assertEqual(self.calls(), [])

    def test_cli_context_start_model(self):
        code, out = run(["context-start", "--dir", self.server, "--model", SONNET])
        self.assertEqual(code, 0)
        self.assertIn("/ 300k tokens", out)
        self.assertIn(SONNET, out)
        code, _ = run(["context-start", "--dir", self.server, "--model", "a b"])
        self.assertEqual(code, 1)
        self.changed()

    def test_session_model_from_the_transcript(self):
        path = os.path.join(self.fx.root, "t.jsonl")
        recs = [{"type": "assistant", "message": {"model": "claude-opus-5-5[1m]"}},
                {"type": "assistant", "isSidechain": True, "message": {"model": "x-side"}},
                {"type": "assistant", "message": {"model": "<synthetic>"}},
                {"type": "user", "message": {"model": "not-a-reply"}}]
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(r) for r in recs) + "\n")
        self.assertEqual(sources.session_model(path), "claude-opus-5-5")
        with open(path, "a") as f:
            f.write(json.dumps({"type": "assistant", "message": {"model": SONNET}}) + "\n")
        self.assertEqual(sources.session_model(path), SONNET)
        self.assertIsNone(sources.session_model(os.path.join(self.fx.root, "none.jsonl")))

    def test_inventory_session_measures_with_its_model(self):
        with mock.patch.object(sources, "session_model", lambda t: SONNET):
            data = run_json(["inventory", "--session", F.SID_HOME, "--json"])
        self.assertEqual(data["max"], 300000)
        self.assertTrue(any("--model" in a and SONNET in a for a in self.calls()))
        self.changed()

    def test_tui_session_view_measures_with_its_model(self):
        with mock.patch.object(sources, "session_model", lambda t: SONNET):
            app = tui.App(self.home, loader=tui.Loader(context=True))
            select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
            inv = app.inventory()[0]
        self.assertEqual(inv.max, 300000)
        self.assertTrue(any("--model" in a and SONNET in a for a in self.calls()))
        self.changed()


class WindowGuessTest(unittest.TestCase):
    def ctx(self, mx):
        return M.ContextStart(dir="/x", total=20000, max=mx, model="m",
                              categories=[("Autocompact buffer", 33000, "buffer")])

    def inv(self, c, compacts, tokens=300000):
        inv = M.Inventory(mode="session", dir="/x", name="s", max=c.max)
        conv = {"turns": [{"model": "m", "tokens": tokens}], "compacts": compacts}
        inventory._session_limit(inv, c, conv)
        return inv

    def test_early_compaction_means_a_smaller_window(self):
        inv = self.inv(self.ctx(1000000), [{"pre": 367999, "trigger": "auto"}])
        self.assertIsNone(inv.max)
        self.assertEqual(inv.max_why, "it compacted at 368k, early for 1M")
        self.assertIn("about 401k", " ".join(inv.notes))

    def test_compaction_near_the_end_keeps_the_window(self):
        for compacts in ([{"pre": 367999, "trigger": "auto"}],
                         [{"pre": 100000, "trigger": "manual"}], []):
            inv = self.inv(self.ctx(400000), compacts)
            self.assertEqual(inv.max, 400000)
            self.assertIn("with the model of the session's last reply", " ".join(inv.notes))


class RepoBase(Base):
    """A git repository outside HOME: main checkout, a subfolder and two linked
    worktrees (one inside .claude/worktrees, one elsewhere), .git read only."""

    def setUp(self):
        super().setUp()
        r = self.repo = os.path.realpath(os.path.join(self.fx.root, "repo"))
        os.makedirs(os.path.join(r, ".git", "worktrees", "w"))
        os.makedirs(os.path.join(r, "sub", "deeper"))
        self.wt = os.path.join(r, ".claude", "worktrees", "w")
        self.wt2 = os.path.realpath(os.path.join(self.fx.root, "wt2"))
        for wt, name in ((self.wt, "w"), (self.wt2, "w2")):
            gd = os.path.join(r, ".git", "worktrees", name)
            os.makedirs(gd, exist_ok=True)
            os.makedirs(os.path.join(wt, "sub"))
            with open(os.path.join(gd, "commondir"), "w") as f:
                f.write("../..\n")
            with open(os.path.join(wt, ".git"), "w") as f:
                f.write("gitdir: %s\n" % gd)
        self.sm = os.path.join(r, "mod")   # a submodule: no commondir
        os.makedirs(os.path.join(r, ".git", "modules", "mod"))
        os.makedirs(self.sm)
        with open(os.path.join(self.sm, ".git"), "w") as f:
            f.write("gitdir: ../.git/modules/mod\n")
        self.local = os.path.join(r, ".claude", "settings.local.json")
        self.changed()

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(data, f)
        self.changed()


class RepoSettingsTest(RepoBase):
    def test_git_root(self):
        r = self.repo
        for d, root in ((r, r), (os.path.join(r, "sub", "deeper"), r), (self.wt, r),
                        (os.path.join(self.wt, "sub"), r), (self.wt2, r),
                        (os.path.join(self.wt2, "sub"), r), (self.sm, self.sm),
                        (self.fx.root, None)):
            self.assertEqual(sources.git_root(d), root, d)
        self.assertEqual(sources.project_key(self.wt2), r)
        self.assertEqual(sources.project_key(self.fx.root), os.path.realpath(self.fx.root))
        self.assertEqual(mcpswitch.project_key(os.path.join(self.wt, "sub")), r)

    def test_repository_local_settings_win(self):
        here = os.path.join(self.wt2, ".claude", "settings.local.json")
        self.write(here, {"skillOverrides": {"init": "on", "loop": "off"},
                          "enabledPlugins": {"a@m": True}})
        layer = sources.read_settings_layers(self.wt2)[M.LAYER_LOCAL]
        self.assertEqual(layer.skill_overrides, {"init": "on", "loop": "off"})
        self.assertIsNone(layer.root_path)
        self.assertEqual(profiles.settings_path(self.wt2), here)
        self.write(self.local, {"skillOverrides": {"init": "off"},
                                "enabledPlugins": {"b@m": False}})
        for d in (self.wt2, os.path.join(self.wt, "sub"), os.path.join(self.repo, "sub")):
            layer = sources.read_settings_layers(d)[M.LAYER_LOCAL]
            self.assertEqual(layer.path, self.local)
            self.assertEqual(layer.skill_overrides["init"], "off")   # the repository's wins
            self.assertEqual(layer.enabled_plugins["b@m"], False)
            self.assertEqual(profiles.settings_path(d), self.local)
        self.assertEqual(sources.read_settings_layers(self.wt2)[M.LAYER_LOCAL]
                         .skill_overrides, {"init": "off", "loop": "off"})
        # The main checkout reads its own file once.
        layer = sources.read_settings_layers(self.repo)[M.LAYER_LOCAL]
        self.assertIsNone(layer.root_path)
        self.assertEqual(layer.skill_overrides, {"init": "off"})

    def test_claude_json_entry_of_the_repository(self):
        cj = sources.claude_json_path()
        with open(cj) as f:
            data = json.load(f)
        data["projects"][self.repo] = {"disabledMcpServers": ["claude.ai Notion"]}
        self.write(cj, data)
        for d in (self.wt, self.wt2, os.path.join(self.repo, "sub")):
            self.assertEqual(sources.disabled_mcp_servers(d), {"claude.ai Notion"})
            self.assertEqual(mcpswitch.disabled_in(data, d), ["claude.ai Notion"])

    def test_fingerprint_follows_the_repository(self):
        before = sources.context_fingerprint(self.wt)
        self.write(self.local, {"skillOverrides": {"init": "off"}})
        after = sources.context_fingerprint(self.wt)
        self.assertNotEqual(before, after)
        cj = sources.claude_json_path()
        with open(cj) as f:
            data = json.load(f)
        data["projects"][self.repo] = {"disabledMcpServers": ["x"]}
        self.write(cj, data)
        self.assertNotEqual(after, sources.context_fingerprint(self.wt))


class BadgeOnceTest(RepoBase):
    """The left pane's 'turned off here' lines are not repeated under a worktree."""

    def badge_owners(self, badges):
        items = tui.left_items([M.Project(path=p, encoded="", exists=True) for p in badges], [], self.home, badges)
        out, at = [], None
        for it in items:
            at = it["project"].path if it["kind"] == "project" else at
            if it.get("badge"):
                out.append(at)
        return out

    def test_worktree(self):
        off = ([], ["a", "b"])
        self.assertEqual(self.badge_owners({self.wt: off, self.repo: off, self.wt2: off}),
                         [self.repo])
        # its own difference, or a repository that is not listed: shown
        self.assertEqual(self.badge_owners({self.repo: off, self.wt: ([], ["a"])}),
                         [self.repo, self.wt])
        self.assertEqual(self.badge_owners({self.wt: off}), [self.wt])
        self.assertEqual(self.badge_owners({self.repo: "", self.wt: off}), [self.wt])


class SharedWriteNoteTest(RepoBase):
    """A write from a worktree that lands in the repository's files says so."""

    def test_notes(self):
        self.assertEqual(tui.shared_write_notes(self.repo, {"skill", "mcp"}), [])
        self.assertEqual(tui.shared_write_notes(self.fx.root, {"skill", "mcp"}), [])
        # no repository settings.local.json yet: the worktree's own file is written
        self.assertEqual(tui.shared_write_notes(self.wt2, {"skill"}), [])
        mcp = tui.shared_write_notes(self.wt2, {"mcp"})
        self.assertEqual(len(mcp), 1)
        self.assertIn("MCP: also changes every worktree of", mcp[0])
        self.write(self.local, {"skillOverrides": {"loop": "off"}})
        skill = tui.shared_write_notes(self.wt2, {"skill"})
        self.assertEqual(len(skill), 1)
        self.assertIn("every worktree of %s (its settings.local.json)" % self.repo, skill[0])
        self.assertEqual(tui.shared_write_notes(self.wt2, {"plugin"}), [])


class ShareTest(Base):
    """Each row's share of the context window."""

    def project_app(self):
        app = tui.App(self.home, loader=tui.Loader(context=True))
        select_item(app, "project", lambda it: it["project"].path == self.server)
        return app

    def test_percent_text(self):
        self.assertEqual(inventory.percent_text(20800, 400000), "5.2%")
        self.assertEqual(inventory.percent_text(239600, 400000), "59.9%")
        self.assertEqual(inventory.percent_text(120, 400000), "<0.1%")
        self.assertEqual(inventory.percent_text(0, 400000), "0.0%")
        self.assertEqual(inventory.percent_text(None, 400000), "")
        self.assertEqual(inventory.percent_text(5, None), "")

    def test_tui_columns_at_80_100_120(self):
        app = self.project_app()
        for w in (80, 100, 120):
            r = right(app, H, w)
            head = r[4]
            rows = [x for x in r[5:] if x.strip()]
            system = next(x for x in rows if "System (5)" in x)
            if w == 80:   # too narrow: the share goes first, the rest stays
                self.assertNotIn("%", head)
                self.assertRegex(system, r"5\.2k$")
                continue
            self.assertIn("note" if w == 120 else "tokens", head)
            col = head.index("%") + 1
            self.assertRegex(system, r"  5\.2k   1\.3% ")
            for x in rows:   # the share ends under the "%" of the header
                m = re.search(r"(\d+\.\d|<0\.1)%", x)
                if m:
                    self.assertEqual(m.end(), col, (w, x))
            agents = next(x for x in rows if "Agents (3)" in x)
            self.assertIn(" 158  <0.1% ", agents)
            for x in r[1:]:
                self.assertEqual(tui.dwidth(x), app._layout(H, w)[1], (w, x))

    def test_no_window_no_column(self):
        inv = resolve.inventory(self.server, M.UNKNOWN)
        self.assertIsNone(inv.max)
        lay = tui.inv_rows(inv, [], 120)[1]
        self.assertFalse(lay["pct"])
        self.assertNotIn("%", tui.inv_header(lay, 120))
        data = inventory.inventory_json(inv)
        self.assertIsNone(data["percent"])
        self.assertTrue(all(n["percent"] is None for n in data["nodes"]))

    def test_cli_text_and_json(self):
        code, out = run(["inventory", "--dir", self.server])
        self.assertEqual(code, 0)
        self.assertRegex(out, r"\nname +state +tokens +%  note\n")
        self.assertRegex(out, r"\nSystem \(5\) +at start +5\.2k   1\.3%  16k more when used")
        self.assertRegex(out, r"\n  Autocompact buffer +reserved +33k   8\.2%  kept free")
        data = run_json(["inventory", "--dir", self.server, "--json"])
        self.assertEqual(data["max"], F.CTX_MAX)
        self.assertEqual(data["percent"], round(100.0 * F.CTX_TOTAL / F.CTX_MAX, 1))
        system = next(n for n in data["nodes"] if n["group"] == "system")
        self.assertEqual(system["percent"], round(100.0 * system["tokens"] / F.CTX_MAX, 1))
        buf = next(k for k in system["children"] if k["name"] == "Autocompact buffer")
        self.assertEqual(buf["percent"], 8.2)
        self.changed()


if __name__ == "__main__":
    unittest.main()
