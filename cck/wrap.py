"""cck claude [claude options...]: run claude in this terminal so that cck can restart
it (R, A, cck restart) without tmux. cck writes the command to run next (the one its
question showed) to a private file and sends SIGUSR1; this wrapper then stops its
claude (SIGINT, again every 1.5 s) and runs that command in the same terminal.
Anything but an interactive session (remote-control, -p, a subcommand, --help) runs
claude directly: there is nothing to resume."""

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

from . import remote, sources

POLL = 0.2       # s between looks at the child and the restart flag
PRESS_EVERY = 1.5   # s between SIGINTs while claude still runs
GIVE_UP = 12.0   # s after cck asked: then the restart is dropped (cck waits 15 s)
DIRECT = ("-p", "--print", "-h", "--help", "-v", "--version")


def real_claude():
    """Path of the claude to run (CCK_CLAUDE_BIN or claude on PATH), or None; never a
    cck (claude aliased or linked to cck claude would run itself)."""
    path = shutil.which(sources.claude_bin())
    if not path or os.path.basename(os.path.realpath(path)) == "cck":
        return None
    return path


def claude_commands():
    """claude's subcommands (from claude --help), or None when it cannot be read."""
    text = sources.run_claude(["--help"], timeout=20)
    if not isinstance(text, str) or "Commands:" not in text:
        return None
    names = set()
    for line in text.split("Commands:", 1)[1].splitlines():
        m = re.match(r"^  (\S+)", line)
        if m:
            names.update(m.group(1).split("|"))
    return names


def interactive(argv, err):
    """Does claude argv start an interactive session (one cck can resume)?"""
    if any(a in DIRECT for a in argv):
        return False
    if argv and not argv[0].startswith("-"):   # a prompt, or a subcommand
        cmds = claude_commands()
        if cmds is None:
            err.write("cck: claude --help could not be read, so cck cannot tell a prompt "
                      "from a subcommand: claude runs without cck claude\n")
            return False
        return argv[0] not in cmds
    return True


def main(argv, err=None):
    """Run claude with argv until it exits on its own: its exit code (or its signal
    again). On SIGUSR1 claude is stopped and the command cck asked for runs."""
    err = err or sys.stderr
    if remote.wrapped_by_itself(os.environ.get(remote.WRAPPER_ENV)):
        err.write("cck: claude runs cck claude again (CCK_CLAUDE_BIN or a claude script "
                  "that calls cck claude); run the real claude\n")
        return 127
    claude = real_claude()
    if claude is None:
        err.write("cck: claude not found on PATH (or it is cck itself)\n")
        return 127
    argv = list(argv)
    if not interactive(argv, err):
        os.execv(claude, [claude] + argv)
    asked, current = [], []
    signal.signal(signal.SIGUSR1, lambda *_: asked.append(True))
    # A Ctrl-C or Ctrl-\ typed in the terminal is for claude, not for this wrapper.
    # Handlers, not SIG_IGN, so claude starts with the default.
    for sig in (signal.SIGINT, signal.SIGQUIT):
        signal.signal(sig, lambda *_: None)
    # SIGTERM or SIGHUP to the wrapper alone: pass it on, then end as claude does.
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda n, _: [_send(c, n) for c in current[-1:]])
    env = dict(os.environ, **{remote.WRAPPER_ENV: str(os.getpid())})
    remote.take_wrap_request(os.getpid())   # one left by a cck that died: not for us
    args, cwd = [claude] + argv, None
    while True:
        del asked[:]
        try:
            child = subprocess.Popen(args, cwd=cwd, env=env)
        except OSError as e:
            err.write("cck: cannot run %s: %s\n" % (args[0], e.strerror))
            return 127
        current[:] = [child.pid]
        again = _wait(child, asked, err)
        if again is None:
            return _exit_code(child.returncode)
        args, cwd = again
        err.write("cck: restarting claude: %s\n" % " ".join(shlex.quote(a) for a in args))
        err.flush()


def _send(pid, sig):
    try:
        os.kill(pid, sig)
    except OSError:
        pass


def _wait(child, asked, err):
    """Wait for child to exit (child.returncode set). When cck asks while it runs,
    SIGINT it until it exits and return (argv, cwd) to run next; None when it exits
    on its own, or has not stopped GIVE_UP seconds after the first SIGINT."""
    nxt, since, last = None, 0.0, None
    while True:
        try:
            pid, st = os.waitpid(child.pid, os.WNOHANG | os.WUNTRACED)
        except ChildProcessError:
            child.returncode = 1
            return None
        if pid and os.WIFSTOPPED(st):
            # claude stopped itself (Ctrl-Z): stop too, so the shell gets the terminal
            # back; at fg go on together
            os.kill(os.getpid(), signal.SIGSTOP)
            _send(child.pid, signal.SIGCONT)
            continue
        if pid:
            child.returncode = -os.WTERMSIG(st) if os.WIFSIGNALED(st) \
                else os.WEXITSTATUS(st)
            return nxt
        now = time.monotonic()
        if asked:
            del asked[:]
            if nxt is None:
                req = remote.take_wrap_request(os.getpid(), child.pid)
                if isinstance(req, str):
                    err.write("\ncck: not restarted: %s\n" % req)
                elif req:
                    # cck's 15 s run from when it wrote the request, so these do too
                    nxt, last = req[:2], None
                    since = now - max(0.0, time.time() - req[2])
        if nxt and now - since > GIVE_UP:
            err.write("\ncck: claude did not stop; restart cancelled\n")
            nxt = None
        elif nxt and (last is None or now - last >= PRESS_EVERY):
            _send(child.pid, signal.SIGINT)
            last = now
        time.sleep(POLL)


def _exit_code(rc):
    """claude's exit code; when a signal ended it, the same signal on this process (so
    the shell sees what it would without the wrapper)."""
    if rc is not None and rc < 0:
        signal.signal(-rc, signal.SIG_DFL)
        os.kill(os.getpid(), -rc)
        return 128 - rc
    return rc if rc is not None else 1


if __name__ == "__main__":   # pragma: no cover
    sys.exit(main(sys.argv[1:]))
