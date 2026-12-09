"""MCP overview: sources.mcp_auth_cache / project_mcp / mcp_instruction_names,
resolve.mcp_table, cck mcp, the MCP servers group of the project view.
MCP instruction text is never shown or kept, and .credentials.json is never
opened."""

import builtins
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, each_row, goto, run, run_json, select_item  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


def by_name(rows):
    return {r[0]: r for r in rows}


class SourcesTest(Base):
    def test_auth_cache_flagged_date(self):
        cache = sources.mcp_auth_cache()
        self.assertEqual(set(cache), set(F.MCP_AUTH))
        self.assertTrue(cache["plugin:context7:context7"].startswith(F.MCP_AUTH_DATE))
        rows = by_name(resolve.mcp_table(self.server))
        self.assertEqual(rows["context7"][2], "needs auth (flagged %s)" % F.MCP_AUTH_DATE)
        self.assertEqual(rows[F.MCP_LOCAL][2], "·")

    def test_auth_cache_missing_or_broken(self):
        os.remove(self.fx.path(".claude", "mcp-needs-auth-cache.json"))
        self.changed()
        self.assertEqual(sources.mcp_auth_cache(), {})
        with open(self.fx.path(".claude", "mcp-needs-auth-cache.json"), "w") as f:
            f.write("{broken")
        self.changed()
        self.assertIs(sources.mcp_auth_cache(), M.UNKNOWN)
        for row in resolve.mcp_table(self.server):
            self.assertEqual(row[2], "unk")   # not "·": the cache could not be read

    def test_mcp_json_disabled_filtered(self):
        names = sources.project_mcp(self.server)
        self.assertIn("pg", names)
        self.assertIn(F.MCP_LOCAL, names)
        self.assertIn("newdb", names)        # not answered yet: still listed
        self.assertNotIn("redis", names)     # disabledMcpjsonServers
        rows = by_name(resolve.mcp_table(self.server))
        self.assertNotIn("redis", rows)
        self.assertIn("not approved", rows["newdb"][1])
        self.assertNotIn("not approved", rows["pg"][1])
        # A project with no .mcp.json and no servers of its own.
        self.assertEqual(sources.project_mcp(self.runner), [F.MCP_USER])

    def test_mcp_json_disabled_in_settings(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            disabledMcpjsonServers=["pg"])
        self.changed()
        self.assertNotIn("pg", sources.project_mcp(self.server))

    def test_instruction_names(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        self.assertEqual(sources.mcp_instruction_names(t), set(F.MCP_INSTRUCTIONS))
        self.assertEqual(sources.mcp_instruction_names(
            self.fx.transcript(self.server, F.SID_BG)), set())
        self.assertIs(sources.mcp_instruction_names(self.fx.path("nope.jsonl")), M.UNKNOWN)


class ResolveTest(Base):
    def test_plugin_servers_only_when_plugin_on(self):
        # context7 is turned off in ~ (local settings), on in the server project.
        self.assertIn("context7", by_name(resolve.mcp_table(self.server)))
        home = by_name(resolve.mcp_table(self.home))
        self.assertNotIn("context7", home)
        # design is flagged in the auth cache but not installed: no row.
        self.assertFalse(any("design" in n for n in list(home) + list(
            by_name(resolve.mcp_table(self.server)))))
        self.assertEqual(by_name(resolve.mcp_table(self.server))["context7"][1],
                         "plugin context7")

    def test_connector_names_from_transcript(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        rows = by_name(resolve.mcp_table(self.home, transcript=t))
        self.assertEqual(rows["claude.ai Notion"][1], "claude.ai connector")
        self.assertEqual(rows["claude.ai Notion"][3], "loaded")
        self.assertEqual(rows["easel"][3], "loaded")
        self.assertEqual(rows[F.MCP_USER][3], "unk")   # no record is not "not loaded"

    def test_last_session_states(self):
        t = self.fx.transcript(self.server, F.SID_BG)
        rows = by_name(resolve.mcp_table(self.server, transcript=t))
        self.assertEqual(rows["context7"][3], "failed")
        self.assertEqual(rows["playwright"][3], "pending")   # known only from the session
        self.assertEqual(rows[F.MCP_LOCAL][3], "loaded")      # one of its tools was listed
        self.assertEqual(rows["pg"][3], "unk")

    def test_no_transcript_is_unk(self):
        for row in resolve.mcp_table(self.runner):
            self.assertEqual(row[3], "unk")

    def test_origins(self):
        rows = by_name(resolve.mcp_table(self.server))
        self.assertIn("local", rows[F.MCP_LOCAL][1])
        self.assertIn(".mcp.json", rows["pg"][1])
        self.assertIn("user", rows[F.MCP_USER][1])

    def test_unreadable_claude_json_is_a_row(self):
        with open(self.fx.path(".claude.json"), "w") as f:
            f.write("{broken")
        self.changed()
        rows = resolve.mcp_table(self.server)
        self.assertTrue(any(r[0] is M.UNKNOWN for r in rows))
        self.assertIn("pg", by_name(rows))   # .mcp.json is still read


class CliTest(Base):
    def test_cli_table(self):
        code, out = run(["mcp", "--dir", self.server])
        self.assertEqual(code, 0)
        head = next(x for x in out.splitlines() if x.lstrip().startswith("server"))
        for col in ("server", "from", "auth", "last session"):
            self.assertIn(col, head)
        line = next(x for x in out.splitlines() if x.startswith("context7 "))
        self.assertIn("plugin context7", line)
        self.assertIn("needs auth (flagged %s)" % F.MCP_AUTH_DATE, line)
        self.assertNotIn("redis", out)

    def test_cli_json(self):
        data = run_json(["mcp", "--dir", self.server, "--json"])
        self.assertEqual(data["dir"], self.server)
        c7 = next(s for s in data["servers"] if s["name"] == "context7")
        self.assertEqual(c7["from"], "plugin context7")
        self.assertTrue(c7["auth_flagged"].startswith(F.MCP_AUTH_DATE))
        local = next(s for s in data["servers"] if s["name"] == F.MCP_LOCAL)
        self.assertIsNone(local["auth_flagged"])


class TuiTest(Base):
    W, H = 110, 40

    def project_app(self, d):
        app = tui.App(d)
        select_item(app, "project", lambda it: os.path.realpath(it["project"].path)
                    == os.path.realpath(d))
        app.focus = "right"
        return app

    def test_project_mcp_group(self):
        app = self.project_app(self.server)
        rows = app.right_rows(self.W)
        grp = [r for r in rows if r["kind"] == "node" and r["node"].name == "MCP servers"]
        self.assertEqual(len(grp), 1)
        n = len(resolve.mcp_table(self.server))
        self.assertIn("MCP servers (%d)" % n, grp[0]["text"])
        goto(app, "MCP servers", width=self.W)
        app.handle_key("enter")
        mrows = [r for r in app.right_rows(self.W) if r["kind"] == "node"]
        self.assertEqual(len(mrows), n)
        c7 = goto(app, "MCP servers", "context7", width=self.W)
        self.assertIn("plugin context7", c7["node"].note)
        self.assertIn("sign-in", c7["text"] + c7["node"].note)
        app.render(self.H, self.W)
        self.assertIn(F.MCP_AUTH_DATE, app.detail_text(self.W))
        app.handle_key("e")
        text = "\n".join(app.overlay[1])
        self.assertIn("plugin context7", text)
        self.assertIn(F.MCP_AUTH_DATE, text)
        app.overlay = None
        app.handle_key("left")
        self.assertEqual(app.inv_path(), [])

    def test_widths(self):
        app = self.project_app(self.server)
        goto(app, "MCP servers", width=self.W)
        app.handle_key("enter")
        for w in (40, 60, 80, 100, 130):
            for r in app.right_rows(w):
                self.assertLessEqual(tui.dwidth(r["text"]), w, (w, r["text"]))
            for line in app.render(24, w):
                self.assertEqual(tui.dwidth(line), w, (w, line))


class PrivacyTest(Base):
    def outputs(self):
        texts = [run(["mcp", "--dir", d])[1] for d in (self.home, self.server)]
        texts += [run(["mcp", "--dir", d, "--json"])[1] for d in (self.home, self.server)]
        app = tui.App(self.home)
        select_item(app, "project", lambda it: os.path.realpath(it["project"].path)
                    == os.path.realpath(self.home))
        app.focus = "right"
        for path, r in each_row(app, 110):
            if path[:1] == ["mcp"] or r["node"].kind == "server":
                texts.append("\n".join(app.render(40, 110)))
                app.handle_key("e")
                texts.append("\n".join(app.overlay[1]))
                app.overlay = None
        return texts

    def test_never_reads_credentials(self):
        opened = []
        real_open, real_os_open = builtins.open, os.open

        def spy_open(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        def spy_os_open(path, *a, **k):
            opened.append(str(path))
            return real_os_open(path, *a, **k)

        with mock.patch("builtins.open", spy_open), mock.patch("os.open", spy_os_open):
            texts = self.outputs()
        self.assertTrue(any(p.endswith("mcp-needs-auth-cache.json") for p in opened))
        self.assertFalse([p for p in opened if p.endswith(".credentials.json")])
        for text in texts:
            self.assertNotIn(F.CRED_SECRET, text)

    def test_instruction_text_never_shown(self):
        for text in self.outputs():
            self.assertNotIn(F.MCP_SECRET, text)
        cache = self.fx.path(".cache", "cck")
        for root, _, files in os.walk(cache):
            for name in files:
                with open(os.path.join(root, name), "rb") as f:
                    self.assertNotIn(F.MCP_SECRET.encode(), f.read())


if __name__ == "__main__":
    unittest.main()
