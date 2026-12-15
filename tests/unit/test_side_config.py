"""`side config`: showing the settings and changing the file a line at a time."""

import contextlib
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

from side_shell import cli, config
from side_shell.backends import SideError

COMMENTED = """\
# side's settings.
terminal = "kitty"  # the one I use

# Tried first.
preferred_place = [
  "tab",  # most of the time
  # then:
  "right",
]

[later]
open_window = "not this one"
"""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.environ = {"XDG_CONFIG_HOME": str(self.root), "HOME": str(self.root)}
        self.file = self.root / "side" / "config.toml"

    def write(self, text: str) -> None:
        self.file.parent.mkdir(exist_ok=True)
        self.file.write_text(text)

    def change(self, key: str, word: str | None) -> str:
        return config.change(self.environ, key, word)

    def side(self, *args: str, **environ: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["side", *args]),
            mock.patch.dict(os.environ, {**self.environ, **environ}, clear=True),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli.main()
        return code, out.getvalue(), err.getvalue()


class ShowTests(Base):
    def test_no_file_shows_the_defaults(self):
        code, out, err = self.side("config")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out,
            f"{self.file} (no file yet)\n"
            "terminal = (none)  (default)\n"
            "open_window = true  (default)\n"
            "preferred_place = []  (default)\n",
        )

    def test_each_value_says_where_it_comes_from(self):
        self.write('terminal = "kitty"\npreferred_place = "tab"\n')
        code, out, _ = self.side("config")
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            [
                str(self.file),
                'terminal = "kitty"  (file)',
                "open_window = true  (default)",
                'preferred_place = ["tab"]  (file)',
            ],
        )
        _, out, _ = self.side("config", SIDE_TERMINAL="ghostty", TERMINAL="xterm")
        self.assertIn('terminal = "ghostty"  (environment, SIDE_TERMINAL)', out)
        self.write("open_window = false\n")
        _, out, _ = self.side("config", TERMINAL="xterm")
        self.assertIn('terminal = "xterm"  (environment, TERMINAL)', out)
        self.assertIn("open_window = false  (file)", out)

    def test_a_bad_file_is_an_error(self):
        self.write("open_window = 1\n")
        code, out, err = self.side("config")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(
            err, f"side: {self.file}: `open_window` must be true or false\n"
        )

    def test_help_and_wrong_use(self):
        code, out, _ = self.side("config", "--help")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("Usage: side"))
        for args in (["set", "terminal"], ["unset"], ["edit"], ["set", "a", "b", "c"]):
            with self.subTest(args):
                code, out, err = self.side("config", *args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("side config set KEY VALUE", err)
        self.assertFalse(self.file.exists())


class SetTests(Base):
    def test_set_makes_the_file_and_the_folder(self):
        code, out, err = self.side("config", "set", "terminal", "ghostty --x")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, f'Set terminal = "ghostty --x" in {self.file}.\n')
        self.assertEqual(self.file.read_text(), 'terminal = "ghostty --x"\n')
        self.assertEqual(config.load(self.environ).terminal, "ghostty --x")

    def test_each_key_is_written_as_load_reads_it(self):
        self.change("open_window", "false")
        self.change("preferred_place", "tab, right")
        self.change("terminal", 'a "b" \\ c\x7f')
        got = config.load(self.environ)
        self.assertEqual(got.open_window, False)
        self.assertEqual(got.preferred_place, ("tab", "right"))
        self.assertEqual(got.terminal, 'a "b" \\ c\x7f')
        self.change("preferred_place", "window")
        self.assertEqual(config.load(self.environ).preferred_place, ("window",))
        self.change("preferred_place", "")
        self.assertEqual(config.load(self.environ).preferred_place, ())

    def test_values_load_would_refuse_change_nothing(self):
        self.write(COMMENTED)
        for key, word, message in (
            ("open_window", "yes", "`open_window` must be true or false"),
            ("preferred_place", "tab,bottom", "`preferred_place` must be a place or"),
            ("preferred_place", "tab,,right", "`preferred_place` must be a place or"),
            (
                "colour",
                "red",
                "unknown setting colour. Settings: terminal, open_window",
            ),
        ):
            with self.subTest(key=key, word=word):
                code, out, err = self.side("config", "set", key, word)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(message, err)
        self.assertEqual(self.file.read_text(), COMMENTED)

    def test_comments_and_the_rest_of_the_file_stay(self):
        self.write(COMMENTED)
        self.change("terminal", "ghostty")
        self.change("preferred_place", "down")
        self.change("open_window", "false")
        self.assertEqual(
            self.file.read_text(),
            """\
# side's settings.
terminal = "ghostty"  # the one I use

# Tried first.
# most of the time
  # then:
preferred_place = ["down"]
open_window = false

[later]
open_window = "not this one"
""",
        )
        got = config.load(self.environ)
        self.assertEqual(
            got,
            config.Settings("ghostty", open_window=False, preferred_place=("down",)),
        )

    def test_a_new_key_goes_above_the_first_table_and_its_comments(self):
        self.write("# top\n\n# about later\n[later]\nx = 1\n")
        self.change("terminal", "kitty")
        self.assertEqual(
            self.file.read_text(),
            '# top\n\nterminal = "kitty"\n\n# about later\n[later]\nx = 1\n',
        )

    def test_a_key_in_a_multi_line_string_is_not_taken_for_one(self):
        text = 'other = """\nterminal = "no"\n"""\n'
        self.write(text)
        self.change("terminal", "kitty")
        self.assertEqual(self.file.read_text(), text + 'terminal = "kitty"\n')

    def test_a_file_with_no_last_newline_or_crlf(self):
        self.write("open_window = true")
        self.change("terminal", "kitty")
        self.assertEqual(
            self.file.read_text(), 'open_window = true\nterminal = "kitty"\n'
        )
        self.file.write_bytes(b"open_window = true\r\n")
        self.change("terminal", "kitty")
        self.assertEqual(
            self.file.read_bytes(), b'open_window = true\r\nterminal = "kitty"\r\n'
        )

    def test_a_file_that_does_not_parse_is_left_alone(self):
        self.write("terminal = \n")
        with self.assertRaisesRegex(SideError, "not valid TOML.*nothing changed"):
            self.change("terminal", "kitty")
        self.assertEqual(self.file.read_text(), "terminal = \n")

    def test_an_edit_that_would_not_give_the_value_writes_nothing(self):
        self.write(COMMENTED)
        with (
            mock.patch.object(config, "edited", lambda text, key, value: text),
            self.assertRaisesRegex(SideError, "would not give that; nothing changed"),
        ):
            self.change("terminal", "ghostty")
        self.assertEqual(self.file.read_text(), COMMENTED)

    def test_setting_a_good_value_can_fix_a_bad_one(self):
        self.write("open_window = 1\n")
        self.change("open_window", "true")
        self.assertTrue(config.load(self.environ).open_window)
        # A bad value of another key still refuses the change.
        self.write("open_window = 1\n")
        with self.assertRaisesRegex(SideError, "`open_window` must be"):
            self.change("terminal", "kitty")
        self.assertEqual(self.file.read_text(), "open_window = 1\n")

    def test_the_mode_is_kept_and_a_link_is_replaced_not_followed(self):
        self.write("open_window = true\n")
        self.file.chmod(0o640)
        self.change("terminal", "kitty")
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o640)
        elsewhere = self.root / "elsewhere.toml"
        elsewhere.write_text("open_window = true\n")
        self.file.unlink()
        self.file.symlink_to(elsewhere)
        self.change("terminal", "kitty")
        self.assertFalse(self.file.is_symlink())
        self.assertEqual(elsewhere.read_text(), "open_window = true\n")
        self.assertEqual(tomllib.loads(self.file.read_text())["terminal"], "kitty")
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["config.toml"])

    def test_every_comment_in_a_multi_line_value_is_kept(self):
        self.write(
            'preferred_place = [ # why\n  "down", # a\n  # b\n  "tab",\n]\n'
            'terminal = """\n# not a comment\n""" # c\n'
        )
        self.change("preferred_place", "right")
        self.change("terminal", "kitty")
        self.assertEqual(
            self.file.read_text(),
            '# why\n# a\n  # b\npreferred_place = ["right"]\n# c\nterminal = "kitty"\n',
        )

    def test_a_key_on_several_dotted_lines_is_set_on_one(self):
        self.write("preferred_place.a = 1 # one\nx = 2\npreferred_place.b = 2\n")
        code, out, err = self.side("config", "set", "preferred_place", "down")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(
            self.file.read_text(), 'preferred_place = ["down"] # one\nx = 2\n'
        )
        self.write("terminal.a = 1\nterminal.b = 2 # two\n")
        code, _, err = self.side("config", "unset", "terminal")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.file.read_text(), "# two\n")

    def test_a_value_that_is_not_utf_8_writes_nothing(self):
        code, out, err = self.side("config", "set", "terminal", "ab\udcff")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "side: `terminal` must be valid UTF-8\n")
        self.assertFalse(self.file.parent.exists())

    def test_no_temporary_file_is_left_whatever_fails(self):
        self.write("open_window = true\n")
        with (
            mock.patch.object(os, "chmod", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.change("terminal", "kitty")
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["config.toml"])
        self.assertEqual(self.file.read_text(), "open_window = true\n")

    def test_only_a_line_feed_ends_a_line(self):
        # TOML allows these in comments and strings; they end no line there.
        for separator in (" ", " ", "\x85"):
            with self.subTest(hex(ord(separator))):
                self.write(
                    f'# note{separator}[not a table]\nterminal = "a{separator}b" # c\n'
                )
                self.change("terminal", "foot")
                self.assertEqual(
                    self.file.read_text(),
                    f'# note{separator}[not a table]\nterminal = "foot" # c\n',
                )


class UnsetTests(Base):
    def test_unset_takes_the_statement_out_and_keeps_comments(self):
        self.write(COMMENTED)
        code, out, _ = self.side("config", "unset", "preferred_place")
        self.assertEqual(code, 0)
        self.assertEqual(out, f"Removed preferred_place from {self.file}.\n")
        self.change("terminal", None)
        self.assertEqual(
            self.file.read_text(),
            """\
# side's settings.
# the one I use

# Tried first.
# most of the time
  # then:

[later]
open_window = "not this one"
""",
        )
        self.assertEqual(config.load(self.environ), config.Settings())

    def test_a_key_that_is_not_set_changes_nothing(self):
        self.assertEqual(
            self.change("terminal", None),
            f"terminal is not set in {self.file}; nothing changed.",
        )
        self.assertFalse(self.file.exists())
        self.write(COMMENTED)
        # `open_window` in a table is not the setting.
        self.change("open_window", None)
        self.assertEqual(self.file.read_text(), COMMENTED)
        with self.assertRaisesRegex(SideError, "unknown setting"):
            self.change("later", None)


class LockTests(unittest.TestCase):
    def test_a_second_writer_waits_for_the_first(self):
        import fcntl

        with tempfile.TemporaryDirectory() as tmp:
            where = Path(tmp, "side", "config.toml")
            with config.locked(where):
                other = os.open(where.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(other)
            # Free again once the first is done, and nothing but the folder was made.
            with config.locked(where):
                pass
            self.assertEqual(os.listdir(where.parent), [])

    def test_two_changes_one_after_the_other_both_stay(self):
        with tempfile.TemporaryDirectory() as tmp:
            environ = {"XDG_CONFIG_HOME": tmp}
            config.change(environ, "terminal", "newterm")
            config.change(environ, "open_window", "false")
            got = config.load(environ)
            self.assertEqual((got.terminal, got.open_window), ("newterm", False))


if __name__ == "__main__":
    unittest.main()
