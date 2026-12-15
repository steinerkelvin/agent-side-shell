"""Run a side shell in a terminal of its own and keep what each command printed.

`side` starts its zsh under `record`, which sits between the shell and Herdr's terminal
and passes every byte through untouched, both ways. The zsh hook prints a mark as a
command starts and another as it ends (OSC 133 `C` and `D`, each with `side=<id>`).
The bytes between the two go to `$SIDE_SPOOL/out/<id>.raw`, which `side output` reads.

The shell stays the parent of its commands and keeps a terminal, so job control,
prompts and full-screen programs work as they do without the recorder.
"""

import fcntl
import os
from pathlib import Path
import pty
import re
import secrets
import select
import signal
import sys
import termios
import time
import tty

# Bytes of one command's output that are kept, from its end.
CAP = 4 * 1024 * 1024
# Bytes kept across all of one shell's commands; the oldest go first.
BUDGET = 32 * 1024 * 1024
# A mark longer than this is not one of ours.
MARK_MAX = 128
# What a proxy holds for a side that is slow to take it, before it stops reading.
PENDING_MAX = 1024 * 1024

ID = re.compile(r"\d+\.\d+")
MARK_START = b"\x1b]133;"
MARK = re.compile(rb"\x1b\]133;([CD])((?:;[^\x07\x1b]*)?)(?:\x07|\x1b\\)")
MARK_OPEN = re.compile(rb"\x1b\]133;[^\x07\x1b]*\x1b?")


def out_dir(spool: Path) -> Path:
    return spool / "out"


def mark_id(options: bytes, token: str | None = None) -> str | None:
    """The `side=<id>` of a mark; None for a mark some other program printed.

    With a token, the mark has to carry it as `rec=<token>`: the recorder hands it to
    the shell it starts, so a mark printed by anything else is not taken for the shell's.
    """
    given = dict(
        option.partition("=")[::2]
        for option in options.decode("ascii", "replace").split(";")
    )
    command = given.get("side", "")
    if not ID.fullmatch(command) or (token is not None and given.get("rec") != token):
        return None
    return command


class Capture:
    """Cuts the marked commands out of the shell's output as it streams by."""

    def __init__(
        self,
        directory: Path,
        token: str | None = None,
        cap: int = CAP,
        budget: int = BUDGET,
    ) -> None:
        self.directory = directory
        self.token = token
        self.cap = cap
        self.budget = budget
        self.carry = b""
        self.current: str | None = None
        self.file = None
        self.size = 0

    def feed(self, data: bytes) -> None:
        data = self.carry + data
        self.carry = b""
        at = 0
        for mark in MARK.finditer(data):
            found = mark_id(mark.group(2), self.token)
            if found is None:
                continue  # another program's mark is part of the output
            self.write(data[at : mark.start()])
            at = mark.end()
            if mark.group(1) == b"C":
                self.begin(found)
            elif found == self.current:
                self.finish()
        rest = data[at:]
        held = self.unfinished(rest)
        self.write(rest[: len(rest) - held])
        self.carry = rest[len(rest) - held :]

    @staticmethod
    def unfinished(rest: bytes) -> int:
        """How many bytes at the end may be the start of a mark still arriving."""
        at = rest.rfind(MARK_START)
        if at >= 0:
            tail = rest[at:]
            if len(tail) <= MARK_MAX and MARK_OPEN.fullmatch(tail):
                return len(tail)
        for length in range(len(MARK_START) - 1, 0, -1):
            if rest.endswith(MARK_START[:length]):
                return length
        return 0

    def begin(self, command: str) -> None:
        self.finish()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.prune()
        (self.directory / f"{command}.cut").unlink(missing_ok=True)
        self.file = open(self.directory / f"{command}.part", "wb", buffering=0)  # noqa: SIM115
        self.current = command
        self.size = 0

    def write(self, data: bytes) -> None:
        if not data or self.file is None:
            return
        self.file.write(data)
        self.size += len(data)
        if self.size > 2 * self.cap:
            self.keep_end()

    def keep_end(self) -> None:
        """Drop the start of a long output; `.cut` tells the reader it happened."""
        path = self.directory / f"{self.current}.part"
        with open(path, "rb") as source:
            source.seek(-self.cap, os.SEEK_END)
            end = source.read()
        self.file.close()
        self.file = open(path, "wb", buffering=0)  # noqa: SIM115
        self.file.write(end)
        self.size = len(end)
        (self.directory / f"{self.current}.cut").touch()

    def finish(self) -> None:
        """The output appears under its final name whole, as the command ends."""
        if self.file is None:
            return
        self.file.close()
        self.file = None
        part = self.directory / f"{self.current}.part"
        part.replace(part.with_suffix(".raw"))
        self.current = None

    def prune(self) -> None:
        commands: dict[str, list[os.DirEntry]] = {}
        for entry in os.scandir(self.directory):
            commands.setdefault(entry.name.rpartition(".")[0], []).append(entry)
        sizes = {
            name: sum(entry.stat().st_size for entry in files)
            for name, files in commands.items()
        }
        total = sum(sizes.values())
        # An id is the time its command started, so the oldest command goes first
        # whenever its files were last written. Anything else in here goes before it.
        for name in sorted(commands, key=lambda n: float(n) if ID.fullmatch(n) else 0):
            if total <= self.budget:
                break
            for entry in commands[name]:
                Path(entry.path).unlink(missing_ok=True)
            total -= sizes[name]


def drain(fd: int, data: bytearray, seconds: float = 2.0) -> None:
    """Write what is left, without waiting forever on a terminal that stopped reading."""
    deadline = time.monotonic() + seconds
    while data:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([], [fd], [], left)[1]:
            return
        try:
            del data[: os.write(fd, data)]
        except BlockingIOError:
            continue
        except OSError:
            return


def reap(child: int, seconds: float = 2.0) -> int:
    """The shell's exit status once its terminal is closed; a shell that stays is killed."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        pid, status = os.waitpid(child, os.WNOHANG)
        if pid:
            return status
        time.sleep(0.05)
    os.kill(child, signal.SIGKILL)
    return os.waitpid(child, 0)[1]


def record(argv: list[str]) -> int:
    """Run `argv` in a new terminal, copying between it and this one. Its exit code."""
    spool = os.environ.get("SIDE_SPOOL")
    if not spool or not os.isatty(0):
        os.execvp(argv[0], argv)
    # Only marks that carry this are the shell's own; a program can't end a recording.
    token = secrets.token_hex(8)
    capture: Capture | None = Capture(out_dir(Path(spool)), token)
    # A signal with a handler writes a byte here, which wakes the loop below: that is
    # how it learns the shell has exited while programs it left behind hold the
    # terminal open. Set before the fork, so an early exit is not missed.
    woken, wake = os.pipe()
    os.set_blocking(woken, False)
    os.set_blocking(wake, False)
    signal.set_wakeup_fd(wake)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    saved = termios.tcgetattr(0)
    size = fcntl.ioctl(0, termios.TIOCGWINSZ, bytes(8))
    child, master = pty.fork()
    if child == 0:
        try:
            # Its terminal starts as this one is: same modes, same size.
            termios.tcsetattr(0, termios.TCSANOW, saved)
            fcntl.ioctl(0, termios.TIOCSWINSZ, size)
            os.environ["SIDE_RECORD"] = token
            os.execvp(argv[0], argv)
        finally:
            os._exit(127)

    def resize(*_: object) -> None:
        try:
            fcntl.ioctl(
                master, termios.TIOCSWINSZ, fcntl.ioctl(0, termios.TIOCGWINSZ, bytes(8))
            )
        except OSError:
            pass

    stopped = False

    def stop(*_: object) -> None:
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGWINCH, resize)
    # Asked to end, it leaves through the cleanup below like any other exit.
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    status: int | None = None
    # Neither side may block the other: a paste larger than the shell's input buffer
    # would otherwise wait on a shell that is itself waiting to print the echo.
    pending = {master: bytearray(), 1: bytearray()}
    source = {master: 0, 1: master}  # what each one's pending bytes were read from
    reading = {0, master}
    blocking = os.get_blocking(1)
    # Not the default, which throws away what was typed before this point.
    tty.setraw(0, termios.TCSANOW)
    os.set_blocking(master, False)
    os.set_blocking(1, False)
    try:
        while master in reading and not stopped:
            wanted = [
                fd
                for fd in reading
                if len(pending[1 if fd == master else master]) < PENDING_MAX
            ]
            ready, writable, _ = select.select(
                [*wanted, woken],
                [fd for fd, held in pending.items() if held],
                [],
                None if status is None else 0,
            )
            for fd in writable:
                try:
                    del pending[fd][: os.write(fd, pending[fd])]
                except BlockingIOError:
                    pass
                except OSError:
                    reading.discard(source[fd])
                    pending[fd].clear()
            if woken in ready:
                try:
                    os.read(woken, 4096)
                except BlockingIOError:
                    pass
                if status is None and (ended := os.waitpid(child, os.WNOHANG))[0]:
                    status = ended[1]
            gone = status is not None
            for fd in (master, 0):
                if fd not in ready and not (gone and fd == master):
                    continue
                try:
                    data = os.read(fd, 65536)
                except BlockingIOError:
                    data = None
                except OSError:  # EIO: the other end of the terminal is closed
                    data = b""
                if data is None:
                    # The shell has exited and nothing more of its output is waiting.
                    if gone:
                        reading.discard(master)
                    continue
                if not data:
                    # This terminal went away, or the shell's did: either ends the session.
                    reading.discard(master)
                    continue
                pending[master if fd == 0 else 1] += data
                if fd == master and capture is not None:
                    try:
                        capture.feed(data)
                    except Exception:  # noqa: BLE001
                        capture = None  # the shell matters more than its record
    finally:
        try:
            drain(1, pending[1])
        finally:
            # Whatever cut the drain short, the terminal is left as it was found.
            # Standard input and output are often one open file.
            os.set_blocking(1, blocking)
            try:
                termios.tcsetattr(0, termios.TCSANOW, saved)
            except termios.error:
                pass
            os.close(master)  # hangs up whatever is still running in there
    if status is None:
        status = reap(child)
    code = os.waitstatus_to_exitcode(status)
    # Killed by a signal: what a shell would report for it.
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(record(sys.argv[1:]))
