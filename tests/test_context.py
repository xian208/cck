"""Session context composition: sources.context_parts, resolve.context_table,
cck context and the Context group of the session tree. Only sizes (chars)
are ever shown: never the text of CLAUDE.md, skill listings, MCP
instructions or agent descriptions."""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, each_row, goto, run, run_json, select_item  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402

SECRET = "SECRET-claude-md-77e1"
AGENT_SECRET = "SECRET-agent-line-4c2d"
# CLAUDE.md as written on disk; Claude Code records it trimmed.
CLAUDE_MD = "# Project rules\n\n" + SECRET + "\n" + "x" * 200 + "\n"


def _instructions(files, cwd, n):
    return {"parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
            "attachment": {"type": "instructions", "files": [
                {"path": p, "type": t, "content": c} for p, t, c in files]},
            "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:05:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": F.SID_HOME, "version": F.CC_VERSION}


def _agents(added, removed, initial, cwd, n):
    return {"parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
            "attachment": {"type": "agent_listing_delta",
                           "addedTypes": [t for t, _ in added],
                           "addedLines": [line for _, line in added],
                           "builtInTypes": [], "builtInPluginTypes": [],
                           "removedTypes": list(removed), "isInitial": initial,
                           "showConcurrencyNote": True},
            "uuid": "u-%d" % n, "timestamp": "2026-12-01T10:06:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": F.SID_HOME, "version": F.CC_VERSION}


AGENTS = [("Explore", "- Explore: " + AGENT_SECRET + " a" * 30),
          ("Plan", "- Plan: " + AGENT_SECRET),
          ("old-agent", "- old-agent: gone later")]


class ContextBase(Base):
    def setUp(self):
        super().setUp()
        self.md = os.path.join(self.home, "CLAUDE.md")
        self.mem = self.fx.path(".claude", "projects", F.encode_path(self.home),
                                "memory", "MEMORY.md")
        with open(self.md, "w", encoding="utf-8") as f:
            f.write(CLAUDE_MD)
        os.makedirs(os.path.dirname(self.mem), exist_ok=True)
        with open(self.mem, "w", encoding="utf-8") as f:
            f.write("- note\n")
        self.t = self.fx.transcript(self.home, F.SID_HOME)
        with open(self.t, "a", encoding="utf-8") as f:
            for rec in [
                # before a compaction: an older, longer CLAUDE.md and the memory
                _instructions([(self.md, "Project", "old " * 500),
                               (self.mem, "AutoMem", "- note")], self.home, 900),
                _agents(AGENTS, [], True, self.home, 901),
                _agents([], ["old-agent"], False, self.home, 902),
                # resent after the compaction: the last one counts
                _instructions([(self.md, "Project", CLAUDE_MD.strip())], self.home, 903),
            ]:
                f.write(json.dumps(rec) + "\n")
        self.changed()

    def kinds(self, parts):
        out = {}
        for p in parts:
            out.setdefault(p["kind"], []).append(p)
        return out


class SourcesTest(ContextBase):
    def test_last_instructions_wins(self):
        parts = self.kinds(sources.context_parts(self.t))
        md = parts["CLAUDE.md"]
        self.assertEqual([(p["source"], p["chars"]) for p in md],
                         [(self.md, len(CLAUDE_MD.strip()))])

    def test_other_parts(self):
        parts = self.kinds(sources.context_parts(self.t))
        skills = parts["skills"]
        self.assertEqual(len(skills), 1)
        names = F.LOADED[F.SID_HOME]
        self.assertIn("%d entries" % len(names), skills[0]["source"])
        self.assertGreater(skills[0]["chars"], 0)
        mcp = parts["MCP"]
        self.assertEqual(len(mcp), 1)
        self.assertIn("%d instruction blocks" % len(F.MCP_INSTRUCTIONS), mcp[0]["source"])
        self.assertEqual(mcp[0]["chars"], sum(len("## %s\n%s" % (x, F.MCP_SECRET))
                                             for x in F.MCP_INSTRUCTIONS))
        agents = parts["agents"]
        self.assertIn("2 agent types", agents[0]["source"])   # old-agent removed
        self.assertEqual(agents[0]["chars"], sum(len(x) for _, x in AGENTS[:2]))

    def test_no_content_kept(self):
        text = json.dumps(sources.context_parts(self.t))
        for s in (SECRET, AGENT_SECRET, F.MCP_SECRET):
            self.assertNotIn(s, text)

    def test_unreadable_is_unknown(self):
        self.assertIs(sources.context_parts(self.fx.path("nope.jsonl")), M.UNKNOWN)
        # a transcript with only a skill listing: no CLAUDE.md, MCP or agent rows
        old = sources.context_parts(self.fx.transcript(self.home, F.SID_OLD))
        self.assertEqual([p["kind"] for p in old], ["skills"])


class ResolveTest(ContextBase):
    def row(self, rows, kind):
        return next(r for r in rows if r[0] == kind)

    def test_unchanged(self):
        rows = resolve.context_table(self.t)
        k, src, chars, now = self.row(rows, "CLAUDE.md")
        self.assertEqual((src, chars, now), (self.md, len(CLAUDE_MD.strip()),
                                             len(CLAUDE_MD.strip())))
        self.assertIsNone(self.row(rows, "skills")[3])
        self.assertFalse(resolve.context_changed(self.row(rows, "CLAUDE.md")))

    def test_sorted_largest_first(self):
        rows = resolve.context_table(self.t)
        sizes = [r[2] for r in rows]
        self.assertEqual(sizes, sorted(sizes, reverse=True))

    def test_session_object(self):
        d = self.detail(F.SID_HOME)
        self.assertEqual(resolve.context_table(d.session), resolve.context_table(self.t))

    def test_missing_file_is_unknown(self):
        os.remove(self.md)
        self.changed()
        row = self.row(resolve.context_table(self.t), "CLAUDE.md")
        self.assertIs(row[3], M.UNKNOWN)
        self.assertFalse(resolve.context_changed(row))

    def test_changed_since_session(self):
        with open(self.md, "a", encoding="utf-8") as f:
            f.write("one more rule\n")
        self.changed()
        row = self.row(resolve.context_table(self.t), "CLAUDE.md")
        self.assertEqual(row[3], len(CLAUDE_MD.strip()) + len("\none more rule"))
        self.assertTrue(resolve.context_changed(row))
        code, out = run(["context", F.SID_HOME[:8]])
        line = next(x for x in out.splitlines() if x.startswith("CLAUDE.md"))
        self.assertIn("changed", line)
        app = TuiTest.session_app(self)
        grp = goto(app, "CLAUDE.md", width=110)
        self.assertIn("1 changed", grp["text"])
        app.handle_key("enter")
        row = app.selected_row()
        self.assertIn("changed since the session started", row["text"])
        panel = app.detail_text(400)
        self.assertIn("a new session reads the new text", panel)
        self.assertNotIn("! ", panel)


class CliTest(ContextBase):
    def test_unit_is_chars(self):
        code, out = run(["context", F.SID_HOME[:8]])
        self.assertEqual(code, 0)
        head = next(x for x in out.splitlines() if x.startswith("kind"))
        self.assertIn("chars", head)
        self.assertNotIn("token", out.lower())
        data = run_json(["context", F.SID_HOME, "--json"])
        self.assertEqual(data["unit"], "chars")
        self.assertNotIn("token", json.dumps(data).lower())
        md = next(p for p in data["parts"] if p["kind"] == "CLAUDE.md")
        self.assertEqual((md["source"], md["chars"], md["file_now"], md["changed"]),
                         (self.md, len(CLAUDE_MD.strip()), len(CLAUDE_MD.strip()), False))
        self.assertEqual(data["total"], sum(p["chars"] for p in data["parts"]))

    def test_cli_sorted_and_unchanged(self):
        code, out = run(["context", F.SID_HOME[:8]])
        lines = out.splitlines()
        i = next(i for i, x in enumerate(lines) if x.startswith("kind"))
        body = []
        for x in lines[i + 1:]:
            if not x.strip():
                break
            body.append(x)
        kinds = [x.split()[0] for x in body]
        self.assertEqual(set(kinds), {"CLAUDE.md", "skills", "MCP", "agents", "total"})
        self.assertEqual(kinds[-1], "total")
        self.assertNotIn("changed", out.split("\n\n")[0])

    def test_unknown_session(self):
        code, _ = run(["context", "ffffffff"])
        self.assertEqual(code, 1)


class TuiTest(ContextBase):
    W, H = 110, 40

    def session_app(self):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        app.focus = "right"
        return app

    def test_context_group(self):
        # The parts of the session's context are groups of the drill-down:
        # CLAUDE.md files, Skills, Agents, MCP servers; their size is an
        # estimate from characters (~) where there is no measured number.
        app = self.session_app()
        rows = app.right_rows(self.W)
        names = [r["node"].name for r in rows if r["kind"] == "node"]
        self.assertIn("CLAUDE.md", names)
        md = goto(app, "CLAUDE.md", width=self.W)
        self.assertTrue(md["node"].estimate)
        self.assertIn("~", md["text"])
        app.handle_key("enter")
        files = [r for r in app.right_rows(self.W) if r["kind"] == "node"]
        self.assertEqual(len(files), 1)
        self.assertIn("~", files[0]["text"])
        for w in (40, 60, 80, 110, 130):
            for r in app.right_rows(w):
                self.assertLessEqual(tui.dwidth(r["text"]), w, (w, r["text"]))
            for line in app.render(24, w):
                self.assertEqual(tui.dwidth(line), w, (w, line))

    def test_sizes_not_content(self):
        texts = [run(["context", F.SID_HOME])[1], run(["context", F.SID_HOME, "--json"])[1],
                 run(["sessions", "--json"])[1], run(["sessions"])[1]]
        app = self.session_app()
        for _, r in each_row(app, self.W):
            texts.append("\n".join(app.render(self.H, self.W)))
            app.handle_key("e")
            texts.append("\n".join(app.overlay[1]))
            app.overlay = None
        for text in texts:
            for s in (SECRET, AGENT_SECRET, F.MCP_SECRET):
                self.assertNotIn(s, text)
        for root, _, files in os.walk(self.fx.path(".cache", "cck")):
            for name in files:
                with open(os.path.join(root, name), "rb") as f:
                    data = f.read()
                for s in (SECRET, AGENT_SECRET):
                    self.assertNotIn(s.encode(), data)

    def test_help_mentions_context(self):
        text = " ".join(tui.HELP_TEXT)
        self.assertIn("CLAUDE.md", text)
        self.assertIn("~ = estimated from characters", text)
