"""Sessions: the list, the loaded-vs-expected diff, not-compared names
(account-synced plugins installed before the listing, unknown states),
versions behind the current one, and the session tree."""

import datetime
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import (  # noqa: E402
    LISTING_AT, LK_SKILLS, Base, ResolveTestBase, explained, run, select_item)
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


class SessionTest(ResolveTestBase):
    def by_id(self):
        return {s.session_id: s for s in resolve.sessions()}

    def test_sessions_list(self):
        ss = self.by_id()
        self.assertEqual(set(ss), {F.SID_HOME, F.SID_BG})  # stale file not listed
        h, b = ss[F.SID_HOME], ss[F.SID_BG]
        self.assertEqual((h.kind, h.state, h.pid, h.tmux, h.version),
                         ("interactive", "busy", 4242, "0:@0.%0", F.CC_VERSION))
        self.assertEqual((b.kind, b.state, b.short_id), ("background", "blocked", "dd3e603b"))
        self.assertIs(b.pid, M.NA)
        # no sessions/<pid>.json: version falls back to the transcript
        self.assertEqual(b.version, F.CC_VERSION)
        self.assertEqual(h.pending, {"+": 2, "-": 1, "?": 0})
        self.assertEqual(b.pending, {"+": 0, "-": 2, "?": 0})

    def test_home_diff(self):
        d = resolve.session_diff(self.by_id()[F.SID_HOME])
        got = {x.name: (x.kind, x.src) for x in d.diffs}
        # simplify is bundled (found in the fake executable) and hidden by
        # "user-invocable-only" in the home local layer; the user-layer "off"
        # for superpowers:writing-plans is ignored (plugin skill).
        self.assertEqual(got, {"learning-kit:learn-topic": ("+", "account"),
                               "anthropic-skills:pdf": ("+", "account"),
                               "simplify": ("-", "local")})
        reason = {x.name: x.reason for x in d.diffs}["simplify"]
        self.assertIn("bundled with Claude Code 2.1.337", reason)
        self.assertNotIn("not verified", reason)
        self.assertEqual(d.bundled["simplify"].evidence, "desc")

    def test_bg_diff_and_mcp(self):
        d = resolve.session_diff(self.by_id()[F.SID_BG])
        got = {x.name: (x.kind, x.src) for x in d.diffs}
        self.assertEqual(got, {"simplify": ("-", "project"),
                               "frontend-design:frontend-design": ("-", "local")})
        self.assertEqual(d.mcp.failed, ["context7"])

    def test_unexplained(self):
        self.fake.loaded_override[F.SID_BG] = list(F.LOADED[F.SID_BG]) + ["mystery:thing"]
        d = resolve.session_diff(self.by_id()[F.SID_BG])
        self.assertIn(("mystery:thing", "?"), [(x.name, x.kind) for x in d.diffs])

    def test_unlisted_name_of_enabled_plugin_not_a_diff(self):
        # Names that neither skills/ nor commands/*.md lists (e.g. agents,
        # nested commands) are "not compared" for an enabled plugin.
        self.fake.loaded_override[F.SID_BG] = list(F.LOADED[F.SID_BG]) + [
            "superpowers:some-command", "frontend-design:other-command"]
        d = resolve.session_diff(self.by_id()[F.SID_BG])
        got = {x.name: x.kind for x in d.diffs}
        self.assertNotIn("superpowers:some-command", got)
        self.assertEqual(got.get("frontend-design:other-command"), "-")

    def test_unknown_transcript(self):
        self.fake.loaded_override[F.SID_BG] = M.UNKNOWN
        b = self.by_id()[F.SID_BG]
        self.assertIs(b.pending, M.UNKNOWN)
        self.assertIs(resolve.session_diff(b).diffs, M.UNKNOWN)

    def test_agents_unknown(self):
        self.fake.agents_result = M.UNKNOWN
        self.assertIs(resolve.sessions(), M.UNKNOWN)


# plugin commands count as expected; the reason is accurate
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


# guards against false or missing results in resolve.py
class GuardTest(Base):
    def test_unknown_plugin_state_not_compared(self):
        st = M.PluginState(plugin=M.Plugin(id="p@m", name="p", marketplace="m"),
                           mark=M.UNKNOWN, src=M.UNKNOWN, effective=M.UNKNOWN, skills=[])
        exp = M.ExpectedSkills(cwd=self.home)
        skipped = []
        out = resolve._diffs(["p:x"], exp, [st], {}, False, skipped=skipped)
        self.assertEqual(out, [])
        self.assertEqual([x.name for x in skipped], ["p:x"])
        self.assertIn("the state of plugin p@m is unknown", skipped[0].reason)

    def test_gone_synced_skill_removed(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        with open(t, "a", encoding="utf-8") as f:
            f.write(json.dumps(F._skill_listing(["anthropic-skills:gone"], False,
                                                self.home, F.SID_HOME, 90)) + "\n")
        self.changed()
        d = self.detail(F.SID_HOME)
        got = [x for x in d.diffs if x.name == "anthropic-skills:gone"]
        self.assertEqual(len(got), 1, d.diffs)
        self.assertEqual((got[0].kind, got[0].src), (M.DIFF_REMOVE, M.LAYER_ACCOUNT))
        self.assertIn("no longer in synced skills", got[0].reason)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads anything")
    def test_unreadable_skills_dir(self):
        d = self.fx.path(".claude", "skills")
        os.chmod(d, 0)
        self.addCleanup(os.chmod, d, 0o755)
        self.changed()
        self.changed()
        ex = resolve.explain("no-such-skill", self.home)
        self.assertEqual(ex.kind, "unknown")
        self.assertIn("unknown (the skills directory could not be read)", ex.summary)

    def test_badge_settings_unknown(self):
        with open(os.path.join(self.server, ".claude", "settings.local.json"), "w",
                  encoding="utf-8") as f:
            f.write("{broken")
        # runner names no plugin anywhere: only the unreadable file can say "unk".
        with open(os.path.join(self.runner, ".claude", "settings.local.json"), "w",
                  encoding="utf-8") as f:
            f.write("{broken")
        self.changed()
        self.assertEqual(resolve.project_badge(self.server), "settings unk")
        self.assertEqual(resolve.project_badge(self.runner), "settings unk")


# skipped names and reasons come from resolve; no overview per session
class NotComparedTest(Base):
    def test_reasons_in_detail_json_and_rows(self):
        d = self.detail(F.SID_HOME)
        skipped = {x.name: x.reason for x in d.not_compared}
        self.assertIn("plugin-authoring", skipped)
        self.assertIn(F.AUTHORING, skipped["plugin-authoring"])
        rows = {r["name"]: r for r in tui.session_rows(d, 80) if r["kind"] == "sskill"}
        self.assertEqual(rows["plugin-authoring"]["reason"], skipped["plugin-authoring"])
        _, text = run(["sessions", "--json"])
        data = {x["session"]["session_id"]: x for x in json.loads(text)["sessions"]}
        self.assertIn("plugin-authoring",
                      [x["name"] for x in data[F.SID_HOME]["not_compared"]])
        _, text = run(["sessions"])
        self.assertIn("not compared: plugin-authoring", text)

    def test_session_view_does_not_load_overview(self):
        # Round 4: the session's Plugins group needs the folder's plugin
        # states, so the overview of that folder is read: once, then cached.
        app = tui.App(self.home)
        calls = []
        real = resolve.overview
        with mock.patch.object(resolve, "overview",
                               lambda d, *a, **k: calls.append(d) or real(d, *a, **k)):
            i = [k for k, it in enumerate(app.items) if it["kind"] == "session"][0]
            app.left_sel = i
            app.render(24, 80)
            d = app.items[i]["session"].cwd
            n = len([c for c in calls if os.path.realpath(c) == os.path.realpath(d)])
            app.render(24, 80)
            app.render(24, 80)
        self.assertLessEqual(n, 1)
        self.assertEqual(len([c for c in calls if os.path.realpath(c) ==
                              os.path.realpath(d)]), n)


# account-synced plugin skills that the session never loads
class SyncedNotLoadedTest(Base):
    def setUp(self):
        super().setUp()
        self.drop_learning_kit()

    def detail(self):
        return super().detail(F.SID_BG)

    def test_installed_before_listing_not_compared(self):
        self.installed_at(self.lk, LISTING_AT - 30 * 86400)
        d = self.detail()
        self.assertFalse([x for x in d.diffs if x.name in LK_SKILLS], d.diffs)
        skipped = {x.name: x.reason for x in d.not_compared}
        for n in LK_SKILLS:
            self.assertIn(n, skipped)
            self.assertIn("account-synced", skipped[n])
            self.assertIn("installed before that listing", skipped[n])
            self.assertIn("not counted as pending", skipped[n])
        self.assertEqual(d.session.pending["+"], 0)

    def test_installed_after_listing_still_pending(self):
        self.installed_at(self.lk, LISTING_AT + 86400)
        d = self.detail()
        got = {x.name: x.kind for x in d.diffs}
        for n in LK_SKILLS:
            self.assertEqual(got.get(n), M.DIFF_ADD)
        self.assertEqual(d.session.pending["+"], len(LK_SKILLS))

    def test_install_time_unknown(self):
        with mock.patch.object(resolve, "_install_time", lambda p: None):
            d = self.detail()
        self.assertFalse([x for x in d.diffs if x.name in LK_SKILLS])
        reasons = {x.name: x.reason for x in d.not_compared}
        self.assertIn("install time is unknown", reasons[LK_SKILLS[0]])

    def test_partly_loaded_plugin_keeps_plus(self):
        # One skill of the plugin is loaded: the session loads the plugin, so
        # the other one is a real "+".
        self.installed_at(self.lk, LISTING_AT - 30 * 86400)
        loaded = [n for n in F.LOADED[F.SID_BG] if n != LK_SKILLS[1]]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        self.changed()
        got = {x.name: x.kind for x in self.detail().diffs}
        self.assertEqual(got.get(LK_SKILLS[1]), M.DIFF_ADD)

    def test_cli_and_tui(self):
        self.installed_at(self.lk, LISTING_AT - 30 * 86400)
        _, text = run(["sessions"])
        self.assertIn("not compared: " + ", ".join(LK_SKILLS), text)
        self.assertNotIn("+ 2 skills: " + ", ".join(LK_SKILLS), text)
        rows = tui.session_rows(self.detail(), 120)
        row = [r for r in rows if r.get("name") == LK_SKILLS[0]][0]
        self.assertEqual(row["kind"], "sskill")
        self.assertIn("not counted as pending", row["text"] + str(row.get("reason", "")))
        self.assertNotIn("and loaded", str(row.get("reason", "")))


# the "did not load either" branch of _deferred_plugins
STUDY = "study-kit@synced"


class DeferredSiblingTest(Base):
    def setUp(self):
        super().setUp()
        self.sk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "study-kit")
        F._skill_md(os.path.join(self.sk, "skills", "flashcards"), "flashcards",
                    "Make flashcards from notes.")
        F._write_json(self.sk + ".meta.json", {"name": "study-kit", "version": "0.1.0"})
        self.edit_data(lambda d: d["plugin_list"].append({
            "id": STUDY, "version": "0.1.0", "scope": "synced", "enabled": True,
            "installPath": self.sk}))
        self.drop_learning_kit(installed_at=LISTING_AT - 30 * 86400)   # before the listing
        self.installed_at(self.sk, LISTING_AT + 86400)                 # after the listing

    def test_sibling_moves_to_not_compared(self):
        d = self.detail(F.SID_BG)
        self.assertFalse([x for x in d.diffs if x.name == "study-kit:flashcards"], d.diffs)
        reasons = {x.name: x.reason for x in d.not_compared}
        self.assertIn("study-kit:flashcards", reasons)
        self.assertIn("did not load either", reasons["study-kit:flashcards"])
        self.assertIn("account-synced", reasons["study-kit:flashcards"])
        self.assertEqual(d.session.pending["+"], 0)

    def test_other_kind_sibling_does_not_count(self):
        def plugin(pid, builtin):
            return SimpleNamespace(id=pid, builtin=builtin, synced=not builtin,
                                   scope="user" if builtin else M.SYNCED_SCOPE)
        late = plugin(STUDY, False)
        early = plugin("old-thing@builtin", True)
        states = [SimpleNamespace(plugin=late, src=M.LAYER_ACCOUNT),
                  SimpleNamespace(plugin=early, src=M.LAYER_BUILTIN)]
        exp = SimpleNamespace(skills=[SimpleNamespace(plugin_id=STUDY, name="study-kit:a"),
                                      SimpleNamespace(plugin_id=early.id, name="b")])
        detail = SimpleNamespace(loaded=[], session=SimpleNamespace(transcript="t"))
        times = {STUDY: LISTING_AT + 86400, early.id: LISTING_AT - 86400}
        with mock.patch.object(resolve, "_install_time", lambda p: times[p.id]), \
                mock.patch.object(sources, "last_full_listing_time", lambda t: LISTING_AT):
            out = resolve._deferred_plugins(detail, (exp, states, None, None))
        self.assertNotIn(STUDY, out)      # built-in sibling: keeps its "+"
        self.assertIn(early.id, out)      # installed before the listing
        # A same-kind sibling does move it.
        early = plugin("old-kit@synced", False)
        states[1] = SimpleNamespace(plugin=early, src=M.LAYER_ACCOUNT)
        exp.skills[1].plugin_id = early.id
        times[early.id] = LISTING_AT - 86400
        with mock.patch.object(resolve, "_install_time", lambda p: times[p.id]), \
                mock.patch.object(sources, "last_full_listing_time", lambda t: LISTING_AT):
            out = resolve._deferred_plugins(detail, (exp, states, None, None))
        self.assertIn("did not load either", out[STUDY])


NEW_VERSION = "2.1.339"


class DeferredReasonNamesCurrentTest(Base):
    def setUp(self):
        super().setUp()
        self.drop_learning_kit(installed_at=LISTING_AT - 30 * 86400)
        F._write(self.fx.path(".local", "share", "claude", "versions", NEW_VERSION), "")
        self.changed()

    def test_reason(self):
        d = self.detail(F.SID_BG)
        self.assertTrue(d.not_compared)
        for x in d.not_compared:
            self.assertIn("a restart on the current version (%s) may" % NEW_VERSION,
                          x.reason)


# sessions behind the current version
def _reload_records(cwd, sid, when, n=900):
    """What Claude Code 2.1.339 writes for /reload-plugins (live test,
    design doc): a meta caveat record, then a user record whose content
    names the command, then a local_command system record."""
    base = {"isSidechain": False, "cwd": cwd, "sessionId": sid, "version": F.CC_VERSION,
            "timestamp": when, "userType": "external", "entrypoint": "cli"}
    return [
        dict(base, type="user", uuid="r-%d" % n, isMeta=True, message={
            "role": "user", "content": "<local-command-caveat>The command below was run "
            "directly in Claude Code.</local-command-caveat>"}),
        dict(base, type="user", uuid="r-%d" % (n + 1), message={
            "role": "user", "content": "<command-name>/reload-plugins</command-name>\n"
            "            <command-message>reload-plugins</command-message>\n"
            "            <command-args></command-args>"}),
        dict(base, type="system", subtype="local_command", uuid="r-%d" % (n + 2),
             content="<local-command-stdout>Reloaded: 15 plugins</local-command-stdout>",
             commandRun={"command": "reload-plugins", "args": ""}),
    ]


RELOAD_AT = "2026-12-01T10:35:00.000Z"


def _hhmm(iso):
    return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone() \
        .strftime("%H:%M")


class ReloadPluginsTest(Base):
    """/reload-plugins does not send a new skill_listing, and the model still
    sees the skills of a plugin turned off before it (live test, 2.1.339).
    So the diff stays and the session says it was reloaded, but skills need
    a restart."""

    def append(self, path, records):
        with open(path, "a", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")
        self.changed()

    def home_transcript(self):
        return self.fx.transcript(self.home, F.SID_HOME)

    def test_last_plugin_reload(self):
        t = self.home_transcript()
        self.assertIsNone(sources.last_plugin_reload(t))
        self.append(t, _reload_records(self.home, F.SID_HOME, "2026-12-01T10:20:00.000Z"))
        self.append(t, _reload_records(self.home, F.SID_HOME, RELOAD_AT, n=950))
        self.assertEqual(sources.last_plugin_reload(t), RELOAD_AT)
        self.assertIsNone(sources.last_plugin_reload(self.fx.path("nope.jsonl")))

    def test_typed_text_is_not_a_reload(self):
        t = self.home_transcript()
        self.append(t, [F._message("user", "<command-name>/reload-plugins</command-name>",
                                   self.home, F.SID_HOME, 990),
                        F._message("assistant", "<command-name>/reload-plugins</command-name>",
                                   self.home, F.SID_HOME, 991)])
        # content as a list of text blocks is what a typed prompt looks like
        self.assertIsNone(sources.last_plugin_reload(t))

    def test_reload_plugins_keeps_diff_with_note(self):
        self.append(self.home_transcript(),
                    _reload_records(self.home, F.SID_HOME, RELOAD_AT))
        d = next(x for x in resolve.session_details() if x.session.session_id == F.SID_HOME)
        self.assertEqual(d.reloaded_at, RELOAD_AT)
        self.assertEqual(d.session.pending, {"+": 2, "-": 1, "?": 0})   # diff kept
        note = "reloaded %s, skills need restart" % _hhmm(RELOAD_AT)
        self.assertEqual(tui.reload_note(d.session), note)
        # CLI
        _, text = run(["sessions"])
        self.assertIn(note, text)
        # TUI: one left pane line marked "!" (restart diff); the note is in
        # the bottom panel, with the restart words before it
        app = tui.App(self.home)
        self.assertFalse(any("reloaded" in x.get("text", "") for x in app.items))
        row = next(x for x in app.items if x["kind"] == "session"
                   and x["session"].session_id == F.SID_HOME)
        self.assertTrue(row["attention"])
        self.assertIn(" !", tui.left_text(row, 24, self.home, False))
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        text = app.detail_text(400)
        self.assertIn(note, text)
        self.assertLess(text.index("adds 2 skills"), text.index(note))
        # e says why: /reload-plugins does not add or remove skills
        text = explained(app)
        self.assertIn(tui.RELOAD_NOTE_TEXT % note, text)
        self.assertIn("does not add or remove skills", text)

    def test_reload_before_last_full_listing_ignored(self):
        # A reload followed by a new full listing (a restart or resume) is
        # no longer what the session runs on.
        t = self.home_transcript()
        with open(t, encoding="utf-8") as f:
            lines = f.read().splitlines()
        with open(t, "w", encoding="utf-8") as f:
            for r in _reload_records(self.home, F.SID_HOME, "2026-12-01T09:00:00.000Z"):
                f.write(json.dumps(r) + "\n")
            f.write("\n".join(lines) + "\n")
        self.changed()
        d = next(x for x in resolve.session_details() if x.session.session_id == F.SID_HOME)
        self.assertIsNone(d.reloaded_at)
        self.assertEqual(tui.reload_note(d.session), "")

    def test_no_note_without_restart_diff(self):
        s = M.Session(session_id="x", short_id="x", cwd="/", pending={"+": 0, "-": 0, "?": 1},
                      reloaded_at=RELOAD_AT)
        self.assertEqual(tui.reload_note(s), "")


class VersionBehindTest(Base):
    def setUp(self):
        super().setUp()
        F._write(self.fx.path(".local", "share", "claude", "versions", NEW_VERSION), "")
        self.changed()

    def test_current_version(self):
        self.assertEqual(sources.current_version(), NEW_VERSION)
        self.assertEqual(resolve.version_behind(F.CC_VERSION), NEW_VERSION)
        self.assertIsNone(resolve.version_behind(NEW_VERSION))
        self.assertIsNone(resolve.version_behind(M.UNKNOWN))
        self.assertEqual(resolve.version_text(F.CC_VERSION),
                         "%s (current %s)" % (F.CC_VERSION, NEW_VERSION))

    def test_cli_sessions(self):
        _, text = run(["sessions"])
        self.assertIn("%s (current %s)" % (F.CC_VERSION, NEW_VERSION), text)
        self.assertIn(resolve.VERSION_NOTE % NEW_VERSION, text)

    def test_tui_session(self):
        app = tui.App(self.home)
        self.assertFalse(any("old version" in x.get("text", "") for x in app.items))
        rows = [x for x in app.items if x["kind"] == "session"]
        self.assertTrue(rows and all(x["attention"] for x in rows))   # all behind
        for x in rows:
            self.assertIn(" !", tui.left_text(x, tui.LEFT_NARROW, self.home, False))
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_BG)
        text = app.detail_text(400)
        self.assertIn("old version %s (%s installed)" % (F.CC_VERSION, NEW_VERSION), text)
        self.assertIn("a restart moves it to %s" % NEW_VERSION, explained(app))
        # within the panel's first 3 lines at 80 columns
        self.assertIn("old version", " ".join(app.detail_lines(77, 3)))

    def test_no_mark_when_current(self):
        os.remove(self.fx.path(".local", "share", "claude", "versions", NEW_VERSION))
        self.changed()
        _, text = run(["sessions"])
        self.assertNotIn("current", text)
        self.assertNotIn("restart moves", text)


class DescriptionPrecedenceTest(unittest.TestCase):
    def test_order(self):
        p = M.Plugin(id="p@m", name="p", marketplace="m", description="Plugin text")
        d = resolve.skill_description
        self.assertEqual(d("listed", "front", p, "bundled"), "listed")
        self.assertEqual(d("", "front", p, "bundled"), "front")
        self.assertEqual(d(None, "  ", p, "bundled"), "plugin p: Plugin text")
        self.assertEqual(d(None, None, None, "bundled"), "bundled")
        self.assertEqual(d(None, None, M.Plugin(id="q@m", name="q", marketplace="m"),
                           "bundled"), "bundled")
        self.assertEqual(d(), resolve.NO_DESCRIPTION)
        self.assertEqual(d(None, None, None, ""), "(no description)")

    def test_listing_only_for_loaded_skills(self):
        # A name the session did not load takes its frontmatter, even if an
        # older listing line of the transcript described it.
        sess = M.Session(session_id="s", short_id="s", cwd="/x", transcript=None)
        exp = M.ExpectedSkills(cwd="/x", skills=[
            M.Skill(name="u", short="u", source=M.LAYER_SKILLS, description="from SKILL.md")])
        det = M.SessionDetail(session=sess, loaded=[], expected=exp, diffs=[
            M.SkillDiff("u", "+", M.LAYER_SKILLS, "appears after reload: x", "not yet")])
        leaf = [x for x in resolve._leaves(resolve.session_tree(det)) if x.title == "u"][0]
        self.assertEqual(leaf.description, "from SKILL.md")
        self.assertEqual((leaf.diff, leaf.act, leaf.exp, leaf.status),
                         ("+", "no", "yes", "not yet"))


class TreeTest(Base):
    def tree(self, sid):
        return self.detail(sid).tree

    def test_groups_and_order(self):
        tree = self.tree(F.SID_HOME)
        self.assertEqual([n.key for n in tree], [
            "group:attention", "group:bundled", "group:plugins", "group:yours",
            "group:other"])
        att = tree[0]
        self.assertEqual([x.diff for x in att.children], ["+", "+", "-", "n/c"])
        self.assertEqual(att.title, "NEEDS ATTENTION (4)")
        self.assertTrue(tree[1].title.startswith("Bundled with Claude Code " + F.CC_VERSION))
        plugins = {n.title: n for n in tree[2].children}
        lk = plugins["learning-kit"]
        self.assertEqual((lk.kind, lk.mark, lk.src, lk.loaded, lk.expected),
                         ("plugin", M.MARK_READONLY, M.LAYER_ACCOUNT, 1, 2))
        self.assertIn("anthropic-skills", plugins)   # account-synced skills
        self.assertEqual(tree[3].children[0].kind, "dir")
        self.assertEqual(tree[3].children[0].title,
                         os.path.join(self.home, ".claude", "skills"))
        # the same leaf objects under NEEDS ATTENTION and their group
        self.assertIn(lk.children[0], att.children)

    def test_no_attention_group_without_differences(self):
        tree = self.tree(F.SID_BG)
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [F._skill_listing(
            [x.title for x in resolve._leaves(tree) if x.act == "yes" and x.exp == "yes"],
            True, self.server, F.SID_BG, 1)])
        self.changed()
        tree = self.tree(F.SID_BG)
        self.assertNotIn("group:attention", [n.key for n in tree])
        self.assertEqual(tree[0].key, "group:bundled")   # always shown

    def test_status_codes(self):
        leaves = {x.title: x for x in resolve._leaves(self.tree(F.SID_BG))}
        fd = leaves["frontend-design:frontend-design"]
        self.assertEqual((fd.diff, fd.src, fd.status), ("-", M.LAYER_LOCAL, "plug off"))
        self.assertEqual(leaves["simplify"].status, "override")
        for code, _ in resolve.STATUS_TEXT:
            self.assertLessEqual(len(code), 8, code)

    def test_json_tree_keeps_old_keys(self):
        _, text = run(["sessions", "--json"])
        for x in json.loads(text)["sessions"]:
            for key in ("session", "loaded", "expected", "diffs", "mcp", "bundled",
                        "not_compared"):
                self.assertIn(key, x)
            self.assertEqual(x["tree"][0]["kind"], "group")
            for d in x["diffs"]:
                self.assertIn("status", d)


SP_AGENT = "superpowers:code-reviewer"
FD_AGENT = "frontend-design:fd-reviewer"


class AgentSourcesTest(Base):
    """sources.plugin_agents / user_agents / project_agents / loaded_agents."""

    def sp_path(self):
        return self.fx.path(".claude", "plugins", "cache", F.MKT, "superpowers", "7.0.2")

    def test_plugin_agents_use_frontmatter_name(self):
        # reviewer.md says name: code-reviewer; notes.md has no frontmatter
        self.assertEqual(sources.plugin_agents(self.sp_path()), ["code-reviewer"])
        self.assertEqual(sources.plugin_agents(self.fx.path("nowhere")), [])
        self.assertEqual(sources.user_agents(), ["my-helper"])
        self.assertEqual(sources.project_agents(self.home), [])   # same dir as user
        self.assertEqual(sources.project_agents(self.server), [])

    def test_unreadable_agents_dir_is_unknown(self):
        d = os.path.join(self.sp_path(), "agents")
        os.chmod(d, 0)
        try:
            if os.access(d, os.R_OK):
                self.skipTest("running as root")
            self.assertIs(sources.plugin_agents(self.sp_path()), M.UNKNOWN)
        finally:
            os.chmod(d, 0o755)

    def test_loaded_agents_accumulates_deltas(self):
        t = self.fx.transcript(self.server, F.SID_BG)
        self.assertEqual(sources.loaded_agents(t), (M.UNKNOWN, set()))   # no record
        F.append_records(t, [
            F.agent_delta(["old"], [], True, self.server, F.SID_BG, 900),
            F.agent_delta(F.BUILTIN_AGENTS + [SP_AGENT, FD_AGENT], [], True,
                          self.server, F.SID_BG, 901),
            F.agent_delta(["my-helper"], [FD_AGENT], False, self.server, F.SID_BG, 902),
        ])
        self.changed()
        types, builtin = sources.loaded_agents(t)
        self.assertEqual(types, set(F.BUILTIN_AGENTS) | {SP_AGENT, "my-helper"})
        self.assertEqual(builtin, set(F.BUILTIN_AGENTS))
        self.assertEqual(sources.loaded_agents(self.fx.path("missing.jsonl")),
                         (M.UNKNOWN, set()))


class AgentDiffTest(Base):
    def detail(self, sid, records):
        cwd = self.server if sid == F.SID_BG else self.home
        F.append_records(self.fx.transcript(cwd, sid), records)
        self.changed()
        s = {x.session_id: x for x in resolve.sessions()}[sid]
        return resolve.session_diff(s)

    def agent_diffs(self, d):
        return {x.name: (x.kind, x.src) for x in d.diffs if x.item == "agent"}

    def test_agent_diff_after_plugin_off(self):
        # frontend-design is off in the server's local settings, but the
        # session listed its agent: it goes away after a restart.
        d = self.detail(F.SID_BG, [F.agent_delta(
            F.BUILTIN_AGENTS + [SP_AGENT, FD_AGENT, "my-helper"], [], True,
            self.server, F.SID_BG, 901)])
        self.assertEqual(self.agent_diffs(d), {FD_AGENT: ("-", "local")})
        self.assertEqual(d.session.pending, {"+": 0, "-": 3, "?": 0})
        self.assertTrue(all(x.item == "skill" for x in d.diffs if x.name != FD_AGENT))
        self.assertEqual(d.agents, sorted(F.BUILTIN_AGENTS + [SP_AGENT, FD_AGENT,
                                                             "my-helper"]))
        reason = [x.reason for x in d.diffs if x.name == FD_AGENT][0]
        self.assertIn("agent", reason)

    def test_reload_plugins_delta_applied(self):
        # /reload-plugins sends an isInitial false delta that removes the
        # agent of the plugin turned off: nothing left to apply.
        d = self.detail(F.SID_BG, [
            F.agent_delta(F.BUILTIN_AGENTS + [SP_AGENT, FD_AGENT, "my-helper"], [], True,
                          self.server, F.SID_BG, 901),
            F.agent_delta([], [FD_AGENT], False, self.server, F.SID_BG, 902)])
        self.assertEqual(self.agent_diffs(d), {})

    def test_expected_agent_not_loaded_and_unknown_agent(self):
        d = self.detail(F.SID_HOME, [F.agent_delta(
            F.BUILTIN_AGENTS + [SP_AGENT, FD_AGENT, "mystery"], [], True,
            self.home, F.SID_HOME, 901)])
        self.assertEqual(self.agent_diffs(d), {"my-helper": ("+", M.LAYER_USER_AGENTS),
                                               "mystery": ("?", M.UNKNOWN)})

    def test_no_agent_record_no_agent_rows(self):
        s = {x.session_id: x for x in resolve.sessions()}[F.SID_BG]
        d = resolve.session_diff(s)
        self.assertIs(d.agents, M.UNKNOWN)
        self.assertEqual([x for x in d.diffs if x.item == "agent"], [])
        keys = [n.key for n in d.tree]
        self.assertNotIn("group:builtin-agents", keys)

    def test_tree_counts_and_builtin_group(self):
        d = self.detail(F.SID_BG, [F.agent_delta(
            F.BUILTIN_AGENTS + [SP_AGENT, FD_AGENT, "my-helper"], [], True,
            self.server, F.SID_BG, 901)])
        nodes = {n.key: n for n in d.tree}
        plugins = {c.key: c for c in nodes["group:plugins"].children}
        sp = plugins["plugin:" + F.SUPERPOWERS]
        self.assertEqual((sp.agents_loaded, sp.agents_expected), (1, 1))
        self.assertEqual(resolve.count_text(sp), "skills %d/%d, agents 1/1" % (
            sp.loaded, sp.expected))
        fd = plugins["plugin:" + F.FRONTEND]
        self.assertEqual((fd.agents_loaded, fd.agents_expected), (1, 0))
        lk = plugins["plugin:" + F.LEARNING_KIT]
        self.assertIsNone(lk.agents_expected)
        self.assertEqual(resolve.count_text(lk), "%d/%d" % (lk.loaded, lk.expected))
        bi = nodes["group:builtin-agents"]
        self.assertEqual(bi.title, "Built-in agents (Claude Code %s)" % F.CC_VERSION)
        self.assertEqual(sorted(x.title for x in bi.children), sorted(F.BUILTIN_AGENTS))
        self.assertTrue(all(x.kind == "agent" for x in bi.children))
        yours = nodes["group:your-agents"]
        self.assertEqual([x.title for x in resolve._leaves(yours.children)], ["my-helper"])
        att = [x.title for x in nodes["group:attention"].children]
        self.assertIn(FD_AGENT, att)


if __name__ == "__main__":
    unittest.main()
