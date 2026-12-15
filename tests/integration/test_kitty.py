"""`side` with kitty as the Viewer over an isolated Herdr core, on a virtual display.

The agent is `cat` in a core of its own; the kitty window the person has open runs
`hc attach` on it. `side` then opens its shell, and the kitty Viewer puts a second
`hc attach` in a new window. All of it is checked through `kitty @ ls` and `get-text`.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import unittest
from unittest import mock

from side_shell import backends, cli
from side_shell.backends.herdr import HerdrViewer
from side_shell.backends.kitty import KittyViewer
from tests.integration.support import headless_kitty, isolated_herdr, wait_for
from tests.integration.test_herdr import write_side_command

MISSING = [
    tool for tool in ("hc", "zsh", "jq", "kitty", "xvfb-run") if not shutil.which(tool)
]
AGENT_WINDOW = 1


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class KittyViewerTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.core = stack.enter_context(isolated_herdr("side-itest-kitty"))
        bin_dir = write_side_command(self.core.root / "bin")
        self.core.env["PATH"] = f"{bin_dir}{os.pathsep}{self.core.env['PATH']}"
        self.agent = self.core.start("agent", "cat")
        # The window the person has open: the agent's terminal, shown in kitty.
        self.kitty = stack.enter_context(
            headless_kitty("hc", "attach", self.agent, env=self.core.env)
        )
        self.environ = {
            **self.core.env,
            "HC_TERMINAL_ID": self.agent,
            "KITTY_LISTEN_ON": self.kitty.address,
        }
        stack.enter_context(contextlib.chdir(self.core.root / "home"))
        # `kitty @ ls` shows the window only once `hc attach` has been started in it.
        self.assertTrue(wait_for(lambda: self.windows()), "kitty has no window")
        self.assertEqual([w["id"] for w in self.windows()], [AGENT_WINDOW])

    # What kitty shows

    def listing(self) -> list[dict]:
        return json.loads(self.kitty.remote("ls"))

    def tabs(self) -> list[dict]:
        return [tab for os_window in self.listing() for tab in os_window["tabs"]]

    def windows(self) -> list[dict]:
        return [window for tab in self.tabs() for window in tab["windows"]]

    def side_window(self, address: str) -> dict:
        found = [
            w for w in self.windows() if w["user_vars"].get("side_address") == address
        ]
        self.assertEqual(len(found), 1, f"windows for {address}: {found}")
        return found[0]

    def active_window(self) -> int:
        (active,) = [
            w["id"]
            for tab in self.tabs()
            if tab["is_active"]
            for w in tab["windows"]
            if w["is_active"]
        ]
        return active

    def text(self, window: int) -> str:
        return self.kitty.remote("get-text", "--match", f"id:{window}")

    def wait_for_text(self, window: int, text: str) -> str:
        screen = wait_for(lambda: text in self.text(window) and self.text(window))
        self.assertTrue(
            screen, f"{text!r} never showed in window {window}:\n{self.text(window)}"
        )
        return screen

    # What a person types

    def open_shell(self, *, place: str = "right") -> str:
        """`side` (or `side --tab`), in this process; the address it printed."""
        out = io.StringIO()
        with (
            mock.patch.dict(
                os.environ, {**self.environ, "SIDE_VIEWER": "kitty"}, clear=True
            ),
            contextlib.redirect_stdout(out),
        ):
            cli.open_shell(place=place)  # type: ignore[arg-type]
        self.assertRegex(out.getvalue(), r"^side shell 1: \S+\n$")
        return out.getvalue().split()[-1]

    def side_in_a_fresh_process(self, *args: str) -> str:
        done = subprocess.run(
            ["side", *args],
            env={**self.environ, "SIDE_VIEWER": "kitty"},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    # Tests

    def test_a_side_shell_opens_in_a_split_to_the_right(self):
        address = self.open_shell()
        side = self.side_window(address)
        self.assertEqual(side["cmdline"][1:], ["attach", address])
        # The same tab as the agent's window, side by side: the same height.
        (tab,) = self.tabs()
        self.assertEqual({w["id"] for w in tab["windows"]}, {AGENT_WINDOW, side["id"]})
        agent = next(w for w in tab["windows"] if w["id"] == AGENT_WINDOW)
        self.assertEqual(agent["lines"], side["lines"])
        # It is the side terminal: what the Host runs there shows in it.
        self.core.run("send", cli.shell_name(self.agent, 1), "echo SIDE-$((40 + 2))")
        self.wait_for_text(side["id"], "SIDE-42")
        self.assertNotIn("SIDE-42", self.text(AGENT_WINDOW))

    def test_a_side_shell_opens_in_a_tab(self):
        address = self.open_shell(place="tab")
        side = self.side_window(address)
        tabs = self.tabs()
        self.assertEqual(len(tabs), 2)
        own = next(
            tab for tab in tabs if side["id"] in [w["id"] for w in tab["windows"]]
        )
        self.assertEqual([w["id"] for w in own["windows"]], [side["id"]])
        self.core.run("send", cli.shell_name(self.agent, 1), "echo TAB-$((40 + 2))")
        self.wait_for_text(side["id"], "TAB-42")

    def test_a_later_process_finds_the_window_and_focuses_it(self):
        address = self.open_shell()
        side = self.side_window(address)
        self.assertEqual(self.active_window(), side["id"])
        self.kitty.remote("focus-window", "--match", f"id:{AGENT_WINDOW}")
        self.assertEqual(self.active_window(), AGENT_WINDOW)
        # A new process knows only the address: it must find the window, not open one.
        printed = self.side_in_a_fresh_process()
        self.assertEqual(printed, f"side shell 1: {address}\n")
        self.assertEqual(len(self.windows()), 2)
        self.assertEqual(self.active_window(), side["id"])

    def test_a_side_typed_in_the_side_shell_reaches_kitty_too(self):
        address = self.open_shell(place="tab")
        side = self.side_window(address)
        shell = cli.shell_name(self.agent, 1)
        # The Host started the shell with its own environment: the socket came from `side`.
        self.core.run("send", shell, "echo SOCKET-$KITTY_LISTEN_ON")
        self.wait_for_text(side["id"], f"SOCKET-{self.kitty.address}")
        self.kitty.remote("focus-window", "--match", f"id:{AGENT_WINDOW}")
        self.core.run("send", shell, "side")
        self.wait_for_text(side["id"], f"side shell 1: {address}")
        self.assertEqual(len(self.windows()), 2)
        self.assertEqual(self.active_window(), side["id"])

    def test_kitty_is_chosen_for_a_herdr_host_with_no_app_window(self):
        # A `herdr-app` that says there is no window, as in a remote session.
        fake = self.core.root / "fake-bin"
        fake.mkdir()
        (fake / "herdr-app").write_text(
            "#!/bin/sh\necho 'no Herdr window' >&2\nexit 1\n"
        )
        (fake / "herdr-app").chmod(0o755)
        environ = {**self.environ, "PATH": f"{fake}{os.pathsep}{self.environ['PATH']}"}
        with mock.patch.dict(os.environ, environ, clear=True):
            host = cli.current_host()
            self.assertIsInstance(cli.current_viewer(host), KittyViewer)
            # Without the socket variable it stays Herdr's own, which says there is no window.
            del os.environ["KITTY_LISTEN_ON"]
            viewer = cli.current_viewer(host)
            self.assertIsInstance(viewer, HerdrViewer)
            self.assertTrue(viewer.no_window())
        self.assertIn("kitty", backends.BACKENDS)


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class KittyStartedElsewhereTests(unittest.TestCase):
    """kitty was started without the core's variables: `side` passes them on."""

    def test_the_side_window_attaches_to_the_core_side_runs_with(self):
        with contextlib.ExitStack() as stack:
            core = stack.enter_context(isolated_herdr("side-itest-kitty-env"))
            # kitty's own environment names another core, which nothing ever starts:
            # an `hc attach` that reached it would find no such terminal and end.
            other = stack.enter_context(isolated_herdr("side-itest-kitty-other"))
            bin_dir = write_side_command(core.root / "bin")
            core.env["PATH"] = f"{bin_dir}{os.pathsep}{core.env['PATH']}"
            agent = core.start("agent", "cat")
            kitty = stack.enter_context(headless_kitty("cat", env=other.env))
            self.assertTrue(
                wait_for(lambda: json.loads(kitty.remote("ls"))), "kitty has no window"
            )
            environ = {
                **core.env,
                "HC_TERMINAL_ID": agent,
                "KITTY_LISTEN_ON": kitty.address,
                "SIDE_VIEWER": "kitty",
            }
            stack.enter_context(contextlib.chdir(core.root / "home"))
            with (
                mock.patch.dict(os.environ, environ, clear=True),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                cli.open_shell(place="tab")
                address = out.getvalue().split()[-1]
                core.run("send", cli.shell_name(agent, 1), "echo ENV-$((40 + 2))")

            def side_window() -> dict | None:
                for os_window in json.loads(kitty.remote("ls")):
                    for tab in os_window["tabs"]:
                        for window in tab["windows"]:
                            if window["user_vars"].get("side_address") == address:
                                return window
                return None

            def shows() -> bool:
                window = side_window()
                return bool(window) and "ENV-42" in kitty.remote(
                    "get-text", "--match", f"id:{window['id']}", check=False
                )

            self.assertTrue(wait_for(shows, timeout=15), side_window())
            # The other core was never reached, so it never started.
            self.assertEqual(list((other.root / "run").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
