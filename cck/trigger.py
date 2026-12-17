"""cck trigger install | remove | status: a systemd user path unit that runs
cck restart --unattended --wait --yes when Claude Code rewrites installed_plugins.json
(a plugin update), and once each time the user's systemd manager starts."""

import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import restarts, sources

NAME = "cck-restart"
MARK = "# Written by cck trigger install; cck trigger remove deletes it."
NO_SYSTEMD = ("no systemd user manager here (%s): run cck restart --unattended --yes "
              "%sby hand or from a timer of your own")
LINGER_NOTE = ("loginctl enable-linger was refused (%s), so the trigger runs only while "
               "you are logged in; an administrator can run: sudo loginctl enable-linger %s")
# Programs cck runs (claude agents --json) or a restart types into a pane: the service's
# PATH has these folders first, as the systemd manager's own PATH may lack ~/.local/bin.
PROGRAMS = ("claude", "tmux", "python3")
BASE_PATH = ("/usr/local/bin", "/usr/bin", "/bin")
# Copied into the service when set where it is installed: where Claude Code keeps its
# files, and where tmux keeps its sockets (for a remote-control moved into tmux).
KEPT_VARS = ("CLAUDE_CONFIG_DIR", "TMUX_TMPDIR", "CCK_CLAUDE_BIN")
# a unit name of one path part: --name ../x would write outside the unit folder
NAME_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*\Z")


def unit_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(sources.home(), ".config")
    return os.path.join(base, "systemd", "user")


def cck_path(argv0=None, which=shutil.which):
    """The cck to run from the unit: the command as typed (not its resolved target, so a
    ~/.local/bin/cck link outlives uv tool upgrade cck); a copy inside a tool's own
    environment (uv, pipx) only through the cck on PATH that leads to it. Run as
    python -m cck: the cck on PATH, else None (no command to put in the unit)."""
    argv0 = os.path.abspath(argv0 or sys.argv[0])
    real = os.path.realpath(argv0)
    inside = any(p in real for p in ("/uv/tools/", "/pipx/venvs/"))
    found = which("cck")
    if os.path.basename(argv0) == "__main__.py":
        return os.path.abspath(found) if found else None
    if (inside or os.path.basename(argv0) != "cck") and found \
            and os.path.realpath(found) == real:
        return os.path.abspath(found)
    return argv0


def quote(arg, dollar=True):
    """arg for a systemd unit line: specifiers (%) and variables ($; dollar=False for
    Environment=, which does not expand them) taken literally, double quotes when it
    has a space, a quote, a backslash or a semicolon."""
    arg = arg.replace("%", "%%")
    if dollar:
        arg = arg.replace("$", "$$")
    if any(c in arg for c in " \t\"'\\;"):
        arg = '"%s"' % arg.replace("\\", "\\\\").replace('"', '\\"')
    return arg


def service_path(env=None, which=shutil.which, cck=None):
    env = os.environ if env is None else env
    dirs = []
    for d in ([os.path.dirname(cck)] if cck else []) + [
            os.path.dirname(p) for p in (which(n) for n in PROGRAMS) if p]:
        if d and d not in dirs:
            dirs.append(d)
    return ":".join(dirs + [d for d in BASE_PATH if d not in dirs])


def command(only, idle_minutes, query, cck, watch=None):
    """The cck restart command of the service; watch: the file the path unit watches,
    when not installed_plugins.json (its change is the update cck restart --wait looks
    for while it runs, as systemd does not start a service that is running)."""
    argv = [cck, "restart", "--unattended", "--wait", "--yes"]
    for m in only or ():
        argv += ["--plugins-from", m]
    if idle_minutes != restarts.IDLE_MINUTES:
        argv += ["--idle-minutes", str(idle_minutes)]
    if watch:
        argv += ["--watch", watch]
    return argv + (["--"] + list(query) if query else [])


def units(name, watch, argv, env_vars, plugins_only=False):
    """{file name: text} of the path and service units (plugins_only: --plugins-from
    was given, so it restarts only for an old plugin copy)."""
    service = "\n".join([
        MARK,
        "[Unit]",
        "Description=cck: restart Claude Code sessions that "
        + ("run an old plugin copy" if plugins_only else "need it"),
        "",
        "[Service]",
        # exec: started at once (a oneshot would hold up the manager's start while it
        # waits); one at a time: a change while it runs does not start it again, and
        # cck restart --wait looks again after each change itself
        "Type=exec",
        "ExecStart=" + " ".join(quote(a) for a in argv),
        *("Environment=%s" % quote("%s=%s" % kv, dollar=False) for kv in env_vars),
        # what it starts is not its own: claude and remote-control run in tmux
        # panes, a tmux server cck starts runs in a scope of its own; leave the rest
        "KillMode=process",
        "Nice=10",
        "IOSchedulingClass=idle",
        "",
        "[Install]",
        # also once when the manager starts: updates made while it was not running
        "WantedBy=default.target",
        ""])
    path = "\n".join([
        MARK,
        "[Unit]",
        "Description=cck: watch for Claude Code plugin updates",
        "",
        "[Path]",
        # a path is taken as written (no quotes, no $), specifiers aside
        "PathChanged=" + watch.replace("%", "%%"),
        "Unit=%s.service" % name,
        "",
        "[Install]",
        "WantedBy=default.target",
        ""])
    return {name + ".service": service, name + ".path": path}


def _run(*argv):
    """(exit code, output) of a command; (None, why) when it cannot run."""
    try:
        p = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


def systemd_ok(run=_run):
    """None when systemctl --user works, else why not (systemctl missing included)."""
    code, text = run("systemctl", "--user", "show", "--property=Version")
    if code != 0:
        return ((text or "").splitlines() or ["systemctl --user failed"])[-1]
    return None


def _ours(path):
    """True: a unit cck wrote; False: someone else's; None: no such file."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.readline().rstrip("\n") == MARK
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError):
        return False


def _user():
    return os.environ.get("USER") or os.environ.get("LOGNAME") or str(os.getuid())


def linger(run=_run):
    """"yes", "no" or None (unknown) for this user."""
    code, text = run("loginctl", "show-user", _user(), "--property=Linger", "--value")
    return text if code == 0 and text in ("yes", "no") else None


def install(args, out, err, run=_run):
    name = args.name
    only = [m.strip() for v in args.plugins_from or [] for m in v.split(",") if m.strip()]
    if args.idle_minutes < 0:
        err.write("cck: --idle-minutes must be 0 or more\n")
        return 2
    watch = os.path.abspath(args.watch or sources.installed_plugins_path())
    cck = cck_path()
    if cck is None:
        err.write("cck: cannot tell which cck the unit should run: run cck trigger "
                  "install as cck (from PATH), not python -m cck\n")
        return 2
    argv = command(only, args.idle_minutes, args.query, cck,
                   watch=None if watch == os.path.abspath(sources.installed_plugins_path())
                   else watch)
    env_vars = [("PATH", service_path(cck=cck))] + [
        (k, os.environ[k]) for k in KEPT_VARS if os.environ.get(k)]
    files = units(name, watch, argv, env_vars, plugins_only=bool(only))
    d = unit_dir()
    for f, text in files.items():
        out.write("%s:\n%s\n" % (os.path.join(d, f), text))
    if not only:
        out.write("Without --plugins-from it restarts sessions for every reason cck "
                  "restart has (Claude Code updates, settings changes), not only "
                  "plugin updates.\n\n")
    theirs = [f for f in files if _ours(os.path.join(d, f)) is False]
    if theirs:
        err.write("cck: %s not written by cck: not overwritten (remove or rename it)\n"
                  % ", ".join(os.path.join(d, f) for f in theirs))
        return 1
    if args.dry_run:
        out.write("Nothing written (--dry-run).\nsystemd was not checked (--dry-run): "
                  "install stops there when there is no systemd user manager.\n")
        return 0
    why = systemd_ok(run)
    if why:
        err.write("cck: " + NO_SYSTEMD % (why, "".join("--plugins-from %s " % m
                                                        for m in only)) + "\n")
        return 1
    try:
        os.makedirs(d, exist_ok=True)
        for f, text in files.items():
            _write(os.path.join(d, f), text)
    except OSError as e:
        err.write("cck: could not write %s: %s\n" % (e.filename or d, e.strerror or e))
        return 1
    for step in (("daemon-reload",), ("enable", name + ".service"),
                 ("enable", "--now", name + ".path")):
        code, text = run("systemctl", "--user", *step)
        if code != 0:
            err.write("cck: systemctl --user %s failed: %s\nThe unit files are written; "
                      "cck trigger remove%s deletes them.\n"
                      % (" ".join(step), text, "" if name == NAME else " --name " + name))
            return 1
    out.write("Installed: %s.path watches %s and starts %s.service, which also runs once "
              "each time you log in (or the machine starts, with linger).\n"
              "It runs now only after the next plugin update; to run it now: "
              "systemctl --user start %s.service\n" % (name, watch, name, name))
    if not args.no_linger:
        if linger(run) == "yes":
            out.write("Linger is on: it also runs while you are logged out.\n")
        else:
            code, text = run("loginctl", "enable-linger", "--no-ask-password", _user())
            if code == 0:
                out.write("Linger turned on (loginctl enable-linger): it also runs while "
                          "you are logged out.\n")
            else:
                out.write(LINGER_NOTE % (text or "exit %s" % code, _user()) + "\n")
    return 0


def _write(path, text):
    """path's new text in one step: a reader sees the old file or the new one."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".cck-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def remove(args, out, err, run=_run):
    name, d = args.name, unit_dir()
    files = [os.path.join(d, name + s) for s in (".path", ".service")]
    theirs = [f for f in files if _ours(f) is False]
    if theirs:
        err.write("cck: %s not written by cck: left as is\n" % ", ".join(theirs))
        return 1
    present = [f for f in files if _ours(f)]
    if not present:
        out.write("No cck trigger named %s is installed (%s).\n" % (name, d))
        return 0
    if args.dry_run:
        out.write("Would stop, disable and delete: %s\n" % ", ".join(present))
        return 0
    why = systemd_ok(run)
    if why is None:
        run("systemctl", "--user", "disable", "--now", name + ".path", name + ".service")
    for f in present:
        try:
            os.unlink(f)
        except FileNotFoundError:
            pass
        except OSError as e:
            err.write("cck: could not delete %s: %s\n" % (f, e.strerror or e))
            return 1
    if why is None:
        run("systemctl", "--user", "daemon-reload")
    out.write("Removed %s.\n" % ", ".join(present))
    out.write("Linger is left as it is (%s); loginctl disable-linger turns it off.\n"
              % (linger(run) or "unknown"))
    return 0


def status(args, out, err, run=_run):
    name, d = args.name, unit_dir()
    why = systemd_ok(run)
    if why:
        err.write("cck: " + NO_SYSTEMD % (why, "") + "\n")
        return 1
    for suffix in (".path", ".service"):
        f = os.path.join(d, name + suffix)
        ours = _ours(f)
        what = {None: "not installed", True: "written by cck",
                False: "not written by cck"}[ours]
        en = run("systemctl", "--user", "is-enabled", name + suffix)[1] if ours else "-"
        act = run("systemctl", "--user", "is-active", name + suffix)[1] if ours else "-"
        out.write("%-22s %s, %s, %s\n" % (name + suffix, what, en or "?", act or "?"))
    out.write("linger: %s\n" % (linger(run) or "unknown"))
    if _ours(os.path.join(d, name + ".service")):
        code, text = run("journalctl", "--user", "-u", name + ".service", "-n", "15",
                         "--no-pager", "-o", "short-iso")
        if code == 0 and text:
            out.write("\nLast lines of its log (journalctl --user -u %s.service):\n%s\n"
                      % (name, text))
    return 0


def main(args, out, err=None, run=_run):
    """cck trigger install|remove|status: exit 0, 1 (no systemd user manager, a unit
    not written by cck, a systemctl step failed) or 2 (a bad option)."""
    from .cli import CleanWriter  # cli imports this module
    err = CleanWriter(err or sys.stderr)
    out = CleanWriter(out)
    if not NAME_OK.match(args.name or ""):
        err.write("cck: --name must be letters, digits, _ . : or - (a unit name)\n")
        return 2
    return {"install": install, "remove": remove, "status": status}[args.action](
        args, out, err, run=run)
