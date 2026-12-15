"""A plain terminal window as the Viewer: a new OS window of a terminal emulator that
runs the Host's attach command (`hc attach <address>` for Herdr).

It is for a Herdr core with no Herdr app window and no kitty to ask, on a machine with
a display. Such a window cannot be asked what it shows (Ghostty on Linux has no remote
control), so it is opened once, for a terminal `side` has just started, and never
found again: `find_pane` always says None. The command to attach by hand is printed
every time.

The terminal program is, in this order: SIDE_TERMINAL; `terminal` in the config file;
TERMINAL; the first of PRESETS on PATH. A value is a command line, split as a shell
would. `-e` and the attach command are added after it, unless it contains `{}`. Then
each `{}` is replaced instead: a word that is `{}` by the attach command's words, a
`{}` inside a word by the attach command quoted for a shell (`sh -c "exec {}"`).
"""

from collections.abc import Mapping
import os
from pathlib import PurePath
import shlex
import shutil
import subprocess

from side_shell import config
from side_shell.backends import Host, Place, Runner, SideError, has_display

# Tried in this order when nothing names a terminal. Each takes `-e command args...`:
# kitty and Ghostty were run that way; i3-sensible-terminal passes it to the terminal
# it picks.
PRESETS = ("kitty", "ghostty", "i3-sensible-terminal")
# The word in a terminal's command line that the attach command replaces.
PLACEHOLDER = "{}"
# How long a new terminal has to fail before it counts as started.
START_SECONDS = 0.5
# What a side shell passes on to a `side` typed in it, so that it opens its windows on
# the same display with the same terminal (a Herdr terminal has the core's environment).
SHELL_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "SIDE_TERMINAL")


class TerminalViewer:
    name = "terminal"
    # Every place is a new OS window here: there is nothing else it can open.
    places: tuple[Place, ...] = ("right", "tab", "window")
    # It cannot be asked what its windows show (see the module's docstring).
    finds_views = False

    def __init__(
        self,
        host: Host,
        run: Runner,
        environ: Mapping[str, str] | None = None,
        settings: config.Settings | None = None,
    ):
        try:
            argv = host.attach_argv("probe")
        except (NotImplementedError, AttributeError) as error:
            raise SideError(
                f"the terminal viewer needs an attach command: {error}"
            ) from error
        if not argv or not all(isinstance(part, str) and part for part in argv):
            raise SideError(f"the {host.name} host has no attach command to run")
        self.host = host
        self.run = run
        self.environ = os.environ if environ is None else environ
        self.settings = settings
        # This call's --window (True) or --no-window (False); None follows the config.
        self.wanted: bool | None = None

    def config(self) -> config.Settings:
        # Read when first needed: picking this Viewer must not fail on the file.
        if self.settings is None:
            self.settings = config.load(self.environ)
        return self.settings

    def want_window(self, wanted: bool) -> None:
        """--window or --no-window for this call, over the config file's open_window."""
        self.wanted = wanted

    def opens(self) -> bool:
        return self.config().open_window if self.wanted is None else self.wanted

    def terminal(self) -> tuple[list[str], str]:
        """The terminal's command line, and where it was named; SideError if nowhere."""
        named = (
            (self.environ.get("SIDE_TERMINAL"), "SIDE_TERMINAL"),
            (self.config().terminal, f"`terminal` in {config.path(self.environ)}"),
            (self.environ.get("TERMINAL"), "TERMINAL"),
        )
        for value, source in named:
            if not value or not value.strip():
                continue
            try:
                words = shlex.split(value)
            except ValueError as error:
                raise SideError(f"{source} does not parse: {error}") from error
            # The first word must be the terminal: not empty ('""'), not the attach command.
            if not words or words[0] in ("", PLACEHOLDER):
                raise SideError(f"{source} names no program: {value!r}")
            return words, source
        search = self.environ.get("PATH", os.defpath)
        for program in PRESETS:
            if shutil.which(program, path=search):
                return [program], "PATH"
        raise SideError(
            f"no terminal program found (looked for {', '.join(PRESETS)}): set "
            f"SIDE_TERMINAL, or `terminal` in {config.path(self.environ)}"
        )

    def command(self, address: str) -> list[str]:
        """The command line that opens a window attached to the terminal."""
        words, _ = self.terminal()
        attach = self.host.attach_argv(address)
        if not any(PLACEHOLDER in word for word in words):
            return [*words, "-e", *attach]
        joined = shlex.join(attach)
        argv: list[str] = []
        for word in words:
            if word == PLACEHOLDER:
                argv.extend(attach)
            else:
                argv.append(word.replace(PLACEHOLDER, joined))
        return argv

    def child_env(self) -> dict[str, str]:
        """This process's environment with what the attach command needs to reach the
        same Host's server: a value of None removes the variable."""
        env = dict(self.environ)
        for name, value in self.host.attach_env(self.environ).items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = value
        return env

    def attach_line(self, address: str) -> str:
        return f"Attach it with: {self.host.attach_hint(address)}"

    # Viewer

    def no_window(self) -> bool:
        """No display, or no window wanted (open_window = false, or --no-window)."""
        return not has_display(self.environ) or not self.opens()

    def no_window_note(self, address: str) -> str:
        if not has_display(self.environ):
            why = "No display to open a terminal window on"
        elif self.wanted is False:
            why = "No window opened (--no-window)"
        else:
            why = (
                f"No window opened (open_window = false in {config.path(self.environ)})"
            )
        return f"{why}.\n{self.attach_line(address)}"

    def find_pane(self, address: str) -> str | None:
        return None

    def focus(self, address: str) -> None:
        # Nothing can be found to focus.
        return None

    def show(self, address: str, place: Place) -> bool:
        """Start the terminal, detached so that it outlives `side`.

        Every place is a new OS window. A terminal that cannot be started, or exits
        with an error within START_SECONDS, is a SideError; the side shell is not
        touched by it.
        """
        argv = self.command(address)
        program = PurePath(argv[0]).name
        try:
            child = subprocess.Popen(
                argv,
                env=self.child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                # Its own session: a signal to `side`'s terminal does not reach it.
                start_new_session=True,
            )
        except OSError as error:
            raise SideError(
                f"cannot start {program}: {error.strerror or error}"
            ) from error
        try:
            code = child.wait(START_SECONDS)
        except subprocess.TimeoutExpired:
            return True
        # A terminal that hands the window to one already running exits at once with 0.
        if code != 0:
            raise SideError(f"{program} exited at once with status {code}")
        return True

    def shell_env(self) -> Mapping[str, str]:
        return {name: value for name in SHELL_VARS if (value := self.environ.get(name))}
