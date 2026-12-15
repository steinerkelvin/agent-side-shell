"""`side` under an isolated Herdr core with no Herdr app window, on a private display:
the side shell opens in a new window of a plain terminal that runs `hc attach`.

`herdr-app` is a stand-in that says there is no window, as in a session with no app
(or, where a test says so, one whose window does not show the agent's terminal).
`side` runs as its own process, as a person types it, and starts the terminal itself;
the display helper ends that terminal afterwards. kitty is told to listen on a socket
in a temporary folder so the test can ask it what its window runs and shows; Ghostty
cannot be asked, so its window is found through the processes it started.

`detect` is tried with a terminal the test starts on the private display, attached to
the agent's terminal as a person's would be.
"""

import contextlib
import json
import os
from pathlib import Path, PurePath
import shutil
import subprocess
import time
import unittest
from unittest import mock

from side_shell import cli
from side_shell.backends.terminal import HOW_TO_SET
from tests.integration.support import (
    isolated_herdr,
    printed_address,
    private_display,
    wait_for,
)
from tests.integration.test_herdr import write_side_command

MISSING = [tool for tool in ("hc", "zsh", "jq", "xvfb-run") if not shutil.which(tool)]
# How long a second `side` is given to open a window it must not open.
SETTLE_SECONDS = 2.0


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class TerminalWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.core = stack.enter_context(isolated_herdr("side-itest-term"))
        bin_dir = write_side_command(self.core.root / "bin")
        fake = self.core.root / "fake-bin"
        fake.mkdir()
        (fake / "herdr-app").write_text(
            "#!/bin/sh\necho 'herdr-app: no Herdr window' >&2\nexit 1\n"
        )
        (fake / "herdr-app").chmod(0o755)
        path = os.pathsep.join([str(fake), str(bin_dir), self.core.env["PATH"]])
        self.core.env["PATH"] = path
        self.agent = self.core.start("agent", "cat")
        # Entered after the core: its terminals are ended before the core stops.
        self.display = stack.enter_context(private_display(self.core.env))
        self.environ = {**self.display.env, "HC_TERMINAL_ID": self.agent}
        stack.enter_context(contextlib.chdir(self.core.root / "home"))

    def run_side(self, *args: str, **environ: str) -> subprocess.CompletedProcess[str]:
        """`side` typed in the agent's terminal. A variable given as None is unset."""
        env = {**self.environ, **environ}
        return subprocess.run(
            ["side", *args],
            env={key: value for key, value in env.items() if value is not None},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def side(self, *args: str, **environ: str) -> str:
        """`side` typed in the agent's terminal; what it printed."""
        done = self.run_side(*args, **environ)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def opened(self, printed: str, terminal: str = "kitty") -> str:
        """The address of the side shell `side` said it opened a window for."""
        address = printed_address(printed)
        self.assertEqual(
            printed, f"side shell 1 ({address}) opened in a new {terminal} window.\n"
        )
        return address

    def no_window(self, printed: str, *notes: str) -> str:
        """The address of the side shell `side` said it started with no window, after
        the notes."""
        address = printed_address(printed)
        self.assertEqual(
            printed.splitlines(),
            [
                *notes,
                f"side shell 1 ({address}) started with no window. Attach it with:",
                f"hc attach {address}",
            ],
        )
        return address

    def shell_started(self) -> bool:
        with mock.patch.dict(os.environ, self.environ, clear=True):
            return cli.live_address(cli.shell_name(self.agent, 1)) is not None

    def app_without_the_agent(self) -> None:
        """A Herdr app whose window shows another terminal, not the agent's."""
        listing = json.dumps(
            {"spaces": [{"tabs": [{"terminals": [{"terminal": "t99", "pane": "p1"}]}]}]}
        )
        app = Path(self.core.env["PATH"].split(os.pathsep)[0], "herdr-app")
        app.write_text(f"#!/bin/sh\necho '{listing}'\n")

    def start_on_display(self, *argv: str) -> None:
        """A terminal the person has open, on the private display. It is ended first
        on the way out, then whatever it started goes with the display."""
        process = subprocess.Popen(
            argv,
            env=self.display.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

        def end() -> None:
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(10)

        self.stack.callback(end)
        found = wait_for(lambda: self.attaching(self.agent), timeout=20)
        self.assertEqual(len(found), 1, self.display.processes())

    def attaching(self, address: str) -> list[int]:
        """The live processes on the display that run `hc attach <address>`."""
        found = []
        for pid in self.display.processes():
            try:
                raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            except OSError:
                continue
            argv = [part.decode() for part in raw.split(b"\0") if part]
            if argv[1:] == ["attach", address] and PurePath(argv[0]).name in (
                "hc",
                "herdr-core",
            ):
                found.append(pid)
        return found

    def parents(self, pid: int) -> list[str]:
        """The names of the programs above a process, nearest first."""
        names = []
        while pid > 1:
            try:
                stat = Path(f"/proc/{pid}/stat").read_text()
            except OSError:
                break
            pid = int(stat.rpartition(")")[2].split()[1])
            with contextlib.suppress(OSError):
                names.append(Path(f"/proc/{pid}/comm").read_text().strip())
        return names

    def write_config(self, text: str) -> None:
        folder = Path(self.core.env["XDG_CONFIG_HOME"], "side")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.toml").write_text(text)

    # Tests

    @unittest.skipUnless(shutil.which("kitty"), "kitty is not installed")
    def test_kitty_named_in_the_config_file_shows_the_side_shell(self):
        sockets = self.display.root / "kitty"
        sockets.mkdir()
        # The config file names the terminal; `-e` and the attach command are added.
        self.write_config(
            "terminal = 'kitty --config NONE -o allow_remote_control=yes"
            f" --listen-on unix:{sockets}/k-{{kitty_pid}}'\n"
        )
        address = self.opened(self.side())
        socket = wait_for(lambda: list(sockets.glob("k-*")), timeout=20)
        self.assertEqual(len(socket), 1, socket)

        def remote(*args: str) -> str:
            return subprocess.run(
                ["kitty", "@", "--to", f"unix:{socket[0]}", *args],
                env=self.display.env,
                capture_output=True,
                text=True,
                timeout=30,
            ).stdout

        def windows() -> list[dict]:
            listing = remote("ls")
            return [
                window
                for os_window in (json.loads(listing) if listing else [])
                for tab in os_window["tabs"]
                for window in tab["windows"]
            ]

        (window,) = wait_for(windows)
        self.assertEqual(window["cmdline"][1:], ["attach", address])
        self.assertIn(PurePath(window["cmdline"][0]).name, ("hc", "herdr-core"))
        # It shows the side shell: what runs there shows in the window.
        self.core.run("send", cli.shell_name(self.agent, 1), "echo WIN-$((40 + 2))")
        shown = wait_for(lambda: "WIN-42" in remote("get-text"), timeout=15)
        self.assertTrue(shown, remote("get-text"))

        # A second `side` finds the shell open and opens no second window.
        again = self.side()
        self.assertEqual(
            again,
            f"side shell 1 is already running ({address}). side did not open a window"
            " for it this time.\n"
            f"To see it: side 1 --window, or hc attach {address}\n",
        )
        time.sleep(SETTLE_SECONDS)
        self.assertEqual(len(list(sockets.glob("k-*"))), 1)
        self.assertEqual(len(self.attaching(address)), 1)

    @unittest.skipUnless(shutil.which("kitty"), "kitty is not installed")
    def test_no_window_and_open_window_false_print_the_line_only(self):
        sockets = self.display.root / "kitty"
        sockets.mkdir()
        kitty = f"kitty --config NONE --listen-on unix:{sockets}/k-{{kitty_pid}}"
        printed = self.side("--no-window", SIDE_TERMINAL=kitty)
        self.no_window(printed, "No window opened (--no-window).")
        self.write_config("open_window = false\n")
        printed = self.side("new", SIDE_TERMINAL=kitty)
        self.assertIn("No window opened (open_window = false in", printed)
        self.assertIn("side shell 2 (", printed)
        time.sleep(SETTLE_SECONDS)
        self.assertEqual(list(sockets.glob("k-*")), [])
        self.assertEqual(self.display.processes(), [])

    def test_a_terminal_that_fails_leaves_the_shell_running(self):
        printed = self.side(SIDE_TERMINAL="false")
        address = self.no_window(
            printed, "No window opened: false exited at once with status 1."
        )
        got = json.loads(self.core.run("get", address, "--json"))
        self.assertEqual(got["state"], "live")

    def test_a_demanded_window_that_fails_leaves_no_shell(self):
        # A flag is a demand: the shell the run started is ended again.
        done = self.run_side("--window", SIDE_TERMINAL="false")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertEqual(
            done.stderr,
            "side: --window not possible here (false exited at once with status 1).\n",
        )
        self.assertTrue(wait_for(lambda: not self.shell_started()))

    def test_no_display_is_as_before(self):
        environ = {
            key: value
            for key, value in self.environ.items()
            if key not in ("DISPLAY", "WAYLAND_DISPLAY")
        }
        done = subprocess.run(
            ["side"], env=environ, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.no_window(done.stdout, "No Herdr app window to show it in.")
        self.assertEqual(self.display.processes(), [])

    def test_with_no_terminal_set_no_window_opens(self):
        # kitty and Ghostty may well be on PATH: side does not guess.
        printed = self.side(SIDE_TERMINAL=None, TERMINAL=None)
        self.no_window(
            printed, "window not possible here (no terminal set).", HOW_TO_SET
        )
        time.sleep(SETTLE_SECONDS)
        self.assertEqual(self.display.processes(), [])

    def test_a_place_a_plain_window_cannot_give_is_refused_and_starts_nothing(self):
        for flag in ("--tab", "--right", "--down"):
            with self.subTest(flag):
                done = self.run_side(flag, SIDE_TERMINAL="false")
                self.assertEqual((done.returncode, done.stdout), (1, ""))
                self.assertRegex(
                    done.stderr,
                    rf"^side: {flag} not possible here \(a plain terminal window"
                    r" cannot open [^)]*\)\.\n$",
                )
        done = self.run_side("--window", SIDE_TERMINAL=None, TERMINAL=None)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(
            done.stderr,
            f"side: --window not possible here (no terminal set). {HOW_TO_SET}\n",
        )
        self.assertFalse(self.shell_started())
        self.assertEqual(self.display.processes(), [])

    def test_an_app_that_does_not_show_the_agent_is_as_no_app(self):
        self.app_without_the_agent()
        # A display: the plain terminal window rule, here with no terminal set.
        printed = self.side(SIDE_TERMINAL=None, TERMINAL=None)
        self.no_window(
            printed, "window not possible here (no terminal set).", HOW_TO_SET
        )
        # No display: no window, and why.
        environ = {
            key: value
            for key, value in self.environ.items()
            if key not in ("DISPLAY", "WAYLAND_DISPLAY")
        }
        done = subprocess.run(
            ["side", "new"], env=environ, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            done.stdout.splitlines()[0],
            "The Herdr app does not show the agent's terminal.",
        )
        self.assertIn("side shell 2 (", done.stdout)

    @unittest.skipUnless(shutil.which("kitty"), "kitty is not installed")
    def test_with_the_app_not_showing_the_agent_the_set_terminal_opens(self):
        self.app_without_the_agent()
        address = self.opened(self.side(SIDE_TERMINAL="kitty --config NONE"))
        self.assertTrue(wait_for(lambda: self.attaching(address), timeout=20))

    def test_detect_with_no_terminal_showing_the_agent_opens_none(self):
        printed = self.side(SIDE_TERMINAL="detect")
        self.no_window(
            printed,
            f"window not possible here (detect found no `hc attach {self.agent}`"
            " running; a bare `hc` does not say which terminal it shows).",
            HOW_TO_SET,
        )
        self.assertEqual(self.display.processes(), [])

    @unittest.skipUnless(shutil.which("kitty"), "kitty is not installed")
    def test_detect_finds_the_kitty_showing_the_agent(self):
        self.start_on_display("kitty", "--config", "NONE", "hc", "attach", self.agent)
        self.write_config('terminal = "detect"\n')
        address = self.opened(self.side(SIDE_TERMINAL=None, TERMINAL="xterm"))
        found = wait_for(lambda: self.attaching(address), timeout=20)
        self.assertEqual(len(found), 1, self.display.processes())
        above = self.parents(found[0])[:3]
        self.assertTrue(any("kitty" in name for name in above), above)

    @unittest.skipUnless(shutil.which("ghostty"), "ghostty is not installed")
    def test_detect_finds_the_ghostty_showing_the_agent(self):
        self.start_on_display("ghostty", "-e", "hc", "attach", self.agent)
        address = self.opened(self.side(SIDE_TERMINAL="detect"), "Ghostty")
        found = wait_for(lambda: self.attaching(address), timeout=20)
        self.assertEqual(len(found), 1, self.display.processes())
        above = self.parents(found[0])[:3]
        self.assertTrue(any("ghostty" in name for name in above), above)

    @unittest.skipUnless(shutil.which("ghostty"), "ghostty is not installed")
    def test_ghostty_shows_the_side_shell(self):
        address = self.opened(self.side(SIDE_TERMINAL="ghostty"), "Ghostty")
        found = wait_for(lambda: self.attaching(address), timeout=20)
        self.assertEqual(len(found), 1, self.display.processes())
        # A packaged Ghostty may run as a wrapper's name, `.ghostty-wrapped`.
        above = self.parents(found[0])[:3]
        self.assertTrue(any("ghostty" in name for name in above), above)
        # Still attached a moment later: it did not fail and close.
        time.sleep(SETTLE_SECONDS)
        self.assertEqual(self.attaching(address), found)


if __name__ == "__main__":
    unittest.main()
