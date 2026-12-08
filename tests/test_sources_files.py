"""cck.sources file readers: paths, settings layers, JSON and frontmatter,
skill directories, projects, transcripts (listings, MCP status, aliases),
special and damaged files. Real cck modules against the fake HOME."""

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import LISTING_AT, ROOT, Base, run, run_json  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


class PathsTest(Base):
    def test_paths_follow_env(self):
        self.assertEqual(sources.home(), self.fx.home)
        self.assertEqual(sources.claude_dir(), self.fx.path(".claude"))
        self.assertEqual(sources.claude_json_path(), self.fx.path(".claude.json"))
        self.assertEqual(sources.cache_dir(), self.fx.path(".cache", "cck"))
        self.assertEqual(sources.claude_bin(), self.fx.claude_bin)
        with mock.patch.dict(os.environ):
            os.environ.pop("CCK_CLAUDE_BIN")
            self.assertEqual(sources.claude_bin(), "claude")

    def test_encode_path(self):
        self.assertEqual(sources.encode_path("/home/u/a-b_c.d"), "-home-u-a-b-c-d")


class FilesTest(Base):
    def test_read_json(self):
        self.assertIsNone(sources.read_json(self.fx.path("nope.json")))
        bad = self.fx.path("bad.json")
        F._write(bad, "{not json")
        self.changed()
        self.assertIs(sources.read_json(bad), M.UNKNOWN)
        self.assertEqual(sources.read_json(self.fx.path(".claude", "settings.json"))["model"],
                         "opus")

    def test_frontmatter(self):
        fm = sources.parse_frontmatter('---\nname: x\ndescription: "a: b"\n---\nbody\n')
        self.assertEqual(fm, {"name": "x", "description": "a: b"})
        fm = sources.parse_frontmatter("---\nname: y\ndescription: >\n  line one\n  line two\n"
                                       "license: MIT\n---\n")
        self.assertEqual(fm["description"], "line one line two")
        self.assertEqual(fm["license"], "MIT")
        self.assertEqual(sources.parse_frontmatter("no frontmatter"), {})

    def test_settings_layers_server(self):
        L = sources.read_settings_layers(self.fx.projects["server"])
        self.assertEqual(set(L), set(M.SETTINGS_LAYERS))
        self.assertTrue(L["user"].enabled_plugins[F.SUPERPOWERS])
        self.assertEqual(L["project"].enabled_plugins, {F.PYRIGHT: True})
        self.assertEqual(L["local"].enabled_plugins, {F.FRONTEND: False})
        self.assertEqual(L["local"].skill_overrides, F.SERVER_LOCAL_OVERRIDES)
        self.assertFalse(L["project"].same_as_user)

    def test_settings_layers_home_and_missing(self):
        L = sources.read_settings_layers(self.fx.home)
        self.assertTrue(L["project"].same_as_user)
        self.assertEqual(L["local"].enabled_plugins, {F.CONTEXT7: False})
        L = sources.read_settings_layers(self.fx.projects["runner"])
        self.assertFalse(L["project"].exists)
        self.assertIsNone(L["project"].data)
        self.assertEqual(L["project"].enabled_plugins, {})

    def test_settings_layers_corrupt(self):
        F._write(self.fx.path(".claude", "settings.json"), "{broken")
        self.changed()
        L = sources.read_settings_layers(self.fx.projects["runner"])
        self.assertTrue(L["user"].exists)
        self.assertIs(L["user"].data, M.UNKNOWN)
        self.assertIs(L["user"].enabled_plugins, M.UNKNOWN)
        self.assertIs(L["user"].skill_overrides, M.UNKNOWN)

    def test_usage(self):
        u = sources.usage()
        self.assertEqual(u["plugins"][F.SUPERPOWERS].count, 48)
        self.assertIn("cc-plugin-tips@builtin", u["plugins"])
        self.assertEqual(u["skills"]["simplify"].last_used_ms, 1794943962901)
        F._write(self.fx.path(".claude.json"), "{")
        self.assertEqual(sources.usage(), {"plugins": M.UNKNOWN, "skills": M.UNKNOWN})
        os.remove(self.fx.path(".claude.json"))
        self.changed()
        self.assertEqual(sources.usage(), {"plugins": M.UNKNOWN, "skills": M.UNKNOWN})

    def test_session_files(self):
        F._write(self.fx.path(".claude", "sessions", "9999.json"), "{bad")
        self.changed()
        sf = sources.session_files()
        self.assertEqual(set(sf), {F.SID_HOME, F.SID_STALE})
        self.assertEqual(sf[F.SID_HOME]["tmux"], "0:@0.%0")

    def test_session_files_missing_dir(self):
        shutil.rmtree(self.fx.path(".claude", "sessions"))
        self.changed()
        self.assertEqual(sources.session_files(), {})


# JSON / text readers refuse devices, FIFOs and huge files
@unittest.skipUnless(hasattr(os, "mkfifo") and os.path.exists("/dev/zero"), "POSIX only")
class SpecialFileTest(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(self.fifo)

    def test_readers(self):
        for path in ("/dev/zero", self.fifo):
            self.assertIs(sources.read_json(path), M.UNKNOWN, path)
            self.assertIsNone(sources._read_text(path), path)
        self.assertIsNone(sources.read_json(os.path.join(self.tmp, "missing.json")))

    def test_oversized(self):
        big = os.path.join(self.tmp, "big.json")
        with open(big, "wb") as f:
            f.truncate(sources.MAX_FILE_BYTES + 1)
        self.assertIs(sources.read_json(big), M.UNKNOWN)
        self.assertIsNone(sources._read_text(big))

    def test_project_layers(self):
        cdir = os.path.join(self.server, ".claude")
        for name, target in (("settings.json", "/dev/zero"),
                             ("settings.local.json", self.fifo)):
            os.remove(os.path.join(cdir, name))
            os.symlink(target, os.path.join(cdir, name))
        self.changed()
        layers = sources.read_settings_layers(self.server)
        self.assertIs(layers[M.LAYER_PROJECT].data, M.UNKNOWN)
        self.assertIs(layers[M.LAYER_LOCAL].data, M.UNKNOWN)
        self.assertIs(layers[M.LAYER_LOCAL].enabled_plugins, M.UNKNOWN)
        code, _ = run(["overview", "--dir", self.server])
        self.assertEqual(code, 0)


class DeepJsonTest(Base):
    """Deeply nested JSON must not crash (RecursionError)."""

    def test_deep_settings_and_transcript(self):
        F._write(self.fx.path(".claude", "settings.json"), "[" * 100000)
        with open(self.fx.transcript(self.server, F.SID_BG), "a") as f:
            f.write('{"attachment":{"type":"skill_listing","names":' + "[" * 100000 + "\n")
        self.changed()
        ov = run_json(["overview", "--dir", self.server, "--json"])
        st = {s["plugin"]["id"]: s for s in ov["states"]}
        self.assertEqual(st[F.SUPERPOWERS]["mark"], "unknown")
        self.assertEqual(sources._parse_json("[" * 100000), M.UNKNOWN)
        run_json(["sessions", "--json"])


class SkillsTest(Base):
    def test_plugin_skills(self):
        ip = self.fx.path(".claude", "plugins", "cache", F.MKT, "superpowers", "7.0.2")
        sk = sources.plugin_skills(ip, "superpowers")
        self.assertEqual([s.name for s in sk], F.PLUGIN_SKILLS[F.SUPERPOWERS])
        self.assertEqual(sk[0].short, "brainstorming")
        self.assertEqual(sk[0].description, F.DESCRIPTIONS["brainstorming"])
        lua = self.fx.path(".claude", "plugins", "cache", F.MKT, "lua-lsp", "1.0.0")
        self.assertEqual(sources.plugin_skills(lua, "lua-lsp"), [])
        self.assertIs(sources.plugin_skills(None, "x"), M.UNKNOWN)
        self.assertIs(sources.plugin_skills(self.fx.path("missing"), "x"), M.UNKNOWN)

    def test_plugin_commands_count_as_skills(self):
        ip = self.fx.path("cmdplugin")
        os.makedirs(os.path.join(ip, "commands"))
        with open(os.path.join(ip, "commands", "commit.md"), "w") as f:
            f.write("---\nallowed-tools: Bash(git add:*)\ndescription: Create a git commit\n"
                    "---\nbody\n")
        with open(os.path.join(ip, "commands", "notes.txt"), "w") as f:
            f.write("ignored")
        self.changed()
        sk = sources.plugin_skills(ip, "commit-commands")
        self.assertEqual([s.name for s in sk], ["commit-commands:commit"])
        self.assertEqual(sk[0].description, "Create a git commit")

    def test_synced_plugin_skills(self):
        ip = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        self.assertEqual([s.name for s in sources.plugin_skills(ip, "learning-kit")],
                         F.PLUGIN_SKILLS[F.LEARNING_KIT])

    def test_user_skills(self):
        sk = sources.user_skills()
        self.assertEqual([s.name for s in sk], F.USER_SKILLS)
        self.assertEqual(sk[0].source, M.LAYER_SKILLS)
        shutil.rmtree(self.fx.path(".claude", "skills"))
        self.changed()
        self.assertEqual(sources.user_skills(), [])

    def test_synced_skills(self):
        sk = sources.synced_skills()
        self.assertEqual([s.name for s in sk], F.SYNCED_SKILLS)
        self.assertTrue(all(s.source == M.LAYER_ACCOUNT for s in sk))
        self.assertEqual(sk[1].description, F.DESCRIPTIONS["pdf"])


class UnreadableSkillsDirTest(Base):
    """An unreadable ~/.claude/skills is unknown, not empty."""

    def setUp(self):
        super().setUp()
        if os.geteuid() == 0:
            self.skipTest("root can read anything")
        d = self.fx.path(".claude", "skills")
        os.chmod(d, 0)
        self.addCleanup(lambda: os.path.isdir(d) and os.chmod(d, 0o755))
        self.changed()

    def test_unknown_and_no_certain_diffs(self):
        self.assertIs(sources.user_skills(), M.UNKNOWN)
        self.assertIs(sources.synced_skills(), M.UNKNOWN)
        d = self.detail(F.SID_BG)
        self.assertEqual([x for x in d.diffs if x.name.startswith("anthropic-skills:")], [])
        self.assertIn(resolve.USER_SKILLS_UNKNOWN, d.expected.unknown_plugins)
        run(["search", "pdf"])
        tui.App(self.home).render(24, 80)

    def test_missing_dirs_are_empty(self):
        os.chmod(self.fx.path(".claude", "skills"), 0o755)
        shutil.rmtree(self.fx.path(".claude", "skills"))
        self.changed()
        self.assertEqual(sources.user_skills(), [])
        self.assertEqual(sources.synced_skills(), [])


class ProjectsTest(Base):
    def test_projects(self):
        ps = {p.path: p for p in sources.projects()}
        fx = self.fx
        self.assertEqual(set(ps), set(fx.projects.values()) | {fx.missing_project})
        self.assertTrue(ps[fx.home].is_home)
        self.assertTrue(ps[fx.home].has_transcripts)
        self.assertTrue(ps[fx.projects["server"]].has_transcripts)
        self.assertFalse(ps[fx.projects["runner"]].has_transcripts)   # memory/ only
        self.assertFalse(ps[fx.missing_project].exists)
        self.assertTrue(ps[fx.missing_project].in_claude_json)
        self.assertEqual(sources.projects()[0].path, fx.home)

    def test_projects_decoded_from_dirs_only(self):
        # Without ~/.claude.json, names are decoded against the filesystem,
        # including "-" that stands for "-" rather than "/".
        os.remove(self.fx.path(".claude.json"))
        self.changed()
        ps = {p.path: p for p in sources.projects()}
        self.assertIn(self.fx.projects["server"], ps)
        self.assertIn(self.fx.projects["runner"], ps)
        self.assertIn(self.fx.home, ps)
        self.assertFalse(any(p.in_claude_json for p in ps.values()))
        self.assertNotIn("/tmp/deleted/project", ps)

    def test_projects_corrupt_claude_json(self):
        F._write(self.fx.path(".claude.json"), "{")
        self.changed()
        paths = [p.path for p in sources.projects()]
        self.assertIn(self.fx.projects["server"], paths)


# an ambiguous transcript folder name maps to the real directory
class DecodeAmbiguousTest(Base):
    def setUp(self):
        super().setUp()
        self.w = os.path.join(self.home, "w")
        self.real = os.path.join(self.w, "my-proj")
        self.decoy = os.path.join(self.w, "my", "proj")
        os.makedirs(self.real)
        os.makedirs(self.decoy)
        sid = "c" * 8 + "-0000-4000-8000-000000000041"
        F._write_jsonl(self.fx.transcript(self.real, sid), [
            F._message("user", "hi", self.real, sid, 1)])
        self.changed()

    def test_decode_prefers_exact_match_at_a_level(self):
        enc = sources.encode_path(self.real)
        self.assertEqual(enc, sources.encode_path(self.decoy))
        self.assertEqual(sources._decode_fs(enc), self.real)

    def test_projects_uses_transcript_cwd(self):
        paths = [p.path for p in sources.projects()]
        self.assertIn(self.real, paths)
        self.assertNotIn(self.decoy, paths)

    def test_transcript_cwd_wins_over_decoding(self):
        # Only the deeper path is in the transcript: it is the right one.
        shutil.rmtree(os.path.dirname(self.fx.transcript(self.real, "x")))
        sid = "d" * 8 + "-0000-4000-8000-000000000042"
        F._write_jsonl(self.fx.transcript(self.decoy, sid), [
            F._message("user", "hi", self.decoy, sid, 1)])
        self.changed()
        paths = [p.path for p in sources.projects()]
        self.assertIn(self.decoy, paths)
        self.assertNotIn(self.real, paths)


class TranscriptTest(Base):
    def test_transcript_path(self):
        self.assertEqual(sources.transcript_path(self.fx.home, F.SID_HOME),
                         self.fx.transcript(self.fx.home, F.SID_HOME))
        self.assertIsNone(sources.transcript_path(self.fx.home, "nope"))

    def test_loaded_skills_fixture(self):
        for cwd, sid in ((self.fx.home, F.SID_HOME), (self.fx.projects["server"], F.SID_BG)):
            self.assertEqual(sources.loaded_skills(self.fx.transcript(cwd, sid)), F.LOADED[sid])

    def test_mcp_status_fixture(self):
        for cwd, sid in ((self.fx.home, F.SID_HOME), (self.fx.projects["server"], F.SID_BG)):
            m = sources.mcp_status(self.fx.transcript(cwd, sid))
            self.assertEqual(M.to_jsonable(m), F.MCP[sid])

    def _jsonl(self, records, tail=""):
        p = os.path.join(self.fx.root, "t.jsonl")
        F._write_jsonl(p, records, tail)
        return p

    def test_reset_delta_and_duplicates(self):
        h, sid = self.fx.home, "s"
        p = self._jsonl([
            F._skill_listing(["early"], False, h, sid, 1),          # delta before initial
            F._skill_listing(["a", "b"], True, h, sid, 2),
            F._skill_listing(["c"], False, h, sid, 3),
            F._skill_listing(["a", "b", "c"], True, h, sid, 4),     # resumed: full repeat
            F._skill_listing(["c", "d"], False, h, sid, 5),         # duplicate c
            F._skill_listing(["d"], False, h, sid, 6),
        ])
        self.assertEqual(sources.loaded_skills(p), ["a", "b", "c", "d"])

    def test_no_initial_or_missing(self):
        p = self._jsonl([F._skill_listing(["x"], False, "/", "s", 1),
                         F._message("user", "hi", "/", "s", 2)])
        self.assertIs(sources.loaded_skills(p), M.UNKNOWN)
        self.assertIs(sources.mcp_status(p), M.UNKNOWN)
        self.assertIs(sources.loaded_skills(self.fx.path("missing.jsonl")), M.UNKNOWN)
        self.assertIs(sources.mcp_status(self.fx.path("missing.jsonl")), M.UNKNOWN)

    def test_empty_initial_is_empty_list(self):
        p = self._jsonl([F._skill_listing([], True, "/", "s", 1)])
        self.assertEqual(sources.loaded_skills(p), [])


class InitialWithoutNamesTest(Base):
    """An unreadable full listing resets to unknown."""

    def path(self, records):
        p = os.path.join(self.fx.root, "t.jsonl")
        F._write_jsonl(p, records)
        return p

    def rec(self, att):
        return {"type": "attachment", "attachment": dict(type="skill_listing", **att)}

    def test_reset_to_unknown(self):
        p = self.path([self.rec({"isInitial": True, "names": ["a", "b"]}),
                       self.rec({"isInitial": True, "content": "- c"}),
                       self.rec({"isInitial": False, "names": ["d"]})])
        self.assertIs(sources.loaded_skills(p), M.UNKNOWN)

    def test_later_valid_initial_recovers(self):
        p = self.path([self.rec({"isInitial": True, "content": "- c"}),
                       self.rec({"isInitial": True, "names": ["x"]}),
                       self.rec({"isInitial": False, "names": ["y"]})])
        self.assertEqual(sources.loaded_skills(p), ["x", "y"])


# MCP keys come from the last record that has them
class McpStatusTest(Base):
    def write_transcript(self, records):
        path = self.fx.transcript(self.home, F.SID_HOME)
        F._write_jsonl(path, records)
        self.changed()
        return path

    def delta(self, n, **keys):
        rec = F._mcp_delta([], [], self.home, F.SID_HOME, n)
        for k in ("pendingMcpServers", "failedMcpServers"):
            rec["attachment"].pop(k)
        rec["attachment"].update(keys)
        return rec

    def test_key_from_earlier_record(self):
        path = self.write_transcript([self.delta(1, pendingMcpServers=["design"]),
                                      self.delta(2), self.delta(3)])
        m = sources.mcp_status(path)
        self.assertEqual(m.pending, ["design"])
        self.assertIs(m.failed, M.UNKNOWN)
        d = M.SessionDetail(session=M.Session("s", "s", self.home), mcp=m)
        self.assertEqual(tui.fmt_mcp(m), "mcp: 1 pend unk fail")
        self.assertIn("failed: unknown", tui.mcp_text(d))

    def test_no_key_anywhere_is_unknown_not_ok(self):
        path = self.write_transcript([self.delta(1), self.delta(2)])
        m = sources.mcp_status(path)
        self.assertIs(m.pending, M.UNKNOWN)
        self.assertIs(m.failed, M.UNKNOWN)
        self.assertEqual(tui.fmt_mcp(m), "mcp unknown")

    def test_later_empty_list_wins(self):
        path = self.write_transcript([self.delta(1, pendingMcpServers=["design"],
                                                 failedMcpServers=[]),
                                      self.delta(2, pendingMcpServers=[])])
        m = sources.mcp_status(path)
        self.assertEqual((m.pending, m.failed), ([], []))
        self.assertEqual(tui.fmt_mcp(m), "mcp ok")


# listing lines with an alias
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


# transcript readers skip FIFOs, devices and dangling links
def safe_snapshot(home):
    """fixtures.snapshot that records a FIFO by lstat instead of reading it."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(home):
        rel_dir = os.path.relpath(dirpath, home)
        if rel_dir == ".cache/cck" or rel_dir.startswith(".cache/cck" + os.sep):
            dirnames[:] = []
            continue
        st = os.lstat(dirpath)
        out[rel_dir] = ("dir", None, None if rel_dir in (".", ".cache") else st.st_mtime_ns)
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            st = os.lstat(full)
            rel = os.path.relpath(full, home)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("link", os.readlink(full), st.st_mtime_ns)
            elif stat.S_ISFIFO(st.st_mode):
                out[rel] = ("fifo", None, st.st_mtime_ns)
            elif name in filenames:
                with open(full, "rb") as f:
                    out[rel] = ("file", hashlib.sha256(f.read()).hexdigest(), st.st_mtime_ns)
    return out


@unittest.skipUnless(hasattr(os, "mkfifo") and os.path.exists("/dev/zero"), "POSIX only")
class TranscriptSpecialFileTest(Base):
    def setUp(self):
        super().setUp()
        self.fx.snapshot = lambda: safe_snapshot(self.fx.home)
        self.tdir = os.path.dirname(self.fx.transcript(self.server, F.SID_BG))
        self.good = self.fx.transcript(self.server, F.SID_BG)
        self.fifo = os.path.join(self.tdir, "fifo.jsonl")
        self.zero = os.path.join(self.tdir, "zero.jsonl")
        self.dangling = os.path.join(self.tdir, "dangling.jsonl")
        os.mkfifo(self.fifo)
        os.symlink("/dev/zero", self.zero)
        os.symlink(os.path.join(self.tdir, "missing-target"), self.dangling)
        # Make the special entries look newer than the real transcript.
        os.utime(self.good, (LISTING_AT, LISTING_AT))
        self.changed()

    def test_dir_transcripts_keeps_regular_files(self):
        self.assertEqual(sources.dir_transcripts(self.tdir), [self.good])
        self.assertEqual(sources.latest_transcript(self.server), self.good)
        self.assertIn(self.good, sources.newest_transcripts())

    def test_readers_refuse_special_files(self):
        for p in (self.fifo, self.zero, self.dangling):
            self.assertIs(sources.loaded_skills(p), M.UNKNOWN, p)
            self.assertIs(sources.transcript_version(p), M.UNKNOWN, p)
            self.assertIs(sources.mcp_status(p), M.UNKNOWN, p)

    def test_cli_commands_finish(self):
        # Run in a child with a timeout: a regression must fail, not hang.
        env = dict(os.environ, **self.fx.env())
        out = {}
        for argv in (["overview", "--dir", self.server],
                     ["explain", "simplify", "--dir", self.server],
                     ["search", "simplify", "--dir", self.server]):
            r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "cck")] + argv,
                               env=env, capture_output=True, text=True, timeout=60,
                               stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
            out[argv[0]] = r.stdout
        self.assertIn("bundled with Claude Code", out["explain"])
        self.assertIn("simplify", out["search"])


class PerfTest(unittest.TestCase):
    def test_50mb_transcript_under_3s(self):
        d = tempfile.mkdtemp(prefix="cckperf")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "big.jsonl")
        expected = F.write_big_transcript(p, 50, "/x", "big")
        self.assertGreater(os.path.getsize(p), 50 * 1024 * 1024)
        t = time.monotonic()
        self.assertEqual(sources.loaded_skills(p), expected)
        self.assertLess(time.monotonic() - t, 3.0)


class ReadOnlyTest(Base):
    def test_everything_leaves_home_untouched(self):
        before = self.fx.snapshot()
        for d in self.fx.projects.values():
            sources.read_settings_layers(d)
            sources.plugin_list(cwd=d)
        sources.agents()
        sources.session_files()
        sources.usage()
        sources.user_skills()
        sources.synced_skills()
        sources.projects()
        for p in sources.plugin_list():
            sources.plugin_details(p.name, p.version if isinstance(p.version, str) else None)
            sources.plugin_skills(p.install_path, p.name)
        for cwd, sid in ((self.fx.home, F.SID_HOME), (self.fx.projects["server"], F.SID_BG)):
            sources.loaded_skills(self.fx.transcript(cwd, sid))
            sources.mcp_status(self.fx.transcript(cwd, sid))
        self.assertEqual(before, self.fx.snapshot())
        allowed = {("plugin", "list", "--json"), ("agents", "--json")}
        for call in self.fx.argv_calls():
            argv = tuple(call["argv"])
            self.assertTrue(argv in allowed or (len(argv) == 3 and argv[:2] ==
                                                ("plugin", "details")), argv)


if __name__ == "__main__":
    unittest.main()
