"""kitty: its own windows as a Host and Viewer, and a Viewer for another Host's terminals.

An agent in a plain kitty window gets its side shell as another kitty window, as tmux
gives one as another pane: kitty is then both the Host and the Viewer. A window is
visible the moment it exists, so the Host puts it where it is wanted when it starts it
(a split to the right of the agent's window or below it, a tab, or an OS window of its
own) and the Viewer only reports whether it is there and moves the focus to it. A split
needs the splits layout in that tab; `side` never switches the layout itself.

kitty also shows the terminals of a Host with an attach command (`hc attach <address>`
for Herdr) by running that command in a new kitty window. A window opened for a
terminal carries a user variable, `side_address`, naming it, so that a later `side`
process finds the window again; a window someone opened by hand with the attach command
is found by its command line.

Everything goes through remote control (`kitty @`), on the listen socket named by
SIDE_KITTY_SOCKET or KITTY_LISTEN_ON (set inside kitty when `listen_on` is configured).
kitty needs, in kitty.conf:

    allow_remote_control socket-only
    listen_on unix:/tmp/kitty-{kitty_pid}
    enabled_layouts splits,*

As a Host, a window is a terminal. Its address is the window id (`12`), and its name a
user variable, `side_name`, set when it starts. Window ids start at 1 in every kitty,
so the spools are kept per kitty (see `state_key`). kitty cannot tell that the agent's
input box holds a half-typed message, so this Host does not hold a message back.
Tested with kitty 0.49.
"""

from collections.abc import Iterator, Mapping, Sequence
import glob
import hashlib
import json
import os
from pathlib import Path, PurePath
import socket
import stat
import subprocess
import time

from side_shell.backends import (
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

# Checked in this order; the first that is set and not empty is the socket.
SOCKET_VARS = ("SIDE_KITTY_SOCKET", "KITTY_LISTEN_ON")
# Where the listen sockets of the recommended `listen_on unix:/tmp/kitty-{kitty_pid}`
# are, as a pattern; SIDE_KITTY_SOCKETS names another.
SOCKET_PATTERN = "/tmp/kitty-*"
SOCKETS_VAR = "SIDE_KITTY_SOCKETS"
# How long a socket may take to accept a connection before it counts as dead.
PROBE_SECONDS = 0.2
# How long one `kitty @` call may take before it is ended.
REMOTE_SECONDS = 5.0
# While looking for a kitty that shows a terminal: how long one may take to list its
# windows, and how long the whole search may take, the look for sockets included. Past
# either, the Host's own Viewer is used, as if no kitty were there.
LIST_SECONDS = 1.0
SEARCH_SECONDS = 2.0
# The user variable a window opened by `side` to show another Host's terminal carries.
ADDRESS_VAR = "side_address"
# With it, the server that terminal is on (see core_mark).
CORE_VAR = "side_core"
# The user variable that names a window `side` started as a terminal of its own.
NAME_VAR = "side_name"
# What kitty's own message says when nothing listens on the socket.
UNREACHABLE = "Failed to connect"
# What `send-text` types for Enter; kitty reads the text with Python's escapes.
ENTER = "\\r"
# Types the text, then Enter on its own: `$1` the socket, `$2` the window id, `$3` the
# text as `send-text` takes it (empty for none). `send-text` succeeds when no window
# matches, so `ls` asks first: a closed window fails and the note stays in the spool.
TYPE_SCRIPT = (
    'kitty @ --to "$1" ls --match "id:$2" >/dev/null'
    ' && { [ -z "$3" ] || kitty @ --to "$1" send-text --match "id:$2" -- "$3"; }'
    ' && kitty @ --to "$1" send-text --match "id:$2" -- "$4"'
)

HOW_TO_LISTEN = (
    "start kitty with `--listen-on unix:/tmp/kitty-sock` and "
    "`-o allow_remote_control=socket-only`, or set `listen_on` and "
    "`allow_remote_control` in kitty.conf"
)


def env_address(environ: Mapping[str, str]) -> str | None:
    """The address `kitty @ --to` takes, from the environment; None if it names none."""
    for name in SOCKET_VARS:
        if value := environ.get(name):
            # A bare path is a Unix socket.
            return f"unix:{value}" if value.startswith("/") else value
    return None


def listen_address(environ: Mapping[str, str]) -> str:
    """The address `kitty @ --to` takes, from the environment; SideError if none."""
    if address := env_address(environ):
        return address
    raise SideError(
        f"kitty viewer: no listen socket (set KITTY_LISTEN_ON); {HOW_TO_LISTEN}"
    )


def socket_pattern(environ: Mapping[str, str]) -> str:
    return environ.get(SOCKETS_VAR) or SOCKET_PATTERN


def is_socket(path: str) -> bool:
    """A socket of this user's: the folder searched (/tmp) is one anybody can write in."""
    try:
        found = os.stat(path)
    except OSError:
        return False
    return stat.S_ISSOCK(found.st_mode) and found.st_uid == os.getuid()


def live_sockets(pattern: str, deadline: float | None = None) -> list[str]:
    """The sockets matching the pattern that something accepts a connection on.

    A kitty that ended can leave its socket file behind: a connection that is refused
    there costs no `kitty @` call. Past `deadline` (a time.monotonic value) the rest
    are not tried.
    """
    found = []
    for path in sorted(glob.glob(pattern)):
        if deadline is not None and time.monotonic() >= deadline:
            break
        if not is_socket(path):
            continue
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(PROBE_SECONDS)
            try:
                probe.connect(path)
            except OSError:
                continue
        found.append(path)
    return found


def own_address(environ: Mapping[str, str]) -> str:
    """The socket of the kitty this window belongs to; SideError when none is known.

    The one named in the environment, else the one `listen_on unix:/tmp/kitty-{kitty_pid}`
    gives this window's kitty (KITTY_PID). Another kitty's socket is never taken: its
    window ids are not this one's.
    """
    if address := env_address(environ):
        return address
    pid = environ.get("KITTY_PID", "")
    if pid.isdigit():
        path = socket_pattern(environ).replace("*", pid, 1)
        if is_socket(path):
            return f"unix:{path}"
    raise SideError(
        f"kitty: no listen socket for this window (set KITTY_LISTEN_ON); {HOW_TO_LISTEN}"
    )


def attach_command(host: Host) -> list[str]:
    """What the Host runs to show a terminal; SideError when it has none to run."""
    try:
        argv = host.attach_argv("probe")
    except (NotImplementedError, AttributeError) as error:
        raise SideError(
            f"the kitty viewer needs a host with an attach command: {error}"
        ) from error
    if not argv or not all(isinstance(part, str) and part for part in argv):
        raise SideError(f"the {host.name} host has no attach command kitty can run")
    return argv


def same_command(cmdline: list[str], argv: list[str]) -> bool:
    """Whether kitty's record of a window's command is `argv`.

    kitty records the program by its full path, so only its name is compared.
    """
    return (
        len(cmdline) == len(argv)
        and bool(cmdline)
        and PurePath(cmdline[0]).name == PurePath(argv[0]).name
        and cmdline[1:] == argv[1:]
    )


def core_of(host: Host, environ: Mapping[str, str]) -> dict[str, str | None]:
    """What picks the Host's server from here: the variables its attach command needs."""
    return dict(getattr(host, "attach_env", lambda environ: {})(environ))


def server_of(host: Host, environ: Mapping[str, str]) -> dict[str, str | None]:
    """What tells the Host's server from another one, for comparing two processes.

    More than a window is started with: the runtime folder, where a server's socket is
    looked for by default, counts even when it is not set here. Not when a socket is
    named outright (HC_SOCKET): that one is the server, whatever the folder.
    """
    core = core_of(host, environ)
    if not core or core.get("HC_SOCKET"):
        return {
            name: value for name, value in core.items() if name != "XDG_RUNTIME_DIR"
        }
    return {**core, "XDG_RUNTIME_DIR": environ.get("XDG_RUNTIME_DIR") or None}


def core_mark(core: Mapping[str, str | None]) -> str:
    """A short name for that server, kept on a window `side` opens for one of its terminals."""
    return hashlib.sha256(json.dumps(sorted(core.items())).encode()).hexdigest()[:16]


def process_env(pid: object, proc: Path = Path("/proc")) -> dict[str, str] | None:
    """The environment a process started with; None where it cannot be read."""
    try:
        raw = (proc / str(int(pid)) / "environ").read_bytes()  # type: ignore[call-overload]
    except (OSError, TypeError, ValueError):
        return None
    pairs = (item.partition(b"=") for item in raw.split(b"\0") if item)
    return {
        name.decode(errors="replace"): value.decode(errors="replace")
        for name, _, value in pairs
    }


def on_core(
    pid: object, core: Mapping[str, str | None], proc: Path = Path("/proc")
) -> bool:
    """Whether the process would reach the same server; False when that cannot be known.

    A terminal's address (`t2`) is only good on its own server: a window attached to
    another server's `t2` shows another terminal.
    """
    if not core:
        return True
    env = process_env(pid, proc)
    return env is not None and all(
        (env.get(name) or None) == value for name, value in core.items()
    )


def shows(
    window: dict, address: str, argv: list[str], core: Mapping[str, str | None]
) -> bool:
    """Whether the window shows that terminal of that server.

    One `side` opened carries the terminal and the server as user variables. One opened
    by hand runs the attach command, started with it or typed in a shell, and its
    process says which server it reaches.
    """
    marks = window.get("user_vars") or {}
    if marks.get(ADDRESS_VAR) == address and marks.get(CORE_VAR) == core_mark(core):
        return True
    commands = [(window.get("cmdline") or [], window.get("pid"))] + [
        (process.get("cmdline") or [], process.get("pid"))
        for process in window.get("foreground_processes") or []
    ]
    return any(
        same_command(command, argv) and on_core(pid, core) for command, pid in commands
    )


def windows_of(listing: list[dict]) -> Iterator[tuple[dict, dict, dict]]:
    """Every window of a `kitty @ ls`, with its OS window and tab."""
    for os_window in listing:
        for tab in os_window.get("tabs", []):
            for window in tab.get("windows", []):
                yield os_window, tab, window


def focused(os_window: dict, tab: dict, window: dict) -> bool:
    """The window gets the keys: it, its tab and its OS window all have the focus."""
    return all(bool(part.get("is_focused")) for part in (os_window, tab, window))


def front(window: dict) -> tuple[tuple[str, ...], str | None]:
    """The command line of the program in front in the window, and its folder.

    kitty lists every process in the terminal's foreground group. The one that leads
    it, the program the shell started, is taken to be the oldest, the lowest pid: what
    it starts comes later. Nothing when kitty lists none.
    """
    processes = [
        process
        for process in window.get("foreground_processes") or []
        if isinstance(process, dict) and process.get("cmdline")
    ]
    if not processes:
        return (), None
    first = min(processes, key=lambda process: process.get("pid") or 0)
    return tuple(first["cmdline"]), first.get("cwd")


# Where `launch` puts a split: vsplit is side by side, hsplit one above the other.
LOCATIONS: dict[Place, str] = {
    "right": "--location=vsplit",
    "down": "--location=hsplit",
}


def layout_problem(tab: dict | None, socket: str, match: str = "") -> Problem | None:
    """Why kitty cannot split a window of the tab now; None when it can.

    A split only happens in the splits layout. `side` never changes the layout itself:
    the hint names the command, on the socket `side` uses, so it works typed anywhere.
    `match` picks the tab for it (`window_id:3`); without it, kitty's active tab.
    """
    if tab is None:
        return None
    enabled = [
        str(layout).partition(":")[0] for layout in tab.get("enabled_layouts", [])
    ]
    if "splits" not in enabled:
        return Problem(
            "kitty has no splits layout enabled",
            "To split, add `enabled_layouts splits,*` to kitty.conf.",
        )
    layout = tab.get("layout")
    if layout != "splits":
        where = f" --match {match}" if match else ""
        return Problem(
            f"kitty layout {layout}",
            f"To split, run: kitty @ --to {socket} goto-layout{where} splits",
        )
    return None


def require_splits(
    tab: dict | None, socket: str, place: Place, match: str = ""
) -> None:
    """SideError when kitty cannot split the tab now; see layout_problem."""
    if problem := layout_problem(tab, socket, match):
        hint = f". {problem.hint}" if problem.hint else ""
        raise SideError(f"{place} not possible here ({problem.reason}){hint}")


def typed(text: str) -> str:
    """The text as `send-text` takes it to type it as it is: kitty reads escapes in it."""
    return text.replace("\\", "\\\\")


class Remote:
    """`kitty @` on one socket."""

    run: Runner
    socket: str

    # A kitty that takes the connection and never answers does not hold `side` up.
    seconds: float = REMOTE_SECONDS

    def remote(self, *args: str):
        argv = ("kitty", "@", "--to", self.socket, *args)
        try:
            try:
                return self.run(*argv, timeout=self.seconds)
            except TypeError:
                # A runner that takes no time limit.
                return self.run(*argv)
        except subprocess.TimeoutExpired as error:
            raise SideError(
                f"kitty did not answer on {self.socket} in {self.seconds:g}s"
            ) from error
        except OSError as error:
            raise SideError(f"cannot run kitty: {error}") from error

    def unreachable(self, result) -> bool:
        return result.returncode != 0 and UNREACHABLE in result.stderr

    def listing(self) -> list[dict] | None:
        """`kitty @ ls`: its OS windows; None when nothing answers on the socket."""
        result = self.remote("ls")
        if self.unreachable(result):
            return None
        if result.returncode != 0:
            raise SideError(
                f"kitty did not accept remote control on {self.socket}: "
                f"{result.stderr.strip() or result.returncode}; "
                "set `allow_remote_control socket-only` (or `yes`) in kitty.conf"
            )
        try:
            listing = json.loads(result.stdout)
        except ValueError as error:
            raise SideError(f"kitty @ ls did not return JSON: {error}") from error
        return listing if isinstance(listing, list) else None

    def answering(self) -> list[dict]:
        listing = self.listing()
        if listing is None:
            raise SideError(f"kitty is not answering on {self.socket}; {HOW_TO_LISTEN}")
        return listing


class KittyHost(Remote):
    name = "kitty"
    # A new window is put in its place the moment it starts (see TmuxHost).
    places_at_start = True
    # kitty cannot see a draft in the agent's input box, so a message typed into it
    # would be appended to the draft and submitted with it. Nothing here holds one.
    # Nor does kitty tell anyone when a window's program blocks, fails or exits.
    capabilities = Capabilities(holds_while_draft=False, can_notify=False)

    def __init__(self, run: Runner, environ: Mapping[str, str] | None = None):
        self.run = run
        self.environ = os.environ if environ is None else environ
        self.found: str | None = None

    @property
    def socket(self) -> str:  # type: ignore[override]
        # Found when first needed: picking the Host must not fail on it.
        if self.found is None:
            self.found = own_address(self.environ)
        return self.found

    def own_terminal(self) -> str:
        window = self.environ.get("KITTY_WINDOW_ID")
        if not window:
            raise SideError("run this inside a kitty window")
        return window

    def agent_terminal(self) -> str:
        # A side shell's own `side` passes the agent's window as SIDE_OWNER; its own
        # KITTY_WINDOW_ID is the side shell's.
        window = self.environ.get("SIDE_OWNER") or self.environ.get("KITTY_WINDOW_ID")
        if not window:
            raise SideError("run this inside a kitty window")
        return window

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
        # `notify` has no kitty equivalent (see capabilities).
        listing = self.answering()
        if place == "window":
            where = ["--type=os-window"]
        else:
            tab = next(
                (t for _, t, w in windows_of(listing) if str(w.get("id")) == parent),
                None,
            )
            if tab is None:
                raise SideError(f"no kitty window {parent} on {self.socket}")
            # The parent's tab, wherever the focus is.
            where = ["--match", f"window_id:{parent}"]
            if place == "tab":
                where += ["--type=tab"]
            else:
                try:
                    require_splits(tab, self.socket, place, f"window_id:{parent}")
                except SideError as error:
                    # Before anything is launched.
                    raise PlaceRefused(str(error)) from error
                where += ["--next-to", f"id:{parent}", LOCATIONS[place]]
        # The window starts with kitty's environment, not this process's: what the
        # program needs is named. Not focused: focus is the Viewer's.
        result = self.remote(
            "launch", *where, "--keep-focus", "--cwd", cwd,
            "--var", f"{NAME_VAR}={name}",
            *(f"--env={key}={value}" for key, value in (env or {}).items()),
            *argv,
        )  # fmt: skip
        window = result.stdout.strip()
        if result.returncode < 0:
            # The kitty client was killed: kitty may have made the window all the same.
            raise SideError(f"kitty @ launch was ended by signal {-result.returncode}")
        if result.returncode != 0:
            # kitty answered with an error: no window was made. (No answer in time is
            # a plain SideError from remote(): the window may exist.)
            raise PlaceRefused(
                f"kitty @ launch failed: {result.stderr.strip() or result.returncode}"
            )
        if not window.isdigit():
            raise SideError(f"kitty @ launch gave no window id: {window[:80]!r}")
        return window

    def stop(self, address: str) -> None:
        try:
            self.remote("close-window", "--match", f"id:{address}")
        except (OSError, subprocess.SubprocessError, SideError):
            pass

    def lookup(self, name: str) -> Terminal | None:
        # An address (the window id) or a name (its user variable).
        try:
            listing = self.listing()
        except SideError:
            return None
        if listing is None:
            return None
        for _, _, window in windows_of(listing):
            address = str(window.get("id"))
            named = (window.get("user_vars") or {}).get(NAME_VAR)
            if name and name in (address, named):
                argv, here = front(window)
                # kitty gives the folder the window's own program is in now: for a
                # side shell, its recorder, which never leaves the one it started in.
                return Terminal(
                    address=address,
                    live=True,
                    cwd=window.get("cwd"),
                    foreground_cwd=here,
                    foreground_argv=argv,
                )
        # kitty answered, and no window has that name: it has closed.
        return Terminal(address=None, live=False)

    def foreground_argv(self, terminal: str) -> tuple[str, ...]:
        found = self.lookup(terminal)
        return found.foreground_argv if found and found.live else ()

    def window(self, name: str) -> str:
        """The window id for an address or a name; SideError when no window has it.

        Asked even for an id: `send-text` succeeds when no window matches.
        """
        found = self.lookup(name)
        if not found or not found.live or not found.address:
            raise SideError(f"no kitty window named {name}")
        return found.address

    def tab_of(self, window: str) -> dict | None:
        """The tab the window is in; None when kitty lists no such window."""
        listing = self.answering()
        return next(
            (tab for _, tab, w in windows_of(listing) if str(w.get("id")) == window),
            None,
        )

    def read(self, name: str, lines: int | None = None) -> str:
        window = self.window(name)

        def rows(extent: str) -> list[str]:
            # Wrap markers keep a long line as the rows the screen shows, as tmux does:
            # the hook's line numbers count screen rows.
            result = self.remote(
                "get-text", "--match", f"id:{window}", "--extent", extent,
                "--add-wrap-markers",
            )  # fmt: skip
            if result.returncode != 0:
                raise SideError(
                    f"kitty @ get-text {name} failed: "
                    f"{result.stderr.strip() or result.returncode}"
                    " (kitty needs to run outside the sandbox)"
                )
            text = result.stdout.replace("\r\n", "\n").replace("\r", "\n")
            return text.removesuffix("\n").split("\n")

        # get-text gives the screen or all of the history, nothing between: the screen
        # with some lines above it is the end of all of it, as long as the screen is.
        if lines is None:
            kept = rows("all")
        elif lines <= 0:
            kept = rows("screen")
        else:
            kept = rows("all")[-(len(rows("screen")) + lines) :]
        # The rows below the cursor are blank: the text ends where the terminal's does.
        text = "\n".join(kept).rstrip("\n")
        return text + "\n" if text else ""

    def read_hint(self, name: str) -> str:
        return (
            f"kitty @ get-text --match var:{NAME_VAR}={name} --extent all"
            " (kitty needs to run outside the sandbox)"
        )

    def send(self, name: str, text: str) -> None:
        window = self.window(name)
        for chunk in ([typed(text)] if text else []) + [ENTER]:
            result = self.remote("send-text", "--match", f"id:{window}", "--", chunk)
            if result.returncode != 0:
                raise SideError(
                    result.stderr.strip()
                    or f"kitty @ send-text exited {result.returncode}"
                )

    def tell_argv(self, target: str, text: str, *, agent: bool = False) -> list[str]:
        # Typed as keys, then Enter on its own: a line break in it is a new line in the
        # agent's input box, as on tmux.
        return ["sh", "-c", TYPE_SCRIPT, "sh", self.socket, target, typed(text), ENTER]

    def attach_argv(self, address: str) -> list[str]:
        # A kitty window cannot be shown in another terminal: this only brings it up.
        return ["kitty", "@", "focus-window", "--match", f"id:{address}"]

    def attach_hint(self, address: str) -> str:
        return " ".join(self.attach_argv(address))

    def attach_env(self, environ: Mapping[str, str]) -> dict[str, str | None]:
        return {}

    def state_key(self) -> str | None:
        # Window ids start at 1 in every kitty. KITTY_PID names the kitty, in the
        # agent's window and the side shell's alike, and KITTY_PUBLIC_KEY, made anew
        # each time kitty starts, tells a later kitty with the same pid apart.
        pid = self.environ.get("KITTY_PID", "")
        if not pid.isdigit():
            return None
        key = self.environ.get("KITTY_PUBLIC_KEY", "")
        run = f"-{hashlib.sha256(key.encode()).hexdigest()[:12]}" if key else ""
        return f"kitty-{pid}{run}"


class KittyViewer(Remote):
    name = "kitty"
    title = "kitty"
    places: tuple[Place, ...] = ("right", "down", "tab", "window")

    def __init__(
        self, host: Host, run: Runner, environ: Mapping[str, str] | None = None
    ):
        self.host = host
        self.run = run
        self.environ = os.environ if environ is None else environ
        # kitty's own windows: the Host puts a window where it is wanted.
        self.own = isinstance(host, KittyHost)
        if isinstance(host, KittyHost):
            self.socket = host.socket
        else:
            self.socket = listen_address(self.environ)
            # Refused here, before any window is asked for.
            attach_command(host)

    def windows(self) -> list[dict]:
        return [window for _, _, window in windows_of(self.listing() or [])]

    def active_tab(self, listing: list[dict]) -> dict | None:
        """The tab a new window would join: the active one of the focused OS window."""
        ranked = sorted(
            listing, key=lambda w: (bool(w.get("is_focused")), bool(w.get("is_active")))
        )
        for os_window in reversed(ranked):
            for tab in os_window.get("tabs", []):
                if tab.get("is_active"):
                    return tab
        return None

    # Viewer

    def no_window(self) -> bool:
        """True when nothing answers on the socket: there is no kitty to show it in."""
        try:
            return self.listing() is None
        except SideError:
            # kitty answers but refuses remote control; `show` says what to change.
            return False

    def no_window_note(self) -> str:
        if self.own:
            return f"kitty is not answering on {self.socket}; {HOW_TO_LISTEN}."
        return f"kitty is not answering on {self.socket}."

    def place_problem(self, place: Place) -> Problem | None:
        """A split needs the splits layout in the tab it would go in.

        That is the agent's window's tab for kitty's own windows, where the Host puts
        the split next to it; for another Host's terminals, the active tab of the
        focused OS window, which `launch` splits.
        """
        if place not in LOCATIONS:
            return None
        if self.own:
            parent = self.host.agent_terminal()
            tab = self.host.tab_of(parent)  # type: ignore[attr-defined]
            return layout_problem(tab, self.socket, f"window_id:{parent}")
        return layout_problem(self.active_tab(self.answering()), self.socket)

    def opened(self, place: Place) -> str:
        return f"{PLACE_WORDS[place]} in kitty"

    def find_pane(self, address: str) -> str | None:
        if self.own:
            found = self.host.lookup(address)
            return found.address if found and found.live else None
        argv = self.host.attach_argv(address)
        core = server_of(self.host, self.environ)
        windows = self.windows()
        # One `side` opened comes before one opened by hand.
        for mine in (True, False):
            for window in windows:
                marked = (window.get("user_vars") or {}).get(ADDRESS_VAR) == address
                if marked == mine and shows(window, address, argv, core):
                    return str(window["id"])
        return None

    def focus(self, address: str) -> None:
        if pane := self.find_pane(address):
            self.remote("focus-window", "--match", f"id:{pane}")

    def show(self, address: str, place: Place) -> bool:
        if self.own:
            # `KittyHost.start` already put the window where `place` says.
            return self.find_pane(address) is not None
        argv = self.host.attach_argv(address)
        listing = self.answering()
        if place in LOCATIONS:
            require_splits(self.active_tab(listing), self.socket, place)
        where = {
            "tab": "--type=tab",
            "window": "--type=os-window",
            **LOCATIONS,
        }[place]
        # The window starts with kitty's environment, not this process's: what picks
        # the Host's server here goes with it, or it would attach to another one.
        env = core_of(self.host, self.environ)
        result = self.remote(
            "launch",
            where,
            "--var",
            f"{ADDRESS_VAR}={address}",
            "--var",
            f"{CORE_VAR}={core_mark(server_of(self.host, self.environ))}",
            # `--env=NAME` with no value removes the variable from the window.
            *(
                f"--env={name}" if value is None else f"--env={name}={value}"
                for name, value in env.items()
            ),
            *argv,
        )
        if result.returncode != 0:
            raise SideError(
                f"kitty @ launch failed: {result.stderr.strip() or result.returncode}"
            )
        return True

    def shell_env(self) -> Mapping[str, str]:
        # The Host may start the side shell with its own environment, which lacks the
        # socket; a `side` typed there needs it to reach this kitty.
        return {"KITTY_LISTEN_ON": self.socket, "SIDE_KITTY_SOCKET": self.socket}


def showing(
    host: Host, terminal: str, run: Runner, environ: Mapping[str, str]
) -> tuple[KittyViewer, bool] | None:
    """A kitty that shows the Host's terminal: its Viewer, and whether that has the focus.

    The kitty the environment names, else every one that answers on a socket where the
    recommended config puts them. A window shows the terminal when `side` opened it for
    it, or when it runs the Host's attach command for it. A bare `hc attach`, which
    asks which terminal to show, names none and is not taken.
    """
    try:
        attach_command(host)
    except SideError:
        return None
    argv = host.attach_argv(terminal)
    named = env_address(environ)
    deadline = time.monotonic() + SEARCH_SECONDS
    sockets = (
        [named]
        if named
        else [
            f"unix:{path}" for path in live_sockets(socket_pattern(environ), deadline)
        ]
    )
    core = server_of(host, environ)
    found = None
    for address in sockets:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        viewer = KittyViewer(host, run, {**environ, "SIDE_KITTY_SOCKET": address})
        # The short limit is the search's: the Viewer handed back keeps the usual one.
        viewer.seconds = min(LIST_SECONDS, left)
        try:
            listing = viewer.listing()
        except SideError:
            # Not kitty, remote control refused, or no answer: nothing it shows can be used.
            continue
        finally:
            viewer.seconds = REMOTE_SECONDS
        for os_window, tab, window in windows_of(listing or []):
            if shows(window, terminal, argv, core):
                if focused(os_window, tab, window):
                    return viewer, True
                found = found or (viewer, False)
    return found
