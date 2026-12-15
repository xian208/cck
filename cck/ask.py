"""The y/N question of the subcommands that change something (restart, skill, mcp)."""

import sys

NOT_A_TERMINAL = "not a terminal: add --yes to %s without asking"


def confirm(prompt, yes, what, err=None, inp=None):
    """True to go ahead: yes (--yes), or the user typed y at prompt; False: no, or
    stdin is not a terminal (the reason, NOT_A_TERMINAL % what, written to err).
    The caller exits 2 when it returns False because of the terminal: see is_terminal."""
    if yes:
        return True
    err = err or sys.stderr
    inp = inp or sys.stdin
    if not is_terminal(inp):
        err.write("cck: " + NOT_A_TERMINAL % what + "\n")
        return False
    err.write(prompt + " [y/N] ")
    err.flush()
    try:
        answer = inp.readline()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def is_terminal(inp=None):
    inp = inp or sys.stdin
    try:
        return inp.isatty()
    except (AttributeError, ValueError):
        return False
