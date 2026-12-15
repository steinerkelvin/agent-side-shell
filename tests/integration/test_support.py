"""The helpers in support.py start what they say and stop only that."""

import shutil
import subprocess
import unittest

from tests.integration.support import (
    alive,
    headless_kitty,
    private_display,
    private_tmux,
    wait_for,
)


@unittest.skipUnless(shutil.which("tmux"), "tmux is not installed")
class PrivateTmuxTests(unittest.TestCase):
    def test_a_pane_runs_and_its_screen_is_read(self):
        with private_tmux() as tmux:
            tmux.run("new-session", "-d", "-s", "t", "-x", "120", "-y", "30", "cat")
            tmux.run(
                "split-window", "-h", "-t", "t", "sh -c 'echo SIDE-PANE-OK; sleep 30'"
            )
            screen = wait_for(
                lambda: "SIDE-PANE-OK" in tmux.run("capture-pane", "-p", "-t", "t.1")
            )
            self.assertTrue(screen)
            socket = tmux.socket
        self.assertFalse(socket.exists())


@unittest.skipUnless(
    shutil.which("kitty") and shutil.which("xvfb-run"),
    "kitty or xvfb-run is not installed",
)
class HeadlessKittyTests(unittest.TestCase):
    def test_kitty_starts_off_screen_and_answers_remote_control(self):
        with headless_kitty("sh", "-c", "echo KITTY-OK; sleep 60") as kitty:
            shown = wait_for(lambda: "KITTY-OK" in kitty.remote("get-text"))
            self.assertTrue(shown)
            window = kitty.remote(
                "launch", "--location=vsplit", "sh", "-c", "echo SPLIT-OK; sleep 60"
            ).strip()
            self.assertTrue(window.isdigit(), window)
            text = wait_for(
                lambda: (
                    "SPLIT-OK" in kitty.remote("get-text", "--match", f"id:{window}")
                )
            )
            self.assertTrue(text)
            process = kitty.process
        self.assertIsNotNone(process.poll())


@unittest.skipUnless(shutil.which("xvfb-run"), "xvfb-run is not installed")
class PrivateDisplayTests(unittest.TestCase):
    def test_a_program_started_on_it_is_ended_with_it(self):
        with private_display() as display:
            env = display.env
            self.assertRegex(env["DISPLAY"], r"^:\d+$")
            self.assertNotIn("WAYLAND_DISPLAY", env)
            self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)
            # Started detached, as `side` starts a terminal: it outlives its parent.
            subprocess.run(
                ["sh", "-c", "setsid sleep 300 </dev/null >/dev/null 2>&1 &"],
                env=env,
                check=True,
            )
            started = wait_for(display.processes)
            self.assertEqual(len(started), 1, started)
            xvfb = display.process
        self.assertFalse(alive(started[0]))
        self.assertIsNotNone(xvfb.poll())


if __name__ == "__main__":
    unittest.main()
