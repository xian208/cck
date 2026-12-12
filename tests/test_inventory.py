"""resolve.inventory: the right pane's drill-down tree (kind -> owner ->
item) in project and session mode, its sort order, the Needs attention
group, the System group (Autocompact buffer, hook injections), state words
and cck inventory; sources.hook_scan and sources.context_now."""

import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, run, run_json

from cck import inventory as I
from cck import model as M
from cck import remote, resolve, sources

EMAIL = "someone.private@example.invalid"
INJECT_SECRET = "SECRET-injected-context-5c1e"
UNK = re.compile(r"(?<![A-Za-z])(unk|unknown)(?![A-Za-z])", re.IGNORECASE)
SP_ID = "superpowers@" + F.MKT


def _att(att, cwd, n, sid=F.SID_BG, side=False):
    return {"parentUuid": "p-%d" % n, "isSidechain": side, "type": "attachment",
            "attachment": att, "uuid": "u-i%d" % n,
            "timestamp": "2026-12-01T12:00:%02d.000Z" % (n % 60), "cwd": cwd,
            "sessionId": sid, "version": F.CC_VERSION}


def _reply(tokens, cwd, n, sid=F.SID_BG, side=False):
    inp, read, made = tokens
    return {"parentUuid": "p-%d" % n, "isSidechain": side, "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}],
                        "usage": {"input_tokens": inp, "cache_read_input_tokens": read,
                                  "cache_creation_input_tokens": made,
                                  "output_tokens": 50}},
            "uuid": "u-r%d" % n, "timestamp": "2026-12-01T12:01:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": sid, "version": F.CC_VERSION}


def _compact(cwd, n, post=None, sid=F.SID_BG):
    meta = {"trigger": "auto", "preTokens": 300000}
    if post is not None:
        meta["postTokens"] = post
    return {"parentUuid": None, "type": "system", "subtype": "compact_boundary",
            "content": "Conversation compacted", "compactMetadata": meta,
            "uuid": "u-c%d" % n, "timestamp": "2026-12-01T12:02:%02d.000Z" % (n % 60),
            "cwd": cwd, "sessionId": sid, "version": F.CC_VERSION}


def _additional(event, kinds, text, cwd, n):
    return _att({"type": "hook_additional_context", "hookName": event, "hookEvent": event,
                 "toolUseID": event, "hookKinds": kinds, "content": [text]}, cwd, n)


def _success(name, event, command, content, cwd, n, kinds=None):
    return _att({"type": "hook_success", "hookName": name, "hookEvent": event,
                 "toolUseID": "t-%d" % n, "command": command, "content": content,
                 "stdout": content + INJECT_SECRET, "stderr": "", "exitCode": 0,
                 "durationMs": 20, "hookKinds": kinds}, cwd, n)


def _private(cwd, n):
    """A session_context record (holds the email) that also carries every
    needle the readers look for: it must be skipped before parsing."""
    return _att({"type": "session_context", "context": "user email: " + EMAIL,
                 "decoy": ['"hook_additional_context"', '"hook_success"', '"usage"',
                           '"compact_boundary"'],
                 "message": {"usage": {"input_tokens": 999999}}}, cwd, n)


def nodes_of(inv):
    return [n for _, n in I.walk(inv.nodes)]


def find(inv, key):
    for n in nodes_of(inv):
        if n.key == key:
            return n
    raise AssertionError("no node %s in %s" % (key, [n.key for n in nodes_of(inv)]))


def assert_sorted(test, nodes, top=False):
    if top and any(n.group == "attention" for n in nodes):
        test.assertEqual(nodes[0].group, "attention")
        nodes = nodes[1:]
    if any(n.source for n in nodes):   # synced skills: by source, then name
        keys = [(I.source_rank(n), n.name.lower()) for n in nodes]
        test.assertEqual(keys, sorted(keys), [n.name for n in nodes])
        return
    t = [n.tokens for n in nodes]
    known = [x for x in t if x is not None]
    test.assertEqual(known, sorted(known, reverse=True), [n.name for n in nodes])
    test.assertEqual(t[len(known):], [None] * (len(t) - len(known)),
                     [n.name for n in nodes])
    for n in nodes:
        if n.group not in ("attention", "conversation"):   # Conversation: by time
            assert_sorted(test, n.children)


class InvBase(Base):
    def ctx(self):
        return resolve.context_start(self.server)

    def project(self, ctx=None, **kw):
        return resolve.inventory(self.server, self.ctx() if ctx is None else ctx, **kw)

    def write_session(self, records):
        t = self.fx.transcript(self.server, F.SID_BG)
        with open(t, "a", encoding="utf-8") as f:
            f.write("\n")   # the fixture's last line is cut off
            f.writelines(json.dumps(r) + "\n" for r in records)
        self.changed()
        return t

    def session_records(self):
        """SID_BG: a CLAUDE.md read and edited since, a superpowers
        SessionStart injection (hookKinds), a plain-stdout SessionStart hook
        of frontend-design (matched by command), a compaction, then the
        superpowers injection again and a reply; a session_context record
        with the email."""
        md = os.path.join(self.server, "CLAUDE.md")
        with open(md, "w", encoding="utf-8") as f:
            f.write("# rules\n")
        s = self.server
        recs = [
            _private(s, 1),
            _att({"type": "instructions", "files": [
                {"path": md, "type": "Project", "content": "# rules"}]}, s, 2),
            _additional("SessionStart", ["OfficialPluginHookText " + SP_ID],
                        "x" * 3000 + INJECT_SECRET, s, 3),
            _success("SessionStart:startup", "SessionStart", F.FD_HOOK_CMD, "y" * 600, s, 4,
                     ["PluginHookText frontend-design@" + F.MKT]),
            _reply((10, 40000, 2000), s, 5),
            _reply((1, 1, 1), s, 6, side=True),
            _compact(s, 7, post=9000),
            _additional("SessionStart", ["OfficialPluginHookText " + SP_ID],
                        "z" * 2400, s, 8),
            _success("SessionStart:compact", "SessionStart", "command hook 3", "w" * 300, s, 9,
                     ["PluginHookText frontend-design@" + F.MKT]),
            _success("Stop", "Stop", F.NTFY_CMD, "", s, 10),
            _reply((5, 20000, 1000), s, 11),
            _private(s, 12),
        ]
        t = self.write_session(recs)
        with open(md, "a", encoding="utf-8") as f:
            f.write("one more rule\n")
        self.changed()
        return t

    def session(self, **kw):
        d = self.detail(F.SID_BG)
        return resolve.inventory(self.server, self.ctx(), d, **kw)


class ReaderTest(InvBase):
    def test_hook_injections_sizes_only(self):
        t = self.session_records()
        got = sources.hook_scan(t)[0]
        self.assertEqual(got["compacts"], 1)
        items = [(i["event"], i["hook"], i["owner"], i["chars"], i["segment"])
                 for i in got["items"]]
        self.assertEqual(items, [
            ("SessionStart", "SessionStart", SP_ID, 3000 + len(INJECT_SECRET), 0),
            ("SessionStart", "SessionStart:startup", "frontend-design@" + F.MKT, 600, 0),
            ("SessionStart", "SessionStart", SP_ID, 2400, 1),
            ("SessionStart", "SessionStart:compact", "frontend-design@" + F.MKT, 300, 1)])
        text = json.dumps(got)
        for secret in (INJECT_SECRET, EMAIL, "xxxx", "yyyy"):
            self.assertNotIn(secret, text)

    def test_context_now(self):
        t = self.session_records()
        now = sources.context_now(t)
        self.assertEqual(now["tokens"], 21005)   # main chain only, after the compaction
        self.assertFalse(now["compacted"])
        self.write_session([_compact(self.server, 20, post=7000)])
        self.assertEqual(sources.context_now(t), {
            "tokens": 7000, "at": "2026-12-01T12:02:20.000Z", "compacted": True})

    def test_context_now_without_reply(self):
        t = self.fx.transcript(self.server, F.SID_BG)
        self.assertIsNone(sources.context_now(t))
        self.assertIs(sources.context_now(t + ".missing"), M.UNKNOWN)

    def test_session_context_never_parsed(self):
        t = self.session_records()
        real = sources.json.loads
        parsed = []

        def spy(s, *a, **kw):
            parsed.append(s)
            return real(s, *a, **kw)
        sources.json.loads = spy
        try:
            sources.reset_memo()
            sources.hook_scan(t)[0]
            sources.context_now(t)
            sources.reset_memo()
            self.session()
        finally:
            sources.json.loads = real
        self.assertTrue(parsed)
        for line in parsed:
            text = line.decode() if isinstance(line, bytes) else str(line)
            self.assertNotIn(EMAIL, text)
            self.assertNotIn("session_context", text)


class ProjectModeTest(InvBase):
    def test_groups_and_levels(self):
        inv = self.project()
        self.assertEqual(inv.mode, "project")
        self.assertEqual((inv.used, inv.max, inv.used_when), (F.CTX_TOTAL, F.CTX_MAX,
                                                              "at start"))
        names = [n.name for n in inv.nodes]
        # Project mode compares nothing with a session: only a plugin named
        # in settings but not installed (ghost-plugin) needs attention.
        self.assertEqual(names[0], I.ATTENTION)
        self.assertEqual([(k.kind, k.name, k.state) for k in inv.nodes[0].children],
                         [("plugin", "ghost-plugin", "not installed")])
        self.assertTrue(inv.warn)
        for g in ("MCP servers", "Skills", "Agents", "System", "Hooks"):
            self.assertIn(g, names)
        # Plugins span the other groups: no group of their own (inv.plugins).
        self.assertNotIn("Plugins", names)
        self.assertTrue(all(n.kind == "group" for n in inv.nodes))
        # kind -> owner -> item
        notion = find(inv, "mcp/claude.ai Notion")
        # tokens: in the context at the start; the deferred tools apart
        self.assertEqual((notion.kind, notion.tokens, notion.at_start, notion.when_used),
                         ("server", 301, 301, 207))
        self.assertIn("207 more when used", notion.note)
        self.assertEqual([k.name for k in notion.children], ["notion-search", "notion-fetch"])
        self.assertEqual(notion.children[0].state, "at start")
        sp = find(inv, "skills/plugin:%s" % SP_ID)
        self.assertEqual(sp.kind, "plugin")
        self.assertEqual(sp.target.plugin.id, SP_ID)
        self.assertIn("o", sp.actions)
        brain = find(inv, "skills/plugin:%s/superpowers:brainstorming" % SP_ID)
        self.assertEqual((brain.name, brain.tokens, brain.state), ("brainstorming", 80, "on"))
        self.assertFalse(brain.estimate)
        agent = find(inv, "agents/superpowers:code-reviewer")
        self.assertEqual((agent.tokens, agent.state), (82, "on"))
        self.assertEqual(agent.actions, ("e",))

    def test_user_skills_are_switchable(self):
        """Batch switch A4: a skill that is not a plugin's gets o (it is
        switched by skillOverrides in .claude/settings.local.json); its
        switch is on unless skillOverrides hides it here."""
        inv = self.project()
        user = find(inv, "skills/dir:skills/vercel-react-best-practices")
        self.assertEqual(user.actions, ("o", "O", "e"))
        self.assertIsInstance(user.target, M.Skill)
        self.assertIs(user.switch_on, True)
        simplify = find(inv, "skills/bundled/simplify")   # project settings: "off"
        self.assertIn("o", simplify.actions)
        self.assertIs(simplify.switch_on, False)
        brain = find(inv, "skills/plugin:%s/superpowers:brainstorming" % SP_ID)
        self.assertNotIn("o", brain.actions)               # the plugin is the switch

    def test_shadowed_and_unreadable_skills_are_not_switchable(self):
        dup = os.path.join(self.server, ".claude", "skills", "vercel-react-best-practices")
        os.makedirs(dup)
        with open(os.path.join(dup, "SKILL.md"), "w") as f:
            f.write("---\nname: vercel-react-best-practices\ndescription: x\n---\n")
        self.changed()
        inv = self.project()
        shadowed = [n for n in nodes_of(inv) if n.kind == "skill"
                    and n.name == "vercel-react-best-practices"
                    and n.state == "not loaded: shadowed"]
        self.assertTrue(shadowed)
        for n in shadowed:
            self.assertNotIn("o", n.actions)
        with open(os.path.join(self.server, ".claude", "settings.local.json"), "w") as f:
            f.write("{bad")
        self.changed()
        inv = self.project()
        for n in nodes_of(inv):
            if n.kind == "skill":
                self.assertNotIn("o", n.actions, n.key)

    def test_mcp_rows_carry_the_switch_target(self):
        inv = self.project()
        for n in find(inv, "mcp").children:
            if "o" in n.actions:
                self.assertIsInstance(n.target, tuple)
                self.assertIsNotNone(resolve.mcp_switch_name(n.target))
        local = find(inv, "mcp/" + F.MCP_LOCAL)
        self.assertEqual(local.target[0], F.MCP_LOCAL)
        self.assertEqual(local.state, "on")

    def test_plugin_nodes_outside_the_tree(self):
        inv = self.project()
        self.assertNotIn("plugins", [n.key for n in nodes_of(inv)])
        sp = next(n for n in inv.plugins if n.key == "plugins/" + SP_ID)
        self.assertNotIn(sp, nodes_of(inv))
        self.assertEqual(sp.state, "on")
        self.assertEqual(sp.target.plugin.id, SP_ID)
        self.assertEqual(sp.actions, ("o", "O", "e"))
        self.assertIn("version", sp.note)

    def test_groups_add_up_to_line_2(self):
        """Review 4 item 6: tokens are what is in the context at the start;
        the top-level totals add up to line 2, or a note says the rest."""
        inv = self.project()
        rest = sum(n.tokens for n in inv.nodes if n.group in I.COUNTED
                   and n.tokens is not None)
        self.assertIsInstance(inv.used, int)
        if rest != inv.used:
            self.assertTrue(any("add up to" in x for x in inv.notes), inv.notes)
        else:
            self.assertFalse(any("add up to" in x for x in inv.notes))
        for _, n in I.walk(inv.nodes):    # deferred never in tokens
            if n.at_start is not None and n.kind != "group" and not n.reserved:
                self.assertEqual(n.tokens, n.at_start, n.key)

    def test_skill_overrides_shown(self):
        """Review 4 item 8: skillOverrides on bundled and other skills."""
        def state(d, key):
            inv = resolve.inventory(d, resolve.context_start(d))
            return find(inv, key).state
        self.assertEqual(state(self.server, "skills/bundled/simplify"), "off: skillOverrides")
        self.assertEqual(state(self.home, "skills/bundled/simplify"),
                         "only by /name: skillOverrides")
        self.assertEqual(state(self.server, "skills/plugin:anthropic-skills/anthropic-skills:pdf"),
                         "on, name only: skillOverrides")
        inv = resolve.inventory(self.server, resolve.context_start(self.server))
        self.assertIn("skillOverrides off ignored (plugin skill)", find(
            inv, "skills/plugin:%s/superpowers:brainstorming" % SP_ID).note)

    def test_off_plugin_skills_listed(self):
        """Review 4 (lost): a plugin off here still shows its skills, off."""
        inv = self.project()
        n = find(inv, "skills/plugin:%s/frontend-design:frontend-design" % F.FRONTEND_DESIGN
                 if hasattr(F, "FRONTEND_DESIGN") else
                 "skills/plugin:frontend-design@claude-plugins-official/"
                 "frontend-design:frontend-design")
        self.assertEqual(n.state, "off: plugin off here")
        keys = [k.key for _, k in I.walk(inv.nodes) if k.kind == "skill"]
        self.assertEqual(len(keys), len(set(keys)))      # once


    def test_system_group(self):
        inv = self.project()
        system = find(inv, "system")
        buf = find(inv, "system/Autocompact buffer")
        self.assertEqual((buf.tokens, buf.reserved, buf.state, buf.kind),
                         (33000, True, "reserved", "buffer"))
        # The buffer is listed first (largest) but not added to the total.
        self.assertIs(system.children[0], buf)
        cats = {n: t for n, t, _ in F.CTX_CATEGORIES}
        # deferred tools load only when used: not in the total
        self.assertEqual(system.tokens, cats["System prompt"] + cats["System tools"]
                         + cats["MCP server instructions"])
        self.assertEqual(system.at_start, system.tokens)   # the buffer left out
        self.assertEqual(system.when_used, cats["System tools (deferred)"])
        tools = find(inv, "system/System tools")
        self.assertEqual((tools.at_start, tools.when_used), (2356, 16023))
        hooks = find(inv, "system/" + I.INJECTIONS)
        self.assertIsNone(hooks.tokens)
        self.assertEqual(hooks.state, "not measured: hooks off")
        self.assertIn("hooks", hooks.detail)

    def test_sorted_every_level(self):
        inv = self.project()
        assert_sorted(self, inv.nodes, top=True)
        sk = find(inv, "skills")
        self.assertEqual(sk.tokens, sum(k.tokens for k in sk.children if k.tokens))

    def test_sort_nodes(self):
        N = M.Node
        kids = [N(key="a", name="a", kind="skill", group="skills", tokens=10),
                N(key="b", name="b", kind="skill", group="skills"),
                N(key="c", name="c", kind="skill", group="skills", tokens=500),
                N(key="d", name="d", kind="skill", group="skills", tokens=0)]
        top = [N(key="x", name="x", kind="group", group="skills", tokens=5, children=kids),
               N(key="attention", name=I.ATTENTION, kind="group", group="attention"),
               N(key="y", name="y", kind="group", group="hooks"),
               N(key="z", name="z", kind="group", group="mcp", tokens=9)]
        I.sort_nodes(top, top=True)
        self.assertEqual([n.key for n in top], ["attention", "z", "x", "y"])
        self.assertEqual([n.key for n in kids], ["c", "a", "d", "b"])

    def test_not_measured_says_why(self):
        for ctx, why in ((M.NOT_TRUSTED, "folder not trusted"), (M.UNKNOWN, "/context")):
            inv = self.project(ctx)
            self.assertIsNone(inv.used)
            self.assertIn(why, inv.used_why)
            self.assertIsNone(find(inv, "system/" + I.INJECTIONS).tokens)
            # Skills still listed (from the settings), without numbers.
            self.assertEqual(find(inv, "skills/plugin:%s/superpowers:brainstorming"
                                  % SP_ID).tokens, None)
            self.assertNotIn("Autocompact buffer", [n.name for n in nodes_of(inv)])

    def test_no_bare_unknown_words(self):
        for ctx in (None, M.NOT_TRUSTED, M.UNKNOWN):
            inv = self.project(ctx)
            for n in nodes_of(inv):
                for text in (n.name, n.state, n.state_short, n.note):
                    self.assertIsNone(UNK.search(text), (n.key, text))
            self.assertIsNone(UNK.search(inv.headline))

    def test_known_inputs_are_not_recomputed(self):
        states = resolve.overview(self.server, with_tokens=False).states
        exp = resolve.expected_skills(self.server)
        u = resolve.token_usage(self.server, self.ctx())
        calls = []
        for name in ("overview", "token_usage", "expected_skills", "session_diff"):
            real = getattr(resolve, name)
            self.addCleanup(setattr, resolve, name, real)
            setattr(resolve, name, lambda *a, _n=name, **k: calls.append(_n))
        inv = self.project(states=states, expected=exp, usage=u)
        self.assertEqual(calls, [])
        self.assertIs(inv.usage, u)


class SessionModeTest(InvBase):
    def test_states_and_attention(self):
        self.session_records()
        inv = self.session()
        self.assertEqual(inv.mode, "session")
        self.assertEqual(inv.session_id, F.SID_BG)
        self.assertEqual((inv.used, inv.used_when), (21005, "now"))
        att = inv.nodes[0]
        self.assertEqual((att.name, att.kind, att.group), (I.ATTENTION, "group", "attention"))
        self.assertIsNone(att.tokens)
        self.assertTrue(inv.warn)
        # Line 3 says what needs doing, in words (not "2 to check").
        self.assertTrue(inv.headline.startswith("restart needed: "), inv.headline)
        self.assertNotIn("to check", inv.headline)
        self.assertTrue(inv.headline_forms[-1].startswith("restart: "),
                        inv.headline_forms)
        # A changed CLAUDE.md is nothing to act on: not in Needs attention,
        # not in line 3.
        md = [n for n in nodes_of(inv) if n.group == "claude-md" and n.kind == "file"][0]
        self.assertEqual(md.state, "changed since the session started")
        self.assertEqual(md.attention, "")
        self.assertFalse(any(k is md for k in att.children))
        self.assertNotIn("CLAUDE.md", inv.headline)
        for k in att.children:
            self.assertTrue(k.attention)
            self.assertNotEqual(k.group, "attention")
        # A skill the session lacks / has although off here.
        added = [k for k in att.children if k.kind == "skill"
                 and k.state == "on, not loaded: restart"]
        dropped = [k for k in att.children if k.kind == "skill"
                   and "still loaded: restart" in k.state]
        self.assertTrue(added or dropped)
        for k in added + dropped:
            self.assertEqual(k.state_short, "restart")
        assert_sorted(self, inv.nodes, top=True)

    def test_session_user_skill_is_switchable(self):
        self.session_records()
        inv = self.session()
        user = find(inv, "skills/dir:skills/vercel-react-best-practices")
        self.assertIn("o", user.actions)
        self.assertIsInstance(user.target, M.Skill)
        self.assertIs(user.switch_on, True)
        self.assertEqual(user.ref.title, "vercel-react-best-practices")   # still the leaf
        self.assertNotIn("o", find(inv, "skills/bundled/simplify").actions)

    def test_loaded_skill_words(self):
        self.session_records()
        inv = self.session()
        brain = find(inv, "skills/plugin:%s/superpowers:brainstorming" % SP_ID)
        self.assertEqual(brain.state, "on, loaded")
        self.assertEqual(brain.tokens, 80)
        self.assertIsInstance(brain.ref, M.TreeNode)
        sp = next(n for n in inv.plugins if n.key == "plugins/" + SP_ID)
        self.assertEqual(sp.state, "on, loaded")

    def test_mcp_setting_and_actual(self):
        self.session_records()
        inv = self.session()
        c7 = find(inv, "mcp/context7")
        self.assertEqual((c7.state, c7.state_short), ("on, failed to start", "failed"))
        self.assertTrue(c7.attention)
        self.assertEqual(resolve.mcp_switch_name(c7.target), "plugin:context7:context7")
        self.assertIn("needs sign-in", c7.note)
        self.assertEqual(find(inv, "mcp/" + F.MCP_LOCAL).state, "on, loaded")
        self.assertEqual(find(inv, "mcp/playwright").state, "on, still connecting")
        notion = find(inv, "mcp/claude.ai Notion")   # /context has it, the session not
        self.assertEqual(notion.state, "on, not loaded: restart")
        self.assertEqual(find(inv, "mcp/newdb").state, "not approved, not compared: no record")
        self.assertEqual(find(inv, "mcp").state, "1 loaded")

    def test_off_here_but_loaded(self):
        self.session_records()
        cj = self.fx.path(".claude.json")
        with open(cj, encoding="utf-8") as f:
            data = json.load(f)
        real = os.path.realpath(self.server)
        data["projects"].setdefault(real, {})["disabledMcpServers"] = [F.MCP_LOCAL]
        with open(cj, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()
        local = find(self.session(), "mcp/" + F.MCP_LOCAL)
        self.assertEqual((local.state, local.state_short),
                         ("off here, still loaded: restart", "restart"))
        self.assertIn("drops", local.attention)
        self.assertEqual(find(self.project(), "mcp/" + F.MCP_LOCAL).state, "off here")

    def test_hook_injections_in_system(self):
        self.session_records()
        inv = self.session()
        sp = find(inv, "system/hook:SessionStart:superpowers")
        self.assertEqual(sp.name, "SessionStart hook (superpowers)")
        self.assertEqual((sp.tokens, sp.estimate, sp.state), (800, True, "in context"))
        self.assertEqual(sp.ref["chars_now"], 2400)     # after the compaction only
        self.assertEqual(sp.ref["chars_all"], 3000 + len(INJECT_SECRET) + 2400)
        # The placeholder command is named after the record whose command
        # matched the configured hook (frontend-design is off in the server
        # project, so its hook is not configured there: hookKinds names it).
        fd = find(inv, "system/hook:SessionStart:frontend-design")
        self.assertEqual((fd.tokens, fd.state), (100, "in context"))
        dump = json.dumps(I.inventory_json(inv))
        for secret in (INJECT_SECRET, EMAIL, F.HOOK_SECRET):
            self.assertNotIn(secret, dump)
        self.assertNotIn("command hook", dump)

    def test_hook_links_to_its_injection(self):
        self.session_records()
        inv = self.session()
        hooks = [n for n in find(inv, "hooks").children if n.link]
        self.assertTrue(hooks)
        for h in hooks:
            target = find(inv, h.link)
            self.assertEqual(target.kind, "injection")
            self.assertIn("System", h.note)

    def test_compacted_away(self):
        self.write_session([
            _additional("SessionStart", None, "q" * 900, self.server, 1),
            _compact(self.server, 2)])
        inv = self.session()
        n = find(inv, "system/hook:SessionStart:")
        self.assertEqual((n.name, n.tokens, n.state), ("SessionStart hook", None,
                                                       "compacted away"))
        self.assertIn("does not say which hook", n.detail)

    def test_no_injection_rows_without_records(self):
        inv = self.session()
        self.assertFalse([n for n in nodes_of(inv) if n.kind == "injection"])
        self.assertEqual(find(inv, "system/" + I.BUFFER).tokens, 33000)

    def test_no_bare_unknown_words(self):
        self.session_records()
        for inv in (self.session(), resolve.inventory(self.home, M.UNKNOWN,
                                                      self.detail(F.SID_HOME))):
            for n in nodes_of(inv):
                for text in (n.name, n.state, n.state_short, n.note):
                    self.assertIsNone(UNK.search(text), (n.key, text))
            self.assertIsNone(UNK.search(inv.headline))
            self.assertIsNone(UNK.search(inv.used_why))

    def test_home_session_hook_runs(self):
        inv = resolve.inventory(self.home, M.UNKNOWN, self.detail(F.SID_HOME))
        sp = [n for n in find(inv, "hooks").children if "superpowers" in n.name][0]
        self.assertEqual(sp.state, "on, ran %d times" % len(F.HOOK_RUNS))
        inj = find(inv, "system/hook:SessionStart:superpowers")
        self.assertEqual(inj.ref["runs"], len(F.HOOK_RUNS))
        self.assertEqual(sp.link, inj.key)
        self.assertIsNone(inv.max)
        self.assertTrue(any("limit" in x for x in inv.notes))

    def test_session_object_or_detail(self):
        d = self.detail(F.SID_BG)
        a = resolve.inventory(self.server, self.ctx(), d)
        b = resolve.inventory(self.server, self.ctx(), d.session, detail=d)
        self.assertEqual(I.inventory_json(a), I.inventory_json(b))


class RemoteModeTest(InvBase):
    def test_remote_usage(self):
        sess = {"pid": 1, "cwd": self.server, "allowed": ["mcp__claude-code-remote__a"],
                "append_bytes": 1200, "mcp": {"servers": []}}
        entry = {"tools": {"a": 300, "b": 200}, "append_tokens": 400, "deny": []}
        u = resolve.remote_token_usage(self.server, self.ctx(), sess, entry)
        inv = resolve.inventory(self.server, self.ctx(), usage=u)
        self.assertEqual(inv.mode, "remote")
        srv = find(inv, "mcp/" + remote.REMOTE_SERVER)
        self.assertEqual(srv.tokens, 500)
        self.assertEqual({k.name: k.state for k in srv.children},
                         {"a": "not pre-approved", "b": "not pre-approved"})
        prompt = find(inv, "system/" + resolve.REMOTE_PROMPT)
        self.assertEqual(prompt.tokens, 400)


class CliTest(InvBase):
    def test_text_and_json(self):
        code, out = run(["inventory", "--dir", self.server])
        self.assertEqual(code, 0)
        self.assertIn("Project", out)
        self.assertIn("MCP servers", out)
        self.assertIn("Autocompact buffer", out)
        self.assertIsNone(UNK.search(out.split("\n\n")[1]))
        # Plugins (Inventory.plugins, not a group of the tree) are listed too.
        tail = out[out.index("\nPlugins "):]
        self.assertIn("counted in other groups", tail.split("\n")[1])
        self.assertRegex(tail, r"\n  superpowers +on")
        data = run_json(["inventory", "--dir", self.server, "--json"])
        self.assertEqual(data["mode"], "project")
        self.assertEqual(data["used"], F.CTX_TOTAL)
        self.assertIn("System", [n["name"] for n in data["nodes"]])

    def test_session(self):
        self.session_records()
        data = run_json(["inventory", "--session", F.SID_BG[:8], "--json"])
        self.assertEqual((data["mode"], data["session"]), ("session", F.SID_BG))
        self.assertEqual(data["nodes"][0]["name"], I.ATTENTION)
        for item in data["nodes"][0]["children"]:
            self.assertEqual(item["children"], [])
        self.assertNotIn(EMAIL, json.dumps(data))
        code, out = run(["inventory", "--session", F.SID_BG[:8]])
        self.assertEqual(code, 0)
        self.assertIn("! ", out)
        self.assertEqual(run(["inventory", "--session", "nope"])[0], 1)


if __name__ == "__main__":
    unittest.main()
