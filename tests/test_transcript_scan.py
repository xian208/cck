"""Reading a large transcript once (round-4 review item 2) and safely from
several threads (item 3): the shared line index, conversation() under a
lock, context_now from conversation(), and one inventory build of a place
at a time in the TUI loader."""

import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

# the repository (for cck) and this folder (for helpers), so the module
# also runs on its own
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cck import resolve, sources, tui


def _pair(i):
    return (json.dumps({"type": "assistant", "uuid": "a%d" % i,
                        "timestamp": "2026-12-01T00:00:00Z",
                        "message": {"id": "m%d" % i, "model": "claude-x",
                                    "usage": {"input_tokens": 10,
                                              "cache_read_input_tokens": i,
                                              "cache_creation_input_tokens": 1},
                                    "content": [{"type": "tool_use", "id": "t%d" % i,
                                                 "name": "Read",
                                                 "input": {"file_path": "/a/b.py"}}]}})
            + "\n" + json.dumps({"type": "user", "uuid": "r%d" % i, "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t%d" % i,
                             "content": "y" * 50}]}}) + "\n")


class ScanTest(unittest.TestCase):
    def setUp(self):
        sources.reset_memo()
        self.addCleanup(sources.reset_memo)
        d = tempfile.mkdtemp(prefix="cckscan")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        self.path = os.path.join(d, "t.jsonl")

    def write(self, text, mode="w"):
        with open(self.path, mode) as f:
            f.write(text)

    def test_grown_file_read_by_threads_counts_once(self):
        self.write("".join(_pair(i) for i in range(5)))
        self.assertEqual(len(sources.conversation(self.path)["results"]), 5)
        self.write("".join(_pair(i) for i in range(5, 6000)), "a")
        feed = sources._Conv.feed

        def slow_feed(conv, rec):   # widen the window two readers would share
            if rec.get("uuid") == "r100":
                threading.Event().wait(0.05)
            return feed(conv, rec)
        out = []
        with mock.patch.object(sources._Conv, "feed", slow_feed):
            ts = [threading.Thread(target=lambda: out.append(
                len(sources.conversation(self.path)["results"]))) for _ in range(3)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(out, [6000, 6000, 6000])
        self.assertEqual(sources.conversation(self.path)["turns"][0]["model"], "claude-x")

    def test_api_request_records_are_not_parsed(self):
        blob = json.dumps({"type": "api-request-blob", "message": {
            "role": "user", "content": [{"type": "tool_result", "tool_use_id": "t0",
                                         "content": "z" * 1000}]}}) + "\n"
        self.write(_pair(0) + blob)
        loads = []
        real = json.loads
        with mock.patch.object(sources.json, "loads", lambda b: loads.append(b) or real(b)):
            c = sources.conversation(self.path)
        self.assertEqual(len(c["results"]), 1)
        self.assertFalse(any(b.startswith(b'{"type":"api-request') for b in loads))

    def test_context_now_is_the_last_turn_or_a_later_compaction(self):
        self.write(_pair(0) + _pair(7))
        self.assertEqual(sources.context_now(self.path)["tokens"], 18)
        self.write(json.dumps({"type": "system", "subtype": "compact_boundary",
                               "timestamp": "2026-12-01T01:00:00Z",
                               "compactMetadata": {"preTokens": 900, "postTokens": 40}})
                   + "\n", "a")
        self.assertEqual(sources.context_now(self.path),
                         {"tokens": 40, "at": "2026-12-01T01:00:00Z", "compacted": True})
        self.write(_pair(9), "a")
        self.assertFalse(sources.context_now(self.path)["compacted"])

    def test_one_full_read_for_every_attachment_reader(self):
        att = lambda kind, extra: json.dumps(dict({"type": "attachment", "attachment": dict(
            {"type": kind}, **extra)}, uuid=kind)) + "\n"
        self.write(_pair(0)
                   + att("skill_listing", {"names": ["a"], "content": "- a: x",
                                           "isInitial": True})
                   + att("deferred_tools_delta", {"addedNames": ["mcp__s__t"]})
                   + att("hook_success", {"hookEvent": "Stop", "content": "hi",
                                          "hookName": "Stop"})
                   + json.dumps({"type": "attachment", "attachment": {
                       "type": "session_context", "email": "x@y"}}) + "\n")
        full = []
        real = sources._open_transcript

        class Counting:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def __iter__(self):
                full.append(self.f.tell())   # where the read starts
                return iter(self.f)

            def __getattr__(self, name):
                return getattr(self.f, name)
        with mock.patch.object(sources, "_open_transcript", lambda p: Counting(real(p))):
            sources.loaded_skills(self.path)
            sources.session_mcp_tools(self.path)
            sources.hook_scan(self.path)[0]
            sources.hook_scan(self.path)[1]
            sources.context_parts(self.path)
            sources.mcp_instruction_names(self.path)
        # one pass builds the index; each reader then iterates only the
        # bytes written after it (none here)
        self.assertEqual(full.count(0), 1)      # read from the start once
        idx = sources._index_memo[self.path][4]
        self.assertEqual(len(idx["skill_listing"]), 1)
        self.assertNotIn("session_context", idx)
        sizes = os.path.getsize(self.path)
        self.assertEqual(sources._index_memo[self.path][3], sizes)

    def test_hook_injections_skip_subagents(self):
        rec = lambda side: json.dumps({"type": "attachment", "isSidechain": side,
                                       "attachment": {"type": "hook_additional_context",
                                                      "hookEvent": "SessionStart",
                                                      "content": ["x" * 30]}}) + "\n"
        self.write(rec(False) + rec(True))
        self.assertEqual([i["chars"] for i in sources.hook_scan(self.path)[0]["items"]],
                         [30])

    def test_partial_last_line_still_read(self):
        line = json.dumps({"type": "attachment", "attachment": {
            "type": "skill_listing", "names": ["late"], "content": "- late: x",
            "isInitial": True}})
        self.write(_pair(0) + line)          # no newline yet
        self.assertEqual(sources.loaded_skills(self.path), ["late"])


class LoaderOneBuildTest(unittest.TestCase):
    def test_newer_inputs_wait_for_the_running_build(self):
        # No fake HOME here: a background Loader would start "claude plugin
        # list", "plugin details" and the bundled-skill search against the
        # real ~/.claude and claude, in threads that outlive this test and
        # write into the next test's fake HOME (test_tui_app's skill counts).
        with mock.patch.object(resolve, "prefetch_list"), \
                mock.patch.object(resolve, "prefetch_bundled"):
            loader = tui.Loader(background=True, context=False)
        gate, calls = threading.Event(), []

        def build(d, ctx, detail, **kw):
            calls.append(detail)
            gate.wait(5)
            return "inv-%d" % len(calls)
        ov = mock.Mock(states=[])
        with mock.patch.object(loader, "overview", return_value=ov), \
                mock.patch.object(loader, "loaded", return_value=True), \
                mock.patch.object(resolve, "inventory", build):
            d1 = mock.Mock()
            d1.session.session_id = "s1"
            loader.inventory("/x", detail=d1)
            for _ in range(5):                   # new detail objects arrive
                d2 = mock.Mock()
                d2.session.session_id = "s1"
                self.assertEqual(loader.inventory("/x", detail=d2), (None, False))
            threading.Event().wait(0.1)
            self.assertEqual(len(calls), 1)      # the first build only
            gate.set()
            for _ in range(100):
                inv = loader.inventory("/x", detail=d2)[0]
                if inv == "inv-2":
                    break
                threading.Event().wait(0.02)
            self.assertEqual(inv, "inv-2")
            self.assertEqual(len(calls), 2)      # then the latest one, once
            self.assertIs(calls[1], d2)

    def test_serials_are_never_reused(self):
        loader = tui.Loader(background=False, context=False)
        seen = set()
        for _ in range(2000):
            seen.add(loader._serial(object()))   # ids get reused, serials not
        self.assertEqual(len(seen), 2000)


if __name__ == "__main__":
    unittest.main()
