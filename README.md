# agent-side-shell

![A failing test run in the side shell, and Claude Code saying what failed when asked](docs/demo.gif)

`side` opens a second shell next to the terminal where your coding agent runs. You run your own
commands there, such as tests or a build. The agent learns what ran and what failed without
you pasting anything. A failed command reaches the agent as a message. Quiet commands are added to
your next prompt. The agent can also read what any command printed, wait for one that is still
running, and send text into the shell.

`side fork` does the same for a second agent. One command opens a copy of the conversation you are
in, beside the original, in the same folder and with the same Claude profile. You can try another
approach, or ask a side question, without losing your place and without looking up a session id.

![side fork typed at Claude Code's prompt: a second Claude opens beside it and answers from the same conversation](docs/fork.gif)

It is for people who use Claude Code in a terminal on Linux. It works with the Herdr app, with tmux,
and with kitty, either on its own or showing the terminals of a Herdr core. A Herdr core without the
app can also show the side shell in a new window of a plain terminal, such as Ghostty.

## Install

```sh
nix profile add github:steinerkelvin/agent-side-shell
```

This installs `side` and a shorthand, `cfork`: `side fork` with a tab tried first. Where no tab can
be opened, the fork goes to the next place that works. A place flag given to `cfork` demands that
place, as for `side fork`: `cfork --down` is `side fork --down`, and `cfork --window` is
`side fork --window`. `--no-window` is passed on. The package also puts zsh, direnv and jq on
`side`'s search path after your own copies. The side shell is always zsh, and it loads your normal
`~/.zshrc` first.

Then install the Claude Code plugin. It carries the hook that hands the agent your quiet commands
at each prompt, and `side fork` needs it to find the session to copy. It also carries a skill
that tells the agent how to read the side shell, what the lines `side` prints mean, and how to
explain your setup and its settings to you:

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

- `side` opens a side shell, to the right of the agent's terminal where it can (see Places), or
  focuses the first one if it is already open.
- `side new` opens another one, in the lowest free number. `side 2` opens shell 2, or focuses it.
- `--right`, `--down`, `--tab` and `--window` on `side`, `side new`, `side N` or `side fork` say
  where the new shell goes: a split to the right, a split below, a new tab (a new window in tmux),
  or a new OS window. A flag is a demand: if the setup cannot do that, `side` says why and starts
  nothing. Which setup can do what is in Places below. `--no-window` never opens a new OS window
  for that call.
- `side tell` sends the agent the result of the last finished command and the end of its output.
- `side output` prints what recent commands printed. `side wait` blocks until the running command
  ends. `side ls` lists the side shells.
- `side fork` starts a new Claude session as a copy of the agent's conversation, placed as a side
  shell is. The original goes on untouched.
- `side config` shows the settings in the config file and where each comes from. `side config set`
  and `side config unset` change the file.

Every time `side` opens or shows a shell it prints one line saying where it is:

```
side shell 3 (t17g) opened to the right in the Herdr app.
```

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
to send it, or empty, or with `:cq`, to send nothing. `tell -p` (`--push`) types that one message
into the agent's terminal now, where the shell would otherwise keep it for your next prompt (tmux
and kitty). Options come first, and `--` ends them: `tell -p -- -v was the flag`.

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

## Fork a session

Claude Code can copy a conversation in two ways of its own. `/branch` switches the terminal you
are in to the copy, so the original leaves the screen until you resume it. `/fork` runs the copy
as a background session. Neither puts the copy beside the original: to talk to both you open
another terminal, go to the same folder and attach or resume the other session by its id. That
last step is a long-standing request
([claude-code#24123](https://github.com/anthropics/claude-code/issues/24123)), and several
people have written their own tmux key or script for it. `side fork` does it in one command:

```sh
side fork                                  # a copy of this conversation, beside it
side fork "try it with a queue instead"    # the copy starts with this message
cfork                                      # the same, in a new tab where there is one
side fork --down -- --model opus           # a place flag; what follows -- goes to claude
```

- The original goes on untouched. The fork is a session of its own, in a terminal of its own,
  with its own side shells and its own saved transcript. Taken while the agent works, it holds
  the conversation up to its last saved step.
- The fork starts in the folder where the session started, with that folder's direnv
  environment if it is allowed, and with the same Claude profile (`CLAUDE_CONFIG_DIR`). Other
  variables set only in the terminal you fork from are not carried over.
- You do not look up a session id. The plugin's hook notes which session runs in each terminal,
  so `side fork` knows the one to copy. It needs one prompt sent in that terminal first.
- A fork can be forked: `side fork` in the fork's terminal copies the fork.
- The fork opens where a side shell would: right, below, a new tab or a new window, by the same
  flags and the same `preferred_place` setting (see Places).
- Typed in a side shell, `side fork` forks the agent's session, not the shell.
- In the Herdr app, the `side-fork` mod runs it for the focused terminal from a key.
- With `--notify`, under Herdr, the original agent is told when the fork is blocked, failed or
  has exited, so it can hand a task to a fork and hear back.

## Places

A new view of a side shell goes in one of four places:

| Flag | Place |
| --- | --- |
| `--right` | a split to the right of the agent's terminal |
| `--down` | a split below it |
| `--tab` | a new tab (a new window, in tmux) |
| `--window` | a new OS window |

Which setup can open which place is in the table under [Five setups](#five-setups).

**A flag is a demand.** Give one flag per call, on `side`, `side new`, `side N` or `side fork`.
`side` then does exactly that, or exits with an error and one line naming the reason. No shell is
started in that case:

```
side: --window not possible here (tmux cannot open a new OS window).
```

A flag that cannot be met is refused even when the shell is already open. `--bottom` and the other
words for a place that `side` does not have are an error too, and the line names the four flags.

**With no flag**, `side` tries a list of places in order and takes the first one that can be done.
The built-in order is right, down, tab, window. In the config file, `preferred_place` puts places
in front of it, as a list or as one place:

```toml
preferred_place = ["down", "right", "tab"]
```

The places named there are tried in that order, then the rest of the built-in order. It is a
preference, so the config file never makes `side` fail: a place it names that cannot be done is
passed over. There is no environment variable for the place.

**Skip lines.** When `side` passes over a place, it prints one line before the line that says where
the shell opened. It does so when the place was named in `preferred_place`, and when the reason
depends on the moment: kitty's layout, no terminal set for a window, a terminal value that cannot
be used, `detect` finding nothing, or tmux or kitty refusing the place as the shell starts (a pane
too small to split). A place that a setup can never do is passed over in silence
when only the built-in order asked for it. Places with the same reason share a line:

```
right and down not possible here (kitty layout tall).
To split, run: kitty @ --to unix:/tmp/kitty-1234 goto-layout splits
side shell 2 (t8) opened in a new tab in kitty.
```

`side` never switches kitty's layout itself. The second line is a command you can type in any
window. When kitty is the host of the agent's terminal, it names that window with `--match
window_id:N`, so it changes the agent's tab. When kitty only shows a Herdr core, it changes the
active tab of the focused kitty window. When the `splits` layout is not enabled in kitty at all,
the line says to add `enabled_layouts splits,*` to `kitty.conf` instead.

**Turning windows off.** `open_window = false` in the config file, or `--no-window` for one call,
takes `window` out of every order, the built-in one too. When `preferred_place` names `window`,
the skip line says so, as in `window not possible here (--no-window).` `--window` for one call
still opens one, even with `open_window = false`. `--window` together with `--no-window` is an
error.
`--no-window` is accepted under every setup. Where no new OS window could open anyway it changes
nothing.

**When no place works**, as with a Herdr core that has no app and no terminal set, or with windows
turned off, the shell still starts. It has no window, and `side` prints the command that attaches
it:

```
side shell 1 (t17g) started with no window. Attach it with:
hc attach t17g
```

The line says where the shell is, in one of these shapes:

```
side shell 3 (t17g) opened to the right in the Herdr app.
side shell 3 (t17g) opened below in tmux.
side shell 3 (t17g) opened in a new tab in kitty.
side shell 3 (t17g) opened in a new window in tmux.
side shell 3 (t17g) opened in a new Ghostty window.
side shell 3 (t17g) focused in the Herdr app.
fork 2 (t5) opened to the right in the Herdr app.
```

`side` and `side N` only focus a shell that already has a pane. For a shell that is running but gets
no view this time, as with a plain terminal window, which `side` cannot find again, the line is:

```
side shell 1 is already running (t17g). side did not open a window for it this time.
To see it: side 1 --window, or hc attach t17g
```

`side 1 --window` is named only where it would open a window: with a terminal set and a display.
Otherwise the line ends with `To see it: hc attach t17g`.

The attach command in it is the one for the setup in use.

## Five setups

`side` picks one from the environment: `HC_TERMINAL_ID` means Herdr, `TMUX_PANE` means tmux,
`KITTY_WINDOW_ID` means kitty. In tmux inside a Herdr terminal or a kitty window it picks tmux, so
notes go to the agent's pane and not to whichever pane has the focus. A Herdr terminal that only
inherited `KITTY_WINDOW_ID` is Herdr. You can force the choice with `SIDE_HOST` (`herdr`, `tmux`
or `kitty`) and `SIDE_VIEWER` (those three, or `terminal`), set where the agent starts so the
prompt hook sees them too.
Internally, a host is whatever runs and owns the terminals; a viewer is whatever shows one in a
window.

Which one to use, and what each can do:

| Setup | Status | Failures reach the agent at once | `--right`, `--down` | `--tab` | `--window` | `fork --notify` | Finds a shell again | Setup |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Herdr app | Recommended | yes | yes | yes | no | yes | yes | none |
| tmux | Supported | with `--push` | yes | yes | no | no | yes | none |
| kitty | Supported | with `--push` | in the `splits` layout | yes | yes | no | yes | remote control |
| kitty over a Herdr core | New | yes | in the `splits` layout | yes | yes | yes | yes | remote control |
| A plain terminal window over a Herdr core | Supported | yes | no | no | yes | yes | no | name a terminal |

The status says how much a setup has been used, not how much it can do:

- **Recommended:** the setup `side` has been used in most, and the only one with keys to open a
  side shell and a fork.
- **Supported:** used with a real Claude Code session on a real desktop.
- **New:** covered by tests on a virtual display, and barely tried by a person.

What the columns mean:

- **Failures reach the agent at once.** Herdr holds a message back while you have a half-typed
  draft, so `side` can type a failure into the agent's terminal when it happens. tmux and kitty
  cannot see a draft, so there results wait for your next prompt unless you pass `--push`.
- **Finds a shell again.** `side` or `side N` for a shell that is already open focuses its pane.
  A plain terminal cannot be asked what its windows show, so there `side` prints the attach
  command instead, and `--window` opens another window.
- **Setup.** kitty needs remote control turned on; a plain terminal window needs to be told which
  terminal program to start. Both are described below.

Use the Herdr app if you can, and tmux if you already work in tmux.

### Herdr app

Herdr runs agents in terminals that a core (`hc`) owns and a window app (`herdr-app`) displays.
This is the fullest setup. `side` starts the shell as a child terminal of the agent's, reads its
screen through `hc read`, and types into the agent with `hc send`. `hc` holds a message back while
the agent's input box has an unfinished draft, so a note never gets mixed into what you are
typing. It goes once you send or clear the draft. If the draft stays, `side tell` says so and
returns.

The app can open a split to the right or below, or a new tab, for the side shell. It has no new OS
window, so `--window` is refused here.

Closing a side shell tells the agent only when it has commands the agent has not heard of yet.

`side fork --notify` also asks Herdr to tell the agent when the fork is blocked, failed or exited.
The plugin includes a small status band for Herdr, called held-tells, that shows while a message
is held. It does nothing outside Herdr.

### tmux

Run `side` in the pane where the agent runs. The side shell is another pane in the same window,
to the right by default, or below with `--down`, or with `--tab` a new window. tmux has no new OS
window, so `--window` is refused. `side` uses `$TMUX` to find the server, so a side shell is always
on the agent's own server.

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
message may land in the middle of something you were typing. For one message, `tell -p` does the
same without changing the shell.

`side fork --notify` has no tmux equivalent: it prints a line saying so and goes on without it.

### kitty

Run `side` in the kitty window where the agent runs. The side shell is another kitty window: a
split to the right of the agent's window by default, a split below with `--down`, with `--tab` a
new tab, or with `--window` a new OS window. `side` drives kitty through remote control
(`kitty @`), so it needs these settings in `kitty.conf` (or the equivalent command-line options):

```
allow_remote_control socket-only
listen_on unix:/tmp/kitty-{kitty_pid}
enabled_layouts splits,*
```

kitty puts the socket in `KITTY_LISTEN_ON` in each of its windows. `SIDE_KITTY_SOCKET` names
another one. Without either, `side` uses `/tmp/kitty-<KITTY_PID>`, the socket of the kitty the
window belongs to, and never another kitty's. A split needs the `splits` layout to be the current
layout of the agent's tab. If it is not, `side --right` and `side --down` stop with a line naming
the fix, and a plain `side` passes over the splits and opens a tab, with the same line first (see
Places). `side` does not change the layout.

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
Herdr app (`herdr-app ls`) whether it has a pane for it, and each kitty that answers on a
`/tmp/kitty-*` socket (or only the one `SIDE_KITTY_SOCKET` or `KITTY_LISTEN_ON` names) whether a
window runs `hc attach <terminal>` for the same Herdr core. Only sockets that are yours are asked,
and a kitty that does not list its windows within a second is passed over. `SIDE_KITTY_SOCKETS`
sets another pattern than `/tmp/kitty-*`. If only one shows it, that one is used. If both do,
kitty is used only when its window, tab and OS window all have the focus; otherwise the app is.

If neither shows it, an app that does not show the agent's terminal counts as absent. That holds
even when the app has a window, since you are not looking there. Then `side` uses kitty when
`KITTY_LISTEN_ON` or `SIDE_KITTY_SOCKET` is set, else a plain terminal window when there is a
display (see below). With neither, the shell starts with no window and `side` prints the attach
command. The question to the app costs one `herdr-app ls` a call, and is not asked when
`SIDE_VIEWER` is set. `SIDE_VIEWER=kitty` forces kitty.

`side` finds a window it opened again by a user variable on the window, `side_address`, and finds
a window you opened by hand with `hc attach` by its command line. A shell opened to the right
splits the active window of the focused kitty window, so run `side` in the window you are
watching.

### A Herdr core in a plain terminal window

This is for a Herdr core (`hc`) whose terminals you look at in a plain terminal emulator, Ghostty
for example, with no Herdr app. When the agent runs in a Herdr terminal, no Herdr app window shows
the agent's terminal, no kitty applies (the rules above come first), and there is a display
(`DISPLAY` or `WAYLAND_DISPLAY` is set), `side` opens the new side shell in a new OS window of a
terminal program. That window runs `hc attach <side shell>`, with the `HC_SESSION`, `HC_SOCKET`
and `XDG_RUNTIME_DIR` that `side` has, so it reaches the same core. It is started apart from
`side`, so it stays open after `side` exits:

```
side shell 1 (t2) opened in a new Ghostty window.
```

The terminal program is the first of these that is set:

1. the `SIDE_TERMINAL` variable;
2. `terminal` in the config file (see below);
3. the `TERMINAL` variable.

`side` does not guess one. With none set, no window opens, and `side` says how to set one before
it prints the attach command:

```
window not possible here (no terminal set).
Set one with `side config set terminal <program>`, the SIDE_TERMINAL or TERMINAL variable, or the value detect.
side shell 1 (t2) started with no window. Attach it with:
hc attach t2
```

A value is a command line with arguments, split as a shell would split it. `side` adds `-e` and the
attach command after it: `ghostty --title=side` runs `ghostty --title=side -e hc attach t2`. If it
contains `{}`, no `-e` is added and the attach command takes the place of each `{}`: `foot {}` runs
`foot hc attach t2`. A `{}` inside a word gets the command quoted as a shell would need it: `sh -c
'exec {}'` runs `sh -c 'exec hc attach t2'`. A value that does not start with a program, such as
`""` or `{}`, is an error. kitty and Ghostty take `-e` and the command after it.
`i3-sensible-terminal` passes its arguments to the terminal it picks; one whose `-e` takes the whole
command as one string, such as `gnome-terminal`, fails there.

**detect.** The value `detect`, in `SIDE_TERMINAL` or in the config file, means: use the terminal
program that shows the agent's terminal. In `TERMINAL`, which other programs read too, it is only
a program name. `detect` takes one step. Among your processes, it looks for a Herdr client started
as `hc attach <the agent's terminal>` for the same Herdr core, which is how kitty's viewer
recognises a window that shows the terminal. It then takes the terminal emulator that client runs
under. A client that names no terminal, a bare `hc attach`, is not looked at. If two windows show
the terminal, the first found, by process id, is used.

To find the emulator, `side` walks up the parents of the client. The emulator is the first
ancestor whose controlling terminal differs from the client's. It is refused when it is tmux,
screen, zellij, dtach, abduco, a Herdr program (`hc`, `herdr`, `herdr-core`), sshd, sshd-session
or mosh-server, or when it has neither `DISPLAY` nor `WAYLAND_DISPLAY` in its environment. The result is turned into a program that can be started: Nix
wraps programs as `.name-wrapped`, so the plain name is used when it is on `PATH`, and otherwise
the path of the executable. A terminal whose program file was replaced while it runs (an upgrade)
gets the plain name too, or the new file at the same path; when neither exists, detection found
nothing. A detected path is always a program: a `{}` in it is not the placeholder. This reads
`/proc`, so it works on Linux only, and only for your own processes. A process it cannot read is
passed over.

When there is no such client, or no emulator can be established, the result is the same as with
nothing set, with the first line changed to say that detection found nothing:

```
window not possible here (detect found no `hc attach t2` running; a bare `hc` does not say which terminal it shows).
```

A terminal you opened with a bare `hc` and picked the agent in is such a case: its command line
names no terminal, so `detect` cannot tell what it shows. Name the terminal program instead, for
example `side config set terminal ghostty`. When the attach command is running but not under a
terminal program on a display (under tmux, or over ssh), the line says that instead.

Without `--window`, a window is opened only for a run that starts a shell. `side` cannot ask a plain
terminal what it shows, so it cannot tell whether a window for a running shell is still open. A
second `side`, or `side N` for a running shell, only prints the attach command line shown under
Places. A window is opened by a run that starts a shell (`side` or `side N` when that shell is not
running, `side new`, `side fork`) or by `--window`, which opens one for a running shell too. If
the terminal cannot be started, or exits with an error within half a second, the side shell keeps
running and `side` prints one line saying what failed, then the attach command. With `--window`
that is an error instead: a shell this run started is ended again, and one that was already
running is left as it was.

A plain terminal can open nothing but a window. `--right`, `--down` and `--tab` are refused here
with one line. Plain `side`, plain `cfork` and `--window` open a window; `cfork` first prints a
line saying the tab was passed over. `--no-window` opens none for that call and only prints the command.
Without a display, as in ssh or mosh, nothing is opened, and `side` prints:

```
No Herdr app window to show it in.
side shell 1 (t2) started with no window. Attach it with:
hc attach t2
```

`SIDE_VIEWER=terminal` forces this viewer. A side shell started this way passes `DISPLAY`,
`WAYLAND_DISPLAY`, `XAUTHORITY` and `SIDE_TERMINAL` on to a `side` typed in it.

## Config file

`side` reads `${XDG_CONFIG_HOME:-~/.config}/side/config.toml` if it exists. It is optional. Three
keys are read for now:

```toml
# The terminal program for a plain terminal window (see above), or detect.
terminal = "ghostty --title=side"
# false: never open a new OS window, unless --window asks for one.
open_window = true
# Places to try first, in this order. The rest of right, down, tab, window follow.
preferred_place = ["down", "right", "tab"]
```

`SIDE_TERMINAL` wins over `terminal`. `TERMINAL` does not: it is a general setting that other
programs read too, so the file's `terminal` comes first. The other keys have no variable. How
`open_window` and `preferred_place` work is under Places. A key `side` does not know is ignored. A file that is not valid TOML, or a
value of the wrong type, stops `side`, `side new`, `side N` and `side fork` with one line naming
the file and the key, before anything starts.

### side config

`side config` prints the path of the file, then each setting with the value in effect and where it
comes from: the environment (naming the variable), the file, or the default:

```
/home/you/.config/side/config.toml (no file yet)
terminal = "detect"  (environment, SIDE_TERMINAL)
open_window = true  (default)
preferred_place = []  (default)
```

A terminal that is not set shows as `(none)`. A file that `side` cannot use makes `side config`
stop with the same error the other commands give.

`side config set KEY VALUE` and `side config unset KEY` write the file. They make the folder and
the file when they are missing. A value is checked as `side` checks the file when it reads it. An
unknown key or a bad value is one line of error, and nothing is written. A list is comma
separated on the command line, and always written as an array:

```sh
side config set preferred_place down,right,tab
side config set open_window false
side config unset terminal
```

An empty VALUE for `preferred_place` means an empty list. An empty item, as in `tab,,right`, is
refused. Unsetting a key that is not set changes nothing and says so.

The standard library cannot write TOML, so `set` and `unset` edit the line of that key (or the
lines of an array that spans several) and leave everything else as it was, comments included. A
comment at the end of the replaced line stays. Every comment inside an old array, whole lines and
comments at the end of a line, stays above the new line, each on a line of its own. For `unset`, a
comment at the end of the removed line becomes a line of its own, so it is not lost, and it can
look stray afterwards. A key written as several dotted keys (`terminal.a = 1`, which `side`
refuses) is set on the first of those lines and taken off the others. A value that is not valid
UTF-8 is refused. A new key goes after the last top-level key, or else above the first table. After the edit, the text must parse and give the value meant, and the file
must be one `side` would accept. Otherwise nothing is changed. That means a good `set` can repair
a wrong value in the file, but nothing here repairs a file that is not valid TOML.

The file is written through a temporary file in the same folder and renamed over the old one. The
file's mode and its line endings are kept, and a new file gets the mode a new file normally gets.
A link at that path is replaced and not followed, so a link planted there cannot send the write
somewhere else. A `config.toml` that is a link you keep, such as one Home Manager manages, becomes
a plain file after a `set`. There is no `side config edit`.

## With Claude Code's sandbox

With the Bash sandbox on, an agent's own `side` commands run inside it, and two things there are
out of reach: the folder where `side` keeps its state, and the socket of Herdr, tmux or kitty.

If you change nothing, `side output` still prints what was asked for, because reading is allowed.
It cannot save how far the agent has read, so it prints one line saying so and the same output
counts as unread next time. `side wait` works too. What asks Herdr, tmux or kitty needs the
socket and fails or knows less: `side screen`, `side send`, `side tell`, and whether a shell is
still open in `side ls`. The digest and the notes typed by the side shell are not affected: the
prompt hook and the side shell run outside the sandbox.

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

What follows says what was tested and how. Most of it ran against real programs on a virtual X
display (Xvfb, with software GL), with private sockets and temporary folders, so that nothing
touched a running desktop. `docs/testing.md` shows how to repeat that. What is listed as not
tried was not tried.

- A bare terminal emulator other than kitty cannot run the agent and the side shell by itself.
  Something has to read the shell's screen and type into the agent's terminal, and a plain
  terminal emulator with no remote control can do neither. It can only show a Herdr core's
  terminal, in a new window `side` opens and then cannot find again.
- Plain terminal window: `side` guesses no terminal. A Herdr terminal has the core's environment,
  not the one of the window you see it in, and `TERM_PROGRAM=ghostty` is also what the Herdr app
  sets. Name the terminal with `SIDE_TERMINAL`, `terminal` in the config file or `TERMINAL`, or
  use the value `detect`. `detect` is one step: it needs an `hc attach <the agent's terminal>`
  running now, and finds nothing for a terminal that no window shows. The window is never found
  again: a side shell already running only gets the attach command, even if its window was closed,
  unless you pass `--window`, which opens another.
  Tried for real on a virtual X display with an isolated Herdr core: kitty 0.49 and Ghostty 1.4.0
  each opened a window that ran `hc attach` on the side shell, when named with `SIDE_TERMINAL` or
  in the config file. For kitty the test also saw the shell's output in the window; for Ghostty
  only that the window ran `hc attach` and stayed attached. `detect` found kitty and found
  Ghostty, each from a window of its own that the test started and attached to the agent's
  terminal, and it turned the Nix-wrapped names (`.kitty-wrapped`, `.ghostty-wrapped`) into plain
  program names. On a real X desktop, with a Claude Code session in a Herdr terminal shown in
  Ghostty and the app closed, `SIDE_TERMINAL=ghostty side new` opened a Ghostty window, a failed
  command there reached the agent, and `side 1` opened no second window. Not tried: Wayland,
  `detect` on a real desktop, `i3-sensible-terminal`, the `{}` placeholder
  with a real terminal, and a multiplexer or ssh login as the thing `detect` must refuse (that is
  only covered by unit tests with a made-up `/proc`). Only the programs listed under detect are
  refused: an `hc attach` run under another program that keeps a terminal of its own can make
  `detect` take that program for the terminal.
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
  - On Herdr, `hc send` holds a message while the agent's input box has a draft. If you quit
    Claude during that hold, the message is not typed at the shell left behind: `side` sends
    with `hc send --if`, which types only while the terminal still has an agent's status. The
    side shell then says the message was not delivered, and a failed command stays in the
    digest for the next prompt. This relies on Herdr reporting a status for the agent,
    as it does for Claude Code. When `side` has just seen Claude in front and Herdr then
    reports no status, Claude quit in between and nothing is typed. A program `side` could not
    recognize, and that Herdr reports no status for, is sent to without that guard.
  - `side digest` compares the session id the prompt hook reports with the one recorded for the
    terminal. When they differ, the digest starts with one line saying a new session began in this
    terminal and that what follows was recorded before its first prompt, with the first eight
    characters of the earlier id. The commands, failures and `tell` messages are all still listed.
    `/clear` starts a new session. Whether `claude --resume` keeps its id was not checked; if it
    does not, the line shows up on the first prompt after a resume, which is true but not needed.
    Resuming the same session in the same terminal gives no line. The terminal remembers the last
    few session ids it ran, and an id it has run before gives no line either: a nested `claude -p`
    run uses its own id for a prompt, and the session it interrupted must not look new when it comes
    back. The cost is that going back to an older session (`--resume`) after another one has run is
    not noticed, and the records in between are shown to it without the line.
- `side fork` copies the session that last received a prompt in the agent's terminal, found by the
  hook. After `/clear` it names the old session until the next prompt. A nested `claude -p` run
  from the agent's terminal overwrites that record; unset `HC_TERMINAL_ID`
  (`TMUX_PANE` on tmux, `KITTY_WINDOW_ID` on kitty) for such a call.
  Quitting Claude in the fork closes its pane. An agent that starts a fork cannot pass
  `--permission-mode auto`.
- Herdr app: `--right`, `--down` and `--tab` go through `herdr-app do terminal.keep --place`,
  which the app's own command list says takes right, down and tab. `side --down` was run in the
  live app and opened the shell below. The rule that an app which does not show the agent's
  terminal counts as absent was not run against a live app window. It was tested with unit tests
  and with a stand-in for `herdr-app`: one that says it has no window, and one that lists a window
  with another terminal in it.
- tmux: it has been used with a real Claude Code session in the default mode, where notes wait
  for the digest. `--right`, `--down` and `--tab`, and the refusal of `--window`, were tested
  against a private tmux server, not a real session. `--push` has only been run against a stand-in
  for the agent, so whether a line break typed with `send-keys` acts as a newline in Claude's input
  box is assumed, not checked. Codex was not tried. tmux inside a Herdr terminal with a real
  session was not tried since tmux became the choice there. Only tmux 3.7b was tested; the
  commands used need 3.0 or later. Pane ids start at `%0` on every server and again after a
  restart, so each tmux server, and each run of one, keeps its own spools.
- kitty: used with a real Claude Code session for `side --tab`, `side new --push --tab`, `tell`, a
  pushed failure that submitted in the input box, and `side output --unread`. The rest of kitty was
  tested only on a virtual display, with kitty 0.49, alone and with an isolated Herdr core, and with
  a stand-in for `herdr-app` in the tests of which viewer is chosen. That covers `--right`,
  `--down`, `--tab` and `--window`, the `tall` layout that refuses a split and the command it
  prints, and the same command run to fix it. Text is typed as it is: a line break acts as Enter or
  a new line, and other control characters reach the window raw, as with tmux's `send-keys`. The side shell's window starts with kitty's environment plus what `side` names, as a
  tmux pane starts with the server's. `side screen --lines L` gets the whole history from kitty and
  keeps the screen and the L lines above it. The side shell's hook does not read kitty's screen, so
  for a command the recorder kept nothing of, `side output` has no fallback. A window `side` opens
  over Herdr runs `hc attach` with kitty's environment plus the `HC_SESSION`, `HC_SOCKET` and
  `XDG_RUNTIME_DIR` that `side` has, so it reaches the same core as `side`. If kitty's layout
  changes between the check and the launch, the kitty viewer over Herdr can still fail after the
  shell was started. Without a flag that leaves the shell running with no window; with a place
  flag the shell is ended again.
- Which viewer shows the agent's Herdr terminal: a kitty window running a bare `hc attach`, which
  asks which terminal to show, names none, so `side` cannot tell what it shows and does not
  guess. `side` cannot see which window has the focus in the Herdr app, so when both show the
  terminal and kitty's window does not have the focus, the app is used. A window you opened by
  hand with `hc attach <terminal>` is matched to its core through `/proc`, so off Linux only a
  window that `side` opened is found.
- `side config`: `set` and `unset` were tested by unit tests on temporary files (comments,
  multi-line arrays, dotted keys, a missing file, CRLF line endings, Unicode line separators, a
  value that is not UTF-8, a planted link) and through the real command line in one integration
  test. They replace a symlinked `config.toml` with a plain file. The comment left by `unset` can
  look stray. Two `side config set` run at the same moment take turns, through a lock on the
  config folder; an editor saving the file at that moment is not held back by it. A terminal that
  fails to start after the shell started leaves the shell running and `side` exits with 0, unless
  `--window` asked for it.
- The plugin has been used from a local checkout added as a marketplace, where its hook and its
  skill were seen working. Installing it from the GitHub marketplace has not been tried, and the
  held-tells band under Herdr is untested.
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
points into the test's own folder, so no test reaches your kitty. A terminal that `side` starts
itself gets a private Xvfb display, with `WAYLAND_DISPLAY` and the session bus removed and a
variable naming the test's folder; afterwards the helper ends every process that carries that
variable. The test process itself, and the unit tests, run with `DISPLAY` and `WAYLAND_DISPLAY`
removed. The Ghostty tests run when `ghostty` is on `PATH` (the dev shell does not supply it).
Each helper checks that what it is about to stop lives in its own temporary folder.

To repeat any of this by hand, with real kitty, Ghostty, tmux and Herdr terminals on a private
display and no person at the screen, see [docs/testing.md](docs/testing.md).

## Licence

MIT. See `LICENSE`.
