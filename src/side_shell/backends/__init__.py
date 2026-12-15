"""The two seams that tie `side` to a terminal system, and how one process picks them.

A Host runs terminals: it starts a named one, looks one up, reads its screen and types
into it. A Viewer shows a Host's terminals to a person: in a pane to the right or in a
tab. Herdr is both today (`hc` is its Host, `herdr-app` its Viewer). A backend that is
both, like tmux, registers both; a Viewer that sits on another system's Host, like kitty
on Herdr, registers only a viewer and is handed the Host it works with.

Adding a backend is one module beside `herdr.py` and one line in BACKENDS.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
import os
import subprocess
from typing import Literal, Protocol


class SideError(Exception):
    pass


Runner = Callable[..., subprocess.CompletedProcess[str]]
# Where a new view of a terminal goes: beside the focused one, or in a tab of its own.
Place = Literal["right", "tab"]


def run(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True)


@dataclass(frozen=True)
class Capabilities:
    """What callers branch on.

    holds_while_draft: a message sent to the agent's terminal waits while the agent's
    input box holds an unfinished draft. A Host without it would type into the draft,
    so pushes the agent did not ask for are left for the digest at its next prompt.
    can_notify: `start` honours notify=True.
    """

    holds_while_draft: bool
    # `start` can have the Host tell the parent when the terminal cannot go on by itself.
    can_notify: bool = True


@dataclass(frozen=True)
class Terminal:
    """A terminal as the Host sees it."""

    address: str | None
    live: bool
    # Where it started.
    cwd: str | None = None
    # The program in front now, and where that is.
    foreground_cwd: str | None = None
    foreground_argv: tuple[str, ...] = ()


class Host(Protocol):
    name: str
    capabilities: Capabilities

    def own_terminal(self) -> str:
        """The terminal this process runs in; SideError outside one."""
        ...

    def agent_terminal(self) -> str:
        """The agent's terminal: this one, or in a side shell the one that opened it."""
        ...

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
        """Start a named terminal that outlives its parent; its address.

        With notify, the Host tells the parent when it cannot go on by itself. `place`
        matters to a Host that is also what shows the terminal (tmux), where a new
        terminal is visible the moment it exists and so must be put where it is wanted
        on creation; a Host with a separate Viewer ignores it.
        """
        ...

    def lookup(self, name: str) -> Terminal | None:
        """The terminal of that name or address; None when the Host can't say."""
        ...

    def foreground_argv(self, terminal: str) -> tuple[str, ...]:
        """The command line of the program in front in the terminal.

        Empty when the Host cannot tell, which callers must read as "unknown", never as
        "not the agent". A Host that only knows the program's name returns just that.
        """
        ...

    def read(self, name: str, lines: int | None = None) -> str:
        """The screen with that many lines of history above it; all of it with None."""
        ...

    def read_hint(self, name: str) -> str:
        """How a person reads that screen where this process could not."""
        ...

    def send(self, name: str, text: str) -> None:
        """Type the text into the terminal and press Enter."""
        ...

    def tell_argv(self, target: str, text: str) -> list[str]:
        """The command that types a message into the agent's terminal.

        Returned, not run: `side tell` runs it detached, as it may wait on a draft.
        """
        ...

    def attach_argv(self, address: str) -> list[str]:
        """The command that shows the terminal in whatever terminal window runs it.

        A Viewer that is only a window (kitty) runs it in a new window of its own; a
        person with no Viewer types it.
        """
        ...

    def attach_hint(self, address: str) -> str:
        """The command a person runs to see the terminal with no Viewer window."""
        ...

    def attach_env(self, environ: Mapping[str, str]) -> dict[str, str | None]:
        """What of `environ` the attach command needs to reach this same Host.

        A Viewer that runs the attach command in a window of its own (kitty) runs it
        with the window's environment, not this process's: the variables that pick
        the Host's server go with it. A value of None means the window must not have
        that variable at all.
        """
        ...

    def state_key(self) -> str | None:
        """A folder name for this Host's server, or None when one folder is enough.

        Spools are kept by terminal id: a Host whose ids repeat across its servers, or
        across restarts of one, names the server it runs on, so that each keeps its own.
        """
        ...


class Viewer(Protocol):
    name: str

    def no_window(self) -> bool:
        """True when there is no window at all to show a terminal in."""
        ...

    def no_window_note(self, address: str) -> str:
        """What to tell the person instead, then."""
        ...

    def find_pane(self, address: str) -> str | None:
        """The pane showing the terminal, if any."""
        ...

    def focus(self, address: str) -> None: ...

    def show(self, address: str, place: Place) -> bool:
        """Ask for a new view of the terminal; False when it was refused.

        The view may appear a moment later: callers look for it with find_pane.
        """
        ...

    def shell_env(self) -> Mapping[str, str]:
        """What a side shell needs in its environment to reach this Viewer.

        A `side` typed in the side shell runs there, not where the first `side` ran: a
        Viewer found through the environment (a window's control socket) passes it on
        here. Empty for a Viewer that needs nothing.
        """
        ...


@dataclass(frozen=True)
class Backend:
    """Where a backend's classes are, as "module:Class", imported only when picked.

    A Host class is called with a Runner; a Viewer class with the Host and a Runner,
    and raises SideError when it cannot work with that Host.
    """

    host: str | None = None
    viewer: str | None = None
    # Environment variables that, set and not empty, pick this backend's Host.
    detect: tuple[str, ...] = ()
    # Environment variables that, set and not empty, offer this Viewer when the Host's
    # own has no window to show a terminal in (kitty on Herdr, in a remote session).
    detect_viewer: tuple[str, ...] = ()


# Detection tries them in this order.
BACKENDS: dict[str, Backend] = {
    "herdr": Backend(
        host=f"{__name__}.herdr:HerdrHost",
        viewer=f"{__name__}.herdr:HerdrViewer",
        detect=("HC_TERMINAL_ID", "SIDE_OWNER"),
    ),
    "tmux": Backend(
        host=f"{__name__}.tmux:TmuxHost",
        viewer=f"{__name__}.tmux:TmuxViewer",
        detect=("TMUX_PANE",),
    ),
    # A Viewer only: it shows the terminals of whichever Host it is handed.
    "kitty": Backend(
        viewer=f"{__name__}.kitty:KittyViewer",
        detect_viewer=("KITTY_LISTEN_ON", "SIDE_KITTY_SOCKET"),
    ),
}
# With nothing detected: the Host then says what it needs, as `side` always has.
DEFAULT_HOST = "herdr"


def load(spec: str) -> Callable[..., object]:
    module, _, attr = spec.partition(":")
    return getattr(import_module(module), attr)


def pick(kind: str, name: str) -> str:
    backend = BACKENDS.get(name)
    if backend is None:
        known = ", ".join(BACKENDS)
        raise SideError(f"unknown {kind} {name!r}; known: {known}")
    spec = getattr(backend, kind)
    if spec is None:
        raise SideError(f"{name} is not a {kind}")
    return spec


def in_tmux_pane(environ: Mapping[str, str]) -> bool:
    """This process's own terminal is a tmux pane, not one that only inherited TMUX_PANE.

    tmux names itself in TERM_PROGRAM and, by default, in TERM; a terminal started from
    inside tmux (a Herdr core launched there, say) sets its own.
    """
    if not environ.get("TMUX_PANE"):
        return False
    return environ.get("TERM_PROGRAM") == "tmux" or environ.get("TERM", "").startswith(
        ("tmux", "screen")
    )


def host_name(environ: Mapping[str, str] = os.environ) -> str:
    """SIDE_HOST when set, else the backend whose variables are set.

    With several set, one terminal is inside another, and the inner one wins: tmux in a
    Herdr terminal is tmux, since a note typed into the Herdr terminal would land in
    whichever tmux pane has the focus.
    """
    if explicit := environ.get("SIDE_HOST"):
        return explicit
    found = [
        name
        for name, backend in BACKENDS.items()
        if backend.host and any(environ.get(var) for var in backend.detect)
    ]
    if "tmux" in found and len(found) > 1:
        return (
            "tmux" if in_tmux_pane(environ) else next(n for n in found if n != "tmux")
        )
    return found[0] if found else DEFAULT_HOST


def select_host(runner: Runner = run, environ: Mapping[str, str] = os.environ) -> Host:
    factory = load(pick("host", host_name(environ)))
    return factory(runner)  # type: ignore[return-value]


def no_window(viewer: Viewer) -> bool:
    try:
        return viewer.no_window()
    except OSError:
        # The Viewer's own program is not installed: no window to show anything in.
        return True


def select_viewer(
    host: Host, runner: Runner = run, environ: Mapping[str, str] = os.environ
) -> Viewer:
    """SIDE_VIEWER when set, else the Host's own backend's viewer.

    Unless the Host's own Viewer has no window, and a Viewer-only backend's variables
    are set (KITTY_LISTEN_ON): that one, when it can work with the Host. Where they are
    not set, nothing is asked of the Host's Viewer, so it behaves as it always has.
    """
    if explicit := environ.get("SIDE_VIEWER"):
        factory = load(pick("viewer", explicit))
        return factory(host, runner)  # type: ignore[return-value]
    own: Viewer = load(pick("viewer", host.name))(host, runner)  # type: ignore[assignment]
    offered = [
        name
        for name, backend in BACKENDS.items()
        if backend.viewer
        and name != host.name
        and any(environ.get(var) for var in backend.detect_viewer)
    ]
    if offered and no_window(own):
        for name in offered:
            try:
                return load(pick("viewer", name))(host, runner)  # type: ignore[return-value]
            except SideError:
                continue
    return own
