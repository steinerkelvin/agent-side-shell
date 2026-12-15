"""Private copies of the systems `side` drives, for integration tests.

Each helper starts its own server inside a fresh temporary folder and stops only that
one. A machine that runs these tests may also run a real tmux server and a real Herdr
core with someone's work in them, so:

- tmux runs with `-S <temp>/tmux.sock -f /dev/null`, with TMUX and TMUX_TMPDIR removed;
- Herdr's `hc` runs with every variable that names a core or a terminal removed, its
  own HC_SESSION, and every XDG folder (runtime, state, config, data, cache) and HOME
  inside the temporary folder;
- kitty runs under `xvfb-run` with WAYLAND_DISPLAY removed, so no window reaches a
  real screen;
- a terminal that `side` starts itself gets a private X display (Xvfb, through
  `xvfb-run`) with WAYLAND_DISPLAY and the session bus removed, and a mark naming the
  helper's temporary folder, by which the helper finds and ends it afterwards;
- every environment they hand out sets SIDE_KITTY_SOCKETS inside the temporary folder,
  so a `side` started with it never looks for kitty sockets where a real kitty keeps
  its own.

Before any `kill-server` or `hc server stop`, the helper asserts that what it is about
to act on is inside its own temporary folder. Never stop a server any other way.
"""

from collections.abc import Iterator, Mapping
import contextlib
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

# Variables that point a tool at an existing server or terminal.
TMUX_VARS = ("TMUX", "TMUX_TMPDIR", "TMUX_PANE")
HERDR_VARS = (
    "HC_TERMINAL_ID",
    "HC_TERMINAL_SOCKET",
    "HC_SCOPE",
    "HC_SOCKET",
    "HC_SESSION",
    "SIDE_OWNER",
    "SIDE_HOST",
    "SIDE_VIEWER",
    "SIDE_SPOOL",
    "SIDE_STATE_DIR",
    "SIDE_SLOT",
    "KITTY_LISTEN_ON",
    "SIDE_KITTY_SOCKET",
)
XDG_VARS = (
    "XDG_RUNTIME_DIR",
    "XDG_STATE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)
# A real screen: nothing a test starts may open a window on it.
DISPLAY_VARS = ("DISPLAY", "WAYLAND_DISPLAY")
# What names a kitty that is not the test's own.
KITTY_VARS = (
    "KITTY_LISTEN_ON",
    "KITTY_WINDOW_ID",
    "KITTY_PID",
    "KITTY_PUBLIC_KEY",
    "SIDE_KITTY_SOCKET",
    "SIDE_KITTY_SOCKETS",
)
# Where `side` looks for kitty sockets when nothing names one.
SOCKETS_VAR = "SIDE_KITTY_SOCKETS"
# Set, to the helper's own temporary folder, in every program started on a private
# display: the helper ends each process that carries it, and no other.
DISPLAY_MARK = "SIDE_ITEST_DISPLAY"
# What a GTK program (Ghostty) would reach the person's desktop session through.
SESSION_VARS = ("DBUS_SESSION_BUS_ADDRESS",)
# A Unix socket path is at most 107 bytes; the core's own sockets go below this.
MAX_RUNTIME_DIR = 48


def without(environ: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
    return {key: value for key, value in environ.items() if key not in names}


def inside(path: str | os.PathLike[str], folder: str | os.PathLike[str]) -> bool:
    return Path(path).resolve().is_relative_to(Path(folder).resolve())


def short_tempdir(prefix: str) -> str:
    """A new temporary folder with a path short enough to hold sockets."""
    base = os.environ.get("TMPDIR") or "/tmp"
    if len(base) > 24:
        base = "/tmp"
    return tempfile.mkdtemp(prefix=prefix, dir=base)


# The line `side` prints about a shell: "side shell 1 (t3) opened to the right in tmux.",
# "side shell 1 is already running (t3). ...", "fork 2 (t5) opened in a new tab in kitty."
SHELL_LINE = re.compile(
    r"^(?:side shell|fork) \d+ (?:is already running )?\((\S+)\)", re.MULTILINE
)


def printed_address(printed: str) -> str:
    """The address in the line `side` printed about the shell."""
    found = SHELL_LINE.findall(printed)
    assert len(found) == 1, f"no single shell line in {printed!r}"
    return found[0]


def wait_for(check, timeout: float = 10.0, interval: float = 0.1):
    """Call check until it returns something true; that value, or the last one."""
    deadline = time.monotonic() + timeout
    while True:
        got = check()
        if got or time.monotonic() >= deadline:
            return got
        time.sleep(interval)


# tmux


@dataclass
class PrivateTmux:
    root: Path
    socket: Path
    env: dict[str, str]

    def argv(self, *args: str) -> list[str]:
        return ["tmux", "-S", str(self.socket), "-f", "/dev/null", *args]

    def run(self, *args: str, check: bool = True) -> str:
        done = subprocess.run(
            self.argv(*args), env=self.env, capture_output=True, text=True, timeout=30
        )
        if check and done.returncode != 0:
            raise AssertionError(f"tmux {' '.join(args)}: {done.stderr.strip()}")
        return done.stdout


@contextlib.contextmanager
def private_tmux() -> Iterator[PrivateTmux]:
    """A tmux server of its own, on a socket in a fresh temporary folder.

    No session is started: the first `new-session` starts the server.
    """
    if not shutil.which("tmux"):
        raise RuntimeError("tmux is not installed")
    root = Path(short_tempdir("side-tmux-"))
    tmux = PrivateTmux(
        root=root,
        socket=root / "tmux.sock",
        env={
            **without(os.environ, TMUX_VARS + HERDR_VARS + KITTY_VARS),
            SOCKETS_VAR: str(root / "kitty-*"),
        },
    )
    try:
        yield tmux
    finally:
        try:
            if tmux.socket.exists():
                # Only ever this test's own server.
                assert inside(tmux.socket, root), tmux.socket
                assert tmux.argv()[1:3] == ["-S", str(tmux.socket)]
                tmux.run("kill-server", check=False)
        finally:
            shutil.rmtree(root, ignore_errors=True)


# Herdr core


@dataclass
class IsolatedHerdr:
    root: Path
    session: str
    env: dict[str, str]

    def run(self, *args: str, check: bool = True, timeout: float = 30) -> str:
        done = subprocess.run(
            ["hc", *args], env=self.env, capture_output=True, text=True, timeout=timeout
        )
        if check and done.returncode != 0:
            raise AssertionError(f"hc {' '.join(args)}: {done.stderr.strip()}")
        return done.stdout

    def start(self, name: str, *argv: str, parent: str | None = None) -> str:
        """Run argv in a new background terminal; its address."""
        extra = (
            ["--parent", parent, "--outlive-parent", "--no-notify"] if parent else []
        )
        out = self.run("run", "--bg", "--json", "--name", name, *extra, "--", *argv)
        return json.loads(out)["address"]

    def read(self, terminal: str, lines: int = 200) -> str:
        return self.run("read", terminal, "--lines", str(lines))

    def wait_for_text(self, terminal: str, text: str, timeout: float = 15.0) -> str:
        """The terminal's screen once it shows the text; AssertionError if it never does."""
        screen = wait_for(
            lambda: (s := self.read(terminal)) and text in s and s, timeout=timeout
        )
        if not screen:
            raise AssertionError(
                f"{text!r} never showed in {terminal}:\n{self.read(terminal)}"
            )
        return screen

    def assert_isolated(self) -> None:
        """Every path this core can use is inside the temporary folder."""
        for name in (*XDG_VARS, "HOME", SOCKETS_VAR):
            assert inside(self.env[name], self.root), (name, self.env[name])
        for name in HERDR_VARS + TMUX_VARS + DISPLAY_VARS:
            if name != "HC_SESSION":
                assert name not in self.env, name
        assert self.env["HC_SESSION"] == self.session


@contextlib.contextmanager
def isolated_herdr(
    session: str = "side-itest", path: list[str] | None = None
) -> Iterator[IsolatedHerdr]:
    """A Herdr core of its own, which the first `hc run` starts.

    HOME is inside the temporary folder too, so a shell started in the core reads no
    one's real zsh files. `path` goes in front of PATH.
    """
    if not shutil.which("hc"):
        raise RuntimeError("hc is not installed")
    root = Path(short_tempdir("side-hc-"))
    runtime = root / "run"
    runtime.mkdir(mode=0o700)
    os.chmod(runtime, 0o700)
    assert len(str(runtime)) <= MAX_RUNTIME_DIR, runtime
    env = without(
        os.environ, HERDR_VARS + XDG_VARS + TMUX_VARS + DISPLAY_VARS + KITTY_VARS
    )
    env.update(
        SIDE_KITTY_SOCKETS=str(root / "kitty-*"),
        HC_SESSION=session,
        HOME=str(root / "home"),
        XDG_RUNTIME_DIR=str(runtime),
        XDG_STATE_HOME=str(root / "state"),
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_DATA_HOME=str(root / "data"),
        XDG_CACHE_HOME=str(root / "cache"),
    )
    for name in ("home", "state", "config", "data", "cache"):
        (root / name).mkdir()
    if path:
        env["PATH"] = os.pathsep.join([*path, env.get("PATH", "")])
    core = IsolatedHerdr(root=root, session=session, env=env)
    core.assert_isolated()
    try:
        yield core
    finally:
        try:
            # Only ever this test's own core: checked again right before the stop.
            core.assert_isolated()
            if any(runtime.iterdir()):
                core.run("server", "stop", check=False)
        finally:
            shutil.rmtree(root, ignore_errors=True)


# kitty


@dataclass
class HeadlessKitty:
    root: Path
    socket: Path
    env: dict[str, str]
    process: subprocess.Popen[bytes]

    @property
    def address(self) -> str:
        return f"unix:{self.socket}"

    def remote(self, *args: str, check: bool = True) -> str:
        """`kitty @` against this kitty only."""
        done = subprocess.run(
            ["kitty", "@", "--to", self.address, *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if check and done.returncode != 0:
            raise AssertionError(f"kitty @ {' '.join(args)}: {done.stderr.strip()}")
        return done.stdout


@contextlib.contextmanager
def headless_kitty(
    *argv: str,
    env: Mapping[str, str] | None = None,
    options: Mapping[str, str] | None = None,
    timeout: float = 30.0,
) -> Iterator[HeadlessKitty]:
    """kitty on a virtual X display, remote control on a socket in a temporary folder.

    argv is what its first window runs (a shell when empty). `env` is the environment
    to start from (an isolated core's, say); WAYLAND_DISPLAY is always removed. `options`
    are kitty settings that replace the defaults (remote control on, the splits layout).

    The socket is named as the recommended config names it, `kitty-{kitty_pid}`, in the
    temporary folder, which SIDE_KITTY_SOCKETS names for the programs kitty runs.
    """
    for tool in ("kitty", "xvfb-run"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} is not installed")
    root = Path(short_tempdir("side-kitty-"))
    pattern = root / "kitty-*"
    base = without(
        env if env is not None else os.environ, ("WAYLAND_DISPLAY", *KITTY_VARS)
    )
    base.update(
        KITTY_DISABLE_WAYLAND="1",
        LIBGL_ALWAYS_SOFTWARE="1",
        SIDE_KITTY_SOCKETS=str(pattern),
    )
    process = subprocess.Popen(
        [
            "xvfb-run",
            "-a",
            "-s",
            "-screen 0 1600x900x24",
            "kitty",
            "--config",
            "NONE",
            "-o",
            "allow_remote_control=yes",
            "-o",
            "enabled_layouts=splits",
            *(
                arg
                for key, value in (options or {}).items()
                for arg in ("-o", f"{key}={value}")
            ),
            "--listen-on",
            f"unix:{root}/kitty-{{kitty_pid}}",
            *argv,
        ],  # fmt: skip
        env=base,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    kitty = HeadlessKitty(root=root, socket=root / "kitty", env=base, process=process)

    def started() -> bool:
        if process.poll() is not None:
            return True
        sockets = list(root.glob("kitty-*"))
        if len(sockets) != 1:
            return False
        kitty.socket = sockets[0]
        return bool(kitty.remote("ls", check=False))

    try:
        ready = wait_for(started, timeout=timeout, interval=0.2)
        if not ready or process.poll() is not None:
            raise RuntimeError("kitty did not start on the virtual display")
        yield kitty
    finally:
        try:
            # Only ever the process group this helper started.
            assert inside(kitty.socket, root), kitty.socket
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(10)
        finally:
            shutil.rmtree(root, ignore_errors=True)


# A display for a terminal that `side` starts


def marked_processes(mark: str) -> list[int]:
    """The processes whose environment has DISPLAY_MARK set to `mark`, this one aside.

    Only this user's processes can be read, and the mark is a temporary folder that
    one helper made: nothing else carries it.
    """
    wanted = f"{DISPLAY_MARK}={mark}".encode()
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        if wanted in environ.split(b"\0"):
            found.append(int(entry.name))
    return found


def end_processes(pids: list[int], timeout: float = 10.0) -> None:
    """SIGTERM, then SIGKILL for any still there once `timeout` has passed."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, sig)
        wait_for(lambda: not any(alive(pid) for pid in pids), timeout)
        pids = [pid for pid in pids if alive(pid)]
        if not pids:
            return


def alive(pid: int) -> bool:
    """Running, not a zombie left for its parent to collect."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"


@dataclass
class PrivateDisplay:
    root: Path
    # The environment to start programs with: this display's, and the mark.
    env: dict[str, str]
    process: subprocess.Popen[bytes]

    def processes(self) -> list[int]:
        """The live processes started with this display's environment."""
        return [pid for pid in marked_processes(str(self.root)) if alive(pid)]


@contextlib.contextmanager
def private_display(
    env: Mapping[str, str] | None = None, timeout: float = 30.0
) -> Iterator[PrivateDisplay]:
    """An X display of its own (Xvfb through `xvfb-run`), for terminals `side` starts.

    `env` is the environment to start from (an isolated core's, say). The one handed
    out names this display only: DISPLAY and XAUTHORITY are its own, WAYLAND_DISPLAY,
    the session bus and every kitty variable are removed, and DISPLAY_MARK names the
    temporary folder. On the way out every process carrying that mark is ended, then
    the display.
    """
    if not shutil.which("xvfb-run"):
        raise RuntimeError("xvfb-run is not installed")
    root = Path(short_tempdir("side-display-"))
    named = root / "display"
    base = without(
        env if env is not None else os.environ,
        (*DISPLAY_VARS, "XAUTHORITY", *SESSION_VARS, *KITTY_VARS, DISPLAY_MARK),
    )
    # Writes the display's name and its key file, then holds the display open.
    hold = (
        'printf "%s\\n%s\\n" "$DISPLAY" "$XAUTHORITY" > "$1.tmp"'
        ' && mv "$1.tmp" "$1" && exec sleep infinity'
    )
    process = subprocess.Popen(
        ["xvfb-run", "-a", "-s", "-screen 0 1600x900x24"]
        + ["sh", "-c", hold, "sh", str(named)],
        env=base,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    display = PrivateDisplay(root=root, env={}, process=process)
    try:
        ready = wait_for(
            lambda: process.poll() is not None or named.exists(),
            timeout=timeout,
            interval=0.1,
        )
        if not ready or process.poll() is not None:
            raise RuntimeError("Xvfb did not start")
        name, auth = named.read_text().splitlines()[:2]
        assert name.startswith(":") and name != os.environ.get("DISPLAY"), name
        display.env = {
            **base,
            "DISPLAY": name,
            "XAUTHORITY": auth,
            DISPLAY_MARK: str(root),
            # Software drawing: Xvfb has no graphics card.
            "LIBGL_ALWAYS_SOFTWARE": "1",
            "GDK_BACKEND": "x11",
            "KITTY_DISABLE_WAYLAND": "1",
        }
        yield display
    finally:
        try:
            # Only processes that carry this helper's own mark, then its own group.
            assert root.name.startswith("side-display-"), root
            end_processes(marked_processes(str(root)))
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(10)
        finally:
            shutil.rmtree(root, ignore_errors=True)
