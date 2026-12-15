"""`side config` as a person types it: the real command line, in a process of its own,
on a config file in a temporary folder."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from tests.integration.support import without
from tests.integration.test_herdr import write_side_command

WRITTEN = """\
# side, on this machine.
terminal = "kitty"  # until Ghostty can be asked

# Where a new shell goes first.
preferred_place = [
  "tab",  # the agent's pane stays wide
  "right",
]

[notes]
terminal = "not a setting"
"""


class ConfigCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        bin_dir = write_side_command(root / "bin")
        self.environ = {
            **without(os.environ, ("SIDE_TERMINAL", "TERMINAL", "XDG_CONFIG_HOME")),
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        }
        self.file = root / "config" / "side" / "config.toml"

    def side(self, *args: str, code: int = 0, **environ: str) -> str:
        done = subprocess.run(
            ["side", "config", *args],
            env={**self.environ, **environ},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(done.returncode, code, done.stderr)
        return done.stdout if code == 0 else done.stderr

    def test_set_and_unset_keep_the_comments_and_round_trip(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text(WRITTEN)
        self.assertEqual(
            self.side("set", "preferred_place", "down,tab"),
            f'Set preferred_place = ["down", "tab"] in {self.file}.\n',
        )
        self.side("set", "terminal", "detect")
        self.side("set", "open_window", "false")
        self.assertEqual(
            self.file.read_text(),
            """\
# side, on this machine.
terminal = "detect"  # until Ghostty can be asked

# Where a new shell goes first.
# the agent's pane stays wide
preferred_place = ["down", "tab"]
open_window = false

[notes]
terminal = "not a setting"
""",
        )
        self.assertEqual(
            self.side().splitlines(),
            [
                str(self.file),
                'terminal = "detect"  (file)',
                "open_window = false  (file)",
                'preferred_place = ["down", "tab"]  (file)',
            ],
        )
        # The environment wins, and says so.
        self.assertIn(
            'terminal = "ghostty"  (environment, SIDE_TERMINAL)',
            self.side(SIDE_TERMINAL="ghostty"),
        )
        # Unset, all the way back to the defaults; the comments stay.
        for key in ("terminal", "open_window", "preferred_place"):
            self.assertEqual(
                self.side("unset", key), f"Removed {key} from {self.file}.\n"
            )
        self.assertEqual(
            self.file.read_text(),
            """\
# side, on this machine.
# until Ghostty can be asked

# Where a new shell goes first.
# the agent's pane stays wide

[notes]
terminal = "not a setting"
""",
        )
        self.assertEqual(
            self.side().splitlines()[1:],
            [
                "terminal = (none)  (default)",
                "open_window = true  (default)",
                "preferred_place = []  (default)",
            ],
        )

    def test_a_value_side_would_refuse_is_never_written(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text(WRITTEN)
        err = self.side("set", "preferred_place", "tab,bottom", code=1)
        self.assertEqual(
            err,
            "side: `preferred_place` must be a place or a list of places (right, down,"
            " tab, window)\n",
        )
        self.side("set", "open_window", "maybe", code=1)
        self.side("unset", "colour", code=1)
        self.assertEqual(self.file.read_text(), WRITTEN)

    def test_with_no_file_set_makes_one(self):
        self.assertIn("(no file yet)", self.side())
        self.side("set", "terminal", "ghostty --gtk-single-instance=false")
        self.assertEqual(
            self.file.read_text(), 'terminal = "ghostty --gtk-single-instance=false"\n'
        )


if __name__ == "__main__":
    unittest.main()
