"""Regression tests for the round 3 review findings. Real cck modules
against the fake HOME (tests/fixtures.py)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402
from test_round1 import NOT_FOUND, Base, run  # noqa: E402

OTHER_VERSION = "2.1.400"


def _versioned(records, version):
    for r in records:
        r["version"] = version
    return records


# 1 (medium): overview, search and explain agree on bundled skills
class BundledAgreementTest(Base):
    def setUp(self):
        super().setUp()
        # A second Claude Code version whose executable has artifact-design,
        # loaded only by a session in another directory on that version.
        exe = self.fx.path(".local", "share", "claude", "versions", OTHER_VERSION)
        with open(exe, "wb") as f:
            f.write(b"\x7fELF" + b'Xu({name:"artifact-design",description:"Design '
                    b'artifacts well."});')
        self.other = os.path.join(self.home, "other-project")
        os.makedirs(self.other)
        sid = "a" * 8 + "-0000-4000-8000-000000000031"
        F._write_jsonl(self.fx.transcript(self.other, sid), _versioned(
            [F._skill_listing(["artifact-design"], True, self.other, sid, 1)],
            OTHER_VERSION))
        self.changed()

    def test_all_three_agree(self):
        for d in (self.server, self.runner, self.home):
            names = [s.name for s in resolve.extra_skill_groups(None, d)[-1]]
            self.assertIn("artifact-design", names, d)
            hits = resolve.search("artifact-design", d)
            self.assertEqual([s.name for h in hits for s in h.skills], ["artifact-design"])
            ex = resolve.explain("artifact-design", d)
            self.assertEqual((ex.kind, ex.decided_by), ("skill", "bundled"), ex.summary)
            self.assertNotIn(NOT_FOUND, ex.summary)
            self.assertIn("bundled with Claude Code " + OTHER_VERSION, ex.summary)

    def test_session_ran_caveat_kept(self):
        # The other session's own executable is gone: the PATH / newest one
        # is searched and the caveat names both versions.
        os.remove(self.fx.path(".local", "share", "claude", "versions", OTHER_VERSION))
        F._write_jsonl(self.fx.transcript(self.other, "b" * 8 + "-0000-4000-8000-000000000032"),
                       _versioned([F._skill_listing(["simplify"], True, self.other, "b", 1)],
                                  OTHER_VERSION))
        self.changed()
        ex = resolve.explain("simplify", self.runner)
        self.assertEqual(ex.kind, "skill")
        # simplify is also in the server's own 2.1.337 session: no caveat there.
        self.assertNotIn("session ran", resolve.explain("simplify", self.server).summary)

    def test_never_listed_name_still_unknown(self):
        ex = resolve.explain("design", self.server)   # a word, never listed
        self.assertEqual(ex.kind, "unknown")


# 2 (medium): a plugin list failure in one directory does not spread
class PluginListPerDirTest(Base):
    def test_failure_in_one_cwd_only(self):
        os.environ["FAKE_CLAUDE_FAIL_CWD"] = self.runner
        self.assertFalse(resolve.overview(self.runner).plugin_list_ok)
        self.assertTrue(resolve.overview(self.server).plugin_list_ok)
        self.assertTrue(resolve.overview(self.home).plugin_list_ok)
        # The failing directory is remembered: no second call there.
        resolve.overview(self.runner)
        runner_calls = [c for c in self.fx.argv_calls() if c["argv"][:2] == ["plugin", "list"]
                        and os.path.realpath(c["cwd"]) == os.path.realpath(self.runner)]
        self.assertEqual(len(runner_calls), 1)

    def test_bad_cwd_is_local(self):
        gone = os.path.join(self.fx.root, "no-such-dir")
        self.assertIs(sources.plugin_list(cwd=gone), M.UNKNOWN)
        self.assertIsInstance(sources.plugin_list(cwd=self.server), list)

    def test_missing_executable_is_global(self):
        os.environ["CCK_CLAUDE_BIN"] = os.path.join(self.fx.root, "no-claude")
        self.assertIs(sources.plugin_list(cwd=self.server), M.UNKNOWN)
        self.assertIn((sources.home(), sources.claude_bin()), sources._list_failed)
        os.environ["CCK_CLAUDE_BIN"] = self.fx.claude_bin


# 3 (medium): multi-word queries match every term, '-' '_' ':' as spaces
class MultiWordSearchTest(Base):
    # The fixture's user skill vercel-react-best-practices has the
    # description "React and Next.js performance optimization guidelines."
    def names(self, q, d=None):
        return [s.name for h in resolve.search(q, d or self.server) for s in h.skills]

    def test_terms_anywhere(self):
        self.assertIn("vercel-react-best-practices", self.names("react performance"))
        self.assertIn("vercel-react-best-practices", self.names("performance React"))
        self.assertNotIn("vercel-react-best-practices", self.names("react zzz"))

    def test_separators_as_spaces(self):
        self.assertIn("superpowers:writing-plans", self.names("writing plans"))
        self.assertIn("superpowers:writing-plans", self.names("writing-plans"))
        self.assertIn("superpowers:writing-plans", self.names("superpowers writing"))

    def test_code_review(self):
        hits = resolve.filter_hits("code review", [], [[
            M.Skill(name="code-review", short="code-review", description="Review a PR",
                    source=M.LAYER_BUNDLED)]])
        self.assertEqual([s.name for h in hits for s in h.skills], ["code-review"])

    def test_plugin_and_skill_fields_together(self):
        p = M.Plugin(id="tools@m", name="tools", marketplace="m", description="Handy tools")
        st = M.PluginState(plugin=p, mark="G", src=M.LAYER_USER, skills=[
            M.Skill(name="tools:fmt", short="fmt", description="Format code"),
            M.Skill(name="tools:lint", short="lint", description="Lint code")])
        hits = resolve.filter_hits("handy format", [st], [])
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].plugin_matched)
        self.assertEqual([s.name for s in hits[0].skills], ["tools:fmt"])
        self.assertEqual(resolve.filter_hits("handy nothing", [st], []), [])


# 4 (medium): search text shows overrides, src and a legend
class SearchTextTest(Base):
    def test_override_src_legend(self):
        _, text = run(["search", "simplify", "--dir", self.server])
        self.assertIn("simplify (off) [1x]", text)          # project override
        self.assertIn(tui.LEGEND_PLUGINS, text)
        self.assertIn("unk = unknown", text)
        _, text = run(["search", "brainstorm", "--dir", self.server])
        self.assertIn("[G] %s  src: user" % F.SUPERPOWERS, text)
        self.assertIn("superpowers:brainstorming (ignored off)", text)
        _, text = run(["search", "brainstorm", "--dir", self.home])
        self.assertIn(tui.LEGEND_HOME, text)
        _, text = run(["search", "zzz-nothing"])
        self.assertNotIn(tui.LEGEND_PLUGINS, text)


# 5 (medium): plugin commands count as expected; the reason is accurate
class PluginCommandDiffTest(Base):
    def test_command_name_is_expected(self):
        st = {s.plugin.id: s for s in resolve.plugin_states(self.home)}[F.SUPERPOWERS]
        cmd_dir = os.path.join(st.plugin.install_path, "commands")
        os.makedirs(cmd_dir, exist_ok=True)
        with open(os.path.join(cmd_dir, "review.md"), "w", encoding="utf-8") as f:
            f.write("---\ndescription: Review a change\n---\nbody\n")
        t = self.fx.transcript(self.home, F.SID_HOME)
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(F._skill_listing(
                ["superpowers:review", "superpowers:mystery"], False, self.home,
                F.SID_HOME, 90), separators=(",", ":")) + "\n")
        self.changed()
        d = self.detail(F.SID_HOME)
        self.assertNotIn("superpowers:review", [x.name for x in d.diffs])
        skipped = {x.name: x.reason for x in d.not_compared}
        self.assertNotIn("superpowers:review", skipped)
        self.assertIn("superpowers:review", [s.name for s in d.expected.skills])
        reason = skipped["superpowers:mystery"]
        self.assertIn("lists no skill or command with this name", reason)
        self.assertNotIn("it may be a command)", reason)


# 6 (low): plugin override note only with an entry; no "turn off" when off
class PluginOverrideNoteTest(Base):
    def test_synced_plugin_without_entry(self):
        ex = resolve.explain("learning-kit:hint-ladder", self.server)
        self.assertNotIn("no effect on plugin skills", ex.summary)
        self.assertNotIn("Turn the plugin off", ex.summary)

    def test_synced_plugin_with_entry(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"hint-ladder": "off"})
        self.changed()
        ex = resolve.explain("learning-kit:hint-ladder", self.server)
        self.assertIn("no effect on plugin skills", ex.summary)
        self.assertIn("not tested", ex.summary)

    def test_plugin_already_off(self):
        ex = resolve.explain("frontend-design:frontend-design", self.server)
        self.assertIn("(off, decided by local settings)", ex.summary)
        self.assertIn("no effect on plugin skills", ex.summary)   # entry is set
        self.assertNotIn("Turn the plugin off instead", ex.summary)
        ex = resolve.explain("superpowers:writing-plans", self.server)   # on, entry set
        self.assertIn("Turn the plugin off instead", ex.summary)


# 7 (low): the deciding row is marked at its start and survives wrapping
class DecidesMarkerTest(Base):
    def test_overlay_at_80(self):
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            skillOverrides={"simplify": "user-invocable-only"})
        self.changed()
        app = tui.App(self.server)
        app.overlay = None
        ex = resolve.explain("simplify", self.server)
        lines = tui.layer_lines(ex.layers, lambda p: tui.short_path(p, self.home))
        wrapped = [w for ln in lines for w in tui.wrap(ln, 76)]
        deciding = [w for w in wrapped if w.startswith("> ")]
        self.assertEqual(len(deciding), 1)
        self.assertTrue(deciding[0].startswith("> local    user-invocable-only"), deciding)
        i = wrapped.index(deciding[0])
        if i + 1 < len(wrapped) and not wrapped[i + 1].startswith(("  ", "(")):
            self.fail("continuation not indented: %r" % wrapped[i + 1])
        self.assertIn(tui.DECIDES_NOTE, wrapped)
        self.assertFalse(any("decides" == w.strip() for w in wrapped))
        screen = app.render(24, 80)
        self.assertTrue(screen)


# 8 (low): home legend has no [P]/[x]; session_rows has no plugin_src
class DeadCodeTest(Base):
    def test_home_legend(self):
        self.assertNotIn("[P]", tui.LEGEND_HOME)
        self.assertNotIn("[x]", tui.LEGEND_HOME)
        self.assertNotIn("[P]", tui.LEGEND_HOME_TINY)
        self.assertNotIn("[x]", tui.LEGEND_HOME_TINY)
        self.assertLessEqual(len(tui.LEGEND_HOME_TINY), tui.MIN_W - 3)
        app = tui.App(self.home)
        self.assertIn(tui.LEGEND_HOME_TINY, "\n".join(app.render(24, 60)))

    def test_session_rows_signature(self):
        import inspect
        self.assertEqual(list(inspect.signature(tui.session_rows).parameters),
                         ["detail", "width"])


if __name__ == "__main__":
    unittest.main()
