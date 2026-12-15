"""`side mods install` copies the bundled Herdr app mods and leaves keys.json alone."""

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from side_shell import cli, mods


def side(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["side", *args]),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        code = cli.main()
    return code, out.getvalue(), err.getvalue()


class ModsInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "config"
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_copies_main_and_manifest_of_each_mod_and_nothing_else(self):
        code, out, _ = side("mods", "install")
        self.assertEqual(code, 0)
        root = self.config / "herdr-app" / "mods"
        self.assertEqual(
            sorted(p.name for p in root.iterdir()),
            ["side", "side-fork", "side-shells"],
        )
        for name in ("side", "side-fork", "side-shells"):
            self.assertEqual(
                sorted(p.name for p in (root / name).iterdir()), ["main.js", "mod.json"]
            )
            json.loads((root / name / "mod.json").read_text())
            self.assertIn(f"Installed {root / name}", out)

    def test_prints_the_key_lines_and_does_not_write_keys_json(self):
        keys = self.config / "herdr-app" / "keys.json"
        keys.parent.mkdir(parents=True)
        keys.write_text('{"global": {}}\n')
        _, out, _ = side("mods", "install")
        self.assertIn('"ctrl-shift-s": "mod.open:side"', out)
        self.assertIn('"ctrl-alt-s": "mod.open:side-shells"', out)
        self.assertIn('"ctrl-alt-f": "mod.open:side-fork"', out)
        self.assertIn(str(keys), out)
        self.assertEqual(keys.read_text(), '{"global": {}}\n')

    def test_a_second_install_replaces_the_files(self):
        side("mods", "install")
        main = self.config / "herdr-app" / "mods" / "side" / "main.js"
        main.write_text("old")
        side("mods", "install")
        self.assertNotEqual(main.read_text(), "old")

    def test_without_xdg_config_home_it_uses_dot_config(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.config.parent)}):
            del os.environ["XDG_CONFIG_HOME"]
            self.assertEqual(
                mods.mods_dir(), self.config.parent / ".config" / "herdr-app" / "mods"
            )

    def test_anything_but_install_prints_usage(self):
        code, _, err = side("mods", "remove")
        self.assertEqual(code, 2)
        self.assertIn("Usage: side mods install", err)
        self.assertFalse(self.config.exists())


if __name__ == "__main__":
    unittest.main()
