# agent-side-shell

![A failing test run in the side shell, and Claude Code saying what failed when asked](docs/demo.gif)

`side` opens a second shell next to the terminal where your coding agent runs. You run your own
commands there, such as tests or a build. The agent learns what ran and what failed without
you pasting anything. A failed command reaches the agent as a message. Quiet commands are added to
your next prompt. The agent can also read what any command printed, wait for one that is still
running, and send text into the shell.

It is for people who use Claude Code in a terminal on Linux. It works with the Herdr app, with tmux,
and with kitty, either on its own or showing the terminals of a Herdr core.

## Install

```sh
nix profile add github:steinerkelvin/agent-side-shell
```

This installs `side` and a shorthand, `cfork`, for `side fork --tab` (`cfork --window` is
`side fork --window`). The package also puts zsh,
direnv and jq on `side`'s search path after your own copies. The side shell is always zsh, and it
loads your normal `~/.zshrc` first.

Then install the Claude Code plugin. It carries the hook that hands the agent your quiet commands
at each prompt, and `side fork` needs it to find the session to copy:

```
/plugin marketplace add steinerkelvin/agent-side-shell
/plugin install side-shell
```

Users of the Herdr app can also copy the three Herdr mods that ship with `side` into place:

```sh
side mods install
```

That writes `side` (open a side shell from a key or the command palette), `side-shells` (a
dialog listing an agent's side shells) and `side-fork` (run `side fork` for the focused
terminal) into `${XDG_CONFIG_HOME:-~/.config}/herdr-app/mods/`. It then prints three optional
lines for the `"global"` section of your `keys.json`, which it does not
edit:

```
"ctrl-shift-s": "mod.open:side"
"ctrl-alt-s": "mod.open:side-shells"
"ctrl-alt-f": "mod.open:side-fork"
```

Herdr, tmux and kitty are not installed by this package. Bring your own.

## A quick tour

Run these in the agent's terminal, or in a side shell (where they act for the agent's terminal).

- `side` opens a side shell in a pane to the right, or focuses the first one if it is already open.
- `side new` opens another one, in the lowest free number. `side 2` opens shell 2, or focuses it.
- `--tab` on `side`, `side new`, `side N` or `side fork` opens a new tab (a new window in tmux)
  instead of a pane. `--window` opens a new kitty OS window instead. It works only where kitty
  shows the side shell.
- `side tell` sends the agent the result of the last finished command and the end of its output.
- `side output` prints what recent commands printed. `side wait` blocks until the running command
  ends. `side ls` lists the side shells.
- `side fork` starts a new Claude session as a copy of the agent's conversation, in a pane to the
  right. The original goes on untouched.

A failed command needs nothing from you. The agent sees something like this:

```
Failed in the side shell: exit=1 dur=0.4s cwd=/srv/app cmd=pytest -x
What it printed: `side output`.
```

A command you start with a space is not reported. To report a slow command yourself, add `tell` to
the line in the side shell. It is sent once the whole line has finished:

```sh
make all && tell
make all && tell "built, now check the docs"
```

On a line of its own, `tell` sends the command before it, and `tell some words` sends just the
words. `tell -e` writes the message in `$VISUAL` or `$EDITOR` first (default `vi`); quit with text
to send it, or empty, or with `:cq`, to send nothing.

The agent can use the same commands. Quiet commands arrive with your next prompt:

```
Commands run in the side shell since the last message:
- exit=0 dur=2s cwd=/srv/app cmd=git status
- exit=0 dur=31s cwd=/srv/app cmd=make all
What they printed: `side output --unread`.
```

To get one command's output, or to wait for a long one:

```sh
side output --last 3      # the last three commands, each with exit code, duration and command
side wait                 # blocks, then prints the exit code and the end of the output
side ls                   # per shell: state, folder, running or last command, unread count
```

`side output` of a long output prints the end and the path of a file that holds all of it.
`side screen` prints the shell's current screen, which also works for full-screen programs. `side
send TEXT` types text into the shell and presses Enter. `side --help` lists every option.

## Four setups

`side` picks one from the environment: `HC_TERMINAL_ID` means Herdr, `TMUX_PANE` means tmux,
`KITTY_WINDOW_ID` means kitty. In tmux inside a Herdr terminal or a kitty window it picks tmux, so
notes go to the agent's pane and not to whichever pane has the focus. A Herdr terminal that only
inherited `KITTY_WINDOW_ID` is Herdr. You can force the choice with `SIDE_HOST` and `SIDE_VIEWER`
(`herdr`, `tmux` or `kitty`), set where the agent starts so the prompt hook sees them too.
Internally, a host is whatever runs and owns the terminals; a viewer is whatever shows one in a
window.

### Herdr app

Herdr runs agents in terminals that a core (`hc`) owns and a window app (`herdr-app`) displays.
This is the fullest setup. `side` starts the shell as a child terminal of the agent's, reads its
screen through `hc read`, and types into the agent with `hc send`. `hc` holds a message back while
the agent's input box has an unfinished draft, so a note never gets mixed into what you are
typing. It goes once you send or clear the draft. If the draft stays, `side tell` says so and
returns.

Closing a side shell tells the agent only when it has commands the agent has not heard of yet.

`side fork --notify` also asks Herdr to tell the agent when the fork is blocked, failed or exited.
The plugin includes a small status band for Herdr, called held-tells, that shows while a message
is held. It does nothing outside Herdr.

### tmux

Run `side` in the pane where the agent runs. The side shell is another pane in the same window, or
with `--tab` a new window. `side` uses `$TMUX` to find the server, so a side shell is always on
the agent's own server.

By default tmux is "digest only": `side` types nothing into the agent's pane. tmux cannot tell
whether the agent's input box holds a half-written draft, and a message typed into it would be
appended to the draft and sent with it. So failures, `tell` messages and quiet commands all wait,
and `side digest` hands them to the agent at its next prompt. `side tell` says so when it keeps
a message. The cost: the agent hears about a failure only when you next prompt it.

`--push` changes that. `side --push`, `side new --push` or `side N --push` opens the shell so that
its failures, its closing note and `tell` messages are typed into the agent's pane as they
happen, as under Herdr but without any draft check. A shell opened with `side new` inside it
inherits this. `SIDE_PUSH=1` in the environment does the same for every shell. On a shell that is
already open, `--push` only says it applies when a shell is opened. Use it when you accept that a
message may land in the middle of something you were typing.

`side fork --notify` has no tmux equivalent: it prints a line saying so and goes on without it.

### kitty

Run `side` in the kitty window where the agent runs. The side shell is another kitty window: a
split to the right of the agent's window, with `--tab` a new tab, or with `--window` a new OS
window. `side` drives kitty through remote control (`kitty @`), so it needs these settings in
`kitty.conf` (or the equivalent command-line options):

```
allow_remote_control socket-only
listen_on unix:/tmp/kitty-{kitty_pid}
enabled_layouts splits,*
```

kitty puts the socket in `KITTY_LISTEN_ON` in each of its windows. `SIDE_KITTY_SOCKET` names
another one. Without either, `side` uses `/tmp/kitty-<KITTY_PID>`, the socket of the kitty the
window belongs to, and never another kitty's. A split to the right needs the `splits` layout to be
the current layout of the agent's tab. If it is not, `side` stops with a message naming the fix,
`kitty @ goto-layout splits`.

Like tmux, kitty is "digest only" by default. It cannot see a half-written draft in the agent's
input box either, so failures, `tell` messages and quiet commands wait for `side digest` at the
next prompt. `--push` and `SIDE_PUSH=1` type them into the agent's window, exactly as on tmux.
`side fork --notify` has no kitty equivalent either.

Window ids start at 1 in every kitty, so each kitty keeps its own spools.

### kitty over a Herdr core

Here kitty only shows terminals. The agent runs in a Herdr core terminal, and `side` opens the
side shell in a kitty window that runs `hc attach <terminal>`. The settings above apply.
`herdr-app` need not be installed.

With no `SIDE_VIEWER`, `side` opens the shell where you see the agent's terminal. It asks the
Herdr app whether it has a pane for it, and each kitty that answers on a `/tmp/kitty-*` socket (or
only the one `SIDE_KITTY_SOCKET` or `KITTY_LISTEN_ON` names) whether a window runs
`hc attach <terminal>` for the same Herdr core. Only sockets that are yours are asked, and a kitty
that does not list its windows within a second is passed over. `SIDE_KITTY_SOCKETS` sets another
pattern than `/tmp/kitty-*`. If only one
shows it, that one is used. If both do, kitty is used only when its window, tab and OS window all
have the focus; otherwise the app is. If neither does, the app is used, or kitty when the app has
no window and `KITTY_LISTEN_ON` or `SIDE_KITTY_SOCKET` is set. `SIDE_VIEWER=kitty` forces kitty.

`side` finds a window it opened again by a user variable on the window, `side_address`, and finds
a window you opened by hand with `hc attach` by its command line. A shell opened to the right
splits the active window of the focused kitty window, so run `side` in the window you are
watching.

## With Claude Code's sandbox

With the Bash sandbox on, an agent's own `side` commands run inside it, and two things there are
out of reach: the folder where `side` keeps its state, and the socket of Herdr, tmux or kitty.

If you change nothing, `side output` still prints what was asked for, because reading is allowed.
It cannot save how far the agent has read, so it prints one line saying so and the same output
counts as unread next time. `side wait` works too. What asks Herdr, tmux or kitty needs the
socket and fails or knows less: `side screen`, `side send`, `side tell`, and whether a shell is
still open in `side ls`. The digest and the notes typed by the side shell are not affected: the prompt hook
and the side shell run outside the sandbox.

To let the read marks be saved, allow writes to the one folder that holds them, in your
`settings.json`:

```json
{ "sandbox": { "filesystem": { "allowWrite": ["/run/user/1000/side-shell/read"] } } }
```

The path is `$XDG_RUNTIME_DIR/side-shell/read` (write it out: `1000` is your user id, from `id
-u`), or `~/.local/state/side-shell/read` when `XDG_RUNTIME_DIR` is not set. On Linux the sandbox
wants the folder to exist first. `side` makes it when a side shell opens, so open one before you
start the session. Allow only that folder and not `side-shell` as a whole: the rest holds the side
shell's startup files and the records the digest hands over, and the side shell runs outside the
sandbox.

To let the agent also read the shell's screen, you can take the reading commands out of the
sandbox:

```json
{ "sandbox": { "excludedCommands": ["side output *", "side wait *", "side ls *", "side screen *"] } }
```

An entry covers a call only when `side` is all of it. With `&&`, a redirect or a `cd` in the
same call it runs sandboxed as before. Leave `side send` and `side tell` out of the list: `side
send` types into a shell that is not sandboxed, so an agent allowed to use it can run anything
there.

## Limits and known problems

- A bare terminal emulator other than kitty is not supported. Something has to read the shell's
  screen and type into the agent's terminal, and a plain terminal emulator with no remote control
  can do neither.
- Claude Code only. The hook, the session lookup for `side fork` and the plugin are built around
  it.
- `side` finds the agent by its terminal, and a terminal can outlive the session in it. Two checks
  cover that. The first, which asks what program is in front, was seen to work with a real Claude
  session on Herdr: nothing was typed at the shell after Claude quit. The second, the session
  check in `side digest`, has not been tried with a real session yet.
  - Before `side` types anything into the agent's terminal (a failure, the closing note, `tell`,
    or any note under `--push`), it asks the Host which program is in front there. If that is
    known not to be Claude, such as a shell prompt after you quit Claude, nothing is typed. The
    record stays in the spool for the next digest, and the side shell prints one line saying so.
    A program counts as Claude when its own path names `claude`, or when it is a wrapper (a
    shell running a script, `node`, `env`, `uv run` and the like) with `claude` in its
    arguments. It counts as not Claude when it is a shell at its prompt, or any other program
    with its arguments, such as `vim CLAUDE.md`. A wrapper whose arguments do not name `claude`
    could be hiding it, so that is unknown. Herdr reports the whole command line. kitty lists
    every process in the terminal's foreground group with its command line, and `side` takes the
    oldest of them, the one with the lowest pid, as the program in front. tmux reports
    only the program's name, so there only a bare shell is taken as not Claude, and any other
    name (`node`, a version number) as unknown. When the Host cannot tell, or takes more than
    two seconds, text is typed as before. An agent started inside a side shell is one such
    case: the Host sees only that shell's recorder, so nothing can be told and text is typed.
  - On Herdr, `hc send` holds a message while the agent's input box has a draft. The check is
    made once, before the send starts. If you quit Claude during that hold, the held text can
    still be typed at the shell afterwards; `side` cannot recall it.
  - `side digest` compares the session id the prompt hook reports with the one recorded for the
    terminal. When they differ, the digest starts with one line saying a new session began in
    this terminal and that what follows was recorded before its first prompt, with the first eight
    characters of the earlier id. The commands, failures and `tell` messages are all still
    listed. `/clear` starts a new session. Whether `claude --resume` keeps its id was not checked; if it does not,
    the line shows up on the first prompt after a resume, which is true but not needed. Resuming
    the same session in the same terminal gives no line. The terminal remembers the last few
    session ids it ran, and an id it has run before gives no line either: a nested `claude -p`
    run uses its own id for a prompt, and the session it interrupted must not look new when it
    comes back. The cost is that going back to an older session (`--resume`) after another one
    has run is not noticed, and the records in between are shown to it without the line.
- `side fork` copies the session that last received a prompt in the agent's terminal, found by the
  hook. After `/clear` it names the old session until the next prompt. A nested `claude -p` run
  from the agent's terminal overwrites that record; unset `HC_TERMINAL_ID`
  (`TMUX_PANE` on tmux, `KITTY_WINDOW_ID` on kitty) for such a call.
  Quitting Claude in the fork closes its pane. An agent that starts a fork cannot pass
  `--permission-mode auto`.
- tmux: it has been used with a real Claude Code session in the default mode, where notes wait
  for the digest. `--push` has only been run against a stand-in for the agent, so whether a line
  break typed with `send-keys` acts as a newline in Claude's input box is assumed, not checked.
  Codex was not tried. tmux inside a Herdr terminal with a real session was not tried since tmux
  became the choice there. Only tmux 3.7b was tested; the
  commands used need 3.0 or later. Pane ids start at `%0` on every server and again after a
  restart, so each tmux server, and each run of one, keeps its own spools.
- kitty: tested only on a virtual display, with kitty 0.49, alone and with an isolated Herdr core,
  and with a stand-in for `herdr-app` in the tests of which viewer is chosen. A real `kitty.conf`
  on a real screen was not tried, nor a real Claude session in a kitty window, so whether text
  and Enter typed with `kitty @ send-text` submit a message in Claude's input box is assumed, not
  checked. Text is typed as it is: a line break acts as Enter or a new line, and other control
  characters reach the window raw, as with tmux's `send-keys`. The side shell's window starts
  with kitty's environment plus what `side` names, as a tmux pane starts with the server's.
  `side screen --lines L` gets the whole history from kitty and keeps the screen and the L lines
  above it. The side shell's hook does not read kitty's
  screen, so for a command the recorder kept nothing of, `side output` has no fallback. A window
  `side` opens over Herdr runs `hc attach` with kitty's environment plus the `HC_SESSION`,
  `HC_SOCKET` and `XDG_RUNTIME_DIR` that `side` has, so it reaches the same core as `side`.
- Which viewer shows the agent's Herdr terminal: a kitty window running a bare `hc attach`, which
  asks which terminal to show, names none, so `side` cannot tell what it shows and does not
  guess. `side` cannot see which window has the focus in the Herdr app, so when both show the
  terminal and kitty's window does not have the focus, the app is used. A window you opened by
  hand with `hc attach <terminal>` is matched to its core through `/proc`, so off Linux only a
  window that `side` opened is found.
- The plugin has not been installed from the marketplace or loaded in a live Claude Code session.
  That the digest hook fires on a prompt, and the held-tells band under Herdr, are untested.
- The Nix package has not been built from this repository yet: `nix build`, `nix flake check` and
  `nix profile add` have not been run, only an evaluation. Only `x86_64-linux` was evaluated. The
  tests run `hc` and `herdr-app` from your own install, not a pinned one.

## Development

```sh
nix develop    # python3, zsh, direnv, jq, tmux, kitty, xvfb-run, ruff
python3 -m unittest discover -s tests/unit -t .
ruff check . && ruff format --check .
```

`side` needs only the Python standard library and Python 3.12 or later. The unit tests (no
sockets) run anywhere, including a sandbox that blocks them.

The integration tests drive real programs over Unix sockets, so they need to run where sockets are
allowed:

```sh
scripts/integration-tests            # all of them
scripts/integration-tests -k tmux    # unittest arguments pass through
```

The script re-runs itself inside `nix develop` when needed. It needs `tmux`, `kitty` and
`xvfb-run` (the dev shell supplies them), plus `hc` and `herdr-app` from your own Herdr install
for the Herdr and kitty tests. The tests are built to touch nothing you are running. tmux tests use
a private server on a socket in a temporary folder, with `TMUX` and `TMUX_TMPDIR` removed. Herdr
tests use their own core, with their own session name and runtime, state, config, data and cache
folders. kitty runs under `xvfb-run` with `WAYLAND_DISPLAY` removed, so no window opens on your
screen, and `SIDE_KITTY_SOCKETS` (where `side` looks for kitty sockets, `/tmp/kitty-*` by default)
points into the test's own folder, so no test reaches your kitty. Each helper checks that what it
is about to stop lives in its own temporary folder.

## Licence

MIT. See `LICENSE`.
