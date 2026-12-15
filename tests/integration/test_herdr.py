"""`side` against a real, isolated Herdr core: everything that needs no window.

The "agent" is `cat`, so whatever reaches the agent's terminal shows on its screen. The
side shell is a real zsh with the real hook, under the real recorder; the `side` it
calls is this checkout's.
"""

import contextlib
import io
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock

from side_shell import cli
from tests.integration.support import isolated_herdr, wait_for

SRC = Path(cli.__file__).resolve().parents[1]
MISSING = [tool for tool in ("hc", "zsh", "jq") if not shutil.which(tool)]


def write_side_command(folder: Path) -> Path:
    """A `side` on PATH that runs this checkout's code with this interpreter."""
    folder.mkdir(parents=True, exist_ok=True)
    side = folder / "side"
    code = (
        f'import sys; sys.path.insert(0, "{SRC}"); '
        "from side_shell.cli import main; sys.exit(main())"
    )
    side.write_text(f"#!/bin/sh\nexec {sys.executable} -c '{code}' \"$@\"\n")
    side.chmod(0o755)
    return folder


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class HerdrSideShellTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.core = stack.enter_context(isolated_herdr("side-itest-herdr"))
        bin_dir = write_side_command(self.core.root / "bin")
        self.core.env["PATH"] = f"{bin_dir}{os.pathsep}{self.core.env['PATH']}"
        self.agent = self.core.start("agent", "cat")
        # From here on, this process is `side` typed in the agent's terminal.
        environ = {**self.core.env, "HC_TERMINAL_ID": self.agent}
        stack.enter_context(mock.patch.dict(os.environ, environ, clear=True))
        stack.enter_context(contextlib.chdir(self.core.root / "home"))
        self.address = cli.start_shell(self.agent, 1)
        self.name = cli.shell_name(self.agent, 1)
        self.host = cli.current_host()

    def side(self, call, *args) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            call(*args)
        return out.getvalue()

    def run_in_shell(self, line: str, shows: str) -> str:
        self.host.send(self.name, line)
        return self.core.wait_for_text(self.name, shows)

    def test_the_side_shell_is_found_by_name_and_is_live(self):
        self.assertEqual(cli.live_address(self.name), self.address)
        found = self.host.lookup(self.name)
        assert found is not None
        self.assertTrue(found.live)
        assert found.cwd is not None
        self.assertEqual(Path(found.cwd).resolve(), (self.core.root / "home").resolve())

    def test_send_types_a_command_and_read_shows_its_output(self):
        # The output differs from the line typed, so it is the command's own.
        self.run_in_shell("echo SIDE-$((40 + 2))", "SIDE-42")
        self.assertIn("SIDE-42", self.host.read(self.name, 50))

    def test_a_failed_command_reaches_the_agent(self):
        self.run_in_shell("false", "false")
        screen = self.core.wait_for_text(self.agent, "Failed in the side shell")
        self.assertIn("cmd=false", screen)

    def test_tell_sends_words_to_the_agent(self):
        self.run_in_shell("tell hello from the side", "hello from the side")
        self.core.wait_for_text(
            self.agent, "Said from the side shell with `tell`: hello from the side"
        )

    def test_quiet_commands_wait_for_the_digest_and_output_has_what_they_printed(self):
        spool = cli.spool_dir(self.agent)
        self.run_in_shell("echo quiet-$((1 + 1))", "quiet-2")
        self.assertTrue(wait_for(lambda: list(spool.glob("*.json"))))
        digest = self.side(cli.digest, {})
        self.assertIn("cmd=echo quiet-$((1 + 1))", digest)
        self.assertIn("exit=0", digest)
        # Shown once: the next digest has nothing.
        self.assertEqual(self.side(cli.digest, {}), "")
        output = self.side(cli.output, 1, False, 1, True)
        self.assertIn("$ echo quiet-$((1 + 1))", output)
        self.assertIn("quiet-2", output.split("\n", 2)[2])
        # Nothing quiet went to the agent's screen.
        self.assertNotIn("quiet", self.core.read(self.agent))

    def test_ls_lists_the_live_shell(self):
        listed = self.side(cli.list_shells, False)
        self.assertRegex(listed, r"^1  live ")


if __name__ == "__main__":
    unittest.main()
