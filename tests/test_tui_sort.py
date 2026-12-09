"""Plugin order: by name everywhere; s sorts by name, most used, most tokens."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fixtures as F  # noqa: E402
from helpers import Base, goto, run, select_item, st  # noqa: E402
from cck import resolve, sources, tui  # noqa: E402
from cck import model as M  # noqa: E402


class SortStatesTest(unittest.TestCase):
    def test_orders(self):
        a = st(name="alpha", count=1, tokens=500)
        b = st(name="Beta", count=30, tokens=M.NA)
        c = st(name="gamma", count=M.UNKNOWN, tokens=2000)
        names = lambda xs: [x.plugin.name for x in xs]   # noqa: E731
        self.assertEqual(names(tui.sort_states([c, b, a], "name")), ["alpha", "Beta", "gamma"])
        self.assertEqual(names(tui.sort_states([a, b, c], "used")), ["Beta", "alpha", "gamma"])
        self.assertEqual(names(tui.sort_states([a, b, c], "tokens")),
                         ["gamma", "alpha", "Beta"])

    def test_header_marks_the_column(self):
        self.assertIn("plugin▲", tui.plugin_header(80, sort="name"))
        self.assertIn("used▼", tui.plugin_header(80, sort="used"))
        self.assertIn("tok▼", tui.plugin_header(80, sort="tokens"))
        self.assertIn("tok▼", tui.plugin_header(40, sort="tokens"))
        for sort in tui.SORTS:
            for w in (40, 53, 80):
                self.assertEqual(tui.dwidth(tui.plugin_header(w, sort=sort)), w)


class SortAppTest(Base):
    def plugin_names(self, app):
        return [r["state"].plugin.name for r in app.right_rows(80) if r["kind"] == "plugin"]

    def test_overview_is_by_name(self):
        names = [x.plugin.name.lower() for x in resolve.overview(self.server).states]
        self.assertEqual(names, sorted(names))
        _, text = run(["overview", "--dir", self.server])
        cli = [ln[5:].split()[0] for ln in text.splitlines() if ln[:2] == " ["]
        self.assertEqual(cli, [x.plugin.name for x in resolve.overview(self.server).states])

    def test_s_and_S_in_the_drill_down(self):
        # s: next column (name, state, tokens, note), S: the other way;
        # remembered per kind of table, in ~/.cache/cck/tui.json.
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        app.handle_key("tab")
        app.render(30, 120)
        self.assertEqual(app.sorts["inventory"], ("tokens", True))
        app.handle_key("s")
        self.assertEqual(app.sorts["inventory"], ("note", False))
        self.assertIn("sorted by note, a to z", app.status)
        app.handle_key("s")
        self.assertEqual(app.sorts["inventory"], ("name", False))
        names = [r["node"] for r in app.right_rows(120) if r["kind"] == "node"]
        rest = [n for n in names if n.group != "attention"]
        self.assertEqual([tui.natural_key(tui.inv_label(n)) for n in rest],
                         sorted(tui.natural_key(tui.inv_label(n)) for n in rest))
        head = app.render(30, 120)[4]
        self.assertIn("name\u25b2", head)
        app.handle_key("S")
        self.assertEqual(app.sorts["inventory"], ("name", True))
        self.assertIn("name\u25bc", app.render(30, 120)[4])
        self.assertEqual(sources.ui_prefs()["sorts"]["inventory"], ["name", "desc"])
        self.assertEqual(tui.App(self.home).sorts["inventory"], ("name", True))
        # the other kinds keep their own
        self.assertEqual(tui.App(self.home).sorts["disk"], ("size", True))
        self.changed()

    def test_s_in_disk_usage_is_remembered(self):
        app = tui.App(self.home)
        select_item(app, "tool", lambda it: it["tool"] == "disk")
        self.assertEqual(app.disk_sort, "size")
        app.handle_key("s")
        self.assertEqual(app.disk_sort, "kind")
        self.assertEqual(tui.App(self.home).disk_sort, "kind")      # remembered
        for _ in range(3):
            app.handle_key("s")
        self.assertEqual(app.disk_sort, "size")
        self.changed()

    def test_old_disk_sort_still_counts(self):
        sources.save_ui_prefs({"disk_sort": "name", "sort": "tokens"})
        self.assertEqual(tui.App(self.home).sorts["disk"], ("item", False))
        sources.save_ui_prefs({"sorts": {"disk": ["bogus", "asc"], "turns": ["name", "x"],
                                         "unused": ["uses", "asc"]}})
        sorts = tui.App(self.home).sorts
        self.assertEqual(sorts["disk"], ("size", True))
        self.assertEqual(sorts["turns"], ("name", False))
        self.assertEqual(sorts["unused"], ("uses", False))
        self.changed()

    def test_selection_kept_after_resort(self):
        # The wrong-row fix: re-sorting never makes o / O / x act on
        # another row.
        app = tui.App(self.home)
        select_item(app, "project", lambda it: it["project"].path == self.server)
        goto(app, "Plugins", "superpowers", width=80)
        app.handle_key("enter")
        rows = app.right_rows(80)
        app.right_sel = max(i for i, r in enumerate(rows) if r["sel"])
        want = app.selected_row()["key"]
        for key in "sSsSssss":
            app.handle_key(key)
            app.render(30, 80)
            self.assertEqual(app.selected_row()["key"], want, key)
            self.assertFalse(app._sel_lost)
        self.changed()


def node(name, state="", tokens=None, note="", group="skills", kind="skill", **kw):
    return M.Node(key="%s/%s" % (group, name), name=name, kind=kind, group=group,
                  state=state, tokens=tokens, note=note, **kw)


class TableSortTest(unittest.TestCase):
    def test_natural_key(self):
        k = tui.natural_key
        self.assertLess(k("2.4k"), k("82.9k"))
        self.assertLess(k("turn 9"), k("turn 10"))
        self.assertEqual(k("Alpha"), k("alpha"))
        self.assertIsNone(k(""))
        self.assertIsNone(k(None))

    def nodes(self):
        return [node("item 10", "on", 2400, "x"), node("Item 9", "off", 82900, ""),
                node("alpha", "", None, "b"), node("beta", "loaded", 500, "a",
                                                   estimate=True)]

    def test_inventory_every_column_both_ways(self):
        want = {
            ("name", False): ["alpha", "beta", "Item 9", "item 10"],
            ("name", True): ["item 10", "Item 9", "beta", "alpha"],
            ("state", False): ["beta", "Item 9", "item 10", "alpha"],
            ("state", True): ["item 10", "Item 9", "beta", "alpha"],
            ("tokens", False): ["beta", "item 10", "Item 9", "alpha"],
            ("tokens", True): ["Item 9", "item 10", "beta", "alpha"],
            ("note", False): ["beta", "alpha", "item 10", "Item 9"],
            ("note", True): ["item 10", "alpha", "beta", "Item 9"],
        }
        for order, names in want.items():
            got = tui.sort_level(self.nodes(), "inventory", order)
            self.assertEqual([n.name for n in got], names, order)

    def test_unknown_last_both_ways(self):
        ns = [node("a", tokens=None), node("b", tokens=5), node("c", tokens=None),
              node("d", tokens=7)]
        for desc in (False, True):
            got = [n.name for n in tui.sort_level(ns, "inventory", ("tokens", desc))]
            self.assertEqual(got[2:], ["a", "c"])

    def test_needs_attention_pinned(self):
        att = node("Needs attention", tokens=None, group="attention", kind="group")
        ns = self.nodes() + [att]
        for col, _ in tui.SORT_COLUMNS["inventory"]:
            for desc in (False, True):
                got = tui.sort_level(ns, "inventory", (col, desc), top=True)
                self.assertIs(got[0], att, (col, desc))
                inner = tui.sort_level(ns, "inventory", (col, desc))
                self.assertIsNot(inner[0], att) if col == "tokens" else None

    def test_turns_every_column(self):
        ts = [node("1 10:00 Read", "+30k", 30000, "Read", group="conversation",
                   kind="turn", ref={"change": None}),
              node("2 10:01 Bash", "+11k", 41000, "", group="conversation", kind="turn",
                   ref={"change": 11000}),
              node("  10:02 compacted", "-51k", 9000, "from 60k to 9k",
                   group="conversation", kind="compact",
                   ref={"compact": {"pre": 60000, "post": 9000}}),
              node("3 10:03 Grep", "+1.2k", 10200, "Grep", group="conversation",
                   kind="turn", ref={"change": 1200})]
        names = lambda o: [n.name[:2] for n in tui.sort_level(ts, "turns", o)]  # noqa
        self.assertEqual(names(("name", False)), ["1 ", "2 ", "  ", "3 "])
        self.assertEqual(names(("name", True)), ["3 ", "  ", "2 ", "1 "])
        self.assertEqual(names(("state", True)), ["2 ", "3 ", "  ", "1 "])
        self.assertEqual(names(("state", False)), ["  ", "3 ", "2 ", "1 "])
        self.assertEqual(names(("tokens", True)), ["2 ", "1 ", "3 ", "  "])
        self.assertEqual(names(("tokens", False)), ["  ", "3 ", "1 ", "2 "])
        self.assertEqual(names(("note", False)), ["  ", "3 ", "1 ", "2 "])
        self.assertEqual(names(("note", True)), ["1 ", "3 ", "  ", "2 "])

    def test_results_keep_live_first(self):
        def res(name, tok, turn, live):
            return node(name, "turn %d" % turn + ("" if live else ", compacted away"), tok,
                        "%d characters" % (tok * 3), group="conversation", kind="result",
                        state_short="" if live else "compacted",
                        ref={"chars": tok * 3, "turn": turn})
        rs = [res("Read a", 900, 10, True), res("Bash", 50, 2, True),
              res("Read b", 3000, 9, False), res("Grep", 10, 1, False)]
        for col, _ in tui.SORT_COLUMNS["results"]:
            for desc in (False, True):
                got = tui.sort_level(rs, "results", (col, desc))
                self.assertEqual({n.name for n in got[:2]}, {"Read a", "Bash"}, col)
        got = [n.name for n in tui.sort_level(rs, "results", ("state", False))]
        self.assertEqual(got, ["Bash", "Read a", "Grep", "Read b"])   # turn 2 before 10
        got = [n.name for n in tui.sort_level(rs, "results", ("note", True))]
        self.assertEqual(got, ["Read a", "Bash", "Read b", "Grep"])
        got = [n.name for n in tui.sort_level(rs, "results", ("name", False))]
        self.assertEqual(got, ["Bash", "Read a", "Grep", "Read b"])

    def test_disk_every_column(self):
        from cck import disk
        its = [disk.DiskItem(id="a", kind="version", label="Claude Code 2.1.9", path="/a"),
               disk.DiskItem(id="b", kind="project", label="~/x", path="/b",
                             why_not="used by a session"),
               disk.DiskItem(id="c", kind="other", label="Claude Code 2.1.10", path="/c")]
        sizes = {"a": 300, "b": M.UNKNOWN, "c": 2000}
        ids = lambda o: [i.id for i in tui.sort_disk(its, sizes, o)]  # noqa
        self.assertEqual(ids(("size", True)), ["c", "a", "b"])
        self.assertEqual(ids(("size", False)), ["a", "c", "b"])
        self.assertEqual(ids(("kind", False)), ["c", "b", "a"])
        self.assertEqual(ids(("kind", True)), ["a", "b", "c"])
        self.assertEqual(ids(("item", False)), ["a", "c", "b"])   # 2.1.9 before 2.1.10
        self.assertEqual(ids(("item", True)), ["b", "c", "a"])
        self.assertEqual(ids(("note", False)), ["b", "a", "c"])   # no note last
        self.assertEqual(ids(("note", True)), ["b", "a", "c"])
        # a narrow pane shows (and sorts by) the short kinds: other, proj, ver
        narrow = [i.id for i in tui.sort_disk(its, sizes, ("kind", False), 40)]
        self.assertEqual(narrow, ["c", "b", "a"])
        its.append(disk.DiskItem(id="d", kind="plugin-cache", label="x 1.0", path="/d"))
        sizes["d"] = 1
        self.assertEqual([i.id for i in tui.sort_disk(its, sizes, ("kind", False), 40)][0],
                         "d")      # cache
        self.assertEqual([i.id for i in tui.sort_disk(its, sizes, ("kind", False))][1],
                         "d")      # other, plugin cache

    def test_unused_every_column(self):
        a = st(name="alpha", mark="G", src="user", version="1.10.0", count=0, tokens=500)
        b = st(name="Beta", mark="P", src="project", version="1.9.0", count=0,
               tokens=M.UNKNOWN)
        c = st(name="gamma", mark="G", src="local", version=M.UNKNOWN, count=0,
               tokens=2400)
        names = lambda o: [x.plugin.name for x in tui.sort_plugins([a, b, c], o)]  # noqa
        self.assertEqual(names(("tok", True)), ["gamma", "alpha", "Beta"])
        self.assertEqual(names(("tok", False)), ["alpha", "gamma", "Beta"])
        self.assertEqual(names(("plugin", False)), ["alpha", "Beta", "gamma"])
        self.assertEqual(names(("plugin", True)), ["gamma", "Beta", "alpha"])
        self.assertEqual(names(("ver", False)), ["Beta", "alpha", "gamma"])
        self.assertEqual(names(("ver", True)), ["alpha", "Beta", "gamma"])
        self.assertEqual(names(("state", False)), ["alpha", "gamma", "Beta"])
        self.assertEqual(names(("state", True)), ["Beta", "alpha", "gamma"])
        self.assertEqual(names(("source", False)), ["gamma", "Beta", "alpha"])
        self.assertEqual(names(("source", True)), ["alpha", "Beta", "gamma"])
        for col in ("uses", "latest"):
            for desc in (False, True):
                self.assertEqual(len(names((col, desc))), 3)

    def test_header_marks(self):
        lay = tui.inv_layout(80, self.nodes())
        for col, _ in tui.SORT_COLUMNS["inventory"]:
            for desc in (False, True):
                head = tui.inv_header(lay, 80, (col, desc))
                self.assertEqual(tui.dwidth(head), 80)
                mark = "\u25bc" if desc else "\u25b2"
                if col != "note" or lay["note"]:
                    self.assertEqual(head.count(mark), 1, (col, head))
        self.assertIn("turn\u25b2", tui.inv_header(lay, 80, ("name", False), "turns"))
        self.assertIn("\u25bctokens", tui.inv_header(lay, 80, ("tokens", True)))
        for w in (40, 80, 120):
            for col, _ in tui.SORT_COLUMNS["disk"]:
                head = tui.disk_header(w, col, True)
                self.assertEqual(tui.dwidth(head), w)
                self.assertIn("\u25bc", head)
            for col, _ in tui.SORT_COLUMNS["unused"]:
                head = tui.plugin_header(w, order=(col, False))
                self.assertEqual(tui.dwidth(head), w)
        self.assertIn("plugin\u25b2", tui.plugin_header(80, order=("plugin", False)))
        self.assertIn("source\u25bc", tui.plugin_header(80, order=("source", True)))
        self.assertIn("src\u25bc", tui.plugin_header(40, order=("source", True)))


if __name__ == "__main__":
    unittest.main()
