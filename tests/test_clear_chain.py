"""/clear starts a new transcript while the process keeps what it loaded: cck reads
the earlier transcript's skill and MCP records for it (2.1.345)."""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: F401  (keeps tests away from the real tmux)

from cck import resolve, sources, tui

OLD = "a13b440b-e066-476c-996a-336b22a380bd"
NEW = "9a1acac3-af49-405f-be3e-830e08c1b9cb"


def att(kind, ts, **kw):
    return {"type": "attachment", "timestamp": ts, "attachment": dict(type=kind, **kw)}


class ClearChainTest(unittest.TestCase):
    def setUp(self):
        self.dir = self.enterContext(tempfile.TemporaryDirectory())
        self.old = os.path.join(self.dir, OLD + ".jsonl")
        self.new = os.path.join(self.dir, NEW + ".jsonl")
        self.write(self.old, [
            att("skill_listing", "2026-12-11T06:51:40Z", isInitial=True, names=["a", "b"],
                content="- a: x\n- b: y"),
            att("deferred_tools_delta", "2026-12-11T06:51:40Z",
                addedNames=["mcp__claude-artifacts__guide", "mcp__claude_ai_Gmail__send"],
                removedNames=[])])
        self.write(self.new, [
            {"type": "derived-from", "v": 1, "sessionId": NEW,
             "sessions": [{"type": "claude_code_session", "id": OLD, "via": "clear"}]},
            {"type": "user", "timestamp": "2026-12-11T06:54:22Z", "message": {}}])
        sources.reset_memo()

    def write(self, path, recs):
        with open(path, "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in recs)

    def test_follows_clear(self):
        self.assertEqual(sources.cleared_from(self.new), self.old)
        self.assertIsNone(sources.cleared_from(self.old))
        self.assertEqual(sources.loaded_skills(self.new), ["a", "b"])
        self.assertEqual(sources.mcp_tool_servers(self.new), {"claude-artifacts",
                                                              "claude_ai_Gmail"})

    def test_only_via_clear(self):
        self.write(self.new, [{"type": "derived-from", "sessionId": NEW,
                               "sessions": [{"id": OLD, "via": "fork"}]}])
        sources.reset_memo()
        self.assertIsNone(sources.cleared_from(self.new))

    def test_off_but_loaded_mcp_needs_restart(self):
        s = SimpleNamespace(transcript=self.new, cwd="/srv/w", relisting=False, pending={},
                            version=None)
        with mock.patch.object(sources, "disabled_mcp_servers",
                               return_value={"claude-artifacts", "claude.ai Gmail",
                                             "claude.ai Notion"}):
            s.mcp_restart = resolve._mcp_restart(s)
        self.assertEqual(s.mcp_restart, ["claude-artifacts", "claude.ai Gmail"])
        self.assertTrue(tui.session_attention(s))


if __name__ == "__main__":
    unittest.main()
