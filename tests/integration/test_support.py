"""The helpers in support.py start what they say and stop only that."""

import shutil
import unittest

from tests.integration.support import headless_kitty, private_tmux, wait_for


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


if __name__ == "__main__":
    unittest.main()
