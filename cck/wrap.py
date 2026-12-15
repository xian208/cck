"""cck claude [claude options...]: run claude in this terminal so that cck can restart
it (R, A, cck restart) without tmux. cck sends SIGUSR1; this wrapper then stops its
claude (SIGINT) and runs it again with --resume, in the same terminal and folder."""

import os
import shlex
import shutil
import signal
import subprocess
import sys

from . import remote, sources

POLL = 0.2   # s between looks at the restart flag while claude runs


def real_claude():
    """Path of the claude to run (CCK_CLAUDE_BIN or claude on PATH), or None; never a
    cck (claude aliased or linked to cck claude would run itself)."""
    path = shutil.which(sources.claude_bin())
    if not path or os.path.basename(os.path.realpath(path)) == "cck":
        return None
    return path


def session_id_of(pid):
    """The conversation id claude pid is in (~/.claude/sessions/<pid>.json), or None."""
    data = sources.read_json(os.path.join(sources.claude_dir(), "sessions", "%d.json" % pid))
    sid = data.get("sessionId") if isinstance(data, dict) else None
    return sid if isinstance(sid, str) and sid else None


def main(argv, err=None):
    """Run claude with argv until it exits on its own: its exit code (or its signal
    again). On SIGUSR1 claude is stopped and run again with --resume."""
    err = err or sys.stderr
    claude = real_claude()
    if claude is None:
        err.write("cck: claude not found on PATH (or it is cck itself)\n")
        return 127
    asked = []
    signal.signal(signal.SIGUSR1, lambda *_: asked.append(True))
    # A Ctrl-C or Ctrl-\ typed in the terminal is for claude, not for this wrapper.
    # Handlers, not SIG_IGN, so claude starts with the default.
    for sig in (signal.SIGINT, signal.SIGQUIT):
        signal.signal(sig, lambda *_: None)
    env = dict(os.environ, **{remote.WRAPPER_ENV: str(os.getpid())})
    args, cwd = [claude] + list(argv), None
    while True:
        try:
            child = subprocess.Popen(args, cwd=cwd, env=env)
        except OSError as e:
            err.write("cck: cannot run %s: %s\n" % (args[0], e.strerror))
            return 127
        again = _wait(child, asked)
        if again is None:
            return _exit_code(child.returncode)
        args, cwd = again
        err.write("cck: restarting claude: %s\n" % " ".join(shlex.quote(a) for a in args))
        err.flush()


def _wait(child, asked):
    """Wait for child to exit. When cck asks (asked fills) while it runs, stop it and
    return (argv, cwd) to run next; None when it exits on its own (or cannot be
    resumed: then it is left running)."""
    nxt = None
    while True:
        try:
            child.wait(timeout=POLL)
            return nxt
        except subprocess.TimeoutExpired:
            pass
        if asked and nxt is None:
            del asked[:]
            r = remote.resume_command(child.pid, session_id_of(child.pid))
            if isinstance(r, str):
                sys.stderr.write("cck: cannot restart claude: %s\n" % r)
                continue
            nxt = r
            try:
                child.send_signal(signal.SIGINT)
            except OSError:
                pass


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

