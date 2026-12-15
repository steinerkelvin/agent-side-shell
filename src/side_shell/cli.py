"""Open a watched zsh beside the calling Herdr agent and report what ran in it."""

import argparse
from collections.abc import Callable
import dataclasses
from dataclasses import dataclass
from importlib import resources
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

from side_shell import backends, config, mods, recorder
from side_shell.backends import Host, Place, SideError, Terminal, Viewer
from side_shell.history import Located, PartialHistory, locate, split_history
from side_shell.render import render

HELP = """Usage: side [new | N | fork | ls | screen | output | send | tell | note | digest | wait | config | mods]

Without arguments, open a watched zsh beside this Herdr app (or tmux, or kitty)
terminal, to the right where it can (see Places), or focus the first one already
open. Failed commands reach the agent in this terminal as messages from the side
shell. Closing a side shell tells the agent only when commands it has not heard of
are pending; otherwise it closes quietly. A command starting with a space is not
reported.

Under Herdr, a message waits while the agent's input box holds an unfinished draft. tmux
and kitty cannot see a draft, and a message typed into it would be appended and sent
with it, so there nothing is ever typed into the agent's terminal: every note, a
failure and `tell` included, waits for `side digest` at the agent's next prompt. To
have them typed anyway, open the shell with --push, or set SIDE_PUSH=1 to want that
always.

Nothing is typed into the agent's terminal while the program in front there is known
not to be Claude, such as a shell prompt after the agent quit. The note then waits for
`side digest` at the next prompt, and the side shell says so in one line. Where the
Host cannot tell what is in front, it is typed as before.

side new      Open another side shell for the same terminal, in the lowest free number.
side N        Open side shell N, or focus it if it is already open. The first is 1.
              Typed in a side shell, these act for the agent's terminal.
side fork [--notify] [PROMPT] [-- CLAUDE-ARGS]
              Open a new Claude session that starts as a copy of the agent's
              conversation, placed as a side shell is (see Places). The agent's own
              session goes on untouched. PROMPT is the fork's first message; what
              follows -- goes to claude as written. The session copied is the one
              that last got a prompt in the agent's terminal, started in the same
              folder and profile. Taken while the agent works, it holds the
              conversation up to its last saved step. The fork is a terminal of its
              own, with its own side shells.
              With --notify, Herdr tells the agent when the fork cannot go on by
              itself: blocked, failed or exited. Without it the agent hears nothing.
              tmux and kitty have no such notice: --notify there prints a line
              saying so. `cfork` is `side fork` with a tab tried first; a place
              flag demands that place: `cfork --window` is `side fork --window`.

Places. With side, side new, side N or side fork, one of these says where it opens:
--right       A pane to the right.
--down        A pane below.
--tab         A new tab (a new window in tmux).
--window      A new OS window.
              The Herdr app can do right, down and tab; tmux right, down and tab;
              kitty all four, right and down only in its splits layout (side never
              changes the layout; it prints the `kitty @ goto-layout splits` command
              that does); a plain terminal window (below) only window. A flag is a
              demand: when it cannot be met, side says why on one line and exits
              non-zero, with no shell started. One place per call; --bottom is not one.
              With no flag, side tries the places in `preferred_place` from the config
              file, then the rest of right, down, tab, window, and says so when it
              passes over one it was asked for or one that cannot be done just now
              (kitty's layout). When none can be done, the shell starts with no
              window and side prints the command that attaches it. A shell already
              open in a pane is only focused.
--no-window   Open no new OS window this call: window is taken out of the order (as
              `open_window = false` in the config file does always). Not together
              with --window.

The plain terminal window: a Herdr core with no Herdr app window that shows the
agent's terminal, no kitty to show it in, and a display. A new side shell (or fork)
opens in a new window of a plain terminal, which runs `hc attach`. The terminal is
SIDE_TERMINAL, else `terminal` in the config file, else TERMINAL; side does not guess
one, and with none set it opens no window and prints the attach command. `-e` and the
attach command are added to it, unless it contains {}, which the attach command
replaces. The value `detect` (SIDE_TERMINAL or the config file) takes the terminal the
agent is seen in: the one running `hc attach` for the agent's terminal on the same
core. Such a window cannot be found again: for a shell already open only the attach
command is printed.

side config   Print where the config file is
              (${XDG_CONFIG_HOME:-~/.config}/side/config.toml) and each setting
              with its value and where it comes from: the environment, the file, or
              the default. The settings: `terminal` (a command line, or detect),
              `open_window` (true or false) and `preferred_place` (a place or a list
              of them). Variables win over the file.
side config set KEY VALUE
side config unset KEY
              Change the file. A value is checked as side checks the file; a list is
              comma separated (`side config set preferred_place tab,right`). Only
              that setting's lines change: comments and the rest of the file stay.

--push        With side, side new or side N: type the shell's notes into the agent's
              terminal as they happen, also where that cannot tell a draft from an
              empty box (tmux, kitty): a failure, the shell closing, `tell`. Kept for
              as long as this shell lives. It changes nothing under Herdr, which
              holds them.

side digest   UserPromptSubmit hook: print the quiet commands run since the last prompt,
              and the command still running, if any. Where nothing is typed (tmux or
              kitty without --push) it also hands over the failures and `tell`
              messages that were kept. It also keeps which Claude session the terminal runs, for
              `side fork`. When the session is a different one from the last, it
              starts with a line saying that what follows was recorded before.
side wait     Block until the command now running in the side shell ends, then print
              its exit code and the end of its output, with the path of a file that
              holds all of a long one. Gives up after SECONDS
              (default 3600) with exit code 124. When several side shells are running
              a command, --shell N says which one.

side ls [--json]
              List this terminal's side shells: state, cwd, the command running or the
              last one, and how many finished commands `side output --unread` has not
              shown yet.
side screen [--shell N] [--lines L]
              Print the shell's screen as it is now, with L lines of history above it
              (default 0). Works for full-screen programs too.
side output [--shell N] [--unread | --last K] [--peek]
              Print what the last K commands printed (default 1), or every command not
              shown yet, each under its exit code, duration and command line. Without
              --shell, across all of this terminal's side shells. Of a long output it
              prints the end, and the path of a file that holds all of it. With --peek,
              what is printed still counts as not shown.
side send [--shell N] TEXT
              Type TEXT into the shell and press Enter. If a command is running, it gets
              the text.
side tell [--shell N] [--push] [--note TEXT | --only-note TEXT]
              Send the agent the result of the shell's last finished command and the
              end of its output, with TEXT as a note; or only TEXT. In a side shell,
              type `long-build && tell [words]`: it is sent once that whole line has
              finished. On a line of its own, `tell` sends the command before it and
              `tell words` sends just the words. `tell -e [words]` (--editor) writes
              them in $VISUAL or $EDITOR (default vi) first: quit with text to send
              it, empty or with :cq to send nothing. While the agent's input box holds an
              unfinished draft, hc holds the message back: tell then says so and
              returns, and the message goes once the draft is sent or cleared. Where
              nothing is typed (tmux or kitty without --push), tell says the message
              waits and `side digest` hands it over at the agent's next prompt.
              `tell -p [words]` (--push) types this one message now all the same:
              into a draft, if the agent's input box holds one. Options come first;
              `--` ends them. `tell -h` (--help) prints this help and sends nothing.

side note --shell N (--failed LINE | --closed)
              The hook's messages to the agent: a failed command, and the shell closing
              with quiet commands the agent has not heard of yet (nothing otherwise).
              Where nothing is typed (tmux or kitty without --push), a failed command
              is left for `side digest` with the quiet ones, and the closing note is
              not sent.

side mods install
              Copy the Herdr app mods `side` (open a side shell from a key or the
              palette) and `side-shells` (a dialog of an agent's side shells) into
              ${XDG_CONFIG_HOME:-~/.config}/herdr-app/mods/, and print the key
              bindings to add to keys.json by hand.

In every command line shown, ⏎ stands for a line break: a paste of several lines.

Without --shell, screen and send take the only open shell, or the one running a command.
"""

MAX_COMMANDS = 20
ATTACH_ATTEMPTS = 30
ATTACH_DELAY_SECONDS = 0.1
WAIT_SECONDS = 3600.0
WAIT_POLL_SECONDS = 0.2
WAIT_LIVENESS_POLLS = 10
WAIT_OUTPUT_LINES = 40
# Lines of one command's output that `side output` prints, from its end.
OUTPUT_LINES = 200
# The recorder runs as a file, not with `-m`: the interpreter that runs `side` need
# not have this package on its own path (a wrapped install puts it there for `side`
# only), and the recorder uses nothing but the standard library.
RECORDER = str(Path(recorder.__file__).resolve())
# The longest line `side tell` sends; the rest of it is in the file it names.
TELL_LINE_CHARS = 300
# How long `side tell` waits for hc to deliver before it leaves hc to finish alone.
TELL_GRACE_SECONDS = 3.0
# How long `side output` waits for the recorder to finish a file the hook has logged.
CAPTURE_WAIT_SECONDS = 1.0
# A command that ended this recently may have a recording that is not there yet.
CAPTURE_FRESH_SECONDS = 2.0
# Target name in ZDOTDIR -> bundled file. Bundled names avoid dotfiles in the package.
ZDOTDIR_FILES = {".zshenv": "zshenv", ".zshrc": "zshrc", "hook.zsh": "hook.zsh"}
# In the terminal's own directory: the Claude session it runs, kept by `side digest`.
SESSION_FILE = ".session"


def run(*argv: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def current_host() -> Host:
    """The Host this process works with: SIDE_HOST, else the one detected."""
    # `run` is looked up on each call, so that it can be replaced while testing.
    return backends.select_host(lambda *argv, **limits: run(*argv, **limits))


def current_viewer(host: Host) -> Viewer:
    """The Viewer that shows the Host's terminals: SIDE_VIEWER, else the Host's own."""
    return backends.select_viewer(host, lambda *argv, **limits: run(*argv, **limits))


def faint(text: str) -> str:
    """The text in the terminal's faint colour, for an explanation under a result.

    Plain where the output is not a terminal, or NO_COLOR is set.
    """
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return text
    return f"\033[2m{text}\033[0m"


def push_wanted() -> bool:
    """SIDE_PUSH is set to something but 0: the person asked to have notes typed."""
    return os.environ.get("SIDE_PUSH", "") not in ("", "0")


def delivers_now(host: Host) -> bool:
    """Whether a note for the agent is typed into its terminal as it happens.

    A Host that holds a message while the agent has a draft can always do it. One that
    cannot would type into the draft, so there the notes wait for `side digest` at the
    agent's next prompt, unless the person asked for them to be typed (`--push`).
    """
    return host.capabilities.holds_while_draft or push_wanted()


# What the agent's program is called, as part of its command line.
AGENT_PROGRAM = "claude"
# Programs that start another one: the agent is then named by a later argument.
LAUNCHERS = frozenset({"node", "nodejs", "bun", "deno", "env", "direnv", "npx"})
SHELLS = frozenset(
    {"sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh", "nu", "xonsh", "elvish"}
)
# What may sit between the terminal and the agent without exec'ing it: a wrapper script
# run by one of these hides the agent from the command line, so it proves nothing.
WRAPPERS = (
    LAUNCHERS
    | SHELLS
    | {"python", "python3", "perl", "ruby", "uv", "uvx", "nix", "npm", "pnpm", "yarn"}
)
# How long the Host may take to say what is in front. Past it the answer is "unknown":
# a wedged Host must not hold up the side shell's prompt.
FOREGROUND_TIMEOUT = 2.0


def program_name(argv: tuple[str, ...]) -> str:
    """The name of the program in front, as a person would say it (no path, no login dash)."""
    return Path(argv[0]).name.lstrip("-") if argv else ""


def agent_in_front(argv: tuple[str, ...]) -> bool | None:
    """Whether the program in front is the agent; None when it cannot be told.

    False only on evidence: a shell that was not started to run something, or a full
    command line of a program that is neither the agent nor a wrapper that could be
    running it. The agent is named by the program's own path, or by an argument of a
    wrapper (a shell with a script, an interpreter, a launcher); an argument of any other
    program names a file, not the agent. One bare word is weak evidence, as a Host that
    sees only names (tmux) gives it, and an install may be called anything: only a shell
    is trusted.
    """
    if not argv:
        return None
    # The program itself, by its whole path: an install may be a file named for its
    # version inside a folder named for the agent.
    if AGENT_PROGRAM in argv[0].lower():
        return True
    # A side shell's recorder is all the Host sees of a terminal that is itself a side
    # shell: the agent may be running inside it, or its shell may be at the prompt.
    if is_recorder(argv):
        return None
    name = program_name(argv)
    if name in SHELLS and not shell_runs_something(argv[1:]):
        return False
    # An interpreter is often installed under its version, as in python3.13.
    if name in WRAPPERS or name.rstrip("0123456789.") in WRAPPERS:
        # What it runs is the agent when its arguments name it; otherwise it may hide it.
        return True if any(AGENT_PROGRAM in arg.lower() for arg in argv[1:]) else None
    # Any other program is itself, whatever its arguments are called (`vim CLAUDE.md`).
    return None if len(argv) == 1 else False


# Shell options that take the next word as their value, so that word is not a script.
SHELL_OPTIONS_WITH_VALUE = frozenset({"--rcfile", "--init-file", "--emulate"})


def shell_runs_something(args: tuple[str, ...]) -> bool:
    """Whether a shell was started to run a script or a `-c` command, not to take input.

    A shell given neither is at its prompt, or will be once what it runs ends: what is
    typed there is run as a command.
    """
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--":
            # What follows are the script and its arguments, when there are any.
            return arg is not args[-1]
        elif arg.startswith("--"):
            skip = arg in SHELL_OPTIONS_WITH_VALUE
        elif arg.startswith(("-", "+")):
            # A cluster of one-letter options, as in `-ic` or `-iO extglob`.
            letters = arg[1:]
            if "s" in letters:
                # Commands come from standard input: the words after it are not a script.
                return False
            if "c" in letters:
                return True
            skip = "o" in letters or "O" in letters
        else:
            return True
    return False


def foreground_within(host: Host, terminal: str) -> tuple[str, ...]:
    """What the Host says is in front, or nothing when it fails or takes too long."""
    answer: list[tuple[str, ...]] = []

    def ask() -> None:
        try:
            answer.append(host.foreground_argv(terminal))
        except (OSError, SideError):
            pass

    # A thread left behind by a hung Host must not keep the process alive.
    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    asking.join(FOREGROUND_TIMEOUT)
    return answer[0] if answer else ()


def not_typed_because(host: Host, terminal: str) -> str | None:
    """Why text for the agent must not be typed into its terminal now; None when it may.

    The terminal outlives the agent: after Claude quits, what is typed there goes to
    the shell or whatever else is in front. Only a program known not to be the agent
    stops delivery; a Host that cannot tell leaves it as it was.
    """
    return agent_seen(host, terminal)[1]


def agent_seen(host: Host, terminal: str) -> tuple[bool, str | None]:
    """Whether the agent is known to be in front, and why not to type when it is not.

    The reason is as `not_typed_because` gives it. Known to be in front is more than
    no reason: a Host that cannot tell gives neither.
    """
    argv = foreground_within(host, terminal)
    known = agent_in_front(argv)
    if known is not False:
        return known is True, None
    why = f"{program_name(argv) or 'something'} is in front in {terminal}, not Claude"
    return False, why


def spool_record(spool: Path, record: dict, suffix: str = "") -> Path:
    """Leave a record for `side digest`: whole under its final name, named by its time.

    With a claim's suffix it is born claimed, so that no digest takes it meanwhile.
    """
    private_dir(spool)
    name = f"{time.time():.6f}.json"
    tmp = spool / f".{name}.tmp"
    tmp.write_text(json.dumps(record))
    return tmp.replace(spool / (name + suffix))


# Runs "$@" and, if it fails, leaves why in $SIDE_FAILED: what was being sent, then
# what the command said. The record appears whole under its final name. The files in
# $SIDE_CLAIMED, one per line, go with the message: delivered, they are removed;
# not, they get their old names back. A Host may hold the message for hours: while it
# does, the files are touched now and then, so that a claim reads as abandoned only
# when this has died.
DELIVER = """keep=
if [ -n "${SIDE_CLAIMED-}" ]; then
  (
    trap 'kill "$nap" 2>/dev/null; exit 0' TERM
    while :; do
      sleep "${SIDE_KEEP_SECONDS:-600}" & nap=$!
      wait "$nap"
      kill -0 $$ 2>/dev/null || exit 0
      printf '%s\\n' "$SIDE_CLAIMED" | while IFS= read -r f; do
        [ -n "$f" ] && touch -c -- "$f"
      done
    done
  ) &
  keep=$!
fi
err=$("$@" 2>&1 >/dev/null)
code=$?
[ -n "$keep" ] && kill "$keep" 2>/dev/null
printf '%s\\n' "${SIDE_CLAIMED-}" | while IFS= read -r f; do
  [ -n "$f" ] || continue
  if [ $code -eq 0 ]; then rm -f -- "$f"; else mv -f -- "$f" "${f%.claimed}"; fi
done
[ $code -eq 0 ] && exit 0
# A failure note that never arrived must not keep `tell` from sending its result.
[ -n "${SIDE_NOTED-}" ] && rm -f -- "$SIDE_NOTED"
tmp=$(dirname "$SIDE_FAILED")/.$(basename "$SIDE_FAILED").tmp
printf '%s\\n%s\\n' "$SIDE_WHAT" "${err:-exited $code}" > "$tmp" && mv -f "$tmp" "$SIDE_FAILED"
exit $code
"""


def run_detachable(
    *argv: str,
    grace: float,
    failed: Path,
    what: str,
    claimed: list[Path] | None = None,
    noted: Path | None = None,
) -> subprocess.CompletedProcess[str] | None:
    """Run it for at most `grace` seconds; None when it is then left to finish alone.

    It gets a session of its own, so the terminal's Ctrl-C and hangup don't reach it.
    A failure after the grace is left in `failed`, for the shell's hook to show.
    """
    child = subprocess.Popen(
        ("sh", "-c", DELIVER, "sh", *argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env={
            **os.environ,
            "SIDE_FAILED": str(failed),
            "SIDE_WHAT": what,
            "SIDE_CLAIMED": "\n".join(map(str, claimed or [])),
            "SIDE_NOTED": str(noted) if noted else "",
        },
    )
    try:
        code = child.wait(grace)
    except subprocess.TimeoutExpired:
        return None
    errors = ""
    if code != 0:
        try:
            errors = failed.read_text().partition("\n")[2]
            failed.unlink()
        except OSError:
            pass
    return subprocess.CompletedProcess(argv, code, "", errors)


def state_root() -> Path:
    """The folder every spool is kept under, before a Host's own subfolder.

    $XDG_RUNTIME_DIR is this user's own and is cleared at logout. Without it, the state
    folder in this user's home: never a shared folder such as /tmp, where another user
    could make the folder first and read or replace what is kept in it.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime, "side-shell")
    state = os.environ.get("XDG_STATE_HOME")
    if not state or not Path(state).is_absolute():
        state = str(Path.home() / ".local" / "state")
    return Path(state, "side-shell")


def state_dir() -> Path:
    """Where the spools are kept.

    A side shell is handed the folder its opener used (SIDE_STATE_DIR): a Host may
    start it with another environment than the agent's, and a note written under a
    different XDG_RUNTIME_DIR is one the agent's digest never finds. A Host whose
    terminal ids are only unique within one server (tmux: %0 on every server, and
    again after a restart) names a subfolder for the server it runs on.
    """
    handed = os.environ.get("SIDE_STATE_DIR")
    if handed:
        return Path(handed)
    key = getattr(current_host(), "state_key", lambda: None)()
    return state_root() / key if key else state_root()


def private_dir(path: Path) -> Path:
    """Make the folder, and those above it up to the state folder, this user's only.

    Each one this call creates gets mode 0700; the folders above the state folder are
    made as usual.
    """
    root = Path(os.environ.get("SIDE_STATE_DIR") or state_root())
    if path != root and not path.is_relative_to(root):
        path.mkdir(parents=True, exist_ok=True)
        return path
    root.parent.mkdir(parents=True, exist_ok=True)
    parts = path.relative_to(root).parts
    for count in range(len(parts) + 1):
        try:
            root.joinpath(*parts[:count]).mkdir(mode=0o700)
        except FileExistsError:
            pass
    return path


def spool_dir(terminal: str, slot: int = 1) -> Path:
    """Shell 1 keeps the terminal's directory itself; later shells get a numbered one inside."""
    root = state_dir() / terminal
    return root if slot == 1 else root / str(slot)


def shell_name(terminal: str, slot: int = 1) -> str:
    return f"side-{terminal}" if slot == 1 else f"side-{terminal}-{slot}"


def slots(terminal: str) -> list[int]:
    """Shell 1, then every later shell that has been opened since boot."""
    root = state_dir() / terminal
    try:
        names = [path.name for path in root.iterdir() if path.is_dir()]
    except OSError:
        names = []
    return [1, *sorted(int(name) for name in names if name.isdigit() and int(name) > 1)]


def write_zdotdir() -> Path:
    zdotdir = state_dir() / "zdotdir"
    private_dir(zdotdir)
    bundled = resources.files(__package__) / "zsh"
    for name, source in ZDOTDIR_FILES.items():
        (zdotdir / name).write_text((bundled / source).read_text())
    return zdotdir


# This package's folder's parent: where `import side_shell` finds this same code.
PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
# Runs `side` from PACKAGE_ROOT, given as its first argument.
LAUNCH_CODE = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); "
    "from side_shell.cli import main; sys.exit(main())"
)


def launcher() -> list[str]:
    """A command that runs this same `side`, whatever the PATH it is run with.

    The program this process was started as, when it is one (an installed `side`, a
    wrapper that sets up its search path); else this interpreter on this package, as
    for `python -m side_shell.cli`.
    """
    program = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if (
        program
        # Not cli.py run as a file, nor `cfork`, which runs `side fork`.
        and program.name not in (Path(__file__).name, "cfork")
        and program.is_file()
        and os.access(program, os.X_OK)
    ):
        return [str(program.absolute())]
    return [sys.executable, "-I", "-c", LAUNCH_CODE, PACKAGE_ROOT]


def live_address(name: str) -> str | None:
    found = current_host().lookup(name)
    return found.address if found and found.live else None


# When the shell now in a slot started. What ran there before it has no output left.
STARTED_FILE = ".started"


def mark_started(spool: Path) -> None:
    tmp = spool / f"{STARTED_FILE}.tmp"
    tmp.write_text(f"{time.time():.6f}")
    tmp.replace(spool / STARTED_FILE)


def output_gone(path: Path) -> bool:
    """Whether a waiting record is from a shell that a new one in its slot has replaced.

    That shell's log and recordings went when the new one started, so the digest must
    not send the agent to read them. Told from the record's name, which is the time it
    was written and stays in front through a claim, so a record that comes back from a
    claim is judged the same way.
    """
    try:
        started = float((path.parent / STARTED_FILE).read_text())
        return float(path.name.split(".json")[0]) < started
    except (OSError, ValueError):
        return False


@dataclass(frozen=True)
class Choice:
    """Where a new view of a shell goes, picked before anything starts.

    `place` is None when no view can be opened. `window` is False when the Viewer has
    no window at all, so nothing can be found or focused in it either. `notes` are the
    lines printed before the one that says where the shell is, when a view is opened
    (or none is): the places passed over, and why. `demanded`: a flag named the place,
    so not getting it is an error.
    """

    place: Place | None
    window: bool = True
    notes: tuple[str, ...] = ()
    demanded: bool = False
    # The places after `place` in the order that also looked possible: tried in turn
    # when the Host refuses `place` as it starts the terminal there.
    rest: tuple[Place, ...] = ()


def cannot(viewer: Viewer, place: Place) -> str:
    """Why a Viewer can never open that place."""
    return f"{viewer.title} cannot open {backends.PLACE_NOUNS[place]}"


def as_reason(sentence: str) -> str:
    """A sentence ("No display to open it on.") as a reason in brackets."""
    return sentence[:1].lower() + sentence[1:].rstrip(".")


def place_problem(viewer: Viewer, place: Place) -> backends.Problem | None:
    """The Viewer's own answer; a Viewer that cannot be asked is a problem too."""
    try:
        return viewer.place_problem(place)
    except (SideError, OSError) as error:
        return backends.Problem(str(error))


def and_list(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def skip_lines(skipped: list[tuple[Place, backends.Problem]]) -> list[str]:
    """One line for each reason places were passed over for, then its hint."""
    lines: list[str] = []
    reasons = list(dict.fromkeys(problem for _, problem in skipped))
    for problem in reasons:
        places = [place for place, other in skipped if other == problem]
        lines.append(f"{and_list(places)} not possible here ({problem.reason}).")
        if problem.hint:
            lines.append(problem.hint)
    return lines


def choose_place(
    viewer: Viewer,
    wanted: Place | None = None,
    settings: config.Settings | None = None,
    no_window: bool = False,
) -> Choice:
    """The place for a new view: the one a flag demands, else the first that works.

    A flag (`wanted`) is a demand: when the Viewer cannot open that place now, this is
    a SideError naming why, before anything starts. Without one, the places are tried
    in an order: `preferred_place` from the config file, then the rest of PLACES.
    `--no-window` (`no_window`) and `open_window = false` take `window` out of it.
    A place passed over gets a line (the off switch too, for a window the config file
    prefers), when the person named it in the config file or
    when what stopped it can change (kitty's layout); a place the Viewer can never
    open is passed over in silence when only the built-in order named it. With no
    place left, the shell gets no view and only its attach command.
    """
    settings = settings or config.Settings()
    if wanted is not None:
        if wanted not in viewer.places:
            raise SideError(f"--{wanted} not possible here ({cannot(viewer, wanted)}).")
        if backends.no_window(viewer):
            reason = as_reason(viewer.no_window_note())
            raise SideError(f"--{wanted} not possible here ({reason}).")
        if problem := place_problem(viewer, wanted):
            hint = f" {problem.hint}" if problem.hint else ""
            raise SideError(f"--{wanted} not possible here ({problem.reason}).{hint}")
        return Choice(wanted, demanded=True)
    preferred = list(dict.fromkeys(settings.preferred_place))
    order = [
        *preferred,
        *(place for place in backends.PLACES if place not in preferred),
    ]
    off = (
        "--no-window"
        if no_window
        else None
        if settings.open_window
        else f"open_window = false in {config.path()}"
    )
    if backends.no_window(viewer):
        return Choice(None, window=False, notes=(viewer.no_window_note(),))
    skipped: list[tuple[Place, backends.Problem]] = []
    possible: list[Place] = []
    for place in order:
        if place == "window" and off:
            # The off switch wins over the config's own list; a window the person
            # asked for there is said to be passed over, and why.
            if place in preferred:
                skipped.append((place, backends.Problem(off)))
            continue
        if place not in viewer.places:
            if place in preferred:
                skipped.append((place, backends.Problem(cannot(viewer, place))))
            continue
        if problem := place_problem(viewer, place):
            if not possible:
                skipped.append((place, problem))
            continue
        possible.append(place)
    if possible:
        return Choice(
            possible[0], notes=tuple(skip_lines(skipped)), rest=tuple(possible[1:])
        )
    notes = skip_lines(skipped)
    if off and "window" in viewer.places and "window" not in preferred:
        notes.append(f"No window opened ({off}).")
    return Choice(None, notes=tuple(notes))


def start_shell(
    terminal: str,
    slot: int,
    place: Place = "right",
    push: bool = False,
    viewer: Viewer | None = None,
) -> str:
    spool = spool_dir(terminal, slot)
    private_dir(spool)
    # A shell that was killed mid-command never cleared its marker.
    (spool / ".running").unlink(missing_ok=True)
    # The log's line numbers belong to the old terminal's history, which is gone.
    # So does its last result: until a command runs here, nothing has finished.
    for name in ("log.jsonl", ".last"):
        (spool / name).unlink(missing_ok=True)
    forget_cursor(spool)
    # Made now, by a `side` that can: a sandbox only lets an agent write a folder that
    # was there when the sandbox was set up.
    private_dir(read_dir())
    shutil.rmtree(recorder.out_dir(spool), ignore_errors=True)
    mark_started(spool)
    host = current_host()
    viewer = viewer or current_viewer(host)
    # The side shell's own `side`, and its hook, use the same Host and Viewer; what the
    # Viewer needs to be found from there comes first, so it cannot override these.
    env = {
        **viewer.shell_env(),
        "ZDOTDIR": str(write_zdotdir()),
        "SIDE_SPOOL": str(spool),
        "SIDE_STATE_DIR": str(state_dir()),
        "SIDE_OWNER": terminal,
        "SIDE_SLOT": str(slot),
        "SIDE_HOST": host.name,
        "SIDE_VIEWER": viewer.name,
        # The hook writes its records with jq.
        "SIDE_JQ": shutil.which("jq") or "jq",
        # And runs `side` as this one, which the Host's PATH may not have.
        "SIDE_BIN": shlex.join(launcher()),
        # Remembered for this shell: its hook reads it back for every note it sends.
        **({"SIDE_PUSH": "1"} if push or push_wanted() else {}),
    }
    # The parent is named: `side new` typed in a side shell must still report to the agent.
    # Without notify: the Host's own notes would end every quit with an exit note; the
    # hook sends its own.
    return host.start(
        shell_name(terminal, slot),
        # The recorder keeps what each command prints, for `side output`. Both are
        # found here: the side shell starts with the Host's PATH, which may lack them.
        [sys.executable, "-I", RECORDER, shutil.which("zsh") or "zsh", "-i"],
        parent=terminal,
        cwd=str(Path.cwd()),
        env=env,
        place=place,
    )


def attach(
    address: str,
    choice: Choice | None = None,
    viewer: Viewer | None = None,
    started: bool = False,
    what: str = "side shell 1",
    slot: int | None = None,
) -> None:
    """Show the terminal, whether it is new or a live one that never got a view, and
    print where it is.

    The new view goes where `choice` says (see choose_place); with none, the places
    are tried as for a plain `side`. `started`: this run has just started the
    terminal, which a Viewer that cannot find its views again needs to know. `what`
    names the terminal in the line printed: "side shell 3", "fork 1". `slot`: the
    side shell's number, for the command that opens a window for it; None for a fork.
    """
    viewer = viewer or current_viewer(current_host())
    choice = choice or choose_place(viewer)
    attach_hint = current_host().attach_hint(address)
    named = f"{what} ({address})"

    def say(line: str, notes: tuple[str, ...] = choice.notes) -> None:
        print("\n".join([*notes, line]))

    def no_view(notes: tuple[str, ...] = choice.notes) -> None:
        if started:
            say(
                f"{named} started with no window. Attach it with:\n{attach_hint}", notes
            )
        else:
            line = (
                f"{what} is already running ({address}). side did not open a window"
                " for it this time."
            )
            if slot is not None and can_reopen(viewer):
                # A window can be had by asking for it: that is said first.
                say(f"{line}\nTo see it: side {slot} --window, or {attach_hint}", ())
            else:
                say(f"{line} To see it: {attach_hint}", ())

    if not getattr(viewer, "finds_views", True):
        # Opened for a terminal this run started, or when a flag demands the window:
        # for one already running, `side` cannot tell whether a window shows it, and
        # does not open a second one unasked. A window that fails to open leaves the
        # terminal running; that is an error only when a flag demanded the window.
        if choice.place is None or not (started or choice.demanded):
            no_view()
            return
        try:
            viewer.show(address, choice.place)
        except SideError as error:
            if choice.demanded:
                raise SideError(
                    f"--{choice.place} not possible here ({error})."
                ) from error
            no_view((*choice.notes, f"No window opened: {error}."))
            return
        say(f"{named} opened {viewer.opened(choice.place)}.")
        return
    if not choice.window:
        no_view()
        return
    kept = False
    for _ in range(ATTACH_ATTEMPTS):
        if viewer.find_pane(address):
            viewer.focus(address)
            if started or kept:
                say(f"{named} opened {viewer.opened(choice.place or 'right')}.")
            else:
                say(f"{named} focused in {viewer.title}.", ())
            return
        if choice.place is None:
            no_view()
            return
        # The view may appear a moment after it is asked for, or the Viewer may refuse
        # until it knows the terminal: ask until it accepts, look until it is there.
        if not kept:
            kept = viewer.show(address, choice.place)
        time.sleep(ATTACH_DELAY_SECONDS)
    raise SideError(f"{address} is running but got no pane; run side again to retry")


def can_reopen(viewer: Viewer) -> bool:
    """Whether `side N --window` would open a window for a shell that is running:
    only a Viewer that does not find its views again opens one for it, and only with
    a terminal to open and a display to open it on."""
    return (
        not getattr(viewer, "finds_views", True)
        and "window" in viewer.places
        and not backends.no_window(viewer)
        and place_problem(viewer, "window") is None
        # A terminal that is named but not installed would be refused.
        and getattr(viewer, "startable", lambda: True)()
    )


def start_placed(
    host: Host, where: Choice, start: Callable[[Place], str]
) -> tuple[str, Choice]:
    """Start a terminal in the chosen place; the address, and the choice as it ended.

    A Host that puts a terminal in its place as it starts (tmux, kitty) can refuse the
    place only then: a pane too small to split, a layout changed since it was looked
    at. Without a flag, the next place that looked possible is tried, with a line
    saying which was passed over. A place a flag demanded is not replaced.
    """
    try:
        return start(where.place or "right"), where
    except backends.PlaceRefused as error:
        # Only a refusal that is known to have started nothing: after a time limit
        # that ran out the terminal may exist, and a second one must not be started.
        if (
            where.demanded
            or not where.rest
            or not getattr(host, "places_at_start", False)
        ):
            raise
        note = f"{where.place} not possible here ({as_reason(str(error))})."
        following = dataclasses.replace(
            where,
            place=where.rest[0],
            rest=where.rest[1:],
            notes=(*where.notes, note),
        )
        return start_placed(host, following, start)


def attach_or_undo(
    host: Host,
    address: str,
    where: Choice,
    viewer: Viewer,
    started: bool,
    what: str,
    slot: int | None = None,
) -> None:
    """attach(); when the place a flag demanded cannot be had after all, a terminal
    this run started is ended again, so that the demand leaves nothing behind."""
    try:
        attach(address, where, viewer, started=started, what=what, slot=slot)
    except SideError:
        if started and where.demanded:
            host.stop(address)
        raise


def open_shell(
    choice: int | None = None,
    new: bool = False,
    place: Place | None = None,
    push: bool = False,
    no_window: bool = False,
) -> None:
    """Open or focus shell `choice`; with neither, the first live shell, else shell 1.

    `place`: the place a flag demands, None for none; `no_window`: --no-window.
    """
    # A config file that is wrong stops `side` before anything starts.
    settings = config.load()
    # Picked once: choosing may ask several programs what they show.
    viewer = current_viewer(current_host())
    # Before anything starts: a place a flag demands that cannot be had stops here.
    where = choose_place(viewer, place, settings, no_window)
    terminal = owner()
    known = slots(terminal)
    address = None
    if new:
        slot = next(
            n
            for n in range(1, known[-1] + 2)
            if n > known[-1] or not live_address(shell_name(terminal, n))
        )
    elif choice is not None:
        slot = choice
        address = live_address(shell_name(terminal, slot))
    else:
        slot = 1
        for n in known:
            if address := live_address(shell_name(terminal, n)):
                slot = n
                break
    if address and push:
        print(
            f"side: --push applies when a shell is opened; side shell {slot} is open."
        )
    started = address is None
    host = current_host()
    if address is None:
        address, where = start_placed(
            host,
            where,
            lambda place: start_shell(terminal, slot, place, push, viewer),
        )
    attach_or_undo(host, address, where, viewer, started, f"side shell {slot}", slot)


def read_hook() -> dict:
    """What Claude hands a hook on stdin; nothing when `side digest` is typed by hand."""
    try:
        if sys.stdin.isatty():
            return {}
        hook = json.load(sys.stdin)
    except (AttributeError, OSError, ValueError):
        return {}
    return hook if isinstance(hook, dict) else {}


# How many sessions a terminal remembers having run, the latest last.
SESSIONS_KEPT = 8


def sessions_seen(record: dict | None) -> list[str]:
    """The session ids a terminal's .session record names, oldest first."""
    if not record:
        return []
    seen = record.get("seen")
    ids = [s for s in seen if isinstance(s, str)] if isinstance(seen, list) else []
    latest = record.get("session_id")
    if isinstance(latest, str) and latest and latest not in ids:
        ids.append(latest)
    return ids


def remember_session(terminal: str, hook: dict) -> None:
    """Keep which Claude session this terminal runs, and how to start it again."""
    session = hook.get("session_id")
    if not isinstance(session, str) or not session:
        return
    # Claude finds a session by the folder it started in; the hook's cwd may have moved.
    started_in = os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd")
    record = {
        "session_id": session,
        "cwd": started_in if isinstance(started_in, str) else str(Path.cwd()),
        # Named even when it is the default: the folder's direnv may pick another.
        "config_dir": os.environ.get("CLAUDE_CONFIG_DIR")
        or str(Path.home() / ".claude"),
    }
    spool = spool_dir(terminal)
    private_dir(spool)
    # Remembered beside the latest, so that a nested `claude -p` run does not make the
    # session it interrupted look like a new one when it prompts again.
    before = [
        s for s in sessions_seen(read_record(spool / SESSION_FILE)) if s != session
    ]
    record["seen"] = [*before, session][-SESSIONS_KEPT:]
    tmp = spool / f"{SESSION_FILE}.tmp"
    tmp.write_text(json.dumps(record))
    tmp.replace(spool / SESSION_FILE)


def read_session(terminal: str) -> dict:
    record = read_record(spool_dir(terminal) / SESSION_FILE)
    if not record or not all(
        isinstance(record.get(key), str) for key in ("session_id", "cwd", "config_dir")
    ):
        raise SideError(
            "no Claude session seen in this terminal yet; send it a prompt first"
        )
    return record


def fork_name(terminal: str, slot: int) -> str:
    return f"fork-{terminal}-{slot}"


def direnv_allowed(direnv: str, folder: Path) -> bool:
    """Whether a direnv file applies to the folder, its own or a parent's, and is allowed."""
    try:
        result = subprocess.run(
            [direnv, "status", "--json"],
            cwd=folder,
            capture_output=True,
            text=True,
            timeout=10,
        )
        found = json.loads(result.stdout)["state"]["foundRC"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return False
    # direnv's allow enum: 0 = allowed, 1 = not allowed, 2 = denied.
    return isinstance(found, dict) and found.get("allowed") == 0


def fork_argv(session: dict, prompt: str | None, extra: list[str]) -> list[str]:
    """Claude resuming a copy of the session, in its folder's environment and its profile.

    A Herdr terminal starts with the core's environment, not the agent's, so both are
    named: the direnv that applies to the folder, if allowed, and then the profile,
    which that direnv may otherwise change.
    """
    folder = session["cwd"]
    argv = [
        "env",
        f"CLAUDE_CONFIG_DIR={session['config_dir']}",
        shutil.which("claude") or "claude",
        "--resume",
        session["session_id"],
        "--fork-session",
        *extra,
    ]
    if prompt:
        # After --, so an option of several values before it cannot take the prompt.
        argv += ["--", prompt]
    direnv = shutil.which("direnv")
    if direnv and direnv_allowed(direnv, Path(folder)):
        argv = [direnv, "exec", folder, *argv]
    return argv


# The place a fork tries before the config file's and the built-in order, when no flag
# demands one. `cfork` sets it to a tab.
FORK_FIRST: Place | None = None


def fork(
    prompt: str | None,
    extra: list[str],
    place: Place | None = None,
    notify: bool = False,
    no_window: bool = False,
) -> int:
    """Open a Claude session that starts as a copy of the agent terminal's own."""
    settings = config.load()
    terminal = owner()
    session = read_session(terminal)
    slot = next(
        n for n in itertools.count(1) if not live_address(fork_name(terminal, n))
    )
    host = current_host()
    if notify and not host.capabilities.can_notify:
        print(
            f"side: {host.name} cannot tell the agent when the fork stops;"
            " opening it without --notify."
        )
        notify = False
    # A bad Viewer, or a place it cannot open, is found before the session starts, not
    # after, when nothing shows it.
    viewer = current_viewer(host)
    if place is None and FORK_FIRST:
        settings = dataclasses.replace(
            settings, preferred_place=(FORK_FIRST, *settings.preferred_place)
        )
    where = choose_place(viewer, place, settings, no_window)
    # A peer, not a worker: it outlives the agent, and unless asked the Host types no
    # notes about it into the agent's terminal.
    address, where = start_placed(
        host,
        where,
        lambda place: host.start(
            fork_name(terminal, slot),
            fork_argv(session, prompt, extra),
            parent=terminal,
            cwd=session["cwd"],
            notify=notify,
            place=place,
        ),
    )
    attach_or_undo(host, address, where, viewer, True, f"fork {slot}")
    return 0


def shell_tag(slot: int, several: bool) -> str:
    """Each row names its shell once a later shell is among them; shell 1 alone does not."""
    return f"shell={slot} " if several else ""


# After a command whose shell has been replaced by a new one in the same slot.
GONE_MARK = " (output not kept)"


def format_digest(entries: list[dict]) -> str:
    """Quiet commands as rows, then any messages left by `tell` where nothing is typed."""
    commands = [e for e in entries if "text" not in e]
    messages = [e["text"] for e in entries if isinstance(e.get("text"), str)]
    parts = []
    if commands:
        # Only the newest quiet ones are listed; a failure always is, wherever it is.
        quiet = [n for n, e in enumerate(commands) if not e.get("failed")]
        dropped = set(quiet[:-MAX_COMMANDS])
        listed = [e for n, e in enumerate(commands) if n not in dropped]
        several = any(e.get("shell", 1) > 1 for e in listed)
        rows = [
            f"- {shell_tag(e.get('shell', 1), several)}"
            f"exit={e['exit']} dur={e['dur']}s cwd={e['cwd']} cmd={e['cmd']}"
            f"{GONE_MARK if e.get('gone') else ''}"
            for e in listed
        ]
        gone = sum(1 for e in listed if e.get("gone"))
        if gone == len(listed):
            printed = (
                "What they printed was not kept: that side shell has been replaced."
            )
        elif gone:
            printed = (
                "What they printed: `side output --unread`, "
                "except those marked as not kept."
            )
        else:
            printed = "What they printed: `side output --unread`."
        omitted = len(dropped)
        suffix = f" ({omitted} older omitted)" if omitted else ""
        parts.append(
            "\n".join(
                [
                    f"Commands run in the side shell since the last message{suffix}:",
                    *rows,
                    printed,
                ]
            )
        )
    return "\n".join([*parts, *messages])


def read_record(path: Path) -> dict | None:
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def read_running(spool: Path) -> dict | None:
    """The command in progress, or None when the marker is absent or malformed."""
    record = read_record(spool / ".running")
    if not record or not isinstance(record.get("cmd"), str):
        return None
    since = record.get("since")
    if isinstance(since, bool) or not isinstance(since, (int, float)):
        return None
    return record


def shell_gone(name: str) -> bool:
    """True when the Host says the side shell has ended; False when live or it can't say.

    `exec` or a kill ends the shell without running the hook that clears `.running`.
    """
    found = current_host().lookup(name)
    return found is not None and not found.live


def format_result(entry: dict) -> str:
    return f"exit={entry['exit']} dur={entry['dur']}s cwd={entry['cwd']} cmd={entry['cmd']}"


def format_running(running: dict, slot: int = 1, several: bool = False) -> str:
    seconds = max(0, round(time.time() - running["since"]))
    where = "the side shell" if slot == 1 and not several else f"side shell {slot}"
    command = "side wait" if not several else f"side wait --shell {slot}"
    return (
        f"Running in {where} now ({seconds}s so far): cmd={running['cmd']}\n"
        f"To act on its result, run `{command}`: it blocks until the command ends, "
        "then prints the exit code and the end of the output."
    )


def current_running(terminal: str, slot: int) -> dict | None:
    """The command in progress in that shell, dropping a marker its dead shell left."""
    spool = spool_dir(terminal, slot)
    running = read_running(spool)
    if running and shell_gone(shell_name(terminal, slot)):
        (spool / ".running").unlink(missing_ok=True)
        return None
    return running


def claim(path: Path, suffix: str) -> Path | None:
    """Rename a quiet record so no other reader takes it; None if one already has."""
    target = path.with_name(path.name + suffix)
    try:
        # A claim's age is from when it was taken: an old record claimed now is not an
        # abandoned claim. Set before the rename, so no reader sees the claim with the
        # record's own time; nothing else reads a record's time (its name orders it).
        os.utime(path)
        path.rename(target)
    except FileNotFoundError:
        return None
    return target


# A claim older than this was abandoned by a reader that died: its records go back.
# The digest is quick; a close note may wait on the agent's draft for a while.
STALE_CLAIM_SECONDS = {".digest": 60.0, ".claimed": 3600.0}


def unclaim(path: Path) -> None:
    """Give a claimed record back its name, for the next digest."""
    for suffix in STALE_CLAIM_SECONDS:
        if path.name.endswith(suffix):
            try:
                path.rename(path.with_name(path.name.removesuffix(suffix)))
            except OSError:
                pass


def recover_claims(spool: Path) -> None:
    now = time.time()
    for suffix, seconds in STALE_CLAIM_SECONDS.items():
        for path in spool.glob(f"*.json{suffix}"):
            try:
                if now - path.stat().st_mtime > seconds:
                    unclaim(path)
            except OSError:
                pass


def earlier_session(terminal: str, hook: dict) -> str | None:
    """The session this terminal ran before, when the hook is for a different one.

    None for the same session, for a terminal with no session recorded, and for a hook
    that names none (`side digest` typed by hand). A resumed session may or may not keep
    its id, and /clear gives a new one; either way a different id is taken at its word.
    One this terminal has run before is not new: a nested `claude -p` run takes the
    record over for a prompt, and the session it interrupted comes back after it.
    """
    session = hook.get("session_id")
    if not isinstance(session, str) or not session:
        return None
    record = read_record(spool_dir(terminal) / SESSION_FILE)
    before = (record or {}).get("session_id")
    if session in sessions_seen(record):
        return None
    return before if isinstance(before, str) and before else None


def digest(hook: dict | None = None) -> None:
    terminal = current_host().own_terminal()
    earlier = earlier_session(terminal, hook or {})
    try:
        remember_session(terminal, hook or {})
    except OSError:
        pass
    for slot in slots(terminal):
        recover_claims(spool_dir(terminal, slot))
    # Claimed first, so a closing shell's note and this never show the same command.
    found = [
        (path.name, slot, claimed)
        for slot in slots(terminal)
        for path in spool_dir(terminal, slot).glob("*.json")
        if (claimed := claim(path, ".digest"))
    ]
    # Records are named by the time they finished, so this interleaves the shells.
    found.sort(key=lambda item: item[:2])
    try:
        show_digest(terminal, found, earlier)
    except BaseException:
        for _, _, path in found:
            unclaim(path)
        raise
    for _, _, path in found:
        path.unlink(missing_ok=True)


# Said once, above what a new session in the terminal was not there for. Failures stay in.
EARLIER_SESSION_NOTE = (
    "A new Claude session started in this terminal (the one before it was {before}). "
    "What follows was recorded before this session's first prompt here, so it has not seen it:"
)


def show_digest(
    terminal: str, found: list[tuple[str, int, Path]], earlier: str | None = None
) -> None:
    entries = [
        {**entry, "shell": slot, "gone": "text" not in entry and output_gone(path)}
        for _, slot, path in found
        if (entry := read_record(path))
    ]
    busy = [
        (slot, running)
        for slot in slots(terminal)
        if (running := current_running(terminal, slot))
    ]
    parts = [
        EARLIER_SESSION_NOTE.format(before=earlier[:8]) if earlier and entries else "",
        format_digest(entries),
        *(format_running(running, slot, len(busy) > 1) for slot, running in busy),
    ]
    text = "\n".join(part for part in parts if part)
    if text:
        print(text)


def screen_tail(name: str) -> str:
    """The end of the side shell's screen, or how to get it where the Host is out of reach."""
    host = current_host()
    try:
        text = host.read(name, WAIT_OUTPUT_LINES)
    except SideError:
        return f"Output: {host.read_hint(name)}"
    lines = text.rstrip().splitlines()[-WAIT_OUTPUT_LINES:]
    return "\n".join(["--- end of the side shell screen ---", *lines])


def pick_slot(terminal: str) -> tuple[int, dict | None] | None:
    """The one shell running a command, with that command; else the shell that finished last.

    None when several are running.
    """
    known = slots(terminal)
    busy = [
        (slot, running)
        for slot in known
        if (running := current_running(terminal, slot))
    ]
    if len(busy) > 1:
        numbers = ", ".join(str(slot) for slot, _ in busy)
        print(
            f"Several side shells are running a command: {numbers}. "
            "Say which with `side wait --shell N`."
        )
        return None
    if busy:
        return busy[0]

    def finished(slot: int) -> float:
        last = read_record(spool_dir(terminal, slot) / ".last") or {}
        try:
            return float(last["since"]) + float(last["dur"])
        except (KeyError, TypeError, ValueError):
            return float("-inf")

    return max(known, key=finished), None


def wait(timeout: float, slot: int | None = None) -> int:
    terminal = current_host().own_terminal()
    running = None
    if slot is None:
        if (picked := pick_slot(terminal)) is None:
            return 2
        slot, running = picked
    name = shell_name(terminal, slot)
    spool = spool_dir(terminal, slot)
    where = "the side shell" if slot == 1 else f"side shell {slot}"
    # A command the pick already saw is the one waited for, even if it has just ended.
    running = running or current_running(terminal, slot)
    if not running:
        last = read_record(spool / ".last")
        if not last:
            print(f"Nothing is running in {where}, and nothing has finished.")
            return 0
        print(f"Nothing is running in {where}. Last finished: {format_result(last)}")
        print(result_output(spool, name, last))
        return 0
    deadline = time.monotonic() + timeout
    polls = 0
    while (now := read_running(spool)) and now["since"] == running["since"]:
        if time.monotonic() >= deadline:
            print(f"Still running after {timeout:g}s: cmd={running['cmd']}")
            return 124
        polls += 1
        if polls % WAIT_LIVENESS_POLLS == 0 and shell_gone(name):
            (spool / ".running").unlink(missing_ok=True)
            break
        time.sleep(WAIT_POLL_SECONDS)
    last = read_record(spool / ".last")
    if last and last.get("since") == running["since"]:
        print(f"Side shell command finished: {format_result(last)}")
        print(result_output(spool, name, last))
    else:
        # The shell went away, or a later command finished first and replaced the result.
        print(
            f"Side shell command ended, result not recorded: cmd={running['cmd']}\n"
            "Either the shell closed or a later command has already finished; "
            "the screen below may show both."
        )
        print(screen_tail(name))
    return 0


def owner() -> str:
    """The agent's terminal: a side shell's own `side` passes it as SIDE_OWNER."""
    return current_host().agent_terminal()


def read_log(spool: Path) -> list[dict]:
    try:
        text = (spool / "log.jsonl").read_text()
    except OSError:
        return []
    entries = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("cmd"), str):
            entries.append(entry)
    return entries


READ_DIR = "read"
# More than any count of log entries takes; a mark is never read past this.
MARK_BYTES = 32
READ_DIR = "read"


def read_dir() -> Path:
    """Where `side output` keeps how far each side shell has been shown.

    It is the one thing an agent writes when it only reads, so it is kept apart from
    the spools: a sandbox can let the agent write here without letting it at the side
    shell's startup files or at the records a digest hands over. Under the state root,
    not a Host's own subfolder, so the path is the same on every tmux server.
    """
    return state_root() / READ_DIR


def cursor_path(spool: Path) -> Path:
    """The read mark for a spool: one file, named for the spool's path."""
    root = state_root()
    if not spool.is_relative_to(root):
        # A side shell handed a state folder from another environment than this one.
        root = state_dir()
        return root / READ_DIR / "_".join(spool.relative_to(root).parts)
    return read_dir() / "_".join(spool.relative_to(root).parts)


def read_cursor(spool: Path) -> int:
    """How many log entries `side output` has already shown."""
    # `.read` in the spool is where a shell opened by an older install kept it.
    for path in (cursor_path(spool), spool / ".read"):
        try:
            return max(0, int(read_mark(path)))
        except (OSError, ValueError):
            continue
    return 0


def read_mark(path: Path) -> str:
    """The few bytes of a read mark, from a plain file only.

    A sandboxed agent may write in the marks folder: a link or a pipe left there is
    not followed or waited on, and no more than a number's worth is read.
    """
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise OSError(f"{path} is not a plain file")
        return os.read(handle, MARK_BYTES).decode("ascii", "replace")
    finally:
        os.close(handle)


def write_cursor(spool: Path, count: int) -> None:
    path = cursor_path(spool)
    private_dir(path.parent)
    # A name of its own, made new: a sandboxed agent may write in this folder, and a
    # fixed name could be planted there as a link to a file somewhere else.
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w") as out:
            out.write(str(count))
        os.replace(name, path)
    except OSError:
        Path(name).unlink(missing_ok=True)
        raise


def forget_cursor(spool: Path) -> None:
    for path in (cursor_path(spool), spool / ".read"):
        path.unlink(missing_ok=True)


def is_recorder(argv: tuple[str, ...]) -> bool:
    """Whether the command line is a side shell's recorder, from this install or another."""
    return any(
        arg in (RECORDER, "side_shell.recorder")
        or arg.endswith("/side_shell/recorder.py")
        for arg in argv
    )


def current_cwd(got: Terminal | None, last: dict) -> str | None:
    """Where the shell is now, from the Host and the last command the hook logged."""
    here = got.foreground_cwd if got else None
    started = got.cwd if got else None
    # Under the recorder the foreground is the recorder, which never leaves the folder
    # it started in: there the hook's log knows better.
    if got and is_recorder(got.foreground_argv):
        return last.get("cwd") or here or started
    return here or last.get("cwd") or started


def shell_info(terminal: str, slot: int) -> dict | None:
    """What `side ls` shows of one shell; None for a number never opened."""
    name = shell_name(terminal, slot)
    spool = spool_dir(terminal, slot)
    got = current_host().lookup(name)
    # A Host that answers for every name says there is no such terminal with no address.
    if (got is None or got.address is None) and not spool.is_dir():
        return None
    live = got is not None and got.live
    log = read_log(spool)
    last = log[-1] if log else read_record(spool / ".last")
    running = read_running(spool) if live else None
    return {
        "shell": slot,
        "name": name,
        "address": got.address if got else None,
        "state": "live" if live else "gone",
        "cwd": current_cwd(got, last or {}),
        "running": running
        and {
            "cmd": running["cmd"],
            "seconds": max(0, round(time.time() - running["since"])),
        },
        "last": last
        and {key: last.get(key) for key in ("cmd", "exit", "dur", "cwd", "since")},
        "unread": max(0, len(log) - read_cursor(spool)),
    }


def shells(terminal: str) -> list[dict]:
    return [info for slot in slots(terminal) if (info := shell_info(terminal, slot))]


def format_shell(info: dict) -> str:
    home = os.environ.get("HOME", "")
    cwd = info["cwd"] or "?"
    if home and (cwd == home or cwd.startswith(home + "/")):
        cwd = "~" + cwd[len(home) :]
    if running := info["running"]:
        doing = f"running {running['seconds']}s: {running['cmd']}"
    elif last := info["last"]:
        doing = f"idle, last: {last['cmd']} (exit {last['exit']}, {last['dur']}s)"
    else:
        doing = "idle"
    unread = f"  [{info['unread']} unread]" if info["unread"] else ""
    return f"{info['shell']}  {info['state']:4}  {cwd}  {doing}{unread}"


def list_shells(as_json: bool) -> int:
    terminal = owner()
    found = shells(terminal)
    if as_json:
        print(json.dumps({"terminal": terminal, "shells": found}))
    elif not found:
        print("No side shells for this terminal; `side` opens one.")
    else:
        print("\n".join(format_shell(info) for info in found))
    return 0


def default_slot(terminal: str) -> int:
    """The only open shell, or the one running a command; else ask for --shell."""
    live = [info for info in shells(terminal) if info["state"] == "live"]
    if len(live) == 1:
        return live[0]["shell"]
    busy = [info for info in live if info["running"]]
    if len(busy) == 1:
        return busy[0]["shell"]
    if not live:
        raise SideError("no side shell is open; `side` opens one")
    numbers = ", ".join(str(info["shell"]) for info in live)
    raise SideError(f"side shells {numbers} are open; say which with --shell N")


def read_history(name: str, lines: int | None = None) -> str:
    """The shell's screen with that many lines of history; all of it with None."""
    return current_host().read(name, lines)


def screen(slot: int | None, lines: int) -> int:
    terminal = owner()
    slot = slot or default_slot(terminal)
    print(read_history(shell_name(terminal, slot), lines).rstrip("\n"))
    return 0


def format_output(slot: int, located: Located) -> str:
    record = located.record
    head = (
        f"── side shell {slot} · exit={record.get('exit')} · {record.get('dur')}s"
        f" · {record.get('cwd')}\n$ {record['cmd']}"
    )
    lines = located.lines
    if lines is None:
        return f"{head}\n[its output is no longer in the side shell's history]"
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    notes = []
    if located.cut and located.capture:
        kept = recorder.CAP // (1024 * 1024)
        notes.append(f"[its start is gone: a command's last {kept} MB are kept]")
    elif located.cut:
        notes.append("[its start is no longer in the side shell's history]")
    if len(lines) > OUTPUT_LINES:
        more = f"`side screen --shell {slot} --lines N` prints more"
        if located.capture and (saved := save_text(located.capture, lines)):
            more = f"{'what is kept' if located.cut else 'all'} of it: {saved}"
        notes.append(f"[{len(lines) - OUTPUT_LINES} earlier lines not shown; {more}]")
        lines = lines[-OUTPUT_LINES:]
    if not lines:
        lines = ["[no output]"]
    return "\n".join([head, *notes, *lines])


def save_text(capture: Path, lines: list[str]) -> Path | None:
    """The whole output as a text file beside the recording; None if it can't be written."""
    path = capture.with_suffix(".txt")
    try:
        path.write_text("\n".join(lines) + "\n")
    except OSError:
        return None
    return path


def captured(spool: Path, record: dict) -> Located | None:
    """What the recorder kept of this command; None when it kept nothing."""
    command = record.get("id")
    if not isinstance(command, str) or not recorder.ID.fullmatch(command):
        return None
    path = recorder.out_dir(spool) / f"{command}.raw"
    # The hook logs a command on its own, while the recorder may still be reading the
    # end of its output: the file gets its name once the end mark has gone by. A
    # command that ended a while ago and has no file never had one, or lost it.
    try:
        ended = float(record["since"]) + float(record["dur"])
    except (KeyError, TypeError, ValueError):
        ended = 0.0
    deadline = time.monotonic() + CAPTURE_WAIT_SECONDS
    while not path.exists() and (
        path.with_suffix(".part").exists()
        or time.time() - ended < CAPTURE_FRESH_SECONDS
    ):
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.02)
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        lines = render(raw)
    except Exception:  # noqa: BLE001
        return None  # a recording that can't be replayed is as good as none
    cut = path.with_suffix(".cut").exists()
    return Located(record, lines, cut=cut, capture=path)


def result_output(spool: Path, name: str, record: dict) -> str:
    """The end of what a finished command printed: its recording, else the screen's end."""
    found = captured(spool, record)
    if found is None or found.lines is None or found.capture is None:
        return screen_tail(name)
    lines = found.lines
    head = "its output"
    if len(lines) > WAIT_OUTPUT_LINES:
        head = f"the last {WAIT_OUTPUT_LINES} of its {len(lines)} lines"
        if saved := save_text(found.capture, lines):
            head += f"; {'what is kept' if found.cut else 'all'} of it: {saved}"
    if found.cut:
        head += "; its start is gone"
    return "\n".join(
        [f"--- {head} ---", *(lines[-WAIT_OUTPUT_LINES:] or ["[no output]"])]
    )


def output(slot: int | None, unread: bool, last: int, peek: bool = False) -> int:
    terminal = owner()
    chosen = [slot] if slot else [info["shell"] for info in shells(terminal)]
    picked: list[tuple[float, int, int, dict]] = []  # since, shell, log index, record
    for number in chosen:
        log = read_log(spool_dir(terminal, number))
        start = read_cursor(spool_dir(terminal, number)) if unread else 0
        picked += [
            (float(entry.get("since") or 0), number, index, entry)
            for index, entry in enumerate(log)
            if index >= start
        ]
    picked.sort(key=lambda item: item[:2])
    limit = MAX_COMMANDS if unread else max(1, last)
    omitted = max(0, len(picked) - limit) if unread else 0
    picked = picked[-limit:]
    if not picked:
        print(
            "No unread side shell output." if unread else "No side shell command yet."
        )
        return 0
    blocks = {}
    for number in sorted({item[1] for item in picked}):
        name = shell_name(terminal, number)
        spool = spool_dir(terminal, number)
        wanted = [(index, entry) for _, n, index, entry in picked if n == number]
        for index, entry in wanted:
            if found := captured(spool, entry):
                blocks[number, index] = found
        if all((number, index) in blocks for index, _ in wanted):
            continue
        # What the recorder missed is cut out of the screen's history, where it still is.
        log = read_log(spool)
        try:
            lines = split_history(read_history(name))
        except PartialHistory as note:
            raise SideError(
                f"{note}; try again once side shell {number} is idle"
            ) from note
        except SideError:
            found = current_host().lookup(name)
            if found is not None and found.address is not None:
                raise
            lines = []  # the shell is gone, and its history with it
        for index, located in enumerate(locate(lines, log)):
            blocks.setdefault((number, index), located)
    if omitted:
        print(f"[{omitted} older commands not shown]")
    print("\n\n".join(format_output(n, blocks[n, i]) for _, n, i, _ in picked))
    if peek:
        return 0
    for number in {item[1] for item in picked}:
        shown = [i for _, n, i, _ in picked if n == number]
        seen = max(shown) + 1
        spool = spool_dir(terminal, number)
        # The mark is one number: everything before it counts as read. A command not
        # shown here that is still unread must stay so, and then the mark stays put:
        # what was shown comes again with `--unread`, and nothing is lost.
        if min(shown) <= read_cursor(spool) < seen:
            try:
                write_cursor(spool, seen)
            except OSError as error:
                # The output was shown; only the mark is lost (a folder that cannot
                # be written, as inside a sandbox), so it shows again as unread next time.
                print(
                    f"side: side shell {number} will show this output as unread again: "
                    f"its read mark could not be saved ({error.strerror or error}). "
                    f"In a sandbox, allow writes to {cursor_path(spool).parent}.",
                    file=sys.stderr,
                )
    return 0


def send(slot: int | None, text: str) -> int:
    terminal = owner()
    slot = slot or default_slot(terminal)
    name = shell_name(terminal, slot)
    host = current_host()
    got = host.lookup(name)
    if not got or not got.live:
        raise SideError(f"side shell {slot} is not open")
    running = read_running(spool_dir(terminal, slot))
    host.send(name, text)
    note = f" (to the running command: {running['cmd']})" if running else ""
    print(f"Sent to side shell {slot}{note}.")
    return 0


def tell(
    slot: int | None,
    note: str | None = None,
    only_note: str | None = None,
    push: bool = False,
) -> int:
    """Type a finished command's result and the end of its output to the agent.

    `note` goes along with it; `only_note` is sent by itself. With `push` this one
    message is typed now, also where the shell leaves its notes for the digest.
    """
    terminal = owner()
    host = current_host()
    # Typed now, or kept for the digest (see delivers_now). Also kept when the agent is
    # not what is in front in its terminal: typed there, the text would reach something else.
    now = delivers_now(host) or push
    slot = slot or 1
    where = "the side shell" if slot == 1 else f"side shell {slot}"
    # The person's words go whole; only lines of output are cut to length.
    if only_note is not None:
        seen, why = agent_seen(host, terminal) if now else (False, None)
        typed = now and why is None
        lines = [f"Said from {where} with `tell`: {only_note}"]
        what = only_note
    else:
        spool = spool_dir(terminal, slot)
        log = read_log(spool)
        if not log:
            raise SideError(
                "no finished command to send"
                " (one typed or pasted with a leading space is not recorded)"
            )
        record = log[-1]
        printed = result_output(spool, shell_name(terminal, slot), record).split("\n")
        # The hook already sent this failure's result line (`.noted` holds its id):
        # send only what that left out, the output, and nothing when there is none.
        noted = read_record(spool / ".noted")
        already = bool(not note and noted and noted.get("id") == record.get("id"))
        found = captured(spool, record) if already else None
        # Asked only now, after every read that can wait on a recording: the agent may
        # have quit in the meantime.
        seen, why = agent_seen(host, terminal) if now else (False, None)
        typed = now and why is None
        if already:
            if found is not None and found.capture is not None and found.lines == []:
                has = "has" if typed else "will get, with its next prompt,"
                print(
                    f"The agent already {has} this failure, which printed nothing: {record['cmd'][:80]}"
                )
                return 0
            sent = "sent" if typed else "queued"
            header = f"Output of the failure already {sent} from {where} with `tell`: {record['cmd']}"
        else:
            header = f"Sent from {where} with `tell`: {format_result(record)}"
        lines = [
            header,
            *([f"Note: {note}"] if note else []),
            *(
                line
                if len(line) <= TELL_LINE_CHARS
                else line[:TELL_LINE_CHARS] + " […]"
                for line in printed
            ),
        ]
        what = record["cmd"]
    text = "\n".join(lines)
    if not typed:
        spool_record(spool_dir(terminal, slot), {"text": text})
        if why:
            print(
                f"Not typed: {why}. Kept for the agent's next prompt: {what[:80]}",
            )
            return 0
        print(f"Kept for the agent's next prompt: {what[:80]}")
        print(
            faint(
                f"Nothing is typed into the agent's terminal on {host.name}: it cannot "
                "tell a half-typed message from an empty box, so `side digest` hands "
                "this over at the agent's next prompt. `tell -p` types one message now; "
                "a side shell opened with `side --push` types them all."
            )
        )
        return 0
    # A Host that holds a message while the agent's input box has an unfinished draft
    # (Herdr) holds it for as long as that takes. `tell` runs in the shell's prompt
    # hook, so waiting here freezes the shell: past the grace, the Host is left to
    # deliver by itself.
    argv = host.tell_argv(terminal, text, agent=seen)
    result = run_detachable(
        *argv,
        grace=TELL_GRACE_SECONDS,
        failed=spool_dir(terminal, slot) / f"tell-failed.{time.time_ns()}",
        what=what[:80],
    )
    if result is None:
        print(
            f"Queued for the agent in {terminal}: {what[:80]}\n"
            "It is sent when the input box there is empty; this shell says so if "
            "that fails."
        )
        return 0
    if result.returncode != 0:
        raise SideError(
            result.stderr.strip() or f"the send to the agent exited {result.returncode}"
        )
    print(f"Sent to the agent in {terminal}: {what[:80]}")
    return 0


# The hook's one-line form of a failed command: only for a note made by hand.
FAILED_LINE = re.compile(r"exit=(-?\d+) dur=([\d.]+)s cwd=(.*) cmd=(.*)", re.DOTALL)


def failure_record(spool: Path, failed: str) -> dict:
    """The digest's record of the failed command the hook is telling about.

    The hook logged it just before (`.noted` holds its id); the line it passes is only
    a fallback, as its folder and command can hold anything.
    """
    # Marked, so that the digest lists it however many quiet ones came after it.
    wanted = (read_record(spool / ".noted") or {}).get("id")
    for entry in reversed(read_log(spool)):
        if wanted and entry.get("id") == wanted:
            logged = {key: entry.get(key) for key in ("exit", "dur", "cwd", "cmd")}
            return {**logged, "failed": True}
    found = FAILED_LINE.fullmatch(failed)
    if found:
        return {
            "exit": int(found[1]),
            "dur": float(found[2]),
            "cwd": found[3],
            "cmd": found[4],
            "failed": True,
        }
    return {"exit": "?", "dur": "?", "cwd": "?", "cmd": failed, "failed": True}


def note(slot: int, failed: str | None) -> int:
    """From the hook: tell the agent of a failed command, or of the shell closing.

    hc types no notes about a side shell (`--no-notify`), so these are the only ones. A
    close is told only when quiet commands are pending: ones the digest has not yet
    shown. They go along with it, and the digest does not show them again.
    """
    host = current_host()
    terminal = host.agent_terminal()
    where = "the side shell" if slot == 1 else f"side shell {slot}"
    spool = spool_dir(terminal, slot)
    if not delivers_now(host):
        # This Host would type into the agent's unfinished draft: the quiet commands
        # stay where they are, for the digest at the agent's next prompt, and a failed
        # one joins them, as it is not typed either.
        if failed is not None:
            spool_record(spool, failure_record(spool, failed))
        return 0
    seen, why = agent_seen(host, terminal)
    if why:
        # Left in the spool, as where nothing is typed: the next digest carries it.
        if failed is not None:
            spool_record(spool, failure_record(spool, failed))
            print(
                f"side: not typed, {why}. The failure is kept for the agent's next prompt."
            )
        elif any(spool.glob("*.json")):
            print(
                f"side: not typed, {why}. Its commands are kept for the agent's next prompt."
            )
        return 0
    if failed is not None:
        flag = f" --shell {slot}" if slot > 1 else ""
        text = f"Failed in {where}: {failed}\nWhat it printed: `side output{flag}`."
        what = failed
        # Kept as a claimed record while the note is on its way: if it is not typed,
        # as when the agent quit while hc held it, the record gets its name back and
        # the next digest carries the failure.
        paths: list[Path] = [
            spool_record(spool, failure_record(spool, failed), suffix=".claimed")
        ]
    else:
        # Claimed, so the digest doesn't show them too; given back if sending fails.
        paths = [
            claimed
            for path in sorted(spool.glob("*.json"))
            if (claimed := claim(path, ".claimed"))
        ]
        entries = [
            {**entry, "shell": slot} for path in paths if (entry := read_record(path))
        ]
        if not entries:
            for path in paths:
                path.unlink(missing_ok=True)
            return 0
        text = f"{where[0].upper()}{where[1:]} was closed.\n{format_digest(entries)}"
        what = f"{where} was closed"
    # Fully detached: the prompt or the closing shell does not wait for delivery. A
    # failure is left in the spool, for the next prompt to show, and the commands
    # return to it, for the digest.
    try:
        run_detachable(
            *host.tell_argv(terminal, text, agent=seen),
            grace=0,
            failed=spool / f"tell-failed.{time.time_ns()}",
            what=what[:80],
            claimed=paths,
            noted=spool / ".noted" if failed is not None else None,
        )
    except BaseException:
        for path in paths:
            unclaim(path)
        raise
    return 0


def run_tool(args: list[str]) -> int:
    claude_args: list[str] = []
    if args[:1] == ["fork"] and "--" in args:
        at = args.index("--")
        args, claude_args = args[:at], args[at + 1 :]
    parser = argparse.ArgumentParser(prog="side", add_help=False, exit_on_error=False)
    sub = parser.add_subparsers(dest="command", required=True)
    ls = sub.add_parser("ls", exit_on_error=False)
    ls.add_argument("--json", action="store_true")
    shot = sub.add_parser("screen", exit_on_error=False)
    shot.add_argument("--shell", type=parse_slot)
    shot.add_argument("--lines", type=int, default=0)
    out = sub.add_parser("output", exit_on_error=False)
    out.add_argument("--shell", type=parse_slot)
    which = out.add_mutually_exclusive_group()
    which.add_argument("--unread", action="store_true")
    which.add_argument("--last", type=int, default=1)
    out.add_argument("--peek", action="store_true")
    typed = sub.add_parser("send", exit_on_error=False)
    typed.add_argument("--shell", type=parse_slot)
    typed.add_argument("text")
    told = sub.add_parser("tell", exit_on_error=False)
    told.add_argument("--shell", type=parse_slot)
    said = told.add_mutually_exclusive_group()
    said.add_argument("--note")
    said.add_argument("--only-note")
    told.add_argument("--push", action="store_true")
    noted = sub.add_parser("note", exit_on_error=False)
    noted.add_argument("--shell", type=parse_slot, default=1)
    kind = noted.add_mutually_exclusive_group(required=True)
    kind.add_argument("--failed")
    kind.add_argument("--closed", action="store_true")
    forked = sub.add_parser("fork", exit_on_error=False)
    for flag in PLACE_FLAGS:
        forked.add_argument(flag, action="append_const", dest="places", const=flag)
    forked.add_argument("--no-window", action="store_true")
    forked.add_argument("--notify", action="store_true")
    forked.add_argument("prompt", nargs="?")
    for each in (parser, *sub.choices.values()):
        # `--win` is not `--window`: an option is written out in full.
        each.allow_abbrev = False
    try:
        opts, unknown = parser.parse_known_args(args)
    except (argparse.ArgumentError, SystemExit) as error:
        print(f"side: {error}\n\n{HELP}", end="", file=sys.stderr)
        return 2
    if options := [arg for arg in unknown if arg.startswith("-")]:
        print(unknown_option(options[0]), file=sys.stderr)
        return 2
    if unknown:
        print(
            f"side: unexpected argument {unknown[0]}. See side --help.", file=sys.stderr
        )
        return 2
    try:
        if opts.command == "ls":
            return list_shells(opts.json)
        if opts.command == "screen":
            return screen(opts.shell, max(0, opts.lines))
        if opts.command == "output":
            return output(opts.shell, opts.unread, opts.last, opts.peek)
        if opts.command == "tell":
            return tell(opts.shell, opts.note, opts.only_note, opts.push)
        if opts.command == "note":
            return note(opts.shell, opts.failed)
        if opts.command == "fork":
            try:
                place = place_from(opts.places or [], opts.no_window)
            except ValueError as error:
                print(f"side: {error}", file=sys.stderr)
                return 2
            return fork(opts.prompt, claude_args, place, opts.notify, opts.no_window)
        return send(opts.shell, opts.text)
    except SideError as error:
        print(f"side: {error}", file=sys.stderr)
        return 1


BOTH_WINDOW_FLAGS = "--window and --no-window cannot be used together"
# The flag that demands each place, for one call.
PLACE_FLAGS: dict[str, Place] = {f"--{place}": place for place in backends.PLACES}
# Words a person may try for a place. An unknown option made of one of them, or with
# one of the last few in it, is answered with the flags that are places.
PLACE_LIKE = frozenset({
    "left", "up", "top", "bottom", "below", "above", "under", "over", "beside",
    "next", "horizontal", "vertical", "float", "floating", "popup", "here", "new",
    "east", "west", "north", "south",
})  # fmt: skip
PLACE_PARTS = ("split", "pane", "tab", "window", "right", "down", "side")


def unknown_option(option: str) -> str:
    """The one line for an option `side` does not know; for a place-like one, the places."""
    word = option.lstrip("-").partition("=")[0].lower()
    if word in PLACE_LIKE or any(part in word for part in PLACE_PARTS):
        places = ", ".join(PLACE_FLAGS)
        return f"side: unknown option {option}. Places are {places}. See side --help."
    return f"side: unknown option {option}. See side --help."


def place_from(flags: list[str], no_window: bool) -> Place | None:
    """The place the flags demand, None for none; ValueError for flags that conflict."""
    found = list(dict.fromkeys(flags))
    if len(found) > 1:
        raise ValueError(
            f"{and_list(found)} cannot be used together: one place per call"
        )
    if no_window and found == ["--window"]:
        raise ValueError(BOTH_WINDOW_FLAGS)
    return PLACE_FLAGS[found[0]] if found else None


def parse_slot(text: str) -> int:
    slot = int(text)
    if slot < 1:
        raise ValueError(f"no side shell {slot}")
    return slot


def config_command(args: list[str]) -> int:
    """`side config`, `side config set KEY VALUE`, `side config unset KEY`."""
    try:
        match args:
            case []:
                print("\n".join(config.describe(os.environ)))
            case ["set", key, value]:
                print(config.change(os.environ, key, value))
            case ["unset", key]:
                print(config.change(os.environ, key, None))
            case _:
                print(
                    "side: usage: side config | side config set KEY VALUE"
                    " | side config unset KEY. See side --help.",
                    file=sys.stderr,
                )
                return 2
    except SideError as error:
        print(f"side: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"side: {config.path(os.environ)}: {error}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args[:1] in (
        ["ls"], ["screen"], ["output"], ["send"], ["tell"], ["note"], ["fork"],
    ):  # fmt: skip
        return run_tool(args)
    if args[:1] == ["mods"]:
        return mods.main(args[1:])
    if args[:1] == ["config"] and not {"-h", "--help"} & set(args):
        return config_command(args[1:])
    if args == ["digest"]:
        # A hook runs on every prompt: printing nothing must never break a session.
        try:
            digest(read_hook())
        except Exception:  # noqa: BLE001
            pass
        return 0
    if args[:1] == ["wait"]:
        rest, slot = args[1:], None
        try:
            if "--shell" in rest:
                at = rest.index("--shell")
                slot = parse_slot(rest[at + 1])
                del rest[at : at + 2]
            if len(rest) <= 1:
                return wait(float(rest[0]) if rest else WAIT_SECONDS, slot)
        except SideError as error:
            print(f"side: {error}", file=sys.stderr)
            return 1
        except (KeyError, ValueError, IndexError) as error:
            print(f"side: {error!r}", file=sys.stderr)
            return 1
    if "-h" in args or "--help" in args:
        print(HELP, end="")
        return 0
    known = (*PLACE_FLAGS, "--no-window", "--push")
    if unknown := [arg for arg in args if arg.startswith("-") and arg not in known]:
        print(unknown_option(unknown[0]), file=sys.stderr)
        return 2
    no_window = "--no-window" in args
    try:
        place = place_from([arg for arg in args if arg in PLACE_FLAGS], no_window)
    except ValueError as error:
        print(f"side: {error}", file=sys.stderr)
        return 2
    push = "--push" in args
    args = [arg for arg in args if arg not in known]
    choice = None
    if len(args) == 1 and args[0].isdigit():
        choice = int(args[0])
    if choice is not None and choice < 1:
        choice = None
    if args and args != ["new"] and choice is None:
        print(HELP, end="", file=sys.stderr)
        return 2
    try:
        open_shell(
            choice, new=args == ["new"], place=place, push=push, no_window=no_window
        )
    except (SideError, KeyError, OSError) as error:
        print(f"side: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
