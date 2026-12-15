---
name: side-shell
description: How to work with the user's side shell (the `side` command) and explain its setup. Use when a prompt carries side shell lines ("Commands run in the side shell", "Running in the side shell now", a message "from the side shell"), when the user runs or mentions `side`, `side new`, `side fork`, `cfork` or `tell`, when `side` prints a line you need to explain (a place passed over, no window opened, already running), or when the user asks how to set up or configure where side shells open.
---

# The side shell

A side shell is a zsh the user opens beside your terminal with `side`. The user types commands
there; you see what ran. It is their shell, shown on their screen. You read it and, when asked,
type into it.

Full reference: `side --help`. Current settings: `side config`.

## What reaches you, and what to do with it

- At each prompt a hook adds the commands run since the last one, with exit code, duration
  and folder, and the command still running, if any. It does not include their output.
- To read output: `side output --unread` prints what those commands printed and marks it
  read. `side output --last K` prints the last K. `--peek` leaves it unread. A long output is cut
  to its end, with the path of a file that holds all of it.
- For a command still running, `side wait` blocks until it ends, then prints the exit code and
  the end of the output. `side screen` shows the screen as it is now, also for a full-screen
  program.
- A failed command arrives as a message from the side shell, either at once or with the next
  prompt (see "Why a result came late").
- `tell` is the user sending you a result or a note from the side shell on purpose. Treat it
  as a message from the user.
- With several shells, `side ls` lists them; `--shell N` picks one.

Read the output before you answer about a command: the prompt lines carry only its exit code.

## What you may do

- Read: `side ls`, `side output`, `side screen`, `side wait`, `side config`. These change
  nothing on the user's screen.
- Type into the shell with `side send TEXT` only when the user asks you to run something there.
  If a command is running, it receives the text.
- Opening a shell or a fork (`side`, `side new`, `side N`, `side fork`, `cfork`) puts a pane, tab
  or window on the user's screen. Do it when the user asks.
- Do not change the user's terminal layout, config file or environment to make `side` behave
  differently unless they ask. Say what would change it and let them choose.

## Reading the lines `side` prints

| Line | Meaning |
| --- | --- |
| `side shell 2 (t8) opened to the right in the Herdr app.` | Opened and visible. The text says where: to the right, below, in a new tab, in a new window. |
| `side shell 1 (t8) focused in kitty.` | It was already open; `side` only moved the focus. |
| `down not possible here (...)`, before an "opened" line | A place was passed over and the next one was used. Not an error. The brackets give the reason. |
| `side: --down not possible here (...)`, exit code 1 | A place flag is a demand. It could not be met, and no shell was started. |
| `To split, run: kitty @ --to ... goto-layout ... splits` | kitty's current layout cannot split. `side` never switches it. The command is for the user to run if they want splits. |
| `started with no window. Attach it with:` and a command | The shell is running but nothing shows it. The command on the next line shows it in any terminal. |
| `is already running (...). side did not open a window for it this time.` | Normal under a plain terminal window, where `side` cannot tell whether a window still shows the shell. The line names how to see it. |
| `window not possible here (no terminal set).` | No terminal program is configured for new windows. See "Setting it up". |
| `detect found no ... running; a bare hc does not say which terminal it shows` | `terminal = "detect"` only works when the user's terminal was started as `hc attach <terminal>`. Opened with a bare `hc`, it cannot be detected: name the program instead. |
| `side: this terminal is not one side can work in.` | The agent was not started under Herdr, tmux or kitty with remote control, so there is nowhere to put a shell. Nothing was started. The user restarts the agent in one of those; a plain terminal alone is not enough. |
| `side: unknown option --bottom. Places are ...` | Not a flag. The places are `--right`, `--down`, `--tab`, `--window`. |

When one of these puzzles the user, explain it from this table and from `side config`. Do not go
looking through processes or source code first: the line and the settings almost always say why.

## The setups

`side` works out the setup from the environment. Which one applies decides what is possible.

| Setup | Failures reach you at once | `--right`, `--down` | `--tab` | `--window` | Needs |
| --- | --- | --- | --- | --- | --- |
| Herdr app | yes | yes | yes | no | nothing |
| tmux | only with `--push` | yes | yes (a tmux window) | no | nothing |
| kitty | only with `--push` | in the `splits` layout | yes | yes | remote control turned on |
| kitty showing a Herdr core | yes | in the `splits` layout | yes | yes | remote control turned on |
| A plain terminal window showing a Herdr core | yes | no | no | yes | a terminal named |

To tell which one you are in: `HC_TERMINAL_ID` set means Herdr, `TMUX_PANE` tmux,
`KITTY_WINDOW_ID` kitty. Under Herdr, the line `side` prints when it opens a shell names what
shows it (the Herdr app, kitty, or a new window of some terminal).

### Why a result came late

Under Herdr, a message for you is held back while the user's input box has a half-typed draft,
and typed when the box is empty. tmux and kitty cannot see a draft, so there nothing is typed
into your terminal: failures and `tell` messages wait for the next prompt. A shell opened with
`--push`, or `SIDE_PUSH=1`, types them at once all the same; `tell -p` does it for one message.

## Setting it up

Settings live in `~/.config/side/config.toml` (under `XDG_CONFIG_HOME` if set). The user changes
them with `side config set KEY VALUE` and `side config unset KEY`; `side config` shows each value
and where it comes from.

- Where shells open: with no flag `side` tries right, down, tab, window and takes the first
  that works. `side config set preferred_place tab,right` puts places in front of that order. It
  is a preference, so a place that cannot be done is passed over without an error. A flag on one
  call (`side new --down`) is a demand.
- The terminal for a new window is used only in the plain-terminal setup. It comes from
  `SIDE_TERMINAL`, then `terminal` in the config, then `TERMINAL`. `side` does not guess one.
  `side config set terminal ghostty` (or kitty, foot, ...) names it. `detect` finds it only from
  a running `hc attach <your terminal>`.
- Never a new window: `side config set open_window false`, or `--no-window` for one call.
- kitty needs `allow_remote_control socket-only` and a `listen_on unix:/tmp/kitty-{kitty_pid}` line
  in `kitty.conf`. Splits need the tab to be in the `splits` layout.
- Results at once in tmux or kitty: `side new --push`, or `SIDE_PUSH=1` where the agent
  starts.
- Herdr app keys: `side mods install` copies the app mods and prints the key bindings to add.

When the user asks why something opened where it did, run `side config`, name the setup they are
in, and say which rule applied. When they ask for a different behaviour, give them the one
`side config set` line or flag that does it.

## Forks

`side fork [PROMPT]` opens a new Claude session that starts as a copy of this conversation, in a
place like a side shell's. Claude Code's own `/branch` switches this terminal to the copy and
`/fork` runs the copy in the background; `side fork` puts the copy on screen beside this session.

- This session goes on untouched. The fork is a session of its own, with its own side shells
  and its own transcript. Run in a fork, `side fork` copies that fork.
- It starts in the folder this session started in, with that folder's direnv environment if
  allowed, and the same Claude profile. Other variables set only in this terminal are not
  carried over.
- `PROMPT` is the fork's first message. What follows `--` goes to `claude` as written.
- `cfork` is the same with a tab tried first. The place flags work as for a side shell.
- With `--notify`, under Herdr, you are told when the fork is blocked, failed or has exited.
  tmux and kitty have no such notice.
- "no Claude session seen in this terminal yet" means the hook has not seen a prompt here: the
  user sends one prompt, then forks.

When the user wants to try another approach or ask a side question without filling this thread,
suggest `side fork` or `cfork`. Open one yourself only when they ask.
