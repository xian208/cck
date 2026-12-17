# cck

English | [繁體中文](README.zh-TW.md)

A terminal tool that shows what your local Claude Code has loaded, how much
context it takes, and which sessions need a restart. You can turn plugins,
skills and MCP servers on or off from the same screen.

![cck showing a project: its context use at start, plugins, skills and MCP servers](docs/screenshot.png)

(The picture shows made-up demo data.)

- **What takes up context**: system prompt, skills, MCP servers, agents and
  `CLAUDE.md`, in tokens, for a project or a session.
- **What a session is missing**: skills and MCP servers you changed after it
  started, plugins updated since it loaded them (the version it runs, not the
  installed one), and whether it runs an older Claude Code. Auto-update has already
  downloaded the newer one; a restart switches to it, no `claude update` needed.
- **What you could turn off**: plugins, skills and MCP servers that cost tokens
  but are rarely used.
- **Disk use**: old versions and old project data of Claude Code.

## Install

You need Linux, Python 3.9 or newer, and
[Claude Code](https://code.claude.com/docs). cck uses no other Python packages.

With [uv](https://docs.astral.sh/uv/):

```
uv tool install git+https://github.com/xian208/cck
```

Or with [pipx](https://pipx.pypa.io/):

```
pipx install git+https://github.com/xian208/cck
```

| | uv | pipx |
|---|---|---|
| Update | `uv tool upgrade cck` | `pipx upgrade cck` |
| Remove | `uv tool uninstall cck` | `pipx uninstall cck` |

Removing cck leaves its cache and backups in `~/.cache/cck/` and your profiles in
`~/.config/cck/`. Delete those folders yourself if you don't want them.

## Quick start

Go to a project and run:

```
cck
```

Projects and sessions are on the left; details of the selected one are on the
right. A yellow `!` marks something that needs attention. A blue line under a
project, such as `2 plugins turned off here`, means its plugins differ from your
user settings. That is only information.

| Key | What it does |
|---|---|
| `j` / `k` or arrows | move |
| `tab` | switch between left and right |
| `enter` / `backspace` | go into a row / go back |
| `/` | search |
| `e` | explain the selected row |
| `o` | turn a plugin, skill or MCP server on or off |
| `U` | undo the last change made with `o` |
| `R` | on a session: restart it; elsewhere: restart cck |
| `A` | restart every idle session marked `!` (changed skills or MCP servers, an older plugin or Claude Code) |
| `t` | go to the session's tmux pane |
| `?` | all keys and details |
| `q` | quit |

There are also plain commands for scripts, such as `cck sessions` and
`cck tokens`; many take `--json`. `cck --help` lists them.

### Without the interactive screen

These commands do what `A` and `o` do, for scripts or for asking Claude to do it.
Each one lists what it will do and asks `y`; `--yes` skips the question,
`--dry-run` only lists, `--json` prints JSON.

```
cck restart                    # like A: restart every idle session marked !
cck restart docs               # only sessions whose name or folder has "docs"
cck restart --plugins-from my-marketplace   # only for old copies of its plugins
cck skill off brainstorming    # turn a skill off in this folder
cck skill on brainstorming     # and back on
cck mcp off github             # turn an MCP server off in this folder
cck mcp on github --yes        # and back on, without asking
```

They exit with 0 when done or when there is nothing to do, 1 when something
failed or could not be changed, or when you answer no, and 2 when they would
have to ask but are not run in a terminal (add `--yes`). For `cck restart`, a
session skipped because it is busy or would lose work is not a failure (0). A skill of a plugin
cannot be turned off alone: turn off the plugin with `claude plugin disable`.
To update plugins without the screen, use `claude plugin marketplace update` and
`claude plugin update <name>`, then `cck restart`.

### From a timer

```
cck restart --unattended --yes --plugins-from my-marketplace
```

`R`, `A` and `cck restart` never restart a claude whose input box holds text you
have not sent. `--unattended` also skips a session that has been idle for less
than `--idle-minutes` (default 10), that has a `/loop` wakeup or a session-only
cron job to come (Claude Code shows such a session as idle), or whose input box
cannot be read (outside tmux, a dialog open, the pane in copy mode). Busy covers
a running background shell or subagent and a waiting permission prompt or
question. Each check is made again just before each restart, for every session
of a remote-control too. The sessions in a remote-control's worktrees come back
only when next opened in claude.ai or the app; the restart says which.

`--wait` keeps going instead of skipping: while a session that needs a restart is
busy or held back, it looks again every minute, until each has been restarted once,
and again after a plugin update that comes meanwhile (it checks for one again just before it
ends). A session whose state is not known yet, such as one that has had no message,
is named once and not waited for. `--watch FILE` makes a change to FILE count as
the update instead of `installed_plugins.json`. Only one `--wait` runs at a time.

### After each plugin update

```
cck trigger install --plugins-from my-marketplace
cck trigger status
cck trigger remove
```

`install` writes two systemd user units: one watches Claude Code's
`installed_plugins.json` and, when a plugin update rewrites it, starts
`cck restart --unattended --wait --yes` with the options you gave; it also runs
once each time you log in. `--watch FILE` watches another file, and passes the
same `--watch` to `cck restart`. `--dry-run` shows the units without writing them
or checking for systemd.
`status` shows whether they are on and the last lines of their log; `remove`
stops and deletes them. Neither touches a unit that cck did not write.

Limits: Linux with a systemd user manager only (elsewhere, run `cck restart` from
a timer of your own). To run while you are logged out it needs linger;
`install` tries to turn it on (`--no-linger` does not), and `remove` leaves it
as it is. A draft typed in claude.ai or the app for a remote-control session
cannot be seen, so such a session can be restarted with it unsent.

## What it changes

Looking around does not change your Claude Code settings. These actions do, and
each one asks you first:

| Action | What changes |
|---|---|
| `o` on a plugin | Claude Code's settings, through `claude plugin enable` / `disable` |
| `o` on a skill, or `cck skill on/off` | the project's `.claude/settings.local.json` |
| `o` on an MCP server, or `cck mcp on/off` | `~/.claude.json`, for that folder only |
| `u` on a plugin | updates it, through `claude plugin update` |
| `R` on a session | stops it and starts it again with the same conversation |
| `A` or `cck restart` | the same, for every idle session marked `!` (busy ones are skipped) |
| `x` in Disk usage | deletes the selected data **for good** |
| `p` on a remote-control session | saves a settings profile, and can add it to the project's `.claude/settings.local.json` |

Before cck edits a settings file itself, it saves a copy in
`~/.cache/cck/backup/`. These are full copies: if `~/.claude.json` holds MCP keys,
so do they. Only your user can read them.

To count tokens, cck runs Claude Code's own `/context` in the background, without
calling a model or saving a session. In a folder you have not trusted that has its
own Claude settings, it asks first.

## Restarting without tmux

cck cannot type into a terminal it does not own, so outside tmux it restarts a
session in one of two ways:

```sh
alias claude='cck claude'      # in ~/.bashrc: every claude you start can be restarted
claude --permission-mode auto  # runs claude as before
```

`cck claude` runs claude in the same terminal and waits. When cck restarts it,
the wrapper stops claude and runs it again with `--resume`, in the same
terminal and folder. Anything else (`claude remote-control`, `claude -p`, a
subcommand such as `claude mcp`) runs claude directly, as without the alias:

```
cck: restarting claude: /home/you/.local/bin/claude --permission-mode auto --resume 1a2b3c4d-…
```

A `claude remote-control` started from a shell outside tmux moves to a new tmux
session named `cck-<its --name>`, with the same folder and environment. Its old
terminal goes back to the shell and says where it went; `tmux attach -t cck-myapp`
(or `t` in cck) shows it. Its later restarts happen in that tmux session.
A remote-control started by a shell loop (`while :; do claude remote-control;
done`) is started again by that loop too, so stop the loop first.

When cck cannot restart a session (a plain `claude` outside tmux), `R`, `A` and
`cck restart` show the command to run yourself after quitting it:

```
To restart it yourself, quit it in its terminal, then run there:
  myapp:
    cd /home/you/code/myapp && claude --permission-mode auto --resume 1a2b3c4d-…
```

## Settings

`~/.config/cck/config.json` (optional):

```json
{"code_dirs": ["~/src", "~/work"]}
```

`code_dirs` are folders that hold your source checkouts. cck looks there for a
plugin of your claude.ai account (after the marketplaces Claude Code keeps in
`~/.claude/plugins/marketplaces`) to tell you when a newer version exists, and
for the repository of a skill you uploaded, to tell you it has newer commits.
Without `code_dirs`, cck does not look in any folder of yours. The environment
variable `CCK_CODE_DIRS=~/src:~/work` takes the place of the file's list.

## Limits

- Made for Linux. On macOS, finding remote-control sessions and restarting
  sessions do not work, because they need `/proc`; the rest is untested.
- `t` needs the session to run in tmux. `R`, `A` and `cck restart` restart a
  session that runs in tmux, a claude started with `cck claude` (see
  [Restarting without tmux](#restarting-without-tmux)), and a remote-control
  started from a shell, which moves to a new tmux session. A plain `claude`
  outside tmux cannot be restarted.
- cck reads files that Claude Code does not document as stable. After a Claude
  Code update some values may show `unknown`.

## Development

```
git clone https://github.com/xian208/cck
cd cck
./bin/cck                               # run without installing
python3 -m unittest discover -s tests   # tests
ruff check .                            # lint
python3 tools/screenshot/shoot.py       # take the picture above again
```

## License

[MIT](LICENSE)
