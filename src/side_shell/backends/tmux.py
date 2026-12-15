"""tmux: one server is both the Host and the Viewer.

A pane is visible the moment it exists, so there is no separate step that shows a
terminal. The Host puts a new terminal where it is wanted when it starts it (a split to
the right of the agent's pane or below it, or a new window after the agent's), and the
Viewer only reports whether it is there and moves focus to it.

A terminal is a pane. Its address is the pane id (`%12`); its name is a pane option,
`@side_name`, set when it starts: a pane title is changed by the programs in it, and a
pane id is not known to a later process that only has the name.

Every call is plain `tmux`, which reaches the server the calling pane belongs to
through `$TMUX`. Tested with tmux 3.7; the commands used are older than 3.0 except
`set-option -p` and a command given as separate arguments.

The agent's terminal is `$TMUX_PANE`. tmux cannot tell that the agent's input box holds
a half-typed message, so this Host does not hold a message back: see `Capabilities`.
"""

from collections.abc import Mapping, Sequence
import hashlib
import os
import re
import shlex
import subprocess

from side_shell.backends import (
    PANE_PLACES,
    PLACE_WORDS,
    Capabilities,
    Host,
    Place,
    Problem,
    Runner,
    PlaceRefused,
    SideError,
    Terminal,
)

# Pane option that carries a terminal's name; user options start with @.
NAME_OPTION = "@side_name"
# Between the fields of one `list-panes` row. No field here contains it.
FIELD = "|"
# The program in front in a pane, as tmux names it.
FOREGROUND_FORMAT = "#{pane_current_command}"
PANE_ID = re.compile(r"%\d+")


def literal(text: str) -> str:
    """The text as one tmux argument that keeps a final semicolon.

    tmux ends a command at an argument that ends in a semicolon, so `echo a;` would be
    typed as `echo a`. A backslash before it keeps it a character of the text.
    """
    return text[:-1] + "\\;" if text.endswith(";") else text


def type_argv(pane: str, text: str) -> list[str]:
    """tmux's own arguments to type the text into the pane and press Enter."""
    typing = ["send-keys", "-t", pane, "-l", "--", literal(text)] if text else []
    return [
        "tmux",
        *typing,
        *([";"] if typing else []),
        "send-keys",
        "-t",
        pane,
        "Enter",
    ]


class TmuxHost:
    name = "tmux"
    # A new pane is put in its place the moment it starts, so a place tmux refuses
    # then (a pane too small to split) is known only from the start failing.
    places_at_start = True
    # tmux cannot see a draft in the agent's input box, so a message typed into it
    # would be appended to the draft and submitted with it. Nothing here holds one.
    # Nor does tmux tell a pane's parent when a terminal blocks, fails or exits.
    capabilities = Capabilities(holds_while_draft=False, can_notify=False)

    def __init__(self, run: Runner):
        self.run = run

    def own_terminal(self) -> str:
        pane = os.environ.get("TMUX_PANE")
        if not pane:
            raise SideError("run this inside a tmux pane")
        return pane

    def agent_terminal(self) -> str:
        # A side shell's own `side` passes the agent's pane as SIDE_OWNER; its own
        # $TMUX_PANE is the side shell's.
        pane = os.environ.get("SIDE_OWNER") or os.environ.get("TMUX_PANE")
        if not pane:
            raise SideError("run this inside a tmux pane")
        return pane

    def start(
        self,
        name: str,
        argv: Sequence[str],
        *,
        parent: str,
        cwd: str,
        env: Mapping[str, str] | None = None,
        notify: bool = False,
        place: Place = "right",
    ) -> str:
        # A new pane gets the tmux server's environment, not this process's: what the
        # program needs is named. `notify` has no tmux equivalent (see capabilities).
        prefix = (
            ["env", *(f"{key}={value}" for key, value in env.items())] if env else []
        )
        # Not selected (-d): focus is the Viewer's.
        if place == "tab":
            # After the parent's window (-a), as new-window would otherwise take the
            # parent's own index; and it wants a window, not a pane, to go by.
            asked = self.run(
                "tmux", "display-message", "-p", "-t", parent, "#{window_id}"
            )
            if asked.returncode != 0 or not asked.stdout.strip():
                raise SideError(asked.stderr.strip() or f"no tmux pane {parent}")
            where = ["new-window", "-d", "-a", "-t", asked.stdout.strip()]
        else:
            # -h: side by side (to the right); -v: one above the other (below).
            split = "-v" if place == "down" else "-h"
            where = ["split-window", split, "-d", "-t", parent]
        result = self.run(
            "tmux", *where, "-c", cwd, "-P", "-F", "#{pane_id}", "--", *prefix, *argv
        )
        if result.returncode < 0:
            # The tmux client was killed: the server may have made the pane all the same.
            raise SideError(f"tmux was ended by signal {-result.returncode}")
        if result.returncode != 0:
            # tmux answered with an error: no pane was made.
            raise PlaceRefused(result.stderr.strip() or "tmux could not start a pane")
        pane = result.stdout.strip()
        named = self.run("tmux", "set-option", "-p", "-t", pane, NAME_OPTION, name)
        if named.returncode != 0:
            # Without its name nothing could find it again.
            self.run("tmux", "kill-pane", "-t", pane)
            raise SideError(named.stderr.strip() or "tmux could not name the pane")
        return pane

    def stop(self, address: str) -> None:
        try:
            self.run("tmux", "kill-pane", "-t", address)
        except (OSError, subprocess.SubprocessError):
            pass

    def lookup(self, name: str) -> Terminal | None:
        # An address or a name. `list-panes -a` asks every session of the server.
        row = FIELD.join(
            ("#{pane_id}", "#{pane_dead}", f"#{{{NAME_OPTION}}}", "#{pane_start_path}")
        )
        try:
            result = self.run("tmux", "list-panes", "-a", "-F", row)
        except OSError:
            return None
        if result.returncode != 0:
            return None
        for line in result.stdout.splitlines():
            pane, dead, named, started = (line.split(FIELD) + ["", "", ""])[:4]
            if name in (pane, named) and name:
                # Only where it started: the pane's own folder is the recorder's, which
                # never leaves it, and there is no foreground program to report.
                return Terminal(address=pane, live=dead != "1", cwd=started or None)
        # The server answered, and no pane has that name: it has ended.
        return Terminal(address=None, live=False)

    def foreground_argv(self, terminal: str) -> tuple[str, ...]:
        # tmux names the program in front of a pane, not its whole command line.
        try:
            result = self.run(
                "tmux", "display-message", "-p", "-t", terminal, FOREGROUND_FORMAT
            )
        except OSError:
            return ()
        name = result.stdout.strip() if result.returncode == 0 else ""
        return (name,) if name else ()

    def pane(self, name: str) -> str:
        """The pane id for an address or a name; SideError when no live pane has it."""
        if PANE_ID.fullmatch(name):
            return name
        found = self.lookup(name)
        if not found or not found.live or not found.address:
            raise SideError(f"no tmux pane named {name}")
        return found.address

    def read(self, name: str, lines: int | None = None) -> str:
        pane = self.pane(name)
        # -S: where the text starts, in lines from the top of the screen; negative is
        # history, "-" all of it. Unwrapped, as the screen shows it: the hook's line
        # numbers count screen rows.
        start = "-" if lines is None else str(-lines)
        try:
            result = self.run("tmux", "capture-pane", "-p", "-t", pane, "-S", start)
        except OSError as error:
            raise SideError(f"tmux capture-pane failed: {error}") from error
        if result.returncode != 0:
            raise SideError(
                f"tmux capture-pane {name} failed: "
                f"{result.stderr.strip() or result.returncode}"
                " (tmux needs to run outside the sandbox)"
            )
        # The rows below the cursor are blank: the text ends where the terminal's does.
        text = result.stdout.rstrip("\n")
        return text + "\n" if text else ""

    def read_hint(self, name: str) -> str:
        return (
            f"tmux capture-pane -p -S - -t <pane with {NAME_OPTION} {name}>"
            " (tmux needs to run outside the sandbox)"
        )

    def send(self, name: str, text: str) -> None:
        result = self.run(*type_argv(self.pane(name), text))
        if result.returncode != 0:
            raise SideError(
                result.stderr.strip() or f"tmux send-keys exited {result.returncode}"
            )

    def tell_argv(self, target: str, text: str, *, agent: bool = False) -> list[str]:
        # Typed as keys: a line break in it is a new line in the agent's input box.
        return type_argv(target, text)

    def attach_argv(self, address: str) -> list[str]:
        return [
            "tmux", "attach-session", ";", "select-window", "-t", address, ";",
            "select-pane", "-t", address,
        ]  # fmt: skip

    def attach_env(self, environ: Mapping[str, str]) -> dict[str, str | None]:
        # Unchanged from before: `tmux attach-session` uses the window's own server.
        return {}

    def state_key(self) -> str | None:
        # Pane ids start at %0 on every server, and again after a restart. $TMUX is
        # "socket,server pid,session index", in the agent's pane and the side shell's
        # alike: the socket names the server and its pid this run of it, with no call
        # to tmux.
        head = os.environ.get("TMUX", "").rpartition(",")[0]
        socket, _, pid = head.rpartition(",")
        if not socket or not pid.isdigit():
            return None
        digest = hashlib.sha256(socket.encode()).hexdigest()[:12]
        return f"tmux-{digest}-{pid}"

    def attach_hint(self, address: str) -> str:
        # As typed in a shell, where ; must be quoted.
        target = shlex.quote(address)
        return (
            "tmux attach-session \\; select-window -t {0} \\; select-pane -t {0}"
        ).format(target)


class TmuxViewer:
    name = "tmux"
    title = "tmux"
    places = PANE_PLACES

    def __init__(self, host: Host, run: Runner):
        # The pane is the host's own: no other Host's terminals are in tmux.
        if host.name != "tmux":
            raise SideError(f"the tmux viewer needs the tmux host, not {host.name}")
        self.host = host
        self.run = run

    def no_window(self) -> bool:
        """The server does not answer: there is nothing to show a pane in."""
        try:
            return self.run("tmux", "display-message", "-p", "").returncode != 0
        except OSError:
            return True

    def no_window_note(self) -> str:
        return "tmux did not answer."

    def place_problem(self, place: Place) -> Problem | None:
        return None

    def opened(self, place: Place) -> str:
        # What `--tab` opens is what tmux calls a window.
        if place == "tab":
            return "in a new window in tmux"
        return f"{PLACE_WORDS[place]} in tmux"

    def find_pane(self, address: str) -> str | None:
        found = self.host.lookup(address)
        return found.address if found and found.live else None

    def focus(self, address: str) -> None:
        # The window first, so that the pane is in front when it is selected.
        self.run(
            "tmux", "select-window", "-t", address, ";", "select-pane", "-t", address
        )

    def show(self, address: str, place: Place) -> bool:
        # `TmuxHost.start` already put the pane where `place` says; nothing is left to
        # ask for. True when it is there.
        return self.find_pane(address) is not None

    def shell_env(self) -> Mapping[str, str]:
        # The side shell's pane has $TMUX, which names this server.
        return {}
