"""Take the README screenshot again: python3 tools/screenshot/shoot.py

Runs the real cck on the tests' made-up home folder (tests/fixtures.py), in a
tmux server of its own, and saves docs/screenshot.png. Nothing of this
machine's Claude Code data is read. Needs tmux and a Chromium.
"""
import glob
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import fixtures

COLS, ROWS = 130, 24
KEYS = sys.argv[2:] or ["g", "j", "j"]      # a project
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "screenshot.png")
BASIC = ["#45475a", "#f38ba8", "#a6e3a1", "#f9e2af", "#89b4fa", "#f5c2e7", "#94e2d5",
         "#bac2de", "#585b70", "#f38ba8", "#a6e3a1", "#f9e2af", "#89b4fa", "#f5c2e7",
         "#94e2d5", "#a6adc8"]


def browser():
    """$CHROME, a Chromium on PATH, or the newest one playwright downloaded."""
    found = [os.environ.get("CHROME")] + [
        shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome")] + sorted(
        glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/*/chrome")),
        reverse=True)
    exe = next((x for x in found if x), None)
    return exe or sys.exit("no Chromium found: set CHROME to one")


def color(n):
    if n < 16:
        return BASIC[n]
    if n >= 232:
        return "#" + "%02x" % (8 + 10 * (n - 232)) * 3
    n -= 16
    return "#%02x%02x%02x" % tuple(
        0 if v == 0 else 55 + 40 * v for v in (n // 36, n // 6 % 6, n % 6))


def to_html(text):
    """tmux capture-pane -e output as spans."""
    fg = bg = None
    bold = dim = rev = False
    out = []
    for part in re.split(r"(\x1b\[[0-9;]*m)", text):
        m = re.match(r"\x1b\[([0-9;]*)m$", part)
        if not m:
            part = re.sub(r"\x1b[()][A-Z0-9]|[\x0e\x0f]", "", part)
            a, b = fg or "#cdd6f4", bg
            if rev:
                a, b = b or "#1e1e2e", a
            out.append('<span style="color:%s;%s%s%s">%s</span>' % (
                a, "background:%s;" % b if b else "", "font-weight:bold;" if bold else "",
                "opacity:.6;" if dim else "", html.escape(part)))
            continue
        c = [int(x or 0) for x in m.group(1).split(";")]
        while c:
            n = c.pop(0)
            if n == 0:
                fg = bg = None
                bold = dim = rev = False
            elif n in (38, 48) and c[:1] == [5]:
                fg, bg = (color(c[1]), bg) if n == 38 else (fg, color(c[1]))
                c = c[2:]
            elif n in (1, 2, 7):
                bold, dim, rev = bold or n == 1, dim or n == 2, rev or n == 7
            elif n == 22:
                bold = dim = False
            elif n == 27:
                rev = False
            elif 30 <= n <= 37 or 90 <= n <= 97:
                fg = color(n - 30 if n < 40 else n - 82)
            elif 40 <= n <= 47:
                bg = color(n - 40)
            elif n == 39:
                fg = None
            elif n == 49:
                bg = None
    return "".join(out)


def main():
    fx = fixtures.build()
    env = dict(os.environ, HOME=fx.home, CCK_CLAUDE_BIN=fx.claude_bin, TMUX_TMPDIR=fx.root,
               TERM="xterm-256color", LC_ALL="C.UTF-8")
    for k in ("TMUX", "NO_COLOR"):
        env.pop(k, None)

    def tmux(*args):
        return subprocess.run(("tmux", "-f", "/dev/null") + args, env=env, check=True,
                              capture_output=True, text=True).stdout

    try:
        tmux("new-session", "-d", "-x", str(COLS), "-y", str(ROWS), "-c", fx.projects["server"],
             "env", "TERM=tmux-256color", sys.executable, os.path.join(ROOT, "bin", "cck"))
        time.sleep(8)        # the fake claude answers at once; background counts need a moment
        for k in KEYS:
            tmux("send-keys", k)
            time.sleep(1.5)
        time.sleep(4)
        shot = tmux("capture-pane", "-p", "-e")
    finally:
        subprocess.run(["tmux", "kill-server"], env=env, check=False, capture_output=True)
        fx.cleanup()
    page = ("<body style='margin:0;background:#1e1e2e'><pre style=\"display:inline-block;margin:0;"
            "padding:14px;font:14px/17px 'DejaVu Sans Mono',monospace\">%s</pre>"
            % to_html(shot.rstrip("\n")))
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "shot.html")
        with open(src, "w", encoding="utf-8") as f:
            f.write("<!doctype html><meta charset=utf-8>" + page)
        subprocess.run([browser(), "--headless", "--no-sandbox", "--hide-scrollbars",
                        "--user-data-dir=" + os.path.join(d, "profile"),
                        "--force-device-scale-factor=2", "--screenshot=" + OUT,
                        "--window-size=%d,%d" % (COLS * 8.43 + 29, ROWS * 17 + 28), src],
                       check=True, timeout=90, capture_output=True)
    print(re.sub(r"\x1b\[[0-9;]*m|[\x0e\x0f]", "", shot))


if __name__ == "__main__":
    main()
