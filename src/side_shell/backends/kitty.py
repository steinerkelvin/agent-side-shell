"""kitty as a Viewer: a terminal of the Host shown in a window of kitty.

kitty has no terminals of its own to offer `side`. It is a place to show the Host's
terminals, by running the Host's attach command (`hc attach <address>` for Herdr) in a
new kitty window, so this backend is a Viewer only and works with any Host that has an
attach command.

It talks to kitty through remote control (`kitty @`), on the listen socket named by
KITTY_LISTEN_ON (set inside kitty when `listen_on` is configured) or SIDE_KITTY_SOCKET.
kitty needs, in kitty.conf:

    allow_remote_control socket-only
    listen_on unix:/tmp/kitty-{kitty_pid}
    enabled_layouts splits,*

A window opened for a terminal carries a user variable, `side_address`, naming it, so
that a later `side` process finds the window again; a window someone opened by hand
with the attach command is found by its command line.
"""

from collections.abc import Mapping
import json
import os
from pathlib import PurePath

from side_shell.backends import Host, Place, Runner, SideError

# Checked in this order; the first that is set and not empty is the socket.
SOCKET_VARS = ("SIDE_KITTY_SOCKET", "KITTY_LISTEN_ON")
# The user variable a window opened by `side` carries.
ADDRESS_VAR = "side_address"
# What kitty's own message says when nothing listens on the socket.
UNREACHABLE = "Failed to connect"

HOW_TO_LISTEN = (
    "start kitty with `--listen-on unix:/tmp/kitty-sock` and "
    "`-o allow_remote_control=socket-only`, or set `listen_on` and "
    "`allow_remote_control` in kitty.conf"
)


def listen_address(environ: Mapping[str, str]) -> str:
    """The address `kitty @ --to` takes, from the environment; SideError if none."""
    for name in SOCKET_VARS:
        if value := environ.get(name):
            # A bare path is a Unix socket.
            return f"unix:{value}" if value.startswith("/") else value
    raise SideError(
        f"kitty viewer: no listen socket (set KITTY_LISTEN_ON); {HOW_TO_LISTEN}"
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


class KittyViewer:
    name = "kitty"

    def __init__(
        self, host: Host, run: Runner, environ: Mapping[str, str] | None = None
    ):
        self.host = host
        self.run = run
        self.environ = os.environ if environ is None else environ
        self.socket = listen_address(self.environ)
        # Refused here, before any window is asked for.
        attach_command(host)

    # kitty @

    def remote(self, *args: str):
        try:
            return self.run("kitty", "@", "--to", self.socket, *args)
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

    def windows(self) -> list[dict]:
        found = []
        for os_window in self.listing() or []:
            for tab in os_window.get("tabs", []):
                found.extend(tab.get("windows", []))
        return found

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

    def no_window_note(self, address: str) -> str:
        hint = self.host.attach_hint(address)
        return f"kitty is not answering on {self.socket}; attach it with: {hint}"

    def find_pane(self, address: str) -> str | None:
        argv = self.host.attach_argv(address)
        windows = self.windows()
        for window in windows:
            if window.get("user_vars", {}).get(ADDRESS_VAR) == address:
                return str(window["id"])
        # One opened by hand, running the attach command.
        for window in windows:
            if same_command(window.get("cmdline") or [], argv):
                return str(window["id"])
        return None

    def focus(self, address: str) -> None:
        if pane := self.find_pane(address):
            self.remote("focus-window", "--match", f"id:{pane}")

    def show(self, address: str, place: Place) -> bool:
        argv = self.host.attach_argv(address)
        listing = self.listing()
        if listing is None:
            raise SideError(f"kitty is not answering on {self.socket}; {HOW_TO_LISTEN}")
        if place == "right":
            self.check_splits(self.active_tab(listing))
        where = "--type=tab" if place == "tab" else "--location=vsplit"
        # The window starts with kitty's environment, not this process's: what picks
        # the Host's server here goes with it, or it would attach to another one.
        env = getattr(self.host, "attach_env", lambda environ: {})(self.environ)
        result = self.remote(
            "launch",
            where,
            "--var",
            f"{ADDRESS_VAR}={address}",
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

    def check_splits(self, tab: dict | None) -> None:
        """A split to the right only happens in the splits layout; else SideError."""
        if tab is None:
            return
        enabled = [
            str(layout).partition(":")[0] for layout in tab.get("enabled_layouts", [])
        ]
        if "splits" not in enabled:
            raise SideError(
                "kitty cannot split a window: add `enabled_layouts splits,*` to kitty.conf, "
                "or open a tab with `side --tab`"
            )
        if tab.get("layout") != "splits":
            raise SideError(
                f"kitty is in the {tab.get('layout')} layout, which cannot split to the right: "
                "run `kitty @ goto-layout splits`, or open a tab with `side --tab`"
            )

    def shell_env(self) -> Mapping[str, str]:
        # The Host starts the side shell with its own environment, which lacks the
        # socket; a `side` typed there needs it to reach this kitty.
        return {"KITTY_LISTEN_ON": self.socket, "SIDE_KITTY_SOCKET": self.socket}
