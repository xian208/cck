"""Regression tests for the round 6 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import datetime
import io
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import cli, resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402
from test_round1 import Base  # noqa: E402
from test_round5 import BundledBase, exe_bytes  # noqa: E402

LISTING_AT = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
LK_SKILLS = F.PLUGIN_SKILLS[F.LEARNING_KIT]

DATAVIZ = ("Use this skill whenever you are about to create ANY chart, graph "
           "— in ANY output medium.")
SIMPLIFY = "Review the changed code for reuse — quality only."


# 1 (high): 2.1.339 stores strings with a non-Latin-1 character as UTF-16LE
class Utf16DescriptionTest(BundledBase):
    def setUp(self):
        super().setUp()
        self.install({"2.1.339": exe_bytes(
            b"other" + DATAVIZ.encode("utf-16-le") + b"\x00\x00" +           # alone
            "simplify".encode("utf-16-le") + SIMPLIFY.encode("utf-16-le") +  # adjacent
            "tiny".encode("utf-16-le") + "Do a tiny — thing.".encode("utf-16-le"))})
        self.changed()
        self.exe = self.vdir("2.1.339")

    def test_utf16_forms_found(self):
        got = sources.bundled_evidence(self.exe, {
            "dataviz": DATAVIZ, "simplify": SIMPLIFY,
            "tiny": "Do a tiny — thing.",       # short prefix, adjacent
            "absent": "Nothing like this is in the executable at all."})
        self.assertEqual(got, {"dataviz": "desc", "simplify": "desc", "tiny": "desc",
                               "absent": None})
        # Not stored as UTF-8 at all: only the UTF-16LE forms can match.
        with open(self.exe, "rb") as f:
            self.assertNotIn(DATAVIZ[:48].encode("utf-8"), f.read())

    def test_schema_bumped(self):
        self.assertGreaterEqual(sources.BUNDLED_SCHEMA, 3)


# 2 (medium): listing lines with an alias
class AliasListingTest(Base):
    def test_regex(self):
        m = sources._LISTING_LINE.match("- ship-local (ship): On GitHub, commit")
        self.assertIsNotNone(m)
        self.assertEqual(m.groups(), ("ship-local", "ship", "On GitHub, commit"))
        m = sources._LISTING_LINE.match("- simplify: Review (the) changed code")
        self.assertEqual(m.groups(), ("simplify", None, "Review (the) changed code"))
        m = sources._LISTING_LINE.match("- name-only")
        self.assertEqual(m.groups(), ("name-only", None, None))
        m = sources._LISTING_LINE.match("- plug:skill (alias)")
        self.assertEqual(m.group(1), "plug:skill")

    def test_transcript_description(self):
        t = self.fx.transcript(self.server, F.SID_BG)
        rec = F._skill_listing(["ship-local"], True, self.server, F.SID_BG, 1)
        rec["attachment"]["content"] = "- ship-local (ship): On GitHub, commit and push"
        F._write_jsonl(t, [rec])
        self.changed()
        self.assertEqual(sources.listing_descriptions(t),
                         {"ship-local": "On GitHub, commit and push"})
        self.assertEqual(sources.loaded_skills(t), ["ship-local"])


# 3 (medium): not-compared count in the session header and SESSIONS pane
class NotComparedSummaryTest(Base):
    def setUp(self):
        super().setUp()
        lk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        loaded = [n for n in F.LOADED[F.SID_BG] if n not in LK_SKILLS]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        t = LISTING_AT - 30 * 86400
        for p in (lk + ".meta.json", os.path.join(lk, "skills")):
            os.utime(p, (t, t))
        self.changed()
        self.d = self.detail(F.SID_BG)
        self.n = len(self.d.not_compared)
        self.assertGreaterEqual(self.n, len(LK_SKILLS))

    def test_header(self):
        full = tui.session_summary(self.d)
        self.assertIn(", %d not compared, " % self.n, full)
        self.assertLess(full.index("pending"), full.index("not compared"))
        self.assertLess(full.index("not compared"), full.index("mcp"))
        short = tui._session_summary(self.d, True)
        self.assertIn("%d n/c" % self.n, short)
        # Narrowest: MCP dropped first, n/c kept.
        narrow = tui.session_summary(self.d, tui.dwidth(short) - 1)
        self.assertIn("%d n/c" % self.n, narrow)
        self.assertNotIn("mcp", narrow)

    def test_pending_unchanged(self):
        self.assertEqual(self.d.session.pending, resolve._count(self.d.diffs))

    def test_no_not_compared_no_part(self):
        self.d.not_compared = []
        self.assertNotIn("not compared", tui.session_summary(self.d))

    def test_sessions_pane(self):
        details = resolve.session_details()
        nc = {d.session.session_id: len(d.not_compared) for d in details}
        items = tui.left_items([], [d.session for d in details], self.home, {}, nc)
        texts = []
        for i, it in enumerate(items):
            if it["kind"] == "session" and it["session"].session_id == F.SID_BG:
                texts = [x["text"] for x in items[i + 1:i + 2] if x["kind"] == "info"]
        self.assertTrue(texts, items)
        # The long form does not fit the 24-column pane next to pending.
        self.assertIn("%d n/c" % self.n, texts[0])
        self.assertLessEqual(tui.dwidth(texts[0]), tui.LEFT_NARROW)
        # Without the counts (old callers) nothing about it is shown.
        plain = tui.left_items([], [d.session for d in details], self.home)
        self.assertFalse([x for x in plain if "not compared" in x.get("text", "")])

    def test_info_line_for_session_without_pending(self):
        s = M.Session(session_id="abc", short_id="abc", cwd=self.home,
                      pending={"+": 0, "-": 0, "?": 0})
        items = tui.left_items([], [s], self.home, {}, {"abc": 10})
        self.assertEqual([x["text"] for x in items if x["kind"] == "info"],
                         ["    10 not compared"])

    def test_rows_order(self):
        rows = [r for r in tui.session_rows(self.d, 100) if r["kind"] == "sskill"]
        skipped = {x.name for x in self.d.not_compared}
        kinds = []
        for r in rows:
            if r["name"] in skipped:
                kinds.append("nc")
            elif r["text"][1:3].strip():
                kinds.append("diff")
            else:
                kinds.append("match")
        self.assertIn("nc", kinds)
        self.assertEqual(kinds, sorted(kinds, key=["diff", "nc", "match"].index), kinds)


# 4 (medium): CLI text output passes third-party fields through clean()
EVIL = "evil\x1b]0;PWNED\x07\x1b[2J\x9b31m‮"
BAD = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f‮]")


class CliCleanTest(Base):
    def setUp(self):
        super().setUp()
        md = os.path.join(self.fx.path(".claude", "plugins", "cache", F.MKT),
                          "frontend-design", "1.1.1", "skills", "frontend-design", "SKILL.md")
        with open(md, "w", encoding="utf-8") as f:
            f.write("---\nname: %s\ndescription: x\x1b[31mred\x85\n---\n" % EVIL)
        self.changed()

    def run_cli(self, argv):
        out = io.StringIO()
        cli.main(argv, out=out)
        return out.getvalue()

    def test_no_control_characters(self):
        seen = False
        for argv in (["search", "evil", "--dir", self.server],
                     ["sessions"],
                     ["overview", "--dir", self.server],
                     ["overview", "--dir", self.home],
                     ["explain", "frontend-design", "--dir", self.server],
                     ["explain", "frontend-design:" + EVIL, "--dir", self.server]):
            text = self.run_cli(argv)
            self.assertFalse(BAD.search(text), (argv, BAD.findall(text)))
            seen = seen or "evil" in text
        self.assertTrue(seen)   # the planted name did reach the output

    def test_writer_keeps_tabs_and_newlines(self):
        out = io.StringIO()
        w = cli.CleanWriter(out)
        w.write("a\tb\nc\x1bd\x9b\n")
        self.assertEqual(out.getvalue(), "a\tb\nc d \n")

    def test_json_not_cleaned(self):
        import json
        data = json.loads(self.run_cli(["search", "evil", "--dir", self.server, "--json"]))
        names = [s["name"] for h in data["hits"] for s in h["skills"]]
        self.assertIn("frontend-design:" + EVIL, names)   # data kept exact


# 6 (low): dead helper removed
class DeadHelperTest(unittest.TestCase):
    def test_is_unknown_gone(self):
        self.assertFalse(hasattr(M, "is_unknown"))


if __name__ == "__main__":
    unittest.main()
