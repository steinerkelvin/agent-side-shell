"""The two seams that tie `side` to a terminal system, and how one process picks them.

A Host runs terminals: it starts a named one, looks one up, reads its screen and types
into it. A Viewer shows a Host's terminals to a person: in a pane to the right or in a
tab. Herdr is both (`hc` is its Host, `herdr-app` its Viewer), and so are tmux and
kitty. A Viewer may also sit on another system's Host, as kitty does on Herdr, and as
a plain terminal window does: it is handed the Host it works with.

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


class PlaceRefused(SideError):
    """A Host that places a terminal as it starts refused the place, and it is certain
    that no terminal was started: the program answered with an error. Only this is
    answered by trying another place; a time limit that ran out, or any outcome that
    is not known, is not, because the terminal may exist."""


Runner = Callable[..., subprocess.CompletedProcess[str]]
# Where a new view of a terminal goes: split to the right of the focused one, split
# below it, in a tab of its own (a window, in tmux), or in an OS window of its own.
Place = Literal["right", "down", "tab", "window"]
# Every place, in the order `side` tries them when no flag names one.
PLACES: tuple[Place, ...] = ("right", "down", "tab", "window")
# What a Viewer that shows terminals in panes and tabs of a window already open can do.
PANE_PLACES: tuple[Place, ...] = ("right", "down", "tab")
# How a line about a new view says where it went.
PLACE_WORDS: dict[Place, str] = {
    "right": "to the right",
    "down": "below",
    "tab": "in a new tab",
    "window": "in a new window",
}
# What a place is, for a line saying that a Viewer cannot open one.
PLACE_NOUNS: dict[Place, str] = {
    "right": "a split to the right",
    "down": "a split below",
    "tab": "a new tab",
    "window": "a new OS window",
}


@dataclass(frozen=True)
class Problem:
    """Why a Viewer cannot open a place it knows how to open, at this moment.

    `reason` is short, for "down not possible here (<reason>)."; `hint`, when there is
    one, is a line saying how to make it possible.
    """

    reason: str
    hint: str | None = None


def run(*argv: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """Run it and keep what it wrote; past `timeout` seconds it is ended (TimeoutExpired)."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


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

    def stop(self, address: str) -> None:
        """End a terminal this run has just started, when the place a flag demanded
        for it could not be had. Best effort: nothing is raised."""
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

    def tell_argv(self, target: str, text: str, *, agent: bool = False) -> list[str]:
        """The command that types a message into the agent's terminal.

        Returned, not run: `side tell` runs it detached, as it may wait on a draft.
        `agent` says the agent was just seen in front there, for a Host that can then
        refuse to type once it is gone.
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
    """Shows a Host's terminals.

    A Viewer that cannot be asked what its windows show (a plain terminal window) also
    has `finds_views = False`: `side` then opens a view only for a terminal it has just
    started, and says how to attach it when it opens none.
    """

    name: str
    # What a line about a view calls this Viewer: "the Herdr app", "tmux".
    title: str
    # Every place `show` can ever put a new view; the others it never can.
    places: tuple[Place, ...]

    def no_window(self) -> bool:
        """True when there is no window at all to show a terminal in."""
        ...

    def no_window_note(self) -> str:
        """Why no view can be opened then, as one sentence."""
        ...

    def place_problem(self, place: Place) -> Problem | None:
        """Why one of `places` cannot be opened now (kitty's layout); None when it can."""
        ...

    def opened(self, place: Place) -> str:
        """Where a new view in that place is, after "opened": "to the right in tmux"."""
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
    # Hosts whose terminals this Viewer may already be showing, and "module:function"
    # that says where: called with the Host, the agent's terminal, a Runner and the
    # environment, it returns that Viewer and whether its view has the focus, or None.
    shows_hosts: tuple[str, ...] = ()
    showing: str | None = None
    # Hosts this Viewer opens a new terminal window for, as the last choice: when the
    # Host's own Viewer has no window, no Viewer above applies, and a display exists.
    windows_for: tuple[str, ...] = ()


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
    # Its own windows, and also the terminals of a Host with an attach command.
    "kitty": Backend(
        host=f"{__name__}.kitty:KittyHost",
        viewer=f"{__name__}.kitty:KittyViewer",
        detect=("KITTY_WINDOW_ID",),
        detect_viewer=("KITTY_LISTEN_ON", "SIDE_KITTY_SOCKET"),
        shows_hosts=("herdr",),
        showing=f"{__name__}.kitty:showing",
    ),
    # A plain terminal emulator's new OS window, running the Host's attach command.
    "terminal": Backend(
        viewer=f"{__name__}.terminal:TerminalViewer",
        windows_for=("herdr",),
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
    Herdr terminal or a kitty window is tmux, since a note typed into the outer terminal
    would land in whichever tmux pane has the focus. A Herdr terminal is shown in a
    kitty window, never run by one: with both set it is Herdr, and KITTY_WINDOW_ID was
    only inherited from the kitty the core was started in.
    """
    if explicit := environ.get("SIDE_HOST"):
        return explicit
    found = [
        name
        for name, backend in BACKENDS.items()
        if backend.host and any(environ.get(var) for var in backend.detect)
    ]
    if "tmux" in found and len(found) > 1:
        if in_tmux_pane(environ):
            return "tmux"
        found.remove("tmux")
    return found[0] if found else DEFAULT_HOST


def select_host(runner: Runner = run, environ: Mapping[str, str] = os.environ) -> Host:
    factory = load(pick("host", host_name(environ)))
    return factory(runner)  # type: ignore[return-value]


def has_display(environ: Mapping[str, str]) -> bool:
    """A display to open a window on; none in an ssh or mosh session without one."""
    return any(environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY"))


def no_window(viewer: Viewer) -> bool:
    try:
        return viewer.no_window()
    except OSError:
        # The Viewer's own program is not installed: no window to show anything in.
        return True


def shows(viewer: Viewer, terminal: str) -> bool:
    """Whether the Viewer has a view of the terminal; False when it cannot say."""
    try:
        return viewer.find_pane(terminal) is not None
    except (OSError, SideError, ValueError, KeyError, TypeError):
        return False


def shown_elsewhere(
    host: Host, own: Viewer, runner: Runner, environ: Mapping[str, str]
) -> Viewer | None:
    """The Viewer the person sees the agent's terminal in; None when no other shows it.

    The agent's terminal may be on screen in the Host's own Viewer, in another one (an
    `hc attach` in a kitty window), or in both. The one that shows it is used; with
    both, the other one only when its view has the focus, since the Host's own cannot
    say whether it has. The Host's own is asked only once another has been found, and
    a Host that no other Viewer looks for costs nothing here.
    """
    finders = [
        backend.showing
        for name, backend in BACKENDS.items()
        if backend.viewer
        and backend.showing
        and name != host.name
        and host.name in backend.shows_hosts
    ]
    if not finders:
        return None
    try:
        terminal = host.agent_terminal()
    except SideError:
        return None
    found = [
        hit for spec in finders if (hit := load(spec)(host, terminal, runner, environ))
    ]
    if not found:
        return None
    # A focused view first; the first found among equals.
    elsewhere, focused = max(found, key=lambda hit: hit[1])
    return elsewhere if focused or not shows(own, terminal) else own


def select_viewer(
    host: Host, runner: Runner = run, environ: Mapping[str, str] = os.environ
) -> Viewer:
    """SIDE_VIEWER when set, else the Viewer the person sees the agent's terminal in.

    That is another Viewer when it shows the agent's terminal and the Host's own does
    not, or shows it in the focused window (see shown_elsewhere). Failing that, the
    Host's own backend's viewer; unless it has no window, and a Viewer-only backend's
    variables are set (KITTY_LISTEN_ON): that one, when it can work with the Host.
    Last, with still no window and a display (DISPLAY or WAYLAND_DISPLAY), a Viewer
    that opens new terminal windows for this Host. A Host's own Viewer that is a
    window apart from it (the Herdr app) and does not show the agent's terminal counts
    as having no window: the person is not looking there.
    """
    if explicit := environ.get("SIDE_VIEWER"):
        factory = load(pick("viewer", explicit))
        return factory(host, runner)  # type: ignore[return-value]
    own: Viewer = load(pick("viewer", host.name))(host, runner)  # type: ignore[assignment]
    if elsewhere := shown_elsewhere(host, own, runner, environ):
        return elsewhere
    # A window of its own apart from the Host (the Herdr app) that does not show the
    # agent's terminal is not where the person looks: it counts as no window. One
    # question tells both whether it has a window and whether that shows the terminal.
    if look := getattr(own, "look", None):
        try:
            look(host.agent_terminal())
        except (SideError, OSError, ValueError, KeyError, TypeError):
            pass
    offered = [
        name
        for name, backend in BACKENDS.items()
        if backend.viewer
        and name != host.name
        and any(environ.get(var) for var in backend.detect_viewer)
    ]
    if has_display(environ):
        offered += [
            name
            for name, backend in BACKENDS.items()
            if backend.viewer and host.name in backend.windows_for
        ]
    if offered and no_window(own):
        for name in offered:
            try:
                return load(pick("viewer", name))(host, runner)  # type: ignore[return-value]
            except SideError:
                continue
    return own
