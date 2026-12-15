"""A plain terminal window as the Viewer: a new OS window of a terminal emulator that
runs the Host's attach command (`hc attach <address>` for Herdr).

It is for a Herdr core with no Herdr app window and no kitty to ask, on a machine with
a display. Such a window cannot be asked what it shows (Ghostty on Linux has no remote
control), so it is opened once, for a terminal `side` has just started, and never
found again: `find_pane` always says None. The command to attach by hand is printed
every time.

The terminal program is the first of these that is set: SIDE_TERMINAL; `terminal` in
the config file; TERMINAL. `side` does not guess one: with none set, no window opens.
A value is a command line, split as a shell would. `-e` and the attach command are
added after it, unless it contains `{}`. Then each `{}` is replaced instead: a word
that is `{}` by the attach command's words, a `{}` inside a word by the attach command
quoted for a shell (`sh -c "exec {}"`).

The value `detect` (in SIDE_TERMINAL or the config file) looks for the terminal the
person sees the agent in: a process of this user's that runs the Host's attach command
for the agent's terminal on the same server, and the terminal emulator it runs under
(see `detect`). Linux only: it reads /proc.
"""

from collections.abc import Mapping
import os
from pathlib import Path, PurePath
import shlex
import shutil
import subprocess

from side_shell import config
from side_shell.backends import Host, Place, Problem, Runner, SideError, has_display
from side_shell.backends.kitty import on_core, process_env, same_command, server_of

# The word in a terminal's command line that the attach command replaces.
PLACEHOLDER = "{}"
# The value that asks `side` to find the terminal instead of naming one.
DETECT = "detect"
# What to tell a person who has named no terminal.
HOW_TO_SET = (
    "Set one with `side config set terminal <program>`, the SIDE_TERMINAL or TERMINAL"
    " variable, or the value detect."
)
# Programs that run a terminal of their own without being a window on a display: an
# attach command under one of these is not shown by a terminal `side` can start.
NOT_WINDOWS = frozenset({
    "tmux", "screen", "zellij", "dtach", "abduco", "sshd", "sshd-session",
    "mosh-server", "hc", "herdr", "herdr-core",
})  # fmt: skip
# What Linux adds to /proc/PID/exe when the program's file was replaced or removed.
DELETED = " (deleted)"
# How far up from the attach command a terminal emulator is looked for.
MAX_PARENTS = 64
# How long a new terminal has to fail before it counts as started.
START_SECONDS = 0.5
# What a side shell passes on to a `side` typed in it, so that it opens its windows on
# the same display with the same terminal (a Herdr terminal has the core's environment).
SHELL_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "SIDE_TERMINAL")
# How the line about a new window names a terminal whose program name is not its name.
DISPLAY_NAMES = {
    "ghostty": "Ghostty",
    "alacritty": "Alacritty",
    "wezterm": "WezTerm",
    "konsole": "Konsole",
    "gnome-terminal": "GNOME Terminal",
    "xfce4-terminal": "Xfce Terminal",
}


def unwrapped(program: str) -> str:
    """The program's own name: Nix wraps a program as `.name-wrapped`."""
    name = PurePath(program).name
    if name.startswith(".") and name.endswith("-wrapped"):
        name = name[1 : -len("-wrapped")]
    return name


def display_name(program: str) -> str:
    """The terminal program as a person names it: "Ghostty", from `/nix/.../ghostty`."""
    name = unwrapped(program)
    return DISPLAY_NAMES.get(name, name)


class NoTerminal(SideError):
    """No terminal program is named, or `detect` found none: the person can set one."""


# Reading /proc. Only this user's processes are read; a read that fails passes the
# process over.


def own_process(proc: Path, pid: int) -> bool:
    try:
        return (proc / str(pid)).stat().st_uid == os.getuid()
    except OSError:
        return False


def parent_and_tty(proc: Path, pid: int) -> tuple[int, int] | None:
    """The process's parent and controlling terminal (0 for none), from its stat."""
    try:
        fields = (proc / str(pid) / "stat").read_text().rpartition(")")[2].split()
        return int(fields[1]), int(fields[4])
    except (OSError, ValueError, IndexError):
        return None


def command_line(proc: Path, pid: int) -> list[str]:
    try:
        raw = (proc / str(pid) / "cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode(errors="replace") for part in raw.split(b"\0")[:-1]]


def attach_clients(
    host: Host, terminal: str, environ: Mapping[str, str], proc: Path
) -> list[int]:
    """This user's processes that run the Host's attach command for the terminal, on
    the same server: what kitty's viewer takes as a window that shows it."""
    argv = host.attach_argv(terminal)
    core = server_of(host, environ)
    try:
        pids = sorted(
            int(entry.name) for entry in proc.iterdir() if entry.name.isdigit()
        )
    except OSError:
        return []
    return [
        pid
        for pid in pids
        if pid != os.getpid()
        and own_process(proc, pid)
        and same_command(command_line(proc, pid), argv)
        and on_core(pid, core, proc)
    ]


def emulator_of(client: int, proc: Path) -> int | None:
    """The terminal emulator a process runs under: the first process above it whose
    controlling terminal is not the process's own (an emulator has none, or the one it
    was started from). None when the walk cannot be made."""
    found = parent_and_tty(proc, client)
    if found is None:
        return None
    pid, tty = client, found[1]
    for _ in range(MAX_PARENTS):
        step = parent_and_tty(proc, pid)
        if step is None or step[0] <= 1 or not own_process(proc, step[0]):
            return None
        pid = step[0]
        above = parent_and_tty(proc, pid)
        if above is None:
            return None
        if above[1] != tty:
            return pid
    return None


def runnable(pid: int, proc: Path, search: str) -> str | None:
    """The emulator as a program to start: its own name when PATH has it (a wrapped
    one's plain name), else the file it runs. None for one that is not a window on a
    display: a multiplexer, a remote login, or a process with no display in its
    environment."""
    try:
        program = os.readlink(proc / str(pid) / "exe")
    except OSError:
        program = (command_line(proc, pid) or [""])[0]
    # Linux marks the file of a program replaced on disk while it runs (an upgrade):
    # the file it names now, if any, is the new one.
    replaced = program.endswith(DELETED)
    program = program.removesuffix(DELETED)
    if not program:
        return None
    try:
        comm = (proc / str(pid) / "comm").read_text().strip()
    except OSError:
        comm = ""
    name = unwrapped(program)
    if name in NOT_WINDOWS or comm.partition(":")[0] in NOT_WINDOWS:
        return None
    env = process_env(pid, proc)
    if env is None or not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return None
    if shutil.which(name, path=search):
        return name
    # A replaced file that is gone (removed by an upgrade) cannot be started.
    return None if replaced and not os.access(program, os.X_OK) else program


def detect(
    host: Host, terminal: str, environ: Mapping[str, str], proc: Path = Path("/proc")
) -> str | None:
    """The terminal program that shows the terminal, found through its attach command;
    None when none is found.

    One step only: a client that runs the attach command for this terminal on the same
    server, and the emulator above it. A client that names no terminal (a bare
    `hc attach`) is not looked at.
    """
    search = environ.get("PATH", os.defpath)
    for client in attach_clients(host, terminal, environ, proc):
        emulator = emulator_of(client, proc)
        if emulator is not None and (program := runnable(emulator, proc, search)):
            return program
    return None


class TerminalViewer:
    name = "terminal"
    title = "a plain terminal window"
    # A new OS window is all it can open: a plain terminal has no pane or tab `side`
    # can reach.
    places: tuple[Place, ...] = ("window",)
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
        # The terminal, once found: `detect` looks through every process.
        self.found: tuple[list[str], str] | SideError | None = None
        # Whether the terminal was found by `detect`: its path is a program, never a
        # command line with {} in it.
        self.detected = False

    def config(self) -> config.Settings:
        # Read when first needed: picking this Viewer must not fail on the file.
        if self.settings is None:
            self.settings = config.load(self.environ)
        return self.settings

    def terminal(self) -> tuple[list[str], str]:
        """The terminal's command line, and where it was named.

        NoTerminal when none is named or `detect` finds none; SideError when the value
        cannot be used. Worked out once.
        """
        if self.found is None:
            try:
                self.found = self.find_terminal()
            except SideError as error:
                self.found = error
        if isinstance(self.found, SideError):
            raise self.found
        return self.found

    def nothing_detected(self, agent: str) -> str:
        """Why detect found no terminal: what it looked for, so that the person (or an
        agent reading the line) need not go and find out."""
        attach = self.host.attach_hint(agent)
        if any(attach_clients(self.host, agent, self.environ, Path("/proc"))):
            return (
                f"detect found `{attach}` running, but not under a terminal program"
                " on a display"
            )
        bare = attach.split()[0]
        return (
            f"detect found no `{attach}` running; a bare `{bare}` does not say which"
            " terminal it shows"
        )

    def find_terminal(self) -> tuple[list[str], str]:
        value, source = config.terminal_setting(self.config(), self.environ)
        if value is None:
            raise NoTerminal("no terminal set")
        where = {"file": f"`terminal` in {config.path(self.environ)}"}.get(
            source, source
        )
        if value.strip() == DETECT and source != "TERMINAL":
            agent = self.host.agent_terminal()
            program = detect(self.host, agent, self.environ)
            if program is None:
                raise NoTerminal(self.nothing_detected(agent))
            self.detected = True
            return [program], f"{where} = {DETECT}"
        try:
            words = shlex.split(value)
        except ValueError as error:
            raise SideError(f"{where} does not parse: {error}") from error
        # The first word must be the terminal: not empty ('""'), not the attach command.
        if not words or words[0] in ("", PLACEHOLDER):
            raise SideError(f"{where} names no program: {value!r}")
        return words, where

    def startable(self) -> bool:
        """Whether the terminal named is a program found here: asked before `side`
        tells someone that a window can be opened for the asking."""
        try:
            words, _ = self.terminal()
        except SideError:
            return False
        return shutil.which(words[0], path=self.environ.get("PATH")) is not None

    def command(self, address: str) -> list[str]:
        """The command line that opens a window attached to the terminal."""
        words, _ = self.terminal()
        attach = self.host.attach_argv(address)
        if self.detected or not any(PLACEHOLDER in word for word in words):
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

    # Viewer

    def no_window(self) -> bool:
        """No display: as in an ssh or mosh session without one."""
        return not has_display(self.environ)

    def no_window_note(self) -> str:
        return "No display to open a terminal window on."

    def place_problem(self, place: Place) -> Problem | None:
        """A window needs a terminal program that `side` can run."""
        try:
            self.terminal()
        except NoTerminal as error:
            return Problem(str(error), HOW_TO_SET)
        except SideError as error:
            return Problem(str(error))
        return None

    def opened(self, place: Place) -> str:
        try:
            words, _ = self.terminal()
        except SideError:
            return "in a new terminal window"
        return f"in a new {display_name(words[0])} window"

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
