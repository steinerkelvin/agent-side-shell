"""Herdr: `hc` (the core) is the Host and `herdr-app` (the window) the Viewer."""

from collections.abc import Mapping, Sequence
import json
import os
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
    SideError,
    Terminal,
)

# What `hc read` takes for "all of it".
HISTORY_LINES = "1000000"
# What picks the core `hc` talks to: the session's name, a socket named outright, and
# the runtime folder its socket is found under.
CORE_VARS = ("HC_SESSION", "HC_SOCKET", "XDG_RUNTIME_DIR")
# Herdr is also what `side` falls back to when it finds no terminal system at all, so
# this is what a person in a bare terminal reads.
NO_TERMINAL = (
    "this terminal is not one `side` can work in. Start the agent in a Herdr terminal "
    "(`hc run claude`), in tmux, or in a kitty window with remote control on"
)


# A message for the agent, typed only while an agent is there to read it. hc holds a
# send while the agent's input box has a draft, and checks `--if` when the hold ends:
# if the agent quit meanwhile, the terminal has no status and nothing is typed into
# the shell left behind. An agent is idle or working, and may change between tries.
# hc exits 10 when the status does not match. `$3` is `agent` when the agent was just
# seen in front: then a terminal with no status, or one hc cannot find, has lost it
# since, and nothing is typed. Otherwise a program hc reports no status for is sent to
# as before, since the guard would refuse it always. So is an hc without `--if`.
GUARDED_NAME = "hc-send"
GUARDED_SEND = """case $(hc get "$1" --json 2>/dev/null) in
  ''|*'"status":null'*)
    [ "${3-}" = agent ] || exec hc send "$1" "$2"
    printf '%s\\n' "not typed, the agent is gone from $1" >&2
    exit 10 ;;
esac
for status in idle working idle; do
  err=$(hc send --if "$status" "$1" "$2" 2>&1 >/dev/null) && exit 0
  code=$?
  case $err in *'"usage"'*) exec hc send "$1" "$2" ;; esac
  [ $code -eq 10 ] || break
done
[ $code -eq 10 ] && err="not typed, no agent is ready for it in $1 ($err)"
printf '%s\\n' "$err" >&2
exit $code
"""


class HerdrHost:
    name = "herdr"
    # hc holds a message back while the agent's input box has an unfinished draft.
    capabilities = Capabilities(holds_while_draft=True)

    def __init__(self, run: Runner):
        self.run = run

    def own_terminal(self) -> str:
        terminal = os.environ.get("HC_TERMINAL_ID")
        if not terminal:
            raise SideError(NO_TERMINAL)
        return terminal

    def agent_terminal(self) -> str:
        # A side shell's own `side` passes the agent's terminal as SIDE_OWNER.
        terminal = os.environ.get("SIDE_OWNER") or os.environ.get("HC_TERMINAL_ID")
        if not terminal:
            raise SideError(NO_TERMINAL)
        return terminal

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
        # `place` is the Viewer's business here: herdr-app puts the pane where it is told.
        # A Herdr terminal starts with the core's environment: what it needs is named.
        prefix = (
            ["env", *(f"{key}={value}" for key, value in env.items())] if env else []
        )
        result = self.run(
            # Without notify, hc types no notes about it into the parent's terminal.
            "hc", "run", "--bg", "--json", "--name", name, "--parent", parent,
            "--outlive-parent", *([] if notify else ["--no-notify"]),
            "--cwd", cwd, "--", *prefix, *argv,
        )  # fmt: skip
        if result.returncode != 0:
            raise SideError(result.stderr.strip() or "hc run failed")
        return json.loads(result.stdout)["address"]

    def stop(self, address: str) -> None:
        # Ended, then taken off the list of finished terminals.
        for verb in ("kill", "rm"):
            try:
                self.run("hc", verb, address)
            except (OSError, subprocess.SubprocessError):
                return

    def lookup(self, name: str) -> Terminal | None:
        try:
            result = self.run("hc", "get", name, "--json")
            got = json.loads(result.stdout) if result.returncode == 0 else None
        except (OSError, ValueError):
            return None
        if not isinstance(got, dict):
            return None
        front = got.get("foreground")
        front = front if isinstance(front, dict) else {}
        return Terminal(
            address=got.get("address"),
            live=got.get("state") == "live",
            # hc's top-level cwd is where it started; foreground's is where it is now.
            cwd=got.get("cwd"),
            foreground_cwd=front.get("cwd"),
            foreground_argv=tuple(front.get("argv") or ()),
        )

    def foreground_argv(self, terminal: str) -> tuple[str, ...]:
        found = self.lookup(terminal)
        return found.foreground_argv if found and found.live else ()

    def read(self, name: str, lines: int | None = None) -> str:
        count = HISTORY_LINES if lines is None else str(lines)
        try:
            result = self.run("hc", "read", name, "--lines", count)
        except OSError as error:
            raise SideError(f"hc read failed: {error}") from error
        if result.returncode != 0:
            raise SideError(
                f"hc read {name} failed: {result.stderr.strip() or result.returncode}"
                " (hc needs to run outside the sandbox)"
            )
        return result.stdout

    def read_hint(self, name: str) -> str:
        return f"hc read {name} (hc needs to run outside the sandbox)"

    def send(self, name: str, text: str) -> None:
        # From an agent's terminal hc marks a send as that agent's message; a shell
        # would run the mark as part of the command.
        result = self.run("env", "-u", "HC_TERMINAL_ID", "hc", "send", name, text)
        if result.returncode != 0:
            raise SideError(
                result.stderr.strip() or f"hc send exited {result.returncode}"
            )

    def tell_argv(self, target: str, text: str, *, agent: bool = False) -> list[str]:
        # From the side shell's terminal, hc marks the text as coming from it.
        mode = ["agent"] if agent else []
        return ["sh", "-c", GUARDED_SEND, GUARDED_NAME, target, text, *mode]

    def attach_argv(self, address: str) -> list[str]:
        return ["hc", "attach", address]

    def attach_hint(self, address: str) -> str:
        return shlex.join(self.attach_argv(address))

    def attach_env(self, environ: Mapping[str, str]) -> dict[str, str | None]:
        # A selector this process lacks is removed (None): one left over where the
        # attach runs would pick another core. The runtime folder is only ever set.
        env: dict[str, str | None] = {
            name: environ.get(name) or None for name in CORE_VARS
        }
        if env.get("XDG_RUNTIME_DIR") is None:
            env.pop("XDG_RUNTIME_DIR", None)
        return env

    def state_key(self) -> str | None:
        # Terminal ids are the core's own: one folder for all of them, as always.
        return None


class HerdrViewer:
    name = "herdr"
    title = "the Herdr app"
    places = PANE_PLACES

    def __init__(self, host: Host, run: Runner):
        # `herdr-app` shows the terminals of the Herdr core only.
        if host.name != "herdr":
            raise SideError(f"the herdr viewer needs the herdr host, not {host.name}")
        self.host = host
        self.run = run
        # Set when the app has a window that does not show the agent's terminal: the
        # person does not look there, so it counts as no window (see select_viewer).
        self.absent = False
        # Whether the app has no window, once asked: it is asked once a call.
        self.windowless: bool | None = None

    def look(self, terminal: str) -> None:
        """Ask the app once whether it has a window, and whether it shows the terminal."""
        result = self.run("herdr-app", "ls")
        self.windowless = result.returncode != 0 and "no Herdr window" in result.stderr
        if result.returncode == 0:
            self.absent = self.pane_in(result.stdout, terminal) is None

    def no_window(self) -> bool:
        """No Herdr app window is open, as in a remote session: nothing can show a pane."""
        if self.absent:
            return True
        if self.windowless is None:
            result = self.run("herdr-app", "ls")
            self.windowless = (
                result.returncode != 0 and "no Herdr window" in result.stderr
            )
        return self.windowless

    def no_window_note(self) -> str:
        if self.absent:
            return "The Herdr app does not show the agent's terminal."
        return "No Herdr app window to show it in."

    def place_problem(self, place: Place) -> Problem | None:
        return None

    def opened(self, place: Place) -> str:
        return f"{PLACE_WORDS[place]} in the Herdr app"

    def find_pane(self, address: str) -> str | None:
        result = self.run("herdr-app", "ls")
        if result.returncode != 0:
            return None
        return self.pane_in(result.stdout, address)

    @staticmethod
    def pane_in(listing: str, address: str) -> str | None:
        """The pane that shows the terminal in a `herdr-app ls`; None for none."""
        for space in json.loads(listing)["spaces"]:
            for tab in space["tabs"]:
                for terminal in tab["terminals"]:
                    if terminal.get("terminal") == address and terminal.get("pane"):
                        return terminal["pane"]
        return None

    def focus(self, address: str) -> None:
        self.run("herdr-app", "do", "pane.focus", "--terminal", address)

    def show(self, address: str, place: Place) -> bool:
        # The window learns about a new terminal a moment after the core starts it,
        # so this is refused until then. `--place` takes right, down and tab.
        result = self.run(
            "herdr-app", "do", "terminal.keep", "--terminal", address, "--place", place
        )
        return result.returncode == 0

    def shell_env(self) -> Mapping[str, str]:
        # `herdr-app` finds its window by itself.
        return {}
