"""What counts as "needs attention" (approved 2026-12-09): only what the
user can act on goes in Needs attention and in the "! " line 3. A changed
CLAUDE.md / memory file and a loaded skill whose source is not found are
shown in plain words, dim; a skill the session's Claude Code program text
lacks but another examined version's (cached) has is built in."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, select_item  # noqa: E402
from cck import inventory as I  # noqa: E402
from cck import model as M  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from test_resolve_skills import BUILTIN_DETAILS  # noqa: E402

SKILL = "workflow-authoring"
DESC = "Reference for writing a Workflow tool script (script API and gotchas)."


def nodes_of(inv):
    return [n for _, n in I.walk(inv.nodes)]


class AttentionRuleTest(Base):
    def setUp(self):
        super().setUp()
        enc = sources.encode_path(self.home)
        self.mem = self.fx.path(".claude", "projects", enc, "memory", "MEMORY.md")

    def real_case(self, cached=True):
        """The session plugin-toggle-scope-display as seen on 2026-12-09:
        its MEMORY.md (auto-memory) changed since it started, and it loaded
        a bare skill its own Claude Code program text does not contain;
        with cached, another version's cached scan has it."""
        # built-in plugin skills known, so a bare name can be judged
        self.edit_data(lambda dd: dd["details"].update(BUILTIN_DETAILS))
        exp = resolve.expected_skills(self.home)
        names = [s.name for s in exp.skills] + [SKILL]
        os.makedirs(os.path.dirname(self.mem), exist_ok=True)
        with open(self.mem, "w", encoding="utf-8") as f:
            f.write("- note one\n")
        t = self.fx.transcript(self.home, F.SID_HOME)
        listing = F._skill_listing(names, True, self.home, F.SID_HOME, 1)
        listing["attachment"]["content"] = listing["attachment"]["content"].replace(
            "- %s: desc" % SKILL, "- %s: %s" % (SKILL, DESC))
        read = dict(listing, uuid="u-2", parentUuid="p-2", attachment={
            "type": "instructions", "files": [
                {"path": self.mem, "type": "AutoMem", "content": "- note one"}]})
        F._write_jsonl(t, [listing, read])
        with open(self.mem, "a", encoding="utf-8") as f:
            f.write("- note two, written by the session\n")
        if cached:
            folder = os.path.join(sources.cache_dir(), "bundled")
            os.makedirs(folder, exist_ok=True)
            other = self.fx.path(".local", "share", "claude", "versions", "2.1.330")
            with open(os.path.join(folder, "other.json"), "w", encoding="utf-8") as f:
                json.dump({"stamp": "v%d|%s|1|1" % (sources.BUNDLED_SCHEMA, other),
                           "exe": other, "size": 1, "mtime_ns": 1,
                           "results": {"%s\t%s" % (SKILL, DESC[:48]): "name",
                                       "simplify\tx": None}}, f)
        self.changed()
        d = self.detail(F.SID_HOME)
        return d, resolve.inventory(self.home, resolve.context_start(self.home), d)

    def node(self, inv, pred):
        found = [n for n in nodes_of(inv) if pred(n)]
        self.assertTrue(found, [n.key for n in nodes_of(inv)])
        return found[0]

    def test_changed_memory_not_in_attention(self):
        d, inv = self.real_case()
        md = self.node(inv, lambda n: n.group == "claude-md" and n.kind == "file"
                       and n.name.endswith("MEMORY.md"))
        self.assertEqual(md.state, "changed since the session started")
        self.assertNotIn("restart", md.state)
        self.assertEqual(md.attention, "")
        self.assertIn("a new session reads the new text", md.detail)
        att = [n for n in inv.nodes if n.group == "attention"]
        self.assertFalse(att and any(k is md for k in att[0].children))
        self.assertNotIn("MEMORY", inv.headline)
        self.assertNotIn("changed", inv.headline)
        # its panel: plain words, no "!"
        lines = tui.node_panel(md, None, 120, inv)
        self.assertIn("a new session reads the new text", lines[1][0])
        self.assertIsNone(lines[1][1])
        self.assertFalse(any(text.startswith("! ") for text, _ in lines))

    def test_found_in_another_version_is_built_in(self):
        d, inv = self.real_case()
        b = d.bundled[SKILL]
        self.assertEqual(b.found_in, "2.1.330")
        self.assertNotIn(SKILL, {x.name for x in d.diffs})
        self.assertNotIn(M.DIFF_UNEXPLAINED, {x.kind for x in d.diffs})
        n = self.node(inv, lambda n: n.kind == "skill" and n.name == SKILL)
        self.assertEqual(n.state, "built in (Claude Code), loaded")
        self.assertEqual(n.state_short, "built in")
        self.assertTrue(n.note.startswith("found in another version's program file"))
        self.assertIn("2.1.330", n.detail)
        self.assertEqual(n.attention, "")
        self.assertIn("found in another version's program file", resolve.bundled_text(b))
        # its panel says where it was found, no "!"
        lines = tui.sskill_panel(n.ref, 120)
        self.assertIn("built in (Claude Code)", lines[0][0])
        self.assertIn("found in Claude Code 2.1.330's program file, not in %s's"
                      % F.CC_VERSION, lines[2][0])
        self.assertFalse(any(text.startswith("! ") for text, _ in lines))

    def test_truly_unknown_is_source_not_found(self):
        d, inv = self.real_case(cached=False)
        self.assertEqual({x.name: x.kind for x in d.diffs}.get(SKILL), M.DIFF_UNEXPLAINED)
        n = self.node(inv, lambda n: n.kind == "skill" and n.name == SKILL)
        self.assertEqual(n.state, "loaded, source not found")
        self.assertEqual(n.attention, "")
        att = [x for x in inv.nodes if x.group == "attention"]
        self.assertFalse(att and any(k is n for k in att[0].children))
        self.assertNotIn("source", inv.headline)
        lines = tui.node_panel(n, None, 120, inv)
        self.assertTrue(lines[1][0].startswith("source not found"), lines)
        self.assertIsNone(lines[1][1])
        # the session list does not count it as pending
        self.assertEqual(tui.fmt_pending({"+": 0, "-": 0, "?": 1}), "pending none")
        self.assertFalse(tui.session_attention(d.session))

    def test_headline_only_actionable(self):
        d, inv = self.real_case(cached=False)
        att = [x for x in inv.nodes if x.group == "attention"]
        for k in (att[0].children if att else []):
            self.assertTrue(k.attention)
            self.assertNotEqual(k.group, "claude-md")
            self.assertNotIn("source not found", k.state)
        if inv.warn:
            self.assertTrue(att)
            self.assertEqual(inv.headline, I.attention_text(att[0].children))
        else:
            self.assertFalse(att)

    def test_real_case_tui_line_3(self):
        self.real_case()
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        inv = app.inventory()[0]
        self.assertNotIn("MEMORY", inv.headline)
        self.assertNotIn("source", inv.headline)


class AttentionTextTest(unittest.TestCase):
    def test_only_actionable_items_counted(self):
        items = [M.Node(key="a", name="s", kind="skill", group="skills",
                        state="off here, still loaded: restart", attention="x")]
        self.assertEqual(I.attention_text(items),
                         "restart needed: 1 skill turned off but still loaded")
        self.assertIsNone(I._attention([M.Node(
            key="m", name="MEMORY.md", kind="file", group="claude-md",
            state=I.CHANGED_STATE[0])]))

    def test_old_version_is_actionable(self):
        s = M.Session(session_id="s", short_id="s", cwd="/x", version="2.1.317")
        orig = resolve.version_behind
        resolve.version_behind = lambda v: "2.1.339" if v == "2.1.317" else None
        try:
            n = I._version_node(s)
        finally:
            resolve.version_behind = orig
        self.assertEqual(n.name, "Claude Code 2.1.317")
        g = I._attention([], [n])
        self.assertEqual(I.attention_text(g.children),
                         "restart needed: old Claude Code 2.1.317")
        self.assertEqual(I.attention_text(g.children, short=2), "restart: old version")


if __name__ == "__main__":
    unittest.main()
