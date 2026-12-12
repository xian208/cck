"""TOOLS -> Token usage: resolve.token_usage (project and session mode,
from the folder's /context and the session's transcript), its TUI view
and cck tokens; and the session Context group's columns."""

import dataclasses
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, each_row, goto, run, run_json, select_item

from cck import model as M
from cck import resolve, sources, tui

EMAIL = "someone.private@example.invalid"
DEF_SECRET = "SECRET-tool-definition-31aa"
MD_SECRET = "SECRET-claude-md-tokens-8b2f"
ARTIFACTS = "mcp__claude-artifacts__guide"
UNK = re.compile(r"(?<![A-Za-z])unk(?![A-Za-z])")


def _att(att, cwd, n, sid=F.SID_BG):
    return {"parentUuid": "p-%d" % n, "isSidechain": False, "type": "attachment",
            "attachment": att, "uuid": "u-t%d" % n,
            "timestamp": "2026-12-01T11:00:%02d.000Z" % (n % 60), "cwd": cwd,
            "sessionId": sid, "version": F.CC_VERSION}


def _tool_def(name, server=None):
    desc = DEF_SECRET + " " + "x" * 290
    # As 2.1.339 records it: the description also outside the schema that is sent.
    d = {"name": name, "description": desc,
         "schema": {"name": name, "description": desc, "input_schema": {
             "type": "object", "properties": {"q": {"type": "string"}}}}}
    if server:
        d["server"] = server
    return d


class TokenBase(Base):
    def setUp(self):
        super().setUp()
        self.t = self.fx.transcript(self.server, F.SID_BG)
        self.md = os.path.join(self.server, "CLAUDE.md")

    def ctx(self):
        return resolve.context_start(self.server)

    def project(self, ctx=None):
        return resolve.token_usage(self.server, self.ctx() if ctx is None else ctx)

    def session(self):
        parts = resolve.session_token_parts(self.t)
        return resolve.token_usage(self.server, self.ctx(), F.SID_BG, parts)

    def write_session(self, changed=True):
        """The SID_BG session: a prompt snapshot (notion-search and a
        claude-artifacts tool at the start), deferred tools (notion-fetch,
        context7 query-docs; resolve-library-id not at all), a CLAUDE.md
        it read (edited since when changed), a new skill listing without
        vercel-react-best-practices, an agent listing with one of the two
        plugin agents, and a session_context record with an email."""
        with open(self.md, "w", encoding="utf-8") as f:
            f.write("# rules\n" + MD_SECRET + "\n")
        listing = [n for n in F.LOADED[F.SID_BG] if n != "vercel-react-best-practices"]
        recs = [
            _att({"type": "session_context", "context": "user email: " + EMAIL}, self.server, 1),
            _att({"type": "prompt_snapshot", "tools": [], "systemPrompt": EMAIL}, self.server, 2),
            _att({"type": "prompt_snapshot", "systemPrompt": "hello " + EMAIL, "tools": [
                _tool_def("Bash"),
                _tool_def("mcp__claude_ai_Notion__notion-search", "claude.ai Notion"),
                _tool_def(ARTIFACTS, "claude-artifacts")]}, self.server, 3),
            _att({"type": "deferred_tools_delta", "addedNames": [
                "Monitor", "mcp__claude_ai_Notion__notion-fetch",
                "mcp__plugin_context7_context7__query-docs"], "removedNames": [],
                "surfacedNames": []}, self.server, 4),
            _att({"type": "instructions", "files": [
                {"path": self.md, "type": "Project", "content": "# rules\n" + MD_SECRET}]},
                self.server, 5),
            F._skill_listing(listing, True, self.server, F.SID_BG, 906),
            _att({"type": "agent_listing_delta", "addedTypes": ["superpowers:code-reviewer",
                                                                "Explore"],
                  "addedLines": ["- a", "- b"], "builtInTypes": ["Explore"],
                  "removedTypes": [], "isInitial": True}, self.server, 7),
        ]
        with open(self.t, "a", encoding="utf-8") as f:
            f.write("\n")   # the fixture's last line is cut off
            f.writelines(json.dumps(r) + "\n" for r in recs)
        if changed:
            with open(self.md, "a", encoding="utf-8") as f:
                f.write("one more rule\n")
        self.changed()

    def row(self, u, key):
        for r in u.rows:
            if r.key == key:
                return r
            for k in r.children:
                if k.key == key:
                    return k
        self.fail("no row %s in %s" % (key, [r.key for r in u.rows]))


class SortTest(unittest.TestCase):
    def test_most_tokens_first_unknown_last(self):
        R = M.TokenRow
        rows = [R(key="a", item="a", kind="skill", at_start=10),
                R(key="b", item="b", kind="skill"),
                R(key="c", item="c", kind="MCP", when_used=500),
                R(key="d", item="d", kind="system", at_start=100, when_used=300),
                R(key="e", item="e", kind="agent", at_start=0)]
        resolve.sort_token_rows(rows)
        self.assertEqual([r.key for r in rows], ["c", "d", "a", "e", "b"])
        self.assertIsNone(resolve.token_total(rows[-1]))

    def test_children_sorted_too(self):
        R = M.TokenRow
        srv = R(key="s", item="s", kind="MCP", children=[
            R(key="x", item="x", kind="MCP tool"),
            R(key="y", item="y", kind="MCP tool", when_used=5),
            R(key="z", item="z", kind="MCP tool", at_start=9)])
        resolve.sort_token_rows([srv])
        self.assertEqual([k.key for k in srv.children], ["z", "y", "x"])

    def test_synced_skill_names_match(self):
        same = resolve._same_skill
        self.assertTrue(same("agent-handoff:agent-handoff", "anthropic-skills:agent-handoff"))
        self.assertTrue(same("docs", "anthropic-skills:docs"))
        self.assertTrue(same("superpowers:brainstorming", "superpowers:brainstorming"))
        self.assertFalse(same("superpowers:brainstorming", "other:brainstorming"))
        # Review round 3: a bare name matches only the account-synced prefix.
        self.assertFalse(same("docs", "some-plugin:docs"))
        self.assertFalse(same("agent-handoff:agent-handoff", "other:agent-handoff"))
        self.assertTrue(same("docs", "docs"))

    def test_estimate(self):
        self.assertEqual(resolve.estimate_tokens(300), 100)
        self.assertEqual(resolve.estimate_tokens(0), 0)
        self.assertIsNone(resolve.estimate_tokens(M.UNKNOWN))


class ProjectModeTest(TokenBase):
    def test_rows_and_order(self):
        u = self.project()
        self.assertEqual(u.mode, "project")
        kinds = {r.kind for r in u.rows}
        self.assertEqual(kinds, {"system", "skill", "MCP", "agent"})
        totals = [resolve.token_total(r) for r in u.rows]
        known = [t for t in totals if t is not None]
        self.assertEqual(known, sorted(known, reverse=True))
        self.assertEqual(totals[len(known):], [None] * (len(totals) - len(known)))
        self.assertEqual(u.rows[-1].item, "claude.ai Miro")   # pending, no tools
        self.assertEqual(u.rows[-1].state, "pending")
        tools = self.row(u, "system:System tools")
        self.assertEqual((tools.at_start, tools.when_used), (2356, 16023))
        skill = self.row(u, "skill:learning-kit:hint-ladder")
        self.assertEqual((skill.at_start, skill.state, skill.loaded), (110, "at start", None))

    def test_mcp_split_known(self):
        u = self.project()
        notion = self.row(u, "MCP:claude.ai Notion")
        self.assertEqual((notion.at_start, notion.when_used, notion.state),
                         (301, 207, "partly at start"))
        self.assertEqual([(k.item, k.state) for k in notion.children],
                         [("notion-search", "at start"), ("notion-fetch", "when used")])
        c7 = self.row(u, "MCP:plugin:context7:context7")
        self.assertEqual((c7.at_start, c7.when_used, c7.state), (None, 1245, "when used"))

    def unsplit(self):
        c = self.ctx()
        servers = [dataclasses.replace(m, at_start=M.UNKNOWN, tools=[
            (n, t, M.UNKNOWN) for n, t, _ in m.tools]) for m in c.servers]
        return dataclasses.replace(c, servers=servers, split_known=False)

    def test_split_unknown_says_why(self):
        u = self.project(self.unsplit())
        notion = self.row(u, "MCP:claude.ai Notion")
        self.assertEqual((notion.at_start, notion.when_used, notion.state),
                         (None, 508, "split unknown"))
        self.assertIn("only totals", notion.detail)
        self.assertTrue(any("not which tools" in n for n in u.notes))
        self.assertIsNone(UNK.search(json.dumps(resolve.token_usage_json(u))))

    def test_always_load_is_inferred(self):
        c = self.unsplit()
        pg = M.McpTokens(name="pg", prefix="pg", all_tools=40, tools=[("q", 40, M.UNKNOWN)])
        c = dataclasses.replace(c, servers=c.servers + [pg])
        path = os.path.join(self.server, ".mcp.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["mcpServers"]["pg"]["alwaysLoad"] = True
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        self.assertEqual(sources.mcp_always_load(self.server), {"pg"})
        row = self.row(self.project(c), "MCP:pg")
        self.assertEqual((row.at_start, row.when_used, row.state), (40, None,
                                                                    "inferred at start"))
        self.assertIn("inferred", row.detail)

    def test_not_trusted_and_unknown(self):
        for ctx, word in ((M.NOT_TRUSTED, "not measured: folder not trusted"),
                          (M.UNKNOWN, "unknown")):
            u = self.project(ctx)
            self.assertEqual(u.rows, [])
            self.assertIn(word, " ".join(u.notes))

    def test_memory_files(self):
        c = dataclasses.replace(self.ctx(), memory_files=[
            {"name": self.md, "tokens": 900, "type": "Project"}])
        r = self.row(self.project(c), "CLAUDE.md:" + self.md)
        self.assertEqual((r.at_start, r.state), (900, "at start"))
        self.assertIn("Project", r.detail)


class SessionModeTest(TokenBase):
    def test_marks_loaded_and_not_loaded(self):
        self.write_session()
        u = self.session()
        self.assertEqual(u.mode, "session")
        self.assertTrue(u.recorded)
        self.assertEqual(self.row(u, "skill:superpowers:brainstorming").state, "loaded")
        vercel = self.row(u, "skill:vercel-react-best-practices")
        self.assertEqual((vercel.state, vercel.loaded, vercel.at_start),
                         ("not loaded", False, 120))   # /context's number, still shown
        self.assertEqual(self.row(u, "agent:superpowers:code-reviewer").state, "loaded")
        self.assertEqual(self.row(u, "agent:frontend-design:fd-reviewer").state, "not loaded")
        self.assertFalse(any(r.item == "Explore" for r in u.rows))   # built-in

    def test_mcp_from_the_transcript(self):
        self.write_session()
        u = self.session()
        search = self.row(u, "MCP tool:mcp__claude_ai_Notion__notion-search")
        fetch = self.row(u, "MCP tool:mcp__claude_ai_Notion__notion-fetch")
        self.assertEqual((search.at_start, search.state), (301, "loaded"))
        self.assertEqual((fetch.when_used, fetch.state, fetch.loaded), (207, "when used", True))
        c7 = self.row(u, "MCP:plugin:context7:context7")
        self.assertEqual(c7.state, "when used")
        self.assertEqual(self.row(u, "MCP tool:mcp__plugin_context7_context7__resolve-library-id")
                         .state, "not loaded")
        art = self.row(u, "MCP:claude-artifacts")   # not in /context: estimated
        self.assertTrue(art.estimate)
        self.assertEqual(art.state, "loaded")
        self.assertGreater(art.at_start, 50)
        local = self.row(u, "MCP:%s" % F.MCP_LOCAL)   # deferred, no size anywhere
        self.assertEqual((local.at_start, local.when_used, local.state),
                         (None, None, "when used"))
        self.assertIs(u.rows[-1].at_start, None)

    def test_claude_md_changed(self):
        self.write_session()
        r = self.row(self.session(), "CLAUDE.md:" + self.md)
        self.assertEqual(r.state, "changed")
        self.assertTrue(r.estimate)   # /context of the fixture lists no memory file
        self.assertIn("characters then", r.detail)

    def test_claude_md_unchanged(self):
        self.write_session(changed=False)
        self.assertEqual(self.row(self.session(), "CLAUDE.md:" + self.md).state, "loaded")

    def test_no_text_or_email_kept(self):
        self.write_session()
        text = json.dumps(resolve.session_token_parts(self.t), default=str) + json.dumps(
            resolve.token_usage_json(self.session()))
        for s in (EMAIL, DEF_SECRET, MD_SECRET):
            self.assertNotIn(s, text)

    def test_unreadable_transcript(self):
        u = resolve.token_usage(self.server, self.ctx(), F.SID_BG,
                                resolve.session_token_parts(self.fx.path("nope.jsonl")))
        self.assertTrue(all(r.loaded is not True for r in u.rows))
        self.assertIsNone(UNK.search(json.dumps(resolve.token_usage_json(u))))


class CliTest(TokenBase):
    def test_project_text_and_json(self):
        code, out = run(["tokens", "--dir", self.server])
        self.assertEqual(code, 0)
        head = next(x for x in out.splitlines() if x.startswith("item"))
        for col in ("kind", "at start", "when used", "state"):
            self.assertIn(col, head)
        self.assertIn("claude.ai Notion", out)
        self.assertIsNone(UNK.search(out))
        data = run_json(["tokens", "--dir", self.server, "--json"])
        self.assertEqual((data["mode"], data["measured"], data["total"]),
                         ("project", "yes", F.CTX_TOTAL))
        self.assertTrue(any(r["children"] for r in data["rows"]))

    def test_session(self):
        self.write_session()
        data = run_json(["tokens", "--session", F.SID_BG[:8], "--json"])
        self.assertEqual((data["mode"], data["session"], data["dir"]),
                         ("session", F.SID_BG, self.server))
        states = {r["state"] for r in data["rows"]}
        self.assertTrue({"loaded", "not loaded", "changed"} <= states, states)
        code, out = run(["tokens", "--session", F.SID_BG])
        self.assertEqual(code, 0)
        self.assertIn("changed", out)
        self.assertNotIn(EMAIL, out + json.dumps(data))

    def test_bad_session(self):
        self.assertEqual(run(["tokens", "--session", "ffffffff"])[0], 1)
        with self.assertRaises(SystemExit):
            run(["tokens", "--dir", self.server, "--session", F.SID_BG])


class TuiTest(TokenBase):
    """Round 4: Token usage is no longer a tool; the same rows are the
    right pane of a project or a session (one drill-down view)."""
    H = 34

    def app(self, target=None):
        app = tui.App(self.home, loader=tui.Loader(context=True))
        target = target or ("project", self.server)
        if target[0] == "project":
            select_item(app, "project", lambda it: it["project"].path == target[1])
        else:
            select_item(app, "session", lambda it: it["session"].session_id == target[1])
        app.focus = "right"
        app.right_sel = app._first_right(0)
        return app

    def screen(self, app, w):
        return "\n".join(app.render(self.H, w))

    def test_tool_gone_and_first_four_lines(self):
        app = self.app(("project", self.server))
        self.assertEqual([t for t, _ in app.tools()], ["switches", "disk"])
        lines = app.render(self.H, 120)
        rw = app._layout(self.H, 120)[1]
        right = [line[34:34 + rw] for line in lines[1:5]]
        self.assertRegex(right[0], r"^ Project · hub-store-server · ~/service/hub-store-server"
                                   r" +/ search$")
        self.assertRegex(right[1], r"^ [\d.]+k of [\d.]+k at start  [█▏▎▍▌▋▊▉]*░+ +\d+%")
        self.assertTrue(right[2].strip(), right)
        self.assertRegex(right[3], r"^    name +state +\u25bctokens")

    def test_each_place_keeps_its_level(self):
        app = self.app(("project", self.server))
        goto(app, "MCP servers")
        app.handle_key("enter")
        self.assertEqual(app.inv_path(), ["mcp"])
        select_item(app, "project", lambda it: it["project"].path == self.home)
        self.assertEqual(app.inv_path(), [])
        select_item(app, "project", lambda it: it["project"].path == self.server)
        self.assertEqual(app.inv_path(), ["mcp"])

    def test_choose_a_session(self):
        self.write_session()
        app = self.app(("session", F.SID_BG, self.server))
        title = app.right_title(110)
        self.assertTrue(title.startswith(" Session · "), title)
        inv = app.inventory()[0]
        self.assertEqual((inv.mode, inv.session_id), ("session", F.SID_BG))
        self.assertIn(" now", app.right_summary(110))

    def test_session_marks_on_screen(self):
        self.write_session()
        app = self.app(("session", F.SID_BG, self.server))
        goto(app, "CLAUDE.md")
        self.assertIn("changed", app.selected_row()["text"])
        app.handle_key("enter")
        texts = [r["text"] for r in app.right_rows(85)]
        self.assertTrue(any(re.search(r"CLAUDE\.md .*changed", t) for t in texts), texts)
        goto(app, "Skills")
        texts = [r["text"] for _, r in each_row(app, 85)]
        self.assertTrue(any(re.search(r"~\d", t) for t in texts))   # estimates marked
        self.assertTrue(any("loaded" in t for t in texts))

    def test_fold_shows_tools(self):
        app = self.app(("project", self.server))
        goto(app, "MCP servers", "claude.ai Notion")
        app.handle_key("enter")
        rows = app.right_rows(110)
        self.assertEqual(rows[0]["kind"], "path")
        self.assertIn("MCP servers › claude.ai Notion", rows[0]["text"])
        kids = [r for r in rows if r["kind"] == "node"]
        self.assertEqual([r["node"].name for r in kids], ["notion-search", "notion-fetch"])
        app.right_sel = rows.index(kids[0])
        self.assertIn("notion-search", app.detail_text(120) + self.screen(app, 120))
        app.handle_key("e")
        self.assertIn("at start", " ".join(app.overlay[1]))

    def check_alignment(self, app, w):
        lines = app.render(self.H, w)
        for line in lines:
            self.assertEqual(tui.dwidth(line), w, (w, line))
        rw = app._layout(self.H, w)[1]
        head = app.right_head(rw)
        lay = app._inv_lays[rw]
        rows = [r for r in app.right_rows(rw) if r["kind"] == "node"]
        self.assertTrue(rows)
        state_x = tui.INV_LEAD + lay["name"] + 1
        tok_end = state_x + lay["state"] + 1 + tui.INV_TOK
        self.assertEqual(head.index("state"), state_x, head)
        self.assertEqual(head.index("tokens") + len("tokens"), tok_end, head)
        for r in rows:
            t = r["text"]
            self.assertEqual(tui.dwidth(t), rw)
            # the state column starts in the same place on every row
            self.assertEqual(t[state_x - 1], " ", t)
            col = t[tok_end - 7:tok_end].strip()
            if col != tui.inv_tokens(r["node"]):
                # one column short: the when-used number in the tokens column
                self.assertEqual(tui.inv_tokens(r["node"]), "\u00b7", t)
                self.assertTrue(t.rstrip().endswith(" when used"), t)
                self.assertEqual(col, tui.resolve.fmt_k(r["node"].when_used), t)
        return lines

    def test_alignment_80_and_120(self):
        self.write_session()
        for target in (("project", self.server), ("session", F.SID_BG, self.server)):
            app = self.app(target)
            for level in ((), ("Skills",), ("MCP servers",)):
                if level:
                    goto(app, *level)
                    app.handle_key("enter")
                for w in (80, 120):
                    lines = self.check_alignment(app, w)
                    if w == 120:
                        self.assertRegex("\n".join(lines), r"MCP servers|Skills")
                    if w == 80:
                        # names are not cut at 80 columns
                        for r in app.right_rows(app._layout(self.H, 80)[1]):
                            if r["kind"] == "node":
                                self.assertIn(r["node"].name, r["text"])
            for w in (60, 100, 130):
                for line in app.render(24, w):
                    self.assertEqual(tui.dwidth(line), w)

    def test_never_unk(self):
        self.write_session()
        for target in (("project", self.server), ("session", F.SID_BG, self.server)):
            app = self.app(target)
            for w in (80, 120):
                rw = app._layout(self.H, w)[1]
                for _, r in each_row(app, rw):
                    screen = self.screen(app, w)
                    self.assertIsNone(UNK.search(screen), screen)

    def test_not_trusted(self):
        real = resolve.context_start
        resolve.context_start = lambda d, refresh=False, allow_untrusted=False, model=None: \
            M.NOT_TRUSTED
        self.addCleanup(setattr, resolve, "context_start", real)
        app = self.app(("project", self.server))
        screen = self.screen(app, 120)
        self.assertIn("not measured: folder not trusted", screen)
        self.assertIn("m measure", screen)
        self.assertIsNone(UNK.search(screen))

    def test_no_email_on_screen(self):
        self.write_session()
        app = self.app(("session", F.SID_BG, self.server))
        for _, r in each_row(app, 85):
            text = self.screen(app, 120)
            app.handle_key("e")
            text += "\n".join(app.overlay[1]) if app.overlay else ""
            app.overlay = None
            for s in (EMAIL, DEF_SECRET, MD_SECRET):
                self.assertNotIn(s, text)


class ContextGroupTest(TokenBase):
    """A session's CLAUDE.md files: a changed one says just 'changed' in
    its row (the panel and e say how)."""

    def test_columns(self):
        self.write_session()
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        app.focus = "right"
        for w in (80, 120):
            rw = app._layout(34, w)[1]
            row = goto(app, "CLAUDE.md", width=rw)
            self.assertRegex(row["text"], r"CLAUDE\.md \(1\) +1 changed")
            app.handle_key("enter")
            rows = app.right_rows(rw)
            md = next(r for r in rows if r["kind"] == "node")
            self.assertIn("changed", md["text"])
            self.assertNotIn("…", md["text"])
            app.right_sel = rows.index(md)
            panel = app.detail_text(w)
            self.assertIn("a new session reads the new text", panel)
            self.assertNotIn("! ", panel)


if __name__ == "__main__":
    unittest.main()


class RetractedToolsTest(unittest.TestCase):
    """A server turned off mid-session: its loaded tools come back in
    retractedTools, its deferred ones in removedNames (2.1.339)."""

    def test_taken_away_after_the_snapshot(self):
        import tempfile
        a, b = "mcp__claude-artifacts__guide", "mcp__claude-code-remote__get_event"
        recs = [{"type": "attachment", "attachment": {"type": "prompt_snapshot", "tools": [
                    _tool_def(a, "claude-artifacts"), _tool_def(b, "claude-code-remote")]}},
                {"type": "attachment", "attachment": {
                    "type": "deferred_tools_delta", "addedNames": [],
                    "removedNames": ["mcp__claude-artifacts__copy_file"],
                    "retractedTools": [{"name": a, "cause": "disabled"}]}}]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.writelines(json.dumps(r) + "\n" for r in recs)
        self.addCleanup(os.remove, f.name)
        got = sources.session_mcp_tools(f.name)
        self.assertEqual(set(got["start"]), {b})
        # the sent schema only: its description is not counted twice
        self.assertLess(got["start"][b], 2 * len(_tool_def(b)["description"]))
