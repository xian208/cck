"""Unused plugins: resolve.unused_candidates, cck unused, the TOOLS section
of the TUI and the "used" mark of invoked skills in the session tree."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, run, run_json

from cck import model as M
from cck import resolve, sources, tui

MWG = "modern-web-guidance@" + F.MKT     # on, never used, 696 tokens
CMM = "claude-md-management@" + F.MKT    # on, never used, 177 tokens
MYST = "mystery-kit@" + F.MKT            # on, never used, details fail: tokens unknown
GOPLS = "gopls-lsp@" + F.MKT             # on, never used, LSP only (0 tokens, no skills)
NOV3 = 1793692800000                     # 2026-11-03T08:00:00Z
OCT20 = 1792483200000                    # 2026-10-20T08:00:00Z

EXTRA = {   # id -> (tokens text or None for "details fails", skills, lsp, lastUsedAt)
    MWG: ("696", ["web-perf", "web-a11y"], 0, NOV3),
    CMM: ("177", ["md-audit"], 0, OCT20),
    MYST: (None, ["mystery"], 0, OCT20),
    GOPLS: ("0", [], 1, OCT20),
}


def _rw_json(path, change):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    change(data)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def add_unused(fx):
    """Install the EXTRA plugins in the fake HOME (on in user settings,
    pluginUsage 0) and give the account-synced learning-kit 0 uses too."""
    cache = fx.path(".claude", "plugins", "cache", F.MKT)
    records, listed, details = {}, [], {}
    for pid, (tok, skills, lsp, last) in EXTRA.items():
        name = pid.split("@")[0]
        path = os.path.join(cache, name, "1.0.0")
        os.makedirs(path)
        for s in skills:
            F._skill_md(os.path.join(path, "skills", s), s, "Fake %s skill." % s)
        records[pid] = [{"scope": "user", "installPath": path, "version": "1.0.0",
                         "installedAt": "2026-10-20T08:00:00.000Z",
                         "lastUpdated": "2026-10-20T08:00:00.000Z"}]
        listed.append({"id": pid, "version": "1.0.0", "scope": "user", "enabled": True,
                       "installPath": path, "installedAt": "2026-10-20T08:00:00.000Z",
                       "lastUpdated": "2026-10-20T08:00:00.000Z"})
        if tok is not None:
            details[name] = F._details_text(name, "1.0.0", pid, skills, tok, lsp=lsp)
    _rw_json(fx.path(".claude", "plugins", "installed_plugins.json"),
             lambda d: d["plugins"].update(records))

    def data(d):
        d["plugin_list"] += listed
        d["details"].update(details)
    _rw_json(fx.data_path, data)
    _rw_json(fx.path(".claude", "settings.json"),
             lambda d: d["enabledPlugins"].update({pid: True for pid in EXTRA}))

    def usage(d):
        for pid, (_, _, _, last) in EXTRA.items():
            d["pluginUsage"][pid] = {"usageCount": 0, "lastUsedAt": last,
                                     "lastUsedNumStartups": 1}
        d["pluginUsage"][F.LEARNING_KIT]["usageCount"] = 0
    _rw_json(fx.path(".claude.json"), usage)


class UnusedBase(Base):
    def setUp(self):
        super().setUp()
        add_unused(self.fx)
        self.changed()


class ResolveTest(UnusedBase):
    def test_candidates_sorted_by_tokens(self):
        cands = resolve.unused_candidates(self.home)
        self.assertEqual([c.plugin.id for c in cands], [MWG, CMM, MYST])
        self.assertEqual([c.tokens for c in cands][:2], [696, 177])
        self.assertIs(cands[2].tokens, M.UNKNOWN)
        self.assertEqual(resolve.unused_total(cands), (873, 1))

    def test_lsp_and_account_excluded(self):
        ids = [c.plugin.id for c in resolve.unused_candidates(self.home)]
        self.assertNotIn(GOPLS, ids)
        self.assertNotIn(F.LEARNING_KIT, ids)
        # Off plugins with 0 uses (lua-lsp, context7 in ~) are not candidates.
        self.assertNotIn(F.LUA, ids)
        self.assertNotIn(F.CONTEXT7, ids)

    def test_only_plugins_on_in_the_directory(self):
        # context7 is off in ~ (local) but on in the runner directory; it has
        # no skills and 0 tokens, so it is still not a candidate.
        ids = [c.plugin.id for c in resolve.unused_candidates(self.runner)]
        self.assertEqual(ids, [MWG, CMM, MYST])

    def test_usage_last_is_iso(self):
        u = sources.usage()["plugins"][MWG]
        self.assertEqual(u.last, "2026-11-03T08:00:00Z")
        self.assertEqual(u.last_used_ms, NOV3)

    def test_usage_last_unknown(self):
        _rw_json(self.fx.path(".claude.json"),
                 lambda d: d["pluginUsage"][MWG].pop("lastUsedAt"))
        self.changed()
        self.assertIs(sources.usage()["plugins"][MWG].last, M.UNKNOWN)
        _, out = run(["unused", "--dir", self.home])
        line = next(x for x in out.splitlines() if "modern-web-guidance" in x)
        self.assertIn("unk", line)

    def test_invoked_skills(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        self.assertEqual(sources.invoked_skills(t), set(F.INVOKED[F.SID_HOME]))
        t2 = self.fx.transcript(self.server, F.SID_BG)
        self.assertEqual(sources.invoked_skills(t2), set())
        self.assertIs(sources.invoked_skills(self.fx.path("nope.jsonl")), M.UNKNOWN)


class CliTest(UnusedBase):
    def test_last_column_named_installed_or_last(self):
        code, out = run(["unused", "--dir", self.home])
        self.assertEqual(code, 0)
        head = next(x for x in out.splitlines() if x.lstrip().startswith("plugin"))
        for col in ("plugin", "tokens", "skills", "installed/last", "src"):
            self.assertIn(col, head)
        self.assertNotIn("last used", out)
        line = next(x for x in out.splitlines() if "modern-web-guidance" in x)
        self.assertIn("2026-11-03", line)
        self.assertIn("696", line)
        names = [n for n in ("modern-web-guidance", "claude-md-management", "mystery-kit")
                 if n in out]
        self.assertEqual(sorted(names, key=out.index),
                         ["modern-web-guidance", "claude-md-management", "mystery-kit"])

    def test_cli_total_line(self):
        _, out = run(["unused", "--dir", self.home])
        self.assertIn("total: ~873 tokens per session (+1 unknown)", out)
        self.assertNotIn("gopls-lsp", out)

    def test_cli_json(self):
        data = run_json(["unused", "--dir", self.home, "--json"])
        self.assertEqual([c["id"] for c in data["candidates"]], [MWG, CMM, MYST])
        self.assertEqual(data["candidates"][2]["tokens"], "unknown")
        self.assertEqual(data["candidates"][0]["installed_or_last"], "2026-11-03T08:00:00Z")
        self.assertEqual(data["total"], {"tokens": 873, "unknown": 1})


class TuiTest(UnusedBase):
    """The TUI's Unused plugins tool became TOOLS -> Switches
    (test_tui_switches); only the TOOLS section is checked here."""
    W, H = 110, 30

    def test_tools_section_in_left_pane(self):
        app = tui.App(self.home)
        kinds = [it["kind"] for it in app.items]
        self.assertIn("tool", kinds)
        heads = [it["text"].strip() for it in app.items if it["kind"] == "header"]
        self.assertEqual(heads, ["PROJECTS", "SESSIONS", "TOOLS"])
        screen = "\n".join(app.render(self.H, self.W))
        self.assertIn("Switches", screen)
        self.assertNotIn("Unused plugins", screen)


class SessionUsedTest(Base):
    def detail(self):
        return next(d for d in resolve.session_details()
                    if d.session.session_id == F.SID_HOME)

    def test_tree_leaf_used_flag(self):
        d = self.detail()
        leaves = {x.title: x for x in d.leaves}
        self.assertTrue(leaves["vercel-react-best-practices"].used)
        self.assertFalse(leaves["simplify"].used)
        self.assertFalse(leaves["superpowers:writing-plans"].used)
        self.assertEqual(sorted(d.invoked), sorted(F.INVOKED[F.SID_HOME]))


if __name__ == "__main__":
    unittest.main()
