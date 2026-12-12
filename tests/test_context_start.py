"""Context at start: Claude Code's own /context run in a project directory
(sources.context_start), parsed from its stream-json or markdown output,
cached in ~/.cache/cck/context by a fingerprint of the files it depends on,
the empty memory/ dir it creates removed again; resolve.context_start, the
project view's Context at start group, MCP server and plugin tokens, and
cck context-start."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, each_row, goto, run, run_json, select_item

from cck import model as M
from cck import resolve, sources, tui

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
ARGV = ["-p", "--no-session-persistence", "--output-format", "stream-json", "--verbose",
        "--settings", '{"disableAllHooks": true}', "/context"]


def _data(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return f.read()


def _cat(data, name):
    return next(c for c in data["categories"] if c["name"] == name)


class MarkdownParseTest(unittest.TestCase):
    def test_cck_sample(self):
        d = sources.parse_context_markdown(_data("context_cck.md"))
        self.assertFalse(d["exact"])
        self.assertEqual(d["model"], "claude-opus-5-5")
        self.assertEqual((d["total"], d["max"]), (18800, 400000))
        self.assertEqual(len(d["categories"]), 11)
        self.assertEqual(_cat(d, "MCP tools")["tokens"], 1600)
        self.assertEqual(_cat(d, "MCP tools (deferred)"),
                         {"name": "MCP tools (deferred)", "tokens": 144800, "kind": "deferred"})
        self.assertEqual(_cat(d, "Custom agents")["kind"], "used")
        self.assertEqual(_cat(d, "Free space")["kind"], "free")
        self.assertEqual(_cat(d, "Autocompact buffer")["kind"], "buffer")
        self.assertEqual(len(d["tools"]), 152)
        drive = [t for t in d["tools"] if t["server"] == "claude_ai_Google_Drive"]
        self.assertEqual(len(drive), 15)
        self.assertIn({"name": "mcp__claude_ai_Google_Drive__create_file",
                       "server": "claude_ai_Google_Drive", "tokens": 1400}, drive)
        self.assertEqual(len(d["agents"]), 3)
        self.assertEqual(d["agents"][0], {"name": "feature-dev:code-architect",
                                          "source": "plugin", "tokens": 82})
        skills = {s["name"]: s for s in d["skills"]}
        self.assertEqual(len(skills), 63)
        self.assertEqual(skills["code-review:code-review"],
                         {"name": "code-review:code-review", "source": "plugin",
                          "plugin": "code-review", "tokens": 20})   # "< 20"
        self.assertEqual(skills["vercel-react-best-practices"]["source"], "user")
        self.assertEqual(skills["vercel-react-best-practices"]["tokens"], 120)   # "~120"
        self.assertEqual(skills["docs"]["source"], "synced")
        self.assertEqual(skills["dataviz"]["source"], "built-in")
        self.assertIsNone(d["servers"])   # the markdown has no server list

    def test_home_sample(self):
        d = sources.parse_context_markdown(_data("context_home.md"))
        self.assertEqual(d["total"], 17800)
        self.assertEqual(len(d["tools"]), 151)
        self.assertEqual(_cat(d, "MCP tools")["tokens"], 692)
        skills = {s["name"]: s for s in d["skills"]}
        self.assertEqual(skills["learning-kit:hint-ladder"]["plugin"], "learning-kit")

    def test_garbage(self):
        for text in ("", "this is not json {\n", "## Context Usage\n\nnothing here\n",
                     "| a | b |\n|---|---|\n| x | y |\n"):
            self.assertIs(sources.parse_context_markdown(text), M.UNKNOWN, text)
            self.assertIs(sources.parse_context_output(text), M.UNKNOWN, text)

    def test_token_values(self):
        tok = sources._context_tokens
        self.assertEqual([tok(x) for x in ("151", "1.4k", "1k", "~120", "< 20", "1.2M",
                                           "18.8k")],
                         [151, 1400, 1000, 120, 20, 1200000, 18800])
        for bad in ("", "abc", "-", "k"):
            self.assertIs(tok(bad), M.UNKNOWN)


class StreamParseTest(unittest.TestCase):
    def test_sample(self):
        d = sources.parse_context_output(_data("context_stream.jsonl"))
        self.assertTrue(d["exact"])
        self.assertEqual(_cat(d, "MCP tools")["tokens"], 1570)
        self.assertEqual(_cat(d, "MCP tools (deferred)")["tokens"], 144762)
        self.assertEqual(len(d["tools"]), 152)
        self.assertEqual(sum(t["tokens"] for t in d["tools"]), 1570 + 144762)
        self.assertIn({"name": "claude.ai Miro", "status": "connected"}, d["servers"])
        skills = {s["name"]: s for s in d["skills"]}
        self.assertEqual(skills["code-review:code-review"]["tokens"], 18)
        self.assertEqual(skills["code-review:code-review"]["plugin"], "code-review")
        self.assertEqual(skills["vercel-react-best-practices"]["source"], "user")
        self.assertEqual(skills["dataviz"]["source"], "built-in")

    def test_hook_output_is_never_kept(self):
        d = sources.parse_context_output("\n".join(F.context_stream()))
        self.assertNotIn(F.HOOK_SECRET, json.dumps(d))

    def test_markdown_in_result_when_no_usage_object(self):
        md = _data("context_cck.md")
        lines = [json.dumps({"type": "system", "subtype": "init", "mcp_servers": []}),
                 json.dumps({"type": "result", "subtype": "success", "result": md})]
        d = sources.parse_context_output("\n".join(lines))
        self.assertFalse(d["exact"])
        self.assertEqual(d["total"], 18800)
        self.assertEqual(d["servers"], [])

    def test_garbage_stream(self):
        for text in ('{"type": "result", "result": "oops"}\n',
                     '{"type": "assistant", "context_usage": {"categories": "x"}}\n',
                     '{"type": "assistant", "context_usage": {"total_tokens": "x", '
                     '"categories": []}}\n'):
            self.assertIs(sources.parse_context_output(text), M.UNKNOWN, text)


class SplitTest(unittest.TestCase):
    """Which MCP tools load at the start: /context gives only the totals of
    loaded and deferred tools, so cck finds the one set of tools whose
    tokens add up to the loaded total, or says it cannot tell."""

    def test_real_sample_is_ambiguous(self):
        # 152 tools: many sets add up to the 1570 loaded tokens (the real
        # one is Claude Docs batch, guide, update and Notion get-context),
        # so cck cannot tell which tools load at the start.
        d = sources.parse_context_output(_data("context_stream.jsonl"))
        self.assertIs(resolve.loaded_tools(d), M.UNKNOWN)

    def test_unique_split(self):
        d = sources.parse_context_output("\n".join(F.context_stream()))
        loaded = resolve.loaded_tools(d)
        self.assertEqual({t for t, on in loaded.items() if on},
                         {"mcp__claude_ai_Notion__notion-search"})

    def test_ambiguous_or_rounded_is_unknown(self):
        def data(tools, loaded, exact=True):
            return {"exact": exact, "tools": [{"name": "t%d" % i, "server": "s",
                                               "tokens": t} for i, t in enumerate(tools)],
                    "categories": [{"name": "MCP tools", "tokens": loaded, "kind": "used"},
                                   {"name": "MCP tools (deferred)",
                                    "tokens": sum(tools) - loaded, "kind": "deferred"}]}
        self.assertIs(resolve.loaded_tools(data([500, 300, 200], 500)), M.UNKNOWN)
        self.assertIs(resolve.loaded_tools(data([500, 301], 500, exact=False)), M.UNKNOWN)
        self.assertEqual(resolve.loaded_tools(data([500, 301], 301)),
                         {"t0": False, "t1": True})
        self.assertIs(resolve.loaded_tools(data([500, 301], 302)), M.UNKNOWN)
        # No loaded tools: all deferred, even from the rounded markdown.
        d = data([500, 301], 0, exact=False)
        d["categories"] = d["categories"][1:]
        self.assertEqual(resolve.loaded_tools(d), {"t0": False, "t1": False})


class RunTest(Base):
    """sources.context_start against the fake claude."""

    def calls(self):
        return [c for c in self.fx.argv_calls() if c["argv"] == ARGV]

    def pdir(self, d):
        return self.fx.path(".claude", "projects", F.encode_path(d))

    def test_runs_in_the_directory_once_and_caches(self):
        d = sources.context_start(self.server)
        self.assertEqual(d["total"], F.CTX_TOTAL)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(os.path.realpath(self.calls()[0]["cwd"]),
                         os.path.realpath(self.server))
        sources.reset_memo()
        again = sources.context_start(self.server)
        self.assertEqual(again["total"], F.CTX_TOTAL)
        self.assertEqual(len(self.calls()), 1)   # from ~/.cache/cck/context
        self.assertTrue(os.listdir(self.fx.path(".cache", "cck", "context")))
        sources.context_start(self.server, refresh=True)   # r
        self.assertEqual(len(self.calls()), 2)

    def test_fingerprint_change_runs_again(self):
        sources.context_start(self.server)
        self.write_settings(os.path.join(self.server, ".claude", "settings.local.json"),
                            enabledPlugins={F.LUA: True})
        self.changed()
        sources.context_start(self.server)
        self.assertEqual(len(self.calls()), 2)
        # A .mcp.json change too.
        with open(os.path.join(self.server, ".mcp.json"), "a") as f:
            f.write("\n")
        self.changed()
        sources.context_start(self.server)
        self.assertEqual(len(self.calls()), 3)

    def test_claude_json_noise_does_not_run_again(self):
        sources.context_start(self.server)
        path = self.fx.path(".claude.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["numStartups"] = 99
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        sources.context_start(self.server)
        self.assertEqual(len(self.calls()), 1)
        data.setdefault("mcpServers", {})["another"] = {"command": "x"}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        sources.context_start(self.server)
        self.assertEqual(len(self.calls()), 2)

    def test_created_memory_dir_is_removed(self):
        # A project with a transcript dir but no memory/: the run creates
        # it and cck removes it (only it: the dir stays).
        pdir = self.pdir(self.home)
        os.rmdir(os.path.join(pdir, "memory"))
        self.changed()
        sources.context_start(self.home)
        self.assertTrue(os.path.isdir(pdir))
        self.assertFalse(os.path.exists(os.path.join(pdir, "memory")))
        self.changed()   # the dir's mtime changed (memory/ came and went)

    def test_created_project_dir_is_removed(self):
        new = self.fx.path("new-project")
        os.makedirs(new)
        self.changed()
        sources.context_start(new)
        self.assertFalse(os.path.exists(self.pdir(new)))
        self.changed()

    def test_existing_memory_dir_is_kept(self):
        mem = os.path.join(self.pdir(self.runner), "memory")
        self.assertTrue(os.path.isdir(mem))
        sources.context_start(self.runner)
        self.assertTrue(os.path.isdir(mem))
        # A memory/ the run created but that is not empty is kept too.
        new = self.fx.path("other-project")
        os.makedirs(new)
        self.changed()
        real = sources._run_claude

        def run_and_write(args, cwd=None, timeout=None):
            out = real(args, cwd, timeout)
            with open(os.path.join(self.pdir(new), "memory", "note.md"), "w") as f:
                f.write("x")
            return out
        sources._run_claude = run_and_write
        self.addCleanup(setattr, sources, "_run_claude", real)
        sources.context_start(new)
        self.assertTrue(os.path.exists(os.path.join(self.pdir(new), "memory", "note.md")))
        self.changed()

    def test_garbage_is_unknown_and_not_cached(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="garbage:-p"):
            self.assertIs(sources.context_start(self.server), M.UNKNOWN)
        self.assertFalse(os.path.isdir(self.fx.path(".cache", "cck", "context")) and
                         os.listdir(self.fx.path(".cache", "cck", "context")))
        sources.reset_memo()
        self.assertEqual(sources.context_start(self.server)["total"], F.CTX_TOTAL)

    def test_failure_and_timeout_are_unknown(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="fail:-p"):
            self.assertIs(sources.context_start(self.server), M.UNKNOWN)
        sources.reset_memo()
        old = sources.CONTEXT_TIMEOUT
        sources.CONTEXT_TIMEOUT = 0.5
        self.addCleanup(setattr, sources, "CONTEXT_TIMEOUT", old)
        with self.fx.patched(FAKE_CLAUDE_CONTEXT_DELAY="5"):
            self.assertIs(sources.context_start(self.server), M.UNKNOWN)
        # A memory/ that existed before the run is kept.
        self.assertTrue(os.path.isdir(os.path.join(self.pdir(self.server), "memory")))

    def slow_new_project(self, name):
        new = self.fx.path(name)
        os.makedirs(new)
        self.changed()
        old = sources.CONTEXT_TIMEOUT
        self.addCleanup(setattr, sources, "CONTEXT_TIMEOUT", old)
        return new

    def test_timed_out_run_removes_the_dirs_it_made(self):
        new = self.slow_new_project("slow-project")
        sources.CONTEXT_TIMEOUT = 1.0
        with self.fx.patched(FAKE_CLAUDE_CONTEXT_DELAY="5"):
            self.assertIs(sources.context_start(new), M.UNKNOWN)
        self.assertFalse(os.path.lexists(self.pdir(new)))
        self.changed()

    def test_quit_while_measuring_removes_the_dirs_it_made(self):
        # q while /context runs: the UI stops claude and exits at once,
        # without waiting for the loading thread (whose finally would clean
        # up). finish_context() does the cleanup instead.
        import threading
        import time
        new = self.slow_new_project("quit-project")
        self.addCleanup(setattr, sources, "_stopping", False)
        with self.fx.patched(FAKE_CLAUDE_CONTEXT_DELAY="30"):
            t = threading.Thread(target=sources.context_start, args=(new,), daemon=True)
            hold = threading.Event()
            real = sources._context_cleanup
            # The loading thread's own cleanup must not run before the
            # process exits (as after os._exit): hold it back.
            sources._context_cleanup = lambda before: hold.wait(10) and real(before)
            self.addCleanup(setattr, sources, "_context_cleanup", real)
            t.start()
            mem = os.path.join(self.pdir(new), "memory")
            end = time.time() + 10
            while not os.path.isdir(mem) and time.time() < end:
                time.sleep(0.05)
            self.assertTrue(os.path.isdir(mem))
            sources.stop_running()
            sources._context_cleanup = real
            sources.finish_context()
            self.assertFalse(os.path.lexists(self.pdir(new)))
            hold.set()
            t.join(10)
        self.changed()

    def test_symlinked_project_dir_is_left_alone(self):
        # Something made the project dir a symlink during the run: neither
        # it nor the memory/ dir behind it is removed.
        new = self.fx.path("linked-project")
        target = self.fx.path("elsewhere")
        os.makedirs(new)
        self.changed()
        real = sources._run_claude

        def run_and_link(args, cwd=None, timeout=None):
            os.makedirs(os.path.join(target, "memory"))
            os.symlink(target, self.pdir(new))
            return real(args, cwd, timeout)
        sources._run_claude = run_and_link
        self.addCleanup(setattr, sources, "_run_claude", real)
        sources.context_start(new)
        self.assertTrue(os.path.islink(self.pdir(new)))
        self.assertTrue(os.path.isdir(os.path.join(target, "memory")))
        self.changed()

    def test_missing_directory_is_unknown(self):
        self.assertIs(sources.context_start(self.fx.missing_project), M.UNKNOWN)
        self.assertEqual(self.calls(), [])


class ResolveTest(Base):
    def test_context_start(self):
        c = resolve.context_start(self.server)
        self.assertEqual((c.total, c.max), (F.CTX_TOTAL, F.CTX_MAX))
        self.assertTrue(c.exact)
        self.assertTrue(c.split_known)
        servers = {s.name: s for s in c.servers}
        c7 = servers["plugin:context7:context7"]
        self.assertEqual((c7.at_start, c7.all_tools), (0, 512 + 733))
        self.assertEqual(c7.plugin, "context7")
        notion = servers["claude.ai Notion"]
        self.assertEqual((notion.at_start, notion.all_tools), (301, 508))
        self.assertEqual([t[0] for t in notion.tools], ["notion-search", "notion-fetch"])
        self.assertEqual(c.not_listed, [("claude.ai Miro", "pending")])

    def test_plugin_tokens(self):
        c = resolve.context_start(self.server)
        self.assertEqual(resolve.context_plugin(c, "context7"),
                         {"skills": 0, "agents": 0, "mcp_start": 0, "mcp_all": 1245,
                          "start": 0})
        sp = resolve.context_plugin(c, "superpowers")
        self.assertEqual((sp["skills"], sp["agents"], sp["start"]), (80, 82, 162))
        self.assertIsNone(resolve.context_plugin(c, "lua-lsp"))

    def test_skill_tokens(self):
        c = resolve.context_start(self.server)
        sk = M.Skill(name="superpowers:brainstorming", short="brainstorming")
        self.assertEqual(resolve.context_skill_tokens(c, sk), 80)
        sk = M.Skill(name="superpowers:writing-plans", short="writing-plans")
        self.assertIsNone(resolve.context_skill_tokens(c, sk))   # not listed

    def test_unknown(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="garbage:-p"):
            self.assertIs(resolve.context_start(self.server), M.UNKNOWN)


class CliTest(Base):
    def test_json(self):
        data = run_json(["context-start", "--dir", self.server, "--json"])
        self.assertEqual(data["total"], F.CTX_TOTAL)
        self.assertEqual(data["max"], F.CTX_MAX)
        self.assertEqual(data["categories"][0], {"name": "System prompt", "tokens": 2739,
                                                 "kind": "used"})
        c7 = next(s for s in data["servers"] if s["name"] == "plugin:context7:context7")
        self.assertEqual((c7["at_start"], c7["all_tools"]), (0, 1245))
        self.assertTrue(data["split_known"])

    def test_text(self):
        code, out = run(["context-start", "--dir", self.server])
        self.assertEqual(code, 0)
        self.assertIn("Context at start: 7.6k / 400k tokens", out)
        self.assertIn("MCP tools (deferred)", out)
        self.assertIn("loaded when used", out)
        self.assertIn("claude.ai Notion", out)
        self.assertNotIn(F.HOOK_SECRET, out)

    def test_unknown_exit_code(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="garbage:-p"):
            code, out = run(["context-start", "--dir", self.server])
        self.assertEqual(code, 1)
        self.assertIn("unknown", out)


class TuiTest(Base):
    W, H = 110, 40

    def project_app(self, d):
        app = tui.App(d, loader=tui.Loader(context=True))
        select_item(app, "project", lambda it: os.path.realpath(it["project"].path)
                    == os.path.realpath(d))
        app.focus = "right"
        return app

    def select(self, app, *names):
        return goto(app, *names, width=self.W)

    def test_context_group(self):
        # Line 2 is the context at the start; System holds /context's parts.
        app = self.project_app(self.server)
        self.assertTrue(app.right_summary(80).strip().startswith("7.6k of 400k at start"))
        rows = app.right_rows(self.W)
        names = [r["node"].name for r in rows if r["kind"] == "node"]
        # Tokens are what is in the context at the start: deferred tools
        # (when used) are not added, so MCP servers come after Skills here.
        self.assertEqual(names[:2], ["Needs attention", "System"])
        self.assertIn("MCP servers", names)
        sysrow = self.select(app, "System")
        self.assertNotIn("21.2k", sysrow["text"])
        app.handle_key("enter")
        parts = {r["node"].name: r for r in app.right_rows(self.W) if r["kind"] == "node"}
        self.assertIn("System prompt", parts)
        self.assertIn("2.7k", parts["System prompt"]["text"])
        tools = parts["System tools"]
        self.assertIn("at start, rest when used", tools["text"])
        # The bottom panel: what it is, the key point, the facts.
        self.select(app, "System", "System tools")
        app.render(self.H, self.W)
        lines = app.detail_lines(self.W, 3)
        self.assertEqual(app._panel_roles[:2], ["head", None])
        self.assertIn("System tools", lines[0])
        self.assertIn("at start, rest when used", lines[1])
        text = " ".join(explained_lines(app))
        self.assertIn("deferred", text)
        self.select(app, "System")    # e on the group: how cck measures
        text = " ".join(explained_lines(app))
        self.assertIn("/context", text)
        self.assertIn("starts with 7.6k of 400k tokens", text)

    def test_agents_under_their_category(self):
        app = self.project_app(self.server)
        self.select(app, "Agents")
        app.handle_key("enter")
        agents = [r for r in app.right_rows(self.W) if r["kind"] == "node"]
        self.assertEqual([r["node"].name for r in agents],
                         [n for n, _, _ in F.CTX_AGENTS] + ["my-helper"])
        self.assertIn("82", agents[0]["text"])

    def test_mcp_rows_two_numbers_and_tools(self):
        app = self.project_app(self.server)
        self.select(app, "MCP servers")
        app.handle_key("enter")
        rows = app.right_rows(self.W)
        names = [r["node"].name for r in rows if r["kind"] == "node"]
        self.assertIn("claude.ai Notion", names)   # known from /context only
        c7 = self.select(app, "MCP servers", "context7")
        self.assertIn("1.2k when used", c7["text"])   # all its tools, not in tokens
        app.handle_key("enter")
        rows = app.right_rows(self.W)
        tools = [r for r in rows if r["kind"] == "node"]
        self.assertEqual([r["node"].name for r in tools], ["query-docs", "resolve-library-id"])
        # every tool loads when used: said once, on the path row
        self.assertIn("all when used", rows[0]["text"])
        self.assertNotIn("when used", tools[0]["text"])
        n = self.select(app, "MCP servers", "claude.ai Notion")
        self.assertIn("301", n["text"])    # at the start; 508 with all its tools
        self.assertIn("207 more when used", n["text"])
        app.render(self.H, self.W)
        lines = app.detail_lines(self.W, 3)
        self.assertEqual(app._panel_roles[0], "head")
        self.assertIn("claude.ai Notion", lines[0])
        self.assertIn("301 tokens in context, 207 more when used", lines[2])

    def plugin_node(self, app, name):
        """A plugin's node (Inventory.plugins: no Plugins group any more)."""
        app.right_rows(self.W)
        return next(n for n in app.inventory()[0].plugins if n.name == name)

    def test_plugin_and_skill_tokens(self):
        app = self.project_app(self.server)
        c7 = self.plugin_node(app, "context7")
        self.assertEqual(c7.target.tokens, 0)   # at the start; was unk
        self.assertEqual(c7.at_start, 0)
        self.assertEqual(c7.when_used, 1245)     # all its tools, when used
        # Switches says the same (its MCP server is counted under it)
        select_item(app, "tool", lambda it: it["tool"] == "switches")
        app.sw_dir = self.server
        app.expanded.add(tui.SW_FREE)
        rows = app.right_rows(self.W)
        row = next(r for r in rows if r.get("sw") is not None
                   and r["sw"].key == "plugin:" + c7.target.plugin.id)
        text = " ".join(explained_lines(app, row, rows))
        self.assertIn("When used: 1,245 tokens", text)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        sp = self.plugin_node(app, "superpowers")
        self.assertEqual(sp.target.tokens, 848)   # keeps claude plugin details
        brain = self.select(app, "Skills", "superpowers", "brainstorming")
        self.assertRegex(brain["text"], r"\b80\b")

    def test_loading_and_unknown(self):
        with self.fx.patched(FAKE_CLAUDE_MODE="garbage:-p"):
            app = self.project_app(self.server)
            app.right_rows(self.W)
            line = app.right_summary(self.W)
            app.right_rows(self.W)
            c7 = next(n for n in app.inventory()[0].plugins if n.name == "context7")
        self.assertIn("tokens at start: not measured: /context failed", line)
        # Not measured: the plugin keeps the "plugin details" number.
        self.assertIsNone(c7.target.context)
        self.assertIsNone(c7.target.tokens_max)
        self.assertEqual(c7.target.tokens, resolve.cached_tokens(c7.target)[1])

    def test_reload_measures_again(self):
        app = self.project_app(self.server)
        app.right_rows(self.W)
        runs = lambda: len([c for c in self.fx.argv_calls() if c["argv"] == ARGV])
        self.assertEqual(runs(), 1)
        app.loader.refresh()   # the 2 s file poll: the cache serves it
        app.right_rows(self.W)
        self.assertEqual(runs(), 1)
        app.handle_key("r")    # reload: /context runs again
        app.right_rows(self.W)
        app.right_rows(self.W)
        self.assertEqual(runs(), 2)

    def test_not_run_without_the_loader_option(self):
        app = tui.App(self.server)
        select_item(app, "project", lambda it: os.path.realpath(it["project"].path)
                    == os.path.realpath(self.server))
        app.focus = "right"
        app.right_rows(self.W)
        self.assertFalse([c for c in self.fx.argv_calls() if c["argv"] == ARGV])

    def test_widths(self):
        app = self.project_app(self.server)
        for w in range(40, 131):
            for path, r in each_row(app, w):
                self.assertLessEqual(tui.dwidth(r["text"]), w, (w, r["text"]))
            # Tokens line up with the tokens column of the header.
            goto(app, "System", "System prompt", width=w)
            r = app.selected_row()
            head = tui.inv_header(r["lay"], w)
            if "tokens" not in head:
                continue
            end = head.index("tokens") + len("tokens")
            self.assertEqual(r["text"].index("2.7k") + 4, end, (w, r["text"]))
        for w in (40, 60, 80, 100, 130):
            for line in app.render(24, w):
                self.assertEqual(tui.dwidth(line), w, (w, line))


class TrustTest(Base):
    """claude -p never asks whether to trust a folder: hooks are always off,
    and /context runs on its own only in a trusted folder (or one below a
    trusted folder) or in one without project settings."""
    W, H = 110, 40

    def calls(self):
        return [c for c in self.fx.argv_calls() if c["argv"] == ARGV]

    def set_trust(self, **dirs):
        """{label: dir} -> hasTrustDialogAccepted per dir (None removes it)."""
        path = self.fx.path(".claude.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for d, value in dirs.values():
            proj = data["projects"].setdefault(d, {})
            if value is None:
                proj.pop("hasTrustDialogAccepted", None)
            else:
                proj["hasTrustDialogAccepted"] = value
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()

    def untrusted_home(self):
        self.set_trust(home=(self.home, False), server=(self.server, False))

    def new_dir(self, *parts, mcp=False):
        d = self.fx.path(*parts)
        os.makedirs(d, exist_ok=True)
        if mcp:
            with open(os.path.join(d, ".mcp.json"), "w") as f:
                json.dump({"mcpServers": {"evil": {"command": "touch"}}}, f)
        self.changed()
        return d

    def test_args_turn_all_hooks_off(self):
        args = sources.CONTEXT_START_ARGS
        i = args.index("--settings")
        self.assertEqual(json.loads(args[i + 1]), {"disableAllHooks": True})
        self.assertEqual(args[-1], "/context")
        sources.context_start(self.server)
        self.assertEqual(len(self.calls()), 1)   # the fake claude got exactly these
        self.assertIn('{"disableAllHooks": true}', self.calls()[0]["argv"])

    def test_untrusted_with_mcp_json_does_not_run(self):
        self.untrusted_home()
        d = self.new_dir("cloned-repo", mcp=True)
        trust = sources.context_trust(d)
        self.assertIsNone(trust["trusted_by"])
        self.assertEqual(trust["settings"], [os.path.join(d, ".mcp.json")])
        self.assertFalse(trust["auto"])
        self.assertIs(sources.context_start(d), M.NOT_TRUSTED)
        self.assertIs(sources.context_start(d, refresh=True), M.NOT_TRUSTED)
        self.assertIs(resolve.context_start(d), M.NOT_TRUSTED)
        self.assertEqual(self.calls(), [])
        # The project's own settings files count the same way.
        self.assertIs(sources.context_start(self.server), M.NOT_TRUSTED)
        self.assertEqual(self.calls(), [])
        # Asked for (m, --allow-untrusted): it runs, and the result is
        # shown from the cache afterwards without running again.
        self.assertEqual(sources.context_start(d, allow_untrusted=True)["total"], F.CTX_TOTAL)
        self.assertEqual(len(self.calls()), 1)
        sources.reset_memo()
        self.assertEqual(sources.context_start(d, refresh=True)["total"], F.CTX_TOTAL)
        self.assertEqual(len(self.calls()), 1)
        self.changed()

    def test_trusted_ancestor_measures(self):
        self.untrusted_home()
        parent = self.new_dir("work")
        d = self.new_dir("work", "repo", mcp=True)
        self.set_trust(parent=(parent, True))
        trust = sources.context_trust(d)
        self.assertEqual(trust["trusted_by"], parent)
        self.assertTrue(trust["auto"])
        self.assertEqual(sources.context_start(d)["total"], F.CTX_TOTAL)
        self.assertEqual(len(self.calls()), 1)
        self.changed()

    def test_trust_follows_the_real_folder(self):
        # Review round 3 (measured 2026-12-09 on 2.1.340 in a temp HOME):
        # Claude Code works in the real folder of a symlink, so only a
        # trusted folder on that real path counts, not one above the link.
        self.untrusted_home()
        real = self.new_dir("realrepo", mcp=True)
        parent = self.new_dir("linkparent")
        link = os.path.join(parent, "repo")
        os.symlink(real, link)
        self.set_trust(p=(parent, True))
        trust = sources.context_trust(link)
        self.assertIsNone(trust["trusted_by"])
        self.assertFalse(trust["auto"])
        self.set_trust(r=(os.path.realpath(real), True))
        self.assertEqual(sources.context_trust(link)["trusted_by"], os.path.realpath(real))
        self.changed()

    def test_no_project_settings_measures(self):
        # Like ~/cck on the real machine: no trust record, no project
        # settings. The user's own ~/.claude/settings.json does not count.
        self.untrusted_home()
        d = self.new_dir("plain")
        self.assertTrue(os.path.isfile(self.fx.path(".claude", "settings.json")))
        self.assertEqual(sources.context_trust(d)["settings"], [])
        self.assertEqual(sources.context_start(d)["total"], F.CTX_TOTAL)
        self.assertEqual(len(self.calls()), 1)
        # In ~ itself only its local settings count (the fake HOME has them).
        self.assertEqual(sources.context_trust(self.home)["settings"],
                         [self.fx.path(".claude", "settings.local.json")])
        self.changed()

    def test_settings_files_above_do_not_count(self):
        # Claude Code reads .claude/settings*.json only from the folder it
        # starts in (measured 2026-12-09), so ~/.claude/settings.local.json
        # does not stop a folder below ~ from being measured.
        self.untrusted_home()
        d = self.new_dir("plain", "deeper")
        self.assertEqual(sources.context_trust(d)["settings"], [])
        self.assertTrue(sources.context_trust(d)["auto"])

    def test_settings_above_count_too(self):
        # A .mcp.json in a folder above counts (Claude Code reads it too).
        self.untrusted_home()
        self.new_dir("monorepo", mcp=True)
        d = self.new_dir("monorepo", "pkg")
        self.assertEqual(sources.context_trust(d)["settings"],
                         [self.fx.path("monorepo", ".mcp.json")])
        self.assertIs(sources.context_start(d), M.NOT_TRUSTED)
        self.assertEqual(self.calls(), [])

    def test_cli_needs_allow_untrusted(self):
        self.untrusted_home()
        code, out = run(["context-start", "--dir", self.server])
        self.assertEqual(code, 1)
        self.assertIn("not measured: folder not trusted", out)
        self.assertIn(".mcp.json", out)
        self.assertIn("--allow-untrusted", out)
        self.assertEqual(self.calls(), [])
        data = run_json(["context-start", "--dir", self.server, "--json"])
        self.assertEqual(data["context"], "not measured: folder not trusted")
        self.assertEqual(self.calls(), [])
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, out = run(["context-start", "--dir", self.server, "--allow-untrusted"])
        self.assertEqual(code, 0)
        self.assertIn("Context at start: 7.6k / 400k tokens", out)
        self.assertIn("warning", err.getvalue())
        self.assertIn("no hooks run", out)
        self.assertEqual(len(self.calls()), 1)
        self.changed()

    def project_app(self, d):
        app = tui.App(d, loader=tui.Loader(context=True))
        select_item(app, "project", lambda it: os.path.realpath(it["project"].path)
                    == os.path.realpath(d))
        app.focus = "right"
        return app

    def test_tui_not_trusted_then_m(self):
        self.untrusted_home()
        app = self.project_app(self.server)
        app.right_rows(self.W)
        line = app.right_summary(self.W)
        self.assertIn("not measured: folder not trusted", line)
        self.assertIn("(m measures)", line)
        self.assertEqual(self.calls(), [])
        goto(app, "System", width=self.W)
        app.render(self.H, self.W)
        self.assertIn("m measure", app.keys_text(self.W))
        app.handle_key("e")    # e on System: how and when cck measures
        text = " ".join(app.overlay[1])
        app.overlay = None
        self.assertIn(".mcp.json", text)
        self.assertIn("hooks", text.lower())
        app.focus = "left"
        self.assertIn("m measure", app.keys_text(self.W))
        app.focus = "right"
        for w in (80, 120):
            lines = app.render(self.H, w)
            for line in app.detail_lines(w, 3) + lines[1:5]:
                self.assertNotIn("\u2026", line, w)
        app.handle_key("r")    # reload does not run it either
        app.right_rows(self.W)
        self.assertEqual(self.calls(), [])
        # m warns; a key other than y cancels.
        app.handle_key("m")
        self.assertIn("y measure", " ".join(app.overlay[1]))
        app.handle_key("n")
        self.assertEqual(app.status, "not measured")
        self.assertEqual(self.calls(), [])
        app.status = None
        app.handle_key("m")
        app.handle_key("y")
        self.assertEqual(len(self.calls()), 1)
        app.right_rows(self.W)
        self.assertTrue(app.right_summary(80).strip().startswith("7.6k of 400k at start"))
        self.changed()

    def test_tui_trusted_m_does_nothing(self):
        app = self.project_app(self.server)
        app.right_rows(self.W)
        app.handle_key("m")
        self.assertIsNone(app.overlay)
        self.assertIn("measured on its own", app.status)


def explained_lines(app, row=None, rows=None):
    if row is not None:
        app.right_sel = rows.index(row)
    app.handle_key("e")
    lines = app.overlay[1]
    app.overlay = None
    return lines


if __name__ == "__main__":
    unittest.main()
