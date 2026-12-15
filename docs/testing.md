# Testing side against real terminals

This page shows how to run `side` against real kitty, Ghostty, tmux and Herdr terminals with no
person at the screen and without touching the desktop you work on. Anyone can repeat it, and so
can an agent in a later session.

Every command here was run, in this order, in one shell, and it worked as written. What did not
work, or was not tried, is in the last section. Programs print addresses such as `t1`, `t2` and
window ids that differ from run to run, so the output shown is an example.

## The rule

Start nothing that is not private, and stop only what you started. A machine that runs these
commands may also run a real tmux server, a real Herdr core and app, and a real kitty, with
someone's work in them. So everything below runs in a clean environment (`env -i`) that has:

- a private X display (Xvfb), so no window reaches a real screen, and no `WAYLAND_DISPLAY`;
- no session bus address, so Ghostty cannot reach a real desktop session;
- its own `HOME` and `XDG_*` folders, so `hc` and `herdr-app` find a core and a window in a
  temporary folder, never the real ones;
- its own sockets, in the same folder: tmux's, kitty's, and the Herdr core's;
- `SIDE_KITTY_SOCKETS` pointing into that folder, so `side` never looks for kitty sockets where a
  real kitty keeps its own;
- a mark, `SIDE_ITEST_DISPLAY=<the folder>`, in the environment of everything started, so that
  clean-up can find exactly those processes and no others.

Never run `tmux kill-server`, `hc server stop`, `kitty @` or `herdr-app` without the `priv`
function defined below, and never point them at a socket you did not create.

## What the integration suite starts

`scripts/integration-tests` runs the tests in `tests/integration`. They use the helpers in
`tests/integration/support.py`, each of which starts one private program inside a fresh
temporary folder and stops only that one:

| Helper | What it starts | How it is kept apart |
| --- | --- | --- |
| `private_tmux()` | a tmux server | `-S <folder>/tmux.sock -f /dev/null`, with `TMUX`, `TMUX_TMPDIR` and `TMUX_PANE` removed |
| `isolated_herdr()` | a Herdr core, started by the first `hc run` | its own `HC_SESSION`, and `HOME` and every `XDG_*` folder inside the folder; the runtime folder path is kept short enough for a socket |
| `headless_kitty()` | kitty on its own Xvfb display, through `xvfb-run` | remote control on a socket `kitty-{kitty_pid}` in the folder, `WAYLAND_DISPLAY` removed, `SIDE_KITTY_SOCKETS` pointing into the folder |
| `private_display()` | an Xvfb display for a terminal that `side` starts itself (Ghostty, kitty) | `WAYLAND_DISPLAY`, the session bus and every kitty variable removed, a mark naming the folder, and on the way out every process carrying the mark is ended, then the display |

Before any `kill-server` or `hc server stop`, a helper asserts that what it is about to stop lives
inside its own folder. The test process and the unit tests run with `DISPLAY` and
`WAYLAND_DISPLAY` removed. `herdr-app` is never started: the tests put a stand-in script called
`herdr-app` on `PATH` (one that says there is no window, or one that lists a window showing
another terminal), because no helper starts the real app.

Run them where Unix sockets are allowed. In an agent sandbox that blocks sockets, run them with
the sandbox off. Read the whole summary: do not cut it with `head` or `tail`.

```sh
scripts/integration-tests -k ConfigCommand
```

```text
Ran 3 tests in 0.7s

OK
```

`-k` takes a part of a test name. Classes: `ConfigCommandTests`, `HerdrSideShellTests`,
`KittyViewerTests`, `KittyHostTests`, `KittyTallLayoutTests`, `TerminalWindowTests` and
`TmuxSideShellTests`. The whole suite takes a few minutes.

## Set up a work folder

Run this in `nix develop` from the repository root. The dev shell supplies the pinned `kitty`,
`tmux`, `xvfb-run` and `jq`. Ghostty is not in it: it has to be on your `PATH`, which is where
`side` and the tests expect it too. `hc` comes from your own Herdr install, the same as for the
tests.

```sh
REPO=$PWD
S=$(mktemp -d /tmp/side-hand-XXXXXX)
echo "$S"
mkdir -p "$S"/{home,run,state,config,data,cache,bin}
chmod 700 "$S/run"
```

Use `/tmp`, not a long `TMPDIR`: a Unix socket path is at most 107 bytes, and the Herdr core's
runtime folder path must stay under 48.

`$S/bin/side` runs this checkout's code, as the integration tests' `write_side_command` does:

```sh
cat > "$S/bin/side" <<EOF
#!/bin/sh
exec python3 -c 'import sys; sys.path.insert(0, "$PWD/src"); from side_shell.cli import main; sys.exit(main())' "\$@"
EOF
chmod +x "$S/bin/side"
```

`env.sh` holds `priv`, a function that runs a command in the clean environment. It reads the
display's name from a file that a later step writes, so it can be defined first. In a new shell,
`cd` to the repository root, enter `nix develop`, and run `. /tmp/side-hand-XXXXXX/env.sh` again.

```sh
{
  echo "S=$S"
  echo "REPO=$REPO"
  cat <<'EOF'
# Run a command until it succeeds, for up to twenty seconds.
waitfor() { for _ in $(seq 100); do "$@" >/dev/null 2>&1 && return 0; sleep 0.2; done; return 1; }
priv() {
  env -i PATH="$S/bin:$PATH" HOME="$S/home" XDG_RUNTIME_DIR="$S/run" \
    XDG_STATE_HOME="$S/state" XDG_CONFIG_HOME="$S/config" XDG_DATA_HOME="$S/data" \
    XDG_CACHE_HOME="$S/cache" HC_SESSION=hand SIDE_KITTY_SOCKETS="$S/kitty-*" \
    DISPLAY="$(sed -n 1p "$S/display" 2>/dev/null)" \
    XAUTHORITY="$(sed -n 2p "$S/display" 2>/dev/null)" \
    LIBGL_ALWAYS_SOFTWARE=1 GDK_BACKEND=x11 KITTY_DISABLE_WAYLAND=1 \
    SIDE_ITEST_DISPLAY="$S" "$@"
}
EOF
} > "$S/env.sh"
. "$S/env.sh"
```

Everything below that starts or talks to a program goes through `priv`. `env -i` drops the rest of
your environment, which is what removes `HC_TERMINAL_ID`, `KITTY_*`, `TMUX*`, the session bus and
the real `DISPLAY`.

## A private display

This is `private_display()` by hand. `xvfb-run -a` picks a free display number and an
authority file, and the shell it runs writes both to `$S/display` and then holds the display open.
The mark is set here too, because `priv` cannot be used before the display exists.

```sh
env -i PATH="$PATH" HOME="$S/home" SIDE_ITEST_DISPLAY="$S" setsid xvfb-run -a \
  -s "-screen 0 1600x900x24" \
  sh -c 'printf "%s\n%s\n" "$DISPLAY" "$XAUTHORITY" > "$1.tmp" && mv "$1.tmp" "$1" && exec sleep infinity' \
  sh "$S/display" </dev/null >/dev/null 2>&1 &
waitfor test -e "$S/display"
cat "$S/display"
```

```text
:99
/tmp/xvfb-run.XXXXXX/Xauthority.XXXXXX
```

`xvfb-run -a` takes the first free display number from 99 up, so it is never a display that is in
use. `ls /tmp/.X11-unix` shows the ones that exist.

## kitty with remote control

This is `headless_kitty()` by hand, on the display above. `--config NONE` ignores your
`kitty.conf`. Remote control is on, and the socket is named as the recommended config names it,
`kitty-{kitty_pid}`, inside `$S`. `splits,tall` is enabled so that a test can switch the layout;
`splits` comes first, so it is the starting layout.

```sh
priv setsid kitty --config NONE -o allow_remote_control=yes -o enabled_layouts=splits,tall \
  --listen-on "unix:$S/kitty-{kitty_pid}" </dev/null >/dev/null 2>&1 &
waitfor sh -c 'ls "$1"/kitty-*' sh "$S"
K=unix:$(ls "$S"/kitty-*)
waitfor priv kitty @ --to "$K" ls
echo "$K"
```

`kitty @ --to "$K"` talks to this kitty and no other. `ls` prints the windows as JSON; this `jq`
line shows the layout of each tab and what each window runs:

```sh
priv kitty @ --to "$K" ls | jq -r '.[] | "os-window \(.id)", (.tabs[] | "  tab \(.id) \(.layout): \([.windows[] | "\(.id)=\(.cmdline[-2:] | join(" "))"] | join(", "))")'
```

```text
os-window 1
  tab 1 splits: 1=/run/current-system/sw/bin/zsh
```

## An isolated Herdr core, with a terminal attached

The first `hc run` starts a core for the session `hand`, with its sockets in `$S/run`. The agent
is `cat`, as in the tests: whatever is typed into it shows on its screen. A second agent and a
third are for the terminal-window tests below.

```sh
A=$(priv hc run --bg --json --name agent -- cat | jq -r .address)
A2=$(priv hc run --bg --json --name agent2 -- cat | jq -r .address)
A3=$(priv hc run --bg --json --name agent3 -- cat | jq -r .address)
echo "$A $A2 $A3"
priv hc ls --table
```

```text
t1 t2 t3
      NAME    AGENT  WHERE             STATUS
○ t1  agent   cat    place-and-config  running
○ t2  agent2  cat    place-and-config  running
○ t3  agent3  cat    place-and-config  running
```

Show the first agent's terminal in a kitty window, as a person would have it open. `launch`
prints the new window's id. The window starts with kitty's environment, which is the private one:

```sh
priv kitty @ --to "$K" launch --type=os-window hc attach "$A"
sleep 2
```

Show the second agent's terminal in Ghostty. It has no remote control, so the only way to see
what it shows is the process list and a screenshot (see below). Ghostty starts a private
`dbus-daemon` and a few `xdg-desktop-portal` processes on this display; they carry the mark, so
clean-up ends them.

```sh
priv setsid ghostty -e hc attach "$A2" </dev/null >"$S/ghostty.log" 2>&1 &
sleep 5
head -1 "$S/ghostty.log"
```

```text
info: ghostty version=1.4.0
```

## Run `side` as the agent

`side` finds the agent's terminal in `HC_TERMINAL_ID`. Setting it by hand for one command, with
`priv env`, is the same as typing `side` in that terminal. Run it from the work folder so that
the side shell starts there:

```sh
cd "$S/home"
priv env HC_TERMINAL_ID="$A" side
```

```text
side shell 1 (t4) opened to the right in kitty.
```

It found the kitty because the window runs `hc attach` for this core, through the sockets that
`SIDE_KITTY_SOCKETS` names. The other places, and what `side` says to flags it refuses:

```sh
priv env HC_TERMINAL_ID="$A" side
priv env HC_TERMINAL_ID="$A" side new --down
priv env HC_TERMINAL_ID="$A" side new --tab
priv env HC_TERMINAL_ID="$A" side new --window
priv env HC_TERMINAL_ID="$A" side --bottom; echo "exit $?"
priv env HC_TERMINAL_ID="$A" side --frob; echo "exit $?"
priv env HC_TERMINAL_ID="$A" side --tab --window; echo "exit $?"
```

```text
side shell 1 (t4) focused in kitty.
side shell 2 (t5) opened below in kitty.
side shell 3 (t6) opened in a new tab in kitty.
side shell 4 (t7) opened in a new window in kitty.
side: unknown option --bottom. Places are --right, --down, --tab, --window. See side --help.
exit 2
side: unknown option --frob. See side --help.
exit 2
side: --tab and --window cannot be used together: one place per call
exit 2
```

### kitty's layout

`side` never changes kitty's layout. Switch the agent's tab to `tall`, where a split is not
possible, and ask for one:

```sh
W=$(priv kitty @ --to "$K" ls | jq -r '.[].tabs[].windows[] | select(.cmdline[-1] == "'"$A"'") | .id')
priv kitty @ --to "$K" focus-window --match id:$W
priv kitty @ --to "$K" goto-layout --match window_id:$W tall
priv env HC_TERMINAL_ID="$A" side new --right; echo "exit $?"
priv env HC_TERMINAL_ID="$A" side new
```

```text
side: --right not possible here (kitty layout tall). To split, run: kitty @ --to unix:/tmp/side-hand-XXXXXX/kitty-NNNN goto-layout splits
exit 1
right and down not possible here (kitty layout tall).
To split, run: kitty @ --to unix:/tmp/side-hand-XXXXXX/kitty-NNNN goto-layout splits
side shell 5 (t8) opened in a new tab in kitty.
```

The demand failed and started nothing. With no flag, `side` passed over the splits and opened a
tab. The hint works from any window. Run it, after going back to the agent's tab, and the split
works:

```sh
priv kitty @ --to "$K" focus-window --match id:$W
priv kitty @ --to "$K" goto-layout splits
priv env HC_TERMINAL_ID="$A" side new --right
```

```text
side shell 6 (t9) opened to the right in kitty.
```

(For kitty as the host, the printed command has `--match window_id:N` and so works on the
agent's own tab. That case is further down.)

### Which program and which kitty: the variables

`SIDE_HOST` and `SIDE_VIEWER` force the choice that `side` otherwise makes from the environment,
and `SIDE_KITTY_SOCKET` or `KITTY_LISTEN_ON` names one kitty outright:

```sh
priv env HC_TERMINAL_ID="$A" SIDE_HOST=herdr SIDE_VIEWER=kitty SIDE_KITTY_SOCKET="$K" side new --tab
```

```text
side shell 7 (t10) opened in a new tab in kitty.
```

## A plain terminal window

`SIDE_VIEWER=terminal` forces the viewer that opens a new window of a terminal program. With no
terminal set, `side` does not guess:

```sh
priv env HC_TERMINAL_ID="$A2" SIDE_VIEWER=terminal side new
```

```text
window not possible here (no terminal set).
Set one with `side config set terminal <program>`, the SIDE_TERMINAL or TERMINAL variable, or the value detect.
side shell 1 (t11) started with no window. Attach it with:
hc attach t11
```

Name Ghostty, and then let `side` find the terminal itself. `detect` looks for an `hc attach` for
the agent's terminal, and the emulator above it. The second agent is shown in Ghostty, the first
in kitty, the third nowhere:

```sh
priv env HC_TERMINAL_ID="$A2" SIDE_VIEWER=terminal SIDE_TERMINAL=ghostty side new
sleep 3
priv env HC_TERMINAL_ID="$A2" SIDE_VIEWER=terminal SIDE_TERMINAL=detect side new
sleep 3
priv env HC_TERMINAL_ID="$A" SIDE_VIEWER=terminal SIDE_TERMINAL=detect side new
priv env HC_TERMINAL_ID="$A3" SIDE_VIEWER=terminal SIDE_TERMINAL=detect side new
```

```text
side shell 2 (t12) opened in a new Ghostty window.
side shell 3 (t13) opened in a new Ghostty window.
side shell 8 (t14) opened in a new kitty window.
window not possible here (detect found no `hc attach t3` running; a bare `hc` does not say which terminal it shows).
Set one with `side config set terminal <program>`, the SIDE_TERMINAL or TERMINAL variable, or the value detect.
side shell 1 (t15) started with no window. Attach it with:
hc attach t15
```

The window is a real Ghostty or kitty window on the private display. Places a plain terminal
cannot give are refused, `--no-window` only prints the command, and `TERMINAL` is the last place
to look:

```sh
priv env HC_TERMINAL_ID="$A2" SIDE_VIEWER=terminal SIDE_TERMINAL=ghostty side new --right; echo "exit $?"
priv env HC_TERMINAL_ID="$A2" SIDE_VIEWER=terminal SIDE_TERMINAL=ghostty side new --no-window
priv env HC_TERMINAL_ID="$A2" TERMINAL=ghostty side new
sleep 3
```

```text
side: --right not possible here (a plain terminal window cannot open a split to the right).
exit 1
No window opened (--no-window).
side shell 4 (t16) started with no window. Attach it with:
hc attach t16
side shell 5 (t17) opened in a new Ghostty window.
```

The last one has no `SIDE_VIEWER`. `side` chose the plain terminal window on its own, because the
Herdr core has no app window (the real `herdr-app` says so, since its window would be in `$S`),
no kitty shows the second agent, and the display exists.

`open_window = false` in the config file turns windows off for every call, and `--window` still
opens one for a single call:

```sh
priv side config set open_window false
priv env HC_TERMINAL_ID="$A2" SIDE_VIEWER=terminal SIDE_TERMINAL=ghostty side new
priv env HC_TERMINAL_ID="$A2" SIDE_VIEWER=terminal SIDE_TERMINAL=ghostty side new --window
priv side config unset open_window
sleep 3
```

```text
Set open_window = false in /tmp/side-hand-XXXXXX/config/side/config.toml.
No window opened (open_window = false in /tmp/side-hand-XXXXXX/config/side/config.toml).
side shell 6 (t18) started with no window. Attach it with:
hc attach t18
side shell 7 (t19) opened in a new Ghostty window.
Removed open_window from /tmp/side-hand-XXXXXX/config/side/config.toml.
```

### A stand-in for the Herdr app

No helper starts the real Herdr app, so none is started here. A script called `herdr-app` first
on `PATH` plays it. This one lists a window that shows another terminal, `t99`, and not the
agent's. An app that does not show the agent's terminal counts as absent. Keep `$S/bin` in the
`PATH` you pass: without it, `side` resolves to whatever `side` your profile has installed, which
may be an older one with none of the places:

```sh
mkdir -p "$S/fake"
cat > "$S/fake/herdr-app" <<'EOF'
#!/bin/sh
echo '{"spaces": [{"tabs": [{"terminals": [{"terminal": "t99", "pane": "p1"}]}]}]}'
EOF
chmod +x "$S/fake/herdr-app"
priv env PATH="$S/fake:$S/bin:$PATH" HC_TERMINAL_ID="$A3" side new
priv env PATH="$S/fake:$S/bin:$PATH" HC_TERMINAL_ID="$A3" side new --right; echo "exit $?"
```

```text
window not possible here (no terminal set).
Set one with `side config set terminal <program>`, the SIDE_TERMINAL or TERMINAL variable, or the value detect.
side shell 2 (t1b) started with no window. Attach it with:
hc attach t1b
side: --right not possible here (a plain terminal window cannot open a split to the right).
exit 1
```

With no display, as in an ssh login, nothing can open a window. Taking `DISPLAY` away from one
command shows it:

```sh
priv env -u DISPLAY -u XAUTHORITY HC_TERMINAL_ID="$A3" side new
```

```text
No Herdr app window to show it in.
side shell 3 (t1c) started with no window. Attach it with:
hc attach t1c
```

## tmux

A private server, on a socket in `$S`. The agent is a pane running `cat`. `TMUX` and `TMUX_PANE`
make a process act as if it were typed in that pane:

```sh
T() { priv tmux -S "$S/tmux.sock" -f /dev/null "$@"; }
T new-session -d -s agent -x 200 -y 24 cat
P=$(T list-panes -t agent -F '#{pane_id}')
TP=$(T display-message -p '#{pid}')
T display-message -p '#{socket_path}'
tm() { priv env TMUX="$S/tmux.sock,$TP,0" TMUX_PANE="$P" side "$@"; }
tm
tm new --down
tm new --tab
tm 3
tm --window; echo "exit $?"
T list-panes -s -t agent -F 'window #{window_index} #{pane_id} #{pane_width}x#{pane_height} #{@side_name}'
T send-keys -t "$P" 'hello from tmux' Enter
sleep 1
T capture-pane -p -t "$P" | grep hello
```

```text
/tmp/side-hand-XXXXXX/tmux.sock
side shell 1 (%1) opened to the right in tmux.
side shell 2 (%2) opened below in tmux.
side shell 3 (%3) opened in a new window in tmux.
side shell 3 (%3) focused in tmux.
side: --window not possible here (tmux cannot open a new OS window).
exit 1
window 0 %0 100x12
window 0 %2 100x11 side-%0-2
window 0 %1 99x24 side-%0
window 1 %3 200x24 side-%0-3
hello from tmux
hello from tmux
```

`--no-window` is accepted here too, and a place named in the config that tmux cannot do is
passed over with a line (the config file is shown in the next section):

```sh
tm new --no-window
priv side config set preferred_place window,tab,right
tm new
priv side config unset preferred_place
T kill-server
```

```text
side shell 4 (%4) opened to the right in tmux.
Set preferred_place = ["window", "tab", "right"] in /tmp/side-hand-XXXXXX/config/side/config.toml.
window not possible here (tmux cannot open a new OS window).
side shell 5 (%5) opened in a new window in tmux.
Removed preferred_place from /tmp/side-hand-XXXXXX/config/side/config.toml.
```

The `kill-server` is the private server, named by `-S`; it is safe to run only through `T`.

## kitty as the host

Here the agent itself runs in a kitty window, so `side` finds kitty from `KITTY_WINDOW_ID` and
`KITTY_LISTEN_ON`, which kitty sets in the window. `launch` runs a command in a new window; put
the private `side` first on its `PATH`:

```sh
W=$(priv kitty @ --to "$K" launch --type=tab --env "PATH=$S/bin:$PATH" \
  sh -c 'side; side new --down; side new --tab; exec cat')
sleep 4
priv kitty @ --to "$K" get-text --match id:$W --extent all | grep -v '^$'
```

```text
side shell 1 (11) opened to the right in kitty.
side shell 2 (12) opened below in kitty.
side shell 3 (13) opened in a new tab in kitty.
```

In this case the hint for a refused split names the agent's own window:

```sh
priv kitty @ --to "$K" goto-layout --match window_id:$W tall
W2=$(priv kitty @ --to "$K" launch --type=window --match id:$W --env "PATH=$S/bin:$PATH" \
  sh -c 'side new --right; exec cat')
sleep 3
priv kitty @ --to "$K" get-text --match id:$W2 --extent all | grep -v '^$'
```

```text
side: --right not possible here (kitty layout tall). To split, run: kitty @ --to unix:/tmp/side-hand-XXXXXX/kitty-NNNN goto-layout --match window_id:14 splits
```

## The config file

`priv` sets `XDG_CONFIG_HOME` to `$S/config`, so `side config` reads and writes a file in the work
folder and never yours:

```sh
priv env SIDE_TERMINAL=detect side config
priv side config set preferred_place down,right,tab
priv side config set terminal "ghostty --title=side"
priv side config set open_window false
priv side config
cat "$S/config/side/config.toml"
priv side config set preferred_place bogus; echo "exit $?"
priv side config set nokey 1; echo "exit $?"
priv side config unset terminal
priv side config unset terminal
priv side config unset open_window
priv side config unset preferred_place
```

```text
/tmp/side-hand-XXXXXX/config/side/config.toml
terminal = "detect"  (environment, SIDE_TERMINAL)
open_window = true  (default)
preferred_place = []  (default)
Set preferred_place = ["down", "right", "tab"] in /tmp/side-hand-XXXXXX/config/side/config.toml.
Set terminal = "ghostty --title=side" in /tmp/side-hand-XXXXXX/config/side/config.toml.
Set open_window = false in /tmp/side-hand-XXXXXX/config/side/config.toml.
/tmp/side-hand-XXXXXX/config/side/config.toml
terminal = "ghostty --title=side"  (file)
open_window = false  (file)
preferred_place = ["down", "right", "tab"]  (file)
preferred_place = ["down", "right", "tab"]
terminal = "ghostty --title=side"
open_window = false
side: `preferred_place` must be a place or a list of places (right, down, tab, window)
exit 1
side: unknown setting nokey. Settings: terminal, open_window, preferred_place.
exit 1
Removed terminal from /tmp/side-hand-XXXXXX/config/side/config.toml.
terminal is not set in /tmp/side-hand-XXXXXX/config/side/config.toml; nothing changed.
Removed open_window from /tmp/side-hand-XXXXXX/config/side/config.toml.
Removed preferred_place from /tmp/side-hand-XXXXXX/config/side/config.toml.
```

A config file in the work folder also applies to every `side` you run through `priv` after it, so
unset what you set. A stray `preferred_place` is easy to mistake for a bug: a plain `side` that
opens below instead of to the right may only be reading one.

## Looking at what happened

kitty has remote control, so `kitty @ ls` (shown above) lists the windows, and `get-text` prints
what a window shows. Type into a side shell through the core, then read it back:

```sh
priv hc send t4 'echo HELLO-$((40 + 2))' >/dev/null
sleep 1
priv hc read t4 --lines 5 | grep '^HELLO'
W4=$(priv kitty @ --to "$K" ls | jq -r '.[].tabs[].windows[] | select(.cmdline[-1] == "t4") | .id')
priv kitty @ --to "$K" get-text --match id:$W4 | grep '^HELLO'
priv hc get t4 --json | jq -c '{address,name,state}'
```

```text
HELLO-42
HELLO-42
{"address":"t4","name":"side-t1","state":"live"}
```

The first `HELLO-42` is `hc read`, the Host's view of the terminal. The second is kitty's, what
its window draws. Without the `grep`, both also show the shell's prompt, which holds your user and
host name: keep that out of anything you paste into a public place.

The core and tmux can be read the same way. `priv hc ls --table` lists every terminal in the core
and which one started it. `priv hc get t4 --json` shows one, `priv hc read <terminal>` prints its
screen, and `priv hc send <terminal> <text>` types into it. For tmux, `T list-panes -s -F ...`
(above) and `T capture-pane -p -t <pane>` do the same.

### Ghostty

Ghostty cannot be asked what its window shows. The process list is the check that a window runs
`hc attach`. This prints the marked processes that do, using the helper from
`tests/integration/support.py`:

```sh
(cd "$REPO" && python3 - "$S" "$A2" <<'EOF'
import sys
from pathlib import Path
from tests.integration.support import marked_processes
for pid in marked_processes(sys.argv[1]):
    argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    line = b" ".join(argv).decode(errors="replace").strip()
    if line.endswith(" attach " + sys.argv[2]):
        print(pid, line[:70])
EOF
)
```

```text
1323179 ghostty -e hc attach t2
1323305 hc attach t2
```

The `hc` line is the client that Ghostty started. The line above it is Ghostty running it.

### A screenshot

A screenshot of the whole virtual display needs a tool. The dev shell has none. ImageMagick's
`import` worked, from a normal profile install:

```sh
priv import -window root "$S/shot.png"
file "$S/shot.png"
```

```text
/tmp/side-hand-XXXXXX/shot.png: PNG image data, 1600 x 900, 8-bit colormap, non-interlaced
```

There is no window manager on the display, so every OS window opens at the top left corner and
they pile on top of each other. The screenshot shows the newest one. Use `kitty @ ls` and
`get-text` to look at a particular window. A screenshot of a shell also shows its prompt, with your
user and host name.

## Clean up

Stop only what you started. The core goes first, by its own name. Then every process that carries
the mark goes, through the helper the tests use. Ended this way, `xvfb-run` leaves behind a small
folder with the display's key file, so that goes too (the `case` checks that it is a folder
`xvfb-run` made, the one named in `$S/display`). Last goes the work folder:

```sh
cd "$REPO"
priv hc server stop
python3 - "$S" <<'EOF'
import sys
from tests.integration.support import end_processes, marked_processes
pids = marked_processes(sys.argv[1])
print("ending", len(pids), "processes")
end_processes(pids)
print("left", marked_processes(sys.argv[1]))
EOF
XD=$(dirname "$(sed -n 2p "$S/display")")
case "$XD" in /tmp/xvfb-run.*) rm -rf "$XD" ;; esac
rm -rf "$S"
```

```text
{"stopped":true}
ending 23 processes
left []
```

It runs from the repository root, which is where `tests` can be imported. `marked_processes` reads
`/proc/*/environ` of your own processes for `SIDE_ITEST_DISPLAY=<folder>`, so it cannot match
anything else. Check that nothing of yours is left, and that the display is gone:

```sh
ls /tmp | grep -E 'side-hand|xvfb-run'
ls /tmp/.X11-unix
```

## What did not work, and what was not tried

- The real Herdr app was not started. No helper starts it, and a real app window would be the one
  thing that could reach a real desktop session. `--right`, `--down` and `--tab` under the app
  have not been run by hand or by the integration tests, only by unit tests and with the
  stand-ins above.
- With `enabled_layouts=splits` alone, `kitty @ goto-layout tall` fails with `The layout tall is
  unknown or disabled`. Start kitty with `splits,tall`, as above, to test a layout that refuses a
  split.
- Wayland was not tried. Everything here is X11 (Xvfb), with `GDK_BACKEND=x11` and
  `KITTY_DISABLE_WAYLAND=1`. A real desktop, `i3-sensible-terminal` and the `{}` placeholder with
  a real terminal were not tried.
- A shell that is not zsh is not covered: the side shell is always zsh, and the tests need `zsh`
  and `jq` on `PATH`.
- Ghostty cannot be queried. That its window shows the side shell is known from the process list
  and the screenshot, not from its text.
- `side ls` and the other commands that need an agent terminal print `this terminal is not one
  side can work in` when run through `priv` without `HC_TERMINAL_ID`, `TMUX_PANE` or
  `KITTY_WINDOW_ID`. That is correct; set the variable as above.
- The side shells you start stay in the core until clean-up. Numbers go on counting up (`side
  shell 5`) for as long as the earlier ones are running.
