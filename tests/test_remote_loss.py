"""What a session loses without claude-code-remote or its tools: the one table
(remote.LOSES), what p leaves out (remote.KEEP), the words where a deny is suggested or
applied, the notice when the server is turned off, and the lines that find it later."""

import io
import json
import os
import shlex
import subprocess
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_remote as R  # modules, not their test classes: those would run twice
import test_tui_batch_switch as B
from helpers import goto_name, run
from test_remote import ALLOWED, BRIDGE, BRIDGE_ARGV, PID, TOOLS, fake_context, flat
from test_switch_cmd import Pipe, Terminal

from cck import inventory, profiles, remote, resolve, sources, tui

SERVER = remote.REMOTE_SERVER
PREFIX = "mcp__%s__" % SERVER
KEPT = {"add_repo": 1212, "confirm_repository_trust": 606, "register_repo_root": 314}
# a tool no table knows, a listed one, and the three p leaves out
ALL = dict(TOOLS, future_tool=70, **KEPT)
CANNOT_REPO = "cannot work on any repository but its own"


def words(tool):
    return remote.LOSES[tool][1]


class LossBase(R.RemoteBase):
    """/context lists ALL."""

    def setUp(self):
        super().setUp()
        self.tools = ALL
        sources._run_context = lambda d, args=None: self.real_run(d) if args is None \
            else fake_context("--append-system-prompt-file" in args, tools=self.tools)
        err = mock.patch.object(sys, "stderr", io.StringIO())
        self.err = err.start()
        self.addCleanup(err.stop)

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        self.changed()


class TableTest(LossBase):
    def test_lines_only_for_tools_in_the_table_add_repo_first(self):
        lines = remote.loss_lines(["future_tool", "create_trigger", "get_session", "add_repo"],
                                  "head:")
        self.assertEqual(lines, ["head:", "  - %s (add_repo)" % words("add_repo"),
                                 "  - %s (create_trigger)" % words("create_trigger")])
        self.assertEqual(remote.loss_lines(["future_tool", "get_session"], "head:"), [])
        self.assertEqual(remote.loss_forms(["future_tool"]), [])
        self.assertEqual(remote.loss_forms(["create_trigger", "add_repo"]), [
            "loses: other repositories, scheduled tasks", "loses: other repositories +1 more"])

    def test_rules_of_the_whole_server_lose_everything(self):
        everything = remote.loss_lines(remote.LOSES, remote.WITH_DENY)
        self.assertEqual(len(everything), len(remote.LOSES) + 1)
        for rule in ("mcp__" + SERVER, PREFIX + "*"):
            self.assertEqual(remote.rule_loss_lines([rule]), everything)
        self.assertEqual(remote.rule_loss_lines(["mcp__claude-artifacts", "Bash",
                                                 PREFIX + "future_tool"]), [])
        self.assertEqual(remote.rule_loss_lines([PREFIX + "add_repo"])[1:],
                         ["  - %s (add_repo)" % words("add_repo")])

    def test_keep_is_in_the_table(self):
        self.assertLessEqual(set(remote.KEEP), set(remote.LOSES))


class SavedTest(LossBase):
    """Every place that says what p saves gives what the suggested profile denies."""

    def places(self):
        entry = remote.measure(self.sess())
        s = remote.public(self.sess())
        u = resolve.remote_token_usage(self.cwd, resolve.UNKNOWN, s, entry)
        srv = next(r for r in u.rows if r.item == SERVER)
        inv = mock.Mock(usage=u)
        return entry, u, srv, {
            "headline": inventory._remote_headline(inv)[0],
            "session panel": tui.remote_panel(u, s, self.cwd, None, 200)[1][0],
            "row panel": tui.token_row_panel(srv, 200)[1][0], "detail": srv.detail,
            "cck remote": " ".join(run(["remote"])[1].split())}

    def test_saved_is_what_the_profile_denies(self):
        entry, _, _, places = self.places()
        deny = profiles.suggest(entry)["permissions"]["deny"]
        self.assertEqual(deny, [PREFIX + t for t in (
            "create_trigger", "future_tool", "update_environment")])
        saved = sum(ALL[r[len(PREFIX):]] for r in deny)
        self.assertEqual(saved, 9070)
        for name, text in places.items():
            self.assertIn("save 9.1k", text, name)
            self.assertNotIn("11.2k", text, name)

    def test_kept_tools_named_with_why_and_tokens(self):
        entry, _, srv, places = self.places()
        kept = resolve.kept_text(entry)
        self.assertIn("add_repo, confirm_repository_trust, register_repo_root (2.1k tokens)",
                      kept)
        self.assertIn(CANNOT_REPO, kept)
        self.assertIn(kept, srv.detail)
        self.assertIn(kept, places["cck remote"])
        self.assertIn("6 are not pre-approved", srv.detail)
        self.assertIn("Denying 3 of them", srv.detail)

    def test_kept_text_names_a_tool_that_is_left_out(self):
        text = resolve.kept_text({"tools": {"register_repo_root": 314, "a": 1}, "allowed": []})
        self.assertIn("Without register_repo_root, a session " + words("register_repo_root"),
                      text)
        self.assertNotIn("add_repo", text)
        self.assertEqual(resolve.kept_text({"tools": {"add_repo": 5},
                                            "allowed": ["add_repo"]}), "")

    def test_tool_rows(self):
        _, _, srv, _ = self.places()
        rows = {k.item: k for k in srv.children}
        for t in KEPT:
            panel = tui.token_row_panel(rows[t], 120)
            self.assertIn("better kept", panel[1][0])
            self.assertIsNone(panel[1][1])          # not a warning
            self.assertNotIn("p denies it", str([tui.token_row_panel(rows[t], w)
                                                 for w in range(20, 200)]))
            self.assertIn("p does not deny it. Without it, a session " + words(t),
                          rows[t].detail)
            self.assertIn(remote.LOSES[t][0] if t == "confirm_repository_trust" else words(t),
                          panel[2][0])
        self.assertIn("p makes a profile. Without it, a session cannot create scheduled",
                      rows["create_trigger"].detail)
        for t in ("future_tool", "update_environment", "list_sessions"):
            self.assertNotIn("Without it", rows[t].detail)     # no basis: no claim
            self.assertNotIn("lose", str(tui.token_row_panel(rows[t], 120)))
        for k in [srv] + srv.children:
            for w in (46, 76, 110):
                for text, _ in tui.token_row_panel(k, w):
                    self.assertLessEqual(tui.dwidth(text), w)

    def test_denied_row_says_what_is_lost(self):
        s, rule = remote.public(self.sess()), PREFIX + "add_repo"
        u = resolve.remote_token_usage(self.cwd, resolve.UNKNOWN, s, {
            "tools": {"list_sessions": 300}, "deny": [rule], "allowed": ALLOWED},
            {"tools": {"list_sessions": 300, "add_repo": 1212}})
        row = next(k for r in u.rows for k in r.children if k.item == "add_repo")
        self.assertEqual(row.state, "denied")
        self.assertIn("Without it, a session " + CANNOT_REPO, row.detail)
        self.assertIn(CANNOT_REPO, tui.token_row_panel(row, 120)[2][0])

    def test_suggestion_is_of_the_measurement_the_command_reads(self):
        """cck remote shows a cached measurement that is not the folder's last one: its
        number is still what cck profile suggest --dir denies."""
        entry = remote.measure(self.sess())
        other = dict(entry, key="other", tools={"create_trigger": 100, "list_sessions": 1})
        remote._save(self.cwd, other)
        out = run(["remote"])[1]
        self.assertIn("deny 1 of the tools not pre-approved to save 100 tokens", out)
        _, suggested = run(["profile", "suggest", "--dir", self.cwd])
        self.assertEqual(json.loads(suggested)["permissions"]["deny"],
                         [PREFIX + "create_trigger"])


class OnlyKeptTest(LossBase):
    """Every tool not pre-approved is one to keep: nothing to deny, no "p saves 0"."""
    H = 34
    app, select = R.TuiTest.app, R.TuiTest.select

    def test_every_place(self):
        self.tools = dict(dict.fromkeys(ALLOWED, 10), **KEPT)
        app = self.app()
        headline, warn, forms = inventory._remote_headline(app.inventory()[0])
        self.assertIn("nothing to deny", headline)
        self.assertFalse(warn)
        self.select(app, SERVER)
        texts = [headline, app.detail_text(110)] + forms
        app.handle_key("p")
        self.assertIsNone(app.overlay)
        self.assertIn("Nothing to deny. Better kept", app.status)
        self.assertIn(CANNOT_REPO, app.status)
        out = run(["remote"])[1]
        self.assertIn("Nothing to deny. Better kept", out)
        self.assertNotIn("Suggestion", out)
        code, sug = run(["profile", "suggest", "--dir", self.cwd, "--save", "lean"])
        self.assertEqual(code, 0)
        self.assertIn("Nothing to deny. Better kept", sug)
        self.assertEqual(profiles.list_profiles(), [])
        for text in texts + [out, sug, app.status]:
            self.assertNotRegex(text, r"saves? 0")

    def test_all_approved_says_so(self):
        entry = {"tools": {"a": 5}, "allowed": ["a"]}
        self.assertEqual(resolve.nothing_to_deny_text(entry),
                         "Nothing to deny. Every claude-code-remote tool is pre-approved.")
        self.assertIn("every tool is pre-approved", inventory.remote_forms(entry, None)[0])


class ProfileTest(LossBase):
    H = 34
    app, select = R.TuiTest.app, R.TuiTest.select

    def test_p_question_loss_before_the_json(self):
        app = self.app()
        self.select(app, SERVER)
        app.handle_key("p")
        lines = app.overlay[1]
        json_at = lines.index("  {")
        loss = [i for i, x in enumerate(lines) if "scheduled tasks (create_trigger)" in x]
        self.assertEqual(len(loss), 1)
        self.assertLess(loss[0], json_at)
        self.assertTrue(lines[loss[0]].startswith("! "))
        self.assertEqual(lines[0], "! " + remote.WITH_DENY)
        text = flat(lines[:json_at])
        self.assertIn("Better kept, so not denied: add_repo", text)
        self.assertNotIn(PREFIX + "add_repo", flat(lines))
        app.handle_key("n")

    def test_p_on_artifacts_names_no_tool_of_the_server(self):
        app = self.app()
        self.select(app, "claude-artifacts")
        app.handle_key("p")
        text = flat(app.overlay[1])
        self.assertNotIn("Better kept", text)
        self.assertNotIn(remote.WITH_DENY, text)

    def test_e_pages(self):
        app = self.app()
        self.select(app, SERVER)
        app.handle_key("e")
        text = flat(app.overlay[1])
        self.assertIn("With the deny p suggests, a session started here:", text)
        self.assertIn("Better kept, so not denied: add_repo", text)
        self.assertIn(remote.WITHOUT_SERVER, text)        # o on this row turns it off
        app.overlay = None
        self.select(app, "add_repo")
        app.handle_key("e")
        self.assertIn("Without it, a session " + CANNOT_REPO, flat(app.overlay[1]))

    def test_cli_suggest_json_alone_on_stdout(self):
        remote.measure(self.sess())
        code, out = run(["profile", "suggest", "--dir", self.cwd])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)["permissions"]["deny"]), 3)
        err = flat(self.err.getvalue().split("\n"))
        self.assertIn(remote.WITH_DENY, err)
        self.assertIn("(create_trigger)", err)
        self.assertIn("Better kept, so not denied: add_repo", err)

    def apply(self, rules):
        profiles.save("old", {"permissions": {"deny": rules}})
        self.changed()
        with mock.patch.object(sys, "stdin", io.StringIO("n\n")):
            return run(["profile", "apply", "old", "--dir", self.cwd])[1]

    def test_apply_an_old_profile_warns(self):
        out = self.apply([PREFIX + "add_repo", PREFIX + "get_session"])
        self.assertIn("! " + remote.WITH_DENY, out)
        self.assertIn(CANNOT_REPO, out)
        self.assertNotIn("scheduled", out)
        self.assertLess(out.index(CANNOT_REPO), out.index("Type y and enter"))
        for rule in ("mcp__" + SERVER, PREFIX + "*"):
            out = flat(self.apply([rule]).split("\n"))
            for t in remote.LOSES:
                self.assertIn("(%s)" % t, out)

    def test_apply_judges_the_rules_it_adds(self):
        path = os.path.join(self.cwd, ".claude", "settings.local.json")
        self.write(path, {"permissions": {"deny": [PREFIX + "add_repo"]}})
        out = self.apply([PREFIX + "add_repo", "mcp__other"])
        self.assertIn("mcp__other", out)
        self.assertNotIn(remote.WITH_DENY, out)     # it was lost already


class ServerOffCliTest(LossBase):
    """cck mcp off claude-code-remote: the notice, in every output."""

    def setUp(self):
        super().setUp()
        self.write(self.fx.path(".claude.json"), self.with_servers([SERVER, "pg"]))

    def with_servers(self, names):
        with open(self.fx.path(".claude.json")) as f:
            data = json.load(f)
        data["mcpServers"] = {n: {"command": "x"} for n in names}
        return data

    def cck_mcp(self, *argv, typed=None):
        sources.reset_memo()
        stdin = Pipe("") if typed is None else Terminal(typed)
        with mock.patch.object(sys, "stdin", stdin):
            code, out = run(["mcp"] + list(argv) + ["--dir", self.cwd])
        self.changed()
        return code, out

    def disabled(self):
        sources.reset_memo()
        return sources.disabled_mcp_servers(self.cwd)

    def test_dry_run_yes_and_typed(self):
        for flags, typed in ((["--dry-run"], None), ([], "n\n"), (["--yes"], None)):
            code, out = self.cck_mcp("off", SERVER, "pg", *flags, typed=typed)
            self.assertIn("! " + remote.WITHOUT_SERVER, out)
            for t in remote.LOSES:
                self.assertIn(words(t), flat(out.split("\n")))
            # after the list and its notes, right before the question
            self.assertLess(out.index("Backup first"), out.index("! " + remote.WITHOUT_SERVER))
            for ln in out.split("\n"):
                if ln.startswith("! "):
                    self.assertLessEqual(tui.dwidth(ln), 78)
        self.assertEqual(code, 0)
        self.assertLessEqual({SERVER, "pg"}, self.disabled())      # a notice, not a block
        code, out = self.cck_mcp("on", SERVER, "--yes")
        self.assertEqual(code, 0)
        self.assertNotIn(remote.WITHOUT_SERVER, out)

    def test_json(self):
        for flag in ("--dry-run", "--yes"):
            _, out = self.cck_mcp("off", SERVER, "pg", flag, "--json")
            self.assertEqual(json.loads(out)["notice"], "\n".join(remote.server_off_lines()))
        _, out = self.cck_mcp("on", SERVER, "--dry-run", "--json")
        self.assertNotIn("notice", json.loads(out))

    def test_not_for_another_server_nor_when_off_already(self):
        _, out = self.cck_mcp("off", "pg", "--dry-run")
        self.assertNotIn(remote.WITHOUT_SERVER, out)
        self.assertNotIn("notice", json.loads(self.cck_mcp("off", "pg", "--dry-run", "--json")[1]))
        self.cck_mcp("off", SERVER, "--yes")
        _, out = self.cck_mcp("off", SERVER, "--yes")
        self.assertIn("already off", out)
        self.assertNotIn(remote.WITHOUT_SERVER, out)

    def test_nothing_done_for_a_wrong_name_gives_no_notice(self):
        code, out = self.cck_mcp("off", SERVER, "nope", "--yes", "--json")
        self.assertEqual(code, 1)
        self.assertNotIn("notice", json.loads(out))


class ServerOffTuiTest(B.BatchBase):
    def setUp(self):
        super().setUp()
        path = sources.claude_json_path()
        with open(path) as f:
            data = json.load(f)
        data["mcpServers"] = {n: {"command": "x"} for n in
                              [SERVER] + ["srv-%02d" % i for i in range(27)]}
        with open(path, "w") as f:
            json.dump(data, f)
        self.changed()

    def ask(self, app, name):
        goto_name(app, name)
        app.handle_key("o")
        return app.overlay

    def test_28_servers_at_80x24_seen_without_scrolling(self):
        app = self.app()
        app.render(24, 80)
        with mock.patch.object(app, "_running_here", return_value=app.sessions[:2]):
            self.ask(app, "MCP servers")
        n = len(app.batch_plan["items"])
        self.assertGreaterEqual(n, 28)
        shown = app.render(24, 80)
        screen = flat([x.strip("│ ") for x in shown])
        for t in remote.LOSES:
            self.assertIn(words(t), screen)
        self.assertGreater(app._overlay_max, 0)             # the list itself is longer
        top = [x.strip("│ ") for x in shown]
        notice = next(i for i, x in enumerate(top) if x == "! " + remote.WITHOUT_SERVER)
        listed = next(i for i, x in enumerate(top) if x.startswith("Turn off"))
        self.assertLess(notice, listed)
        self.assertEqual(top[listed - 1], "")               # set apart from the list
        app.handle_key("y")
        self.changed()
        off = set(self.off_list())
        self.assertEqual(len([x for x in off if x.startswith("srv-")]), 27)
        self.assertIn(SERVER, off)

    def test_one_row_on_again_and_undo(self):
        app = self.app()
        lost = remote.WITHOUT_SERVER
        self.assertIn(lost, flat(self.ask(app, SERVER)[1]))
        app.handle_key("y")
        self.changed()
        self.assertNotIn(lost, flat(self.ask(app, SERVER)[1]))      # turns it on
        app.handle_key("y")
        app.handle_key("U")                                         # off again
        self.assertTrue(app.overlay[0].startswith("undo: "))
        self.assertIn(lost, flat(app.overlay[1]))
        app.handle_key("n")
        self.changed()
        self.assertNotIn(lost, flat(self.ask(app, "srv-01")[1]))

    def test_e_page_of_the_row_outside_a_remote_session(self):
        app = self.app()
        goto_name(app, SERVER)
        app.handle_key("e")
        self.assertIn(remote.WITHOUT_SERVER, flat(app.overlay[1]))
        app.overlay = None
        goto_name(app, "srv-01")
        app.handle_key("e")
        self.assertNotIn(remote.WITHOUT_SERVER, flat(app.overlay[1]))


class LaterTest(LossBase):
    """The lines on a remote-control session's e page and in cck sessions."""
    RULE = PREFIX + "add_repo"
    app = R.MergedTest.app

    def setUp(self):
        super().setUp()
        self.end_session()
        self.start(self.server)

    def start(self, cwd, argv=None):
        self.cwd = cwd
        self.add_proc(BRIDGE, BRIDGE_ARGV)
        self.add_proc(4242, argv or [self.fx.claude_bin, "--mcp-config", self.mcp,
                                     "--append-system-prompt-file", self.prompt], cwd=cwd,
                      ppid=BRIDGE)
        self.changed()

    def lines(self, cwd=None):
        sources.reset_memo()
        return resolve.remote_off_lines(4242, cwd or self.cwd)

    def turn_off(self, d):
        with open(self.fx.path(".claude.json")) as f:
            data = json.load(f)
        data.setdefault("projects", {}).setdefault(d, {})["disabledMcpServers"] = [SERVER]
        self.write(self.fx.path(".claude.json"), data)

    def deny(self, path, rules=(RULE,), **more):
        self.write(path, dict({"permissions": {"deny": ["Bash"] + list(rules)}}, **more))

    def test_nothing_wrong_nothing_said(self):
        self.assertEqual(self.lines(), [])

    def test_turned_off_and_the_command_turns_it_on(self):
        self.turn_off(self.server)
        (text, cmd), = self.lines()
        self.assertIn("turned off in ", text)
        self.assertIn("other repositories", text)
        self.assertEqual(shlex.split(cmd), ["cck", "mcp", "on", SERVER, "--dir", self.server])
        code, out = run(shlex.split(cmd)[1:] + ["--yes"])
        self.changed()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.lines(), [])

    def test_each_settings_layer_names_its_file(self):
        local = os.path.join(self.server, ".claude", "settings.local.json")
        project = os.path.join(self.server, ".claude", "settings.json")
        for path in (self.fx.path(".claude", "settings.json"), project, local):
            old = None
            if os.path.exists(path):
                with open(path) as f:
                    old = f.read()
            self.deny(path)
            (text, cmd), = self.lines()
            self.assertIsNone(cmd)
            self.assertIn("denied by %s in permissions.deny of %s:" % (
                self.RULE, sources.tilde(path)), text)
            self.assertIn(CANNOT_REPO, text)
            if old is None:
                os.remove(path)
            else:
                self.write(path, old)

    def test_whole_server_rule_and_two_files(self):
        self.deny(self.fx.path(".claude", "settings.json"), ["mcp__" + SERVER, PREFIX + "*"])
        self.deny(os.path.join(self.server, ".claude", "settings.local.json"))
        texts = [t for t, _ in self.lines()]
        self.assertEqual(len(texts), 2)
        self.assertIn("mcp__%s and %s* in" % (SERVER, PREFIX), texts[0])
        self.assertIn(self.RULE, texts[1])

    def test_another_tool_denied_says_nothing(self):
        self.deny(self.fx.path(".claude", "settings.json"), [PREFIX + "create_trigger",
                                                             "mcp__other__add_repo"])
        self.assertEqual(self.lines(), [])

    def test_worktree_and_subfolder(self):
        """The server's switch is kept for the repository, and its settings.local.json is
        read next to the worktree's own: a rule in either is found."""
        repo = os.path.join(self.fx.root, "my repo; $(x)")
        tree = os.path.join(repo, ".claude", "worktrees", "bridge-1")
        os.makedirs(repo)
        for argv in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                                      "-q", "--allow-empty", "-m", "x"],
                     ["worktree", "add", "-q", tree]):
            subprocess.run(["git", "-C", repo] + argv, check=True, capture_output=True)
        sub = os.path.join(repo, "sub")
        os.makedirs(sub)
        self.turn_off(repo)
        root_local = os.path.join(repo, ".claude", "settings.local.json")
        own = os.path.join(tree, ".claude", "settings.local.json")
        # the repository's file has permissions too: it must not hide the worktree's
        self.deny(root_local, ["mcp__x"])
        self.deny(own)
        self.start(tree)
        (_, cmd), (text, _) = self.lines()
        self.assertEqual(shlex.split(cmd)[-1], repo)
        self.assertIn("permissions.deny of %s:" % sources.tilde(own), text)
        self.deny(root_local)
        self.assertEqual(len(self.lines()), 3)
        self.start(sub)
        (_, cmd), (text, _) = self.lines()
        self.assertEqual(shlex.split(cmd)[-1], repo)
        self.assertIn(sources.tilde(root_local), text)

    def test_unreadable_files_say_nothing(self):
        for broken in ("{not json", "[1]", '{"permissions": {"deny": "x"}}',
                       '{"permissions": []}'):
            self.write(self.fx.path(".claude", "settings.json"), broken)
            self.assertEqual(self.lines(), [], broken)
        for broken in ("garbage", json.dumps({"projects": {self.server: {
                "disabledMcpServers": SERVER}}})):
            self.write(self.fx.path(".claude.json"), broken)
            self.assertEqual(self.lines(), [], broken)

    def test_a_broken_file_does_not_hide_another(self):
        self.write(os.path.join(self.server, ".claude", "settings.local.json"), "{")
        self.deny(self.fx.path(".claude", "settings.json"))
        self.assertEqual(len(self.lines()), 1)

    def test_not_a_remote_control_session(self):
        self.turn_off(self.server)
        self.deny(self.fx.path(".claude", "settings.json"))
        self.assertEqual(len(self.lines()), 2)
        # a claude typed inside a remote-control's shell has no bridge-spawn config
        self.start(self.server, [self.fx.claude_bin, "--resume", "x"])
        self.assertEqual(self.lines(), [])
        for pid in (None, resolve.UNKNOWN, 999999, True):
            self.assertEqual(resolve.remote_off_lines(pid, self.server), [])
        self.assertEqual(resolve.remote_off_lines(4242, None), [])
        self.assertEqual(resolve.remote_off_lines(4242, ""), [])

    def test_e_page_and_cck_sessions(self):
        self.start(self.home)
        self.turn_off(self.home)
        self.deny(self.fx.path(".claude", "settings.json"))
        out = run(["sessions"])[1]
        cmd = "cck mcp on %s --dir %s" % (SERVER, shlex.quote(self.home))
        self.assertIn("\n    %s\n" % cmd, out)
        self.assertEqual(out.count("add_repo is denied by " + self.RULE), 1)  # one session
        app = self.app()
        app.handle_key("e")
        self.assertIn("    " + cmd, app.overlay[1])
        self.assertIn("add_repo is denied by " + self.RULE, flat(app.overlay[1]))
        screen = "\n".join(app.render(40, 60))      # too narrow for the command
        self.assertIn("cck sessions prints it on one line", " ".join(
            screen.replace("│", " ").split()))

    def test_control_characters_are_cleaned(self):
        odd = os.path.join(self.fx.root, "a\x1b[31m b")
        os.mkdir(odd)
        self.turn_off(odd)
        page = tui.remote_off_page(4242, odd)
        self.assertEqual(len(page), 3)
        self.assertNotIn("\x1b", "".join(page))
        self.assertIn("'", page[1])


class NotListedTest(LossBase):
    """A remote-control session the session list does not have: its own e page."""
    app = R.TuiTest.app

    def test_e_page(self):
        path = self.fx.path(".claude", "settings.json")
        with open(path) as f:
            data = json.load(f)
        data["permissions"] = {"deny": [PREFIX + "add_repo"]}
        self.write(path, data)
        app = self.app()
        self.assertEqual(app.current()["remote"]["pid"], PID)
        app.focus = "left"
        app.handle_key("e")
        self.assertIn("add_repo is denied by", flat(app.overlay[1]))
