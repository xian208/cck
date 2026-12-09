"""Hooks: sources.plugin_hooks / hook_events, resolve.hook_table, cck hooks,
the Hooks group of the project view and of the session tree. Hook output
(stdout, stderr, content) must never be shown or kept."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, each_row, goto, goto_node, run, run_json, select_item  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


def keyed(rows):
    return {(h.event, h.origin): (h, fired, avg, failed) for h, fired, avg, failed in rows}


class SourcesTest(Base):
    def sp_path(self):
        return self.fx.path(".claude", "plugins", "cache", F.MKT, "superpowers", "7.0.2")

    def test_plugin_hooks(self):
        self.assertEqual(sources.plugin_hooks(self.sp_path()), [{
            "event": "SessionStart", "matcher": F.SP_HOOK_MATCHER, "if": "", "type": "command",
            "command": F.SP_HOOK_CMD}])
        self.assertEqual(sources.plugin_hooks(self.fx.path("nowhere")), [])

    def test_plugin_hooks_unreadable(self):
        with open(os.path.join(self.sp_path(), "hooks", "hooks.json"), "w") as f:
            f.write("{broken")
        self.changed()
        self.assertIs(sources.plugin_hooks(self.sp_path()), M.UNKNOWN)

    def test_hook_events_keep_no_output(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        events = sources.hook_events(t)
        self.assertEqual(len(events), len(F.HOOK_RUNS) + 1)
        for e in events:
            self.assertLessEqual(set(e), {"hookName", "hookEvent", "command", "exitCode",
                                          "durationMs"})
            self.assertNotIn(F.HOOK_SECRET, json.dumps(e))
        self.assertEqual([e["durationMs"] for e in events[:3]], F.HOOK_RUNS)
        self.assertIs(sources.hook_events(self.fx.path("nope.jsonl")), M.UNKNOWN)
        self.assertEqual(sources.hook_events(self.fx.transcript(self.server, F.SID_BG)), [])


class ResolveTest(Base):
    def test_settings_and_plugin_hooks_merged(self):
        rows = keyed(resolve.hook_table(self.server))
        self.assertEqual(set(rows), {("Stop", "settings.json"),
                                     ("Notification", "settings.json"),
                                     ("SessionStart", "superpowers")})
        stop = rows[("Stop", "settings.json")][0]
        self.assertEqual((stop.matcher, stop.command, stop.src),
                         ("*", F.NTFY_CMD, M.LAYER_USER))
        sp = rows[("SessionStart", "superpowers")][0]
        self.assertEqual((sp.matcher, sp.command, sp.src),
                         (F.SP_HOOK_MATCHER, F.SP_HOOK_CMD, M.LAYER_USER))
        # frontend-design is turned off in the server project (local
        # settings), so its hook does not count there; in ~ it is on.
        home = keyed(resolve.hook_table(self.home))
        self.assertIn(("PostToolUse", "frontend-design"), home)

    def test_fired_counts_from_transcript(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        rows = keyed(resolve.hook_table(self.home, transcript=t))
        _, fired, avg, _ = rows[("SessionStart", "superpowers")]
        self.assertEqual(fired, 3)
        self.assertEqual(avg, round(sum(F.HOOK_RUNS) / len(F.HOOK_RUNS)))
        # No record: Claude Code records a hook run only when the hook
        # prints something, so no record is unknown, not 0.
        _, fired, avg, _ = rows[("Stop", "settings.json")]
        self.assertIs(fired, M.UNKNOWN)
        self.assertIs(avg, M.UNKNOWN)

    def test_no_transcript_is_unknown(self):
        for _, fired, avg, _ in resolve.hook_table(self.runner):
            self.assertIs(fired, M.UNKNOWN)
            self.assertIs(avg, M.UNKNOWN)

    def test_failures_unknown(self):
        t = self.fx.transcript(self.home, F.SID_HOME)
        for _, _, _, failed in resolve.hook_table(self.home, transcript=t):
            self.assertIs(failed, M.UNKNOWN)

    def test_unreadable_settings_file_is_a_row(self):
        with open(os.path.join(self.server, ".claude", "settings.local.json"), "w") as f:
            f.write("{broken")
        self.changed()
        rows = resolve.hook_table(self.server)
        bad = [h for h, *_ in rows if h.origin == "settings.local.json"]
        self.assertEqual(len(bad), 1)
        self.assertIs(bad[0].event, M.UNKNOWN)
        self.assertEqual(bad[0].src, M.LAYER_LOCAL)

    def test_command_shown_short(self):
        self.assertEqual(resolve.short_command(F.NTFY_CMD), "node …")
        self.assertEqual(resolve.short_command(F.SP_HOOK_CMD), "run-hook.cmd …")
        self.assertEqual(resolve.short_command("make"), "make")
        self.assertEqual(resolve.short_command('"/usr/bin/x" --token=abc'), "x …")
        self.assertEqual(resolve.short_command("a 'unclosed --token=abc"), "a …")


class CliTest(Base):
    def test_cli_table(self):
        code, out = run(["hooks", "--dir", self.server])
        self.assertEqual(code, 0)
        head = next(x for x in out.splitlines() if x.lstrip().startswith("event"))
        for col in ("event", "matcher", "src", "from", "command", "fired", "avg ms"):
            self.assertIn(col, head)
        self.assertIn("node …", out)
        self.assertNotIn("claude-ntfy", out)
        self.assertNotIn("--k=v", out)
        self.assertNotIn("frontend-design", out)

    def test_cli_session(self):
        code, out = run(["hooks", "--session", F.SID_HOME[:8]])
        self.assertEqual(code, 0)
        line = next(x for x in out.splitlines() if "superpowers" in x)
        self.assertIn(" 3 ", line + " ")
        self.assertIn("42", line)   # avg ms of 30, 40, 56
        code, out = run(["hooks", "--session", "ffffffff"])
        self.assertEqual(code, 1)

    def test_cli_json(self):
        data = run_json(["hooks", "--session", F.SID_HOME, "--json"])
        self.assertEqual(data["transcript"], self.fx.transcript(self.home, F.SID_HOME))
        sp = next(h for h in data["hooks"] if h["from"] == "superpowers")
        self.assertEqual((sp["fired"], sp["avg_ms"], sp["failed"]), (3, 42, "unknown"))
        self.assertEqual(sp["short"], "run-hook.cmd …")
        # arguments may hold secrets: only e in the TUI shows the full command
        self.assertNotIn("command", sp)
        code, out = run(["hooks", "--dir", self.server, "--json"])
        self.assertNotIn("claude-ntfy", out)
        self.assertNotIn("--k=v", out)
        stop = next(h for h in data["hooks"] if h["event"] == "Stop")
        self.assertEqual(stop["fired"], "unknown")


    def test_cli_footer_placeholder_runs(self):
        # Claude Code records some runs, an enabled plugin's among them, as
        # "command hook N": they match no row, for no fault of the plugin.
        code, out = run(["hooks", "--session", F.SID_HOME[:8]])
        self.assertEqual(code, 0)
        text = " ".join(out.split())
        self.assertIn("1 recorded run has no command ('command hook N')", text)
        self.assertNotIn("account-synced", text)
        self.assertNotIn("match no hook above", text)

    def test_cli_footer_unmatched_runs(self):
        path = self.fx.transcript(self.home, F.SID_HOME)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(F._hook_success("Stop", "Stop", "old-hook.sh", 5, self.home,
                                               F.SID_HOME, 9000)) + "\n")
        self.changed()
        code, out = run(["hooks", "--session", F.SID_HOME[:8]])
        text = " ".join(out.split())
        self.assertIn("1 recorded run matches no hook above", text)


class TuiTest(Base):
    W, H = 110, 40

    def project_app(self, d):
        app = tui.App(d)
        select_item(app, "project", lambda it: os.path.realpath(it["project"].path)
                    == os.path.realpath(d))
        app.focus = "right"
        return app

    def hook_rows(self, app):
        return [r for r in app.right_rows(self.W) if r["kind"] == "node"]

    def open_hooks(self, app):
        goto(app, "Hooks", width=self.W)
        app.handle_key("enter")

    def test_project_hooks_group(self):
        app = self.project_app(self.server)
        rows = app.right_rows(self.W)
        grp = [r for r in rows if r["kind"] == "node" and r["node"].name == "Hooks"]
        self.assertEqual(len(grp), 1)
        self.assertIn("Hooks (3)", grp[0]["text"])
        self.assertNotIn("hook", [r["node"].kind for r in rows if r["kind"] == "node"])
        self.open_hooks(app)
        hooks = self.hook_rows(app)
        self.assertEqual(len(hooks), 3)
        stop = next(r for r in hooks if r["node"].ref[0].event == "Stop")
        self.assertIn("Stop (settings.json)", stop["text"])
        app.right_sel = app.right_rows(self.W).index(stop)
        panel = app.detail_text(400)
        self.assertIn("node …", panel)            # the command, short
        self.assertNotIn("claude-ntfy", panel)
        self.assertNotIn("claude-ntfy", stop["text"])
        app.handle_key("left")   # back up: the group again
        self.assertEqual(app.selected_row()["node"].name, "Hooks")

    def test_hook_explain_shows_full_command(self):
        app = self.project_app(self.server)
        goto_node(app, lambda n: n.ref[0].event == "Stop", "Hooks", width=self.W)
        app.handle_key("e")
        text = "\n".join(app.overlay[1])
        self.assertIn(F.NTFY_CMD, text)
        app.overlay = None
        goto_node(app, lambda n: n.ref[0].origin == "superpowers", "Hooks", width=self.W)
        app.handle_key("e")
        text = "\n".join(app.overlay[1])
        self.assertIn(F.SP_HOOK_CMD, text)   # ${CLAUDE_PLUGIN_ROOT} not expanded
        self.assertNotIn("7.0.2/hooks/run-hook.cmd", text)   # not expanded

    def test_widths(self):
        app = self.project_app(self.server)
        self.open_hooks(app)
        for w in (60, 80, 100, 130):
            for r in app.right_rows(w):
                self.assertLessEqual(tui.dwidth(r["text"]), w, (w, r["text"]))
            lines = app.render(24, w)
            for line in lines:
                self.assertEqual(tui.dwidth(line), w, (w, line))

    def session_app(self):
        app = tui.App(self.home)
        select_item(app, "session", lambda it: it["session"].session_id == F.SID_HOME)
        app.focus = "right"
        return app

    def test_session_hooks_group(self):
        app = self.session_app()
        row = goto(app, "Hooks", width=self.W)
        self.assertIn("Hooks (4)", row["text"])   # ~: frontend on too
        # every hook record of the session, also the one no row matches
        self.assertIn("4 runs recorded", row["text"])
        app.handle_key("enter")
        hooks = self.hook_rows(app)
        self.assertEqual(len(hooks), 4)
        sp = next(r for r in hooks if r["node"].ref[0].origin == "superpowers")
        self.assertIn("ran 3 times", sp["text"])
        for w in (40, 60, 80, 110):
            for r in app.right_rows(w):
                self.assertLessEqual(tui.dwidth(r["text"]), w, (w, r["text"]))
            for line in app.render(24, w):
                self.assertNotIn("unk", line.replace("unknown", ""), (w, line))

    def test_no_stdout_anywhere(self):
        secret = F.HOOK_SECRET
        texts = [run(["hooks", "--dir", self.home])[1],
                 run(["hooks", "--session", F.SID_HOME])[1],
                 run(["hooks", "--session", F.SID_HOME, "--json"])[1],
                 run(["sessions", "--json"])[1], run(["sessions"])[1]]
        for app in (self.project_app(self.home), self.session_app()):
            for _, r in each_row(app, self.W):
                texts.append("\n".join(app.render(self.H, self.W)))
                app.handle_key("e")
                texts.append("\n".join(app.overlay[1]))
                app.overlay = None
        for text in texts:
            self.assertNotIn(secret, text)
        cache = self.fx.path(".cache", "cck")
        for root, _, files in os.walk(cache):
            for name in files:
                with open(os.path.join(root, name), "rb") as f:
                    self.assertNotIn(secret.encode(), f.read())


if __name__ == "__main__":
    unittest.main()
