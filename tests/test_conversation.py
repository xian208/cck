"""A session's Conversation group (round 4 Step 3): sources.conversation
(turns, compactions, tool results by size; sidechain and session_context
skipped; no text kept), the inventory nodes (Context over time, Largest
tool results), cck tokens --turns / --results, the TUI rows; plus the
Step 2 fixes: line 3 in words, Skills counts skills, hook runs from Stop
summaries."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import goto, run, select_item  # noqa: E402
from test_inventory import (EMAIL, UNK, InvBase, _compact, _private, _reply,  # noqa: E402
                            find)
from cck import inventory as I  # noqa: E402
from cck import model as M  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402

RESULT_SECRET = "SECRET-tool-result-text-91ab"
PROMPT_SECRET = "SECRET-user-prompt-text-2c7d"
CMD_SECRET = "hunter2-token-value"


def _base(kind, n, side=False, sid=F.SID_BG, cwd=""):
    return {"parentUuid": "p-%d" % n, "isSidechain": side, "type": kind,
            "uuid": "u-%d" % n, "timestamp": "2026-12-01T12:%02d:00.000Z" % (n % 60),
            "cwd": cwd, "sessionId": sid, "version": F.CC_VERSION}


def _asst(n, mid, tokens, blocks, side=False, cwd=""):
    rec = _base("assistant", n, side, cwd=cwd)
    inp, read, made = tokens
    rec["message"] = {"id": mid, "role": "assistant", "content": blocks,
                      "usage": {"input_tokens": inp, "cache_read_input_tokens": read,
                                "cache_creation_input_tokens": made, "output_tokens": 9}}
    return rec


def _use(tid, name, inp):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def _result(n, tid, chars, side=False, cwd=""):
    rec = _base("user", n, side, cwd=cwd)
    rec["message"] = {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid,
         "content": RESULT_SECRET + "r" * (chars - len(RESULT_SECRET))}]}
    rec["toolUseResult"] = {"stdout": RESULT_SECRET}
    return rec


def _prompt(n, cwd=""):
    rec = _base("user", n, cwd=cwd)
    rec["message"] = {"role": "user", "content": PROMPT_SECRET}
    return rec


def conversation_records(s):
    """Turn 1 (user message; Read + Bash, one reply in two records), turn 2
    (an MCP tool), a sidechain reply and result, a compaction 60k -> 9k
    that keeps turn 2's result, turn 3 (Grep), turn 4 (reply only)."""
    return [
        _private(s, 1),
        _prompt(2, s),
        _asst(3, "m1", (10, 30000, 2000), [{"type": "thinking", "thinking": "hm"},
                                           _use("t1", "Read", {"file_path": "/x/y/app.py"})],
              cwd=s),
        _asst(4, "m1", (10, 30000, 2000), [_use("t2", "Bash", {
            "command": "TOKEN=%s curl -s https://example.invalid" % CMD_SECRET})], cwd=s),
        _result(5, "t1", 9000, cwd=s),
        _result(6, "t2", 300, cwd=s),
        _asst(7, "m2", (5, 41000, 500), [_use("t3", "mcp__claude_ai_Notion__notion-fetch",
                                              {"id": "x"})], cwd=s),
        dict(_result(8, "t3", 3000, cwd=s), uuid="kept-1"),
        _asst(9, "s1", (1, 900000, 1), [_use("t9", "Read", {"file_path": "/z/side.py"})],
              side=True, cwd=s),
        _result(10, "t9", 99999, side=True, cwd=s),
        dict(_compact(s, 11, post=9000), compactMetadata={
            "trigger": "manual", "preTokens": 60000, "postTokens": 9000,
            "preservedMessages": {"allUuids": ["kept-1"]}}),
        _asst(12, "m3", (3, 9000, 1200), [_use("t4", "Grep", {"pattern": PROMPT_SECRET,
                                                             "path": "/x/src"})], cwd=s),
        _result(13, "t4", 600, cwd=s),
        _asst(14, "m4", (2, 10500, 100), [{"type": "text", "text": "done"}], cwd=s),
    ]


class ConvBase(InvBase):
    def conv_session(self):
        return self.write_session(conversation_records(self.server))


class ReaderTest(ConvBase):
    def test_turns_compactions_results(self):
        t = self.conv_session()
        c = sources.conversation(t)
        self.assertEqual([x["tokens"] for x in c["turns"]], [32010, 41505, 10203, 10602])
        self.assertEqual([x["n"] for x in c["turns"]], [1, 2, 3, 4])
        # one reply written as two records is one turn with both tools
        self.assertEqual(c["turns"][0]["tools"], [
            {"tool": "Read", "target": "app.py", "server": ""},
            {"tool": "Bash", "target": "", "server": ""}])
        self.assertEqual(c["turns"][0]["asked"], ["user message"])
        self.assertEqual(c["turns"][1]["tools"], [{"tool": "notion-fetch", "target": "",
                                                   "server": "Notion"}])
        self.assertEqual(c["turns"][2]["tools"], [{"tool": "Grep", "target": "src",
                                                   "server": ""}])
        self.assertEqual([x["segment"] for x in c["turns"]], [0, 0, 1, 1])
        self.assertEqual(len(c["compacts"]), 1)
        cp = c["compacts"][0]
        self.assertEqual((cp["pre"], cp["post"], cp["trigger"], cp["after_turn"]),
                         (60000, 9000, "manual", 2))
        self.assertEqual([(r["tool"], r["chars"], r["turn"], r["segment"])
                          for r in c["results"]],
                         [("Read", 9000, 1, 0), ("Bash", 300, 1, 0),
                          ("notion-fetch", 3000, 2, 0), ("Grep", 600, 3, 1)])
        # the subagent's reply and result are not the main context
        self.assertEqual(c["sidechain"], 2)
        self.assertNotIn(900000, [x["input"] for x in c["turns"]] +
                         [x["cache_read"] for x in c["turns"]])

    def test_no_text_kept(self):
        t = self.conv_session()
        text = json.dumps(sources.conversation(t)) + repr(sources._conv_memo)
        for secret in (RESULT_SECRET, PROMPT_SECRET, CMD_SECRET, EMAIL, "hm", "done",
                       "example.invalid"):
            self.assertNotIn(secret, text)

    def test_session_context_never_parsed(self):
        t = self.conv_session()
        real = sources.json.loads
        parsed = []

        def spy(s, *a, **kw):
            parsed.append(s)
            return real(s, *a, **kw)
        sources.json.loads = spy
        try:
            sources.reset_memo()
            sources.conversation(t)
            sources.hook_run_counts(t)
        finally:
            sources.json.loads = real
        self.assertTrue(parsed)
        for s in parsed:
            self.assertNotIn(b"session_context", s if isinstance(s, bytes) else s.encode())

    def test_grown_file_is_read_on(self):
        t = self.conv_session()
        first = sources.conversation(t)
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(_asst(20, "m5", (1, 12000, 0), [], cwd=self.server)) + "\n")
            f.write('{"type": "assistant", "half a line')
        self.changed()
        grown = sources.conversation(t)
        self.assertEqual(len(grown["turns"]), len(first["turns"]) + 1)
        sources._conv_memo.clear()
        self.assertEqual(sources.conversation(t), grown)   # same as read from the start
        self.assertIs(sources.conversation(t + ".missing"), M.UNKNOWN)

    def test_tool_targets(self):
        tt = sources.tool_target
        self.assertEqual(tt("Read", {"file_path": "/a/b/c.txt"}), "c.txt")
        self.assertEqual(tt("Bash", {"command": "cd /a/b && git status --short -v"}),
                         "git status")
        self.assertEqual(tt("Bash", {"command": "python3 /x/y/run.py --key=v"}),
                         "python3 run.py")
        self.assertEqual(tt("Bash", {"command": "API_KEY=abc make"}), "")
        self.assertEqual(tt("Bash", {"command": 'echo "private words"'}), "echo")
        self.assertEqual(tt("Bash", {"command": "ls\x1b[31m -la"}), "")
        self.assertEqual(tt("WebFetch", {"url": "https://user:pw@docs.example.org/p?q=1"}),
                         "docs.example.org")
        self.assertEqual(tt("WebFetch", {"url": "https://docs.example.org/p?q=1"}),
                         "docs.example.org")
        self.assertEqual(tt("WebSearch", {"query": "private"}), "")
        # Nothing that may be a password or token reaches a label.
        for cmd, want in [("sshpass -p hunter2 ssh me@host", "sshpass"),
                          ("mysql -pS3cretPass db", "mysql"),
                          ("mysql -u root -p S3cretPass", "mysql"),
                          ("curl https://user:s3cret@host/x", "curl"),
                          ("ssh user:s3cret@host ls", "ssh"),
                          ("echo hunter2", "echo"),
                          ("sk-ant-api03-abcdefghij x", ""),
                          ("sk-ant-x", ""),
                          ("export TOKEN=sk-ant-abc", "export"),
                          ("timeout 600 python3 /a/run.py --pw x", "python3 run.py"),
                          ("sudo apt-get install x", "apt-get install"),
                          ("\u2066evil\u2069 ls", "")]:
            got = tt("Bash", {"command": cmd})
            self.assertEqual(got, want, cmd)
            for secret in ("hunter2", "S3cret", "s3cret", "sk-ant", "TOKEN"):
                self.assertNotIn(secret, got)
        for ch in "\u2066\u2067\u2068\u2069\u202e\u200f\u061c\ufeff":
            self.assertEqual(tt("Read", {"file_path": "/a/x%sy.txt" % ch}), "xy.txt")
        self.assertEqual(tt("Grep", {"pattern": "private"}), "")
        self.assertEqual(tt("Agent", {"subagent_type": "Explore", "prompt": "x"}), "Explore")
        self.assertNotRegex(tt("Read", {"file_path": "/a/x\x07\x1b\ny"}), r"[\x00-\x1f]")
        self.assertLessEqual(len(tt("Read", {"file_path": "/" + "a" * 200})),
                             sources.TARGET_MAX)
        self.assertEqual(sources.tool_short("mcp__claude_ai_Notion__notion-fetch"),
                         "notion-fetch")


class LimitTest(ConvBase):
    """The window of a session is not the folder's /context window when the
    session went past it or used another model (review 4 item 4)."""

    def inv(self, records, cmax=400000):
        import dataclasses
        self.write_session(records)
        ctx = dataclasses.replace(self.ctx(), max=cmax)
        return resolve.inventory(self.server, ctx, self.detail(F.SID_BG))

    def test_same_model_within_the_window(self):
        inv = self.inv(conversation_records(self.server))
        self.assertEqual(inv.max, 400000)
        self.assertEqual(inv.max_why, "")

    def test_past_the_window_has_no_limit_or_percent(self):
        inv = self.inv(conversation_records(self.server), cmax=50000)
        self.assertIsNone(inv.max)
        self.assertIn("went past 50k", inv.max_why)
        self.assertTrue(any("larger window" in x for x in inv.notes))
        g = find(inv, "conversation")
        self.assertNotIn("%", g.state + " ".join(k.state for k in g.children))
        line = tui.ctx_bar_line(inv.used, inv.max, inv.used_when, "", 80,
                                max_why=inv.max_why)
        self.assertNotIn("%", line)
        self.assertIn("window size not known", line)

    def test_other_model_has_no_limit(self):
        recs = conversation_records(self.server)
        recs[-1]["message"]["model"] = "claude-other-1"
        inv = self.inv(recs)
        self.assertIsNone(inv.max)
        self.assertEqual(inv.max_why, "the session uses another model")
        self.assertTrue(any("claude-other-1" in x for x in inv.notes))
        self.assertEqual(sources.conversation(inv.transcript)["turns"][-1]["model"],
                         "claude-other-1")


class NodesTest(ConvBase):
    def test_group_and_parts(self):
        self.conv_session()
        inv = self.session()
        g = find(inv, "conversation")
        self.assertEqual(g.label, "Conversation (4 turns)")
        self.assertEqual([k.name for k in g.children], ["Context over time",
                                                        "Largest tool results"])
        self.assertIn("now 10.6k", g.state)
        self.assertIn("peak 41.5k", g.state)
        self.assertIn("1 compaction", g.state)
        if inv.max:
            self.assertIn("% of limit", g.state)
        # tokens: the rest of the context now after the other groups, so
        # the top-level totals add up to line 2 (review 4 item 6)
        ctx = self.ctx()
        if isinstance(ctx, M.ContextStart):
            others = sum(n.tokens for n in inv.nodes if n.group in I.COUNTED
                         and n.tokens is not None)
            self.assertEqual(inv.used, 10602)
            self.assertEqual(g.tokens, max(0, 10602 - others))
            self.assertEqual(g.tokens + others, inv.used)
            self.assertIn("add up", g.detail)
        # its parts are not more than it: Context over time has no total
        self.assertIsNone(g.children[0].tokens)
        self.assertIn("Subagents", g.detail)
        for _, n in I.walk([g]):
            self.assertNotRegex(n.state + n.note, UNK)

    def test_context_over_time(self):
        self.conv_session()
        over = find(self.session(), "conversation/turns")
        self.assertIsNone(over.tokens)          # each reply has the whole context
        self.assertIn("now 10.6k", over.state)
        kinds = [k.kind for k in over.children]
        self.assertEqual(kinds, ["turn", "turn", "compact", "turn", "turn"])   # by time
        t1, t2, cp, t3, t4 = over.children
        self.assertEqual(t1.state, "first")
        self.assertEqual(t2.state, "up 9.5k")
        self.assertEqual(t2.state_short, "+9.5k")
        self.assertEqual(cp.tokens, 9000)
        self.assertEqual(cp.state, "down 51k")
        self.assertIn("compacted (/compact)", cp.name)
        self.assertEqual(t3.state, "up 1.2k")       # from the compaction
        self.assertEqual(t4.state, "up 399")
        self.assertIn("user message, 2 more", t1.name)
        self.assertIn("notion-fetch", t2.name)
        self.assertIn("reply only", t4.name)
        self.assertIn("Read app.py", t1.note)
        self.assertIn("Reply 1 of 4", t1.detail)
        self.assertIn("32,010", t1.detail)
        self.assertIn("about 3,100 tokens", t1.detail)    # its results: 9,300 chars

    def test_turn_words_do_not_repeat(self):
        """Review 4 UX: the only extra item is named, MCP tools say their
        server, and the note adds only what the name does not say."""
        t = {"asked": ["user message"], "tools": [
            {"tool": "Bash", "target": "", "server": ""},
            {"tool": "read", "target": "", "server": "Notion"}]}
        self.assertEqual(I.did_text(dict(t, tools=t["tools"][:1])), "user message, Bash")
        self.assertEqual(I.did_text(t), "user message, 2 more")
        self.assertEqual(I.did_text({"asked": [], "tools": t["tools"][1:]}), "read (Notion)")
        self.assertEqual(I._calls_note(t), "")
        t["tools"] += [{"tool": "Read", "target": "a.py", "server": ""}] * 2
        self.assertEqual(I._calls_note(t), "Read a.py 2 times")

    def test_largest_results(self):
        self.conv_session()
        lr = find(self.session(), "conversation/results")
        rows = [(k.name, k.tokens, k.state) for k in lr.children]
        # still in the context first, then what was compacted away
        self.assertEqual(rows, [
            ("notion-fetch (Notion)", 1000, "turn 2"),                 # kept by the compaction
            ("Grep src", 200, "turn 3"),
            ("Read app.py", 3000, "turn 1, compacted away"),
            ("Bash", 100, "turn 1, compacted away")])
        for k in lr.children:
            self.assertTrue(k.estimate)
        self.assertEqual(lr.tokens, resolve.estimate_tokens(3600))   # still in context
        self.assertTrue(lr.estimate)
        self.assertEqual(lr.state, "top 4 of 4")
        self.assertEqual(resolve.CHARS_PER_TOKEN, 3.0)

    def test_project_mode_has_none(self):
        self.conv_session()
        inv = self.project()
        self.assertNotIn("conversation", [n.group for n in inv.nodes])

    def test_no_reply_yet(self):
        inv = self.session()
        g = find(inv, "conversation")
        self.assertEqual(g.state, "no reply yet")
        self.assertEqual(g.label, "Conversation (0 turns)")

    def test_unreadable(self):
        self.conv_session()
        inv = self.session(conv=M.UNKNOWN)
        g = find(inv, "conversation")
        self.assertEqual(g.state, "not read: transcript unreadable")

    def test_order_kept_in_the_group(self):
        self.conv_session()
        inv = self.session()
        g = find(inv, "conversation")
        I.sort_nodes(inv.nodes, top=True)
        self.assertEqual([k.name for k in g.children][0], "Context over time")
        self.assertEqual([k.kind for k in g.children[0].children][2], "compact")

    def test_did_text(self):
        t = {"asked": ["user message"], "tools": [
            {"tool": x, "target": ""} for x in ("Read", "Bash", "Edit", "Write", "Glob")]}
        self.assertEqual(I.did_text(t), "user message, 5 more")
        self.assertEqual(I.did_text(t, limit=24), "user message, Read, Bash, 3 more")
        self.assertEqual(I.did_text({"asked": [], "tools": []}), "reply only")


class CliTest(ConvBase):
    def test_turns_and_results(self):
        self.conv_session()
        code, out = run(["tokens", "--session", F.SID_BG, "--turns", "--results"])
        self.assertEqual(code, 0, out)
        self.assertIn("4 turns, 1 compactions", out)
        self.assertIn("compacted (from 60k)", out)
        self.assertIn("Read app.py", out)
        self.assertIn("compacted away", out)
        self.assertIn("Subagents", out)
        for secret in (RESULT_SECRET, PROMPT_SECRET, CMD_SECRET, EMAIL):
            self.assertNotIn(secret, out)

    def test_json(self):
        self.conv_session()
        code, out = run(["tokens", "--session", F.SID_BG, "--turns", "--results",
                         "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["turns"], 4)
        self.assertEqual(data["subagent_records_skipped"], 2)
        self.assertEqual([r["kind"] for r in data["rows"]],
                         ["turn", "turn", "compact", "turn", "turn"])
        self.assertEqual(data["rows"][1]["change"], 9495)
        self.assertEqual(data["results"][2], {
            "tool": "Read", "target": "app.py", "server": "", "chars": 9000, "tokens_estimate": 3000,
            "turn": 1, "compacted_away": True})
        self.assertFalse(data["results"][0]["compacted_away"])   # in the context first
        code, out = run(["tokens", "--session", F.SID_BG, "--results", "--json",
                         "--top", "1"])
        self.assertEqual(len(json.loads(out)["results"]), 1)
        self.assertNotIn("rows", json.loads(out))

    def test_needs_a_session(self):
        code, _ = run(["tokens", "--turns"])
        self.assertEqual(code, 2)
        code, _ = run(["tokens", "--session", "ffffffff", "--results"])
        self.assertEqual(code, 1)


class TuiTest(ConvBase):
    H = 30

    def app(self):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        return app

    def test_draws_and_opens(self):
        self.conv_session()
        for w in (80, 120):
            app = self.app()
            row = goto(app, "Conversation", width=w)
            self.assertIn("Conversation (4 turns)", row["text"])
            row = goto(app, "Conversation", "Context over time", width=w)
            app.handle_key("enter")
            rows = app.right_rows(w)
            self.assertTrue(rows[0]["text"].startswith("‹ Conversation › Context over time"),
                            rows[0]["text"])
            app.right_sel = 1
            lines = app.render(self.H, w)
            text = "\n".join(lines)
            self.assertIn("compacted", text)
            self.assertIn("first", text)
            for line in lines:
                self.assertEqual(tui.dwidth(line), w, line)
                self.assertNotRegex(line, r"\bunk\b")
            # the bottom panel of a reply says what it was
            self.assertIn("Reply 1 of 4", text)
            app.handle_key("e")
            page = "\n".join(app.overlay[1])
            self.assertIn("32,010", page)
            for secret in (RESULT_SECRET, PROMPT_SECRET, CMD_SECRET, EMAIL):
                self.assertNotIn(secret, page + text)
            app.overlay = None
            goto(app, "Conversation", "Context over time", width=w)
            app.handle_key("e")
            self.assertIn("Subagents", "\n".join(app.overlay[1]))
            app.overlay = None
            goto(app, "Conversation", "Largest tool results", width=w)
            app.handle_key("enter")
            text = "\n".join(app.render(self.H, w))
            self.assertIn("Read app.py", text)
            self.assertIn("compacted", text)


    def test_sorts_turns_and_results(self):
        self.conv_session()
        w = 120
        app = self.app()
        goto(app, "Conversation", "Context over time", width=w)
        app.handle_key("enter")
        app.render(self.H, w)
        keys = lambda: [r["key"] for r in app.right_rows(w)  # noqa: E731
                        if r["kind"] == "node"]
        oldest = keys()
        self.assertIn("turn\u25b2", app.render(self.H, w)[4])
        app.handle_key("S")                     # newest first
        self.assertEqual(keys(), oldest[::-1])
        self.assertIn("newest first", app.status)
        self.assertIn("turn\u25bc", app.render(self.H, w)[4])
        app.handle_key("s")                     # -> change (state), most first
        self.assertEqual(app.sorts["turns"], ("state", True))
        app.handle_key("s")                     # -> tokens, most first
        toks = [r["node"].tokens for r in app.right_rows(w) if r["kind"] == "node"]
        self.assertEqual(toks, sorted(toks, reverse=True))
        app.handle_key("S")
        toks = [r["node"].tokens for r in app.right_rows(w) if r["kind"] == "node"]
        self.assertEqual(toks, sorted(toks))
        # the selected turn stays selected
        rows = app.right_rows(w)
        app.right_sel = next(i for i, r in enumerate(rows) if r["kind"] == "node")
        want = app.selected_row(w)["key"]
        app.handle_key("s")
        self.assertEqual(app.selected_row(w)["key"], want)
        # Largest tool results: its own sort; still in context stays first
        goto(app, "Conversation", "Largest tool results", width=w)
        app.handle_key("enter")
        names = lambda: [r["node"].name for r in app.right_rows(w)  # noqa: E731
                         if r["kind"] == "node"]
        self.assertEqual(names(), ["notion-fetch (Notion)", "Grep src", "Read app.py", "Bash"])
        app.handle_key("S")
        self.assertEqual(names(), ["Grep src", "notion-fetch (Notion)", "Bash", "Read app.py"])
        self.assertIn("still in context first", app.status)
        self.assertEqual(app.sorts["turns"], ("note", False))   # kept apart
        # the Conversation group's two parts keep their order
        goto(app, "Conversation", width=w)
        app.handle_key("enter")
        before = [r["text"] for r in app.right_rows(w)]
        app.handle_key("s")
        self.assertIn("keep their order", app.status)
        self.assertEqual([r["text"] for r in app.right_rows(w)], before)
        self.changed()

    def test_click_on_a_turns_header(self):
        self.conv_session()
        w = 120
        app = self.app()
        goto(app, "Conversation", "Context over time", width=w)
        app.handle_key("enter")
        line = app.render(self.H, w)[4]
        x = line.index("tokens")
        app.mouse_key(4, x, "click", self.H, w)
        self.assertEqual(app.sorts["turns"], ("tokens", True))
        app.mouse_key(4, x, "click", self.H, w)
        self.assertEqual(app.sorts["turns"], ("tokens", False))
        x = app.render(self.H, w)[4].index("turn")
        app.mouse_key(4, x, "click", self.H, w)
        self.assertEqual(app.sorts["turns"], ("name", False))
        self.changed()


class FixesTest(InvBase):
    def test_hook_runs_from_stop_summaries(self):
        s = self.server
        summary = dict(_base("system", 30, cwd=s), subtype="stop_hook_summary",
                       hookCount=1, hookInfos=[{"command": "command hook 1"}])
        side = dict(summary, isSidechain=True)
        t = self.write_session([summary, dict(summary, uuid="u-31"), side])
        got = sources.hook_run_counts(t)
        self.assertEqual(got["events"]["Stop"], 2)
        inv = self.session()
        stop = [n for n in find(inv, "hooks").children if n.name.startswith("Stop ")]
        self.assertTrue(stop)
        for n in stop:
            self.assertTrue(n.state.startswith("on, ran"), n.state)
            self.assertNotIn("ran 0", n.state)
        self.assertNotIn("ran 0", find(inv, "hooks").state)
        self.assertIn("recorded", find(inv, "hooks").state)

    def test_skills_count_skills(self):
        inv = self.project()
        g = find(inv, "skills")
        leaves = sum(len(o.children) for o in g.children)
        self.assertEqual(I.label(g), "Skills (%d)" % leaves)
        self.assertIn(", %d source" % len(g.children), g.state)

    def test_headline_words(self):
        items = [
            M.Node(key="v", name="Claude Code 2.1.317", kind="version", group="attention",
                   state="older version: restart", attention="x"),
            M.Node(key="b", name="s1", kind="skill", group="skills",
                   state="on, not loaded: restart", attention="x"),
            M.Node(key="c", name="srv", kind="server", group="mcp",
                   state="on, not loaded: restart", attention="x"),
            M.Node(key="d", name="p", kind="plugin", group="plugins",
                   state="on, not installed", attention="x"),
        ]
        self.assertEqual(I.attention_text(items),
                         "restart needed: old Claude Code 2.1.317, 1 MCP server not loaded, "
                         "1 skill not loaded; check: 1 plugin not installed")
        self.assertEqual(I.attention_text(items, short=2),
                         "restart: old version, adds 1 MCP server, 1 skill; 1 to check")


if __name__ == "__main__":
    unittest.main()
