"""Account-synced skills: who made each one (source), when claude.ai last
updated it, rows ordered uploaded by you, Anthropic, Anthropic example; a
skill uploaded by you that is older than its repository checked out here."""

import datetime
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F
from helpers import Base, goto, run, run_json, select_item

from cck import inventory as I
from cck import resolve, sources, tui

OWNER = "skills/plugin:anthropic-skills"
OWN_AT = "2026-11-23T12:00:16.126185Z"


def local_day(iso):
    return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone() \
        .strftime("%Y-%m-%d")


def git(repo, *args, when=None):
    env = dict(os.environ, GIT_AUTHOR_DATE=when or "", GIT_COMMITTER_DATE=when or "")
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false"] + list(args), check=True, env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class SyncedBase(Base):
    def add_synced(self, name, description, source, own=False, updated=OWN_AT):
        """One more account-synced skill: its SKILL.md and manifest entry."""
        d = self.fx.path(".claude", "skills", "synced", F.SYNC_ID)
        F._skill_md(os.path.join(d, name), name, description)
        path = os.path.join(d, "manifest.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        entry = {"skillId": "skill_" + name, "name": name, "description": description,
                 "source": source, "updatedAt": updated}
        if own:
            entry.update(isOwn=True, backingPluginId="plugin_" + name)
        data["skills"].append(entry)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.changed()

    def repo(self, name, slug, commits_after=2):
        """A git checkout ~/code/<name> whose remote is slug, with commits_after
        commits after OWN_AT (and one before)."""
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        repo = self.fx.path("code", name)
        os.makedirs(repo)
        F._write_json(self.fx.path(".config", "cck", "config.json"), {"code_dirs": ["~/code"]})
        git(repo, "init", "-q")
        git(repo, "remote", "add", "origin", "git@github.com:%s.git" % slug)
        for i, when in enumerate(["2026-11-01T10:00:00Z"] + [
                "2026-11-%02dT10:00:00Z" % (24 + k) for k in range(commits_after)]):
            with open(os.path.join(repo, "f.txt"), "w", encoding="utf-8") as f:
                f.write(str(i))
            git(repo, "add", "f.txt")
            git(repo, "commit", "-q", "-m", "c%d" % i, when=when)
        self.changed()
        return repo

    def synced_rows(self):
        inv = resolve.inventory(self.server, resolve.context_start(self.server))
        owner = next(n for _, n in I.walk(inv.nodes) if n.key == OWNER)
        return inv, owner


class SourceAndOrderTest(SyncedBase):
    def test_manifest_read(self):
        m = sources.synced_manifest()
        self.assertEqual(m["pdf"]["source"], "anthropic")
        self.assertFalse(m["pdf"]["own"])
        self.assertEqual(m["docs"]["updated"], F.SYNCED_SOURCES["docs"][1])
        self.assertTrue(m["docs"]["path"].endswith(os.path.join("docs", "SKILL.md")))

    def test_order_words_and_updated(self):
        self.add_synced("zz-mine", "My own skill.", "plugin", own=True)
        self.add_synced("aa-partner", "A partner's skill.", "partner")
        _, owner = self.synced_rows()
        self.assertEqual([n.name for n in owner.children],
                         ["zz-mine", "pdf", "docs", "aa-partner"])
        self.assertEqual([(n.source, n.source_short) for n in owner.children], [
            ("uploaded by you", "you"), ("Anthropic", "Anthropic"),
            ("Anthropic example", "example"), ("partner", "partner")])
        self.assertEqual(owner.children[1].updated, local_day(F.SYNCED_SOURCES["pdf"][1]))
        self.assertEqual(owner.children[0].facts[0],
                         "uploaded by you to claude.ai, synced to this machine; updated %s"
                         % local_day(OWN_AT))

    def test_rows_wide_and_narrow(self):
        self.add_synced("zz-mine", "My own skill.", "plugin", own=True)
        inv, _ = self.synced_rows()
        day = local_day(F.SYNCED_SOURCES["pdf"][1])[5:]
        for w in (80, 100, 120):
            rows, lay = tui.inv_rows(inv, ["skills", OWNER], w)
            texts = [r["text"] for r in rows if r["kind"] == "node"]
            self.assertTrue(all(tui.dwidth(t) == w for t in texts))
            self.assertRegex(texts[0], r"^ .  zz-mine +uploaded by you +\d\d-\d\d ")
            self.assertRegex(texts[1], r"^ .  pdf +Anthropic +%s " % day)
            self.assertIn("Anthropic example", texts[2])
            # the columns line up: each row's source starts in one column
            self.assertEqual(len({t.index(w) for t, w in zip(texts, (
                "uploaded", "Anthropic", "Anthropic example"))}), 1)
            head = tui.inv_header(lay, w, lay["sort"][1])
            self.assertIn("source▲", head)   # the default order of this folder
            self.assertIn("updated", head)
        # narrow: the updated column goes first, then the source gets short;
        # the names are not cut
        rows, lay = tui.inv_rows(inv, ["skills", OWNER], 36)
        texts = [r["text"] for r in rows if r["kind"] == "node"]
        self.assertEqual((lay["upd"], lay["src_short"]), (0, True))
        self.assertRegex(texts[0], r"^ .  zz-mine +you +")
        self.assertRegex(texts[2], r"^ .  docs +example +")
        self.assertNotIn(day, texts[1])
        self.assertNotIn("…", "".join(texts))
        rows, lay = tui.inv_rows(inv, ["skills", OWNER], 44)   # source in full, no date
        self.assertEqual((lay["upd"], lay["src_short"]), (0, False))

    def test_s_sorts_this_folder_only(self):
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        app.render(30, 120)
        goto(app, "Skills", "anthropic-skills", "pdf", width=app._layout(30, 120)[1])
        app.handle_key("s")   # the next column after source: updated, newest first
        self.assertEqual(app.table_sort("inventory"), ("updated", True))
        self.assertIn("sorted by updated, newest first", app.status)
        rows = app.right_rows(app._layout(30, 120)[1])
        self.assertEqual([r["node"].name for r in rows if r["kind"] == "node"],
                         ["pdf", "docs"])
        self.assertEqual(app.sorts["inventory"], tui.SORT_DEFAULT["inventory"])
        self.assertNotIn("sorts", sources.ui_prefs())   # not remembered


class OlderThanTest(SyncedBase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(sources.CODE_DIRS_ENV, None)

    def test_no_code_dirs_no_note(self):
        self.add_synced("my-style", "My style (someone/my-style).", "plugin", own=True)
        self.repo("my-style", "someone/my-style")
        os.unlink(self.fx.path(".config", "cck", "config.json"))
        self.changed()
        _, owner = self.synced_rows()
        self.assertEqual(owner.children[0].note_warn, "")

    def test_older_than_its_repository(self):
        self.add_synced("my-style", "My style (someone/my-style).", "plugin", own=True)
        repo = self.repo("my-style", "someone/my-style")
        _, owner = self.synced_rows()
        n = owner.children[0]
        self.assertEqual(n.note_warn, "older than ~/code/my-style (2 commits since)")
        self.assertEqual(n.note, "My style (someone/my-style).")
        self.assertIn("upload it again on claude.ai", n.warn)
        text, warn = tui.inv_note(n, 60)
        self.assertTrue(text.startswith(n.note_warn))
        self.assertEqual(warn, len(n.note_warn))
        self.assertEqual(tui.inv_note(n, 24), ("older: 2 commits since", 22))
        # memoized by HEAD: git runs again only after a commit
        with mock.patch.object(subprocess, "run", side_effect=AssertionError):
            self.assertEqual(sources.commits_since(repo, OWN_AT), 2)
        sources.reset_memo()
        with mock.patch.object(subprocess, "run", side_effect=OSError("no git")):
            self.assertEqual(self.synced_rows()[1].children[0].note_warn, "")
        # the JSON and the text of cck inventory say it too
        data = run_json(["inventory", "--dir", self.server, "--json"])
        node = next(x for x in self._walk(data["nodes"]) if x["key"].endswith(":my-style"))
        self.assertEqual((node["source"], node["updated"], node["older"]), (
            "uploaded by you", local_day(OWN_AT), n.note_warn))
        out = run(["inventory", "--dir", self.server])[1]
        self.assertIn("uploaded by you, updated %s; older than ~/code/my-style"
                      % local_day(OWN_AT), out)

    def _walk(self, nodes):
        for x in nodes:
            yield x
            yield from self._walk(x["children"])

    def test_explain_says_where_it_comes_from_and_how_to_update(self):
        self.add_synced("my-style", "My style (someone/my-style).", "plugin", own=True)
        self.repo("my-style", "someone/my-style")
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        app.render(30, 120)
        goto(app, "Skills", "anthropic-skills", "my-style", width=app._layout(30, 120)[1])
        app.handle_key("e")
        text = " ".join(" ".join(app.overlay[1]).split())
        self.assertIn("Source: uploaded by you to claude.ai, synced to this machine; "
                      "updated %s." % local_day(OWN_AT), text)
        self.assertIn("! Older than ~/code/my-style (2 commits since)", text)
        self.assertIn("upload the skill again on claude.ai", text)

    def test_nothing_when_not_older_or_not_yours(self):
        # no commits after the update; a repository named only in the body of
        # another skill; not uploaded by you
        self.add_synced("my-style", "My style (someone/my-style).", "plugin", own=True)
        self.add_synced("other", "Uses someone/my-style.", "anthropic-example")
        self.repo("my-style", "someone/my-style", commits_after=0)
        _, owner = self.synced_rows()
        self.assertEqual([n.note_warn for n in owner.children], ["", "", "", ""])

    def test_remote_must_match(self):
        self.add_synced("my-style", "My style (someone/my-style).", "plugin", own=True)
        self.repo("my-style", "elsewhere/my-style")
        self.assertEqual(self.synced_rows()[1].children[0].note_warn, "")
        self.assertIsNone(sources.repo_checkout("someone/my-style"))
        self.assertEqual(sources.repo_checkout("see elsewhere/my-style.", only="my-style"),
                         ("elsewhere/my-style", self.fx.path("code", "my-style")))


if __name__ == "__main__":
    unittest.main()
