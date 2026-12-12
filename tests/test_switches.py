"""TOOLS -> Switches, the data layer: sources.tool_uses (skill, MCP and
agent uses counted from a transcript), resolve.tool_usage (here and in
all projects), resolve.switches (one row per unit o switches, tokens,
times used, suggestions, the rows that cost nothing at the start) and
the inventory without its Plugins group."""

import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base

from cck import model as M
from cck import resolve, sources

SP_ID = "superpowers@" + F.MKT
NOTION = "claude_ai_Notion"


def _rec(kind, content, cwd, sid, n, side=False):
    return {"parentUuid": "p-%d" % n, "isSidechain": side, "type": kind,
            "message": {"role": kind, "content": content}, "uuid": "u-s%d" % n,
            "timestamp": "2026-12-0%dT10:00:00.000Z" % (1 + n % 9), "cwd": cwd,
            "sessionId": sid, "version": F.CC_VERSION}


def _call(tid, name, inp):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def _uses(cwd, sid, skills=(), mcp=(), agents=(), commands=()):
    """Records of a session that ran these skills (Skill calls), MCP tools
    (full tool names), agent types and slash commands."""
    out, n = [], 0
    for s in skills:
        n += 1
        out.append(_rec("assistant", [_call("t%s%d" % (sid[:4], n), "Skill",
                                            {"skill": s})], cwd, sid, n))
    for t in mcp:
        n += 1
        out.append(_rec("assistant", [_call("t%s%d" % (sid[:4], n), t, {"q": "x"})],
                        cwd, sid, n))
    for a in agents:
        n += 1
        out.append(_rec("assistant", [_call("t%s%d" % (sid[:4], n), "Agent", {
            "description": "d", "prompt": 'say "hi"', "subagent_type": a})], cwd, sid, n))
    for c in commands:
        n += 1
        out.append(_rec("user", "<command-message>%s</command-message>\n"
                        "<command-name>/%s</command-name>" % (c, c), cwd, sid, n))
    return out


def _write(path, records, compact=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, separators=(",", ":") if compact else None) + "\n" for r in records)


class ToolUsesTest(Base):
    def path(self, sid="aaaa0000-0000-4000-8000-00000000000a"):
        return self.fx.transcript(self.runner, sid)

    def test_counts(self):
        t = self.path()
        dup = _rec("assistant", [_call("t-1", "Skill", {"skill": "superpowers:brainstorming"})],
                   self.runner, "s", 1)
        quoted = json.dumps(_call("t-9", "Skill", {"skill": "quoted"}))
        _write(t, [
            dup, dict(dup, uuid="u-again"),              # the same call written twice
            _rec("assistant", [_call("t-2", "mcp__%s__notion-search" % NOTION, {}),
                               _call("t-3", "mcp__plugin_context7_context7__query", {})],
                 self.runner, "s", 2),
            _rec("assistant", [_call("t-4", "Agent", {
                "description": "review", "prompt": 'a "quoted" "skill": "x" prompt',
                "subagent_type": "superpowers:code-reviewer"})], self.runner, "s", 3),
            # A tool call quoted in a tool result or in text is not a call.
            _rec("user", [{"type": "tool_result", "tool_use_id": "t-2",
                           "content": quoted}], self.runner, "s", 4),
            _rec("user", "see <command-name>/docs</command-name>", self.runner, "s", 5),
            _rec("user", "<command-message>simplify</command-message>\n"
                         "<command-name>/simplify</command-name>", self.runner, "s", 6),
            _rec("assistant", [{"type": "text", "text": quoted}], self.runner, "s", 7),
        ])
        sub = os.path.join(os.path.splitext(t)[0], "subagents", "agent-1.jsonl")
        _write(sub, _uses(self.runner, "sub", mcp=["mcp__%s__notion-fetch" % NOTION]),
               compact=False)
        self.changed()
        u = sources.tool_uses(t)
        self.assertEqual(u["skills"], {"superpowers:brainstorming": 1, "simplify": 1})
        self.assertEqual(u["mcp"], {NOTION: 2, "plugin_context7_context7": 1})
        self.assertEqual(u["agents"], {"superpowers:code-reviewer": 1})

    def test_cached_by_size_and_mtime(self):
        t = self.path()
        _write(t, _uses(self.runner, "s1", skills=["a"]))
        self.changed()
        first = sources.tool_uses(t)
        self.assertIs(sources.tool_uses(t), first)
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(_uses(self.runner, "s2", skills=["a"])[0]) + "\n")
        self.changed()
        self.assertEqual(sources.tool_uses(t)["skills"], {"a": 2})

    def test_unreadable(self):
        self.assertIs(sources.tool_uses(self.path("missing")), M.UNKNOWN)
        empty = self.path("empty")
        _write(empty, [])
        self.changed()
        self.assertEqual(sources.tool_uses(empty), {"skills": {}, "mcp": {}, "agents": {}})

    def test_large_transcript_is_fast(self):
        t = self.path()
        filler = json.dumps(_rec("user", "x" * 4000, self.runner, "s", 1)) + "\n"
        with open(t, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in _uses(self.runner, "s", skills=["a"]))
            f.writelines(filler for _ in range(10 * 1024 * 1024 // len(filler)))
            f.writelines(json.dumps(r) + "\n" for r in _uses(self.runner, "z", mcp=["mcp__x__y"]))
        self.changed()
        start = time.monotonic()
        u = sources.tool_uses(t)
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertEqual((u["skills"], u["mcp"]), ({"a": 1}, {"x": 1}))


class SwitchBase(Base):
    def session(self, cwd, sid, **uses):
        _write(self.fx.transcript(cwd, sid), _uses(cwd, sid, **uses))

    def sessions(self, cwd, count, prefix):
        for i in range(count):
            self.session(cwd, "%s%07d-0000-4000-8000-000000000000" % (prefix, i))

    def switches(self, d=None):
        d = d or self.server
        inv = resolve.inventory(d, resolve.context_start(d))
        return inv, resolve.switches(d, inv)

    def row(self, sl, key):
        for s in sl.rows + sl.free:
            if s.key == key:
                return s
        raise AssertionError("no switch %s in %s" % (key, [s.key for s in sl.rows + sl.free]))


class UsageTest(SwitchBase):
    def test_sessions_here_and_everywhere(self):
        self.session(self.server, "bbbb0000-0000-4000-8000-000000000001",
                     skills=["superpowers:brainstorming"] * 2,
                     mcp=["mcp__%s__notion-search" % NOTION])
        self.session(self.runner, "bbbb0000-0000-4000-8000-000000000002",
                     skills=["vercel-react-best-practices"])
        self.changed()
        u = resolve.tool_usage(self.server)
        # server: SID_BG + 1; all: + runner 1 + home 2 (SID_HOME, SID_OLD)
        self.assertEqual((u["here"]["sessions"], u["all"]["sessions"]), (2, 5))
        self.assertEqual(u["here"]["skills"], {"superpowers:brainstorming": 2})
        self.assertEqual(u["all"]["skills"]["vercel-react-best-practices"], 1)
        self.assertEqual(u["here"]["mcp"], {NOTION: 1})
        self.assertIsInstance(u["since"], int)
        self.assertTrue(u["readable"])
        self.assertEqual(u["skipped"], 0)

    def test_subfolders_and_worktrees_count_here(self):
        tree = os.path.join(self.server, ".claude", "worktrees", "x")
        self.session(tree, "bbbb0000-0000-4000-8000-000000000003",
                     skills=["superpowers:brainstorming"])
        # A sibling whose name starts the same is not below the folder.
        self.session(self.server + "-other", "bbbb0000-0000-4000-8000-000000000004",
                     skills=["superpowers:brainstorming"])
        self.changed()
        u = resolve.tool_usage(self.server)
        self.assertEqual(u["here"]["sessions"], 2)      # SID_BG + the worktree
        self.assertEqual(u["here"]["skills"], {"superpowers:brainstorming": 1})
        # In ~ every project is below it: only ~'s own sessions count there.
        h = resolve.tool_usage(self.home)
        self.assertEqual(h["here"]["sessions"], 2)      # SID_HOME, SID_OLD

    def test_since_is_the_earliest_start(self):
        t = self.fx.transcript(self.runner, "bbbb0000-0000-4000-8000-000000000005")
        old = _rec("user", "hi", self.runner, "s", 1)
        old["timestamp"] = "2020-01-02T03:04:05.000Z"
        _write(t, [old])                 # the newest file, the oldest start
        self.changed()
        starts = [sources.transcript_started(x) for x in resolve._all_transcripts()]
        self.assertEqual(resolve.tool_usage(self.server)["since"],
                         min(x for x in starts if isinstance(x, int)))
        self.assertEqual(resolve.tool_usage(self.server)["since"], 1577934245000)

    def test_transcripts_read_once_for_every_folder(self):
        resolve.tool_usage(self.server)
        with mock.patch.object(sources, "tool_uses", wraps=sources.tool_uses) as spy:
            resolve.tool_usage(self.server)
            resolve.tool_usage(self.runner)
            self.assertEqual(spy.call_count, 0)
            self.session(self.runner, "bbbb0000-0000-4000-8000-000000000006",
                         skills=["a"])
            self.changed()
            u = resolve.tool_usage(self.runner)
            self.assertGreater(spy.call_count, 0)    # a new transcript: read again
        self.assertEqual(u["here"]["skills"].get("a"), 1)

    def test_counts_on_rows(self):
        self.session(self.server, "bbbb0000-0000-4000-8000-000000000001",
                     skills=["superpowers:brainstorming"] * 2,
                     mcp=["mcp__%s__notion-search" % NOTION])
        self.session(self.runner, "bbbb0000-0000-4000-8000-000000000002",
                     skills=["vercel-react-best-practices"],
                     agents=["superpowers:code-reviewer"])
        self.changed()
        _, sl = self.switches()
        self.assertEqual((sl.sessions_here, sl.sessions_all), (2, 5))
        self.assertEqual(sl.project_name, "hub-store-server")
        sp = self.row(sl, "plugin:" + SP_ID)
        self.assertEqual((sp.used_here, sp.used_all), (2, 3))     # skills + agents
        notion = self.row(sl, "mcp:claude.ai Notion")
        self.assertEqual((notion.used_here, notion.used_all), (1, 1))
        vercel = self.row(sl, "skill:vercel-react-best-practices")
        self.assertEqual((vercel.used_here, vercel.used_all), (0, 1))


class SwitchesTest(SwitchBase):
    def test_one_row_per_unit(self):
        inv, sl = self.switches()
        keys = [s.key for s in sl.rows + sl.free]
        self.assertEqual(len(keys), len(set(keys)))
        # The plugin's MCP server is counted under the plugin only.
        self.assertIn("plugin:" + F.CONTEXT7, keys)
        self.assertFalse(any(k.startswith("mcp:plugin:context7") for k in keys), keys)
        # Built-in and account plugins: o does not switch them.
        self.assertNotIn("plugin:" + F.EASEL, keys)
        for s in sl.rows + sl.free:
            self.assertIn("o", s.node.actions, s.key)
            self.assertIn(s.kind, ("plugin", "mcp", "skill"))
            self.assertTrue(s.key.startswith(s.kind + ":"))
        sp = self.row(sl, "plugin:" + SP_ID)
        self.assertIs(sp.node, next(n for n in inv.plugins if n.key == "plugins/" + SP_ID))
        self.assertIsInstance(sp.node.target, M.PluginState)
        share = resolve.context_plugin(resolve.context_start(self.server), "superpowers")
        self.assertEqual(sp.at_start, share["start"])
        self.assertTrue(sp.on)
        c7 = self.row(sl, "plugin:" + F.CONTEXT7)
        self.assertEqual((c7.at_start, c7.when_used), (0, 1245))   # deferred tools
        self.assertIn(c7, sl.rows)
        notion = self.row(sl, "mcp:claude.ai Notion")
        self.assertEqual((notion.at_start, notion.when_used, notion.node.kind),
                         (301, 207, "server"))
        skill = self.row(sl, "skill:vercel-react-best-practices")
        self.assertIsInstance(skill.node.target, M.Skill)
        self.assertFalse(self.row(sl, "plugin:" + F.FRONTEND).on)     # off here

    def test_rows_with_nothing_at_start_are_free(self):
        sources.plugin_details("pyright-lsp", "1.0.0")
        _, sl = self.switches()
        for s in sl.free:
            self.assertFalse(s.at_start, s.key)
            self.assertFalse(s.when_used, s.key)
            self.assertTrue(s.why_none, s.key)
            self.assertEqual(s.suggestion, "")
        for s in sl.rows:
            self.assertTrue(s.at_start or s.when_used, s.key)
        self.assertEqual(self.row(sl, "plugin:" + F.PYRIGHT).why_none, "LSP only")
        self.assertEqual(self.row(sl, "plugin:" + F.GHOST).why_none, "not installed")
        self.assertEqual(self.row(sl, "skill:simplify").why_none, "off here")
        self.assertEqual(self.row(sl, "mcp:" + F.MCP_LOCAL).why_none,
                         "its MCP server is not in /context here")

    def test_not_measured(self):
        inv = resolve.inventory(self.server, M.NOT_TRUSTED)
        sl = resolve.switches(self.server, inv)
        self.assertIn("not measured", {s.why_none for s in sl.free})

    def test_little_evidence_no_suggestion(self):
        _, sl = self.switches()
        self.assertLess(sl.sessions_here, resolve.SWITCH_MIN_SESSIONS)
        self.assertLess(sl.sessions_all, resolve.SWITCH_MIN_SESSIONS)
        self.assertEqual({s.suggestion for s in sl.rows}, {""})

    def test_suggestions(self):
        self.sessions(self.server, 4, "cccc")      # 5 here with SID_BG
        self.session(self.server, "dddd0000-0000-4000-8000-000000000001",
                     skills=["superpowers:brainstorming"])
        self.session(self.runner, "dddd0000-0000-4000-8000-000000000002",
                     skills=["vercel-react-best-practices"])
        self.changed()
        _, sl = self.switches()
        self.assertGreaterEqual(sl.sessions_here, resolve.SWITCH_MIN_SESSIONS)
        # used here: none
        self.assertEqual(self.row(sl, "plugin:" + SP_ID).suggestion, "")
        # used elsewhere only
        self.assertEqual(self.row(sl, "skill:vercel-react-best-practices").suggestion, "here")
        # used nowhere: a plugin everywhere, an MCP server only here
        self.assertEqual(self.row(sl, "plugin:" + F.CONTEXT7).suggestion, "everywhere")
        self.assertEqual(self.row(sl, "mcp:claude.ai Notion").suggestion, "here")
        # already off: nothing to suggest
        self.assertEqual(self.row(sl, "plugin:" + F.FRONTEND).suggestion, "")
        # suggested first, then at start most first
        flags = [s.suggestion != "" for s in sl.rows]
        self.assertEqual(flags, sorted(flags, reverse=True))
        for part in (True, False):
            nums = [s.at_start for s in sl.rows if (s.suggestion != "") == part]
            known = [x for x in nums if x is not None]
            self.assertEqual(known, sorted(known, reverse=True))
            self.assertEqual(nums[len(known):], [None] * (len(nums) - len(known)))

    def test_here_needs_sessions_here(self):
        self.session(self.runner, "dddd0000-0000-4000-8000-000000000002",
                     skills=["vercel-react-best-practices"])
        self.sessions(self.runner, 4, "eeee")
        self.changed()
        _, sl = self.switches()
        self.assertLess(sl.sessions_here, resolve.SWITCH_MIN_SESSIONS)
        self.assertEqual(self.row(sl, "skill:vercel-react-best-practices").suggestion, "")
        # Used nowhere across enough sessions still counts.
        self.assertEqual(self.row(sl, "plugin:" + F.CONTEXT7).suggestion, "everywhere")

    def test_unreadable_usage(self):
        blank = {"sessions": 0, "skills": {}, "mcp": {}, "agents": {}}
        with mock.patch.object(resolve, "tool_usage", return_value={
                "here": blank, "all": dict(blank), "since": None, "skipped": 0,
                "readable": False}):
            _, sl = self.switches()
        self.assertFalse(sl.readable)
        for s in sl.rows + sl.free:
            self.assertIs(s.used_here, M.UNKNOWN)
            self.assertIs(s.used_all, M.UNKNOWN)
            self.assertEqual(s.suggestion, "")

    def test_json(self):
        _, sl = self.switches()
        json.dumps(M.to_jsonable(sl), default=str)


class InventoryWithoutPluginsGroupTest(SwitchBase):
    def test_no_plugins_group(self):
        inv, _ = self.switches()
        self.assertNotIn("plugins", [n.group for n in inv.nodes])
        self.assertEqual({n.kind for n in inv.plugins}, {"plugin"})
        ghost = next(n for n in inv.plugins if n.target.plugin.id == F.GHOST)
        self.assertIn(ghost, inv.nodes[0].children)      # still needs attention


if __name__ == "__main__":
    unittest.main()
