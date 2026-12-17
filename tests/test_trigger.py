"""cck trigger install|remove|status: systemd user units that run cck restart --unattended
--wait --yes after a plugin update. systemctl and loginctl are never run: every command
goes through a fake run."""
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cck import cli, restarts, trigger

CCK = "/home/u/my bin/cck"


class Fake:
    """A stand-in for trigger._run: answers by the command's first words."""

    def __init__(self, linger="no", enable_linger=0, systemd=0, fail=None):
        self.calls, self.linger, self.enable_linger = [], linger, enable_linger
        self.systemd, self.fail = systemd, fail

    def __call__(self, *argv):
        self.calls.append(argv)
        if argv[:3] == ("systemctl", "--user", "show"):
            return (0, "Version=257") if self.systemd == 0 else self.systemd
        if argv[:2] == ("systemctl", "--user"):
            if self.fail and argv[2:] == self.fail:
                return 1, "Failed to enable unit: boom"
            return 0, ""
        if argv[:2] == ("loginctl", "show-user"):
            return (0, self.linger) if self.linger else (1, "no such user")
        if argv[:2] == ("loginctl", "enable-linger"):
            return (0, "") if self.enable_linger == 0 else (1, "Access denied")
        if argv[0] == "journalctl":
            return 0, "line 1\nline 2"
        raise AssertionError("unexpected command %r" % (argv,))

    def ran(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == prefix]


class TriggerTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = os.path.join(tmp, "config")
        self.home = os.path.join(tmp, "home")
        os.makedirs(self.home)
        self.enterContext(mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": self.config, "HOME": self.home, "USER": "u",
            "TMUX_TMPDIR": "/run/t", "CCK_CLAUDE_BIN": "/opt/c$x/claude"}))
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        self.enterContext(mock.patch.object(trigger, "cck_path", return_value=CCK))
        self.dir = os.path.join(self.config, "systemd", "user")
        self.watch = os.path.join(tmp, "plugins", "installed_plugins.json")

    def cmd(self, *argv, run=None):
        run = run or Fake()
        out, err = io.StringIO(), io.StringIO()
        args = cli.build_parser().parse_args(["trigger", *argv])
        code = trigger.main(args, out, err, run=run)
        return code, out.getvalue(), err.getvalue(), run

    def unit(self, suffix, name=trigger.NAME):
        with open(os.path.join(self.dir, name + suffix)) as f:
            return f.read()

    def files(self):
        return sorted(os.listdir(self.dir)) if os.path.isdir(self.dir) else []

    # units

    def test_units_text(self):
        argv = [CCK, "restart", "--unattended", "--wait", "--yes", "--", "50%", "a$b",
                'say "hi"', "back\\slash"]
        u = trigger.units("cck-restart", "/w/my %h/installed_plugins.json", argv,
                          [("PATH", "/a b:/c"), ("X", "1$2%3")])
        service, path = u["cck-restart.service"], u["cck-restart.path"]
        for text in (service, path):
            self.assertEqual(text.splitlines()[0], trigger.MARK)
        lines = service.splitlines()
        self.assertIn('ExecStart="/home/u/my bin/cck" restart --unattended --wait --yes -- '
                      '50%% a$$b "say \\"hi\\"" "back\\\\slash"', lines)
        # Environment= does not expand $: kept single
        self.assertIn('Environment="PATH=/a b:/c"', lines)
        self.assertIn("Environment=X=1$2%%3", lines)
        for want in ("Type=exec", "KillMode=process", "WantedBy=default.target"):
            self.assertIn(want, lines)
        plines = path.splitlines()
        self.assertIn("PathChanged=/w/my %%h/installed_plugins.json", plines)
        self.assertIn("Unit=cck-restart.service", plines)
        self.assertIn("WantedBy=default.target", plines)

    def test_quote(self):
        self.assertEqual(trigger.quote("plain"), "plain")
        self.assertEqual(trigger.quote("a;b"), '"a;b"')
        self.assertEqual(trigger.quote("it's"), '"it\'s"')
        self.assertEqual(trigger.quote("$H%", dollar=False), "$H%%")

    def test_command(self):
        self.assertEqual(trigger.command(None, restarts.IDLE_MINUTES, [], "/b/cck"),
                         ["/b/cck", "restart", "--unattended", "--wait", "--yes"])
        self.assertEqual(trigger.command(["m", "n"], 0, ["--x", "y"], "/b/cck")[5:],
                         ["--plugins-from", "m", "--plugins-from", "n", "--idle-minutes",
                          "0", "--", "--x", "y"])
        self.assertEqual(trigger.command(None, 0, ["q"], "/b/cck", watch="/w f")[5:],
                         ["--idle-minutes", "0", "--watch", "/w f", "--", "q"])

    def test_install_writes_units_and_enables(self):
        code, out, err, run = self.cmd("install", "--plugins-from", "my-market,other",
                                       "--idle-minutes", "30", "--watch", self.watch,
                                       "--", "my", "proj")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.files(), ["cck-restart.path", "cck-restart.service"])
        service = self.unit(".service")
        self.assertIn('ExecStart="/home/u/my bin/cck" restart --unattended --wait --yes '
                      '--plugins-from my-market --plugins-from other --idle-minutes 30 '
                      '--watch %s -- my proj\n' % self.watch, service)
        self.assertIn("Environment=TMUX_TMPDIR=/run/t\n", service)
        self.assertIn("Environment=CCK_CLAUDE_BIN=/opt/c$x/claude\n", service)
        self.assertRegex(service, r'\nEnvironment="?PATH=/home/u/my bin:')
        self.assertIn("PathChanged=%s\n" % self.watch, self.unit(".path"))
        self.assertEqual(run.ran("systemctl", "--user")[1:], [
            ("systemctl", "--user", "daemon-reload"),
            ("systemctl", "--user", "enable", "cck-restart.service"),
            ("systemctl", "--user", "enable", "--now", "cck-restart.path")])
        self.assertEqual(run.ran("loginctl", "enable-linger"),
                         [("loginctl", "enable-linger", "--no-ask-password", "u")])
        self.assertIn("Linger turned on", out)
        self.assertNotIn("Without --plugins-from", out)
        self.assertEqual([f for f in os.listdir(self.dir) if f.startswith(".")], [])
        for f in self.files():   # as an editor would write them
            self.assertEqual(os.stat(os.path.join(self.dir, f)).st_mode & 0o777, 0o644)

    def test_default_watch_and_name(self):
        code, _, _, _ = self.cmd("install")
        self.assertEqual(code, 0)
        self.assertIn("PathChanged=%s\n" % os.path.join(
            self.home, ".claude", "plugins", "installed_plugins.json"), self.unit(".path"))

    def test_without_plugins_from_says_what_it_restarts_for(self):
        _, out, _, _ = self.cmd("install", "--dry-run", "--watch", self.watch)
        self.assertIn("Without --plugins-from it restarts sessions for every reason", out)

    def test_dry_run_writes_nothing(self):
        code, out, err, run = self.cmd("install", "--dry-run", "--plugins-from", "m",
                                       "--watch", self.watch)
        self.assertEqual(code, 0, err)
        self.assertIn("Nothing written (--dry-run).", out)
        self.assertIn(trigger.MARK, out)   # the units are shown
        self.assertFalse(os.path.exists(self.config))
        self.assertEqual(run.calls, [])
        self.assertIn("systemd was not checked (--dry-run)", out)

    def test_dry_run_without_systemd_shows_the_units(self):
        for answer in ((None, "[Errno 2] No such file or directory: 'systemctl'"),
                       (1, "Failed to connect to bus: No medium found")):
            code, out, err, run = self.cmd("install", "--dry-run", "--watch", self.watch,
                                           run=Fake(systemd=answer))
            self.assertEqual(code, 0, err)
            self.assertIn(trigger.MARK, out)
            self.assertIn("Nothing written (--dry-run)", out)
            self.assertEqual(run.calls, [])
            self.assertFalse(os.path.exists(self.config))

    def test_watch_given_to_restart(self):
        default = os.path.join(self.home, ".claude", "plugins", "installed_plugins.json")
        _, out, _, _ = self.cmd("install", "--dry-run", "--watch", self.watch)
        self.assertIn(" --yes --watch %s\n" % self.watch, out)
        self.assertIn("PathChanged=%s\n" % self.watch, out)
        for argv in ((), ("--watch", default)):
            _, out, _, _ = self.cmd("install", "--dry-run", *argv)
            self.assertNotIn("--watch", out.split("PathChanged")[0], argv)

    def test_description_says_old_plugin_copy_only_with_plugins_from(self):
        _, out, _, _ = self.cmd("install", "--dry-run", "--watch", self.watch)
        self.assertIn("Description=cck: restart Claude Code sessions that need it\n", out)
        self.assertNotIn("old plugin copy", out)
        _, out, _, _ = self.cmd("install", "--dry-run", "--plugins-from", "m", "--watch",
                                self.watch)
        self.assertIn("run an old plugin copy", out)

    def test_bad_options(self):
        for argv in (("install", "--idle-minutes", "-1"), ("install", "--name", "../x"),
                     ("remove", "--name", "a/b"), ("status", "--name", ".hidden"),
                     ("install", "--name", "")):
            code, _, err, run = self.cmd(*argv)
            self.assertIn("cck: ", err)
            self.assertEqual(code, 2, argv)
            self.assertEqual(run.calls, [], argv)
        self.assertFalse(os.path.exists(self.config))
        for name in ("x_1.a-b:c", "9lives"):
            self.assertEqual(self.cmd("install", "--name", name)[0], 0, name)

    def test_python_m_cck_without_cck_on_path(self):
        with mock.patch.object(trigger, "cck_path", return_value=None):
            code, _, err, run = self.cmd("install")
        self.assertEqual((code, run.calls), (2, []))
        self.assertIn("not python -m cck", err)

    def test_output_cleaned(self):
        code, out, err, _ = self.cmd("install", "--dry-run", "--watch",
                                     self.watch + "\x1b]0;x\x07", "--", "a\x1b[2Jb")
        self.assertEqual(code, 0, err)
        self.assertIn("a [2Jb", out)
        self.assertNotIn("\x1b", out + err)
        self.assertNotIn("\x07", out + err)

    # someone else's units

    def write_theirs(self, suffix=".service", text="[Service]\nExecStart=/bin/mine\n"):
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, trigger.NAME + suffix), "w") as f:
            f.write(text)

    def test_does_not_overwrite_a_unit_it_did_not_write(self):
        for suffix in (".service", ".path"):
            self.write_theirs(suffix)
            for argv in (("install",), ("install", "--dry-run")):
                code, _, err, run = self.cmd(*argv)
                self.assertEqual(code, 1, (suffix, argv))
                self.assertIn("not written by cck: not overwritten", err)
                self.assertEqual(run.calls, [])
            self.assertEqual(self.unit(suffix), "[Service]\nExecStart=/bin/mine\n")
            os.unlink(os.path.join(self.dir, trigger.NAME + suffix))
        # the mark not on the first line is not the mark
        self.write_theirs(text="# x\n" + trigger.MARK + "\n")
        self.assertEqual(self.cmd("install")[0], 1)

    def test_overwrites_its_own(self):
        self.assertEqual(self.cmd("install", "--watch", self.watch)[0], 0)
        self.assertEqual(self.cmd("install", "--plugins-from", "m", "--watch", self.watch)[0], 0)
        self.assertIn("--plugins-from m", self.unit(".service"))

    def test_remove_leaves_a_unit_it_did_not_write(self):
        self.assertEqual(self.cmd("install", "--watch", self.watch)[0], 0)
        self.write_theirs(".service")
        code, _, err, run = self.cmd("remove")
        self.assertEqual(code, 1)
        self.assertIn("not written by cck: left as is", err)
        self.assertEqual(self.files(), ["cck-restart.path", "cck-restart.service"])
        self.assertEqual(run.calls, [])

    # remove

    def test_remove(self):
        self.assertEqual(self.cmd("install", "--watch", self.watch)[0], 0)
        code, out, err, run = self.cmd("remove", run=Fake(linger="yes"))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.files(), [])
        self.assertIn(("systemctl", "--user", "disable", "--now", "cck-restart.path",
                       "cck-restart.service"), run.calls)
        self.assertEqual(run.calls[-2:-1], [("systemctl", "--user", "daemon-reload")])
        self.assertIn("Linger is left as it is (yes)", out)
        self.assertEqual([c for c in run.calls if c[0] == "loginctl" and c[1] != "show-user"],
                         [])

    def test_remove_dry_run_and_nothing_installed(self):
        code, out, _, run = self.cmd("remove")
        self.assertEqual(code, 0)
        self.assertIn("No cck trigger named cck-restart is installed", out)
        self.assertEqual(run.calls, [])
        self.assertEqual(self.cmd("install", "--watch", self.watch)[0], 0)
        code, out, _, run = self.cmd("remove", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Would stop, disable and delete", out)
        self.assertEqual(run.calls, [])
        self.assertEqual(len(self.files()), 2)

    def test_remove_without_systemd_still_deletes_its_files(self):
        self.assertEqual(self.cmd("install", "--watch", self.watch)[0], 0)
        code, _, _, run = self.cmd("remove", run=Fake(systemd=(None, "No such file")))
        self.assertEqual(code, 0)
        self.assertEqual(self.files(), [])
        self.assertEqual(run.ran("systemctl", "--user", "disable"), [])

    # linger

    def test_linger_already_on(self):
        code, out, _, run = self.cmd("install", "--watch", self.watch, run=Fake(linger="yes"))
        self.assertEqual(code, 0)
        self.assertEqual(run.ran("loginctl", "enable-linger"), [])
        self.assertIn("Linger is on", out)

    def test_linger_refused(self):
        for linger in ("no", None):   # off, or show-user cannot tell
            code, out, _, run = self.cmd("install", "--watch", self.watch,
                                         run=Fake(linger=linger, enable_linger=1))
            self.assertEqual(code, 0)
            self.assertEqual(len(run.ran("loginctl", "enable-linger")), 1)
            self.assertIn("loginctl enable-linger was refused (Access denied)", out)
            self.assertIn("sudo loginctl enable-linger u", out)

    def test_linger_unclear_answer(self):
        for answer in ((0, ""), (0, "maybe"), (1, "yes")):
            self.assertIsNone(trigger.linger(lambda *a, answer=answer: answer), answer)
        self.assertEqual(trigger.linger(lambda *a: (0, "yes")), "yes")

    def test_no_linger(self):
        code, _, _, run = self.cmd("install", "--no-linger", "--watch", self.watch)
        self.assertEqual(code, 0)
        self.assertEqual([c for c in run.calls if c[0] == "loginctl"], [])

    # no systemd

    def test_no_systemd(self):
        for answer in ((None, "[Errno 2] No such file or directory: 'systemctl'"),
                       (1, "Failed to connect to bus: No medium found")):
            code, _, err, run = self.cmd("install", "--plugins-from", "m", "--watch",
                                         self.watch, run=Fake(systemd=answer))
            self.assertEqual(code, 1, answer)
            self.assertIn("no systemd user manager here (%s)" % answer[1], err)
            self.assertIn("run cck restart --unattended --yes --plugins-from m by hand", err)
            self.assertFalse(os.path.exists(self.config))
            self.assertEqual(len(run.calls), 1)
            code, _, err, _ = self.cmd("status", run=Fake(systemd=answer))
            self.assertEqual(code, 1)
            self.assertIn("by hand", err)

    def test_systemctl_step_fails(self):
        run = Fake(fail=("enable", "cck-restart.service"))
        code, _, err, run = self.cmd("install", "--watch", self.watch, run=run)
        self.assertEqual(code, 1)
        self.assertIn("systemctl --user enable cck-restart.service failed: Failed to enable",
                      err)
        self.assertIn("cck trigger remove deletes them", err)
        self.assertEqual(run.ran("systemctl", "--user", "enable", "--now"), [])
        self.assertEqual(run.ran("loginctl"), [])
        code, _, err, _ = self.cmd("install", "--name", "x", "--watch", self.watch,
                                   run=Fake(fail=("daemon-reload",)))
        self.assertIn("cck trigger remove --name x deletes them", err)

    def test_unit_folder_cannot_be_written(self):
        os.makedirs(self.config)
        open(os.path.join(self.config, "systemd"), "w").close()   # a file, not a folder
        code, _, err, run = self.cmd("install", "--watch", self.watch)
        self.assertEqual(code, 1)
        self.assertIn("cck: could not write", err)
        self.assertEqual(run.ran("systemctl", "--user", "daemon-reload"), [])

    # status

    def test_status(self):
        code, out, _, run = self.cmd("status")
        self.assertEqual(code, 0)
        self.assertIn("cck-restart.path       not installed, -, -", out)
        self.assertIn("linger: no", out)
        self.assertEqual(run.ran("journalctl"), [])
        self.assertEqual(self.cmd("install", "--watch", self.watch)[0], 0)
        code, out, _, run = self.cmd("status")
        self.assertIn("cck-restart.service    written by cck", out)
        self.assertIn("Last lines of its log", out)
        self.assertIn("line 2", out)


class RunTest(unittest.TestCase):
    """trigger._run with real programs (not systemctl): what a missing one gives, so a
    missing systemctl stops install instead of passing."""

    def test_run(self):
        self.assertEqual(trigger._run("sh", "-c", "echo out; echo err >&2; exit 3"),
                         (3, "out\nerr"))
        code, text = trigger._run("/nonexistent/systemctl", "--user")
        self.assertIsNone(code)
        self.assertIn("No such file", text)
        self.assertEqual(trigger.systemd_ok(
            lambda *a: trigger._run("/nonexistent/systemctl", *a[1:])),
            "[Errno 2] No such file or directory: '/nonexistent/systemctl'")


class CckPathTest(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(self.enterContext(tempfile.TemporaryDirectory()))

    def link(self, path, target):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(target, path)
        return path

    def exe(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()
        return path

    def test_uv_tool_link_kept(self):
        venv = self.exe(os.path.join(self.d, "share", "uv", "tools", "cck", "bin", "cck"))
        link = self.link(os.path.join(self.d, "bin", "cck"), venv)
        # typed as the link, or run through the venv path itself
        self.assertEqual(trigger.cck_path(link, which=lambda n: link), link)
        self.assertEqual(trigger.cck_path(venv, which=lambda n: link), link)
        # no cck on PATH leads to it: the venv path is all there is
        self.assertEqual(trigger.cck_path(venv, which=lambda n: None), venv)

    def test_pipx_link_kept(self):
        venv = self.exe(os.path.join(self.d, "pipx", "venvs", "cck", "bin", "cck"))
        link = self.link(os.path.join(self.d, "bin", "cck"), venv)
        self.assertEqual(trigger.cck_path(venv, which=lambda n: link), link)

    def test_checkout_bin_kept(self):
        mine = self.exe(os.path.join(self.d, "code", "cck", "bin", "cck"))
        other = self.exe(os.path.join(self.d, "bin", "cck"))
        self.assertEqual(trigger.cck_path(mine, which=lambda n: other), mine)
        self.assertEqual(trigger.cck_path(mine, which=lambda n: None), mine)

    def test_typed_checkout_kept_over_a_link_to_it(self):
        mine = self.exe(os.path.join(self.d, "code", "cck", "bin", "cck"))
        link = self.link(os.path.join(self.d, "bin", "cck"), mine)
        self.assertEqual(trigger.cck_path(mine, which=lambda n: link), mine)

    def test_default_is_the_command_typed(self):
        mine = self.exe(os.path.join(self.d, "code", "cck", "bin", "cck"))
        with mock.patch.object(sys, "argv", [mine, "trigger", "install"]):
            self.assertEqual(trigger.cck_path(which=lambda n: None), mine)

    def test_python_m_cck(self):
        main = self.exe(os.path.join(self.d, "code", "cck", "cck", "__main__.py"))
        other = self.exe(os.path.join(self.d, "bin", "cck"))
        self.assertEqual(trigger.cck_path(main, which=lambda n: other), other)
        self.assertIsNone(trigger.cck_path(main, which=lambda n: None))


class CliTest(unittest.TestCase):
    def test_wired(self):
        self.assertIs(cli.COMMANDS["trigger"], trigger.main)
        a = cli.build_parser().parse_args(["trigger", "install"])
        self.assertEqual((a.name, a.idle_minutes, a.plugins_from, a.watch, a.no_linger,
                          a.dry_run, a.query),
                         (trigger.NAME, restarts.IDLE_MINUTES, None, None, False, False, []))


if __name__ == "__main__":
    unittest.main()
