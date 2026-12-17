"""Shared test helpers: CLI runners, the fake-HOME test base class and a
fixture-driven stand-in for cck.sources. The fake HOME itself is built by
tests/fixtures.py."""

import datetime
import glob
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

# Fixture sessions name tmux panes such as %0 that may exist on this machine:
# t (go to pane) and R must never reach the real tmux server, so tmux looks
# for its socket in an empty folder of its own.
os.environ.pop("TMUX", None)
os.environ["TMUX_TMPDIR"] = tempfile.mkdtemp(prefix="cck-test-tmux-")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F

from cck import cli, remote, resolve, sources
from cck import model as M

NOT_FOUND = "No installed plugin, skill file, command file or bundled skill named"
# Time of the fixture transcripts' skill listings.
LISTING_AT = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc).timestamp()
LK_SKILLS = F.PLUGIN_SKILLS[F.LEARNING_KIT]


def run(argv):
    out = io.StringIO()
    code = cli.main(argv, out=out)
    return code, out.getvalue()


def run_json(argv):
    return json.loads(run(argv)[1])


def select_item(app, kind, match):
    """Select the first left-pane item of this kind that match() accepts."""
    app.left_sel = [i for i, it in enumerate(app.items) if it["kind"] == kind
                    and match(it)][0]


def goto(app, *names, width=120):
    """In the right pane's drill-down: from the top level, go into each
    of names[:-1] and select the row names[-1] (node names; a group
    without its count). Returns the selected row."""
    app.focus = "right"
    app.query = ""
    app.inv_path()[:] = []
    for i, name in enumerate(names):
        rows = app.right_rows(width)
        found = [j for j, r in enumerate(rows) if r["kind"] == "node"
                 and (r["node"].name == name or r["node"].key == name)]
        if not found:
            raise AssertionError("no row %r in %r" % (name, [
                r["node"].name for r in rows if r["kind"] == "node"]))
        app.right_sel = found[0]
        if i < len(names) - 1:
            app.handle_key("enter")
    return app.selected_row(width)


def goto_node(app, match, *names, width=120):
    """goto names (a level), then select the first row there whose node
    match() accepts."""
    if names:
        goto(app, *names, width=width)
        app.handle_key("enter")
    rows = app.right_rows(width)
    found = [j for j, r in enumerate(rows) if r["kind"] == "node" and match(r["node"])]
    if not found:
        raise AssertionError("no matching row in %r" % [
            r["node"].name for r in rows if r["kind"] == "node"])
    app.right_sel = found[0]
    return app.selected_row(width)


def goto_plugin(app, pid, width=120):
    """Select plugin pid's row in the right pane: its owner row under
    Skills (the Plugins group is gone; Switches lists every plugin)."""
    return goto_node(app, lambda n: getattr(n.target, "plugin", None) is not None
                     and n.target.plugin.id == pid, "Skills", width=width)


def goto_name(app, name, width=120):
    """Select the first node named name anywhere in the right pane's tree
    (outside Needs attention): its level is shown, the row selected."""
    inv = app.inventory()[0]
    if inv is None:
        raise AssertionError("no inventory: %r" % (app.inventory(),))

    def find(nodes, parents):
        for n in nodes:
            if n.group == "attention" and n.kind == "group":
                continue
            if n.name == name:
                return parents
            got = find(n.children, parents + [n.key])
            if got is not None:
                return got
        return None
    path = find(inv.nodes, [])
    if path is None:
        raise AssertionError("no node %r" % name)
    app.focus = "right"
    app.query = ""
    app.inv_path()[:] = path
    rows = app.right_rows(width)
    app.right_sel = next(j for j, r in enumerate(rows) if r["kind"] == "node"
                         and r["node"].name == name)
    return app.selected_row(width)


def each_row(app, width=120):
    """Select every row of every level of the right pane's drill-down in
    turn (the Needs attention group's items once, at their own level);
    yields (path, row) with the row selected."""
    inv = app.inventory()[0]
    if inv is None:
        raise AssertionError("no inventory: %r" % (app.inventory(),))
    app.focus = "right"
    app.query = ""

    def levels(nodes, path):
        yield path
        for n in nodes:
            if n.group == "attention" and n.kind == "group":
                yield path + [n.key]
            elif n.children:
                yield from levels(n.children, path + [n.key])
    for path in list(levels(inv.nodes, [])):
        app.inv_path()[:] = path
        rows = app.right_rows(width)
        for i, r in enumerate(rows):
            if r["sel"]:
                app.right_sel = i
                app.right_top = 0
                yield path, r
    app.inv_path()[:] = []


def node_rows(app, width=120):
    """The node rows of the level shown."""
    return [r for r in app.right_rows(width) if r["kind"] == "node"]


def explained(app):
    """The text of the explain overlay of the selected row."""
    app.handle_key("e")
    text = " ".join(app.overlay[1])
    app.overlay = None
    return text


def st(name="superpowers", mark="G", src="user", version="7.0.2", count=48, tokens=2100):
    """A hand-made PluginState for render tests."""
    p = M.Plugin(id=name + "@m", name=name, marketplace="m", version=version)
    return M.PluginState(plugin=p, mark=mark, src=src, usage=M.Usage(count=count),
                         tokens=tokens, skills=[], effective=True)


class Base(unittest.TestCase):
    """Real cck modules against a fresh fake HOME. Fails if a test leaves
    HOME changed; a test that changes it on purpose calls changed()."""

    def setUp(self):
        sources.reset_memo()
        self.fx = self.enterContext(F.fake_env())
        self.addCleanup(sources.reset_memo)
        self.home = self.fx.home
        self.server = self.fx.projects["server"]
        self.runner = self.fx.projects["runner"]
        self.exe = self.fx.path(".local", "share", "claude", "versions", F.CC_VERSION)
        self.lk = self.fx.path(".claude", "plugins", "synced", F.SYNC_ID, "learning-kit")
        self.before = self.fx.snapshot()
        # never the real tmux: an empty input box unless a test says otherwise
        self.box = self.enterContext(mock.patch.object(
            remote, "input_box", return_value=remote.BOX_EMPTY))

    def tearDown(self):
        self.assertEqual(self.before, self.fx.snapshot())   # read-only

    def changed(self):
        """Call after the test itself changed the fake HOME."""
        sources.reset_memo()
        self.before = self.fx.snapshot()

    def add_to_exe(self, data):
        with open(self.exe, "ab") as f:
            f.write(data)

    def write_settings(self, path, **keys):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.update(keys)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def edit_data(self, fn):
        """Change the fake claude's canned outputs (outside HOME)."""
        with open(self.fx.data_path, encoding="utf-8") as f:
            d = json.load(f)
        fn(d)
        with open(self.fx.data_path, "w", encoding="utf-8") as f:
            json.dump(d, f)

    def detail(self, sid):
        for d in resolve.session_details():
            if d.session.session_id == sid:
                return d
        self.fail("session %s not found" % sid)

    def count_scans(self):
        """Record the names of every executable scan from now on."""
        calls = []
        real = sources._scan_pairs

        def wrapped(exe, pairs):
            calls.append(sorted(n for n, _ in pairs))
            return real(exe, pairs)
        sources._scan_pairs = wrapped
        self.addCleanup(setattr, sources, "_scan_pairs", real)
        return calls

    def installed_at(self, plugin_dir, t):
        """Set the install time of an account-synced plugin."""
        for p in (plugin_dir + ".meta.json", os.path.join(plugin_dir, "skills")):
            os.utime(p, (t, t))
        self.changed()

    def drop_learning_kit(self, installed_at=None):
        """The server session's only listing lacks learning-kit's skills;
        optionally learning-kit was installed at that time."""
        loaded = [n for n in F.LOADED[F.SID_BG] if n not in LK_SKILLS]
        F._write_jsonl(self.fx.transcript(self.server, F.SID_BG), [
            F._skill_listing(loaded, True, self.server, F.SID_BG, 1)])
        if installed_at is not None:
            self.installed_at(self.lk, installed_at)
        self.changed()


# ------------------------------------------------------------------ fake sources

def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


class FakeSources:
    """Minimal stand-in for cck.sources, driven by the fixture tree."""

    def __init__(self, fx):
        self.fx = fx
        with open(fx.data_path, encoding="utf-8") as f:
            self.data = json.load(f)
        self.plugin_list_result = None      # set to M.UNKNOWN to simulate failure
        self.agents_result = None
        self.loaded_override = {}           # sid -> list | UNKNOWN
        self.broken_layers = set()          # layer names to report as UNKNOWN

    def home(self):
        return self.fx.home

    def read_settings_layers(self, d):
        home = os.path.realpath(d) == os.path.realpath(self.fx.home)
        paths = {M.LAYER_USER: self.fx.path(".claude", "settings.json"),
                 M.LAYER_PROJECT: os.path.join(d, ".claude", "settings.json"),
                 M.LAYER_LOCAL: os.path.join(d, ".claude", "settings.local.json")}
        out = {}
        for name, path in paths.items():
            data = M.UNKNOWN if name in self.broken_layers else _read(path)
            ok = isinstance(data, dict)
            out[name] = M.SettingsLayer(
                layer=name, path=path, exists=os.path.exists(path), data=data,
                enabled_plugins=dict(data.get("enabledPlugins", {})) if ok else
                (M.UNKNOWN if data is M.UNKNOWN else {}),
                skill_overrides=dict(data.get("skillOverrides", {})) if ok else
                (M.UNKNOWN if data is M.UNKNOWN else {}),
                same_as_user=(name == M.LAYER_PROJECT and home))
        return out

    def plugin_list(self, cwd=None):
        if self.plugin_list_result is not None:
            return self.plugin_list_result
        out = []
        for d in self.data["plugin_list"]:
            name, _, mkt = d["id"].partition("@")
            out.append(M.Plugin(
                id=d["id"], name=name, marketplace=mkt,
                version=M.UNKNOWN if d["version"] == "unknown" else d["version"],
                scope=d["scope"], install_path=d.get("installPath"),
                enabled=d["enabled"], builtin=mkt == "builtin",
                synced=d["scope"] == "synced", description=d.get("summary", ""),
                shadowed_by=sources._shadowed_by(d),
                account_source=sources.account_source(d.get("installPath")),
                mcp_servers=list(d.get("mcpServers", {}))))
        return out

    def plugin_details(self, name, version=None, builtin=None):
        text = self.data["details"].get(name)
        if text is None:
            return M.UNKNOWN
        m = re.search(r"Always-on:\s+~([\d,]+) tok", text)
        return M.PluginDetails(name=name, version=version,
                               always_on_tokens=int(m.group(1).replace(",", "")))

    def agents(self):
        return self.agents_result if self.agents_result is not None else self.data["agents"]

    def own_pids(self, now=None):
        return set()   # the fake runs no claude command

    def session_files(self):
        out = {}
        for p in glob.glob(self.fx.path(".claude", "sessions", "*.json")):
            d = _read(p)
            out[d["sessionId"]] = d
        return out

    def usage(self):
        cj = _read(self.fx.path(".claude.json"))
        return {"plugins": {k: M.Usage(v["usageCount"], v["lastUsedAt"])
                            for k, v in cj["pluginUsage"].items()},
                "skills": {k: M.Usage(v["usageCount"], v["lastUsedAt"])
                           for k, v in cj["skillUsage"].items()}}

    # Pure file readers: use the real implementations against the fake HOME.
    def __getattr__(self, name):
        if name in ("marketplaces", "installed_records", "plugin_json_version",
                    "plugin_source_version", "code_dirs", "tilde",
                    "listing_descriptions", "listing_aliases", "last_full_listing_time", "last_record_time",
                    "cleared_from", "disabled_mcp_servers",
                    "transcript_version", "claude_executable",
                    "bundled_evidence", "bundled_evidence_pairs", "bundled_elsewhere",
                    "latest_transcript",
                    "project_skills", "user_commands", "project_commands",
                    "dir_transcripts", "newest_transcripts", "current_version",
                    "version_older", "transcript_project_dir", "versions_dir",
                    "scoped_installs", "last_plugin_reload", "invoked_skills", "transcript_titles",
                    "plugin_agents", "loaded_agents", "user_agents", "project_agents",
                    "iso_time", "_is_int", "_int", "plugin_marks"):
            return getattr(sources, name)
        raise AttributeError(name)

    def prefetch_plugin_details(self, requests):
        pass

    def plugin_skills(self, install_path, plugin_name):
        if not install_path or not os.path.isdir(install_path):
            return M.UNKNOWN
        sk = os.path.join(install_path, "skills")
        names = sorted(os.listdir(sk)) if os.path.isdir(sk) else []
        return [M.Skill(name="%s:%s" % (plugin_name, n), short=n,
                        description=F.DESCRIPTIONS.get(n, ""), source="plugin",
                        plugin_id=None, path=os.path.join(sk, n, "SKILL.md"))
                for n in names]

    def user_skills(self):
        return [M.Skill(name=n, short=n, description=F.DESCRIPTIONS[n],
                        source=M.LAYER_SKILLS) for n in F.USER_SKILLS]

    def synced_skills(self):
        return [M.Skill(name=n, short=n.split(":")[1],
                        description=F.DESCRIPTIONS[n.split(":")[1]],
                        source=M.LAYER_ACCOUNT) for n in F.SYNCED_SKILLS]

    def transcript_path(self, cwd, sid):
        p = self.fx.transcript(cwd, sid)
        return p if os.path.exists(p) else None

    def loaded_skills(self, path):
        sid = os.path.basename(path)[:-len(".jsonl")]
        if sid in self.loaded_override:
            return self.loaded_override[sid]
        return list(F.LOADED[sid]) if sid in F.LOADED else M.UNKNOWN

    def mcp_status(self, path):
        sid = os.path.basename(path)[:-len(".jsonl")]
        m = F.MCP.get(sid)
        return M.McpStatus(m["pending"], m["failed"]) if m else M.UNKNOWN


class ResolveTestBase(unittest.TestCase):
    """cck.resolve unit tests: resolve.sources is replaced by FakeSources,
    which serves fixture-shaped data."""

    def setUp(self):
        self.fx = F.build()
        self.addCleanup(self.fx.cleanup)
        self.before = self.fx.snapshot()
        self.fake = FakeSources(self.fx)
        saved = resolve.sources
        resolve.sources = self.fake
        self.addCleanup(setattr, resolve, "sources", saved)
        self.enterContext(self.fx.patched())

    def tearDown(self):
        self.assertEqual(self.before, self.fx.snapshot())

    def proj(self, key):
        return self.fx.projects[key]

    def states(self, key):
        return {st.plugin.id: st for st in resolve.plugin_states(self.proj(key))}
